"""Whole numbers written as words: English ("twelve", "twenty-five", "one
hundred and twelve") and Chinese numerals ("三十", "两", "百分之十二").

Two readers share the tables here:

* the weekly review's number check (`weekly_review._word_nums`), which only
  collects the values it finds, and
* the plan importer (`plan_profile`), which needs digits in place
  (`with_digits`) so "about ten years" sets a horizon in years and "fifteen
  percent" reads as 15%.

Deliberately modest: whole numbers only, no fractions or ordinals. Values 0
and 1 are left as words ("one of", "no one", "一些", "一定" are ordinary
words), and a run that does not read as one well-formed number ("ten and
fifteen", "三五") is left untouched, so it never turns into a number nobody
wrote."""

from __future__ import annotations

import re

EN_UNITS = {w: i for i, w in enumerate((
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
    "eighteen", "nineteen"))}
EN_TENS = {w: 10 * (i + 2) for i, w in enumerate((
    "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"))}
EN_SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000}
_EN_WORD = "|".join(sorted([*EN_UNITS, *EN_TENS, *EN_SCALES], key=len, reverse=True))
EN_RUN = re.compile(rf"\b(?:{_EN_WORD})(?:(?:[\s-]+|\s+and\s+)(?:{_EN_WORD}))*\b",
                    re.IGNORECASE)
ZH_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
             "七": 7, "八": 8, "九": 9}
ZH_UNITS = {"十": 10, "百": 100, "千": 1000}
_ZH_CHARS = "零〇一二两三四五六七八九十百千万"
ZH_RUN = re.compile(rf"[{_ZH_CHARS}]+")
# Set phrases that are not amounts: 百分之 (per cent, the number after it
# counts), 十分 (very), 万一 (in case), 千万 (by all means), 一些 / 一下
# (some, a bit) and the like.
ZH_IDIOMS = re.compile(r"百分之|十分|万一|千万|三思|一[些下定样起直切旦边般致点]|统一|唯一|"
                       r"五花八门|七上八下|乱七八糟|一五一十|三心二意")


def en_value(run: str) -> int | None:
    """The value of an English number run, read leniently (the weekly
    review's reading: "ten and fifteen" adds up)."""
    total = current = 0
    for word in re.split(r"[\s-]+", run.lower()):
        if word == "and":
            continue
        if word in EN_UNITS:
            current += EN_UNITS[word]
        elif word in EN_TENS:
            current += EN_TENS[word]
        elif word == "hundred":
            current = (current or 1) * 100
        elif word in EN_SCALES:
            total += (current or 1) * EN_SCALES[word]
            current = 0
    return total + current


def zh_value(run: str) -> int | None:
    """The value of a run of Chinese numerals, read leniently."""
    total = section = digit = 0
    for ch in run:
        if ch in ZH_DIGITS:
            digit = ZH_DIGITS[ch]
        elif ch in ZH_UNITS:
            section += (digit or 1) * ZH_UNITS[ch]
            digit = 0
        elif ch == "万":
            total += (section + digit or 1) * 10_000
            section = digit = 0
    return total + section + digit


# ---------------------------------------------------------------------------
# Strict readings, for putting digits in place.
# ---------------------------------------------------------------------------

def _en_below_thousand(words: list[str]) -> int | None:
    value, i = 0, 0
    if len(words) >= 2 and words[1] == "hundred" and 1 <= EN_UNITS.get(words[0], 0) <= 9:
        value, i = EN_UNITS[words[0]] * 100, 2
    elif words and words[0] == "hundred":
        value, i = 100, 1
    rest = words[i:]
    if value and rest and rest[0] == "and":
        rest = rest[1:]
        if not rest:
            return None
    if not rest:
        return value or None
    if len(rest) == 1 and rest[0] in EN_UNITS:
        unit = EN_UNITS[rest[0]]
        return None if value and unit == 0 else value + unit
    if rest[0] in EN_TENS and len(rest) <= 2:
        if len(rest) == 2 and not 1 <= EN_UNITS.get(rest[1], 0) <= 9:
            return None
        return value + EN_TENS[rest[0]] + (EN_UNITS[rest[1]] if len(rest) == 2 else 0)
    return None


def en_strict(run: str) -> int | None:
    """The value of an English number run, or None when it is not ONE
    well-formed number ("ten and fifteen", "twenty thirty")."""
    words = [w for w in re.split(r"[\s-]+", run.lower()) if w]
    total = 0
    for scale, size in (("million", 1_000_000), ("thousand", 1000)):
        if scale in words:
            at = words.index(scale)
            if scale in words[at + 1:]:
                return None
            head = _en_below_thousand(words[:at]) if words[:at] else 1
            if head is None:
                return None
            total += head * size
            words = words[at + 1:]
            if words and words[0] == "and":
                words = words[1:]
                if not words:
                    return None
    if not words:
        return total or None
    if words == ["zero"] and not total:
        return 0
    rest = _en_below_thousand(words)
    return None if rest is None else total + rest


def zh_strict(run: str) -> int | None:
    """The value of a Chinese numeral run, or None when two digits stand
    side by side ("三五" is "three to five", not a number)."""
    previous = ""
    for ch in run:
        if ch in ZH_DIGITS and previous in ZH_DIGITS and previous not in "零〇":
            return None
        previous = ch
    return zh_value(run)


_ZH_TOKEN = re.compile(rf"(?P<pct>百分之(?P<pr>[{_ZH_CHARS}]+))|(?P<idiom>{ZH_IDIOMS.pattern})"
                       rf"|(?P<run>[{_ZH_CHARS}]+)")
_PERCENT_WORD = re.compile(r"(\d+(?:\.\d+)?)\s*(?:percent|per\s+cent|pct)\b", re.IGNORECASE)
_THOUSANDS = re.compile(r"(\d+(?:\.\d+)?)\s*[kK]\b")
_DOLLAR_WORD = re.compile(r"(?<![\d$,.])(\d[\d,]*(?:\.\d+)?)\s*(?:dollars?\b|usd\b|美元|美金)",
                          re.IGNORECASE)


def _digits(value: int | None, original: str, least: int = 2) -> str:
    return original if value is None or value < least else str(value)


def _k(m: re.Match) -> str:
    value = float(m.group(1)) * 1000
    return str(int(value)) if value == int(value) else m.group(0)


def with_digits(text: str, *, ones: bool = False) -> str:
    """`text` with number words turned into digits, "N percent" / "百分之N"
    into "N%", "N dollars" / "N美元" into "$N" and "5k" into 5000. Values 0
    and 1 and runs that are not one clear number stay as they were;
    `ones=True` turns a 1 into a digit too (a horizon: "one year", "一年")."""
    text = str(text)
    least = 1 if ones else 2
    text = EN_RUN.sub(lambda m: _digits(en_strict(m.group(0)), m.group(0), least), text)

    def zh(m: re.Match) -> str:
        if m.group("pct"):
            value = zh_strict(m.group("pr"))
            return f"{value}%" if value is not None else m.group(0)
        if m.group("idiom"):
            return m.group(0)
        return _digits(zh_strict(m.group("run")), m.group(0), least)

    text = _ZH_TOKEN.sub(zh, text)
    text = _PERCENT_WORD.sub(r"\1%", text)
    text = _THOUSANDS.sub(_k, text)
    return _DOLLAR_WORD.sub(r"$\1", text)

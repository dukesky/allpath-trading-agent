"""The timeline, version list and memory changes in the owner's words.

The tables keep ids, status codes, rule conditions and log reasons as they
were written: the agent, the research exports and the tests read those.
This module only says what one of them means on a page ("Stop loss fired,
NVDA" for `nvda-ai-infra / stop-loss`). Nothing here is stored or sent to
the model.
"""

from __future__ import annotations

import functools
import re
import sqlite3
from datetime import date

import yaml

from allpath_trade.web.card_words import DECIDES, action_words, label, rule_ids

_MEMORY_ACTIONS = {"add": "The agent noted", "replace": "The agent updated a note",
                   "remove": "The agent removed a note", "owner_edit": "You edited a memory",
                   "owner_forget": "You removed a memory"}
_ORDER_STATE = {"submitted": "sent", "filled": "filled", "partially_filled": "partly filled",
                "canceled": "cancelled", "expired": "expired unfilled",
                "rejected": "not placed", "error": "not placed"}
_NOTE_FROM = {"breaker": "Drawdown breaker", "options_sweep": "Expiring options closed",
              "sentinel_rearm": "Rule watching again", "consolidator": "Memory tidied up",
              "reflection_auto_apply": "Nightly review", "revision_lifecycle": "Proposals expired"}
_REASONS = (
    (re.compile(r"^who decides: changed from (\w+) to (\w+) by the owner in the web app$"),
     lambda m: f"You changed who decides from \"{DECIDES.get(m[1], m[1])}\" to "
               f"\"{DECIDES.get(m[2], m[2])}\""),
    (re.compile(r"^status changed to active via web$"), lambda m: "You switched it on"),
    (re.compile(r"^status changed to paused via web$"), lambda m: "You paused it"),
    (re.compile(r"^notify_email toggled via web$"), lambda m: "You changed its notifications"),
    (re.compile(r"^chat proposal approved via web$"),
     lambda m: "You approved a change from your chat"),
    (re.compile(r"^reflection revision approved via web$"),
     lambda m: "You approved a change from the nightly review"),
    (re.compile(r"^follows regime human$"),
     lambda m: "Set to \"Ask me each time\", like every strategy on this account"),
    (re.compile(r"^regime (\w+) \(set by .+\)$"),
     lambda m: "Changed with the approval mode of the whole account"),
    (re.compile(r"^drawdown breaker: ([\d.]+%) below peak ([\d.]+)$"),
     lambda m: f"The drawdown breaker set it to \"Ask me each time\": the account was {m[1]} "
               "below its peak"),
)


def reason_words(reason: object) -> str:
    """Why a strategy version was saved; a reason in the agent's or the
    owner's own words stays as it is."""
    text = str(reason or "").strip()
    for pattern, said in _REASONS:
        if (m := pattern.match(text)) is not None:
            return said(m)
    return text


def order_state(status: object, filled_qty: object = None, price: object = None) -> str:
    """What became of an order: `partly filled: 4 shares at $187.20; the
    rest was cancelled`."""
    from allpath_trade.web.approval_result import cancelled_rest, fill_words

    if cancelled_rest(status, filled_qty):
        fill = fill_words(filled_qty, price)
        return f"partly filled{': ' + fill if fill else ''}; the rest was cancelled"
    return _ORDER_STATE.get(str(status), str(status or "").replace("_", " "))


@functools.lru_cache(maxsize=512)
def _head(content: str) -> tuple[str, str]:
    try:
        doc = yaml.safe_load(content)
        position = doc.get("position") or {}
        return str(position.get("ticker") or ""), str(doc.get("name") or "")
    except (yaml.YAMLError, AttributeError):
        return "", ""


class Names:
    """What the strategies of one account are about, by id."""

    def __init__(self, conn: sqlite3.Connection, account: str) -> None:
        self._conn, self._account = conn, account
        self._tickers: dict[str, str] | None = None
        self._rules: dict[str, set[str]] | None = None

    def tickers(self) -> dict[str, str]:
        if self._tickers is None:
            found: dict[str, str] = {}
            for r in self._conn.execute(
                    "SELECT strategy_id, ticker FROM pending_reviews WHERE account = ?"
                    " AND kind IN ('order', 'strategy_revision') AND id IN (SELECT MAX(id)"
                    " FROM pending_reviews WHERE account = ? GROUP BY strategy_id)",
                    (self._account, self._account)):
                found[r["strategy_id"]] = r["ticker"]
            for r in self._conn.execute(
                    "SELECT strategy_id, content FROM strategy_versions WHERE id IN (SELECT"
                    " MAX(id) FROM strategy_versions WHERE account = ? GROUP BY strategy_id)",
                    (self._account,)):
                if ticker := _head(r["content"])[0]:
                    found[r["strategy_id"]] = ticker
            self._tickers = {k: v for k, v in found.items() if k and v}
        return self._tickers

    def ticker(self, strategy_id: object) -> str:
        return self.tickers().get(str(strategy_id or ""), "")

    def strategy(self, strategy_id: object) -> str:
        """`NVDA strategy`; the id itself only when nothing says what it is."""
        ticker = self.ticker(strategy_id)
        return f"{ticker} strategy" if ticker else f"strategy {strategy_id}"

    def rules(self) -> dict[str, set[str]]:
        """The rule ids each strategy has ever had."""
        if self._rules is None:
            self._rules = {}
            for r in self._conn.execute(
                    "SELECT strategy_id, rule_id FROM rule_fires WHERE account = ?"
                    " UNION SELECT strategy_id, rule_id FROM pending_reviews WHERE account = ?"
                    " AND kind IN ('order', 'option_order')", (self._account, self._account)):
                self._rules.setdefault(r["strategy_id"], set()).add(r["rule_id"])
            for r in self._conn.execute(
                    "SELECT strategy_id, content FROM strategy_versions WHERE account = ?",
                    (self._account,)):
                self._rules.setdefault(r["strategy_id"], set()).update(rule_ids(r["content"]))
        return self._rules

    def plain(self, text: object) -> str:
        """A log line with `strategy-id/rule-id` and strategy ids replaced."""
        out = self.prose(text)
        return out[:1].upper() + out[1:]

    def prose(self, text: object) -> str:
        """The same for longer text, such as a nightly review."""
        out = str(text or "")
        for sid in sorted(self.tickers(), key=len, reverse=True):
            if sid not in out:
                continue
            # `nvda-ai-infra / stop-loss`: spaced only when it is a rule of it
            known = "|".join(re.escape(x) for x in sorted(
                self.rules().get(sid, ()), key=len, reverse=True) if x)
            out = re.sub(rf"`({re.escape(sid)}(?:\s*/\s*[\w-]+)?)`", r"\1", out)
            if known:
                out = re.sub(rf"(?<![\w/-]){re.escape(sid)}\s+/\s+({known})(?![\w-])",
                             rf"{sid}/\1", out)
            edge = rf"(?<![\w/-]){re.escape(sid)}"
            out = re.sub(rf"{edge}/([A-Za-z0-9][\w-]*)",
                         lambda m, s=sid: f"{label(m[1])} on {self.ticker(s)}", out)
            out = re.sub(rf"(?:\b[Tt]he )?(?:\b[Ss]trategy )?{edge}(?![\w-])(?: strategy\b)?",
                         f"the {self.strategy(sid)}", out)
        return out


def memory_place(names: Names, layer: str, key: object) -> str:
    """Which memory a change was in: `about you`, `about NVDA`."""
    if layer == "profile":
        return "about you"
    if layer == "stock":
        return f"about {key}"
    if layer == "strategy":
        return f"about your {names.strategy(key)}"
    return f"lesson \"{label(key)}\""


def memory_title(names: Names, action: str, layer: str, key: object) -> str:
    said = _MEMORY_ACTIONS.get(action, "The agent changed a note")
    place = memory_place(names, layer, key)
    if action == "add" and layer == "lesson":
        return f"The agent noted a {place}"
    if action == "add":
        return f"{said} something {place}"
    return f"{said}, {place}"


def what_words(action: object, ticker: object) -> str:
    """A rule's action on one stock: `Buy $2,000 of NVDA`."""
    text = action_words(action)
    text = text[:1].upper() + text[1:]
    m = re.match(r"^(Buy|Sell) (\S+)$", text)
    if m is None:
        return f"{text}, {ticker}"
    size = m[2]
    if size == "all":
        return f"{m[1]} all {ticker}"
    if re.fullmatch(r"[\d,]+(?:\.\d+)?", size):
        return f"{m[1]} {size} {'share' if size == '1' else 'shares'} of {ticker}"
    return f"{m[1]} {size} of {ticker}"


def event_title(names: Names, ev: dict) -> str:
    """The event's title for a page; its stored-form `title` stays."""
    kind = ev["kind"]
    about = ev.get("ticker") or names.ticker(ev.get("strategy_id"))
    if kind == "rule_fire":
        where = about or names.strategy(ev.get("strategy_id"))
        return f"{label(ev.get('rule_id'))} rule fired, {where}"
    if kind == "strategy_version":
        said = names.strategy(ev.get("strategy_id"))
        said = said[:1].upper() + said[1:]
        # Who decides, pausing and the like save a row and keep the number.
        return f"{said} changed" if ev.get("same_version") else f"{said} saved, version {ev['version']}"
    if kind == "report":
        day = date.fromisoformat(ev["report_date"])
        failed = "" if ev["title"].endswith(ev["report_date"]) else ", not finished"
        return f"Nightly review for {day:%b} {day.day}{failed}"
    if kind == "memory":
        return memory_title(names, ev["memory_action"], ev["memory_layer"], ev["memory_key"])
    if kind == "order":
        state = "stopped by the safety limits" if ev.get("stopped") else order_state(
            ev["status"], ev.get("filled_qty"), ev.get("filled_price"))
        return f"{ev['what']}, {state}"
    if kind == "observation":
        return _NOTE_FROM.get(ev["note_from"], label(ev["note_from"]))
    if kind in ("review_created", "review_resolved") and ev.get("what"):
        lead = ev["decided"] if kind == "review_resolved" else "Proposed"
        return f"{lead}: {ev['what'][:1].lower()}{ev['what'][1:]}" \
            if ev["review_kind"] == "strategy_revision" else f"{lead}: {ev['what']}"
    return ev["title"]

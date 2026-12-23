from __future__ import annotations

from pathlib import Path

from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from allpath_trade.llm.health import friendly_llm_notice
from allpath_trade.rule_words import rule_words
from allpath_trade.web import card_words
from allpath_trade.web import format as fmt
from allpath_trade.web.markdown import render_markdown

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["money"] = fmt.money
templates.env.filters["pct"] = fmt.pct
templates.env.filters["ago"] = fmt.ago
templates.env.filters["is_recent_submission"] = fmt.is_recent_submission
templates.env.filters["horizon_label"] = fmt.horizon_label
templates.env.filters["thesis_excerpt"] = fmt.thesis_excerpt
templates.env.filters["rule_words"] = rule_words
templates.env.globals["rule_sentence"] = card_words.rule_sentence
templates.env.filters["label"] = card_words.label
templates.env.globals["card_headline"] = card_words.headline
templates.env.globals["ledger_rows"] = card_words.ledger_rows
templates.env.globals["say_card"] = {"auto": card_words.AUTO, "unwatched": card_words.UNWATCHED,
                                     "stale": card_words.STALE,
                                     "stale_ledger": card_words.STALE_LEDGER,
                                     "draft": card_words.DRAFT_NOTE}


def _long_date(day: str | None) -> str:
    """`2026-12-22` as `Tuesday, December 22`; anything else unchanged."""
    from datetime import date

    from allpath_trade.scheduler import today_et_date

    try:
        d = date.fromisoformat(str(day or ""))
    except ValueError:
        return str(day or "")
    year = "" if d.year == int(today_et_date()[:4]) else f", {d.year}"
    return f"{d:%A}, {d:%B} {d.day}{year}"


templates.env.filters["long_date"] = _long_date


def _local_date(ts: str | None) -> str:
    """A stored UTC timestamp as the date the app shows everywhere else
    (US/Eastern, the timeline's `et_date`): a plan edit made at 19:30 on
    the 19th reads 2026-12-19, not the UTC 2026-12-20."""
    from allpath_trade.web.timeline import et_date_of

    return et_date_of(ts) or str(ts or "")[:10]


templates.env.filters["local_date"] = _local_date


def _md(text: str) -> Markup:
    # One of exactly two sanctioned `Markup(...)` call sites in this
    # codebase (see `_svg` below for the other) -- every other phase's
    # review confirmed zero `|safe`/`Markup` usage anywhere else. Scoped as
    # tightly as possible: `render_markdown` itself does the escaping (its
    # very first operation is `markupsafe.escape` on the raw input -- see
    # allpath_trade/web/markdown.py) and only ever adds tags from its own
    # fixed literal set, so wrapping its *output* in `Markup` here just
    # tells Jinja "this string's escaping has already been handled, don't
    # escape it again" -- it does not grant the input itself any new power.
    # If you are tempted to add another `|safe` or `Markup(...)` call
    # anywhere else in this codebase, route through `render_markdown`
    # instead of duplicating this exception.
    return Markup(render_markdown(text))


templates.env.filters["md"] = _md

# V2 track C: plain words with the precise term on hover (web/glossary.py,
# templates/_term.html).
from allpath_trade.web import glossary

templates.env.globals["terms"] = glossary.TERMS
# The plain line shown in place of a stored "(llm error: ...)" notice, or
# None for every other message (llm/health.py).
templates.env.globals["llm_notice"] = friendly_llm_notice
# What a queue row is called on screen ("order card 2", "strategy draft 1"):
# order cards, paused orders and plan edits are numbered separately.
templates.env.globals["kind_words"] = __import__(
    "allpath_trade.web.note_words", fromlist=["KIND_WORDS"]).KIND_WORDS
templates.env.globals["term_tip"] = glossary.tip
# Where a proposal came from, in plain words (the stored value stays as is).
templates.env.globals["source_words"] = glossary.SOURCE_WORDS


def _svg(markup: str) -> Markup:
    # The other of exactly two sanctioned `Markup(...)` call sites (see
    # `_md` above). `web/charts.py`'s `equity_svg` assembles its output
    # purely from formatted Decimal/datetime values -- money-formatted
    # equity figures, computed x/y coordinates -- never from a user- or
    # LLM-authored string, so there is nothing here Jinja's autoescape would
    # ever need to protect against. Do not route arbitrary strings through
    # this filter; if the source isn't `equity_svg` (or another function
    # with the same "numbers only" guarantee), it doesn't belong here.
    return Markup(markup)


templates.env.filters["svg"] = _svg

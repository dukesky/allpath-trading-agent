"""Catch-up (CATCH_UP / SHADOW_CATCH_UP), V2 track B4.

The app remembers when the owner last engaged with an account: a Telegram
message, or a tap on one of its cards (the web side is recorded by track A
under the same `app_state` key, `last_seen:{account}`, a tz-aware ISO
timestamp; with this flag on the web goes through `record` here too, and
an absence is caught up on once across the web, Telegram and the brief). After more than AWAY_HOURS away,
the next daily brief, or the bot's first answer on Telegram, opens with
"Since you last looked (N days): ..." -- counted from that exact moment.

It is shown once per absence: coming back records the absence first
(`catch_up_since:{account}`) so a card tap does not swallow it, and once a
message carrying it was sent the marker is cleared and the covered
`last_seen` is remembered (`catch_up_shown:{account}`), so the next night's
brief does not repeat it. With the flag off nothing is recorded or added."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from allpath_trade import i18n
from allpath_trade.config import account_flag

FLAG = "catch_up"
KEY = "last_seen:{account}"
PENDING_KEY = "catch_up_since:{account}"
SHOWN_KEY = "catch_up_shown:{account}"
AWAY_HOURS = 36
MAX_DAYS = 14

i18n.register({
    "Since you last looked (1 day): ": "自你上次查看以来（1 天）：",
    "Since you last looked ({days} days): ": "自你上次查看以来（{days} 天）：",
    "Since you last looked (over {days} days; showing the last {days}): ":
        "自你上次查看以来（超过 {days} 天，以下为最近 {days} 天）：",
    "1 rule fired": "1 条规则触发", "{n} rules fired": "{n} 条规则触发",
    "1 trade ({what})": "1 笔交易（{what}）", "{n} trades ({what})": "{n} 笔交易（{what}）",
    "no trades": "没有交易",
    "1 proposal expired unanswered": "1 项提案未回复已过期",
    "{n} proposals expired unanswered": "{n} 项提案未回复已过期",
    "1 strategy change proposed": "提出了 1 项策略修改",
    "{n} strategy changes proposed": "提出了 {n} 项策略修改",
    "Lessons: {text}": "经验：{text}",
    "Waiting for you now: {items}.": "现在等你处理：{items}。",
    "Nothing is waiting for you now.": "现在没有等你处理的事项。",
})


def _now(now: datetime | None) -> datetime:
    now = now or datetime.now(UTC)
    return now if now.tzinfo else now.replace(tzinfo=UTC)


def _parse(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    try:
        # ISO only, like the web side's `parse_ts`: both read the same key.
        return _now(datetime.fromisoformat(text))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def enabled(settings: Any, account: str) -> bool:
    try:
        return account_flag(settings, FLAG, account)
    except Exception:  # noqa: BLE001
        return False


def _get(app_state: Any, key: str) -> Any:
    try:
        return app_state.get(key)
    except Exception:  # noqa: BLE001
        return None


def last_seen(app_state: Any, account: str) -> datetime | None:
    return _parse(_get(app_state, KEY.format(account=account)))


def away_since(app_state: Any, settings: Any, account: str,
               now: datetime | None = None) -> datetime | None:
    """The start of an absence not yet caught up on, or None (flag off,
    never recorded, recent, or already shown)."""
    if not enabled(settings, account):
        return None
    pending = _parse(_get(app_state, PENDING_KEY.format(account=account)))
    if pending is not None:
        return pending
    raw = _get(app_state, KEY.format(account=account))
    seen = _parse(raw)
    if seen is None or _now(now) - seen <= timedelta(hours=AWAY_HOURS):
        return None
    shown = _parse(_get(app_state, SHOWN_KEY.format(account=account)))
    if shown is not None and shown == seen:
        return None  # this absence was already caught up on (the brief showed it)
    return seen


def record(app_state: Any, settings: Any, account: str, now: datetime | None = None) -> None:
    """The owner engaged with `account` now (flag on only). An absence not
    yet caught up on is kept (PENDING_KEY) before last_seen moves."""
    if not enabled(settings, account):
        return
    try:
        since = away_since(app_state, settings, account, now)
        if since is not None:
            app_state.set(PENDING_KEY.format(account=account), since.isoformat())
        app_state.set(KEY.format(account=account), _now(now).astimezone(UTC).isoformat())
    except Exception as exc:  # noqa: BLE001 — bookkeeping only
        print(f"[catch-up] could not record last_seen for {account}: {exc}", file=sys.stderr)


def mark_shown(app_state: Any, account: str, since: datetime) -> None:
    """A message carrying the catch-up for the absence that began at
    `since` was delivered: remember that absence, not the current last_seen,
    so the NEXT absence is caught up on again."""
    try:
        app_state.delete(PENDING_KEY.format(account=account))
        app_state.set(SHOWN_KEY.format(account=account), since.astimezone(UTC).isoformat())
    except Exception as exc:  # noqa: BLE001
        print(f"[catch-up] could not mark shown for {account}: {exc}", file=sys.stderr)


def _pl(t: Any, n: int, one: str, many: str, **kw: Any) -> str:
    return t(one, **kw) if n == 1 else t(many, n=n, **kw)


def summary(bundle: Any, since: datetime, *, now: datetime | None = None,
            lang: str | None = None) -> str:
    """One paragraph covering everything from `since` (at most MAX_DAYS
    back) to now."""
    from allpath_trade.day_brief import _lesson, _trade_what, _what, punct

    lang = lang or i18n.of(bundle.queue)
    now = _now(now)
    days = max(1, round((now - since).total_seconds() / 86400))
    start = max(since, now - timedelta(days=MAX_DAYS))
    s, e = start.astimezone(UTC).isoformat(), now.astimezone(UTC).isoformat()
    conn, account = bundle.conn, bundle.account

    def rows(sql: str) -> list[dict]:
        return [dict(r) for r in conn.execute(sql, (account, s, e))]

    fires = rows("SELECT id FROM rule_fires WHERE account=? AND ts >= ? AND ts < ?")
    trades = rows("SELECT ticker, side, qty, notional FROM trades WHERE account=? AND ts >= ?"
                  " AND ts < ? AND status IN ('filled', 'partially_filled') ORDER BY id DESC")
    revisions = rows("SELECT id FROM pending_reviews WHERE account=? AND ts >= ? AND ts < ?"
                     " AND kind='strategy_revision' AND status != 'superseded'"
                     " AND (resolved_by IS NULL OR resolved_by != 'agent')")
    expired = rows("SELECT id FROM pending_reviews WHERE account=? AND resolved_ts >= ?"
                   " AND resolved_ts < ? AND status='expired'")
    lesson = _lesson(conn, account, s, e)
    t = lambda _s, **kw: i18n.tr(lang, _s, **kw)
    sep, end, _op, _cp = punct(lang)
    space = "" if lang == "zh" else " "
    facts = []
    if fires:
        facts.append(_pl(t, len(fires), "1 rule fired", "{n} rules fired"))
    if trades:
        shown = ", ".join(_trade_what(x, lang) for x in trades[:3])
        facts.append(_pl(t, len(trades), "1 trade ({what})", "{n} trades ({what})", what=shown))
    else:
        facts.append(t("no trades"))
    if revisions:
        facts.append(_pl(t, len(revisions), "1 strategy change proposed",
                         "{n} strategy changes proposed"))
    if expired:
        facts.append(_pl(t, len(expired), "1 proposal expired unanswered",
                         "{n} proposals expired unanswered"))
    if days > MAX_DAYS:
        head = t("Since you last looked (over {days} days; showing the last {days}): ",
                 days=MAX_DAYS)
    else:
        head = (t("Since you last looked (1 day): ") if days == 1
                else t("Since you last looked ({days} days): ", days=days))
    text = head + sep.join(facts) + end
    waiting = list(reversed(bundle.queue.list()))
    if waiting:
        comma = "、" if lang == "zh" else ", "
        items = comma.join(f"#{int(r['id'])} {_what(dict(r), lang)}" for r in waiting[:3])
        if len(waiting) > 3:
            items += (f"（另 {len(waiting) - 3} 项）" if lang == "zh"
                      else f" (+{len(waiting) - 3})")
        text += space + t("Waiting for you now: {items}.", items=items)
    else:
        text += space + t("Nothing is waiting for you now.")
    if lesson:
        text += space + t("Lessons: {text}", text=lesson)
    return text


def prefix_brief(components: Any, account: str, brief: dict, text: str,
                 now: datetime | None = None) -> tuple[str, datetime | None]:
    """The daily brief, opened with the catch-up paragraph when the owner has
    an absence not yet caught up on (flag on). The caller calls `mark_shown`
    once the brief was delivered."""
    since = away_since(components.app_state, components.settings, account, now)
    if since is None:
        return text, None
    try:
        return summary(components.accounts[account], since, now=now) + "\n\n" + text, since
    except Exception as exc:  # noqa: BLE001 — the brief goes out without it
        print(f"[catch-up] brief prefix failed for {account}: {exc}", file=sys.stderr)
        return text, None


def on_owner_message(poller: Any, account: str, chat_id: str,
                     now: datetime | None = None) -> None:
    """Before the bot answers a Telegram message: after an absence not yet
    caught up on, send the catch-up first; record this engagement either
    way. Flag off: nothing."""
    components = poller.holder.get()
    settings = getattr(components, "settings", None)
    if not enabled(settings, account):
        return
    since = away_since(components.app_state, settings, account, now)
    record(components.app_state, settings, account, now)
    if since is None:
        return
    try:
        from allpath_trade.notify.events import _prefix
        from allpath_trade.web.markdown import to_telegram_html

        bundle = components.accounts[account]
        if poller.api.send_message(chat_id, to_telegram_html(
                _prefix(account) + summary(bundle, since, now=now))):
            mark_shown(components.app_state, account, since)
    except Exception as exc:  # noqa: BLE001 — never block the answer
        print(f"[catch-up] message failed for {account}: {exc}", file=sys.stderr)

"""An invented mirrored account for the morning note: real components, a
fake price feed, a fake Telegram and a settable clock. Tickers, prices and
sizes are made up."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from allpath_trade import morning_note, repeat_rules, sentinel
from allpath_trade.app import build_components
from allpath_trade.config import Settings
from allpath_trade.shadow_options import occ_symbol
from allpath_trade.store.app_state import AppState
from allpath_trade.store.asks import AskStore, QuietStore
from allpath_trade.store.views import ViewStore
from allpath_trade.telegram import TelegramPoller
from tests.habit_world import Data
from tests.test_telegram_poller import WEB_TOKEN, FakeChatService, FakeTelegramAPI, pair

NOW = datetime(2026, 12, 8, 14, 5, tzinfo=UTC)  # Tuesday, 09:05 in New York
CHAT = 111

PLAN = """
name: "{ticker} plan"
status: active
authorization: {auth}
thesis: "Own it while orders grow."
horizon: long
position: {{ticker: {ticker}, target_weight: 10%, max_weight: {cap}}}
rules:
{rules}
review: {{cadence: daily, invalidation: "Two weak quarters"}}
"""


def plan(ticker, *rules, auth="confirm", cap="30%") -> str:
    lines = [f'  - {{id: {i}, type: {t}, condition: "{c}", action: "{a}"{extra}}}'
             for i, t, c, a, extra in ((*r, "")[:5] for r in rules)]
    return PLAN.format(ticker=ticker, auth=auth, cap=cap, rules="\n".join(lines))


DIP_RULE = ("dip", "hard", "price <= 225", "buy $1000", ", rearm: 1h")
FAR = ("far", "hard", "price > 900", "sell all")


class NoteAPI(FakeTelegramAPI):
    """FakeTelegramAPI that also numbers and edits messages."""

    def __init__(self) -> None:
        super().__init__()
        self.next_id, self.fail = 500, False
        self.notes: dict[int, list[tuple[str, dict]]] = {}

    def send_message_id(self, chat_id, html, reply_markup=None):
        if self.fail:
            return None
        self.next_id += 1
        self.notes[self.next_id] = [(html, reply_markup)]
        return self.next_id

    def edit_message_text(self, chat_id, message_id, html, reply_markup=None):
        self.notes[message_id].append((html, reply_markup))
        return True


class Morning:
    def __init__(self, tmp_path, monkeypatch, *, lang="en", strategies=None, **flags) -> None:
        self.now = NOW
        self.data = Data()
        self.data.today = NOW.date()
        self.conn = None
        settings = Settings(_env_file=None, **{
            "db_path": tmp_path / "t.db", "strategies_dir": tmp_path / "strategies",
            "memory_dir": tmp_path / "memory", "web_token": WEB_TOKEN,
            "telegram_bot_token": "fake", "shadow_agent_language": lang,
            "shadow_morning_note": True, "practice_mode": True, **flags})
        folder = tmp_path / "strategies" / "shadow"
        folder.mkdir(parents=True)
        for sid, text in (strategies or {}).items():
            (folder / f"{sid}.yaml").write_text(text)
        self.api = NoteAPI()
        monkeypatch.setattr("allpath_trade.telegram.TelegramAPI", lambda token: self.api)
        monkeypatch.setattr("allpath_trade.notify.dispatch.TelegramAPI", lambda token: self.api,
                            raising=False)
        monkeypatch.setattr(morning_note, "_now", lambda: self.now)
        monkeypatch.setattr(repeat_rules, "_now", lambda: self.now)
        monkeypatch.setattr(sentinel, "_now", lambda: self.now)
        self.components = build_components(settings, data=self.data)
        self.bundle = self.components.accounts["shadow"]
        self.conn, self.queue = self.bundle.conn, self.bundle.queue
        self.ledger, self.sentinel = self.bundle.broker, self.bundle.sentinel
        self.app_state = AppState(self.conn)
        self.asks = AskStore(self.conn, "shadow")
        self.quiet = QuietStore(self.conn, "shadow")
        self.views = ViewStore(self.conn, "shadow")
        pair(self.app_state, CHAT)
        self.chats = {a: FakeChatService(f"{a} reply") for a in ("paper", "shadow")}
        self.poller = TelegramPoller(self.api, self.chats,
                                     SimpleNamespace(get=lambda: self.components),
                                     threading.Event())
        self.ledger.set_cash(Decimal("50000"))

    # -- the account ---------------------------------------------------------

    def hold(self, ticker, qty, cost, price) -> None:
        self.quote(ticker, price)
        self.ledger.set_position(ticker, Decimal(str(qty)), Decimal(str(cost)))

    def quote(self, ticker, price, close=None) -> None:
        self.data.quotes[ticker] = (str(price), str(close or price))

    def closes(self, ticker, before, after, day=None) -> None:
        """The last two daily closes before the note."""
        day = day or (NOW - timedelta(days=1)).date()
        self.data.closes[(ticker, day)] = after
        self.data.closes[(ticker, day - timedelta(days=3 if day.weekday() == 0 else 1))] = before

    def option(self, ticker, strike, days, contracts, cost, mark=None, mark_age=5) -> str:
        symbol = occ_symbol(ticker, "call", strike, (NOW + timedelta(days=days)).date())
        self.ledger.set_option_position(symbol, Decimal(contracts), Decimal(str(cost)),
                                        None if mark is None else Decimal(str(mark)))
        self.conn.execute("UPDATE shadow_option_positions SET last_price_ts = ?"
                          " WHERE symbol = ? AND last_price IS NOT NULL",
                          ((NOW - timedelta(days=mark_age)).isoformat(), symbol))
        self.conn.commit()
        return symbol

    def trip(self, peak="280000", at=None) -> None:
        breaker = self.sentinel.breaker
        self.app_state.set(breaker._peak_key, peak)
        self.app_state.set(breaker._tripped_key, (at or NOW - timedelta(days=30)).isoformat())
        self.app_state.set(breaker._alert_level_key, "0.15")

    def view(self, subject, stance, *, expires_days=30, at=None, source="checkin") -> int:
        return self.views.add(subject=subject, stance=stance, horizon="not stated",
                              conviction="not stated", invalidation="not stated",
                              source=source, expires_days=expires_days,
                              now=at or self.now - timedelta(days=1))

    def rejected(self, sid, rule, ticker, times, *, condition="price <= 225",
                 action="buy $1000", by="owner") -> None:
        for i in range(times):
            ts = (NOW - timedelta(days=10 - i)).isoformat()
            self.conn.execute(
                "INSERT INTO pending_reviews (account, ts, strategy_id, rule_id, ticker,"
                " rule_type, condition, action, snapshot, status, resolved_ts, kind, source,"
                " resolved_by) VALUES ('shadow', ?, ?, ?, ?, 'hard', ?, ?, '{}', 'rejected', ?,"
                " 'order', 'sentinel', ?)", (ts, sid, rule, ticker, condition, action, ts, by))
        self.conn.commit()

    # -- the note ------------------------------------------------------------

    def send(self, at=None):
        """The scheduler tick; the note's (text, buttons) or None."""
        self.now = at or self.now
        morning_note.send_due(self.components, now=self.now,
                              api_factory=lambda token: self.api)
        return self.shown() if self.note.get("message_id") else None

    @property
    def deck(self):
        return morning_note.Deck(self.components, "shadow", self.now)

    @property
    def note(self) -> dict:
        return self.deck.note

    def shown(self) -> tuple[str, list[list[dict]]]:
        html, markup = self.api.notes[self.note["message_id"]][-1]
        return html, markup["inline_keyboard"]

    def text(self) -> str:
        return self.shown()[0]

    def labels(self) -> list[str]:
        return [b["text"] for row in self.shown()[1] for b in row]

    def button(self, label) -> str:
        return next(b["callback_data"] for row in self.shown()[1] for b in row
                    if b["text"].startswith(label))

    def press(self, data, *, message_id=None, user=CHAT, text=""):
        """One tap; the toast."""
        self.poller._handle_update({"update_id": 1, "callback_query": {
            "id": "cb", "data": data, "from": {"id": user},
            "message": {"message_id": message_id or self.note.get("message_id"), "text": text,
                        "chat": {"id": user, "type": "private"}}}})
        return self.api.answered_callbacks[-1][1] if self.api.answered_callbacks else None

    def tap(self, label, **kw):
        return self.press(self.button(label), **kw)

    def ask(self, topic):
        return next((r for r in self.asks.rows() if r["topic"] == topic), None)

    def fire(self):
        """One sentinel pass; the last card's (text, buttons) or None."""
        before = len(self.api.sent_messages)
        report = self.sentinel.run_once()
        assert not report.errors, report.errors
        if len(self.api.sent_messages) == before:
            return None
        return self.api.sent_messages[-1][1], self.api.sent_markups[-1]["inline_keyboard"]

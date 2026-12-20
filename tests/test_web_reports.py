import pytest
from fastapi.testclient import TestClient

from allpath_trade.config import Settings
from allpath_trade.store.conversations import ConversationStore
from allpath_trade.web.app import create_app
from tests.helpers import CONFIGURED_KEYS, assert_english_only
from tests.test_sentinel import FakeBroker


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strategies").mkdir()
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **CONFIGURED_KEYS)
    with TestClient(create_app(settings, broker=FakeBroker())) as c:
        c.post("/login", data={"token": "secret"})
        yield c


def add_report(client, date="2026-08-10", body="REPORT\nbody text", summary="A short summary.",
               conversation_id=None, status="ok"):
    reports = client.app.state.holder.get().reports
    reports.add(date=date, body=body, summary=summary, conversation_id=conversation_id,
               model="opus", tokens_used=100, status=status)


def add_revision(client, date="2026-08-10", strategy_id="s1", status="pending"):
    # `ts` isn't exposed by ReviewQueue.add_strategy_revision (it always
    # stamps "now") -- a proposal-linkage test needs to control which ET
    # date a row belongs to, so it's queued normally and then the `ts`
    # column is overwritten directly, same raw-SQL pattern test_reflect.py
    # already uses for controlling a row's date in these tests.
    c = client.app.state.holder.get()
    (c.strategies.directory / f"{strategy_id}.yaml").write_text(
        "name: S1\nstatus: active\nversion: 1\n"
        "position: {ticker: AAPL, target_weight: 15%}\n"
        "rules:\n  - {id: r1, type: hard, condition: \"price < 100\", action: \"sell all\"}\n")
    rid = c.queue.add_strategy_revision(
        strategy_id=strategy_id, ticker="AAPL",
        old_yaml=(c.strategies.directory / f"{strategy_id}.yaml").read_text(),
        new_yaml="name: S1\nstatus: active\nversion: 2\n"
                 "position: {ticker: AAPL, target_weight: 10%}\n"
                 "rules:\n  - {id: r1, type: hard, condition: \"price < 90\", action: \"sell all\"}\n",
        diff="d", rationale="reflection rationale")
    # A noon ET timestamp keeps this comfortably inside `date` regardless of
    # which UTC offset the test happens to run under.
    c.conn.execute("UPDATE pending_reviews SET ts = ? WHERE id = ?",
                   (f"{date}T16:00:00+00:00", rid))
    c.conn.commit()
    if status != "pending":
        c.conn.execute("UPDATE pending_reviews SET status = ? WHERE id = ?", (status, rid))
        c.conn.commit()
    return rid


def test_list_shows_ok_and_failed_rows(client):
    add_report(client, date="2026-08-10", summary="Everything on plan.")
    add_report(client, date="2026-08-09", status="failed", summary="")
    body = client.get("/reports").text
    assert "2026-08-10" in body and "Everything on plan." in body
    assert "2026-08-09" in body
    assert "failed" in body


def test_list_shows_proposal_count_badge(client):
    add_report(client, date="2026-08-10")
    add_revision(client, date="2026-08-10")
    add_revision(client, date="2026-08-10")
    body = client.get("/reports").text
    assert "2 proposal" in body


def test_list_is_date_desc(client):
    add_report(client, date="2026-08-09")
    add_report(client, date="2026-08-10")
    body = client.get("/reports").text
    assert body.index("2026-08-10") < body.index("2026-08-09")


def test_detail_renders_body_escaped(client):
    add_report(client, date="2026-08-10", body="line one\n<b>bold html</b>\nline two")
    body = client.get("/reports/2026-08-10").text
    assert "<b>bold html</b>" not in body
    assert "&lt;b&gt;bold html&lt;/b&gt;" in body
    assert "line one" in body and "line two" in body


def test_detail_404s_on_missing_date(client):
    r = client.get("/reports/2026-08-10")
    assert r.status_code == 404


def test_detail_404s_on_malformed_date(client):
    r = client.get("/reports/not-a-date")
    assert r.status_code == 404
    r2 = client.get("/reports/..%2f..%2fetc")
    assert r2.status_code in (400, 404)


def test_detail_shows_linked_proposals_with_status(client):
    add_report(client, date="2026-08-10")
    add_revision(client, date="2026-08-10", strategy_id="s1")
    body = client.get("/reports/2026-08-10").text
    assert "s1" in body
    assert "pending" in body.lower()
    assert 'href="/reviews"' in body


def test_transcript_renders_roles_and_tool_lines_and_escapes(client):
    c = client.app.state.holder.get()
    conversations = ConversationStore(c.conn)
    conv_id = conversations.start(kind="reflection")
    conversations.append(conv_id, {"role": "user", "content": "briefing <script>evil()</script>"})
    conversations.append(conv_id, {
        "role": "assistant", "content": "",
        "tool_calls": [{"id": "1", "name": "get_bars", "arguments": {"ticker": "MU", "days": 5}}]})
    conversations.append(conv_id, {"role": "tool", "tool_call_id": "1", "content": "x" * 1500})
    conversations.append(conv_id, {"role": "assistant", "content": "REPORT\n...\nSUMMARY\n..."})

    add_report(client, date="2026-08-10", conversation_id=conv_id)
    body = client.get("/reports/2026-08-10/transcript").text

    assert "<script>evil()</script>" not in body
    assert "&lt;script&gt;evil()&lt;/script&gt;" in body
    assert "get_bars(ticker=MU, days=5)" in body
    assert "→" in body
    assert "result:" in body
    assert "1.5k chars" in body
    assert "x" * 100 not in body  # full tool-result content is never rendered


def test_transcript_404s_on_missing_date(client):
    assert client.get("/reports/2026-08-10/transcript").status_code == 404


def test_transcript_with_no_conversation_renders_empty_state(client):
    add_report(client, date="2026-08-10", conversation_id=None)
    body = client.get("/reports/2026-08-10/transcript").text
    assert "No transcript recorded" in body


def test_reports_pages_are_english_only(client):
    add_report(client, date="2026-08-10", summary="A short summary.")
    add_revision(client, date="2026-08-10")
    assert_english_only(client.get("/reports").text)
    assert_english_only(client.get("/reports/2026-08-10").text)
    assert_english_only(client.get("/reports/2026-08-10/transcript").text)


def test_nav_link_present(client):
    add_report(client)
    # V2 Track A: reports are reached through the Timeline nav item (each
    # report is a day on it); /reports itself still renders.
    body = client.get("/").text
    assert 'href="/timeline"' in body
    assert ">Timeline<" in body
    assert client.get("/reports").status_code == 200


# --- Item 3: date filter bar -------------------------------------------------

def test_date_jump_redirects_straight_to_detail_when_report_exists(client):
    add_report(client, date="2026-08-10")
    r = client.get("/reports?date=2026-08-10", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/reports/2026-08-10"


def test_date_jump_shows_no_report_notice_when_none_exists(client):
    r = client.get("/reports?date=2026-08-11")
    assert r.status_code == 200
    assert "No report for 2026-08-11" in r.text


def test_date_jump_invalid_date_shows_notice_not_500(client):
    r = client.get("/reports?date=not-a-date")
    assert r.status_code == 400
    assert "Invalid date" in r.text


def test_date_jump_path_traversal_attempt_is_rejected_not_500(client):
    r = client.get("/reports?date=..%2f..%2fetc")
    assert r.status_code == 400
    assert "Invalid date" in r.text


def test_range_filter_shows_only_reports_in_range(client):
    add_report(client, date="2026-08-01")
    add_report(client, date="2026-08-10")
    add_report(client, date="2026-08-20")
    body = client.get("/reports?from=2026-08-05&to=2026-08-15").text
    # `<strong>{date}</strong>` is specifically the report-card date, not a
    # chip href -- today's date (fixed by the harness at 2026-08-17) makes
    # the "This month" chip's own href legitimately contain "2026-08-01",
    # so a bare substring check on the full body would false-positive.
    assert "<strong>2026-08-10</strong>" in body
    assert "<strong>2026-08-01</strong>" not in body
    assert "<strong>2026-08-20</strong>" not in body


def test_range_filter_invalid_bound_shows_notice_not_500(client):
    r = client.get("/reports?from=garbage&to=2026-08-15")
    assert r.status_code == 400
    assert "Invalid date range" in r.text


def test_range_filter_open_ended_from_only(client):
    add_report(client, date="2026-08-01")
    add_report(client, date="2026-08-20")
    body = client.get("/reports?from=2026-08-10").text
    assert "<strong>2026-08-20</strong>" in body
    assert "<strong>2026-08-01</strong>" not in body


def test_all_chip_link_present_and_clears_filter(client):
    add_report(client, date="2026-08-10")
    body = client.get("/reports?date=2026-08-11").text
    assert 'href="/reports"' in body


def test_quick_chips_render_today_this_week_this_month_all(client):
    body = client.get("/reports").text
    assert ">Today</a>" in body
    assert ">This week</a>" in body
    assert ">This month</a>" in body
    assert ">All</a>" in body


def test_date_filter_pages_are_english_only(client):
    add_report(client, date="2026-08-10")
    assert_english_only(client.get("/reports").text)
    assert_english_only(client.get("/reports?date=2026-08-11").text)
    assert_english_only(client.get("/reports?date=not-a-date").text)
    assert_english_only(client.get("/reports?from=2026-08-01&to=2026-08-15").text)


# --- Minor 9: from > to is swapped (lenient), and an empty filtered range
# gets its own notice instead of the fresh-install copy --------------------

def test_range_filter_from_after_to_is_swapped_not_rejected(client):
    add_report(client, date="2026-08-10")
    r = client.get("/reports?from=2026-08-15&to=2026-08-01")
    assert r.status_code == 200
    assert "<strong>2026-08-10</strong>" in r.text
    assert "Invalid date range" not in r.text


def test_range_filter_empty_result_shows_range_notice_not_new_user_copy(client):
    add_report(client, date="2026-08-10")
    body = client.get("/reports?from=2026-01-01&to=2026-01-31").text
    assert "No reports between 2026-01-01 and 2026-01-31" in body
    assert "No reports yet" not in body


def test_range_filter_open_ended_empty_result_shows_directional_notice(client):
    add_report(client, date="2026-08-01")
    body = client.get("/reports?from=2026-09-01").text
    assert "No reports on or after 2026-09-01" in body
    assert "No reports yet" not in body


# --- Minor 10: _DATE_RE only matches ASCII digits --------------------------

def test_date_re_matches_only_ascii_digits():
    from allpath_trade.web.routes.reports import _DATE_RE
    assert _DATE_RE.match("2026-08-17")
    # Arabic-Indic digits -- Python's bare `\d` matches these too without
    # `re.ASCII`, which would let a string that merely *looks* like
    # `YYYY-MM-DD` through this gate.
    assert _DATE_RE.match("٢٠٢٦-٠٨-١٧") is None


def test_reports_page_shows_regime_mismatch_banner(client):
    from allpath_trade.regime import regime_key
    c = client.app.state.holder.get()
    c.app_state.set(regime_key("paper"), "auto")
    (c.strategies.directory / "drifted.yaml").write_text(
        'name: "drifted"\nstatus: active\nauthorization: confirm\n'
        "position: {ticker: AAPL, target_weight: 10%}\n"
        'rules:\n  - {id: r1, type: hard, condition: "price < 100", action: "sell all"}\n')
    body = client.get("/reports").text
    assert "Regime mismatch: drifted do not match the auto regime." in body
    assert "Autonomous" in body


def test_reports_page_has_no_banner_without_mismatch(client):
    assert "Regime mismatch" not in client.get("/reports").text

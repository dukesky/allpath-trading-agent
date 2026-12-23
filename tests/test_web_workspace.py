"""V2 Track A, milestone A4: the strategy workspace, Pending wording, nav."""

from __future__ import annotations

from tests.helpers import assert_english_only


def test_workspace_renders_with_lifecycle_controls(demo_client):
    r = demo_client.get("/strategies/nvda-ai-infra")
    assert r.status_code == 200
    html = r.text
    assert "workspace.js" in html and 'data-strategy="nvda-ai-infra"' in html
    assert 'action="/strategies/nvda-ai-infra/status"' in html and 'value="paused"' in html
    assert 'action="/strategies/nvda-ai-infra/notify-email"' in html
    assert "/strategies/nvda-ai-infra/classic" in html
    assert_english_only(html)


def test_draft_strategy_offers_activate_only(demo_client):
    html = demo_client.get("/strategies/msft-dip-buyer").text
    assert 'value="active"' in html and ">Activate<" in html and 'value="paused"' not in html


def test_workspace_unknown_strategy_404s_in_chrome(demo_client):
    r = demo_client.get("/strategies/nope")
    assert r.status_code == 404 and 'class="v-nav"' in r.text
    assert demo_client.get("/strategies/..evil").status_code == 404


def test_lifecycle_posts_land_back_on_the_workspace(demo_client):
    r = demo_client.post("/strategies/nvda-ai-infra/notify-email", follow_redirects=False)
    assert r.headers["location"] == "/strategies/nvda-ai-infra"
    assert demo_client.get(r.headers["location"]).status_code == 200


def test_classic_detail_still_renders(demo_client):
    r = demo_client.get("/strategies/nvda-ai-infra/classic")
    assert r.status_code == 200 and "add-on-pullback" in r.text


def test_workspace_has_no_direct_strategy_write_path(demo_client):
    # Inline edits go to the agent as a chat message; there is no endpoint
    # that rewrites a threshold. The workspace script only POSTs to /chat.
    js = demo_client.get("/static/workspace.js").text
    assert 'V.api("/chat"' in js
    assert "/revision" not in js and "PUT" not in js


def test_demo_sentinel_line_is_friendly_on_the_classic_dashboard(demo_client):
    assert "The price watcher is off in the demo" in demo_client.get("/dashboard").text


def test_status_buttons_carry_a_complete_confirmation(demo_client):
    # `tojson` writes double quotes: inside a double-quoted attribute they end
    # it early, the script never parses, and the click submits unasked.
    from html.parser import HTMLParser

    seen: list[str] = []

    class Forms(HTMLParser):
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "form" and (a.get("action") or "").endswith("/status"):
                seen.append(a.get("onsubmit") or "")

    for sid in ("nvda-ai-infra", "msft-dip-buyer"):
        Forms().feed(demo_client.get(f"/strategies/{sid}").text)
    assert len(seen) >= 2
    for code in seen:
        assert code.startswith('return confirm("') and code.endswith('")'), code
        assert len(code) > 60  # the consequence is spelled out, not just the verb

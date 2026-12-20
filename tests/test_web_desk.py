"""V2 Track A, milestone A3: the Desk at `/`, the old dashboard at /dashboard."""

from __future__ import annotations

from tests.helpers import assert_english_only


def test_desk_is_home_and_loads_its_script(demo_client):
    r = demo_client.get("/")
    assert r.status_code == 200
    html = r.text
    assert "desk.js" in html and "v2.js" in html and "v2.css" in html
    for pane in ('data-pane="book"', 'data-pane="chart"', 'data-pane="pending"', 'data-pane="chat"'):
        assert pane in html
    assert 'data-tabbtn="pending"' in html  # phone tab bar
    assert_english_only(html)


def test_desk_shell_carries_no_account_data(demo_client):
    # Every figure on the Desk comes from the API (a phone client draws the
    # same screen); the shell itself has no prices or positions in it.
    html = demo_client.get("/").text
    assert "212.40" not in html and "$101" not in html


def test_classic_dashboard_still_renders(demo_client):
    r = demo_client.get("/dashboard")
    assert r.status_code == 200 and "NVDA" in r.text


def test_static_assets_are_served_and_versioned(demo_client):
    html = demo_client.get("/").text
    for name in ("v2.css", "v2.js", "desk.js"):
        assert f"/static/{name}?v=" in html
        assert demo_client.get(f"/static/{name}").status_code == 200


def test_reduced_nav(demo_client):
    html = demo_client.get("/").text
    nav = html.split('class="v-nav"')[1].split("</nav>")[0]
    labels = [">Desk", ">Timeline<", ">Strategies<", ">Agent<", ">Settings<"]
    for label in labels:
        assert label in nav
    assert ">Reports<" not in nav and ">Chat<" not in nav


def test_regime_chip_hidden_when_unset(demo_client):
    assert "Regime not set" not in demo_client.get("/").text


def test_portfolio_carries_a_friendly_demo_sentinel_line(demo_client):
    s = demo_client.get("/api/v1/portfolio").json()["sentinel"]
    assert s["text"].startswith("The price watcher is off in the demo")


def test_queue_panel_css_keeps_its_strip_and_grows_past_half(demo_client):
    """V2 track C: the "Action needed" panel may take the column's height
    down to the chat's minimum (it was capped at 52%), and its header and
    "Done: ..." strip never shrink into the next card."""
    css = demo_client.get("/static/v2.css").text
    assert ".queue { max-height:calc(100% - 300px);" in css
    assert ".queue > .v-h, .queue > #q-flash { flex:0 0 auto; }" in css
    assert "max-height:52%" not in css

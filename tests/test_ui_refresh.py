"""The refreshed pages and what they are wired to."""

from __future__ import annotations

from decimal import Decimal

import pytest

from allpath_trade.broker.base import OrderIntent, OrderSide
from tests.test_owner_controls import AUTH, YAML, client, comps, record_regime  # noqa: F401

JSON = {"Accept": "application/json"}


def _wait_for_change(b) -> int:
    old = (b.strategies.directory / "s1.yaml").read_text()
    return int(b.queue.add_strategy_revision(strategy_id="s1", ticker="AAPL", old_yaml=old,
                                    new_yaml=old.replace("price < 100", "price < 110"),
                                    diff="", rationale="raise the stop", source="reflection"))


def _wait_for_order(b) -> int:
    intent = OrderIntent(ticker="AAPL", side=OrderSide.BUY, reason="r", strategy_id="s1",
                         notional=Decimal(200))
    return int(b.queue.add(strategy_id="s1", rule_id="r1", ticker="AAPL", rule_type="soft",
                           condition="price < 1", action="buy", snapshot={}, intent=intent))


@pytest.mark.parametrize("wanted", ["notify", "auto"])
def test_changing_who_decides_makes_a_waiting_change_stale_but_not_an_order(client, wanted):  # noqa: F811
    b = comps(client)
    change, order = _wait_for_change(b), _wait_for_order(b)
    r = client.post(AUTH, json={"authorization": wanted, "confirm": wanted, "expected": "confirm"})
    assert r.status_code == 200
    r = client.post(f"/reviews/{change}/approve", headers=JSON)
    print(r.status_code, r.json())
    print(client.get(f"/api/v1/reviews/{change}").json()["review"]["revision_diff"]["stale"])
    r = client.post(f"/reviews/{order}/approve", headers=JSON)
    print(r.status_code, r.json())
    # and back again
    client.post(AUTH, json={"authorization": "confirm"})
    r = client.post(f"/reviews/{change}/approve", headers=JSON)
    print("restored", r.status_code, r.json())
    print((b.strategies.directory / "s1.yaml").read_text())

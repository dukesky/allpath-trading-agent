"""Pending and resolved reviews (`/api/v1/reviews`) -- READ-ONLY.

Approving and rejecting stay exactly where they were: the existing
`POST /reviews/{id}/approve` and `POST /reviews/{id}/reject` form endpoints
(web/routes/reviews.py); approve answers with fields when asked for JSON
(`Accept: application/json`). This module only describes rows, using
the same decoration the Pending page applies (`reviews._decorate` and the
`_attach_*` helpers) so a card on the Desk carries the same diff, price
context, stop warning and staleness flag as the card on /reviews. Each item
names the endpoint that acts on it under `actions`, so a client never has to
build those URLs itself.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from allpath_trade.web.api.common import api_bundle, jsonable
from allpath_trade.web.routes import reviews as reviews_route

router = APIRouter()


def _actions(item: dict) -> dict | None:
    if item["status"] != "pending":
        return None
    rid = item["id"]
    return {"approve": {"method": "POST", "url": f"/reviews/{rid}/approve"},
            "reject": {"method": "POST", "url": f"/reviews/{rid}/reject",
                       "fields": ["note"]}}


def decorated_reviews(c, b, status: str) -> list[dict]:
    settings = getattr(c, "settings", None)
    rows = b.queue.list(None)
    items = [reviews_route._decorate(r, settings) for r in rows]
    if status == "pending":
        items = [i for i in items if i["status"] == "pending"]
        reviews_route._attach_revision_diffs(b, items)
        reviews_route._attach_price_context(c, items)
        reviews_route._attach_fills(b, items)
        reviews_route._attach_stop_warnings(b, items)
    else:
        items = [i for i in items if i["status"] != "pending"][:50]
        reviews_route._attach_revision_diffs(b, items)
    reviews_route._attach_compact(b, settings, items)
    reviews_route._attach_card_notes(c, b, items)
    from allpath_trade import plan_check

    plan_on = plan_check.enabled(b.queue)
    from allpath_trade.rule_words import rule_words

    for item in items:
        item["actions"] = _actions(item)
        _attach_plan_lines(item, plan_on=plan_on)
        # Display only: the rule in plain words for the Desk card (None when
        # it cannot be read with certainty; the card then shows the rule).
        words = rule_words(item.get("condition")) if item.get("kind") == "order" else None
        if words:
            item["condition_words"] = words
    return jsonable(items)


def _attach_plan_lines(item: dict, *, plan_on: bool = False) -> None:
    """V2 integration: the one-line plan check and the "confirmed after a
    second look" note for the Desk. Both keys exist only when the snapshot
    carries them, i.e. only for an account with PLAN_PROFILE / IMPULSE_GUARD
    on. Web text is English."""
    snap = item.get("snapshot")
    if not isinstance(snap, dict):
        snap = {}
    if plan_on and item.get("kind") == "option_order" and not snap.get("plan_check"):
        from allpath_trade import plan_check

        # No plan check exists for options: one honest line instead of none.
        item["plan_check_line"] = plan_check.options_note("en")
        item["plan_check_verdict"] = "none"
        return
    check = snap.get("plan_check")
    if isinstance(check, dict) and check:
        from allpath_trade import plan_check

        line = plan_check.line(check, "en")
        if line:
            item["plan_check_line"] = line
            item["plan_check_verdict"] = check.get("verdict") or "fits"
    if isinstance(snap.get("cooloff"), dict):
        # Name why it paused (the stored reasons) instead of "it differs
        # from your plan", which read wrong beside "Plan check: fits".
        why = [str(x).replace("the owner's", "your").replace("The owner's", "Your")
               for x in (snap["cooloff"].get("conflicts") or []) if str(x).strip()]
        item["cooloff_note"] = (
            "You confirmed this after a second look"
            + (f" (it paused because: {' '.join(why)})" if why else "")
            + ". It is still yours to approve or reject.")


def _cooloffs(c, account: str, b=None) -> list[dict] | None:
    """Orders paused for a second look (IMPULSE_GUARD), or None when the
    flag is off for this account (the key is then left out)."""
    from allpath_trade.config import account_flag

    if not account_flag(c.settings, "impulse_guard", account):
        return None
    from allpath_trade import impulse_guard

    out = []
    items = impulse_guard.CooloffStore(c.conn, account).open()
    if b is not None:
        # The safety limits would stop it even after "I still want it":
        # the card says so before the button (display only).
        items = impulse_guard.with_safety(items, gate=b.gate, broker=b.broker,
                                          data=c.data, journal=b.journal)
    for k in items:
        out.append({
            "id": k["id"], "ticker": k["ticker"], "side": k["side"],
            "size_label": k["size_label"], "ts": k["ts"], "shown": k["shown"],
            "safety": k.get("safety", ""), "safety_head": k.get("safety_head", ""),
            "actions": {"confirm": {"method": "POST", "url": f"/plan/cooloffs/{k['id']}/confirm"},
                        "drop": {"method": "POST", "url": f"/plan/cooloffs/{k['id']}/drop"}}})
    return out


@router.get("/reviews")
def list_reviews(request: Request, status: str = Query("pending")) -> dict:
    if status not in ("pending", "resolved"):
        raise HTTPException(status_code=400, detail="status must be pending or resolved")
    account, c, b = api_bundle(request)
    items = decorated_reviews(c, b, status)
    body = {"account": account, "status": status, "count": len(items), "reviews": items}
    if status == "pending":
        cooloffs = _cooloffs(c, account, b)
        if cooloffs is not None:
            body["cooloffs"] = jsonable(cooloffs)
    return body


@router.get("/reviews/{review_id}")
def get_review(request: Request, review_id: int) -> dict:
    account, c, b = api_bundle(request)
    for status in ("pending", "resolved"):
        for item in decorated_reviews(c, b, status):
            if item["id"] == review_id:
                body = {"account": account, "review": item}
                if status == "resolved":
                    # What became of an approved order, as of now (a queued
                    # one may have filled since). None for anything else.
                    from allpath_trade.web.approval_result import order_result

                    body["result"] = order_result(b, b.queue.get(review_id))
                return body
    raise HTTPException(status_code=404, detail="review not found")

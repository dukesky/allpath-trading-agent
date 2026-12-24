from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from allpath_trade import card_brief, card_notes, market_hours
from allpath_trade.agent.review import analysis_is_unparseable
from allpath_trade.agent.shadow_tools import current_shadow_state
from allpath_trade.config import account_flag
from allpath_trade.decision_memory import REJECT_REASONS, REJECT_REASONS_FLAG
from allpath_trade.execution import ExecutionError
from allpath_trade.store.reviews import (
    OPTION_MARKET_CLOSED_MESSAGE,
    ReviewError,
    RevisionValidationError,
)
from allpath_trade.web import card_words
from allpath_trade.web.account_ctx import bundle_for
from allpath_trade.web.approval_result import order_result
from allpath_trade.web.deps import components
from allpath_trade.web.routes.dashboard import order_price_context

# `split_diff_rows` is the same server-side diff-pairing helper the in-app
# review card (web/routes/reviews.py -> _review_card.html, via the shared
# _split_diff.html macro) uses to render a strategy_revision's diff --
# reused verbatim (I3) so the approve-link confirm page never invents its
# own escaping/pairing logic for the same content. No import cycle:
# reviews.py never imports approve.py.
from allpath_trade.web.routes.reviews import (
    current_strategy_yaml,
    revision_view,
    split_diff_rows,
)
from allpath_trade.web.templating import templates

router = APIRouter()

# M3: every /a/ response is a one-shot page reached from a notification
# (often over a shared/forwarded link) that must never be cached by an
# intermediary or leak its URL (which embeds the single-use token) via the
# Referer header on an outbound link/asset request.
_SECURITY_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

# Every route here lives under this prefix and is exempt from the normal
# session-cookie auth gate (see web/auth.py's `install_auth`) -- security
# comes instead from the per-review, single-use token these routes require
# and burn on use (ReviewQueue.validate_token/consume_token), not from a
# logged-in session. Nothing here ever calls Executor.execute() directly;
# resolution always goes through the same ReviewQueue.approve/reject the
# in-app /reviews page uses.
PREFIX = "/a"


def _parse_iso(value: object) -> datetime | None:
    """Best-effort parse of a `token_expires_ts`-shaped ISO string. Mirrors
    `ReviewQueue._token_ok`'s own parsing (store/reviews.py) -- anything
    not a parseable ISO string (missing, wrong type, malformed) yields
    `None` rather than raising; a naive result is treated as UTC, same
    convention as `market_hours.is_us_market_open`."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _invalid_page(request: Request) -> HTMLResponse:
    # Deliberately uniform: whether the review id doesn't exist, the token
    # is wrong, expired, already used, or the review is no longer pending,
    # this is the ONLY thing a visitor is ever shown -- no oracle for
    # *why* the link doesn't work. Always HTTP 200 (not 404/403), so the
    # response itself gives away nothing either. M1: this also covers a
    # non-numeric review id in the URL (`/a/abc`) -- see `confirm`/
    # `_resolve` below, which parse it themselves rather than letting
    # FastAPI's own `int` path-converter reject it with a raw 422 that
    # would otherwise be the one distinguishing, stack-revealing response
    # on this whole surface.
    return templates.TemplateResponse(
        request, "approve_invalid.html", {}, headers=_SECURITY_HEADERS)


def _result_page(request: Request, *, ok: bool, message: str,
                 burned: bool = True, account: str | None = None,
                 title: str = "") -> HTMLResponse:
    # `burned` controls the closing hint's claim about the link itself
    # (approve_result.html): true for every normal resolution (the token
    # was consumed on the way in), false only for the M6 case below, where
    # nothing was claimed and the link is deliberately still live.
    #
    # `account` (shadow-dual-active T5): the ROW's own account, shown as a
    # chip so a shadow-account resolution never looks indistinguishable
    # from a paper one on this unauthenticated page -- `None` (the
    # `_invalid_page` uniform-failure case, which never reaches this far)
    # renders no chip at all.
    return templates.TemplateResponse(
        request, "approve_result.html",
        {"ok": ok, "message": message, "burned": burned, "account": account,
         "title": title or ("Done" if ok else "Not completed")},
        headers=_SECURITY_HEADERS)


def _confirm_context(c, row) -> dict:
    """Everything the standalone GET confirmation page needs, built once
    from the validated row -- ticker/side/amount for an order-kind review,
    a simpler revision-shaped summary for a strategy_revision (the link is
    kind-agnostic: both resolve through the same POST routes below), plus
    the shared price context (Part B) reused verbatim from the in-app
    reviews page so the two surfaces never disagree on a number."""
    kind = row["kind"]
    ctx: dict = {
        "review_id": row["id"], "ticker": row["ticker"],
        "condition": row["condition"] if kind == "order" else "",
        "kind": kind, "strategy_id": row["strategy_id"],
        "side": "", "amount_label": "",
        "trigger_price": None, "current_price": None, "price_class": "",
        "day_change_pct": None, "deviation_pct": None, "est_shares": None,
        "market_open": False, "rationale": "", "diff_rows": [],
        "stale": False, "shadow_before": None, "shadow_after": None,
        "agent_recommendation": "", "agent_reasoning": "", "no_analysis": False,
        "no_analysis_reason": "LLM unavailable",
    }
    if kind in ("order", "option_order") and row["source"] != "chat":
        # Ops 2026-11-06: show the review agent's verdict, or say loudly that
        # there is none (the LLM was down and reviews went out blind).
        try:
            analysis = json.loads(row["agent_analysis"]) if row["agent_analysis"] else None
        except (TypeError, ValueError):
            analysis = None
        recommendation = analysis.get("recommendation") if isinstance(analysis, dict) else None
        if analysis_is_unparseable(analysis):
            # TDSC red-team F6: a non-answer is not the agent's "skip".
            ctx["no_analysis"] = True
            ctx["no_analysis_reason"] = "the agent's reply could not be parsed"
        elif recommendation:
            ctx["agent_recommendation"] = str(recommendation)
            ctx["agent_reasoning"] = str(analysis.get("reasoning") or "")
        else:
            ctx["no_analysis"] = True
    if kind == "shadow_edit":
        # shadow-dual-active T6: no order to price and no strategy diff --
        # just the before/after ledger snapshot the tool recorded, rendered
        # by the shared `shadow_before_after` macro (_shadow_diff.html), the
        # same one the in-app review card uses (approve_confirm.html.
        ctx["side"] = "Ledger edit"
        ctx["amount_label"] = row["action"]
        snapshot = json.loads(row["snapshot"]) if row["snapshot"] else {}
        ctx["shadow_before"] = snapshot.get("before")
        ctx["shadow_after"] = snapshot.get("after")
        ctx["shadow_op"] = snapshot.get("op", "")
        # M4: staleness for a shadow_edit confirm page, computed the exact
        # same way `apply_shadow_edit_factory`'s own `_stale_check` will at
        # approval time (`current_shadow_state` is the SAME snapshot lookup
        # the applier uses, extracted so the two can never disagree) --
        # previously this page never told an unauthenticated link visitor
        # their one-click approve was about to fail re-validation, unlike
        # the strategy_revision branch below which already does this.
        current = current_shadow_state(c.broker, snapshot.get("op", ""),
                                       snapshot.get("args", {}))
        ctx["stale"] = current is not None and current != ctx["shadow_before"]
        return ctx
    if kind == "strategy_revision":
        # I3: a revision confirm page has no order to price -- the template
        # gates the whole price/market block on `kind == "order"` (see
        # approve_confirm.html) so it's never rendered here at all, rather
        # than rendering a false "Market closed" line above a Confirm
        # button with no evidence of *what* is being confirmed. Rationale +
        # a diff (not a live re-generate -- see reviews.py's `_revision_diff`
        # docstring for why a resolved-row diff is shown historically; here
        # the row is still pending, but a link visitor has no session to
        # re-check the file against, so the diff shown is built from the
        # proposal's own frozen old_yaml/new_yaml, labelled "Base (at
        # proposal)" in the template rather than "Current" -- honest about
        # what the left column actually is for a visitor with no session)
        # are what a human needs to decide, and are now what's shown
        # instead.
        ctx["side"] = "Strategy revision"
        ctx["amount_label"] = f"Proposed change to {row['strategy_id']}"
        snapshot = json.loads(row["snapshot"]) if row["snapshot"] else {}
        ctx["rationale"] = snapshot.get("rationale", "")
        ctx["diff_rows"] = split_diff_rows(
            snapshot.get("old_yaml", ""), snapshot.get("new_yaml", ""))
        # Minor 4: this route computes staleness too now, the same
        # current-file check `_revision_diff` uses for the in-app card
        # (reviews.py's `current_strategy_yaml`) -- an unauthenticated
        # link visitor has even less context than the in-app user, so
        # silently omitting the warning here (as before) was worse, not
        # better. Doesn't change what `diff_rows` is built from -- still
        # the frozen old_yaml/new_yaml (see the docstring above) -- only
        # whether the warning paragraph renders.
        ctx["stale"] = (current_strategy_yaml(c, row["strategy_id"])
                        != snapshot.get("old_yaml", ""))
        # Same proposer/new-strategy/safety-warning flags the in-app review
        # card computes (reviews.py's revision_view) -- this unauthenticated
        # one-click confirm page is, if anything, the MORE important place
        # to show them: a visitor here may never have seen the in-app card
        # at all.
        ctx.update(revision_view(row["source"], snapshot))
        ctx["summary"] = card_words.summary_lines(
            snapshot.get("old_yaml", ""), snapshot.get("new_yaml", ""),
            is_new=ctx["is_new"], ticker=row["ticker"])
        ctx["diff_left_label"] = ("— (new strategy)" if ctx["is_new"]
                                  else "Base (at proposal)")
        return ctx
    if kind == "option_order":
        # No stock price context: approve_confirm.html gates the price block
        # on kind == "order". The contract is re-picked at approval.
        instruction = json.loads(row["intent"]) if row["intent"] else {}
        snapshot = json.loads(row["snapshot"]) if row["snapshot"] else {}
        preview = snapshot.get("preview")
        if instruction.get("op") == "buy":
            ctx["side"] = f"Buy {instruction.get('right', 'option')}"
            if isinstance(preview, dict):
                ctx["amount_label"] = (
                    f"At trigger: {preview['qty']}x {preview['occ_symbol']} ≈ "
                    f"${Decimal(str(preview['est_premium'])):,.2f} — re-priced at approval")
        else:
            ctx["side"] = "Close options"
            refs = instruction.get("positions_at_trigger", [])
            ctx["amount_label"] = ("At trigger: "
                                   + ", ".join(f"{p['occ_symbol']} x{p['qty']}" for p in refs)
                                   + " — re-checked at approval")
        return ctx

    intent = json.loads(row["intent"]) if row["intent"] else None
    if intent is not None:
        ctx["side"] = intent.get("side", "")
        if intent.get("qty"):
            ctx["amount_label"] = f"{intent['qty']} shares"
        elif intent.get("notional"):
            try:
                ctx["amount_label"] = f"${Decimal(str(intent['notional'])):,.2f}"
            except (InvalidOperation, TypeError):
                ctx["amount_label"] = f"${intent['notional']}"

    snapshot = json.loads(row["snapshot"]) if row["snapshot"] else None
    pc = order_price_context(c.data, row["ticker"], snapshot, intent)
    ctx.update(pc)
    ctx["fills"] = card_words.fills(c.broker, pc["market_open"])
    return ctx


def _parse_review_id(review_id: str) -> int | None:
    # M1: the path param is a plain `str`, parsed here instead of via
    # FastAPI's own `{review_id:int}` converter -- that converter fails a
    # non-numeric segment with a raw 422 JSON error, the one response on
    # this whole surface that would (a) distinguish itself from every other
    # invalid-link case and (b) hand a visitor a bare framework error page.
    # `/a/abc` must land on exactly the same uniform invalid page as a
    # wrong token or an expired one.
    try:
        return int(review_id)
    except ValueError:
        return None


def _bundle_for_review(request: Request, review_id: int):
    """Row-bound resolution for the approve-link surface (shadow-dual-active
    T5, CARRIED from T4's review: "until this task's row-bound lookup
    lands, shadow's approve links... resolve through the paper queue").

    This whole surface is UNAUTHENTICATED (no session cookie -- it's the
    tap-from-notification-link path, exempt from `install_auth`'s gate, see
    that module's docstring) -- there is no browser "current account" to
    speak of here at all, only the review id embedded in the link itself.
    So unlike the in-app pages (which read `account_ctx.bundle(request)`,
    the COOKIE's account), this always locates the row's OWN account via
    `ReviewQueue.locate` (an unscoped, whole-table lookup) and acts through
    THAT account's bundle -- a shadow row's link must resolve against
    shadow's queue/executor regardless of which account's link template
    happened to render it from.

    Returns `None` when the id doesn't exist at all -- callers degrade to
    the same uniform `_invalid_page`/`_result_page` "not processed" outcome
    that a bad token already produces (see this module's own "no oracle"
    design note on `_invalid_page`)."""
    c = components(request)
    located = c.queue.locate(review_id)
    if located is None:
        return None
    account, _row = located
    return bundle_for(c, account)


@router.get(PREFIX + "/{review_id}", response_class=HTMLResponse)
def confirm(request: Request, review_id: str, k: str = "") -> HTMLResponse:
    rid = _parse_review_id(review_id)
    if rid is None:
        return _invalid_page(request)
    b = _bundle_for_review(request, rid)
    if b is None:
        return _invalid_page(request)
    row = b.queue.validate_token(rid, k)
    if row is None:
        return _invalid_page(request)
    context = _confirm_context(b, row)
    card = {**dict(row), "is_new": context.get("is_new")}
    if row["kind"] == "strategy_revision":
        snap = json.loads(row["snapshot"]) if row["snapshot"] else {}
        card["changes"] = context["changes"] = card_words.change_lines(
            snap.get("old_yaml", ""), snap.get("new_yaml", ""), is_new=bool(context.get("is_new")))
    context["headline"] = card_words.headline(card)
    try:
        context["card_notes"] = card_notes.for_card(
            {**card, "snapshot": json.loads(row["snapshot"] or "{}")},
            queue=b.queue, data=components(request).data)
    except Exception as exc:  # noqa: BLE001 — the page renders without them
        print(f"[approve] card notes failed for #{rid}: {exc}", file=sys.stderr)
    context["source"] = row["source"]
    context["reason_text"] = (row["action"] if row["source"] == "chat"
                              and row["kind"] in ("order", "option_order") else "")
    context["token"] = k
    context["account"] = row["account"]
    # Decision brief (CARD_REASON_BRIEF): empty unless the flag is on for
    # the row's account and a brief is stored.
    context["brief"] = card_brief.shown(
        getattr(components(request), "settings", None), row["account"],
        row["decision_brief"])
    # REJECT_REASONS (V2 track B): only with the flag on for the row's
    # account does the page offer a reason and a note with Reject.
    if account_flag(getattr(components(request), "settings", None),
                    REJECT_REASONS_FLAG, row["account"]):
        context["reject_reasons"] = REJECT_REASONS
    return templates.TemplateResponse(
        request, "approve_confirm.html", context, headers=_SECURITY_HEADERS)


def _resolve(request: Request, review_id: str, token: str, *, reject: bool,
             reason: str = "", note: str = "") -> HTMLResponse:
    rid = _parse_review_id(review_id)
    if rid is None:
        return _invalid_page(request)
    b = _bundle_for_review(request, rid)
    if b is None:
        return _invalid_page(request)

    # M6: an order-kind row with no executable intent (a malformed row --
    # legitimate rows always have one, see ReviewQueue.add's caller in
    # sentinel.py) can never succeed either way `approve()` is called: from
    # `_approve_order`'s own guard. That's a real error worth telling the
    # user about honestly, not something to silently swallow -- but it must
    # be caught here, BEFORE the token is burned, specifically so the link
    # doesn't get eaten by an approval that could never have executed
    # anything; a reject, by contrast, never touches intent and is left to
    # proceed normally. Read-only (validate_token, not consume_token) --
    # nothing is claimed or acted on by this check.
    if not reject:
        preview = b.queue.validate_token(rid, token)
        # An order prepared for another broker than the one the agent now
        # trades on can never be approved: say so BEFORE the token is
        # burned, so the same link can still reject it.
        refusal = b.queue.broker_mismatch(preview) if preview is not None else None
        if refusal:
            return _result_page(request, ok=False, burned=False, account=b.account,
                                message=f"Not processed: {refusal}")
        if preview is not None and preview["kind"] == "order" and not preview["intent"]:
            return _result_page(
                request, ok=False, burned=False, account=b.account,
                message=(f"Review #{rid} has no executable order attached; "
                         "nothing was done. Resolve it from the app."))
        if (preview is not None and preview["kind"] == "option_order"
                and not market_hours.is_us_market_open()):
            # I2: this link's token expires TOKEN_TTL_SECONDS (24h) after
            # issue (store/reviews.py) -- option rules only fire during
            # market hours, so an after-close tap usually has less than a
            # day left before the NEXT open, and can easily have already
            # expired by then. Telling every visitor "this link still
            # works during regular hours" was simply false whenever that's
            # the case. Compare the row's own recorded expiry against the
            # next session's open and say which is actually true; the
            # Telegram buttons (nonce only, no expiry) and the Pending page
            # stay usable regardless, so point there when the link itself
            # won't make it.
            expires = _parse_iso(preview["token_expires_ts"])
            next_open = market_hours.next_us_market_open()
            if expires is None or expires < next_open:
                tail = ("This link will have expired by then — approve it "
                         "under Action needed in the app, or from Telegram.")
            else:
                expiry_et = expires.astimezone(market_hours.ET)
                tail = f"This link works until {expiry_et.strftime('%a %H:%M ET')}."
            return _result_page(
                request, ok=False, burned=False, account=b.account,
                message=f"Not processed: {OPTION_MARKET_CLOSED_MESSAGE}. {tail}")

    # Burns the token BEFORE acting (see ReviewQueue.consume_token's
    # docstring for why that ordering specifically matters for the
    # RevisionValidationError case below): whatever happens next, this
    # link is dead the moment it's submitted -- a failed execution must
    # push the user back into the app, not invite a retry via the same link.
    row = b.queue.consume_token(rid, token)
    if row is None:
        return _invalid_page(request)
    review_id = rid

    if reject:
        # REJECT_REASONS: the note and reason are only read when the flag is
        # on for the row's account; off, the call is exactly as before.
        reasons_on = account_flag(getattr(components(request), "settings", None),
                                  REJECT_REASONS_FLAG, b.account)
        note = " ".join(note.split())[:300] if reasons_on else ""
        reason = reason if reasons_on and reason in REJECT_REASONS else ""
        try:
            if note:
                b.queue.reject(review_id, note=note)
            else:
                b.queue.reject(review_id)
        except ReviewError as exc:
            return _result_page(request, ok=False, account=b.account,
                                message=f"Not processed: {exc}")
        if reason or note:
            b.queue.record_reject_reason(review_id, reason or None, note or None)
        return _result_page(request, ok=True, account=b.account,
                            message=f"Rejected #{review_id}.")

    try:
        result = b.queue.approve(review_id)
    except RevisionValidationError as exc:
        # M3: `apply_shadow_edit_factory` raises this exact exception too
        # (see its own docstring) -- a shadow_edit row failing this must
        # say "Ledger change", not "Revision", or the message actively
        # lies about what kind of row this was.
        noun = "Ledger change" if row["kind"] == "shadow_edit" else "Revision"
        return _result_page(
            request, ok=False, account=b.account,
            message=(f"{noun} failed re-validation and was left pending "
                     f"for you to retry or reject in the app: {exc}"))
    except ExecutionError as exc:
        return _result_page(
            request, ok=False, account=b.account,
            message=f"Approved, but execution failed: {exc}")
    except ReviewError as exc:
        return _result_page(request, ok=False, account=b.account,
                            message=f"Not processed: {exc}")

    if row["kind"] == "strategy_revision":
        return _result_page(
            request, ok=True, account=b.account,
            message=f"Revision applied to {row['strategy_id']}.")
    if row["kind"] == "shadow_edit":
        return _result_page(
            request, ok=True, account=b.account,
            message=f"{row['action']} applied to the shadow ledger.")
    if row["kind"] == "option_order":
        if result.submitted:
            return _result_page(request, ok=True, account=b.account,
                                message=f"Approved #{review_id} — {result.summary}")
        return _result_page(
            request, ok=False, account=b.account,
            message=(f"Approved #{review_id}, but no option order was "
                     f"confirmed: {result.summary}"))
    if not result.submitted:
        from allpath_trade import safety_words

        return _result_page(request, ok=False, account=b.account,
                            message=safety_words.blocked_sentence(result.decision.reasons))
    if b.account == "shadow":
        # C3: `ShadowExecutor` wrote a ledger row; it did not route an order
        # anywhere (broker/shadow.py has no brokerage behind it). This is
        # the LAST screen the user sees on the approve-by-link flow -- often
        # on a phone, away from the app -- so it is also the last chance to
        # tell them the trade still needs placing by hand.
        return _result_page(
            request, ok=True, account=b.account,
            message=("Order recorded in your shadow ledger — place it in "
                     "your brokerage now."))
    # What the broker really did, read back from the stored result.
    done = order_result(b, b.queue.get(review_id))
    if done is None:
        return _result_page(request, ok=True, account=b.account, message="Order submitted.")
    titles = {"queued": "Sent, not filled yet", "partially_filled": "Partly filled",
              "refused": "Not placed"}
    return _result_page(request, ok=done["outcome"] not in ("refused", "failed"),
                        account=b.account, message=done["message"],
                        title=titles.get(done["outcome"], ""))


@router.post(PREFIX + "/{review_id}/approve", response_class=HTMLResponse)
def approve(request: Request, review_id: str, k: str = Form("")) -> HTMLResponse:
    return _resolve(request, review_id, k, reject=False)


@router.post(PREFIX + "/{review_id}/reject", response_class=HTMLResponse)
def reject(request: Request, review_id: str, k: str = Form(""),
           reason: str = Form(""), note: str = Form("")) -> HTMLResponse:
    return _resolve(request, review_id, k, reject=True, reason=reason, note=note)

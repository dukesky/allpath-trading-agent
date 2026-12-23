from __future__ import annotations

import re
import secrets
import sys
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from allpath_trade.agent.shadow_tools import (
    full_snapshot,
    parse_shadow_csv,
    preview_import,
)
from allpath_trade.config import (
    Settings,
    describe_validation_error,
    normalize_llm_provider,
)
from allpath_trade.llm.prices import PRICES_UPDATED, estimate_cost
from allpath_trade.llm.providers import PROVIDERS
from allpath_trade.notify import events
from allpath_trade.notify.dispatch import notify_review_queued
from allpath_trade.notify.email import EmailNotifier
from allpath_trade.notify.ntfy import NtfyNotifier
from allpath_trade.scheduler import reschedule_sentinel_job
from allpath_trade.store.app_state import TELEGRAM_CHAT_ID_KEY, TELEGRAM_USER_ID_KEY
from allpath_trade.web import models_catalog
from allpath_trade.web.auth import COOKIE
from allpath_trade.web.format import money
from allpath_trade.web.routes.dashboard import nav_context
from allpath_trade.web.templating import templates

router = APIRouter()

# Plain values: rendered, editable, rewritten on every save.
PLAIN_FIELDS = ["llm_provider", "llm_base_url", "chat_model", "review_model", "memory_model",
                "smtp_host", "smtp_port", "smtp_user", "smtp_from", "notify_to",
                "ntfy_url", "sentinel_interval_minutes", "context_budget_tokens",
                "web_base_url"]

# Checkbox values: a browser omits an unchecked box from the form body
# entirely, so these need explicit "present -> true, absent -> false"
# handling rather than the "only touch what's present" rule PLAIN_FIELDS
# uses -- otherwise they could never be turned off again.
BOOLEAN_FIELDS = ["daily_consolidation", "consolidate_after_chat"]

# Secret values: never rendered back. A blank field means "leave it alone".
SECRET_FIELDS = ["openrouter_api_key", "openai_api_key", "anthropic_api_key",
                 "llm_local_api_key",
                 "alpaca_api_key", "alpaca_secret_key", "smtp_password",
                 "telegram_bot_token"]

# The page's 7 sections, now tabs (see settings.html) -- ordered as they
# appear left-to-right in the tab bar. Keys are also the `#hash` each tab's
# link uses, so the client-side switcher script and this list must agree.
# V2 track C: the things most people touch come first, in everyday words;
# the rest sit behind an "Advanced" toggle (ADVANCED_TABS). The keys are
# unchanged, so every `/settings#<key>` link still lands on its section.
TABS = [
    ("model", "AI model"),
    ("brokerage", "Account"),
    ("telegram", "Telegram"),
    ("email", "Email"),
    ("push", "Phone alerts"),
    ("sentinel", "Price watcher and memory"),
    ("access", "Access"),
    # Read-only -- no fields of its own, so unlike every other tab it has no
    # entries to add to PLAIN_FIELDS/BOOLEAN_FIELDS/SECRET_FIELDS/
    # FIELD_TO_TAB below (nothing here is ever posted back).
    ("usage", "Usage and cost"),
]
ADVANCED_TABS = ("sentinel", "access", "usage")
DEFAULT_TAB = TABS[0][0]

# field name -> tab it lives on. Used only to pick which tab a validation
# error should redisplay (see `_error_tab` below) -- every field across
# PLAIN_FIELDS/BOOLEAN_FIELDS/SECRET_FIELDS must have an entry here, or a
# failure on that field would silently fall back to the default tab instead
# of opening the one the user actually needs to fix.
FIELD_TO_TAB = {
    "llm_provider": "model", "llm_base_url": "model", "llm_local_api_key": "model",
    "chat_model": "model", "review_model": "model",
    "memory_model": "model", "openrouter_api_key": "model",
    "openai_api_key": "model", "anthropic_api_key": "model",
    "alpaca_api_key": "brokerage", "alpaca_secret_key": "brokerage",
    "smtp_host": "email", "smtp_port": "email", "smtp_user": "email",
    "smtp_from": "email", "notify_to": "email", "smtp_password": "email",
    "ntfy_url": "push",
    "telegram_bot_token": "telegram",
    "sentinel_interval_minutes": "sentinel", "context_budget_tokens": "sentinel",
    "daily_consolidation": "sentinel", "consolidate_after_chat": "sentinel",
    "web_base_url": "access",
}


def _error_tab(exc: ValidationError) -> str:
    """Which tab to reopen so the first validation error is actually
    visible, rather than silently landing on a hidden panel. `exc.errors()`
    is never empty for a raised ValidationError; falls back to the default
    tab only if pydantic ever reports a field this map doesn't know about."""
    errors = exc.errors()
    if not errors:
        return DEFAULT_TAB
    field = str(errors[0]["loc"][0]) if errors[0].get("loc") else ""
    return FIELD_TO_TAB.get(field, DEFAULT_TAB)

# Gmail displays app passwords as "abcd efgh ijkl mnop"; pasting that
# verbatim used to store the separators and fail SMTP auth. The separators
# are not always plain spaces: Google's dialog copies U+00A0 (no-break
# space) on some platforms, which smtplib can't even ASCII-encode -- the
# send then dies locally with UnicodeEncodeError before reaching Google
# (seen in the field on macOS). So: drop ALL Unicode whitespace, and use
# the cleaned form only when what remains is exactly the 16 lowercase
# letters of an app password. Any other value -- including a real password
# that merely contains spaces -- is stored byte-for-byte as typed.
def _normalize_app_password(value: str) -> str:
    cleaned = "".join(value.split())  # str.split() splits on all Unicode whitespace
    if re.fullmatch(r"[a-z]{16}", cleaned):
        return cleaned
    return value


# The last 4 characters are only ever unmasked when doing so still hides
# more of the value than it shows. `len(value) > 4` (the old guard) let a
# 5-character secret through with 4 of its 5 characters on screen -- not
# meaningfully different from printing it outright. Requiring the hidden
# remainder to outnumber the shown tail (len - 4 > 4, i.e. length > 8) is
# the actual "long enough" the comment below claims.
_MIN_LENGTH_TO_UNMASK_TAIL = 8


def _mask(value: str) -> str:
    # At most the last 4 characters are ever disclosed, and only when the
    # value is long enough that doing so doesn't reveal the whole thing.
    # Leading characters are deliberately never shown: for an SMTP app
    # password (a flat run of random letters) a leading slice is just as
    # secret as a trailing one, so there is no "safe prefix" to expose.
    if not value:
        return ""
    if len(value) > _MIN_LENGTH_TO_UNMASK_TAIL:
        return f"{'•' * 8}{value[-4:]}"
    return "•" * 8


_PLAIN_FIELD_ERRORS = {
    "llm_base_url": ("The server address for a local model does not look right. "
                     "It should look like http://localhost:11434/v1."),
}


def _validation_message(exc: ValidationError) -> str:
    fields = [str(e["loc"][0]) for e in exc.errors() if e.get("loc")]
    if len(fields) == 1 and fields[0] in _PLAIN_FIELD_ERRORS:
        return "Could not save. " + _PLAIN_FIELD_ERRORS[fields[0]]
    return _technical_validation_message(exc)


def _technical_validation_message(exc: ValidationError) -> str:
    return "Could not save: " + describe_validation_error(exc)


def _telegram_status(chat_id: str | None) -> str:
    """Pairing status line for the Telegram section (spec §①): a paired chat
    id is masked to its last 4 characters, same "never show more than the
    tail" discipline as `_mask` above -- a Telegram chat id is not a secret
    the way a bot token is, but it's still an identifier this page has no
    reason to print in full. `chat_id` is `None`/`""` (AppState.get's
    "never set" return, or the empty string Unpair used to leave before it
    switched to a real delete) for "not paired" -- both read the same way to
    a user looking at this line."""
    if not chat_id:
        return "Not paired"
    tail = chat_id[-4:] if len(chat_id) > 4 else chat_id
    return f"Paired (chat …{tail})"


# Usage panel windows (Settings -> Usage, read-only): the two headline
# summary windows plus how many days of the per-day mini table to show.
# 14 days of daily rows is enough to see a trend without turning the tab
# into an ever-growing table.
_USAGE_SUMMARY_WINDOWS = (7, 30)
_USAGE_DAILY_DAYS = 14


def _usage_window(rows) -> dict:
    """One `summary(days)` result -> the per-tier breakdown + grand total
    the Usage panel renders for that window. `is_default_rate` on a tier
    means at least one of its rows priced against `prices.DEFAULT_PRICE`
    (an unknown model) rather than a real catalog entry -- surfaced so the
    panel can flag which numbers are the least trustworthy."""
    tiers: dict[str, dict] = {}
    total_cost = Decimal(0)
    total_input = 0
    total_output = 0
    for row in rows:
        cost, is_default = estimate_cost(row["model"], row["input_tokens"], row["output_tokens"])
        tier = tiers.setdefault(row["tier"], {
            "input_tokens": 0, "output_tokens": 0, "cost": Decimal(0),
            "is_default_rate": False, "models": [],
        })
        tier["input_tokens"] += row["input_tokens"]
        tier["output_tokens"] += row["output_tokens"]
        tier["cost"] += cost
        tier["is_default_rate"] = tier["is_default_rate"] or is_default
        tier["models"].append({
            "model": row["model"], "calls": row["calls"],
            "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"],
            "cost": money(cost), "is_default_rate": is_default,
        })
        total_cost += cost
        total_input += row["input_tokens"]
        total_output += row["output_tokens"]
    for tier in tiers.values():
        tier["cost"] = money(tier["cost"])
    return {
        "tiers": tiers, "total_cost": money(total_cost),
        "total_input_tokens": total_input, "total_output_tokens": total_output,
        "has_usage": bool(rows),
    }


def _usage_context(c) -> dict:
    """Settings -> Usage tab context: `windows` keyed by the number of days
    (7/30, matching `_USAGE_SUMMARY_WINDOWS`) plus a per-day token table for
    the last `_USAGE_DAILY_DAYS` days. Read-only -- nothing here is ever
    posted back, so unlike every other tab this needs no PLAIN_FIELDS/
    FIELD_TO_TAB entries at all."""
    return {
        "usage_windows": {days: _usage_window(c.llm_usage.summary(days))
                         for days in _USAGE_SUMMARY_WINDOWS},
        # The template iterates windows in a fixed order to render the tab
        # buttons/panels -- passed explicitly rather than hardcoded as
        # `[7, 30]` in settings.html, so a future change to
        # `_USAGE_SUMMARY_WINDOWS` (e.g. adding a 90-day window) can't
        # silently drift out of sync with what the template renders.
        "usage_windows_order": list(_USAGE_SUMMARY_WINDOWS),
        "usage_daily": [{"day": row["day"], "input_tokens": row["input_tokens"],
                         "output_tokens": row["output_tokens"]}
                       for row in c.llm_usage.daily(_USAGE_DAILY_DAYS)],
        "prices_updated": PRICES_UPDATED,
    }


# --- Shadow ledger (Settings -> Brokerage), shadow-dual-active T6 ----------

def _shadow_ledger_summary(b) -> dict:
    """Ledger summary card context: cash, N positions, last audit ts, and
    the oldest `last_price_ts` among current positions (the staleness
    signal the deliverable calls "price as of ..." -- `None` when there are
    no positions, or none have ever been priced yet). Reads `b.broker`
    (the shadow bundle's `ShadowLedger`) through its public `Broker`
    interface only, plus one raw read of `shadow_orders` for the audit
    trail's own timestamp -- there is no dedicated accessor for "the most
    recent audit row" on `ShadowLedger` itself, and this is read-only."""
    ledger = b.broker
    account = ledger.get_account()
    positions = ledger.get_positions()
    last_audit = b.conn.execute(
        "SELECT ts FROM shadow_orders ORDER BY id DESC LIMIT 1").fetchone()
    oldest_price = b.conn.execute(
        "SELECT MIN(last_price_ts) AS ts FROM shadow_positions"
        " WHERE last_price_ts IS NOT NULL").fetchone()
    return {
        "cash": account.cash, "position_count": len(positions),
        "last_audit_ts": last_audit["ts"] if last_audit else None,
        "oldest_price_ts": oldest_price["ts"] if oldest_price else None,
    }


def _shadow_context(c) -> dict:
    # V2 track C: the practice account's summary rides along (None unless
    # PRACTICE_MODE is on), since every render of this page takes this dict.
    from allpath_trade.web.routes.account_mode import practice_summary
    from allpath_trade.web.setup_status import alpaca_keys_missing

    return {"shadow": _shadow_ledger_summary(c.accounts["shadow"]),
            "practice": practice_summary(c),
            "alpaca_ready": not alpaca_keys_missing(c.settings)}


def _notify_shadow_edit_queued(c, b, review_id: int, action_title: str) -> None:
    # Best-effort, never breaks the proposal -- same reasoning as
    # agent/shadow_tools.py's own `_notify_queued` (the CSV/reset routes
    # queue directly through `add_shadow_edit` rather than through a chat
    # tool call, so they need their own copy of this one-line wiring rather
    # than reusing a closure built for a registered tool). `c` (the shared
    # `Components`) carries the process-wide notifier/app_state/settings;
    # `b` (the shadow bundle) carries the queue this review was just added to.
    try:
        approve_url = events.approve_link(c.settings.web_base_url, review_id)
        # account="shadow" literal: these CSV/reset routes only ever queue
        # a shadow_edit for the shadow ledger -- see _shadow_context/
        # _shadow_ledger_summary above, and agent/shadow_tools.py's own
        # `_notify_queued` for the same reasoning.
        subject, body = events.review_queued(
            account="shadow", review_id=review_id, ticker="", action=action_title,
            strategy_id="", approve_url=approve_url, kind="shadow_edit")
        notify_review_queued(
            queue=b.queue, notifier=c.notifier, app_state=c.app_state,
            telegram_bot_token=c.settings.telegram_bot_token, review_id=review_id,
            subject=subject, body=body, account="shadow")
    except Exception as exc:  # noqa: BLE001 — see docstring above
        print(f"[settings] shadow edit notification failed: {exc}", file=sys.stderr)


def _listening(request: Request, s: Settings) -> dict:
    """What the Access section says the app listens on. `allpath-trade start`
    (V2 track C) binds 127.0.0.1 on a port of its own choosing, whatever
    WEB_HOST/WEB_PORT say; `demo` and `serve` record the address they were
    really given (--host/--port, or the demo's own port); anything else shows
    the settings."""
    started = getattr(request.app.state, "started_on", None)
    if started:
        return {"address": f"{started[0]}:{started[1]}", "local_only": True}
    host, port = getattr(request.app.state, "listening_on", None) or (s.web_host, s.web_port)
    return {"address": f"{host}:{port}", "local_only": False}


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, saved: str = "", notice: str = "",
                  error: str = "") -> HTMLResponse:
    c = request.app.state.holder.get()
    s = c.settings
    return templates.TemplateResponse(request, "settings.html", {
        "page": "settings", "s": s, "saved": bool(saved), "error": error,
        "notice": notice,
        "masks": {f: _mask(str(getattr(s, f, ""))) for f in SECRET_FIELDS},
        # Fetched (or served from cache/fallback) for the *active* provider
        # only -- all three model fields share one provider, so one catalog
        # covers all three selects. models_catalog.list_models() carries its
        # own timeout and any-failure fallback, so this can never be what
        # makes a GET here hang or 500.
        #
        # Whole-branch review (M1): normalized the way `llm/factory.py` and
        # `web/setup_status.py` read LLM_PROVIDER. An `.env` saying
        # `OpenRouter` builds an OpenRouter client and passes the setup
        # gate, so the catalog and the Provider select below have to agree
        # with that rather than treat it as a fourth, unknown provider.
        "model_options": models_catalog.list_models(
            normalize_llm_provider(s.llm_provider)),
        "provider": normalize_llm_provider(s.llm_provider),
        "providers": list(PROVIDERS.values()),
        "telegram_status": _telegram_status(c.app_state.get(TELEGRAM_CHAT_ID_KEY)),
        "listening": _listening(request, s),
        "tabs": TABS, "advanced_tabs": ADVANCED_TABS, "active_tab": DEFAULT_TAB,
        "advisor_features": _advisor_rows(request, s),
        # The daily brief is a Telegram message: without a bot token and a
        # paired chat it is never sent (day_brief.py), so say so beside it.
        "telegram_ready": bool(s.telegram_bot_token
                               and c.app_state.get(TELEGRAM_CHAT_ID_KEY)),
        "safety_lines": _safety_lines(s),
        **_usage_context(c), **_shadow_context(c), **nav_context(request)})


def _safety_lines(s: Settings) -> list[str]:
    """The paper account's safety limits in plain words (read-only)."""
    from allpath_trade import safety_words
    from allpath_trade.risk.gate import limits_for_account

    try:
        return safety_words.limit_lines(limits_for_account(s, "paper"))
    except Exception:  # noqa: BLE001 -- a hint line must not break the page
        return []


def _advisor_rows(request: Request, s: Settings) -> list[dict] | None:
    """The "Advisor features" group, or None (not rendered): see
    `advisor_features.panel_shown`. Every existing Alpaca install whose
    `.env` sets none of the bare keys (a SHADOW_ one alone included)."""
    from allpath_trade import advisor_features

    store = request.app.state.holder.store()
    if not advisor_features.panel_shown(store, s):
        return None
    return advisor_features.settings_rows(s, store)


@router.post("/settings/advisor")
async def save_advisor(request: Request) -> Response:
    """Each advisor flag on or off (bare form: every account). Refused when
    the group is not shown, so a stray post cannot add keys to `.env`."""
    from allpath_trade import advisor_features
    from allpath_trade.web.settings_apply import apply_settings

    if not advisor_features.panel_shown(request.app.state.holder.store(),
                                        request.app.state.holder.get().settings):
        return RedirectResponse("/settings#brokerage", status_code=303)
    form = await request.form()
    updates = {f: "true" if form.get(f) else "false" for f in advisor_features.FIELDS}
    error = apply_settings(request, updates)
    if error:
        return RedirectResponse(f"/settings?error={quote(error)}#brokerage", status_code=303)
    return RedirectResponse("/settings?saved=1#brokerage", status_code=303)


@router.post("/settings/shadow/track")
def track_real_holdings(request: Request) -> Response:
    """V2 integration: show the Shadow switch on a practice install."""
    from allpath_trade import onboarding

    request.app.state.holder.get().app_state.set(onboarding.SHADOW_KEY, "on")
    return RedirectResponse(
        "/settings?notice=" + quote("Shadow is on. Switch to it with \"Shadow\" at the top "
                                    "right and tell the advisor what you own.") + "#brokerage",
        status_code=303)


@router.post("/settings")
async def save(request: Request) -> Response:
    form = await request.form()
    holder = request.app.state.holder
    current = holder.get().settings

    updates: dict[str, str] = {}
    for field in BOOLEAN_FIELDS:
        updates[field] = "true" if form.get(field) else "false"
    for field in PLAIN_FIELDS:
        if field in form:
            updates[field] = str(form[field]).strip()
    # V2 track C: LLM_BASE_URL (the local-server address) is only written
    # when it changes, so saving this page on an install that never used a
    # local model leaves its `.env` without the key, as before.
    if updates.get("llm_base_url") and "://" not in updates["llm_base_url"]:
        updates["llm_base_url"] = "http://" + updates["llm_base_url"]
    if updates.get("llm_base_url") == (current.llm_base_url or ""):
        del updates["llm_base_url"]
    for field in SECRET_FIELDS:
        value = str(form.get(field, "")).strip()
        if field == "smtp_password":
            value = _normalize_app_password(value)
        if value:  # blank means "keep what is stored"
            updates[field] = value
    # ALPACA_PAPER is deliberately absent: switching to real money should
    # require editing .env by hand, not a checkbox reachable from the LAN.

    # Validate the settings that *would* result before writing anything to
    # disk. A field typed `int` on `Settings` (e.g. sentinel_interval_minutes)
    # accepts arbitrary text in this plain HTML input; writing it to `.env`
    # unchecked and only discovering the type error inside `rebuild()` would
    # leave `.env` holding a value `Settings` can never load again, bricking
    # every future start (the settings page included, so there would be no
    # way back in short of hand-editing the file).
    candidate = current.model_dump()
    candidate.update(updates)
    try:
        Settings(_env_file=None, **candidate)
    except ValidationError as exc:
        c = holder.get()
        # Redisplay exactly what the user typed for every PLAIN_FIELDS input,
        # not the last-saved value -- a validation failure on, say,
        # sentinel_interval_minutes must not also discard an unrelated,
        # perfectly valid smtp_host edit sitting in the same form. This is a
        # raw, unvalidated copy for *display only*: model_copy(update=...)
        # bypasses Settings' own type coercion/validation (unlike
        # constructing a new Settings(**candidate), which is exactly what
        # just failed above), so an out-of-range or non-numeric string can
        # sit in `s.sentinel_interval_minutes` here purely to be echoed back
        # into its <input value="...">. Secrets are deliberately excluded --
        # `updates` only ever holds a secret when the user typed a new one,
        # and secrets still render through `masks`, never as plain text.
        display = current.model_copy(
            update={f: updates[f] for f in PLAIN_FIELDS if f in updates})
        return templates.TemplateResponse(request, "settings.html", {
            "page": "settings", "s": display, "saved": False,
            "safety_lines": _safety_lines(current),
            "error": _validation_message(exc),
            "masks": {f: _mask(str(getattr(current, f, ""))) for f in SECRET_FIELDS},
            # display.llm_provider, not current.llm_provider -- the user may
            # have changed the provider dropdown in the same submit that
            # failed validation elsewhere; the catalog must match whichever
            # provider is actually selected on the redisplayed page. Read
            # through the same normalization as the GET above (M1).
            "model_options": models_catalog.list_models(
                normalize_llm_provider(display.llm_provider)),
            "provider": normalize_llm_provider(display.llm_provider),
            "providers": list(PROVIDERS.values()),
            "telegram_status": _telegram_status(c.app_state.get(TELEGRAM_CHAT_ID_KEY)),
            # Reopen the tab the first invalid field actually lives on --
            # otherwise the error banner at the top of the page points at a
            # hidden panel and the user has no idea what to fix.
            "listening": _listening(request, current),
            "tabs": TABS, "advanced_tabs": ADVANCED_TABS, "active_tab": _error_tab(exc),
            "advisor_features": _advisor_rows(request, current),
            **_usage_context(c), **_shadow_context(c), **nav_context(request)},
            status_code=400)

    old_interval = current.sentinel_interval_minutes
    store = holder.store()
    for field, value in updates.items():
        store.set(field.upper(), value)
    holder.rebuild()
    # The in-flight turn (if any) already holds its own AgentSession object
    # (captured out of ChatService.session() before this ran) and keeps
    # running against the configuration it captured -- this doesn't touch it.
    # `app.state.chat_service` itself is a single instance shared with the
    # Telegram poller for the life of the process (web/app.py), so it is no
    # longer replaced here the way `app.state.chat = None` used to force a
    # fresh ChatService -- that would leave the poller holding a stale,
    # orphaned object. Instead, invalidate() drops just the cached session,
    # so the *next* call to `session()` rebuilds against the just-rebuilt
    # Components, picking up the new provider/model/key.
    #
    # shadow-dual-active T5 review Important 2: `app.state.chat_service` is
    # only the paper alias (web/app.py) -- `holder.rebuild()` above rebuilds
    # the shared `Components` (and both accounts' bundles) for BOTH
    # accounts, but invalidating just the paper alias left shadow's
    # ChatService holding a stale AgentSession built against the pre-rebuild
    # Components until its own staleness timer expired. Every account's
    # instance in `app.state.chat_services` must be invalidated here.
    for service in request.app.state.chat_services.values():
        service.invalidate()

    new_interval = holder.get().settings.sentinel_interval_minutes
    scheduler = getattr(request.app.state, "scheduler", None)
    # `scheduler` is only set when `serve` started one (create_app's
    # start_scheduler=True) -- a test build or the standalone `run` daemon
    # has none, and rebuild() above already made the interval correct for
    # the *next* full restart either way. A reschedule failure (e.g. the
    # scheduler was mid-shutdown) must not turn a successful settings save
    # into a 500 -- the write to .env already succeeded.
    if scheduler is not None and new_interval != old_interval:
        try:
            reschedule_sentinel_job(scheduler, new_interval)
        except Exception as exc:  # noqa: BLE001 — see comment above
            print(f"[settings] could not reschedule sentinel job: {exc}",
                  file=sys.stderr)

    return RedirectResponse("/settings?saved=1", status_code=303)


_TEST_SUBJECT = "AllPath Trade test"
_TEST_BODY = ("This is a test notification. If you are reading it, "
              "notification delivery works.")


def _test_result_fragment(request: Request, *, ok: bool, message: str) -> HTMLResponse:
    # A tiny, standalone fragment -- not the full settings page -- swapped
    # into the section's own result <div> by htmx. Jinja autoescapes both
    # values, but `message` is always one of this module's own fixed
    # strings below, never anything the user typed (the password especially
    # must never round-trip back onto the page).
    return templates.TemplateResponse(request, "_settings_test_result.html", {
        "ok": ok, "message": message})


@router.post("/settings/test-email", response_class=HTMLResponse)
async def test_email(request: Request) -> HTMLResponse:
    """Send one test email using exactly what's currently typed in the
    Email notifications section -- nothing is read from, or written to,
    stored Settings except the password fallback below. Never saves."""
    form = await request.form()
    current = request.app.state.holder.get().settings

    host = str(form.get("smtp_host", "")).strip()
    if not host:
        return _test_result_fragment(
            request, ok=False, message="SMTP host is required to send a test email.")

    to = str(form.get("notify_to", "")).strip()
    if not to:
        return _test_result_fragment(
            request, ok=False,
            message="Add a \"Send notifications to\" address first.")

    port_raw = str(form.get("smtp_port", "")).strip()
    try:
        port = int(port_raw) if port_raw else current.smtp_port
    except ValueError:
        return _test_result_fragment(
            request, ok=False, message="SMTP port must be a number.")

    user = str(form.get("smtp_user", "")).strip()
    sender = str(form.get("smtp_from", "")).strip()
    # Same keep-what-is-stored semantics as saving: a blank password field
    # means "use the one already on file", not "send with no password".
    password = _normalize_app_password(str(form.get("smtp_password", "")).strip())
    if not password:
        password = current.smtp_password

    notifier = EmailNotifier(host, port, user, password, sender, to)
    # EmailNotifier.send() is a blocking socket call with a 10s connect
    # timeout (see notify/email.py) -- run it in Starlette's threadpool so a
    # slow or unreachable SMTP host cannot freeze this process's single
    # asyncio event loop (and with it every other request: dashboard, chat,
    # the sentinel) for the duration of the timeout. chat.py's /chat/send
    # gets the same effect for free by being a plain `def` route -- this
    # route is `async def` (it awaits `request.form()`), so the blocking
    # call has to be pushed off the loop explicitly instead.
    ok = await run_in_threadpool(notifier.send, _TEST_SUBJECT, _TEST_BODY)
    message = ("Test email sent — check your inbox." if ok else
               "Test email failed to send — check your settings and server logs.")
    return _test_result_fragment(request, ok=ok, message=message)


@router.post("/settings/test-push", response_class=HTMLResponse)
async def test_push(request: Request) -> HTMLResponse:
    """Send one test push using exactly the ntfy URL currently typed in the
    Push notifications section. Never saves."""
    form = await request.form()
    url = str(form.get("ntfy_url", "")).strip()
    if not url:
        return _test_result_fragment(
            request, ok=False, message="Enter a ntfy topic URL first.")
    try:
        # Reuses Settings' own field validator rather than duplicating its
        # http(s)-scheme regex here -- one source of truth for what counts
        # as a valid ntfy_url.
        Settings._ntfy_url_needs_a_scheme(url)
    except ValueError as exc:
        return _test_result_fragment(request, ok=False, message=str(exc))

    notifier = NtfyNotifier(url)
    # See test_email's comment above -- NtfyNotifier.send() is also a
    # blocking HTTP call and must not run directly on the event loop.
    ok = await run_in_threadpool(notifier.send, _TEST_SUBJECT, _TEST_BODY)
    message = ("Test push sent — check your phone." if ok else
               "Test push failed to send — check your settings and server logs.")
    return _test_result_fragment(request, ok=ok, message=message)


@router.post("/settings/telegram/unpair")
def unpair_telegram(request: Request) -> Response:
    """Clears pairing state (spec §①: "Unpair 按钮清 app_state key,
    POST,不碰交易语义"). Deletes both keys `TelegramPoller._handle_update`
    checks (chat id AND the paired user id -- see `telegram.py`'s
    belt-and-suspenders match on both) so a stale row can never leave the
    pairing check half-satisfied. Idempotent: unpairing when nothing is
    paired just deletes rows that were never there, no error. Does not
    touch `.env`/Settings or `holder.rebuild()` -- this is Telegram-poller
    runtime state (app_state), the same distinction store/app_state.py's
    module docstring draws for the Telegram keys, not configuration."""
    c = request.app.state.holder.get()
    c.app_state.delete(TELEGRAM_CHAT_ID_KEY)
    c.app_state.delete(TELEGRAM_USER_ID_KEY)
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/reset-token")
def reset_token(request: Request) -> Response:
    token = secrets.token_urlsafe(24)
    request.app.state.holder.store().set("WEB_TOKEN", token)
    request.app.state.holder.rebuild()
    print(f"[allpath-trade] new access token: {token}")
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response


# --- Shadow ledger: CSV import + reset (Settings -> Brokerage) -------------
#
# Both routes below queue a `shadow_edit` proposal through the exact same
# `ReviewQueue.add_shadow_edit`/approval pipeline the chat tools use
# (agent/shadow_tools.py) -- there is no second write path here, only a
# second way to REACH the one write path (spec: "Everything through the
# SAME approval kind — one write path"). Redirects carry `#brokerage` so the
# tab-switcher script (settings.html's inline <script>) reopens the right
# tab -- built by hand (not `dashboard.error_redirect`/`notice_redirect`,
# which append `?...` AFTER whatever `target` string they're given) since a
# query string must precede a URL fragment, never follow it.

def _shadow_redirect(*, notice: str = "", error: str = "") -> RedirectResponse:
    param = f"notice={quote(notice)}" if notice else f"error={quote(error)}"
    return RedirectResponse(f"/settings?{param}#brokerage", status_code=303)


@router.post("/settings/shadow/csv-preview", response_class=HTMLResponse)
async def shadow_csv_preview(request: Request) -> HTMLResponse:
    """Parses+validates an uploaded CSV and renders a preview fragment
    (htmx-swapped into `#shadow-csv-result`, settings.html) -- queues
    NOTHING. `csv_text` is round-tripped back to the browser inside the
    preview's hidden field so `shadow_csv_confirm` below can re-parse the
    exact same text server-side (one parser, one source of truth, rather
    than trusting a pre-parsed row list a client could have tampered with
    between the two requests). Reads the upload via `request.form()` (same
    idiom as this module's `save`/`test_email` routes) rather than a typed
    `UploadFile = File(...)` default -- avoids a mutable-default-argument
    lint finding for no behavior difference."""
    form = await request.form()
    upload = form.get("csv_file")
    if upload is None or not hasattr(upload, "read"):
        return templates.TemplateResponse(request, "_shadow_csv_result.html", {
            "errors": ["Choose a CSV file first."], "rows": [],
            "cash": None, "csv_text": ""})
    raw = await upload.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return templates.TemplateResponse(request, "_shadow_csv_result.html", {
            "errors": ["File is not valid UTF-8 text."], "rows": [],
            "cash": None, "csv_text": ""})
    rows, cash, errors = parse_shadow_csv(text)
    return templates.TemplateResponse(request, "_shadow_csv_result.html", {
        "errors": errors, "rows": rows if not errors else [],
        "cash": cash if not errors else None,
        "csv_text": text if not errors else ""})


@router.post("/settings/shadow/csv-confirm")
def shadow_csv_confirm(request: Request, csv_text: str = Form(...)) -> Response:
    """Re-parses `csv_text` (never trusts the preview step's own output) and,
    only if it's still clean, queues ONE bulk `shadow_edit` proposal
    (`op="import"`) covering every row -- the approval applier
    (`agent.shadow_tools.apply_shadow_edit_factory`) applies them all inside
    one transaction, so a failure partway through leaves none of them
    applied (spec: atomic)."""
    rows, cash, errors = parse_shadow_csv(csv_text)
    if errors:
        return _shadow_redirect(
            error="CSV import failed validation — re-upload and preview again.")
    c = request.app.state.holder.get()
    b = c.accounts["shadow"]
    before = full_snapshot(b.broker)
    after = preview_import(before, rows, cash)
    title = f"Import {len(rows)} position(s) from CSV"
    if cash is not None:
        title += " (cash included)"
    try:
        rid = b.queue.add_shadow_edit(
            op="import", ticker="", action=title,
            args={"rows": rows, "cash": (str(cash) if cash is not None else None)},
            before=before, after=after, source="chat")
    except Exception as exc:  # noqa: BLE001 — a queue failure must not 500
        return _shadow_redirect(error=f"Could not queue import: {exc}")
    _notify_shadow_edit_queued(c, b, rid, title)
    return _shadow_redirect(
        notice=f"Ledger import queued for your approval as #{rid}.")


@router.post("/settings/shadow/reset")
def shadow_reset(request: Request) -> Response:
    """Queues a `shadow_edit` proposal (`op="reset"`) that, on approval,
    empties every position and zeroes cash -- same one write path as every
    other shadow edit. The confirm() dialog guarding this button lives in
    settings.html; this route itself has no further gate beyond that."""
    c = request.app.state.holder.get()
    b = c.accounts["shadow"]
    before = full_snapshot(b.broker)
    after = {"positions": {}, "cash": "0"}
    try:
        rid = b.queue.add_shadow_edit(
            op="reset", ticker="", action="Reset ledger", args={},
            before=before, after=after, source="chat")
    except Exception as exc:  # noqa: BLE001 — a queue failure must not 500
        return _shadow_redirect(error=f"Could not queue reset: {exc}")
    _notify_shadow_edit_queued(c, b, rid, "Reset ledger")
    return _shadow_redirect(
        notice=f"Ledger reset queued for your approval as #{rid}.")

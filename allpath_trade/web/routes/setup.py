"""The first-run wizard at `/setup` (setup-wizard T3, reshaped by V2 track C).

Three steps behind one URL (`?step=1..3`): an AI model (one key, or a model
server on the user's own machine), the account to trade on (the built-in
practice account, or Alpaca paper), and meeting the advisor. Everything
else -- Telegram, email, push, phone access, real holdings -- is optional
and lives on the Desk's "Finish setting up" checklist
(allpath_trade/onboarding.py). The gate in `web/auth.py` is what sends an
unconfigured install here.

Two rules run through everything below:

* **Nothing new is invented.** Saving writes `Settings` fields through the
  same `SettingsStore` + `holder.rebuild()` path the settings page uses, so
  a key entered here is live without a restart and reads back identically
  on `/settings`. No trading parameter is reachable from this page.
* **Secrets go in, never out.** Stored keys are rendered as `_mask`
  (settings.py's own helper) and the inputs never carry a `value=`; the
  two Test endpoints below persist nothing and pass every error through
  `_sanitize_error`, which redacts the key it was just handed before
  truncating.
"""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from allpath_trade import onboarding
from allpath_trade.broker.alpaca import AlpacaBroker
from allpath_trade.broker.practice import CASH_CHOICES
from allpath_trade.config import (
    Settings,
    describe_validation_error,
    normalize_llm_provider,
)
from allpath_trade.llm.factory import build_llm
from allpath_trade.llm.health import FAILURE_REASONS, classify_llm_error, failure_kind
from allpath_trade.llm.providers import LOCAL, PROVIDERS, models_belong_to
from allpath_trade.web.account_ctx import set_account_cookie
from allpath_trade.web.format import money
from allpath_trade.web.routes.account_mode import start_practice
from allpath_trade.web.routes.dashboard import nav_context

# The masking helper the settings page already uses. Imported rather than
# reimplemented: a second mask that disclosed one more character would be a
# silent divergence between two pages showing the same facts.
from allpath_trade.web.routes.settings import _mask
from allpath_trade.web.setup_status import (
    SETUP_DISMISSED_KEY,
    account_missing,
    alpaca_keys_missing,
    llm_key_missing,
)
from allpath_trade.web.templating import templates

router = APIRouter()

# (number, progress-header label). The order is the wizard's order and the
# progress header's order -- one list so they cannot disagree.
STEPS = [(1, "AI model"), (2, "Account"), (3, "Your advisor")]
FIRST_STEP, LAST_STEP = STEPS[0][0], STEPS[-1][0]

# Provider -> the `Settings` field holding its key: every provider
# `llm/providers.py` knows, the local one included (its key is optional).
PROVIDER_KEY_FIELDS = {p.id: p.key_field for p in PROVIDERS.values()}

# Every secret the wizard shows a mask for. Same fields, same mask, as the
# settings page renders for them.
MASKED_FIELDS = ["openrouter_api_key", "anthropic_api_key", "openai_api_key",
                 "llm_local_api_key", "alpaca_api_key", "alpaca_secret_key"]

# The one message the LLM test sends. Short on purpose: this is a
# reachability check (key valid, model exists, a reply comes back), not a
# capability probe, and the user pays for the tokens.
PROBE_MESSAGE = "Reply with OK."

# How much of a failure's text is shown. Long enough for "401 Unauthorized"
# or a DNS failure to be recognizable, short enough that a provider that
# echoes the whole request body back in its error cannot paint the page
# with it.
ERROR_CHARS = 120

CHOOSE_PROVIDER = "Choose where your AI model comes from."


def _default_step(settings: Settings) -> int:
    """The first step that still has something to do. A user who has
    already finished the first two (the "Re-run setup" link from Settings)
    lands on step 3 rather than being walked through two finished forms."""
    if llm_key_missing(settings):
        return 1
    if account_missing(settings):
        return 2
    return 3


def _resolve_step(raw: str, settings: Settings) -> int:
    """`?step=` -> a real step number. Anything unparseable or out of range
    falls back to the default step instead of erroring: this URL is typed by
    hand, linked to from Settings, and left in browser history across
    releases, and none of those deserve a 422."""
    try:
        step = int(raw)
    except (TypeError, ValueError):
        return _default_step(settings)
    if FIRST_STEP <= step <= LAST_STEP:
        return step
    return _default_step(settings)


def _preselected_provider(s: Settings) -> str:
    """Which provider step 1 selects when the user has not just picked one.
    An explicitly set LLM_PROVIDER (in `.env` or the environment) always
    wins. Otherwise, when exactly one provider already has a key (say
    OPENAI_API_KEY in the environment), that one: the default, OpenRouter,
    would say "Stored key: not set" next to a key that is right there. An
    unknown value selects none, so nothing is one blank submit from
    changing."""
    provider = normalize_llm_provider(s.llm_provider)
    if "llm_provider" not in s.model_fields_set:
        keyed = [p.id for p in PROVIDERS.values() if p.id != LOCAL
                 and str(getattr(s, p.key_field, "") or "").strip()]
        if len(keyed) == 1:
            return keyed[0]
    return provider if provider in PROVIDERS else ""


def _page(request: Request, step: int, *, error: str = "",
          status_code: int = 200, chosen: dict | None = None) -> HTMLResponse:
    c = request.app.state.holder.get()
    s = c.settings
    provider = normalize_llm_provider(s.llm_provider)
    chosen = chosen or {}
    practice = getattr(c.broker, "name", "") == "practice"
    llm_ready = not llm_key_missing(s)
    problem = onboarding.llm_problem(c.app_state, getattr(c, "llm_usage", None)) \
        if llm_ready else None
    return templates.TemplateResponse(request, "setup.html", {
        "page": "setup", "step": step, "steps": STEPS, "s": s, "error": error,
        "provider": chosen.get("llm_provider") or _preselected_provider(s),
        "providers": list(PROVIDERS.values()),
        "typed_base_url": chosen.get("llm_base_url", s.llm_base_url),
        "typed_model": chosen.get("llm_model", s.chat_model if provider == LOCAL else ""),
        "llm_ready": llm_ready,
        # Step 2's one line about the AI model already in use (for example a
        # key found in the environment, so step 1 was skipped).
        "llm_in_use": ({"label": PROVIDERS[provider].label, "model": s.chat_model}
                       if llm_ready and not problem and provider in PROVIDERS else None),
        # Step 1 was saved with a key whose test failed or was not run, and
        # no call has succeeded since (onboarding.llm_problem).
        "llm_problem_line": onboarding.llm_problem_line(problem) if problem else "",
        "masks": {f: _mask(str(getattr(s, f, "") or "")) for f in MASKED_FIELDS},
        # Step 2: which account is pre-selected, and the practice cash.
        "account_kind": chosen.get("account_kind") or (
            "alpaca" if not practice and not alpaca_keys_missing(s) else "practice"),
        "practice_in_use": practice,
        "cash_choices": [int(v) for v in CASH_CHOICES],
        "practice_cash": chosen.get("practice_cash") or str(int(s.practice_starting_cash)),
        "alpaca_ready": not alpaca_keys_missing(s),
        "interview": onboarding.interview_state(c.app_state),
        "interview_offered": onboarding.interview_allowed(c.app_state),
        "account_ready": not account_missing(s),
        # Saved while Alpaca could not be reached (a fixed key, no text).
        "keys_unchecked": request.query_params.get("keys") == "unchecked"
        and not alpaca_keys_missing(s),
        **nav_context(request)}, status_code=status_code)


# Step 3 is the step whose buttons lead OUT of the wizard (the first
# conversation, or the Desk). Serving it means the user has answered both
# required steps -- entered or skipped -- so the redirect gate has to let
# go, or those exits would be bounced straight back here. Steps 1 and 2
# have no exit but "Skip for now", which sets the flag itself, so a fresh
# user loading step 1 stays gated.
STEPS_THAT_LEAVE_THE_WIZARD = (3,)


def _set_dismissed(request: Request) -> None:
    request.app.state.holder.get().app_state.set(SETUP_DISMISSED_KEY, "1")


@router.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request, step: str = "") -> HTMLResponse:
    """Never redirects -- not even when nothing is missing. The "Re-run
    setup" link on Settings has to land somewhere permanently, and a wizard
    that bounced you out the moment it had nothing left to ask would make
    rotating a key through the guided flow impossible."""
    settings = request.app.state.holder.get().settings
    resolved = _resolve_step(step, settings)
    # A first visit with something missing on an empty install is a first
    # run, even when the user then leaves by "Skip for now" without saving.
    _note_first_run(request, settings)
    if resolved in STEPS_THAT_LEAVE_THE_WIZARD:
        _set_dismissed(request)
    return _page(request, resolved)


def _save(request: Request, updates: dict[str, str], *, redirect: str,
          step: int, chosen: dict | None = None) -> Response:
    """Write `updates` to `.env` and swap the live components -- the same
    sequence as `routes/settings.py::save`, including validating the
    settings that *would* result before touching the file. Writing an
    unloadable value would brick every future start, and unlike the
    settings page there is no second form here to fix it from."""
    holder = request.app.state.holder
    candidate = holder.get().settings.model_dump()
    candidate.update(updates)
    try:
        Settings(_env_file=None, **candidate)
    except ValidationError as exc:
        fields = {str(e["loc"][0]) for e in exc.errors() if e.get("loc")}
        message = ("That server address does not look right. It should look like "
                   "http://localhost:11434/v1." if fields == {"llm_base_url"}
                   else "Could not save: " + describe_validation_error(exc))
        return _page(request, step, status_code=400, chosen=chosen, error=message)

    if not updates:
        # Every field was left blank ("keep what is stored"), so there is
        # nothing to write -- and rebuilding the whole component graph, plus
        # dropping every account's cached AgentSession, to install a
        # configuration identical to the running one would be pure cost.
        return RedirectResponse(redirect, status_code=303)

    store = holder.store()
    for field, value in updates.items():
        store.set(field.upper(), value)
    holder.rebuild()
    # Same reasoning as the settings save: every account's ChatService holds
    # a cached AgentSession built against the pre-rebuild components, and
    # the whole point of entering an LLM key here is that the next message
    # uses it without a restart.
    for service in request.app.state.chat_services.values():
        service.invalidate()
    return RedirectResponse(redirect, status_code=303)


def _with_scheme(address: str) -> str:
    """`localhost:11434/v1` -> `http://localhost:11434/v1`: the usual way to
    type a local address, completed rather than refused."""
    if address and "://" not in address:
        return f"http://{address}"
    return address


def _llm_form(form) -> dict[str, str]:
    return {"llm_provider": str(form.get("llm_provider", "")).strip().lower(),
            "llm_api_key": str(form.get("llm_api_key", "")).strip(),
            "llm_base_url": _with_scheme(str(form.get("llm_base_url", "")).strip()),
            "llm_model": str(form.get("llm_model", "")).strip()}


def _llm_updates(current: Settings, f: dict[str, str]) -> dict[str, str]:
    """What step 1's form would write. LLM_PROVIDER is NOT written
    unconditionally (whole-branch review, Important 1): this form is
    reachable from Settings' "Re-run setup" on an install that is already
    working, and a blank submit is the natural thing to do on a step you
    have nothing to change on. So the provider only moves when the submit
    carries the means to make it work: a key typed now or already stored
    for the provider being switched TO, or, for a local server, an address
    and a model name. When it moves, the three model settings move with it
    to that provider's defaults, since one provider's model ids mean nothing
    to another."""
    provider = PROVIDERS[f["llm_provider"]]
    updates: dict[str, str] = {}
    if f["llm_api_key"]:  # blank means "keep what is stored"
        updates[provider.key_field] = f["llm_api_key"]
    changed = normalize_llm_provider(current.llm_provider) != provider.id
    if provider.id == LOCAL:
        base_url = f["llm_base_url"] or current.llm_base_url
        model = f["llm_model"] or (current.chat_model if not changed else "")
        if f["llm_base_url"]:
            updates["llm_base_url"] = f["llm_base_url"]
        if f["llm_model"]:
            updates.update(chat_model=model, review_model=model, memory_model=model)
        if changed and base_url and model:
            updates["llm_provider"] = provider.id
        return updates
    stored_key = str(getattr(current, provider.key_field, "") or "").strip()
    if f["llm_api_key"] or (changed and stored_key):
        updates["llm_provider"] = provider.id
        models = {"chat_model": current.chat_model, "review_model": current.review_model,
                  "memory_model": current.memory_model}
        if changed or not models_belong_to(provider.id, models):
            updates.update(provider.default_models())
    return updates


def _note_first_run(request: Request, current: Settings) -> None:
    """V2 integration: a save on an install that still misses something is
    a first setup: the wizard keeps its reduced chrome until it is left."""
    from allpath_trade.web.setup_status import setup_missing

    c = request.app.state.holder.get()
    if c.app_state.get(onboarding.FIRST_RUN_KEY) is not None:
        return
    # Something missing AND nothing done yet: an install that has been in
    # use (say, the shadow ledger without Alpaca keys) is not a first run.
    if setup_missing(current) and onboarding.install_is_empty(c.conn, current):
        onboarding.mark_first_run(c.app_state)


@router.post("/setup/step/1")
async def save_llm(request: Request) -> Response:
    form = await request.form()
    f = _llm_form(form)
    # The last "Test it" result for exactly what is typed now: the result
    # fragment carries it as a hidden field, and the page clears it when a
    # field changes. "" = not tested. Only a hint for the warning below.
    tested = str(form.get("llm_test", "")).strip().lower()
    if f["llm_provider"] not in PROVIDERS:
        return _page(request, 1, status_code=400, error=CHOOSE_PROVIDER)
    current = request.app.state.holder.get().settings
    _note_first_run(request, current)
    updates = _llm_updates(current, f)
    # Would the install have a usable model after this save? If not, say
    # what is missing instead of moving on to a step-2 page whose advisor
    # cannot answer. "Skip for now" stays available for leaving it empty.
    candidate = current.model_copy(update=updates)
    if llm_key_missing(candidate):
        if f["llm_provider"] == LOCAL:
            message = ("Enter the address of your model server and the name of "
                       "the model it should use.")
        else:
            message = (f"Paste your {PROVIDERS[f['llm_provider']].label} key first. "
                       "To leave this for later, use \"Skip for now\" below.")
        return _page(request, 1, status_code=400, error=message, chosen=f)
    response = _save(request, updates, redirect="/setup?step=2", step=1, chosen=f)
    if response.status_code == 303:
        # Continuing after a failed test, or without one, is allowed (an
        # offline user can still look around), but steps 2 and 3 and the
        # Desk's checklist then say plainly that the model is not answering.
        app_state = request.app.state.holder.get().app_state
        if tested == "ok":
            onboarding.note_llm_problem(app_state, None)
        elif tested:
            onboarding.note_llm_problem(
                app_state, tested if tested in FAILURE_REASONS else "other")
        elif updates:
            onboarding.note_llm_problem(app_state, "untested")
    return response


@router.post("/setup/step/2")
async def save_account(request: Request) -> Response:
    form = await request.form()
    kind = str(form.get("account_kind", "")).strip().lower()
    current = request.app.state.holder.get().settings
    _note_first_run(request, current)
    if kind == "practice":
        choice = str(form.get("practice_cash_choice", "")).strip()
        cash = str(form.get("practice_cash", "")).strip() if choice in ("", "other") else choice
        if (not current.practice_mode and not alpaca_keys_missing(current)
                and str(form.get("confirm_switch", "")).strip() != "yes"):
            # The same question Settings -> Account asks: this install
            # already trades on Alpaca, and switching moves the agent and
            # the price watcher off it.
            return _page(request, 2, status_code=400,
                         chosen={"account_kind": "practice", "practice_cash": cash},
                         error="You already use an Alpaca account. To move the agent to the "
                               "practice account instead, tick \"Yes, switch to the practice "
                               "account\" and save again.")
        # V2 integration: a NEW practice account (practice was off, no
        # Alpaca keys, no advisor flag set by hand) gets the advisor
        # features switched on; Settings -> Account lists them to turn off.
        extra = {}
        if not current.practice_mode:
            from allpath_trade import advisor_features

            c = request.app.state.holder.get()
            store = request.app.state.holder.store()
            extra = advisor_features.fresh_install_updates(
                store, current, conn=c.conn, app_state=c.app_state)
            # The same "genuinely new install" gate: replies follow the
            # language the owner writes in (AGENT_LANGUAGE=auto), unless a
            # language was already chosen.
            if extra and not advisor_features._present(store, "AGENT_LANGUAGE"):
                extra["agent_language"] = "auto"
        error = start_practice(request, cash, extra)
        if error:
            return _page(request, 2, status_code=400, error=error,
                         chosen={"account_kind": "practice", "practice_cash": cash})
        _set_dismissed(request)
        return RedirectResponse("/setup?step=3", status_code=303)
    if kind != "alpaca":
        return _page(request, 2, status_code=400,
                     error="Choose the practice account or an Alpaca paper account.")
    updates = {}
    for field in ("alpaca_api_key", "alpaca_secret_key"):
        value = str(form.get(field, "")).strip()
        if value:
            updates[field] = value
    if alpaca_keys_missing(current.model_copy(update=updates)):
        return _page(request, 2, status_code=400, chosen={"account_kind": "alpaca"},
                     error="Enter both Alpaca keys, or choose the practice account "
                           "(it needs no keys).")
    # One cheap read-only call (the account) before anything is saved, so a
    # mistyped pair is caught here and not at the first order. Keys Alpaca
    # rejects are not saved. When Alpaca cannot be reached at all, the keys
    # ARE saved, and step 3 says plainly that they were not checked.
    merged = current.model_copy(update=updates)
    key = str(merged.alpaca_api_key or "").strip()
    secret = str(merged.alpaca_secret_key or "").strip()
    unchecked = False
    try:
        await run_in_threadpool(check_alpaca_keys, key, secret, bool(current.alpaca_paper))
    except Exception as exc:  # noqa: BLE001 — a failed check is a message, not a 500
        kind, message, detail = explain_broker_failure(exc, key, secret)
        if kind != "network":
            return _page(request, 2, status_code=400, chosen={"account_kind": "alpaca"},
                         error=message + " Nothing was saved."
                         + (f" (Details: {detail})" if kind == "other" else ""))
        unchecked = True
    if current.practice_mode:
        updates["practice_mode"] = "false"
    # ALPACA_PAPER is deliberately absent here, exactly as it is on the
    # settings page: switching to real money should require editing `.env`
    # by hand, never a control on a page reachable from the LAN.
    response = _save(request, updates,
                     redirect="/setup?step=3" + ("&keys=unchecked" if unchecked else ""),
                     step=2, chosen={"account_kind": "alpaca"})
    if response.status_code == 303:
        # Both required steps have now been answered, and the next page is
        # step 3 -- see STEPS_THAT_LEAVE_THE_WIZARD. Set here as well as on
        # the GET so the flag does not depend on the redirect being followed.
        _set_dismissed(request)
    return response


@router.post("/setup/meet")
def meet_advisor(request: Request) -> Response:
    """Step 3's main button: leave the wizard for the Desk, where the
    advisor opens the first conversation (allpath_trade/onboarding.py). The
    browser is put on the account the advisor trades on."""
    c = request.app.state.holder.get()
    _set_dismissed(request)
    onboarding.open_checklist(c.app_state)
    if onboarding.interview_allowed(c.app_state):
        # Only after a genuine first run: on an install that was working
        # before, "Re-run setup" must not start an interview on it.
        onboarding.offer_interview(c.app_state)
    onboarding.end_first_run(c.app_state)
    response = RedirectResponse("/#tab=chat", status_code=303)
    set_account_cookie(response, onboarding.INTERVIEW_ACCOUNT)
    return response


@router.post("/setup/open-chat")
def open_chat(request: Request) -> Response:
    """Straight into the shadow account's chat, where the import
    conversation happens. Sets the account cookie through `account_ctx`'s
    own setter rather than a second `set_cookie` call, so this cookie can
    never drift from the switcher's."""
    _set_dismissed(request)
    onboarding.end_first_run(request.app.state.holder.get().app_state)
    response = RedirectResponse("/chat?hint=import", status_code=303)
    set_account_cookie(response, "shadow")
    return response


def _dismiss(request: Request) -> Response:
    _set_dismissed(request)
    # V2 track C: leaving the wizard, by either door, opens the Desk's
    # "Finish setting up" checklist once (it never reopens after a dismiss).
    onboarding.open_checklist(request.app.state.holder.get().app_state)
    onboarding.end_first_run(request.app.state.holder.get().app_state)
    return RedirectResponse("/", status_code=303)


@router.post("/setup/checklist")
def show_checklist(request: Request) -> Response:
    """Settings -> Access: put the Desk's "Finish setting up" list back
    after it was hidden."""
    request.app.state.holder.get().app_state.set(onboarding.CHECKLIST_KEY, "open")
    return RedirectResponse("/", status_code=303)


@router.post("/setup/skip")
def skip(request: Request, step: str = Form("")) -> Response:
    """"Skip for now". On step 1 (the form sends `step=1`) it moves on to
    the account step, and the wizard stays open. From anywhere else, or
    without a step, it leaves the wizard."""
    if step.strip() == "1":
        _note_first_run(request, request.app.state.holder.get().settings)
        return RedirectResponse("/setup?step=2", status_code=303)
    return _dismiss(request)


@router.post("/setup/finish")
def finish(request: Request) -> Response:
    """Step 3's "Skip the questions": the same flag as skipping, and the
    interview is marked skipped so the Desk does not open it by itself. The
    checklist keeps offering it."""
    onboarding.skip_interview(request.app.state.holder.get().app_state)
    return _dismiss(request)


# -- the two test endpoints ------------------------------------------------
#
# Both take the values currently typed into the step (falling back to what
# is stored, so "Test" works on a page where the user only wants to check
# the key already on file), talk to the network in a threadpool, and
# persist NOTHING -- no `.env` write, no `rebuild()`, no components touched.


def _test_fragment(request: Request, *, ok: bool, message: str,
                   detail: str = "", llm_test: str = "") -> HTMLResponse:
    return templates.TemplateResponse(request, "_setup_test_result.html", {
        "ok": ok, "message": message, "detail": detail, "llm_test": llm_test})


def _sanitize_error(exc: BaseException, *secrets: str) -> str:
    """`ExceptionType: first 120 characters`, with every secret this call
    was given redacted first.

    Redaction before truncation, not after: a provider that echoes the
    offending API key back inside its error message would otherwise put it
    on the page whenever it appeared in the first 120 characters. Newlines
    are collapsed so a multi-line traceback-ish message can't push the
    rendered fragment down the page.
    """
    text = str(exc)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    text = " ".join(text.split())
    if len(text) > ERROR_CHARS:
        text = text[:ERROR_CHARS] + "…"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def explain_llm_failure(exc: BaseException, provider_id: str, model: str,
                        base_url: str = "") -> str:
    """One plain sentence on why the model test failed and what to do."""
    provider = PROVIDERS[provider_id]
    cause = exc.__cause__ if exc.__cause__ is not None else exc
    status = getattr(cause, "status_code", None)
    kind = classify_llm_error(exc)
    name = type(cause).__name__
    if "Connection" in name or "Timeout" in name:
        if provider_id == LOCAL:
            return (f"Could not reach {base_url}. Check that your model server "
                    "(Ollama, LM Studio, ...) is running and that the address is right.")
        return (f"Could not reach {provider.label}. Check your internet "
                "connection and try again.")
    if kind == "auth":
        return (f"{provider.label} rejected this key. Check that you copied the "
                "whole key and that it is a key for this provider.")
    if kind == "credits":
        where = f" at {provider.credit_url}" if provider.credit_url else ""
        return (f"The key is valid, but the {provider.label} account has no "
                f"credit. Add credit{where}, then test again.")
    if kind == "rate_limit":
        return (f"{provider.label} says this key has reached its rate or spending "
                "limit. Wait a little or raise the limit, then test again.")
    if status == 404:
        if provider_id == LOCAL and not base_url.rstrip("/").endswith("/v1"):
            return (f"The server at {base_url} answered, but not at this address. "
                    f"Most servers need /v1 at the end: try {base_url.rstrip('/')}/v1.")
        if provider_id == LOCAL:
            return (f"The server answered, but it has no model called \"{model}\". "
                    "Check the model name (for Ollama, the name `ollama list` shows).")
        return f"The key works, but {provider.label} has no model called \"{model}\"."
    return f"The test did not get an answer from {provider.label}."


@router.post("/setup/test-llm", response_class=HTMLResponse)
async def test_llm(request: Request) -> HTMLResponse:
    f = _llm_form(await request.form())
    if f["llm_provider"] not in PROVIDERS:
        return _test_fragment(request, ok=False, message=CHOOSE_PROVIDER)
    provider = PROVIDERS[f["llm_provider"]]
    current = request.app.state.holder.get().settings
    same_provider = normalize_llm_provider(current.llm_provider) == provider.id
    key = f["llm_api_key"] or str(getattr(current, provider.key_field, "") or "").strip()
    update: dict = {"llm_provider": provider.id, provider.key_field: key}
    if provider.id == LOCAL:
        base_url = f["llm_base_url"] or current.llm_base_url
        model = f["llm_model"] or (current.chat_model if same_provider else "")
        if not base_url or not model:
            return _test_fragment(
                request, ok=False,
                message="Enter the server address and the model name first.")
        update.update(llm_base_url=base_url, chat_model=model)
    else:
        base_url = ""
        if not key:
            return _test_fragment(request, ok=False, message="Enter an API key first.")
        models = {"chat_model": current.chat_model, "review_model": current.review_model,
                  "memory_model": current.memory_model}
        if not same_provider or not models_belong_to(provider.id, models):
            update.update(provider.default_models())

    # A throwaway Settings carrying only what is under test. Validated
    # (unlike `model_copy`) so a malformed address is reported as such; it
    # never reaches disk or the component graph.
    try:
        probe = Settings(_env_file=None, **{**current.model_dump(), **update})
    except ValidationError:
        return _test_fragment(
            request, ok=False,
            message="That server address does not look right. It should look like "
                    "http://localhost:11434/v1.")
    try:
        client = build_llm(probe, tier="chat")
        # `complete` is a blocking HTTP call; this route is `async def`
        # (it awaits the form), so it has to be pushed off the event loop
        # explicitly -- see routes/settings.py::test_email's own note.
        await run_in_threadpool(client.complete,
                                [{"role": "user", "content": PROBE_MESSAGE}])
    except Exception as exc:  # noqa: BLE001 — any failure is a failed test, not a 500
        return _test_fragment(
            request, ok=False,
            message=explain_llm_failure(exc, provider.id, probe.chat_model, base_url),
            detail=_sanitize_error(exc, key), llm_test=failure_kind(exc))
    return _test_fragment(request, ok=True,
                          message=f"It works. {client.model} answered.", llm_test="ok")


def _probe_account(key: str, secret: str, paper: bool):
    # Module-global `AlpacaBroker` on purpose (not a local import): it is
    # the seam this route's tests replace. Constructing the broker is part
    # of what runs in the threadpool -- `TradingClient`'s constructor is the
    # SDK's, and nothing guarantees it stays purely local.
    #
    # Whole-branch review (M5): `paper` comes from ALPACA_PAPER, not a
    # hardcoded True. The wizard only ever *onboards* a paper account, but
    # an install whose `.env` was hand-edited to live trading would
    # otherwise have its Test button authenticate against a different
    # endpoint than the app itself uses -- a green "Connected" for keys that
    # cannot place a single order here.
    return AlpacaBroker(key, secret, paper=paper).get_account()


def check_alpaca_keys(key: str, secret: str, paper: bool) -> None:
    """Step 2's check before saving Alpaca keys: raises when the account
    cannot be read. The seam tests replace (tests/conftest.py stubs it for
    every test, so no test reaches the network)."""
    _probe_account(key, secret, paper)


_NETWORK_WORDS = ("connection", "timeout", "timed out", "name resolution",
                  "temporary failure", "network is unreachable", "max retries")


def explain_broker_failure(exc: BaseException, key: str, secret: str) -> tuple[str, str, str]:
    """`(kind, one plain sentence, sanitized detail)` for a failed account
    read; kind is "rejected", "network" or "other"."""
    detail = _sanitize_error(exc, key, secret)
    lowered = detail.lower()
    if any(word in lowered for word in ("unauthorized", "forbidden", "401", "403")):
        return ("rejected", ("Alpaca rejected these keys. Check that both come from the "
                "Paper Trading side of your Alpaca dashboard and were copied in full."), detail)
    if isinstance(exc, (ConnectionError, TimeoutError)) or any(
            word in lowered for word in _NETWORK_WORDS):
        return ("network", ("Could not reach Alpaca. Check your internet connection and "
                "try again."), detail)
    return "other", "Alpaca did not accept the connection.", detail


@router.post("/setup/test-broker", response_class=HTMLResponse)
async def test_broker(request: Request) -> HTMLResponse:
    form = await request.form()
    current = request.app.state.holder.get().settings
    key = (str(form.get("alpaca_api_key", "")).strip()
           or str(current.alpaca_api_key or "").strip())
    secret = (str(form.get("alpaca_secret_key", "")).strip()
              or str(current.alpaca_secret_key or "").strip())
    if not (key and secret):
        return _test_fragment(
            request, ok=False,
            message="Enter both the API key and the secret key first.")
    try:
        account = await run_in_threadpool(_probe_account, key, secret,
                                          bool(current.alpaca_paper))
    except Exception as exc:  # noqa: BLE001 — any failure is a failed test, not a 500
        _kind, message, detail = explain_broker_failure(exc, key, secret)
        return _test_fragment(request, ok=False, message=message, detail=detail)
    # Whichever environment ALPACA_PAPER selects -- the default, and the only
    # one this wizard onboards, is the paper one.
    return _test_fragment(request, ok=True,
                          message=f"Connected · equity {money(account.equity)}")

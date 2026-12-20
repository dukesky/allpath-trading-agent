"""V2 track C: what happens between a fresh install and a working advisor.

Three things live here, all driven by two `app_state` keys that only the
setup wizard writes, so an install that never ran the new wizard is
untouched:

* the first conversation ("interview"): the advisor asks the new user,
  one plain question at a time, about horizon, goals, how much loss they
  can stand, the largest share one stock may take, how much cash to keep,
  what they hold or follow, and how hands-on they want to be, then drafts
  a first strategy for approval;
* the "Finish setting up" checklist the Desk shows until it is done or
  dismissed;
* where the answers are stored, so track D's plan profile can take them
  over: curated memory, layer `profile` (file `memory/user_profile.md`, the shared profile the shadow account also reads), one
  entry per topic, each starting with `Plan (<topic>):` and the topics
  spelled as in `PLAN_TOPICS`. They are written by the agent through its
  existing `memory_update` tool; `plan_answers` reads them back.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from allpath_trade.store.app_state import TELEGRAM_CHAT_ID_KEY

# app_state keys. Absent means "this install never went through the wizard".
INTERVIEW_KEY = "onboarding:interview"   # pending | active | done | skipped
CHECKLIST_KEY = "onboarding:checklist"   # open | dismissed

STARTED_KEY = "onboarding:interview_started"  # ISO time the interview went active
# V2 integration. FIRST_RUN_KEY: "running" while a first setup (one that
# started with something missing) is inside the wizard, "done" once it left;
# the wizard then hides the nav. SHADOW_KEY: "on" once the owner asked to
# track what they own at a real broker; until then (or until the shadow
# ledger holds anything) a practice install does not show the Shadow switch.
FIRST_RUN_KEY = "onboarding:first_run"
SHADOW_KEY = "onboarding:shadow"
PENDING, ACTIVE, DONE, SKIPPED = "pending", "active", "done", "skipped"
# Set while the first conversation is held up because the model did not
# answer: the plain failure kind (llm/health.failure_kind). Cleared by the
# next answered turn. LLM_PROBLEM_KEY: {"kind", "at"} while the AI model is
# known not to answer yet (the wizard saved a key whose test failed or was
# not run, or a first-run chat turn failed); it clears itself once any call
# succeeds after "at". Both are only ever written on a first-run install.
INTERVIEW_FAILED_KEY = "onboarding:interview_failed"
LLM_PROBLEM_KEY = "onboarding:llm_problem"
# An interview the model never closed (it did not call finish_first_session,
# and code did not see its work done: `interview_work_done`) ends by itself
# after this long, so its instructions do not ride along on
# every later conversation. The user can also end it from the checklist.
INTERVIEW_MAX_AGE = timedelta(hours=48)
INTERVIEW_ACCOUNT = "paper"

# The seven answers, in the order they are asked. The label is the exact text
# between "Plan (" and "):" in the profile entry. "one stock limit" and "cash
# to keep" are the two numbers the plan check needs (plan_profile reads them
# into max_position_weight and cash_floor_weight / cash_floor_value).
PLAN_TOPICS = ("horizon", "goals", "max loss", "one stock limit", "cash to keep",
               "holdings and interests", "involvement")

# What the app sends, as the user, to open the first conversation.
KICKOFF_MESSAGE = "Hi! I just finished setting up. Can you help me get started?"

INTERVIEW_NOTE = """\

## First conversation with a new user
This user has just installed the app and may be new to investing. Before \
anything else, get to know them. This section overrides the usual style for \
this conversation.

How to talk:
- Plain everyday English. No finance jargon; if a term is unavoidable, \
explain it in a few words. Keep every message short.
- Ask exactly ONE question per message, then stop and wait for the answer.
- Never promise or predict returns. Do not lecture.
- Start by greeting them, say in two sentences what you do (you help them \
turn their ideas into a written plan with clear rules, watch prices for \
them, and never place an order without their approval), then ask question 1.

The seven questions, in this order:
1. horizon: when might they need this money back -- within a year, in a few \
years, or ten years and more?
2. goals: what do they hope this money does for them (grow savings, learn \
how investing works, a specific purchase, income)?
3. max loss: how big a drop could they sit through without selling in a \
panic? Offer an example: "if $10,000 became $8,000 in a bad month, what \
would you do?"
4. one stock limit: what is the most of the account they want any one stock \
to take, as a share like 15%? If they do not know, offer a common starting \
point they can change any time: many people begin with no more than 10% in \
any one stock. Ask if they want to use that.
5. cash to keep: how much of the account do they want to always keep in \
cash, not invested, as a share like 10% or a dollar amount? If they do not \
know, offer a common starting point they can change any time: keeping about \
10% in cash. Ask if they want to use that.
6. holdings and interests: what do they already own or follow -- companies, \
funds, industries? "Nothing yet" is a fine answer.
7. involvement: do they want to approve every trade themselves, or let you \
act on your own within limits they set? Ask only that, in one question.

For questions 4 and 5, a starting point is only that: say it is a common \
place to begin that they can change, never that it is right for them or \
that it protects them from losses.

After EACH answer, save it at once with memory_update(layer="profile", \
action="add", text="Plan (<topic>): <their answer>"), with <topic> exactly \
one of: horizon, goals, max loss, one stock limit, cash to keep, holdings \
and interests, involvement. Write <their answer> as one sentence in their \
own voice, first person, the way they said it: "Plan (max loss): I could \
stand about a 20% drop", "Plan (involvement): I want to approve every \
trade". Keep their meaning and their words exactly: do not round, widen or \
add anything ("about ten years" stays "about ten years", never "ten years \
or more"), and never describe them ("wants to...", "could stand..."). \
When you repeat an answer back, use their words too. If they correct an \
answer later, use action="replace" with match="Plan (<topic>)". If they do not know, save \
"Plan (<topic>): not sure yet" and move on; never press.

The two limits are saved in a fixed shape with ONE number in digits, not \
in their words (if they took the starting point, save that number):
- one stock limit: "Plan (one stock limit): at most 15% in any one stock".
- cash to keep: the share or amount kept in CASH, never the share \
invested: "Plan (cash to keep): keep 10% in cash" or "Plan (cash to \
keep): keep $2,000 in cash". If they answered with the part they want to \
invest ("invest 90%"), work out the cash part (10%), say that number back \
to them and ask if it is right before you save it.
- If a limit comes with an exception or names a stock ("10%, unless it is \
NVDA"), or they give a range, save their words as they said them instead; \
no number is set from it, and they can set it on the Plan page later.

After question 7, still one question per message:
- First say back in three or four lines what you heard, and ask only \
whether it is right. Stop there and wait.
- In your next message, once they have confirmed (or after you fix what \
they corrected), suggest a first watchlist of two to four well-known, \
easily traded stocks or broad index funds that fit what they said, one \
line each on why, and ask which one they want to start with.
- When they pick one, look up its price with get_quote and draft ONE simple \
starter strategy with draft_strategy: a small position sized to the loss \
they said they can stand, within their one stock limit and leaving the \
cash they want to keep, one rule to buy on a dip and one rule to limit the loss, with authorization "confirm" so every order waits for their \
approval. Call get_quote and draft_strategy before you write anything about \
the strategy: no description, no numbers and no plan for it before \
draft_strategy has succeeded.
- After draft_strategy succeeds, describe the draft in exactly these three \
lines, with its own numbers (here the example's), and say nothing else about \
what it holds or aims for (target_weight is never mentioned; never list it \
as a "starting position"):
  Watches: AAPL, now $200.
  Would buy: $2,000, only if the price falls to $186 (each order waits for your approval).
  Would sell: everything, if the price falls to $160.
Then this line as it is: "Nothing is bought now, and nothing is bought when \
you approve it."
- Then say where it is and the two steps, in one or two plain sentences: \
it is waiting as "strategy draft N" under "Action needed"; approving the \
draft saves it, and then they turn it on from its strategy page (the card \
links there); its rules do nothing until it is on. Never say that approving \
alone sets up or arms the rules.
- As a separate, optional step, offer once to propose a first buy now \
through the normal order flow (propose_order; they approve it on its \
card), and leave it to them. Do not propose it unless they say yes.
- Then call finish_first_session(outcome="completed").

The draft_strategy call for the starter strategy has exactly this shape \
(here for AAPL at $200 on a $100,000 account with a 10% one stock limit). \
Copy it and change only the ticker, the id, the name, the thesis and the \
numbers:
strategy_id: "aapl-starter"
reason: "Your starter strategy for AAPL: buy a little on a dip, sell all if it falls too far."
yaml_text:
id: aapl-starter
name: AAPL starter
status: draft
authorization: confirm
horizon: long
bias: bullish
thesis: A small starter position in AAPL, a company you follow, with room to add later.
position:
  ticker: AAPL
  target_weight: '0.03'
  max_weight: '0.10'
rules:
- id: dip-buy
  type: soft
  condition: price < 186 and position_weight < 0.08
  action: buy $2000
- id: stop-loss
  type: hard
  condition: position_weight > 0 and price < 160
  action: sell all
review:
  cadence: weekly
  invalidation: The reason to own AAPL no longer holds.
Rules for the numbers: `position` needs `ticker` and `target_weight` \
(a share, '0.03' = 3%); `max_weight` is their one stock limit. A condition \
holds only plain numbers and the names price and position_weight: work the \
levels out yourself from the quote (about 7% below it for the dip, about \
their max loss below it for the stop) and write the results, never a \
formula like entry_price * 0.93. Each "buy $N" must fit inside their one \
stock limit and inside the safety limit for one order (below).

If you propose a plan edit in this conversation, its reason is shown to \
them as "Why:"; write it to them in plain words ("From your answers in our \
first conversation"), never about them or with app words like onboarding.

Names on the screen: the list of things waiting for their approval is \
called "Action needed" on the Desk. A tool result may call it "Pending"; \
always say "Action needed" to them.

If they say they want to skip the questions, call \
finish_first_session(outcome="skipped") and simply help with what they ask.
"""

PRACTICE_INTERVIEW_LINE = (
    "This is a practice account: mention once, early, that the money is "
    "virtual and nothing they do here can lose real money.")

_PLAN_ENTRY = re.compile(r"^\W*Plan \((?P<topic>[^)]+)\):\s*(?P<answer>.+?)\s*$")


def interview_state(app_state) -> str | None:
    value = app_state.get(INTERVIEW_KEY)
    if value == ACTIVE and app_state.get(STARTED_KEY) is None:
        # Marked active by something other than `begin_interview`: start the
        # clock now, so it still ends by itself.
        app_state.set(STARTED_KEY, datetime.now(UTC).isoformat())
    if value == ACTIVE and _overdue(app_state.get(STARTED_KEY)):
        app_state.set(INTERVIEW_KEY, SKIPPED)
        return SKIPPED
    return value if value in (PENDING, ACTIVE, DONE, SKIPPED) else None


def _overdue(started_raw: str | None) -> bool:
    try:
        started = datetime.fromisoformat(started_raw or "")
    except ValueError:
        return False
    return datetime.now(UTC) - started > INTERVIEW_MAX_AGE


def begin_interview(app_state) -> None:
    app_state.set(STARTED_KEY, datetime.now(UTC).isoformat())
    app_state.set(INTERVIEW_KEY, ACTIVE)


def offer_interview(app_state) -> None:
    """The wizard's "Start the conversation": the next Desk load opens it.
    A finished interview is not reopened."""
    if interview_state(app_state) not in (ACTIVE, DONE):
        app_state.set(INTERVIEW_KEY, PENDING)


def skip_interview(app_state) -> None:
    if interview_state(app_state) != DONE:
        app_state.set(INTERVIEW_KEY, SKIPPED)


def after_turn(app_state, account: str, failure: str | None, *,
               kickoff: bool = False) -> None:
    """Bookkeeping after a chat turn on a first-run install (ChatService
    calls it only when `interview_allowed`). `failure` is the plain kind of
    the model failure, or None when the model answered.

    A failed kickoff does not count: the interview goes back to not started
    (no key at all, so the Desk does not retry it by itself on every load;
    the checklist and the wizard's "Start the conversation" offer it again).
    A failure later in the interview leaves it active, so it can go on."""
    if failure is None:
        app_state.delete(INTERVIEW_FAILED_KEY)
        app_state.delete(LLM_PROBLEM_KEY)
        return
    note_llm_problem(app_state, failure)
    if account != INTERVIEW_ACCOUNT:
        return
    state = interview_state(app_state)
    if kickoff and state == ACTIVE:
        app_state.delete(INTERVIEW_KEY)
        app_state.delete(STARTED_KEY)
        app_state.set(INTERVIEW_FAILED_KEY, failure)
    elif state == ACTIVE:
        app_state.set(INTERVIEW_FAILED_KEY, failure)


def note_llm_problem(app_state, kind: str | None) -> None:
    """Record that the AI model is not answering (`kind`: a failure kind or
    "untested"), or clear it (`kind=None`)."""
    import json

    if kind is None:
        app_state.delete(LLM_PROBLEM_KEY)
        return
    app_state.set(LLM_PROBLEM_KEY, json.dumps(
        {"kind": kind, "at": datetime.now(UTC).isoformat()}))


def llm_problem(app_state, usage=None) -> str | None:
    """The plain reason the AI model is not answering yet, or None. A call
    that succeeded (any tier, per `llm_usage`) after the problem was noted
    clears it."""
    import json

    from allpath_trade.llm.health import FAILURE_REASONS

    raw = app_state.get(LLM_PROBLEM_KEY)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        kind, at = str(data["kind"]), str(data["at"])
    except (ValueError, KeyError, TypeError):
        app_state.delete(LLM_PROBLEM_KEY)
        return None
    if usage is not None:
        try:
            last_ok = max(usage.last_success_by_tier().values(), default="")
        except Exception:  # noqa: BLE001 -- a status line must not break a page
            last_ok = ""
        if last_ok and last_ok > at:
            app_state.delete(LLM_PROBLEM_KEY)
            return None
    return FAILURE_REASONS.get(kind, FAILURE_REASONS["other"])


def llm_problem_line(reason: str) -> str:
    return (f"The AI model is not answering yet: {reason}. "
            "Fix it in Settings \N{RIGHTWARDS ARROW} AI model.")


def mark_first_run(app_state) -> None:
    if app_state.get(FIRST_RUN_KEY) is None:
        app_state.set(FIRST_RUN_KEY, "running")


def end_first_run(app_state) -> None:
    if app_state.get(FIRST_RUN_KEY) == "running":
        app_state.set(FIRST_RUN_KEY, "done")


def first_run_in_progress(app_state) -> bool:
    return app_state.get(FIRST_RUN_KEY) == "running"


def interview_allowed(app_state) -> bool:
    """Whether the first conversation may run on this install at all: only
    after a genuine first run (the wizard was entered with something
    missing on an empty install, see `mark_first_run`'s callers). An
    install that was working before, re-running setup from Settings, never
    gets it: its agent is not told to interview anyone."""
    return app_state.get(FIRST_RUN_KEY) in ("running", "done")


# The tables that hold anything an owner did. All empty = a new install.
_USE_TABLES = ("conversation_turns", "pending_reviews", "trades", "shadow_positions",
               "shadow_orders", "shadow_cash")


def _files_in_use(settings) -> bool:
    """A strategy file, or agent memory with something written in it, under
    the install's folders. A brand-new `start` creates only the empty
    `strategies/paper` and `strategies/shadow` folders and no memory folder,
    so those do not count. Unreadable counts as in use."""
    from pathlib import Path

    try:
        strategies = getattr(settings, "strategies_dir", None)
        if strategies is not None and Path(strategies).is_dir():
            for path in Path(strategies).rglob("*"):
                if path.is_file() and path.suffix.lower() in (".yaml", ".yml"):
                    return True
        memory = getattr(settings, "memory_dir", None)
        if memory is not None and Path(memory).is_dir():
            for path in Path(memory).rglob("*"):
                if (path.is_file() and not path.name.startswith(".")
                        and path.read_text(errors="replace").strip()):
                    return True
    except OSError:
        return True
    return False


def install_is_empty(conn, settings=None) -> bool:
    """Whether nothing has happened on this install yet: no conversation,
    no review, no trade, nothing in the shadow ledger, and (with `settings`)
    no strategy file and no written agent memory on disk. Unreadable counts
    as not empty."""
    try:
        for table in _USE_TABLES:
            if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:  # noqa: S608
                return False
    except Exception:  # noqa: BLE001
        return False
    return settings is None or not _files_in_use(settings)


def shadow_used(c) -> bool:
    """Whether the shadow ledger holds anything (a position or cash)."""
    shadow = c.accounts.get("shadow")
    if shadow is None:
        return False
    try:
        return bool(shadow.broker.get_positions()) or shadow.broker.get_account().cash > 0
    except Exception:  # noqa: BLE001 -- a nav or checklist line must not break a page
        return False


def shadow_wanted(c) -> bool:
    """Whether the Shadow switch is shown on a practice install."""
    return c.app_state.get(SHADOW_KEY) == "on" or shadow_used(c)


def open_checklist(app_state) -> None:
    if app_state.get(CHECKLIST_KEY) is None:
        app_state.set(CHECKLIST_KEY, "open")


# The safety limits (the risk gate) as the interview states them, so the
# one stock limit the owner picks and the per-order cap are not a surprise
# later: a 10% limit on $100,000 is $10,000, above a $5,000 order cap.
SAFETY_INTERVIEW_LINE = (
    "Safety limits: separately from their plan, the app stops any single order "
    "above {order_cap} and any one stock above {weight_cap} of the account, even "
    "after they approve it. When you discuss question 4, say this in one plain "
    "sentence (for example: \"Separately, the app's safety limits stop any single "
    "order above {order_cap}, so a bigger position is built in more than one "
    "order.\"). Never propose a single buy above {order_cap}.")


def interview_prompt_note(app_state, account: str, broker=None, limits=None) -> str:
    """The system-prompt section for the first conversation, or "" when it
    does not apply (every install that never started the interview).
    `limits` (the account's `RiskLimits`, optional): adds one line with the
    safety limits' numbers."""
    if (account != INTERVIEW_ACCOUNT or not interview_allowed(app_state)
            or interview_state(app_state) != ACTIVE):
        return ""
    note = INTERVIEW_NOTE
    if limits is not None:
        try:
            from decimal import Decimal

            cap = Decimal(limits.max_order_value)
            weight = Decimal(limits.max_position_weight) * 100
            note = note + "\n" + SAFETY_INTERVIEW_LINE.format(
                order_cap=f"${cap:,.0f}", weight_cap=f"{weight.normalize():f}%") + "\n"
        except (AttributeError, TypeError, ValueError, ArithmeticError):
            pass
    if getattr(broker, "name", "") == "practice":
        note = f"{note}\n{PRACTICE_INTERVIEW_LINE}\n"
    return note


def finish_interview(app_state, *, skipped: bool = False, on_complete=None,
                     on_finish=None) -> str:
    """End the first conversation: what `finish_first_session` does, also
    used when code sees the interview's work is done (`interview_work_done`).
    Returns what `on_complete` returned ("" without it or when skipped)."""
    app_state.set(INTERVIEW_KEY, SKIPPED if skipped else DONE)
    extra = ""
    if not skipped and on_complete is not None:
        try:
            extra = on_complete() or ""
        except Exception:  # noqa: BLE001 -- the interview is finished either way
            extra = ""
    if on_finish is not None:
        on_finish()
    return extra


def interview_work_done(app_state, account: str, conn, memory) -> bool:
    """Whether the active first conversation has done its work, read from
    what code can see rather than from the model calling
    `finish_first_session` (real-model walks 5 and 6: it never did, so the
    interview stayed "In progress" and its instructions rode along on every
    later turn). Done means: all seven `Plan (...)` answers are saved and a
    strategy draft has been queued on this account since the interview
    started (any status: waiting, approved or rejected). An interview that
    stops short of that still ends by itself after `INTERVIEW_MAX_AGE`."""
    if account != INTERVIEW_ACCOUNT or interview_state(app_state) != ACTIVE:
        return False
    try:
        if set(plan_answers(memory)) != set(PLAN_TOPICS):
            return False
        started = app_state.get(STARTED_KEY) or ""
        row = conn.execute(
            "SELECT 1 FROM pending_reviews WHERE account = ? AND kind = 'strategy_revision'"
            " AND ts >= ? LIMIT 1", (account, started)).fetchone()
    except Exception:  # noqa: BLE001 -- unreadable: leave it to the time limit
        return False
    return row is not None


def register_interview_tool(registry, *, app_state, on_finish=None,
                            on_complete=None) -> None:
    """`finish_first_session`, offered only while the interview is active.

    `on_complete` (optional, only passed for an account with PLAN_PROFILE
    on): called once when the interview ends as completed; whatever text it
    returns is added to the tool result for the model. Without it the tool
    behaves exactly as before."""

    def finish_first_session(outcome: str = "completed") -> str:
        skipped = str(outcome).strip().lower() == "skipped"
        extra = finish_interview(app_state, skipped=skipped, on_complete=on_complete,
                                 on_finish=on_finish)
        if skipped:
            return "noted: the first-session questions are skipped; carry on normally"
        done = "noted: the first session is complete; carry on normally from here"
        return f"{done}\n{extra}" if extra else done

    registry.register(
        "finish_first_session",
        "Mark the first conversation with a new user as finished. Call it "
        "once, after the starter strategy is drafted (outcome=completed) or "
        "when the user asks to skip the questions (outcome=skipped).",
        {"type": "object", "properties": {
            "outcome": {"type": "string", "enum": ["completed", "skipped"]}},
         "required": ["outcome"]},
        finish_first_session)


# V2 integration: with PLAN_PROFILE on, the finished interview's answers
# become ONE proposed plan edit (plan_profile.import_interview, not direct:
# the model wrote the entries, so the owner confirms). Code shows the owner
# the exact lines under the advisor's closing reply; this tells the model.
PLAN_DRAFT_TOOL_NOTE = (
    "Their answers are now recorded as a DRAFT of their plan (plan edit #{id}); it is NOT "
    "saved. Code shows them the exact lines under your reply. In your closing message, "
    "tell them in one sentence to read it on the Plan page and press Accept if "
    "it is right; do not restate it and do not say the plan is saved. Later, do not "
    "say from memory that it is still waiting: the plan status in your instructions "
    "says whether it is, and a note in the conversation says when they accept or "
    "decline it.")


def plan_draft_notice(edit: dict) -> str:
    """What code shows the owner under the closing reply: the draft's own
    summary lines and where to confirm it."""
    lines = [f"Your answers, written up as a draft plan (plan edit {edit['id']}). Nothing is saved "
             "until you confirm it:"]
    lines += [f"• {line}" for line in edit["summary"]]
    lines.append(f"Open \"Plan\" at the top of the page to check it and press Accept, or "
                 f"reply \"confirm {edit['id']}\" here.")
    return "\n".join(lines)


def interview_plan_draft(conn, account: str) -> dict | None:
    """The open plan edit imported from the interview, if any (PLAN_PROFILE)."""
    from allpath_trade.plan_profile import PlanStore

    for edit in PlanStore(conn, account).edits("proposed"):
        if edit.get("source") == "interview":
            return edit
    return None


def plan_answers(memory) -> dict[str, str]:
    """The interview answers as stored: topic -> answer, for the topics
    answered so far. `memory` is the paper account's `MemoryStore`."""
    out: dict[str, str] = {}
    for entry in memory.entries("profile"):
        match = _PLAN_ENTRY.match(entry.strip())
        if match and match.group("topic").strip().lower() in PLAN_TOPICS:
            out[match.group("topic").strip().lower()] = match.group("answer")
    return out


# -- the "Finish setting up" checklist ---------------------------------------


def checklist(c) -> dict:
    """The checklist for components `c`: whether to show it, and its items.
    Each item: id, label, detail, done, optional, href."""
    from allpath_trade.web.setup_status import account_missing, llm_key_missing

    s = c.settings
    state = interview_state(c.app_state)
    paper = c.accounts[INTERVIEW_ACCOUNT]
    practice = getattr(paper.broker, "name", "") == "practice"
    docs = paper.strategies.load_all(status=None, errors=[])
    watching = [d for d in docs if d.status.value == "active"]
    has_pending = bool(paper.queue.list())
    if watching:
        strategy_detail = "Done. The advisor is watching prices for it."
        strategy_href = f"/strategies/{watching[0].id}"
    elif docs:
        strategy_detail = ("Saved, but not switched on yet. Open it and press Activate "
                           "so the advisor starts watching prices.")
        strategy_href = f"/strategies/{docs[0].id}"
    elif has_pending:
        strategy_detail = "A proposal is waiting for you under Action needed. Read it, then approve or reject."
        strategy_href = "/#tab=pending"
    else:
        strategy_detail = ("A strategy is a written plan for one stock: why you own it and "
                           "what to do when the price moves. Ask your advisor to draft one.")
        strategy_href = "/#tab=chat"
    holdings_done = shadow_used(c)
    alerts = bool((s.smtp_host and s.notify_to) or s.ntfy_url)

    llm_ready = not llm_key_missing(s)
    problem = llm_problem(c.app_state, getattr(c, "llm_usage", None)) if llm_ready else None
    failed = c.app_state.get(INTERVIEW_FAILED_KEY) if problem else None
    interview_action = None
    interview_href = "/#tab=chat"
    draft = None
    if state == DONE:
        from allpath_trade.config import account_flag

        if account_flag(s, "plan_profile", INTERVIEW_ACCOUNT):
            draft = interview_plan_draft(c.conn, INTERVIEW_ACCOUNT)
    if draft is not None:
        interview_detail = ("Done. Your answers are written up as a draft plan. Check it on "
                            "the Plan page and press Accept if it is right.")
        interview_href = "/plan"
    elif state == DONE:
        interview_detail = "Done. Your answers are on the Agent page under Profile."
    elif state == ACTIVE and failed:
        interview_detail = ("Paused: the AI model did not answer your last message. Once "
                            "it works, send your answer again in the Agent panel.")
        interview_action = "skip"
    elif state == ACTIVE:
        interview_detail = ("In progress: answer in the Agent panel. You can stop the "
                            "questions at any time.")
        interview_action = "skip"
    elif not llm_ready:
        interview_detail = "Connect an AI model first; your advisor needs one to talk."
    elif state == SKIPPED and llm_ready:
        interview_detail = "Skipped. You can still have this conversation any time."
        interview_action = "interview"
    elif failed:
        interview_detail = ("Not started yet: the AI model did not answer the first "
                            "message. Once it works, press Start now.")
        interview_action = "interview"
    else:
        interview_detail = ("Seven short questions about your goals, so its advice fits you. "
                            "About five minutes.")
        interview_action = "interview"
    items = [
        {"id": "model", "label": "Connect an AI model",
         "detail": (llm_problem_line(problem) if problem
                    else "The advisor thinks with it. One key is enough."),
         "done": llm_ready and not problem, "optional": False,
         "href": "/settings#model" if problem else "/setup?step=1"},
        {"id": "account",
         "label": "Practice account ready" if practice else "Choose an account to trade on",
         "detail": ("Virtual money, built in. No broker needed." if practice
                    else "A built-in practice account, or an Alpaca paper account."),
         "done": not account_missing(s), "optional": False, "href": "/setup?step=2"},
        {"id": "interview", "label": "Meet your advisor", "detail": interview_detail,
         "done": state == DONE, "optional": False, "href": interview_href,
         "action": interview_action},
        {"id": "strategy", "label": "Approve and switch on your first strategy",
         "detail": strategy_detail, "done": bool(watching), "optional": False,
         "href": strategy_href},
        {"id": "telegram", "label": "Get messages on your phone (Telegram)",
         "detail": "Approve or reject from your phone with one tap.",
         "done": bool(c.app_state.get(TELEGRAM_CHAT_ID_KEY)), "optional": True,
         "href": "/settings#telegram"},
        {"id": "alerts", "label": "Email or push alerts",
         "detail": "Hear about a proposal without keeping this page open.",
         "done": alerts, "optional": True, "href": "/settings#email"},
        {"id": "phone", "label": "Open this from your phone",
         "detail": ("For later: let your phone reach this computer (Settings, Access "
                    "explains how), then set the app's address there, so links in "
                    "messages work."),
         "done": bool(s.web_base_url), "optional": True, "href": "/settings#access"},
        {"id": "holdings", "label": "Track your real holdings",
         "detail": "Tell the advisor what you own elsewhere. It only keeps notes; it never connects to your broker.",
         "done": holdings_done, "optional": True, "href": "/settings#brokerage"},
    ]
    if not interview_allowed(c.app_state):
        # An install that was set up before the first conversation existed:
        # nothing to offer (and `/onboarding/interview/start` refuses it).
        items = [i for i in items if i["id"] != "interview"]
    required = [i for i in items if not i["optional"]]
    all_done = all(i["done"] for i in items)
    return {
        "show": c.app_state.get(CHECKLIST_KEY) == "open" and not all_done,
        "required_all_done": all(i["done"] for i in required),
        "interview": state,
        "llm_problem": problem,
        "practice": practice,
        "required_done": sum(1 for i in required if i["done"]),
        "required_total": len(required),
        "items": items,
    }

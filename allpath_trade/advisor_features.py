"""V2 integration: the advisor features (tracks B and D) as one group.

Every flag here is off by default (config.py) and stays off on every
existing install. Only the setup wizard, when it creates a NEW practice
account on an install with no Alpaca keys and none of these flags set,
writes them on (`fresh_install_updates`). Settings shows them under
"Advisor features" on a practice install or once a bare key is set in
`.env` (`panel_shown`), so the owner can switch each one off.
"""

from __future__ import annotations

import os

# (Settings field, label, one plain line). The order is the Settings order.
FEATURES: tuple[tuple[str, str, str], ...] = (
    ("plan_profile", "Your plan",
     ("Keep a written plan (horizon, limits, the loss you can stand) and check every proposal "
     "against it.")),
    ("impulse_guard", "Second look",
     "Pause a trade you ask for in chat when it goes against your plan, until you confirm it."),
    ("desk_context", "Share the open stock",
     ("When you message the advisor from the Desk, tell it which stock and strategy you have "
     "open.")),
    ("lessons", "Lessons",
     "Keep the lessons you accept and remind the advisor of them."),
    ("weekly_review", "Weekly review",
     "A short look back at your week, your plan and your decisions, every Friday."),
    ("daily_brief", "Daily brief",
     "A two-paragraph summary after each trading day, sent on Telegram once you connect it."),
    ("catch_up", "Catch-up",
     "After a few days away, start with what happened while you were gone."),
    ("decision_cards", "Decision cards",
     ("Proposals show the thesis, the position before and after, and what happens if you do "
     "nothing.")),
    ("compact_cards", "Short cards",
     ("Proposals lead with the trade and the advisor's view in a few lines. Decision cards "
     "need this.")),
    ("reflection_decision_history", "Remember my answers",
     ("The nightly review remembers what you rejected and does not ask again without new "
     "facts.")),
    ("revision_lifecycle", "Tidy proposals",
     ("A newer proposal for a strategy replaces the older one, and unanswered ones expire "
     "after a few days.")),
    ("reject_reasons", "Reject reasons",
     "When you reject something you can say why in one tap, so the advisor learns from it."),
    ("habits", "Habits",
     ("Find patterns in your own decisions, let you choose one to work on, and mention it when "
     "the moment comes again.")),
)
FIELDS = tuple(f for f, _label, _line in FEATURES)


def _env_keys(field: str) -> tuple[str, str]:
    return field.upper(), f"SHADOW_{field.upper()}"


def any_set(store) -> bool:
    """Whether any advisor flag (bare or SHADOW_) is set in `.env` or the
    process environment: the owner (or the wizard) has chosen already."""
    for field in FIELDS:
        for key in _env_keys(field):
            if key in os.environ or store.get(key) is not None:
                return True
    return False


def fresh_install_updates(store, settings, *, conn, app_state) -> dict[str, str]:
    """The flags to write when the wizard creates a new practice account:
    all on, or nothing unless this is a genuinely new install -- no Alpaca
    keys, none of these flags set (never overwrite a choice), a first run
    in progress in this wizard, and nothing done on the install yet (no
    conversation, review, trade or shadow ledger entry, no strategy file and
    no written agent memory). A long-running
    shadow-only install has no Alpaca keys either; it must not get them."""
    from allpath_trade import onboarding
    from allpath_trade.web.setup_status import alpaca_keys_missing

    if not alpaca_keys_missing(settings) or any_set(store):
        return {}
    if not onboarding.first_run_in_progress(app_state) or not onboarding.install_is_empty(conn, settings):
        return {}
    return {field: "true" for field in FIELDS}


def _present(store, key: str) -> bool:
    return key in os.environ or store.get(key) is not None


def panel_shown(store, settings) -> bool:
    """Whether Settings shows the "Advisor features" group: on a practice
    install, or once a bare (every-account) key is set. A `SHADOW_` key alone
    does not show it: the toggles read and write the bare keys, so on such
    an install (production has SHADOW_COMPACT_CARDS) they would mislead."""
    if getattr(settings, "practice_mode", False):
        return True
    return any(_present(store, field.upper()) for field in FIELDS)


def settings_rows(settings, store=None) -> list[dict]:
    """One row per feature. `shadow_own`: a SHADOW_ key overrides this one
    for the Shadow account, so the toggle does not decide it there."""
    return [{"field": f, "label": label, "line": line, "on": bool(getattr(settings, f, False)),
             "shadow_own": store is not None and _present(store, f"SHADOW_{f.upper()}")}
            for f, label, line in FEATURES]

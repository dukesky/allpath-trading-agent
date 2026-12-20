"""Real-model walk 3: the first-conversation note (onboarding.INTERVIEW_NOTE,
first run only) -- one question for involvement, answers saved in the
owner's own first-person words, the safety limits named where the one
stock limit is discussed, and an exact, working draft_strategy example."""

from __future__ import annotations

import re

from allpath_trade import onboarding
from allpath_trade.agent.tools import ToolRegistry
from allpath_trade.llm.base import ToolCall
from allpath_trade.risk.gate import RiskLimits
from allpath_trade.strategy.loader import parse_strategy_text
from tests.test_v2_cooloff import make


def _example() -> tuple[str, str, str]:
    note = onboarding.INTERVIEW_NOTE
    sid = re.search(r'^strategy_id: "([^"]+)"$', note, re.M).group(1)
    reason = re.search(r'^reason: "([^"]+)"$', note, re.M).group(1)
    yaml_text = note.split("yaml_text:\n", 1)[1].split("\nRules for the numbers", 1)[0]
    return sid, yaml_text + "\n", reason


def test_the_starter_example_is_a_valid_strategy_inside_the_default_limits():
    sid, yaml_text, _reason = _example()
    doc = parse_strategy_text(sid, yaml_text, authoring=True)
    assert doc.authorization.value == "confirm" and doc.status.value == "draft"
    assert [r.id for r in doc.rules] == ["dip-buy", "stop-loss"]
    # Numeric literals only, and every buy under the default per-order cap.
    for rule in doc.rules:
        assert "*" not in rule.condition and "entry_price" not in rule.condition
    assert all(int(r.action.split("$")[1]) <= RiskLimits().max_order_value
               for r in doc.rules if r.action.startswith("buy"))
    # 3% of $100,000 and a 10% cap: inside a 10% one stock limit.
    assert str(doc.position.target_weight) == "0.03" and str(doc.position.max_weight) == "0.10"


def test_the_starter_example_goes_through_the_draft_strategy_tool(tmp_path):
    t = make(tmp_path)
    sid, yaml_text, reason = _example()
    out = t.reg.execute(ToolCall(id="d", name="draft_strategy", arguments={
        "strategy_id": sid, "yaml_text": yaml_text, "reason": reason}))
    assert out.startswith("Queued as strategy draft "), out  # IMPULSE_GUARD on in make()


def test_involvement_is_one_question_and_seven_remain():
    note = onboarding.INTERVIEW_NOTE
    q7 = note.split("7. involvement:", 1)[1].split("\n\n", 1)[0]
    assert "how often" not in q7 and q7.count("?") == 1
    assert all(f"\n{n}. " in note for n in range(1, 8)) and "\n8. " not in note


def test_answers_are_saved_in_the_owners_own_first_person_words():
    note = onboarding.INTERVIEW_NOTE
    flat = " ".join(note.split())
    assert '"Plan (max loss): I could stand about a 20% drop"' in flat
    assert '"about ten years" stays "about ten years", never "ten years or more"' in flat
    assert 'never describe them ("wants to...", "could stand...")' in flat


def test_names_the_ui_uses():
    flat = " ".join(onboarding.INTERVIEW_NOTE.split())
    assert 'A tool result may call it "Pending"; always say "Action needed" to them.' in flat


class _State(dict):
    def set(self, k, v):
        self[k] = v

    def delete(self, k):
        self.pop(k, None)


def test_the_safety_limits_line_carries_the_numbers_only_on_a_first_run():
    state = _State()
    assert onboarding.interview_prompt_note(state, "paper", limits=RiskLimits()) == ""
    state.set(onboarding.FIRST_RUN_KEY, "done")
    onboarding.begin_interview(state)
    note = onboarding.interview_prompt_note(state, "paper", limits=RiskLimits())
    assert ("the app stops any single order above $5,000 and any one stock above 25% of "
            "the account") in note
    assert "Never propose a single buy above $5,000." in note
    assert "Safety limits:" not in onboarding.interview_prompt_note(state, "paper")

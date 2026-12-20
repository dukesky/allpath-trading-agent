"""setup-wizard T3: the `/setup` wizard itself.

The gate (T2, tests/test_web_setup_gate.py) is what sends a fresh install
here; this suite is about what it finds when it arrives -- the four steps,
what each save writes to `.env` (and, just as load-bearing, what it does
NOT write), the two test endpoints that touch the network but never disk,
and the "skip for now"/"finish" flag both of which the gate then reads.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import ClassVar

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

import allpath_trade.web.routes.setup as setup_route
from allpath_trade.broker.base import Account
from allpath_trade.config import Settings, SettingsStore
from allpath_trade.llm.base import LLMError
from allpath_trade.web.app import create_app
from allpath_trade.web.setup_status import SETUP_DISMISSED_KEY
from tests.helpers import assert_english_only
from tests.test_sentinel import FakeBroker


def _make_client(tmp_path, **settings_kwargs) -> TestClient:
    (tmp_path / "strategies").mkdir(exist_ok=True)
    # WEB_TOKEN on disk, not merely in the in-memory Settings: every save
    # below ends in `holder.rebuild()`, which reloads Settings straight from
    # this file -- without the token there the first rebuild would log the
    # already-authenticated test client out mid-test (the same reasoning
    # tests/test_web_settings.py's fixture spells out).
    SettingsStore(tmp_path / ".env").set("WEB_TOKEN", "secret")
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db",
                        strategies_dir=tmp_path / "strategies",
                        memory_dir=tmp_path / "memory", web_token="secret",
                        **settings_kwargs)
    return TestClient(create_app(settings, broker=FakeBroker()))


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A brand-new install: logged in, no LLM key, no Alpaca keys."""
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path) as c:
        c.post("/login", data={"token": "secret"})
        yield c


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, openrouter_api_key="sk-or-stored-key",
                      alpaca_api_key="alpaca-key", alpaca_secret_key="alpaca-secret") as c:
        c.post("/login", data={"token": "secret"})
        yield c


def env_keys(tmp_path) -> set[str]:
    return set(dotenv_values(tmp_path / ".env"))


def stored(tmp_path, key: str) -> str | None:
    return SettingsStore(tmp_path / ".env").get(key)


# -- which step you land on --------------------------------------------------


def test_the_default_step_is_the_first_incomplete_one(client):
    body = client.get("/setup").text
    assert 'data-step="1"' in body
    assert 'class="step on"' in body


def test_a_stored_llm_key_moves_the_default_step_to_alpaca(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, openrouter_api_key="k") as c:
        c.post("/login", data={"token": "secret"})
        assert 'data-step="2"' in c.get("/setup").text


def test_a_fully_configured_install_defaults_to_the_last_step(configured):
    assert 'data-step="3"' in configured.get("/setup").text


def test_setup_never_redirects_even_when_nothing_is_missing(configured):
    """The Settings "Re-run setup" link has to land somewhere, forever."""
    r = configured.get("/setup", follow_redirects=False)
    assert r.status_code == 200


def test_an_explicit_step_wins_over_the_default(client):
    assert 'data-step="3"' in client.get("/setup?step=3").text


@pytest.mark.parametrize("raw", ["0", "9", "abc", "", "-1"])
def test_a_garbled_step_falls_back_instead_of_failing(client, raw):
    r = client.get(f"/setup?step={raw}")
    assert r.status_code == 200
    assert 'data-step="1"' in r.text


def test_the_wizard_carries_no_setup_banner(client):
    assert "Setup is not finished" not in client.get("/setup").text


# -- what each step says -----------------------------------------------------


@pytest.mark.parametrize("step", [1, 2, 3])
def test_every_step_is_english_only(client, step):
    assert_english_only(client.get(f"/setup?step={step}").text)


def test_step_one_offers_four_providers_and_where_to_get_a_key(client):
    body = client.get("/setup?step=1").text
    assert "https://openrouter.ai/keys" in body
    assert "https://console.anthropic.com/settings/keys" in body
    assert "https://platform.openai.com/api-keys" in body
    for provider in ("openrouter", "anthropic", "openai", "local"):
        assert f'value="{provider}"' in body
    # A local server takes an address and a model name instead of a key.
    assert 'name="llm_base_url"' in body and 'name="llm_model"' in body
    assert "http://localhost:11434/v1" in body
    # No model pickers here: a default is chosen per provider.
    assert "chat_model" not in body


def test_step_two_walks_through_the_alpaca_signup(client):
    body = client.get("/setup?step=2").text
    assert "https://alpaca.markets" in body
    assert "Paper Trading" in body
    assert "Generate New Keys" in body
    assert "the secret is shown once" in body


def test_step_two_offers_the_practice_account_first(client):
    body = client.get("/setup?step=2").text
    assert 'value="practice" checked' in body
    assert 'value="alpaca"' in body
    assert "virtual money" in body and "Yahoo Finance" in body
    for amount in ("10000", "25000", "100000", "other"):
        assert f'name="practice_cash_choice" value="{amount}"' in body


def test_step_two_preselects_alpaca_on_an_install_that_has_its_keys(configured):
    assert 'value="alpaca" checked' in configured.get("/setup?step=2").text


def _as_first_run(c):
    """What a new install that went through the wizard has recorded."""
    from allpath_trade import onboarding

    c.app.state.holder.get().app_state.set(onboarding.FIRST_RUN_KEY, "done")
    return c


def test_step_three_introduces_the_advisor_and_can_be_skipped(configured):
    body = _as_first_run(configured).get("/setup?step=3").text
    assert "seven short questions" in body
    assert 'action="/setup/meet"' in body
    assert 'action="/setup/finish"' in body
    assert "Start the conversation" in body


def test_step_three_says_so_when_no_model_is_connected(client):
    body = client.get("/setup?step=3").text
    assert "no AI model is connected" in body
    assert 'type="submit" disabled' in body


def test_the_first_two_steps_can_be_skipped(client):
    for step in (1, 2):
        assert 'action="/setup/skip"' in client.get(f"/setup?step={step}").text


# -- secrets on the page -----------------------------------------------------


def test_the_llm_key_input_is_masked_and_never_prefilled(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    secret = "sk-or-v1-abcdefghijklmnop"
    with _make_client(tmp_path, openrouter_api_key=secret) as c:
        c.post("/login", data={"token": "secret"})
        body = c.get("/setup?step=1").text
        assert secret not in body
        assert "•" * 8 + secret[-4:] in body
        assert 'name="llm_api_key" type="password"' in body
        assert 'name="llm_api_key" type="password" value=' not in body


def test_the_alpaca_inputs_are_masked_and_never_prefilled(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, alpaca_api_key="alpaca-key-1234",
                      alpaca_secret_key="alpaca-secret-9876") as c:
        c.post("/login", data={"token": "secret"})
        body = c.get("/setup?step=2").text
        assert "alpaca-key-1234" not in body
        assert "alpaca-secret-9876" not in body
        assert "•" * 8 + "1234" in body
        assert "•" * 8 + "9876" in body
        assert "value=" not in _input_line(body, "alpaca_api_key")
        assert "value=" not in _input_line(body, "alpaca_secret_key")


def _input_line(body: str, field: str) -> str:
    for line in body.splitlines():
        if f'name="{field}"' in line:
            return line
    raise AssertionError(f"no input named {field!r} on the page")


# -- step 1: saving ----------------------------------------------------------


def test_step_one_writes_only_the_provider_and_its_key(client, tmp_path):
    r = client.post("/setup/step/1",
                    data={"llm_provider": "openrouter", "llm_api_key": "sk-or-typed"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup?step=2"
    assert env_keys(tmp_path) == {"WEB_TOKEN", "LLM_PROVIDER", "OPENROUTER_API_KEY"}
    assert stored(tmp_path, "LLM_PROVIDER") == "openrouter"
    assert stored(tmp_path, "OPENROUTER_API_KEY") == "sk-or-typed"


def test_step_one_writes_the_anthropic_key_when_anthropic_is_chosen(client, tmp_path):
    client.post("/setup/step/1",
                data={"llm_provider": "anthropic", "llm_api_key": "sk-ant-typed"})
    # The provider moved, so the three models moved with it: OpenRouter's
    # `anthropic/claude-...` ids mean nothing to Anthropic's own API.
    assert env_keys(tmp_path) == {"WEB_TOKEN", "LLM_PROVIDER", "ANTHROPIC_API_KEY",
                                  "CHAT_MODEL", "REVIEW_MODEL", "MEMORY_MODEL"}
    assert stored(tmp_path, "ANTHROPIC_API_KEY") == "sk-ant-typed"
    assert stored(tmp_path, "CHAT_MODEL") == "claude-sonnet-5-5"
    assert stored(tmp_path, "REVIEW_MODEL") == "claude-haiku-4-5"
    assert stored(tmp_path, "MEMORY_MODEL") == "claude-opus-5-5"


def test_step_one_takes_an_openai_key_and_its_default_models(client, tmp_path):
    r = client.post("/setup/step/1",
                    data={"llm_provider": "openai", "llm_api_key": "sk-openai-typed"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert stored(tmp_path, "LLM_PROVIDER") == "openai"
    assert stored(tmp_path, "OPENAI_API_KEY") == "sk-openai-typed"
    assert stored(tmp_path, "CHAT_MODEL") == "gpt-5.2"
    assert stored(tmp_path, "REVIEW_MODEL") == "gpt-5.2-mini"


def test_step_one_takes_a_local_server_without_a_key(client, tmp_path):
    r = client.post("/setup/step/1",
                    data={"llm_provider": "local", "llm_api_key": "",
                          "llm_base_url": "http://localhost:11434/v1/",
                          "llm_model": "qwen3:14b"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert stored(tmp_path, "LLM_PROVIDER") == "local"
    assert stored(tmp_path, "LLM_BASE_URL") == "http://localhost:11434/v1/"
    for tier in ("CHAT_MODEL", "REVIEW_MODEL", "MEMORY_MODEL"):
        assert stored(tmp_path, tier) == "qwen3:14b"
    assert "LLM_LOCAL_API_KEY" not in env_keys(tmp_path)
    settings = client.app.state.holder.get().settings
    assert settings.llm_base_url == "http://localhost:11434/v1"


@pytest.mark.parametrize("data", [
    {"llm_base_url": "http://localhost:11434/v1", "llm_model": ""},
    {"llm_base_url": "", "llm_model": "qwen3:14b"}])
def test_a_local_server_needs_both_an_address_and_a_model(client, tmp_path, data):
    r = client.post("/setup/step/1", data={"llm_provider": "local", **data},
                    follow_redirects=False)
    assert r.status_code == 400
    assert "address of your model server" in r.text
    assert env_keys(tmp_path) == {"WEB_TOKEN"}


def test_a_blank_key_keeps_the_stored_one(configured, tmp_path):
    SettingsStore(tmp_path / ".env").set("OPENROUTER_API_KEY", "sk-or-stored-key")
    configured.post("/setup/step/1", data={"llm_provider": "openrouter", "llm_api_key": ""})
    assert stored(tmp_path, "OPENROUTER_API_KEY") == "sk-or-stored-key"
    assert configured.app.state.holder.get().settings.openrouter_api_key == "sk-or-stored-key"


def test_the_saved_key_is_live_without_a_restart(client):
    client.post("/setup/step/1",
                data={"llm_provider": "anthropic", "llm_api_key": "sk-ant-typed"})
    s = client.app.state.holder.get().settings
    assert s.llm_provider == "anthropic"
    assert s.anthropic_api_key == "sk-ant-typed"


# -- step 1: an install on a provider the wizard doesn't offer ---------------
#
# Whole-branch review (Important 1). Settings offers three providers, the
# wizard's radios offer two. An `openai` install that followed "Re-run
# setup" landed on step 1 with the OpenRouter radio pre-checked (the old
# `_page` fallback) and, on a blank "Save & continue", had LLM_PROVIDER
# rewritten to `openrouter` -- a provider with no key -- which re-gated the
# whole app behind the setup wizard it had just walked out of.


@pytest.fixture
def openai_install(tmp_path, monkeypatch):
    """A working install on the one provider the wizard doesn't offer."""
    monkeypatch.chdir(tmp_path)
    store = SettingsStore(tmp_path / ".env")
    store.set("LLM_PROVIDER", "openai")
    store.set("OPENAI_API_KEY", "sk-openai-stored")
    with _make_client(tmp_path, llm_provider="openai",
                      openai_api_key="sk-openai-stored",
                      alpaca_api_key="alpaca-key",
                      alpaca_secret_key="alpaca-secret") as c:
        c.post("/login", data={"token": "secret"})
        yield c


def test_an_openai_install_lands_on_the_last_step(openai_install):
    assert 'data-step="3"' in openai_install.get("/setup").text


def test_step_one_preselects_an_openai_install_as_openai(openai_install):
    body = openai_install.get("/setup?step=1").text
    assert 'value="openai" checked' in body
    assert body.count(" checked") == 1
    assert_english_only(body)


def test_a_blank_save_on_an_openai_install_changes_nothing(openai_install, tmp_path):
    before = dict(dotenv_values(tmp_path / ".env"))
    r = openai_install.post("/setup/step/1",
                            data={"llm_provider": "openrouter", "llm_api_key": ""},
                            follow_redirects=False)
    assert r.status_code == 303
    assert dict(dotenv_values(tmp_path / ".env")) == before
    settings = openai_install.app.state.holder.get().settings
    assert settings.llm_provider == "openai"
    assert settings.openai_api_key == "sk-openai-stored"


def test_a_blank_save_does_not_re_gate_a_working_install(openai_install):
    openai_install.post("/setup/step/1",
                        data={"llm_provider": "openrouter", "llm_api_key": ""})
    # The gate is what a fresh GET anywhere else would hit.
    r = openai_install.get("/", follow_redirects=False)
    assert r.status_code == 200


def test_a_typed_key_still_switches_the_provider(openai_install, tmp_path):
    """The wizard is still how you MOVE an install to one of its two
    providers -- it just takes a key to do it, not a bare submit."""
    openai_install.post("/setup/step/1",
                        data={"llm_provider": "anthropic",
                              "llm_api_key": "sk-ant-typed"})
    assert stored(tmp_path, "LLM_PROVIDER") == "anthropic"
    assert stored(tmp_path, "ANTHROPIC_API_KEY") == "sk-ant-typed"
    assert stored(tmp_path, "OPENAI_API_KEY") == "sk-openai-stored"


def test_switching_to_a_provider_that_already_has_a_key_needs_no_retype(
        tmp_path, monkeypatch):
    """The other half of the rule: a blank submit DOES switch provider when
    the target already has a stored key, so rotating between two configured
    providers doesn't force a paste."""
    monkeypatch.chdir(tmp_path)
    store = SettingsStore(tmp_path / ".env")
    store.set("LLM_PROVIDER", "openrouter")
    store.set("OPENROUTER_API_KEY", "sk-or-stored")
    store.set("ANTHROPIC_API_KEY", "sk-ant-stored")
    with _make_client(tmp_path, llm_provider="openrouter",
                      openrouter_api_key="sk-or-stored",
                      anthropic_api_key="sk-ant-stored") as c:
        c.post("/login", data={"token": "secret"})
        c.post("/setup/step/1",
               data={"llm_provider": "anthropic", "llm_api_key": ""})
        assert stored(tmp_path, "LLM_PROVIDER") == "anthropic"
        assert c.app.state.holder.get().settings.llm_provider == "anthropic"


def test_a_blank_submit_never_switches_to_a_provider_with_no_key(client, tmp_path):
    """A fresh install, nothing stored anywhere: "Save & continue" with an
    empty box must not record a provider whose key is missing -- that is
    exactly the state the wizard exists to get out of."""
    r = client.post("/setup/step/1",
                    data={"llm_provider": "anthropic", "llm_api_key": ""},
                    follow_redirects=False)
    # V2 track C: and it says so, instead of moving on to step 2 with an
    # advisor that cannot answer. "Skip for now" is the way past.
    assert r.status_code == 400
    assert "Paste your Anthropic key first" in r.text
    assert 'value="anthropic" checked' in r.text
    assert env_keys(tmp_path) == {"WEB_TOKEN"}


def test_an_unknown_provider_is_refused_and_writes_nothing(client, tmp_path):
    r = client.post("/setup/step/1",
                    data={"llm_provider": "hotdog", "llm_api_key": "sk-typed"},
                    follow_redirects=False)
    assert r.status_code == 400
    assert env_keys(tmp_path) == {"WEB_TOKEN"}
    assert "sk-typed" not in r.text


# -- step 2: saving ----------------------------------------------------------


def test_step_two_writes_both_alpaca_keys(client, tmp_path):
    r = client.post("/setup/step/2",
                    data={"account_kind": "alpaca", "alpaca_api_key": "AK-typed",
                          "alpaca_secret_key": "AS-typed"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup?step=3"
    assert env_keys(tmp_path) == {"WEB_TOKEN", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"}
    assert stored(tmp_path, "ALPACA_API_KEY") == "AK-typed"
    assert stored(tmp_path, "ALPACA_SECRET_KEY") == "AS-typed"


def test_blank_alpaca_fields_keep_what_is_stored(configured, tmp_path):
    SettingsStore(tmp_path / ".env").set("ALPACA_API_KEY", "AK-stored")
    SettingsStore(tmp_path / ".env").set("ALPACA_SECRET_KEY", "AS-stored")
    configured.post("/setup/step/2", data={"account_kind": "alpaca", "alpaca_api_key": "",
                                           "alpaca_secret_key": ""})
    assert stored(tmp_path, "ALPACA_API_KEY") == "AK-stored"
    assert stored(tmp_path, "ALPACA_SECRET_KEY") == "AS-stored"


def test_step_two_refuses_half_a_key_pair(client, tmp_path):
    r = client.post("/setup/step/2",
                    data={"account_kind": "alpaca", "alpaca_api_key": "AK-typed",
                          "alpaca_secret_key": ""}, follow_redirects=False)
    assert r.status_code == 400
    assert "Enter both Alpaca keys" in r.text
    assert 'value="alpaca" checked' in r.text
    assert env_keys(tmp_path) == {"WEB_TOKEN"}


def test_step_two_can_fill_the_half_that_is_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, alpaca_api_key="AK-stored") as c:
        c.post("/login", data={"token": "secret"})
        r = c.post("/setup/step/2",
                   data={"account_kind": "alpaca", "alpaca_secret_key": "AS-typed"},
                   follow_redirects=False)
        assert r.status_code == 303
        assert env_keys(tmp_path) == {"WEB_TOKEN", "ALPACA_SECRET_KEY"}


def test_step_two_needs_a_choice(client, tmp_path):
    r = client.post("/setup/step/2", data={}, follow_redirects=False)
    assert r.status_code == 400
    assert env_keys(tmp_path) == {"WEB_TOKEN"}


def test_step_two_opens_the_practice_account_with_the_chosen_cash(client, tmp_path):
    r = client.post("/setup/step/2",
                    data={"account_kind": "practice", "practice_cash_choice": "25000"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup?step=3"
    assert stored(tmp_path, "PRACTICE_MODE") == "true"
    assert stored(tmp_path, "PRACTICE_STARTING_CASH") == "25000.00"
    assert "ALPACA_API_KEY" not in env_keys(tmp_path)
    assert flag(client) == "1"


def test_step_two_takes_another_practice_amount(client, tmp_path):
    client.post("/setup/step/2",
                data={"account_kind": "practice", "practice_cash_choice": "other",
                      "practice_cash": "$5,000"})
    assert stored(tmp_path, "PRACTICE_STARTING_CASH") == "5000.00"


def test_step_two_refuses_a_practice_amount_it_cannot_read(client, tmp_path):
    r = client.post("/setup/step/2",
                    data={"account_kind": "practice", "practice_cash_choice": "other",
                          "practice_cash": "a lot"}, follow_redirects=False)
    assert r.status_code == 400
    assert "Enter the practice cash as a number" in r.text
    assert env_keys(tmp_path) == {"WEB_TOKEN"}
    assert flag(client) is None


# -- step 3, skip, finish ----------------------------------------------------


def test_meeting_the_advisor_goes_to_the_desk_chat_and_offers_the_interview(configured):
    from allpath_trade import onboarding

    r = _as_first_run(configured).post("/setup/meet", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#tab=chat"
    state = configured.app.state.holder.get().app_state
    assert state.get(onboarding.INTERVIEW_KEY) == "pending"
    assert state.get(onboarding.CHECKLIST_KEY) == "open"
    assert configured.cookies.get("account") == "paper"
    assert flag(configured) == "1"


def test_finishing_from_step_three_skips_the_interview_and_opens_the_checklist(configured):
    from allpath_trade import onboarding

    r = configured.post("/setup/finish", follow_redirects=False)
    assert r.headers["location"] == "/"
    state = configured.app.state.holder.get().app_state
    assert state.get(onboarding.INTERVIEW_KEY) == "skipped"
    assert state.get(onboarding.CHECKLIST_KEY) == "open"


def test_skip_sets_the_dismissed_flag_and_goes_home(client):
    r = client.post("/setup/skip", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert client.app.state.holder.get().app_state.get(SETUP_DISMISSED_KEY) == "1"


def test_finish_sets_the_same_flag(client):
    r = client.post("/setup/finish", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert client.app.state.holder.get().app_state.get(SETUP_DISMISSED_KEY) == "1"


def test_skipping_lifts_the_gate(client):
    client.post("/setup/skip")
    assert client.get("/", follow_redirects=False).status_code == 200


def test_open_chat_switches_to_shadow_and_lands_on_the_import_hint(client):
    r = client.post("/setup/open-chat", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/chat?hint=import"
    assert client.cookies.get("account") == "shadow"


# -- test endpoints ----------------------------------------------------------


class _FakeLLM:
    model = "anthropic/claude-haiku-4.5"

    def __init__(self, boom: Exception | None = None) -> None:
        self.boom = boom
        self.calls: list[list[dict]] = []

    def complete(self, messages, tools=None):
        self.calls.append(messages)
        if self.boom:
            raise self.boom
        return SimpleNamespace(text="OK", input_tokens=1, output_tokens=1)


def test_test_llm_reports_the_model_that_replied(client, tmp_path, monkeypatch):
    fake = _FakeLLM()
    seen: dict = {}

    def build(settings, tier="chat", usage_store=None):
        seen["tier"] = tier
        seen["key"] = settings.openrouter_api_key
        return fake

    monkeypatch.setattr(setup_route, "build_llm", build)
    before = (tmp_path / ".env").read_text()
    r = client.post("/setup/test-llm",
                    data={"llm_provider": "openrouter", "llm_api_key": "sk-typed-probe"})
    assert r.status_code == 200
    assert "Passed." in r.text
    assert "It works. anthropic/claude-haiku-4.5 answered." in r.text
    assert "sk-typed-probe" not in r.text
    assert seen == {"tier": "chat", "key": "sk-typed-probe"}
    assert fake.calls == [[{"role": "user", "content": "Reply with OK."}]]
    assert (tmp_path / ".env").read_text() == before


def test_test_llm_falls_back_to_the_stored_key(configured, monkeypatch):
    seen: dict = {}

    def build(settings, tier="chat", usage_store=None):
        seen["key"] = settings.openrouter_api_key
        return _FakeLLM()

    monkeypatch.setattr(setup_route, "build_llm", build)
    configured.post("/setup/test-llm", data={"llm_provider": "openrouter", "llm_api_key": ""})
    assert seen["key"] == "sk-or-stored-key"


def test_test_llm_reports_a_failure_without_echoing_the_key(client, tmp_path, monkeypatch):
    typed = "sk-typed-probe"
    monkeypatch.setattr(
        setup_route, "build_llm",
        lambda settings, tier="chat", usage_store=None: _FakeLLM(
            RuntimeError(f"401 unauthorized for key {typed}")))
    before = (tmp_path / ".env").read_text()
    r = client.post("/setup/test-llm",
                    data={"llm_provider": "openrouter", "llm_api_key": typed})
    assert r.status_code == 200
    assert typed not in r.text
    assert "RuntimeError" in r.text
    assert "401 unauthorized" in r.text
    assert (tmp_path / ".env").read_text() == before


def test_test_llm_needs_a_key_from_somewhere(client, monkeypatch):
    monkeypatch.setattr(setup_route, "build_llm",
                        lambda *a, **k: pytest.fail("must not build a client"))
    r = client.post("/setup/test-llm", data={"llm_provider": "openrouter", "llm_api_key": ""})
    assert "Enter an API key first." in r.text


def test_a_long_error_is_truncated(client, monkeypatch):
    monkeypatch.setattr(
        setup_route, "build_llm",
        lambda settings, tier="chat", usage_store=None: _FakeLLM(RuntimeError("x" * 500)))
    r = client.post("/setup/test-llm",
                    data={"llm_provider": "openrouter", "llm_api_key": "k"})
    assert "x" * 120 in r.text
    assert "x" * 130 not in r.text


class _FakeAlpaca:
    last: ClassVar[dict] = {}

    def __init__(self, key, secret, paper=True):
        type(self).last = {"key": key, "secret": secret, "paper": paper}

    def get_account(self):
        return Account(equity=Decimal(100000), cash=Decimal(100000),
                       buying_power=Decimal(200000))


def test_test_broker_reports_the_equity_it_read(client, tmp_path, monkeypatch):
    monkeypatch.setattr(setup_route, "AlpacaBroker", _FakeAlpaca)
    before = (tmp_path / ".env").read_text()
    r = client.post("/setup/test-broker",
                    data={"alpaca_api_key": "AK-typed", "alpaca_secret_key": "AS-typed"})
    assert r.status_code == 200
    assert "Connected · equity $100,000.00" in r.text
    assert "AS-typed" not in r.text
    assert _FakeAlpaca.last == {"key": "AK-typed", "secret": "AS-typed", "paper": True}
    assert (tmp_path / ".env").read_text() == before


def test_test_broker_falls_back_to_the_stored_pair(configured, monkeypatch):
    monkeypatch.setattr(setup_route, "AlpacaBroker", _FakeAlpaca)
    configured.post("/setup/test-broker",
                    data={"alpaca_api_key": "", "alpaca_secret_key": ""})
    assert _FakeAlpaca.last == {"key": "alpaca-key", "secret": "alpaca-secret", "paper": True}


def test_test_broker_probes_the_environment_this_install_trades_in(
        tmp_path, monkeypatch):
    """Whole-branch review (M5): `ALPACA_PAPER=false` is a deliberate
    hand-edit of `.env`, and the wizard's Test button has to reach the same
    endpoint the app itself will -- a "Connected · equity ..." read off the
    paper API tells a live install nothing about the keys it actually uses.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(setup_route, "AlpacaBroker", _FakeAlpaca)
    with _make_client(tmp_path, alpaca_paper=False) as c:
        c.post("/login", data={"token": "secret"})
        c.post("/setup/test-broker",
               data={"alpaca_api_key": "AK", "alpaca_secret_key": "AS"})
    assert _FakeAlpaca.last["paper"] is False


def test_test_broker_needs_both_halves(client, monkeypatch):
    monkeypatch.setattr(setup_route, "AlpacaBroker",
                        lambda *a, **k: pytest.fail("must not build a broker"))
    r = client.post("/setup/test-broker",
                    data={"alpaca_api_key": "AK", "alpaca_secret_key": ""})
    assert "Enter both the API key and the secret key first." in r.text


def test_test_broker_reports_a_failure_without_echoing_the_secret(client, monkeypatch):
    class Boom:
        def __init__(self, key, secret, paper=True):
            pass

        def get_account(self):
            raise RuntimeError("403 forbidden for AS-typed")

    monkeypatch.setattr(setup_route, "AlpacaBroker", Boom)
    r = client.post("/setup/test-broker",
                    data={"alpaca_api_key": "AK-typed", "alpaca_secret_key": "AS-typed"})
    assert "AS-typed" not in r.text
    assert "RuntimeError" in r.text
    assert "403 forbidden" in r.text


def test_a_broker_failure_in_the_constructor_is_reported_too(client, monkeypatch):
    class Boom:
        def __init__(self, key, secret, paper=True):
            raise ValueError("bad key format")

    monkeypatch.setattr(setup_route, "AlpacaBroker", Boom)
    r = client.post("/setup/test-broker",
                    data={"alpaca_api_key": "AK", "alpaca_secret_key": "AS"})
    assert "ValueError" in r.text
    assert "bad key format" in r.text


# -- the wizard's own exits must not be bounced back to it -------------------
#
# Review round 2 (Important): step 3 and step 4 are almost entirely links and
# buttons OUT of the wizard -- Open Chat, the CSV import's confirm (which
# lands on /settings), and step 4's Telegram/notifications/chat links. While
# `setup_dismissed` is unset the gate (web/auth.py) 302s every one of those
# GETs straight back to /setup, so the exits were dead and the CSV import's
# "queued as #N" notice was lost on the way. Controller ruling: reaching
# step 3 IS the user's answer on both required keys, so serving step 3 or 4
# sets the flag. Steps 1-2 have no exit but "Skip for now", which sets it
# itself -- a fresh user loading step 1 stays gated.


def flag(client) -> str | None:
    return client.app.state.holder.get().app_state.get(SETUP_DISMISSED_KEY)


def test_open_chat_actually_reaches_the_chat_page(client):
    client.post("/setup/open-chat", follow_redirects=False)
    assert flag(client) == "1"
    r = client.get("/chat?hint=import", follow_redirects=False)
    assert r.status_code == 200


@pytest.mark.parametrize("step", [3])
def test_rendering_a_step_with_exits_lifts_the_gate(client, step):
    assert client.get(f"/setup?step={step}").status_code == 200
    assert flag(client) == "1"
    # ... and the links on those steps now land where they point.
    for path in ("/settings", "/chat", "/"):
        assert client.get(path, follow_redirects=False).status_code == 200


@pytest.mark.parametrize("path", ["/setup", "/setup?step=1", "/setup?step=2"])
def test_the_first_two_steps_leave_a_fresh_user_gated(client, path):
    """The flag is the wizard's own escape hatch, not a side effect of
    opening it: someone who loads step 1 and wanders off must still be
    redirected back here on their next page view."""
    assert client.get(path).status_code == 200
    assert flag(client) is None
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/setup"


def test_saving_step_two_lifts_the_gate(client):
    client.post("/setup/step/2",
                data={"account_kind": "alpaca", "alpaca_api_key": "AK",
                      "alpaca_secret_key": "AS"},
                follow_redirects=False)
    assert flag(client) == "1"


def test_a_csv_import_started_in_the_wizard_reaches_its_notice(client):
    """The embedded CSV form previews inline on step 3 but confirms on
    /settings -- which is exactly the redirect the gate used to eat, taking
    the "queued as #N" notice with it."""
    client.get("/setup?step=3")
    r = client.post("/settings/shadow/csv-confirm",
                    data={"csv_text": "AAPL,10,150\nCASH,1000\n"})
    assert r.status_code == 200
    assert "Ledger import queued for your approval as #1." in r.text


# -- nothing typed, nothing rebuilt -----------------------------------------


def _count_rebuilds(client, monkeypatch) -> list[int]:
    calls: list[int] = []
    holder = client.app.state.holder
    monkeypatch.setattr(holder, "rebuild", lambda *a, **k: calls.append(1))
    return calls


def test_an_all_blank_step_two_save_rebuilds_nothing(configured, monkeypatch):
    calls = _count_rebuilds(configured, monkeypatch)
    r = configured.post("/setup/step/2",
                        data={"account_kind": "alpaca", "alpaca_api_key": "",
                              "alpaca_secret_key": ""},
                        follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup?step=3"
    assert calls == []


def test_a_step_two_save_with_a_value_does_rebuild(configured, monkeypatch):
    calls = _count_rebuilds(configured, monkeypatch)
    configured.post("/setup/step/2",
                    data={"account_kind": "alpaca", "alpaca_api_key": "AK",
                          "alpaca_secret_key": ""}, follow_redirects=False)
    assert calls == [1]


# -- the model test's plain-language verdicts (V2 track C) -------------------


class _ProviderError(Exception):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class APIConnectionError(Exception):
    """Named like the SDKs' own connection error."""


def _failing_llm(monkeypatch, cause: Exception) -> None:
    from allpath_trade.llm.base import LLMError

    def build(settings, tier="chat", usage_store=None):
        error = LLMError(f"llm request failed: {cause}")
        error.__cause__ = cause
        return _FakeLLM(boom=error)

    monkeypatch.setattr(setup_route, "build_llm", build)


@pytest.mark.parametrize("cause, provider, expected", [
    (_ProviderError("Error code: 401 - bad key", 401), "openai",
     "OpenAI rejected this key."),
    (_ProviderError("Error code: 402 - insufficient credits", 402), "openrouter",
     "has no credit. Add credit at https://openrouter.ai/settings/credits"),
    (_ProviderError("Error code: 429 - rate limit", 429), "anthropic",
     "has reached its rate or spending limit"),
    (_ProviderError("Error code: 404 - no such model", 404), "anthropic",
     "has no model called"),
    (APIConnectionError("Connection error."), "openrouter",
     "Could not reach OpenRouter. Check your internet connection"),
])
def test_test_llm_says_in_plain_words_what_went_wrong(client, monkeypatch, cause,
                                                     provider, expected):
    _failing_llm(monkeypatch, cause)
    r = client.post("/setup/test-llm",
                    data={"llm_provider": provider, "llm_api_key": "sk-typed-probe"})
    assert r.status_code == 200
    assert "Did not work." in r.text and expected in r.text
    assert "Technical details" in r.text
    assert "sk-typed-probe" not in r.text


def test_test_llm_points_at_the_server_when_a_local_one_is_down(client, monkeypatch):
    _failing_llm(monkeypatch, APIConnectionError("Connection error."))
    r = client.post("/setup/test-llm",
                    data={"llm_provider": "local", "llm_model": "m",
                          "llm_base_url": "http://localhost:11434/v1"})
    assert "Could not reach http://localhost:11434/v1" in r.text
    assert "is running" in r.text


def test_test_llm_probes_a_local_server_with_the_typed_address_and_model(client, monkeypatch):
    seen: dict = {}

    def build(settings, tier="chat", usage_store=None):
        seen.update(provider=settings.llm_provider, url=settings.llm_base_url,
                    model=settings.chat_model)
        fake = _FakeLLM()
        fake.model = settings.chat_model
        return fake

    monkeypatch.setattr(setup_route, "build_llm", build)
    r = client.post("/setup/test-llm",
                    data={"llm_provider": "local", "llm_model": "qwen3:14b",
                          "llm_base_url": "http://localhost:11434/v1"})
    assert "It works. qwen3:14b answered." in r.text
    assert seen == {"provider": "local", "url": "http://localhost:11434/v1",
                    "model": "qwen3:14b"}


def test_test_llm_uses_the_new_providers_default_model(client, monkeypatch):
    seen: dict = {}

    def build(settings, tier="chat", usage_store=None):
        seen["model"] = settings.chat_model
        return _FakeLLM()

    monkeypatch.setattr(setup_route, "build_llm", build)
    client.post("/setup/test-llm", data={"llm_provider": "openai", "llm_api_key": "k"})
    assert seen == {"model": "gpt-5.2"}


def test_test_llm_needs_an_address_and_a_model_for_a_local_server(client):
    r = client.post("/setup/test-llm", data={"llm_provider": "local"})
    assert "Enter the server address and the model name first." in r.text


# -- evaluator round 1 -------------------------------------------------------


def test_a_local_address_typed_without_http_is_completed(client, tmp_path):
    r = client.post("/setup/step/1",
                    data={"llm_provider": "local", "llm_base_url": "localhost:11434/v1",
                          "llm_model": "m"}, follow_redirects=False)
    assert r.status_code == 303
    assert stored(tmp_path, "LLM_BASE_URL") == "http://localhost:11434/v1"


def test_a_local_address_that_is_not_one_gets_a_plain_sentence(client, tmp_path):
    r = client.post("/setup/step/1",
                    data={"llm_provider": "local", "llm_base_url": "ftp://x", "llm_model": "m"},
                    follow_redirects=False)
    assert r.status_code == 400
    assert "That server address does not look right" in r.text
    assert "Value error" not in r.text and "llm_base_url:" not in r.text


def test_test_llm_suggests_v1_when_the_address_lacks_it(client, monkeypatch):
    _failing_llm(monkeypatch, _ProviderError("Error code: 404 - not found", 404))
    r = client.post("/setup/test-llm",
                    data={"llm_provider": "local", "llm_model": "m",
                          "llm_base_url": "http://localhost:11434"})
    assert "try http://localhost:11434/v1" in r.text


def test_step_three_does_not_say_set_up_when_it_is_not(client):
    body = client.get("/setup?step=3").text
    assert "You are set up" not in body
    assert "No account is chosen yet" in body


def test_test_broker_explains_rejected_keys(client, monkeypatch):
    def boom(key, secret, paper):
        raise RuntimeError('{"message": "unauthorized."}')

    monkeypatch.setattr(setup_route, "_probe_account", boom)
    r = client.post("/setup/test-broker",
                    data={"alpaca_api_key": "AK", "alpaca_secret_key": "AS"})
    assert "Alpaca rejected these keys." in r.text and "Paper Trading side" in r.text
    assert "Technical details" in r.text


def test_a_local_address_with_spaces_is_refused(client, tmp_path):
    r = client.post("/setup/step/1",
                    data={"llm_provider": "local", "llm_base_url": "not a url at all",
                          "llm_model": "m"}, follow_redirects=False)
    assert r.status_code == 400 and "does not look right" in r.text
    assert env_keys(tmp_path) == {"WEB_TOKEN"}


# -- real first-run walk, 2026-12-19 ----------------------------------------


def test_step_one_preselects_the_one_provider_that_already_has_a_key(tmp_path, monkeypatch):
    """OPENAI_API_KEY in the environment, no LLM_PROVIDER anywhere: OpenAI is
    selected (and shows its stored key), not OpenRouter with "not set"."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-from-env-1234")
    with _make_client(tmp_path) as c:
        c.post("/login", data={"token": "secret"})
        body = c.get("/setup?step=1").text
        assert 'value="openai" checked' in body and body.count(" checked") == 1
        assert "sk-openai-from-env-1234" not in body


def test_an_explicit_provider_wins_over_a_lone_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, llm_provider="openrouter",
                      openai_api_key="sk-openai-stored") as c:
        c.post("/login", data={"token": "secret"})
        assert 'value="openrouter" checked' in c.get("/setup?step=1").text


def test_two_keys_and_no_provider_keep_the_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, openai_api_key="sk-a", anthropic_api_key="sk-b") as c:
        c.post("/login", data={"token": "secret"})
        assert 'value="openrouter" checked' in c.get("/setup?step=1").text


NO_CREDITS = ("Error code: 429 - {'error': {'message': 'You have no credits remaining.', "
              "'type': 'insufficient_quota', 'param': None, "
              "'code': 'credit_balance_exhausted'}}")


def test_an_out_of_credit_429_is_explained_as_no_credit(client, monkeypatch):
    class RateLimitError(Exception):
        status_code = 429

    def boom():
        try:
            raise LLMError(f"llm request failed: {NO_CREDITS}") from RateLimitError(NO_CREDITS)
        except LLMError as err:
            return err

    monkeypatch.setattr(setup_route, "build_llm",
                        lambda settings, tier="chat", usage_store=None: _FakeLLM(boom()))
    r = client.post("/setup/test-llm", data={"llm_provider": "openai", "llm_api_key": "sk-x"})
    assert "has no credit" in r.text and "rate or spending limit" not in r.text
    assert 'name="llm_test" value="credits"' in r.text
    assert "You can still save and continue" in r.text


def test_a_passed_test_marks_the_form_as_tested(client, monkeypatch):
    monkeypatch.setattr(setup_route, "build_llm",
                        lambda settings, tier="chat", usage_store=None: _FakeLLM())
    r = client.post("/setup/test-llm", data={"llm_provider": "openrouter", "llm_api_key": "k"})
    assert 'name="llm_test" value="ok"' in r.text


def _problem_line(c) -> str | None:
    body = c.get("/setup?step=2").text
    if 'id="llm-problem"' not in body:
        return None
    return body.split('id="llm-problem">', 1)[1].split("<a", 1)[0].strip()


@pytest.mark.parametrize("tested,reason", [
    ("credits", "its account has run out of credit"),
    ("", "the key was saved without a successful test"),
    ("auth", "it did not accept the key"),
])
def test_continuing_without_a_passed_test_is_said_plainly(client, tested, reason):
    r = client.post("/setup/step/1", data={"llm_provider": "openrouter",
                                           "llm_api_key": "sk-or-new", "llm_test": tested},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup?step=2"
    assert _problem_line(client) == (
        f"The AI model is not answering yet: {reason}. Fix it in Settings → AI model.")
    assert 'id="llm-problem"' in client.get("/setup?step=3").text
    assert 'id="llm-problem"' not in client.get("/setup?step=1").text


def test_a_passed_test_or_a_later_successful_call_clears_the_warning(client):
    client.post("/setup/step/1", data={"llm_provider": "openrouter",
                                       "llm_api_key": "sk-or-new", "llm_test": "credits"})
    assert _problem_line(client) is not None
    client.post("/setup/step/1", data={"llm_provider": "openrouter",
                                       "llm_api_key": "sk-or-newer", "llm_test": "ok"})
    assert _problem_line(client) is None

    client.post("/setup/step/1", data={"llm_provider": "openrouter",
                                       "llm_api_key": "sk-or-third", "llm_test": ""})
    assert _problem_line(client) is not None
    # Any successful model call afterwards (recorded in llm_usage) clears it.
    import time

    time.sleep(0.01)
    client.app.state.holder.get().llm_usage.record(
        tier="chat", model="m", input_tokens=1, output_tokens=1, purpose="")
    assert _problem_line(client) is None


def test_a_blank_untested_save_on_a_working_install_says_nothing(configured):
    configured.post("/setup/step/1", data={"llm_provider": "openrouter", "llm_api_key": ""})
    assert _problem_line(configured) is None


def test_step_one_words_need_no_jargon(client):
    body = client.get("/setup?step=1").text
    assert "API access" not in body
    assert "tool calling (function calling)" not in body
    assert "can use tools" in body
    assert "does not pay for use by other apps like this one" in body


def test_step_two_explains_paper_trading_where_it_names_it(client):
    body = client.get("/setup?step=2").text
    alpaca = body[body.index('<div data-for="alpaca" hidden>'):]
    assert "Paper Trading</strong> (Alpaca's name for its practice account" in alpaca
    practice = body[body.index('<div data-for="practice" hidden>'):
                    body.index('<div data-for="alpaca" hidden>')]
    assert "Paper Trading" not in practice


# Real-model walk 3: with a key already in the environment, sign-in goes
# straight to step 2; it says which AI model is used and links back.

def test_step_two_names_the_ai_model_already_set_up(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with _make_client(tmp_path, openrouter_api_key="k",
                      chat_model="anthropic/claude-sonnet-5") as c:
        c.post("/login", data={"token": "secret"})
        body = c.get("/setup?step=2").text
        assert ('AI model: OpenRouter, anthropic/claude-sonnet-5. It was already set up, '
                'so step 1 is done. <a href="/setup?step=1">Change it in step 1</a>') in body


def test_step_two_says_nothing_about_a_model_without_a_key(client):
    assert 'id="llm-in-use"' not in client.get("/setup?step=2").text

"""The model providers a user can pick, in one place (V2 track C).

The setup wizard, the Settings page, the setup gate and `llm/factory.py`
all need the same answers: which providers exist, which setting holds each
one's key, and which models to start with. The default models are the
entries the repo already ships in `Settings` (OpenRouter) and in
`web/models_catalog.py::FALLBACK_MODELS` (Anthropic, OpenAI); no id is
introduced here.
"""

from __future__ import annotations

from dataclasses import dataclass

LOCAL = "local"
# Sent as the API key to a local server that asks for none (Ollama, LM
# Studio): the OpenAI SDK refuses an empty key.
LOCAL_PLACEHOLDER_KEY = "local"


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    key_field: str            # the Settings field holding the key
    chat_model: str
    review_model: str
    memory_model: str
    key_url: str = ""         # where a user creates a key
    credit_url: str = ""      # where a user adds credit
    needs_base_url: bool = False

    def default_models(self) -> dict[str, str]:
        return {"chat_model": self.chat_model, "review_model": self.review_model,
                "memory_model": self.memory_model}


PROVIDERS: dict[str, Provider] = {p.id: p for p in (
    Provider("openrouter", "OpenRouter", "openrouter_api_key",
             chat_model="anthropic/claude-sonnet-5.5",
             review_model="anthropic/claude-haiku-4.5",
             memory_model="anthropic/claude-opus-5.5",
             key_url="https://openrouter.ai/keys",
             credit_url="https://openrouter.ai/settings/credits"),
    Provider("anthropic", "Anthropic", "anthropic_api_key",
             chat_model="claude-sonnet-5-5", review_model="claude-haiku-4-5",
             memory_model="claude-opus-5-5",
             key_url="https://console.anthropic.com/settings/keys",
             credit_url="https://console.anthropic.com/settings/billing"),
    Provider("openai", "OpenAI", "openai_api_key",
             chat_model="gpt-5.2", review_model="gpt-5.2-mini", memory_model="gpt-5.2",
             key_url="https://platform.openai.com/api-keys",
             credit_url="https://platform.openai.com/settings/organization/billing"),
    # A model server on the user's own machine or network that speaks the
    # OpenAI chat API. The user names the model; one model serves all tiers.
    Provider(LOCAL, "Local model", "llm_local_api_key",
             chat_model="", review_model="", memory_model="", needs_base_url=True),
)}


def get_provider(provider_id: str) -> Provider | None:
    return PROVIDERS.get(provider_id)


def models_belong_to(provider_id: str, models: dict[str, str]) -> bool:
    """Whether the stored model ids look like they are for this provider.
    OpenRouter ids are `vendor/model`; Anthropic and OpenAI ids have no
    slash. A local server takes whatever name the user typed."""
    values = [v for v in models.values() if v]
    if provider_id == LOCAL:
        return bool(values)
    if not values:
        return False
    if provider_id == "openrouter":
        return all("/" in v for v in values)
    if provider_id == "anthropic":
        return all("/" not in v and v.startswith("claude") for v in values)
    if provider_id == "openai":
        return all("/" not in v and not v.startswith("claude") for v in values)
    return True

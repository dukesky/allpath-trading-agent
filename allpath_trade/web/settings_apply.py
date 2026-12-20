"""V2 track C: write a few settings and make them live, for the onboarding
routes. The same sequence as the Settings page's own save
(routes/settings.py) and the wizard's (routes/setup.py): validate the
settings that would result, write `.env`, rebuild the components, and drop
every account's cached chat session."""

from __future__ import annotations

from fastapi import Request
from pydantic import ValidationError

from allpath_trade.config import Settings, describe_validation_error


def apply_settings(request: Request, updates: dict[str, str]) -> str:
    """Apply `updates` (field name -> value). Returns "" on success, or one
    readable sentence when the result would not load; nothing is written
    then."""
    holder = request.app.state.holder
    candidate = holder.get().settings.model_dump()
    candidate.update(updates)
    try:
        Settings(_env_file=None, **candidate)
    except ValidationError as exc:
        return "Could not save: " + describe_validation_error(exc)
    if not updates:
        return ""
    store = holder.store()
    for field, value in updates.items():
        store.set(field.upper(), value)
    holder.rebuild()
    for service in request.app.state.chat_services.values():
        service.invalidate()
    return ""

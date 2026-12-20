"""Shared plumbing for the `/api/v1` JSON API (V2 Track A).

Every endpoint answers for ONE account. It is the `?account=` query param
when given (validated against `store.accounts.ACCOUNTS`; anything else is a
400, never a silent fallback the caller could mistake for the account it
asked for), else the browser's own account cookie -- the same switch the
pages use (`account_ctx.current_account`).

JSON shape rules, kept in one place so a phone client can rely on them:
money, prices and quantities are JSON numbers (floats) -- this is a display
API, never an order-entry one, so float rounding cannot move money; a value
the backend does not know is `null`, never `0`; timestamps are the stored
UTC ISO-8601 strings, untouched.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, Request

from allpath_trade.store.accounts import is_valid_account
from allpath_trade.web.account_ctx import bundle_for, current_account
from allpath_trade.web.deps import components


def api_account(request: Request) -> str:
    raw = request.query_params.get("account")
    if raw is None or raw == "":
        return current_account(request)
    if not is_valid_account(raw):
        raise HTTPException(status_code=400, detail=f"unknown account: {raw!r}")
    return raw


def api_bundle(request: Request):
    """`(account, components, bundle)` for the request's account."""
    account = api_account(request)
    c = components(request)
    return account, c, bundle_for(c, account)


def num(value: Any) -> float | None:
    """A Decimal/int/float/str number as a JSON float; None stays None, and
    anything that will not parse becomes None rather than raising."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        return value
    try:
        return float(Decimal(str(value)))
    except (ArithmeticError, ValueError, TypeError):
        return None


def jsonable(value: Any) -> Any:
    """Recursively turn Decimals, datetimes, enums and pydantic models into
    JSON-safe values."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if hasattr(value, "model_dump"):
        return jsonable(value.model_dump(mode="json"))
    if hasattr(value, "value") and type(value).__module__.startswith("allpath_trade"):
        return value.value
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [jsonable(v) for v in value]
    return value


def loads_or_none(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None

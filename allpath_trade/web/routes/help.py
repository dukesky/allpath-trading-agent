"""V2 track C: `/help/words`, the list behind every "What do these words
mean?" link (web/glossary.py)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from allpath_trade.web.glossary import glossary_rows
from allpath_trade.web.routes.dashboard import nav_context
from allpath_trade.web.templating import templates

router = APIRouter()


@router.get("/help/words", response_class=HTMLResponse)
def words(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "help_words.html", {
        "page": "help", "rows": glossary_rows(), **nav_context(request)})

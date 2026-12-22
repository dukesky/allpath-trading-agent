from __future__ import annotations

import hmac
import re
import secrets
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from allpath_trade.config import Settings, SettingsStore
from allpath_trade.web.setup_status import should_redirect_to_setup
from allpath_trade.web.templating import templates

COOKIE = "allpath_session"
REMEMBER_SECONDS = 30 * 24 * 3600
PUBLIC_PATHS = {"/login", "/healthz", "/welcome"}
# V2 track C: how long the one-time sign-in link `allpath-trade start`
# opens in the browser stays valid.
START_TICKET_SECONDS = 15 * 60
# V2 Track A: the JSON API. Same token as the pages; an unauthenticated
# call gets a 401 JSON body rather than a login-page redirect a client
# would have to parse.
API_PREFIX = "/api/"


def safe_next(raw: str | None) -> str:
    """A post-login destination that can only ever be a path on THIS app.

    Deep links (a Telegram "open in web" link, a bookmarked /day/2026-12-17)
    land on /login?next=<path> when the session has lapsed. Anything that is
    not a plain same-origin absolute path -- a full URL, a protocol-relative
    `//host`, a backslash trick browsers normalise to `//`, a control
    character, the login page itself -- falls back to `/`."""
    if not raw or len(raw) > 2048:
        return "/"
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        return "/"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return "/"
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        return "/"
    if parts.path.rstrip("/") in ("/login", "/logout") or parts.path.startswith(API_PREFIX):
        return "/"
    return raw


def _login_location(request: Request) -> str:
    """`/login`, carrying the page the visitor asked for as `next` -- only
    for a plain GET of a page (never a POST, an htmx fragment or the API)."""
    if request.method != "GET" or request.headers.get("hx-request") == "true":
        return "/login"
    target = request.url.path
    if request.url.query:
        target = f"{target}?{request.url.query}"
    if safe_next(target) == "/":
        return "/login"
    return f"/login?next={quote(target, safe='')}"


def ensure_token(store: SettingsStore, settings: Settings) -> str:
    """Return the access token, generating and persisting one on first run."""
    if settings.web_token:
        return settings.web_token
    token = secrets.token_urlsafe(24)
    store.set("WEB_TOKEN", token)
    settings.web_token = token
    return token


def issue_start_ticket(app: FastAPI) -> str:
    """A one-time sign-in ticket for `allpath-trade start` (V2 track C), so
    a first-time user lands in the app without copying a token out of the
    terminal. Held in memory only; `/welcome?k=<ticket>` trades it for the
    session cookie once, within START_TICKET_SECONDS, and only for a
    request that comes from this computer. `serve` never issues one, so on
    a server started that way `/welcome` only ever redirects to `/login`."""
    import time

    ticket = secrets.token_urlsafe(24)
    app.state.start_ticket = {"value": ticket,
                              "expires": time.monotonic() + START_TICKET_SECONDS}
    return ticket


# Headers a proxy in front of the app adds. Behind one (`tailscale serve`,
# a local nginx/caddy) every request reaches the app from 127.0.0.1, so a
# loopback client address proves nothing; any of these means "forwarded".
FORWARDING_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host",
                      "x-forwarded-proto", "x-forwarded-port", "x-forwarded-server",
                      "x-real-ip", "x-client-ip", "true-client-ip", "cf-connecting-ip",
                      "fastly-client-ip", "via", "tailscale-user-login",
                      "tailscale-user-name", "tailscale-user-profile-pic",
                      "tailscale-headers-info")


def _is_local_client(request: Request) -> bool:
    import ipaddress

    if any(name in request.headers for name in FORWARDING_HEADERS) or any(
            name.lower().startswith("tailscale-") for name in request.headers):
        return False
    if not _is_local_host_header(request.headers.get("host", "")):
        return False
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_LOCAL_HOST_HEADER = re.compile(r"^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$",
                                re.IGNORECASE)


def _is_local_host_header(value: str) -> bool:
    """The `Host` header names this computer itself (`localhost`,
    `127.0.0.1` or `[::1]`, any port). A request that reached the app under
    another name (a tailnet name, a LAN address) came through something
    else, even from a loopback address."""
    return bool(_LOCAL_HOST_HEADER.match(value.strip()))


def _authorized(request: Request, token: str) -> bool:
    # `bool(cookie)` is load-bearing: without it, an empty/unset token
    # (`token == ""`) compared against a browser sending no cookie (which
    # also reads as `""` from `.get(COOKIE, "")`) would pass
    # `hmac.compare_digest("", "")` and authenticate anyone. An unconfigured
    # WEB_TOKEN must never grant access.
    #
    # Comparing utf-8-encoded bytes rather than the raw `str`s is also
    # load-bearing: `hmac.compare_digest` raises `TypeError` on `str`
    # operands containing non-ASCII characters, and both the cookie and a
    # forged cookie value come straight from the client. Encoding first
    # keeps a non-ASCII cookie a routine rejection instead of an unhandled
    # 500 on the pre-auth path.
    cookie = request.cookies.get(COOKIE, "")
    if not cookie and request.url.path.startswith(API_PREFIX):
        # V2 Track A: a future phone client has no cookie jar to speak of;
        # it sends the same WEB_TOKEN as a bearer header, API paths only.
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            cookie = header[7:].strip()
    return bool(cookie) and hmac.compare_digest(cookie.encode(), token.encode())


def _redirect(request: Request, location: str, status_code: int) -> Response:
    """A redirect this app's own front-end will actually follow.

    A plain 3xx is fine for a full page navigation (the browser just
    follows it), but htmx follows redirects as part of the same AJAX
    exchange and swaps whatever HTML comes back into the original target --
    on chat.html's `hx-post="/chat/send" hx-target="#messages"`, that means
    login.html's form gets spliced into the chat transcript instead of the
    user ever seeing a real sign-in page. `HX-Redirect` is htmx's own
    escape hatch: any response carrying it triggers a full
    `window.location` navigation instead of a swap, regardless of status
    code -- and the body stays empty, so there is nothing to swap even if a
    handler ignored the header.

    Every redirect the guard middleware issues goes through here, so a new
    one cannot forget the htmx case the way the setup gate first did.
    """
    if request.headers.get("hx-request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": location})
    return RedirectResponse(location, status_code=status_code)


def _stamp_last_seen(request: Request, components) -> None:
    """V2 Track A "since you last looked": an authenticated page view stamps
    `last_seen:{account}` (web/last_seen.py). Never allowed to break the
    page it rides on."""
    try:
        from allpath_trade.web.account_ctx import current_account
        from allpath_trade.web.last_seen import record_view

        record_view(components.app_state, current_account(request),
                    settings=getattr(components, "settings", None))
    except Exception as exc:  # noqa: BLE001
        import sys

        print(f"[web] last_seen stamp failed: {exc}", file=sys.stderr)


def install_auth(app: FastAPI) -> None:
    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        # A trailing slash (e.g. a health probe hitting `/healthz/`) must
        # still count as the public path -- otherwise it fails closed into
        # a login redirect instead of the health check it asked for.
        normalized = path.rstrip("/") or "/"
        # "/a/" (approve-by-link, web/routes/approve.py) is deliberately
        # exempt from the session-cookie gate below it, same as /login and
        # /healthz: the whole point of a tap-from-notification link is that
        # it works without an existing browser session. It is NOT an
        # authentication bypass -- every route under it does its own
        # separate, per-request check (ReviewQueue.validate_token/
        # consume_token: a constant-time hash match against a single-use,
        # 24h-lived token minted for exactly one review row) before it acts
        # on anything, so this exemption only ever grants access to that one
        # item's approve/reject action, never to the rest of the app.
        if (normalized in PUBLIC_PATHS or path.startswith(("/static/", "/a/"))):
            return await call_next(request)

        components = request.app.state.holder.get()
        token = components.settings.web_token
        if not _authorized(request, token):
            if path.startswith(API_PREFIX):
                return JSONResponse({"error": "not signed in"}, status_code=401)
            return _redirect(request, _login_location(request), 303)

        if request.method not in ("GET", "HEAD"):
            # Same-origin check: on a LAN, another device could otherwise
            # serve a page that posts orders into this session. When the
            # Origin header is absent, the request is allowed through.
            # This is not relying on browsers omitting Origin for
            # same-origin posts -- per the Fetch standard, modern browsers
            # send it on same-origin form posts too. The real argument is
            # about who can reach this branch at all: a non-browser client
            # on the LAN (curl, a script) has no session cookie yet and is
            # stopped at the `_authorized` check above, before Origin is
            # ever consulted; and a client that somehow already holds the
            # cookie could set Origin to anything it likes, so rejecting on
            # *absence* specifically buys no defense against it either.
            # Rejecting an absent Origin would only inconvenience clients
            # that are already blocked or already unstoppable -- it isn't
            # a second authentication factor, so it isn't treated as one.
            # `SameSite=Lax` on the cookie is the real defense (it stops
            # the cookie riding any cross-site POST); this check is
            # defense-in-depth against a *mismatched* Origin on cookie-bearing
            # requests, which is the case it actually catches.
            origin = request.headers.get("origin")
            if origin is not None:
                expected = f"{request.url.scheme}://{request.url.netloc}"
                if origin != expected:
                    return Response("cross-origin request refused",
                                    status_code=403)

        # setup-wizard T2: the first-run gate. Deliberately BELOW the token
        # check -- an unauthenticated stranger on the LAN gets the login
        # page and learns nothing about whether this install has its keys
        # yet. It is also GET-only (see should_redirect_to_setup), so it
        # sits after the same-origin check rather than in front of it: no
        # request can reach one branch and skip the other, and the write
        # path keeps its own protections untouched.
        #
        # Goes through `_redirect` for the same reason the login bounce
        # does. No template issues an htmx GET *today* (every hx-* in
        # templates/ is an hx-post), so this branch is currently theory --
        # but it costs one shared helper, and the first `hx-get` anyone adds
        # would otherwise splice the wizard (or, until Task 3, a 404) into
        # whatever div triggered it, with no visible sign of why.
        if not path.startswith(API_PREFIX) and should_redirect_to_setup(
                request.method, path, components.settings, components.app_state):
            return _redirect(request, "/setup", 302)
        if (request.method == "GET" and not path.startswith(API_PREFIX)
                and request.headers.get("hx-request") != "true"
                # A `?account=` deep link is about to redirect and pin that
                # account; stamping now would mark the cookie's account as
                # seen instead. The redirected request stamps the right one.
                and "account" not in request.query_params):
            _stamp_last_seen(request, components)
        return await call_next(request)

    @app.get("/welcome")
    def welcome(request: Request, k: str = "") -> Response:
        import time

        token = request.app.state.holder.settings().web_token
        if _authorized(request, token):
            return RedirectResponse("/", status_code=303)
        ticket = getattr(request.app.state, "start_ticket", None)
        if (ticket and k and token and _is_local_client(request)
                and time.monotonic() < ticket["expires"]
                and hmac.compare_digest(k.encode(), ticket["value"].encode())):
            request.app.state.start_ticket = None  # one use
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(COOKIE, token, httponly=True, samesite="lax",
                                max_age=REMEMBER_SECONDS)
            return response
        return RedirectResponse("/login?link=used" if k else "/login", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request) -> Response:
        return templates.TemplateResponse(request, "login.html", {
            "error": None, "next": safe_next(request.query_params.get("next")),
            "link_used": request.query_params.get("link") == "used",
            "demo_token": getattr(request.app.state, "demo_token", None)})

    @app.post("/login")
    def login(request: Request, token: str = Form(""),
              remember: str = Form(""), next: str = Form("/")) -> Response:
        expected = request.app.state.holder.settings().web_token
        # See `_authorized` above: encode to bytes first so a submitted
        # token containing non-ASCII characters (e.g. a pasted smart quote)
        # is a normal 401, not a 500 from `hmac.compare_digest`.
        if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            return templates.TemplateResponse(
                request, "login.html", {"error": "That token is not valid.",
                                        "next": safe_next(next),
                                        "demo_token": getattr(
                                            request.app.state, "demo_token", None)},
                status_code=401)
        response = RedirectResponse(safe_next(next), status_code=303)
        # V2 Track A: Lax, not Strict. Strict withheld the cookie on the
        # top-level GET a tapped Telegram link makes, so every deep link
        # landed on /login and then on `/` instead of the page it named.
        # Lax still withholds it on every cross-site POST/iframe/fetch --
        # the requests that can change anything -- and the Origin check in
        # the guard above stays as defense-in-depth.
        response.set_cookie(COOKIE, expected, httponly=True, samesite="lax",
                            max_age=REMEMBER_SECONDS if remember else None)
        return response

    @app.post("/logout")
    def logout() -> Response:
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE)
        return response

"""Signing in: the sign-in and first-run setup pages, sign-out, and the middleware that makes
every other request carry a valid session.

Everyone signs in, on this Mac too: plate history is personal data and the audit log must say
who opened it. Before the first account exists platescan is in setup mode, and only a browser
tab on this Mac (security.from_this_mac) may create the administrator at /setup; everyone
else is told to finish setup there.

The pages are server-rendered and need no script, so they work in any browser, and are
self-contained apart from the app's vendored font and icon under /static/ (open without
signing in).
"""
from __future__ import annotations

import html
from urllib.parse import parse_qs, quote

import anyio
from fastapi.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import accounts as acc
from .accounts import COOKIE, OTHER, SESSION_LIFE
from .audit import record
from .security import from_this_mac

# Open without signing in: the pages that sign people in, their icon and font, the health
# check, and the public privacy policy (California requires it to be public).
OPEN_PATHS = {"/login", "/logout", "/setup", "/favicon.ico", "/api/health", "/privacy"}
OPEN_PREFIXES = ("/static/",)
MAX_FORM_BODY = 4096
TERMS_VERSION = "2026-10-03"
TERMS = (
    "You, the organisation running platescan, operate this system and decide how it is used.",
    "Use it only where and how the law allows. Some places restrict or forbid plate readers.",
    "Post signs and publish a privacy policy wherever the law requires them.",
    "A machine read can be wrong. A person must check every read against the photo before anyone acts on it.",
)
SIGN_IN_FIRST = "Sign in first."
NOT_SET_UP = ("platescan isn't set up yet. Open http://127.0.0.1:{port}/setup on the Mac running it "
              "to create the administrator account.")


def _port(scope) -> int:
    server = scope.get("server") or (None, None)
    return server[1] or 8765


def safe_next(target: str) -> str:
    """A path on this site to return to after signing in; anything else becomes "/"."""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in target):  # browsers drop tabs/newlines: "/\t/x" is "//x"
        return "/"
    if target in ("/login", "/setup", "/logout") or target.startswith(("/login?", "/login/", "/setup?", "/logout?")):
        return "/"
    return target


class AuthMiddleware:
    """Every request but OPEN_PATHS needs a valid session; the signed-in user is put on
    request.state.user for the routes (roles, the audit log).

    Without a session, pages redirect to /login and the API, media and every write get a 401.
    In setup mode every closed path is refused instead: this Mac's pages go to /setup, anyone
    else's get a "finish setup on the Mac" page, and the API a 503. Pure ASGI, so streaming
    responses (SSE, MJPEG) pass through unwrapped.
    """

    def __init__(self, app, services) -> None:
        self.app, self.services = app, services

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        is_open = path in OPEN_PATHS or path.startswith(OPEN_PREFIXES)
        accounts = self.services.accounts
        if accounts.needs_setup():
            if is_open:
                await self.app(scope, receive, send)
            else:
                await self.refuse_setup(scope, receive, send)
            return
        conn = HTTPConnection(scope)
        token = conn.cookies.get(COOKIE)
        user = await anyio.to_thread.run_sync(accounts.session_user, token) if token else None
        if user is not None:
            scope.setdefault("state", {})["user"] = user
        if is_open or user is not None:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if path.startswith(("/api/", "/media/")) or scope["method"] not in ("GET", "HEAD"):
            response = JSONResponse({"detail": SIGN_IN_FIRST}, status_code=401)
        else:
            qs = scope.get("query_string", b"").decode("latin-1")
            target = path + (f"?{qs}" if qs else "")
            response = RedirectResponse(f"/login?next={quote(target)}", status_code=303)
        await response(scope, receive, send)

    async def refuse_setup(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        here = from_this_mac(HTTPConnection(scope))
        page = not scope["path"].startswith(("/api/", "/media/")) and scope["method"] in ("GET", "HEAD")
        if page and here:
            response = RedirectResponse("/setup", status_code=303)
        elif page:
            response = setup_elsewhere_page(_port(scope))
        else:
            response = JSONResponse({"detail": NOT_SET_UP.format(port=_port(scope))}, status_code=503)
        await response(scope, receive, send)


# -- pages -----------------------------------------------------------------------------------
# The app's Apple look (static/app.css), self-contained. It follows the Mac's light or dark
# setting and uses only the vendored font and the icon under /static/; no script, no CDN. The
# colours are app.css's own values (tests/test_security.py checks they stay the same), so
# scripts/check_contrast.py's ratios hold here too.
LOGIN_CSS = """
:root{color-scheme:light;--bg:#FFFFFF;--surface:#F5F5F7;--text:#1D1D1F;--text-2:#6E6E73;--accent:#0071E3;
--red:#FF3B30;--red-text:#D70015;--control-line:rgba(0,0,0,.42);
--shadow-sm:0 1px 3px rgba(0,0,0,.08);--shadow-md:0 4px 12px rgba(0,0,0,.08);--accent-fill:#0071E3;
--font:-apple-system,BlinkMacSystemFont,"SF Pro Text","SF Pro Display","Helvetica Neue",Helvetica,Arial,sans-serif;
--ease:cubic-bezier(.25,.1,.25,1)}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#000000;--surface:#1C1C1E;--text:#F5F5F7;--text-2:#A1A1A6;
--accent:#2997FF;--red:#FF453A;--red-text:#FF7B73;--control-line:rgba(255,255,255,.36);
--shadow-sm:0 1px 3px rgba(0,0,0,.3);--shadow-md:0 4px 12px rgba(0,0,0,.4)}}
*,*::before,*::after{box-sizing:border-box}
html{background:var(--bg)}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:24px 16px;background:var(--bg);
color:var(--text);font:400 15px/1.47 var(--font);letter-spacing:-.01em;-webkit-font-smoothing:antialiased;-webkit-text-size-adjust:100%}
main{width:min(380px,100%);display:grid;justify-items:center;gap:12px;text-align:center;animation:rise .3s var(--ease) both}
main.wide{width:min(480px,100%)}
form{width:100%;display:grid;gap:14px;text-align:left;margin-top:6px}
.brand{display:grid;justify-items:center;gap:14px;margin:0 0 6px;color:var(--text-2);font-size:15px;font-weight:500}
.brand img{width:64px;height:64px;filter:drop-shadow(0 2px 6px rgba(0,0,0,.18))}
h1{margin:0;font-size:28px;font-weight:700;line-height:1.14;letter-spacing:-.02em}
p{margin:0;color:var(--text-2)}
.err{display:flex;align-items:center;gap:8px;width:100%;padding:8px 12px;border-radius:8px;font-weight:500;text-align:left;
background:color-mix(in srgb,var(--red) 12%,transparent);color:var(--red-text)}
.err::before{content:"";flex:none;width:6px;height:6px;border-radius:50%;background:var(--red)}
label{display:grid;gap:6px;color:var(--text-2);font-size:13px;font-weight:500}
input[type=text],input[type=password],select{display:block;width:100%;min-height:44px;margin:0;padding:10px 12px;
border:1px solid var(--control-line);border-radius:8px;background:var(--bg);color:var(--text);font:400 17px/1.2 var(--font);
letter-spacing:-.01em;box-shadow:var(--shadow-sm)}
input:focus,select:focus{outline:2px solid var(--accent);outline-offset:1px}
.terms{margin:0;padding:12px 16px 12px 32px;border-radius:10px;background:var(--surface);color:var(--text);font-size:14px;text-align:left}
.terms li+li{margin-top:6px}
.check{display:flex;align-items:flex-start;gap:10px;color:var(--text);font-size:15px;font-weight:400}
.check input{width:20px;height:20px;margin:1px 0 0;flex:none;accent-color:var(--accent-fill)}
button{width:100%;min-height:44px;margin-top:4px;padding:0 16px;border:0;border-radius:8px;background:var(--accent-fill);color:#fff;
font:500 17px/1 var(--font);letter-spacing:-.01em;cursor:pointer;transition:background-color .15s var(--ease),transform .15s var(--ease)}
button:hover{background:color-mix(in srgb,#000 9%,var(--accent-fill))}
button:active{transform:scale(.98)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
@keyframes rise{from{opacity:0;transform:translateY(8px)}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
@media (max-width:420px){h1{font-size:26px}}
"""


def page(title: str, body: str, status_code: int = 200, wide: bool = False) -> HTMLResponse:
    """A self-contained page in the sign-in look.

    Referrer policy same-origin, not no-referrer: no-referrer makes the browser send a form's
    POST with `Origin: null`, which the CSRF check (server.SameOriginWrites) refuses as another
    site, so nobody could sign in. same-origin still sends no referrer to any other site."""
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
<meta name="referrer" content="same-origin">
<title>{html.escape(title)} · platescan</title><link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<style>{LOGIN_CSS}</style></head><body>
<main{' class="wide"' if wide else ''}>
<p class="brand"><img src="/static/favicon.svg" alt="" width="64" height="64">platescan</p>
{body}
</main></body></html>"""
    return HTMLResponse(doc, status_code=status_code, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})


def _err(error: str | None) -> str:
    return f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""


def _attr(v: str) -> str:
    return html.escape(v, quote=True)


def purpose_fields(purposes: list[str], require_purpose: bool, purpose: str = "", other: str = "") -> str:
    """The reason-for-access controls, on the sign-in and the setup forms."""
    choices = list(purposes) + [OTHER]
    chosen = purpose if purpose in choices else ""
    opts = [f'<option value=""{" selected" if not chosen else ""} disabled>Choose a reason</option>']
    opts += [f'<option value="{_attr(c)}"{" selected" if c == chosen else ""}>{html.escape(c)}</option>'
             for c in choices]
    req = " required" if require_purpose else ""
    return f"""<label>Reason for access<select name="purpose"{req}>{''.join(opts)}</select></label>
<label>If other, say why<input type="text" name="purpose_other" value="{_attr(other)}" maxlength="{acc.MAX_PURPOSE}"
 autocomplete="off"></label>"""


def form_purpose(form: dict, settings: dict) -> str:
    """The reason for access a sign-in (or setup) form gave; ValueError with what to fix."""
    choice, other = form.get("purpose", ""), form.get("purpose_other", "")
    purposes = settings.get("purposes") or []
    if choice and choice != OTHER and choice not in purposes:
        raise ValueError("Choose a reason for access from the list.")
    purpose = acc.clean_purpose(other if choice == OTHER else choice, bool(settings.get("require_purpose", True)))
    if choice == OTHER and not purpose and settings.get("require_purpose", True):
        raise ValueError("You chose Other: say why you are opening platescan.")
    return purpose


def login_page(purposes: list[str], require_purpose: bool, error: str | None = None, next_path: str = "/",
               username: str = "", purpose: str = "", other: str = "", status_code: int = 200) -> HTMLResponse:
    body = f"""<h1>Sign in</h1>
<p>Every search and view is recorded with your name and your reason for access.</p>{_err(error)}
<form method="post" action="/login">
<label>Username<input type="text" name="username" value="{_attr(username)}" autocomplete="username" autocapitalize="none"
 autocorrect="off" spellcheck="false" maxlength="{acc.MAX_USERNAME}" required autofocus></label>
<label>Password<input type="password" name="password" autocomplete="current-password" maxlength="{acc.MAX_PASSWORD}" required></label>
{purpose_fields(purposes, require_purpose, purpose, other)}
<input type="hidden" name="next" value="{_attr(next_path)}">
<button type="submit">Sign in</button>
</form>"""
    return page("Sign in", body, status_code)


def setup_page(error: str | None = None, username: str = "", status_code: int = 200, settings: dict | None = None,
               purpose: str = "", other: str = "") -> HTMLResponse:
    settings = settings or {}
    terms = "".join(f"<li>{html.escape(t)}</li>" for t in TERMS)
    body = f"""<h1>Set up platescan</h1>
<p>Create the administrator account. Administrators add everyone else under Settings.</p>{_err(error)}
<form method="post" action="/setup">
<label>Username<input type="text" name="username" value="{_attr(username)}" autocomplete="username" autocapitalize="none"
 autocorrect="off" spellcheck="false" maxlength="{acc.MAX_USERNAME}" required autofocus></label>
<label>Password (at least {acc.MIN_PASSWORD} characters)<input type="password" name="password" autocomplete="new-password"
 minlength="{acc.MIN_PASSWORD}" maxlength="{acc.MAX_PASSWORD}" required></label>
<label>Password again<input type="password" name="confirm" autocomplete="new-password" minlength="{acc.MIN_PASSWORD}"
 maxlength="{acc.MAX_PASSWORD}" required></label>
{purpose_fields(settings.get("purposes") or [], bool(settings.get("require_purpose", True)), purpose, other)}
<ul class="terms" aria-label="Acceptable use">{terms}</ul>
<label class="check"><input type="checkbox" name="terms" value="yes" required>
<span>I accept these terms for my organisation.</span></label>
<button type="submit">Create administrator</button>
</form>"""
    return page("Set up", body, status_code, wide=True)


def setup_elsewhere_page(port: int) -> HTMLResponse:
    body = f"""<h1>Finish setup on the Mac</h1>
<p>platescan isn't set up yet. On the Mac running it, open
<strong>http://127.0.0.1:{port}/setup</strong> and create the administrator account. Then sign in here.</p>"""
    return page("Not set up", body, status_code=503)


# -- routes -----------------------------------------------------------------------------------
async def _read_form(request: Request) -> dict | None:
    """The urlencoded form, first value per field; None when the body is over MAX_FORM_BODY."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BODY:
            return None
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True).items()}


TOO_LARGE = "That form is too large."


def install_signin_routes(app) -> None:
    def svc():
        return app.state.services

    def https() -> bool:
        return bool(getattr(app.state, "https", False))

    def set_cookie(response, token: str) -> None:
        response.set_cookie(COOKIE, token, max_age=SESSION_LIFE, httponly=True, samesite="lax", secure=https())

    def not_set_up(request: Request):
        if from_this_mac(request):
            return RedirectResponse("/setup", status_code=303)
        return setup_elsewhere_page(_port(request.scope))

    def login_form(error=None, status_code=200, **values):
        s = svc().settings()
        return login_page(s.get("purposes") or [], bool(s.get("require_purpose", True)), error,
                          status_code=status_code, **values)

    @app.get("/login", include_in_schema=False)
    def login_get(request: Request, next: str = "/"):
        if svc().accounts.needs_setup():
            return not_set_up(request)
        return login_form(next_path=safe_next(next))

    @app.post("/login", include_in_schema=False)
    async def login_post(request: Request):
        accounts = svc().accounts
        if accounts.needs_setup():
            return not_set_up(request)
        ip = request.client.host if request.client else "?"
        if not accounts.throttle.allow_address(ip):
            return login_form("Too many tries from this device. Wait five minutes, then try again.", 429)
        form = await _read_form(request)
        if form is None:
            return JSONResponse({"detail": TOO_LARGE}, status_code=413)
        username = form.get("username", "").strip()[:acc.MAX_USERNAME * 2]
        choice, other = form.get("purpose", ""), form.get("purpose_other", "")
        keep = {"next_path": safe_next(form.get("next", "/")), "username": username, "purpose": choice,
                "other": other}
        try:
            purpose = form_purpose(form, svc().settings())
        except ValueError as e:
            return login_form(str(e), 400, **keep)
        if accounts.throttle.locked(username):
            record(request, "sign_in_failed", username=username, role="", detail={"why": "locked"})
            return login_form("Too many wrong passwords for this account. Try again in 15 minutes.", 429, **keep)
        user = await run_in_threadpool(accounts.authenticate, username, form.get("password", ""))
        if user is None:
            # Only real accounts count towards a lockout: failures for made-up names would
            # otherwise fill the bounded table and push a real account's count out of it.
            if await run_in_threadpool(accounts.store.user_login, username):
                accounts.throttle.failed(username)
            record(request, "sign_in_failed", username=username, role="", detail={"why": "wrong"})
            return login_form("That username and password don't match an active account.", 401, **keep)
        accounts.throttle.succeeded(username)
        token = accounts.start_session(user, ip, request.headers.get("user-agent", ""), purpose)
        request.state.user = {**user, "purpose": purpose}
        record(request, "sign_in")
        response = RedirectResponse(keep["next_path"], status_code=303)
        set_cookie(response, token)
        return response

    @app.post("/logout", include_in_schema=False)
    def logout(request: Request):
        user = getattr(request.state, "user", None)
        if user is not None:
            record(request, "sign_out")
            svc().accounts.end_session(user["session"])
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE, httponly=True, samesite="lax", secure=https())
        return response

    @app.get("/setup", include_in_schema=False)
    def setup_get(request: Request):
        if not svc().accounts.needs_setup():
            return RedirectResponse("/login", status_code=303)
        if not from_this_mac(request):
            return setup_elsewhere_page(_port(request.scope))
        return setup_page(settings=svc().settings())

    @app.post("/setup", include_in_schema=False)
    async def setup_post(request: Request):
        accounts = svc().accounts
        if not accounts.needs_setup():
            return RedirectResponse("/login", status_code=303)
        if not from_this_mac(request):
            return setup_elsewhere_page(_port(request.scope))
        form = await _read_form(request)
        if form is None:
            return JSONResponse({"detail": TOO_LARGE}, status_code=413)
        username = form.get("username", "").strip()[:acc.MAX_USERNAME * 2]
        settings = svc().settings()
        keep = {"settings": settings, "purpose": form.get("purpose", ""), "other": form.get("purpose_other", "")}
        if form.get("terms") not in ("yes", "on"):
            return setup_page("Accept the terms of use to continue.", username, 400, **keep)
        if form.get("password", "") != form.get("confirm", ""):
            return setup_page("The two passwords are not the same.", username, 400, **keep)
        try:
            # the first administrator's session has a reason for access too, like every sign-in
            purpose = form_purpose(form, settings)
            user = await run_in_threadpool(accounts.create_first_admin, username, form.get("password", ""))
        except ValueError as e:
            return setup_page(str(e), username, 400, **keep)
        if user is None:  # someone else finished setup a moment ago
            return RedirectResponse("/login", status_code=303)
        ip = request.client.host if request.client else ""
        token = accounts.start_session(user, ip, request.headers.get("user-agent", ""), purpose)
        request.state.user = {**user, "purpose": purpose}
        record(request, "setup", target=user["username"], detail={"terms_accepted": TERMS_VERSION, "terms": TERMS})
        response = RedirectResponse("/", status_code=303)
        set_cookie(response, token)
        return response

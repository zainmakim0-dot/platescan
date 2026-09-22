# Plan 4: CLI, phone and LAN access, docs, and final verification

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- A CLI that uses the same pipeline and history as the app.
- Safe use from a phone or another computer on the local network, behind an access code,
  with optional HTTPS so phone cameras work and a QR code to open the app.
- An accurate README.
- A measured before/after record.

**Architecture:**
- `security.py` holds the access-code middleware (loopback exempt), the signed cookie,
  the `/login` page, the self-signed certificate helper, and LAN address discovery.
- `cli.py` becomes subcommands over `Services`.
- Settings gets a "Use on your phone" panel.

**Tech stack:** Starlette middleware, `hmac`/`secrets`, the system `openssl`, `segno`
(BSD, pure-Python QR to SVG), argparse.

**Spec:** `docs/superpowers/specs/2026-09-22-platescan-overhaul-design.md` (the Security
and LAN use, CLI, and Testing sections).

## Global constraints

- The default bind stays `127.0.0.1` with no login. Loopback clients (`127.0.0.1`, `::1`)
  never need the code.
- With any non-loopback bind, every non-loopback request needs a valid `ps_auth` cookie.
  The exceptions are `/login`, `/static/*`, and `/favicon.ico`.
  - The cookie is `HttpOnly` and `SameSite=Lax`, with `Secure` under HTTPS.
  - Its value is `<expiry>.<hmac-sha256(secret, expiry)>` and it lasts 30 days.
  - The secret is 32 random bytes kept in `data/secret.key` (mode 0600).
- The access code is 8 characters from an unambiguous alphabet (no 0/O/1/I/L). It is
  stored in settings (`access_code`), printed at startup, shown in Settings, and compared
  with `hmac.compare_digest`.
- `/login` is rate-limited to 10 attempts per IP per 5 minutes; the 11th and later
  attempts get 429.
- Commit messages end with
  `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`.

---

### Task 1: Access code, login, HTTPS, and the LAN info endpoint

**Files:**
- Create: `platescan/security.py`
- Modify: `platescan/server.py` (install the middleware when `lan=True`; add the
  `--https` flag), `pyproject.toml` (add `segno>=1.6`), and
  `platescan/api/manage.py` (add `GET /api/lan`)
- Test: `tests/test_security.py`

**Interfaces:**
- Produces:
  - `new_access_code() -> str`.
  - `Guard(secret: bytes, code_getter, https: bool)` with `.cookie_value(now)`,
    `.valid(cookie, now)`, and `.check_code(code) -> bool`.
  - `AccessMiddleware(app, guard)`.
  - `login_page(error: str | None) -> HTMLResponse`, a self-contained page styled with
    the app's tokens, inline CSS only.
  - `ensure_cert(tls_dir, hosts: list[str]) -> tuple[Path, Path]` uses `openssl req -x509`
    with a SAN of every LAN IP, `localhost`, and `<hostname>.local`, valid for 825 days.
    It reuses an existing cert when it covers the same hosts.
  - `lan_addresses() -> list[str]`: IPv4 addresses of the up interfaces, excluding
    loopback.
  - `create_app(services, static_dir=STATIC, start=False, lan=False, https=False)`.
  - `GET /api/lan` → `{"lan": bool, "https": bool, "urls": [...], "access_code": str|null, "qr_svg": str|null}`.
    The QR code encodes the first URL.

- [ ] **Step 1: Write the failing tests** in `tests/test_security.py`:

```python
import time

from fastapi.testclient import TestClient

from platescan.security import Guard, new_access_code
from platescan.server import create_app
from platescan.services import Paths, Services


def svc(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=None, frame_reader_factory=None, vehicles=None, notifiers=[],
                 start_threads=False)
    s.update_settings({"access_code": "ABCD2345"})
    return s


def test_access_code_alphabet():
    c = new_access_code()
    assert len(c) == 8 and not set(c) & set("0O1IL")


def test_guard_cookie_roundtrip():
    g = Guard(b"k" * 32, lambda: "ABCD2345", https=False)
    v = g.cookie_value(now=1000.0)
    assert g.valid(v, now=1000.0 + 86400) and not g.valid(v, now=1000.0 + 31 * 86400)
    assert not g.valid(v.replace(".", ".x"), now=1000.0) and not g.valid("", now=1000.0)
    assert g.check_code("abcd2345") and not g.check_code("ABCD2346")


def test_lan_mode_requires_login_for_remote_clients(tmp_path):
    app = create_app(svc(tmp_path), lan=True)
    remote = TestClient(app, client=("192.168.1.50", 5000))
    r = remote.get("/api/health", follow_redirects=False)
    assert r.status_code == 401
    assert remote.get("/plates", follow_redirects=False).headers["location"].startswith("/login")
    assert remote.get("/login").status_code == 200
    bad = remote.post("/login", data={"code": "WRONG123"}, follow_redirects=False)
    assert bad.status_code == 200 and "not right" in bad.text
    ok = remote.post("/login", data={"code": "ABCD2345", "next": "/plates"}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/plates" and "ps_auth" in ok.cookies
    assert remote.get("/api/health").status_code == 200


def test_loopback_is_exempt_and_default_has_no_guard(tmp_path):
    app = create_app(svc(tmp_path), lan=True)
    assert TestClient(app, client=("127.0.0.1", 5000)).get("/api/health").status_code == 200
    assert TestClient(create_app(svc(tmp_path / "b")), client=("192.168.1.50", 1)).get("/api/health").status_code == 200


def test_login_rate_limit(tmp_path):
    remote = TestClient(create_app(svc(tmp_path), lan=True), client=("192.168.1.77", 5000))
    codes = [remote.post("/login", data={"code": "NOPE9999"}).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429


def test_lan_endpoint(tmp_path):
    app = create_app(svc(tmp_path), lan=True, https=True)
    d = TestClient(app, client=("127.0.0.1", 1)).get("/api/lan").json()
    assert d["lan"] is True and d["https"] is True and d["access_code"] == "ABCD2345"
    assert all(u.startswith("https://") for u in d["urls"])
    assert d["qr_svg"] is None or d["qr_svg"].lstrip().startswith("<?xml") or "<svg" in d["qr_svg"]
```

- [ ] **Step 2: Run the tests and watch them fail.**

Run: `uv run pytest tests/test_security.py -q`
Expected: FAIL (`No module named 'platescan.security'`).

- [ ] **Step 3: Implement `platescan/security.py`**

```python
"""Using platescan from a phone or another computer on your network.

Loopback is always trusted. Anyone else must enter the access code once; the browser then
holds a signed, expiring cookie. The code and the signing secret stay in data/.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import secrets
import socket
import subprocess
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import quote

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
COOKIE = "ps_auth"
LIFETIME = 30 * 86400
LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}
OPEN_PATHS = ("/login", "/static/", "/favicon.ico")


def new_access_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(8))


def load_secret(path: Path) -> bytes:
    if path.exists():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    path.write_bytes(key)
    path.chmod(0o600)
    return key


class Guard:
    def __init__(self, secret: bytes, code_getter, https: bool = False) -> None:
        self.secret, self.code_getter, self.https = secret, code_getter, https
        self._attempts: dict[str, deque] = defaultdict(deque)

    def _sig(self, expiry: str) -> str:
        return hmac.new(self.secret, expiry.encode(), hashlib.sha256).hexdigest()

    def cookie_value(self, now: float | None = None) -> str:
        expiry = str(int((time.time() if now is None else now) + LIFETIME))
        return f"{expiry}.{self._sig(expiry)}"

    def valid(self, value: str | None, now: float | None = None) -> bool:
        if not value or "." not in value:
            return False
        expiry, sig = value.split(".", 1)
        if not expiry.isdigit() or not hmac.compare_digest(sig, self._sig(expiry)):
            return False
        return int(expiry) > (time.time() if now is None else now)

    def check_code(self, code: str) -> bool:
        expected = (self.code_getter() or "").upper()
        return bool(expected) and hmac.compare_digest((code or "").strip().upper(), expected)

    def allow_attempt(self, ip: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        q = self._attempts[ip]
        while q and now - q[0] > 300:
            q.popleft()
        if len(q) >= 10:
            return False
        q.append(now)
        return True


def login_page(error: str | None = None, next_path: str = "/") -> HTMLResponse:
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
<title>Enter access code · platescan</title><link rel="icon" href="/static/favicon.svg">
<style>
:root{{--road:#1a2029;--road2:#212a35;--ink:#dde2e9;--fog:#8e99a8;--amber:#f2b33d;--stop:#ef5b5f;--plate:#f2eee0;--plate-ink:#1f3b8f}}
@media (prefers-color-scheme: light){{:root{{--road:#e4e7ea;--road2:#f3f4f6;--ink:#18202a;--fog:#5a6573;--stop:#c9383d}}}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--road);color:var(--ink);font:15px/1.5 system-ui,sans-serif}}
form{{background:var(--road2);padding:28px;border-radius:14px;width:min(360px,calc(100vw - 32px));display:grid;gap:14px}}
h1{{margin:0;font-size:22px}} p{{margin:0;color:var(--fog)}} .err{{color:var(--stop)}}
input{{font:600 26px/1.2 system-ui;letter-spacing:.2em;text-transform:uppercase;text-align:center;padding:10px;border-radius:8px;border:2px solid #d9d2bd;background:var(--plate);color:var(--plate-ink)}}
button{{font:600 16px system-ui;padding:12px;border:0;border-radius:8px;background:var(--amber);color:#1a1405;cursor:pointer}}
:focus-visible{{outline:2px solid var(--amber);outline-offset:2px}}
</style></head><body><form method="post" action="/login">
<h1>Enter the access code</h1><p>It is shown on the Mac running platescan, under Settings.</p>{err}
<input name="code" autocomplete="one-time-code" autocapitalize="characters" maxlength="8" required autofocus aria-label="Access code">
<input type="hidden" name="next" value="{html.escape(next_path)}">
<button type="submit">Open platescan</button></form></body></html>"""
    return HTMLResponse(body)


class AccessMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, guard: Guard) -> None:
        super().__init__(app)
        self.guard = guard

    async def dispatch(self, request, call_next):
        host = request.client.host if request.client else ""
        path = request.url.path
        if host in LOOPBACK or path.startswith(OPEN_PATHS):
            return await call_next(request)
        if self.guard.valid(request.cookies.get(COOKIE)):
            return await call_next(request)
        if path.startswith("/api/") or path.startswith("/media/"):
            return JSONResponse({"detail": "Enter the access code first."}, status_code=401)
        return RedirectResponse(f"/login?next={quote(path)}", status_code=303)


def install_login_routes(app, guard: Guard) -> None:
    @app.get("/login", include_in_schema=False)
    def login_form(next: str = "/"):
        return login_page(None, next if next.startswith("/") else "/")

    @app.post("/login", include_in_schema=False)
    async def login(request):
        ip = request.client.host if request.client else "?"
        if not guard.allow_attempt(ip):
            return HTMLResponse("Too many attempts. Wait five minutes and try again.", status_code=429)
        form = await request.form()
        nxt = str(form.get("next") or "/")
        nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
        if not guard.check_code(str(form.get("code", ""))):
            return login_page("That code is not right. Check Settings on the Mac.", nxt)
        resp = RedirectResponse(nxt, status_code=303)
        resp.set_cookie(COOKIE, guard.cookie_value(), max_age=LIFETIME, httponly=True, samesite="lax",
                        secure=guard.https)
        return resp

    from starlette.requests import Request
    login.__annotations__["request"] = Request


def lan_addresses() -> list[str]:
    out = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        out = [i[4][0] for i in infos]
    except OSError:
        pass
    try:  # the address a default route would use, even when the hostname does not resolve
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        out.insert(0, s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return [a for a in dict.fromkeys(out) if not a.startswith("127.")]


def ensure_cert(tls_dir: Path, hosts: list[str]) -> tuple[Path, Path]:
    tls_dir.mkdir(parents=True, exist_ok=True)
    cert, key, stamp = tls_dir / "cert.pem", tls_dir / "key.pem", tls_dir / "hosts.txt"
    want = sorted(set(hosts) | {"localhost", "127.0.0.1", f"{socket.gethostname().split('.')[0]}.local"})
    if cert.exists() and key.exists() and stamp.exists() and stamp.read_text().split() == want:
        return cert, key
    san = ",".join(("IP:" if h.replace(".", "").isdigit() else "DNS:") + h for h in want)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=platescan",
                    "-addext", f"subjectAltName={san}"], check=True, capture_output=True)
    key.chmod(0o600)
    stamp.write_text(" ".join(want))
    return cert, key
```

  The `login` handler needs a `Request` parameter. Declare it properly as
  `async def login(request: Request)`, importing `Request` from `starlette.requests` at the
  top of the module instead of the annotation shim shown above.

- [ ] **Step 4: Wire the security layer into `server.py`**
  - `create_app(..., lan=False, https=False)`: when `lan` is set, build
    `Guard(load_secret(paths.root / "secret.key"), lambda: services.settings().get("access_code"), https)`,
    call `install_login_routes(app, guard)` before the SPA routes, and then
    `app.add_middleware(AccessMiddleware, guard=guard)`.
  - Store `app.state.lan` and `app.state.https`.
  - `main()` gains `--https`. When `--host` is not loopback:
    - If there is no `access_code` in settings, generate one and save it.
    - Print "Access code: XXXX-XXXX" and the LAN URLs.
    - With `--https`, call `ensure_cert(paths.tls, lan_addresses())` and pass
      `ssl_certfile` / `ssl_keyfile` to uvicorn.
  - `GET /api/lan` (in `api/manage.py`) builds the URLs from `lan_addresses()`, the
    scheme, and the port (`request.url.port`, or 8765). It renders the QR code as
    `segno.make(urls[0]).svg_inline(scale=4, dark="#1f3b8f", light="#f2eee0")` when there
    is a URL.

- [ ] **Step 5: Add a "Use on your phone" panel to Settings** (`static/js/views/settings.js`):
  - When `lan` is false, show "platescan only accepts connections from this Mac. To use a
    phone, restart it with: uv run platescan-web --host 0.0.0.0 --https" (with a copy
    button).
  - When `lan` is true, show the QR code (inserted with `DOMParser` into a sanitized
    `<svg>` node, **not** `innerHTML`), the URL(s), the access code as a `md` plate chip,
    and the help text "Your phone will warn that the certificate is self-signed; that is
    expected on your own network."

- [ ] **Step 6: Run the tests and commit.**

Run: `uv run pytest -q` and expect everything to pass.

```bash
git add platescan/security.py platescan/server.py platescan/api/manage.py platescan/static pyproject.toml uv.lock tests/test_security.py
git commit -m "LAN access: access code with signed cookie, rate-limited login, self-signed HTTPS, phone QR"
```

---

### Task 2: CLI subcommands over the shared pipeline and history

**Files:**
- Modify: `platescan/cli.py` (full rewrite)
- Test: `tests/test_cli.py`

**Interfaces:**
- Commands:
  - `platescan scan PATH... [--json|--csv] [--save] [--min-confidence X] [--fast]`:
    - Files, folders (recursive; `.jpg .jpeg .png .webp .bmp .heic` images and
      `.mp4 .mov .m4v .avi .mkv` videos), and videos, which run through the video
      tracker synchronously and print one line per vehicle with its timestamp.
    - `platescan photo.jpg` is still accepted: when the first argument is not a known
      subcommand, `scan` is assumed.
    - Plain output is one line per plate:
      `<file>  <display>  <pct> sure  <list status>  <vehicle>  [<region>]`.
  - `platescan search PATTERN [--since 24h|7d|30d|all] [--camera NAME] [--lookalike] [--limit 50]`
    prints one line per sighting.
  - `platescan export [--since 7d] [--format csv|jsonl] [-o FILE]` writes to stdout by
    default.
  - `platescan web [...]` is the same as `platescan-web`, with the same flags.
- Exit codes: 0 on success, 1 when any input could not be read, and 2 on usage errors.

- [ ] **Step 1: Write the failing tests** in `tests/test_cli.py`. They drive
  `cli.main(argv, services=...)` against a `Services` built on a tmp dir with a fake
  reader, capturing stdout with `capsys`:

```python
import json

import cv2
import numpy as np

from platescan import cli
from platescan.engine import PlateRead
from platescan.services import Paths, Services


class R:
    def read(self, image, tiled=False, robust=False, video=False):
        return [PlateRead("AXJL595", 0.95, (10, 10, 90, 34), (0.95,) * 7)]


def svc(tmp_path):
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    return Services(Paths(tmp_path / "d" if False else tmp_path), photo_reader=R(), frame_reader_factory=R,
                    vehicles=None, notifiers=[], start_threads=False)


def photo(path):
    cv2.imwrite(str(path), np.full((240, 320, 3), 90, np.uint8))
    return path


def test_scan_plain_json_save_and_default_subcommand(tmp_path, capsys):
    s = svc(tmp_path)
    p = photo(tmp_path / "a.jpg")
    assert cli.main([str(p)], services=s) == 0
    out = capsys.readouterr().out
    assert "AXJL-595" in out and "95% sure" in out and "84CRO" in out
    assert cli.main(["scan", "--json", "--save", str(p)], services=s) == 0
    line = json.loads(capsys.readouterr().out.strip().splitlines()[0])
    assert line["file"].endswith("a.jpg") and line["plates"][0]["plate"] == "AXJL595"
    assert s.store.search()[1] == 1


def test_scan_folder_and_unreadable(tmp_path, capsys):
    s = svc(tmp_path)
    (tmp_path / "pics").mkdir()
    photo(tmp_path / "pics" / "x.png")
    (tmp_path / "pics" / "bad.jpg").write_bytes(b"nope")
    assert cli.main(["scan", "--csv", str(tmp_path / "pics")], services=s) == 1
    out = capsys.readouterr()
    assert out.out.splitlines()[0].startswith("file,plate,display") and "x.png" in out.out
    assert "bad.jpg" in out.err


def test_search_and_export(tmp_path, capsys):
    s = svc(tmp_path)
    cli.main(["scan", "--save", str(photo(tmp_path / "a.jpg"))], services=s)
    capsys.readouterr()
    assert cli.main(["search", "AXJL*", "--since", "all"], services=s) == 0
    assert "AXJL-595" in capsys.readouterr().out
    assert cli.main(["export", "--format", "jsonl"], services=s) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[0])["plate"] == "AXJL595"
```

- [ ] **Step 2: Run the tests and watch them fail.**

Run: `uv run pytest tests/test_cli.py -q`
Expected: FAIL (`main()` does not take `services`).

- [ ] **Step 3: Implement the new `cli.py`.**
  - `main(argv=None, services=None)`. When `services` is None, build it lazily with
    `default_services()` so `--help` stays instant.
  - Scanning uses `services.photo.analyze(img, "photo" unless --fast then "plain")`, and
    saving uses `services.photo.save(..., "photo")` plus `services.alerts.check`.
  - Videos use `VisitRecorder` with `source="video"` and a `Watcher` fed frame by frame,
    like `VideoJobs._run` but synchronous. Factor the frame loop into a shared function
    `videojobs.scan_video(path, recognizer, recorder, on_progress=None, cancelled=lambda: False)`
    that both `VideoJobs._run` and the CLI call, so the logic is not duplicated.
  - `web` delegates to `server.main` with the remaining args.

- [ ] **Step 4: Run the tests and commit.**

Run: `uv run pytest -q` and expect everything to pass.

```bash
git add platescan/cli.py platescan/videojobs.py tests/test_cli.py
git commit -m "CLI: scan files/folders/videos into history, search, export, web"
```

---

### Task 3: README, memory, and the before/after record

**Files:**
- Modify: `README.md` (full rewrite)
- Create: `docs/results.md`

- [ ] **Step 1: Rewrite `README.md`** to describe what exists now, in the existing
  README's plain voice. Sections:
  - Setup, and Run (`platescan-web`, `--camera`, `--host 0.0.0.0 --https`).
  - What each page does.
  - Cameras (USB, RTSP, and file; zones; how visits and dwell work; CPU behaviour).
  - Alerts (patterns, lookalikes, the unlisted rule, and where alerts go).
  - Accuracy: the benchmark table from `docs/results.md`, and how to rerun
    `bench_real`, `bench_models`, and `bench_video`.
  - The CLI, the API (a list of endpoints, pointing to `/docs` for the OpenAPI UI),
    and data and privacy (what is stored, where, retention, delete-all, and that nothing
    leaves the Mac except the webhook and the optional lookup).
  - Tests, and the layout (one line per module).
  - Limits, stated honestly: heavy combined blur, US state not detected, colour is an
    estimate, and make/model needs a paid online plan.
- [ ] **Step 2: Write `docs/results.md`**: the before/after tables for real photos
  (US/EU), the synthetic degradations, the three videos, and watcher CPU on the static
  lot, with the command lines used.
- [ ] **Step 3: Commit.**

```bash
git add README.md docs/results.md
git commit -m "README for the overhauled app; measured before/after results"
```

---

### Task 4: Final whole-branch verification

- [ ] **Step 1:** Run `uv run pytest -q` and confirm everything passes with pristine
  output.
- [ ] **Step 2:** Run each benchmark and confirm its numbers match `docs/results.md`:
  `uv run python scripts/bench_real.py --mode photo`, `bench_models.py`, and
  `bench_video.py`.
- [ ] **Step 3:** Start the app on the real data dir:
  `uv run platescan-web --camera samples/lot.mp4 --loop`. Then:
  - Open it in the user's browser (`open http://127.0.0.1:8765`).
  - Leave it running.
  - Check that `ps -o %cpu` shows a low steady CPU after the demo scene settles.

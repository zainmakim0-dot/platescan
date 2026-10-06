import socket
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from platescan import security, signin
from platescan.accounts import COOKIE
from platescan.security import FORWARDING_HEADERS, ensure_cert, is_loopback, lan_addresses
from platescan.server import create_app
from platescan.services import Paths, Services

from .conftest import PASSWORD, signed_in

REMOTE = ("192.168.1.50", 5000)
LOCAL = ("127.0.0.1", 5000)
LOCAL_URL = "http://127.0.0.1:8765"  # the Host a browser on this Mac sends
LAN_IP = "192.168.1.121"             # this Mac's LAN address in these tests
REMOTE_URL = f"http://{LAN_IP}:8765"  # the Host a phone on the LAN sends
CLOSED = "/api/events"                # any route that needs a session: 401 means "past the Host check"


@pytest.fixture
def svc(tmp_path, monkeypatch):
    """Services with an administrator "admin" (password PASSWORD); admin=False leaves it in setup mode."""
    monkeypatch.setattr(security, "lan_addresses", lambda: [LAN_IP])
    made = []

    def make(sub="a", admin=True):
        s = Services(Paths(tmp_path / sub), photo_reader=None, frame_reader_factory=None, vehicles=None,
                     notifiers=[], start_threads=False)
        if admin:
            s.accounts.add_user("admin", PASSWORD, "admin")
        made.append(s)
        return s

    yield make
    for s in made:
        s.stop()


def login(client, username="admin", password=PASSWORD, purpose="Parking enforcement", **form):
    return client.post("/login", data={"username": username, "password": password, "purpose": purpose, **form},
                       follow_redirects=False)


def test_lan_mode_requires_login_for_remote_clients(svc):
    app = create_app(svc(), lan=True)
    remote = TestClient(app, client=REMOTE, base_url=REMOTE_URL)
    assert remote.get(CLOSED, follow_redirects=False).status_code == 401
    assert remote.get("/api/health").status_code == 200                    # open: nothing private in it
    assert remote.get("/plates", follow_redirects=False).headers["location"].startswith("/login")
    assert remote.get("/login").status_code == 200
    bad = login(remote, password="not the password")
    assert bad.status_code == 401 and "don&#x27;t match" in bad.text and COOKIE not in bad.cookies
    ok = login(remote, next="/plates")
    assert ok.status_code == 303 and ok.headers["location"] == "/plates" and COOKIE in ok.cookies
    assert remote.get(CLOSED).status_code == 200


def test_login_cookie_flags(svc):
    for https in (False, True):
        remote = TestClient(create_app(svc(f"h{https}"), lan=True, https=https), client=REMOTE, base_url=REMOTE_URL)
        cookie = login(remote).headers["set-cookie"]
        assert cookie.startswith(f"{COOKIE}=") and COOKIE == "ps_session"
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=604800" in cookie  # 7 days
        assert ("Secure" in cookie) is https


def test_guarded_responses_by_kind(svc):
    for lan in (False, True):                      # everyone signs in, in either mode
        remote = TestClient(create_app(svc(f"k{lan}"), lan=lan), client=REMOTE if lan else LOCAL,
                            base_url=REMOTE_URL if lan else LOCAL_URL)
        assert remote.get("/media/x.jpg").status_code == 401
        r = remote.post("/api/alerts/ack", json={})
        assert r.status_code == 401 and r.json() == {"detail": "Sign in first."}
        assert remote.delete("/api/data").status_code == 401
        assert remote.post("/plates").status_code == 401          # a write is never redirected
        loc = remote.get("/plates/AB12?x=1&y=2", follow_redirects=False).headers["location"]
        assert loc == "/login?next=/plates/AB12%3Fx%3D1%26y%3D2"
        assert remote.get("/login?next=/plates/AB12%3Fx%3D1").text.count('value="/plates/AB12?x=1"') == 1
        assert remote.get("/static/favicon.svg").status_code == 200   # the login page needs it
        assert remote.get("/docs", follow_redirects=False).status_code == 303


def test_login_never_redirects_off_site(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url=REMOTE_URL)
    for nxt in ("//evil.example", "https://evil.example", "/\\evil.example", "/\t/evil.example", "evil", "/login",
                "/setup", "/logout"):
        r = login(remote, next=nxt)
        assert r.status_code == 303 and r.headers["location"] == "/", nxt
    page = remote.get("/login", params={"next": '/"><script>x</script>'}).text
    assert "<script>x" not in page


def test_login_form_post_under_the_csrf_check(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url="http://192.168.1.121:8765")
    same = remote.post("/login", data={"username": "admin", "password": PASSWORD, "purpose": "Access control"},
                       follow_redirects=False,
                       headers={"Origin": "http://192.168.1.121:8765", "Sec-Fetch-Site": "same-origin"})
    assert same.status_code == 303
    cross = TestClient(create_app(svc("b"), lan=True), client=REMOTE, base_url="http://192.168.1.121:8765")
    r = cross.post("/login", data={"username": "admin", "password": PASSWORD, "purpose": "Access control"},
                   follow_redirects=False, headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and COOKIE not in r.cookies


def test_login_body_is_capped(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url=REMOTE_URL)
    r = remote.post("/login", content=b"username=" + b"A" * 100_000,
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


def test_this_mac_signs_in_too(svc):
    for lan in (False, True):
        app = create_app(svc(f"m{lan}"), lan=lan)
        here = TestClient(app, client=LOCAL, base_url=LOCAL_URL)
        assert here.get(CLOSED).status_code == 401 and here.get("/api/health").status_code == 200
        assert here.get("/", follow_redirects=False).headers["location"] == "/login?next=/"
        v6 = TestClient(app, client=("::1", 5000), base_url=LOCAL_URL)  # TestClient can't parse an IPv6 base_url
        assert v6.get(CLOSED, headers={"Host": "[::1]:8765"}).status_code == 401
        assert login(here).status_code == 303 and here.get(CLOSED).status_code == 200


def test_setup_is_only_for_this_mac_and_not_spoofable(svc):
    app = create_app(svc(admin=False), lan=True)
    assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/setup").status_code == 200
    # the default TestClient peer name is not an address, so it is not this Mac
    assert TestClient(app, base_url=REMOTE_URL).get("/setup").status_code == 503
    # a forwarding header never makes a request this Mac's, and a proxied loopback request isn't
    spoof = TestClient(app, client=REMOTE, base_url=LOCAL_URL, headers={"X-Forwarded-For": "127.0.0.1"})
    assert "Finish setup on the Mac" in spoof.get("/setup").text
    for h in ({"X-Forwarded-For": "203.0.113.9"}, {"Forwarded": "for=203.0.113.9"}, {"X-Real-IP": "203.0.113.9"}):
        c = TestClient(app, client=LOCAL, base_url=LOCAL_URL, headers=h)
        assert c.get("/setup").status_code == 503
        assert c.post("/setup", data={"username": "x", "password": PASSWORD, "confirm": PASSWORD,
                                      "terms": "yes"}, follow_redirects=False).status_code == 503
    # DNS rebinding: a page on another name that resolves to 127.0.0.1 is not this Mac's browser tab
    assert TestClient(app, client=LOCAL, base_url="http://evil.example:8765").get("/setup").status_code == 403
    assert app.state.services.accounts.needs_setup()


def test_is_loopback():
    assert is_loopback("127.0.0.1") and is_loopback("127.8.9.1") and is_loopback("::1")
    assert is_loopback("::ffff:127.0.0.1")
    for h in ("testclient", "localhost", "192.168.1.50", "", None, "::ffff:192.168.1.5"):
        assert not is_loopback(h)


def test_login_rate_limit(svc):
    remote = TestClient(create_app(svc(), lan=True), client=("192.168.1.77", 5000), base_url=REMOTE_URL)
    codes = [login(remote, username=f"nobody{i}", password="wrong password!").status_code for i in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
    # even the right password waits, and another address is not affected
    assert login(remote).status_code == 429
    other = TestClient(remote.app, client=("192.168.1.78", 5000), base_url=REMOTE_URL)
    assert login(other).status_code == 303


def test_lan_endpoint(svc):
    app = create_app(svc(), lan=True, https=True)
    c = signed_in(app, role="viewer", client=("127.0.0.1", 1), base_url="https://127.0.0.1:8830")
    d = c.get("/api/lan").json()
    assert d["lan"] is True and d["https"] is True and "access_code" not in d
    assert all(u.startswith("https://") and u.endswith(":8830") for u in d["urls"])
    assert d["qr_svg"] is None or d["qr_svg"].lstrip().startswith("<?xml") or "<svg" in d["qr_svg"]


def test_lan_endpoint_urls_and_qr(svc, monkeypatch):
    monkeypatch.setattr(security, "lan_addresses", lambda: ["192.168.1.121", "10.0.0.4"])
    app = create_app(svc(), lan=True)
    d = signed_in(app, client=LOCAL, base_url=LOCAL_URL).get("/api/lan").json()
    assert d["urls"] == ["http://192.168.1.121:8765", "http://10.0.0.4:8765"]
    assert d["qr_svg"].startswith("<svg") and "#1f3b8f" in d["qr_svg"]
    off = signed_in(create_app(svc("b")), client=LOCAL, base_url=LOCAL_URL).get("/api/lan").json()
    assert off == {"lan": False, "https": False, "urls": [], "qr_svg": None}


def test_lan_addresses_are_ipv4_and_not_loopback():
    for a in lan_addresses():
        parts = a.split(".")
        assert len(parts) == 4 and all(p.isdigit() for p in parts) and not a.startswith(("127.", "169.254."))


def _sans(cert):
    return subprocess.run(["openssl", "x509", "-in", str(cert), "-noout", "-text"], check=True,
                          capture_output=True, text=True).stdout


def test_ensure_cert_covers_hosts_and_is_reused(tmp_path):
    tls = tmp_path / "tls"
    cert, key = ensure_cert(tls, ["192.168.1.121"])
    text = _sans(cert)
    assert "IP Address:192.168.1.121" in text and "DNS:localhost" in text and "IP Address:127.0.0.1" in text
    assert f"DNS:{socket.gethostname().split('.')[0]}.local" in text
    assert "TLS Web Server Authentication" in text
    assert key.stat().st_mode & 0o777 == 0o600 and tls.stat().st_mode & 0o777 == 0o700
    first = cert.read_bytes()
    assert ensure_cert(tls, ["192.168.1.121"])[0].read_bytes() == first  # same hosts: reused
    assert ensure_cert(tls, [])[0].read_bytes() == first                 # fewer hosts: still covered
    ensure_cert(tls, ["10.0.0.4"])
    assert cert.read_bytes() != first and "IP Address:10.0.0.4" in _sans(cert)


def test_ensure_cert_reports_a_missing_openssl(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "OPENSSL", "definitely-not-openssl")
    with pytest.raises(RuntimeError, match="openssl"):
        ensure_cert(tmp_path / "tls", ["192.168.1.121"])


# -- fix round 1 --------------------------------------------------------------------------
def test_default_mode_refuses_dns_rebinding(svc):
    s = svc()
    s.update_settings({"webhook_url": "https://hooks.example/ok"})
    s.store.add_watch("AB*", "keep")
    app = create_app(s)  # no LAN mode: loopback only, no sign-in
    evil = TestClient(app, client=LOCAL, base_url="http://evil.example:8765")
    r = evil.get("/api/events")
    assert r.status_code == 403 and "localhost or 127.0.0.1" in r.json()["detail"]
    assert evil.get("/api/settings").status_code == 403
    assert evil.patch("/api/settings", json={"webhook_url": "https://evil.example/x"},
                      headers={"Origin": "http://evil.example:8765", "Sec-Fetch-Site": "same-origin"}).status_code == 403
    assert evil.delete("/api/data").status_code == 403
    page = evil.get("/", follow_redirects=False)
    assert page.status_code == 403 and page.headers["content-type"].startswith("text/html")
    assert evil.get("/media/x.jpg").status_code == 403 and evil.get("/static/favicon.svg").status_code == 403
    for host in ("127.0.0.1.evil.example", "localhost.evil.example", "192.168.1.121:8765", "evil.example"):
        assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get(
            "/api/health", headers={"Host": host}).status_code == 403, host
    assert s.settings()["webhook_url"] == "https://hooks.example/ok" and len(s.store.list_watch()) == 1
    # a browser tab on this Mac, by any loopback name and port, is served
    for host in ("127.0.0.1:8765", "localhost:8765", "LOCALHOST", "[::1]:8765", "127.0.0.1"):
        assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get(
            "/api/health", headers={"Host": host}).status_code == 200, host


def test_access_code_is_gone(svc):
    for lan in (False, True):
        s = svc(f"l{lan}")
        c = signed_in(create_app(s, lan=lan), client=LOCAL, base_url=LOCAL_URL)
        g = c.get("/api/settings").json()
        assert "access_code" not in g["settings"] and "retention_days" in g["settings"]
        r = c.patch("/api/settings", json={"access_code": "WXYZ6789", "retention_days": 3})
        assert r.status_code == 400 and "no access code" in r.json()["detail"]
        assert s.settings()["retention_days"] != 3
        assert "access_code" not in c.patch("/api/settings", json={"retention_days": 3}).json()["settings"]
        assert "access_code" not in c.get("/api/lan").json()


def test_no_global_limit_lets_one_client_lock_everyone_out(svc):
    app = create_app(svc(), lan=True)
    for i in range(12):                              # 120 wrong tries from 12 addresses...
        c = TestClient(app, client=(f"192.168.2.{i}", 5000), base_url=REMOTE_URL)
        assert {login(c, username=f"u{i}", password="wrong password!").status_code for _ in range(10)} == {401}
    fresh = TestClient(app, client=("192.168.3.1", 5000), base_url=REMOTE_URL)
    assert login(fresh).status_code == 303           # ...and someone else still signs in


@pytest.mark.parametrize("header", FORWARDING_HEADERS)
def test_every_forwarding_header_means_not_this_mac(svc, header):
    assert {"forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "via", "cf-connecting-ip",
            "true-client-ip"} <= set(FORWARDING_HEADERS)
    app = create_app(svc(admin=False), lan=True)
    c = TestClient(app, client=LOCAL, base_url=LOCAL_URL)
    assert c.get("/setup").status_code == 200
    assert c.get("/setup", headers={header: "203.0.113.9"}).status_code == 503


class _Reader:
    def load(self):
        pass


def _run_main(monkeypatch, tmp_path, *argv):
    """server.main() with a test Services and server.serve captured instead of serving."""
    import platescan.server as server_mod
    import platescan.services as services_mod
    s = Services(Paths(tmp_path), photo_reader=_Reader(), frame_reader_factory=None, vehicles=None,
                 notifiers=[], start_threads=False)
    ran = {}
    monkeypatch.setattr(services_mod, "default_services", lambda paths=None: ran.update(paths=paths) or s)
    monkeypatch.setattr(server_mod, "serve", lambda app, **kw: ran.update(app=app, **kw))
    monkeypatch.setattr(sys, "argv", ["platescan-web", *argv])
    from platescan.server import main
    main()
    s.stop()
    return s, ran


def test_main_lan_https_and_no_secret_printed(monkeypatch, tmp_path, capsys):
    s, ran = _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0", "--https", "--port", "8831")
    out = capsys.readouterr().out
    assert "Open https://127.0.0.1:8831/setup on this Mac to create the administrator account" in out
    assert "code" not in out.lower()
    assert ran["app"].state.lan is True and ran["app"].state.https is True and ran["proxy_headers"] is False
    assert ran["ssl_certfile"].endswith("cert.pem") and ran["ssl_keyfile"].endswith("key.pem")
    s.accounts.add_user("admin", PASSWORD, "admin")
    _run_main(monkeypatch, tmp_path, "--port", "8832")
    assert "/setup" not in capsys.readouterr().out                    # set up: nothing to say
    with pytest.raises(SystemExit) as e:
        _run_main(monkeypatch, tmp_path, "--new-code")
    assert "platescan users reset-password" in str(e.value.code)


# -- server batch: LAN Host allowlist ------------------------------------------------------


def test_lan_mode_answers_only_at_its_own_names(svc, monkeypatch):
    monkeypatch.setattr(security.socket, "gethostname", lambda: "Studio-Mac.home.arpa")
    app = create_app(svc(), lan=True, allow_hosts=["platescan.example", "fd00::5"])
    remote = TestClient(app, client=REMOTE, base_url=REMOTE_URL)
    for host in (f"{LAN_IP}:8765", LAN_IP, "studio-mac.local:8765", "STUDIO-MAC.LOCAL", "localhost:8765",
                 "127.0.0.1:8765", "[::1]:8765", "platescan.example:8765", "[fd00::5]:8765"):
        assert remote.get(CLOSED, headers={"Host": host}).status_code == 401, host   # past the Host check
    for host in ("evil.example", "evil.example:8765", "192.168.1.122:8765", "studio-mac.local.evil.example",
                 "studio-mac", "studio-mac.home.arpa", f"{LAN_IP}.nip.io", "10.0.0.4"):
        r = remote.get("/api/health", headers={"Host": host})
        assert r.status_code == 403 and "--allow-host" in r.json()["detail"], host
    page = remote.get("/", headers={"Host": "evil.example"}, follow_redirects=False)
    assert page.status_code == 403 and page.headers["content-type"].startswith("text/html")
    assert remote.get("/login", headers={"Host": "evil.example"}).status_code == 403
    # a browser tab on this Mac passes the Host check at a loopback name (it signs in like anyone)
    assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get(CLOSED).status_code == 401
    assert TestClient(app, client=LOCAL, base_url="http://studio-mac.local:8765").get(CLOSED).status_code == 401


def test_rebinding_page_cannot_spend_the_sign_in_limit(svc):
    app = create_app(svc(), lan=True)
    evil = TestClient(app, client=REMOTE, base_url="http://evil.example:8765")
    assert {login(evil, password="wrong password!").status_code for _ in range(12)} == {403}
    phone = TestClient(app, client=REMOTE, base_url=REMOTE_URL)     # same address: none of them counted
    assert login(phone).status_code == 303


def test_host_parser_is_strict():
    from platescan.security import host_name
    good = {"localhost": "localhost", "LOCALHOST:8765": "localhost", "127.0.0.1": "127.0.0.1",
            "192.168.1.121:65535": "192.168.1.121", "[::1]:8765": "::1", "[0:0::1]": "::1",
            "studio-mac.local": "studio-mac.local", "a.b-c.d": "a.b-c.d"}
    for value, name in good.items():
        assert host_name(value) == name, value
    for bad in ("", None, "user@localhost", "user:pw@localhost:8765", "localhost/x", "localhost?x", "localhost#x",
                "localhost, evil.example", "localhost,evil.example", "localhost:", "localhost:abc", "localhost:99999",
                "localhost:8765:1", "::1", "[::1", "[::1]x", "[zz::1]", "[fe80::1%25en0]", " localhost", "localhost ",
                "local host", "localhost\n", "-bad.example", "bad-.example", "a..b", "localhost.", "*.local",
                "loc\x00alhost", "under_score.local", "127.0.0.1\\@evil.example"):
        assert host_name(bad) is None, repr(bad)


@pytest.mark.parametrize("lan", [False, True])
def test_a_repeated_or_malformed_host_is_refused(svc, lan):
    import asyncio

    app = create_app(svc(f"d{lan}"), lan=lan)
    mw = app.build_middleware_stack()                 # the outermost layer is the Host check

    def status(headers):
        scope = {"type": "http", "method": "GET", "path": "/api/health", "raw_path": b"/api/health",
                 "query_string": b"", "headers": headers, "client": LOCAL, "server": ("127.0.0.1", 8765),
                 "scheme": "http", "http_version": "1.1", "root_path": "", "app": app}
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg):
            sent.append(msg)

        asyncio.run(mw(scope, receive, send))
        return next(m["status"] for m in sent if m["type"] == "http.response.start")

    assert status([(b"host", b"127.0.0.1:8765")]) == 200
    assert status([(b"host", b"127.0.0.1:8765"), (b"host", b"evil.example")]) == 403
    assert status([(b"host", b"127.0.0.1:8765"), (b"host", b"127.0.0.1:8765")]) == 403
    assert status([]) == 403
    assert status([(b"host", b"user@127.0.0.1:8765")]) == 403
    assert status([(b"host", b"127.0.0.1:8765/x")]) == 403


def test_allow_host_needs_lan_mode(svc, monkeypatch, tmp_path, capsys):
    # without LAN mode nobody signs in, so an extra name (a tunnel, a proxy) would be wide open
    with pytest.raises(ValueError, match="needs --host 0.0.0.0"):
        create_app(svc(), allow_hosts=["platescan.test"])
    for argv in (["--allow-host", "platescan.test"], ["--host", "127.0.0.1", "--allow-host", "tunnel.example"],
                 ["--host", "localhost", "--allow-host", "x.example"]):
        with pytest.raises(SystemExit) as e:
            _run_main(monkeypatch, tmp_path, *argv)
        assert e.value.code == 2, argv
        assert ("--allow-host needs --host 0.0.0.0 (without it platescan only listens on this Mac)"
                in capsys.readouterr().err), argv
    app = create_app(svc("b"))                          # and default mode answers at loopback names only
    assert TestClient(app, client=LOCAL, base_url="http://platescan.test:8765").get("/api/health").status_code == 403


def test_lan_names_are_looked_up_with_the_app_again_on_api_lan_and_rarely_otherwise(svc, monkeypatch):
    looks, addresses = [], ["10.0.0.9"]
    monkeypatch.setattr(security, "lan_addresses", lambda: looks.append(1) or list(addresses))
    now = [1000.0]
    monkeypatch.setattr(security, "clock", lambda: now[0])
    app = create_app(svc(), lan=True)
    assert looks == [1]                                 # built with the app, before any request
    c = TestClient(app, client=REMOTE, base_url="http://10.0.0.9:8765")
    assert c.get(CLOSED).status_code == 401 and looks == [1]
    addresses[:] = ["10.0.0.7"]                         # the Mac joins another network
    now[0] += 5
    assert c.get("/api/health", headers={"Host": "10.0.0.7:8765"}).status_code == 403   # looked < 30 s ago
    assert looks == [1]
    now[0] += security.HOSTS_REFRESH_S
    assert c.get(CLOSED, headers={"Host": "10.0.0.7:8765"}).status_code == 401   # a new look finds it
    assert len(looks) == 2 and c.get("/api/health", headers={"Host": "evil.example"}).status_code == 403
    assert len(looks) == 2                              # no new look within the window
    addresses[:] = ["10.0.0.5"]
    now[0] += 1
    lan = signed_in(app, client=LOCAL, base_url=LOCAL_URL).get("/api/lan").json()
    assert lan["urls"] == ["http://10.0.0.5:8765"] and len(looks) == 3     # one look serves both
    assert c.get(CLOSED, headers={"Host": "10.0.0.5:8765"}).status_code == 401   # the shown address works
    assert c.get("/api/health", headers={"Host": "10.0.0.7:8765"}).status_code == 403   # the old one doesn't
    assert len(looks) == 3


def test_main_allow_host(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(security, "lan_addresses", lambda: [LAN_IP])
    s, ran = _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0", "--insecure-http", "--allow-host", "Platescan.Example",
                       "--allow-host", "cam.lan:8765")
    app = ran["app"]
    for base in ("http://platescan.example:8765", "http://cam.lan:8765", REMOTE_URL):   # 503: past the Host
        assert TestClient(app, client=REMOTE, base_url=base).get(CLOSED).status_code == 503, base  # check, not set up
    assert TestClient(app, client=REMOTE, base_url="http://other.example").get("/api/health").status_code == 403
    s2, ran2 = _run_main(monkeypatch, tmp_path, "--host", "100.64.1.2", "--insecure-http")   # a specific address is answered at
    assert TestClient(ran2["app"], client=REMOTE, base_url="http://100.64.1.2:8765").get(CLOSED).status_code == 503
    with pytest.raises(SystemExit):
        _run_main(monkeypatch, tmp_path, "--allow-host", "evil.example/x")
    assert "not a host name" in capsys.readouterr().err


# -- final review ---------------------------------------------------------------------------

def _no_framing(r) -> bool:
    return (r.headers.get_list("x-frame-options") == ["DENY"]
            and "frame-ancestors 'none'" in r.headers.get("content-security-policy", ""))


def test_every_response_refuses_to_be_framed(svc):
    """Clickjacking: pages, the API, refusals and the sign-in page all say "never in a frame"."""
    local = TestClient(create_app(svc("a")), base_url=LOCAL_URL)
    for r in (local.get("/"), local.get("/api/health"), local.get("/static/app.css"),
              local.get("/api/events/999"),                                     # a 404
              local.get("/api/health", headers={"Host": "evil.example"}),       # the Host refusal
              local.post("/api/watchlist", json={"pattern": "A*"}, headers={"Origin": "http://evil.example"})):
        assert _no_framing(r), (r.request.url, r.status_code, r.headers)
    lan = create_app(svc("b"), lan=True)
    phone = TestClient(lan, client=REMOTE, base_url=REMOTE_URL)
    for r in (phone.get(CLOSED),                                                # 401 before sign-in
              phone.get("/login"),                                              # sets its own XFO: not doubled
              phone.get("/settings", follow_redirects=False)):
        assert _no_framing(r), (r.request.url, r.status_code, r.headers)


def test_the_web_app_logs_no_api_key_or_webhook_token(caplog):
    """httpx logs every request's full URL at INFO: the CarsXE key is in the query string and a
    webhook URL often holds a token. The web app's logging keeps both out of its output."""
    import logging

    import httpx

    from platescan.alerts import WebhookNotifier
    from platescan.server import QUIET_LOGGERS, configure_logging
    from platescan.vehicle import CarsXELookup

    key, token = "CARSXE-KEY-5b1f", "hook-token-9c2e"
    hook = f"https://hooks.example/services/{token}?token={token}"

    def answer(request):
        if "carsxe" in request.url.host:
            return httpx.Response(200, json={"success": True, "make": "Honda", "vin": "V1"})
        if request.url.host == "down.example":
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
        return httpx.Response(200)

    def lookups_and_hooks():
        client = httpx.Client(transport=httpx.MockTransport(answer))
        assert CarsXELookup(key, client=client).lookup("AXJL595").make == "Honda"
        assert WebhookNotifier(lambda: {"webhook_url": hook}, client).send_sync("t", "b", {}) == (True, "The webhook answered HTTP 200.")
        down = hook.replace("hooks.example", "down.example")
        ok, detail = WebhookNotifier(lambda: {"webhook_url": down}, client).send_sync("t", "b", {})
        assert not ok and token not in detail                                  # shown in Settings, and logged
        logging.getLogger("platescan").warning("webhook failed: %s", detail)

    from platescan.server import MaskSecrets

    levels = {name: logging.getLogger(name).level for name in QUIET_LOGGERS}
    # An earlier test's configure_logging() may have left MaskSecrets on a handler that lives
    # for the whole run; it rewrites records in place, so take it off to see the leak first.
    masking = [(h, f) for h in logging.getLogger().handlers for f in h.filters if isinstance(f, MaskSecrets)]
    for h, f in masking:
        h.removeFilter(f)
    try:
        for name in QUIET_LOGGERS:                                              # as before the fix...
            logging.getLogger(name).setLevel(logging.NOTSET)
        with caplog.at_level(logging.DEBUG):
            lookups_and_hooks()
        assert key in caplog.text and token in caplog.text                     # ...both leaked
        caplog.clear()
        configure_logging()
        with caplog.at_level(logging.DEBUG):
            lookups_and_hooks()
        assert caplog.records and key not in caplog.text and token not in caplog.text, caplog.text
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)
        for h, f in masking:
            h.addFilter(f)


def test_carsxe_refusal_message_never_repeats_the_key():
    import httpx

    from platescan.vehicle import CarsXELookup

    key = "CARSXE-KEY-5b1f"
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(401, json={"message": f"Invalid key {key}"})))
    with pytest.raises(PermissionError) as e:
        CarsXELookup(key, client=client).lookup("AXJL595")
    assert key not in str(e.value) and str(e.value).startswith("CarsXE: Invalid key")


def test_camera_flag_stores_a_local_file_as_an_absolute_path(monkeypatch, tmp_path):
    work = tmp_path / "work"
    (work / "clips").mkdir(parents=True)
    monkeypatch.chdir(work)
    s, _ = _run_main(monkeypatch, tmp_path, "--camera", "clips/lot.mp4", "--loop")
    [cam] = s.store.list_cameras()
    assert cam["source"] == str(work / "clips" / "lot.mp4") and cam["name"] == "lot.mp4" and cam["loop"]
    s.store.update_camera(cam["id"], source="clips/lot.mp4")                    # stored as typed by an older start
    s, _ = _run_main(monkeypatch, tmp_path, "--camera", "clips/lot.mp4")
    assert [c["source"] for c in s.store.list_cameras()] == [str(work / "clips" / "lot.mp4")]  # fixed, not doubled
    for raw in ("0", "rtsp://gate.local/stream", "http://cam.local/video.mjpg"):
        s, _ = _run_main(monkeypatch, tmp_path, "--camera", raw)
        assert any(c["source"] == raw for c in s.store.list_cameras()), raw     # kept as given


def _contrast_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parent.parent / "scripts" / "check_contrast.py"
    spec = importlib.util.spec_from_file_location("check_contrast", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _login_themes():
    import re
    blocks = re.findall(r":root\{([^{}]*)\}", signin.LOGIN_CSS)
    assert len(blocks) == 2, "LOGIN_CSS has a light :root block and a dark one"
    cc = _contrast_script()
    light = cc.tokens(cc.declarations(blocks[0]))
    return cc, light, {**light, **cc.tokens(cc.declarations(blocks[1]))}


def test_login_page_uses_the_apps_colours():
    # The sign-in page cannot load app.css's tokens (it is self-contained), so it repeats them:
    # every token it sets is app.css's own value in the same theme, so check_contrast.py's
    # ratios hold for it, and it drifts with the app only through this test.
    cc, light, dark = _login_themes()
    css = cc.CSS.read_text()
    app_light = cc.tokens(cc.rules(css, ":root"))
    app_dark = {**app_light, **cc.tokens(cc.rules(css, ':root[data-theme="dark"]'))}
    same = lambda a, b: a.replace(" ", "").lower() == b.replace(" ", "").lower()  # noqa: E731
    for mine, app, theme in ((light, app_light, "light"), (dark, app_dark, "dark")):
        for name, value in mine.items():
            assert name in app, f"--{name} is not an app token"
            assert same(value, app[name]), f"{theme} --{name}: {value} is not app.css's {app[name]}"


def test_login_page_text_contrast():
    cc, light, dark = _login_themes()
    for theme, props in (("light", light), ("dark", dark)):
        env = cc.Env(props)
        page = env.opaque("var(--bg)")  # everything sits on the page itself, the terms on a surface
        err_bg = cc.over(env.color("color-mix(in srgb,var(--red) 12%,transparent)"), page)
        surface = env.opaque("var(--surface)")
        pairs = [
            ("text (and what is typed in a field)", env.opaque("var(--text)"), page),
            ("text-2 (the hint, the labels, the name)", env.opaque("var(--text-2)"), page),
            ("the error", env.opaque("var(--red-text)"), err_bg),
            ("the terms", env.opaque("var(--text)"), surface),
            ("the button label", env.opaque("#fff"), env.opaque("var(--accent-fill)")),
            ("the button label on hover", env.opaque("#fff"), env.opaque("color-mix(in srgb,#000 9%,var(--accent-fill))")),
        ]
        for label, fg, bg in pairs:
            r = cc.ratio(fg, bg)
            assert r >= 4.5, f"{theme} {label}: {r:.2f}"
        ring = env.opaque("var(--accent)")
        assert cc.ratio(ring, page) >= 3.0, f"{theme} focus ring"
    for used in ("color-mix(in srgb,var(--red) 12%,transparent)", "color-mix(in srgb,#000 9%,var(--accent-fill))"):
        assert used in signin.LOGIN_CSS, used  # the colours checked above
    assert "prefers-reduced-motion:reduce" in signin.LOGIN_CSS


def test_login_page_is_self_contained_and_signs_in_from_a_browser(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url=REMOTE_URL)
    page = remote.get("/login").text
    # nothing but inline CSS and the vendored icon, which is open before sign-in
    assert "<script" not in page and "http://" not in page.split("</style>")[1] and "https://" not in page
    for ref in ("/static/favicon.svg",):
        assert ref in page and remote.get(ref).status_code == 200, ref
    # no-referrer would make the browser send the form's POST with Origin: null, which the CSRF
    # check refuses: nobody could sign in. same-origin sends no referrer to other sites either.
    assert '<meta name="referrer" content="same-origin">' in page
    form = {"username": "admin", "password": PASSWORD, "purpose": "Parking enforcement"}
    assert remote.post("/login", data=form, follow_redirects=False,
                       headers={"Origin": "null"}).status_code == 403  # why no-referrer broke sign-in
    ok = remote.post("/login", data=form, follow_redirects=False,
                     headers={"Origin": REMOTE_URL, "Sec-Fetch-Site": "same-origin"})
    assert ok.status_code == 303 and COOKIE in ok.cookies




# -- LAN mode needs HTTPS ------------------------------------------------------------------


def test_lan_without_https_is_refused_unless_insecure_http(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0")
    assert e.value.code == 2 and "--insecure-http" in capsys.readouterr().err
    s, ran = _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0", "--insecure-http")
    assert "WARNING: serving plain HTTP" in capsys.readouterr().err
    assert ran["app"].state.lan is True and ran["app"].state.https is False and "ssl_certfile" not in ran
    _, ran = _run_main(monkeypatch, tmp_path, "--host", "127.0.0.1")    # loopback: plain HTTP is fine
    assert ran["app"].state.https is False and "WARNING" not in capsys.readouterr().err


def test_cert_and_key_serve_your_own_certificate(monkeypatch, tmp_path, capsys):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    for bad in (("--cert", str(cert)), ("--key", str(key)), ("--cert", str(cert), "--key", str(key))):
        with pytest.raises(SystemExit):
            _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0", *bad)     # one alone, or missing files
    err = capsys.readouterr().err
    assert "--cert and --key go together" in err and "no such file" in err
    cert.write_text("cert"), key.write_text("key")
    _, ran = _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0", "--cert", str(cert), "--key", str(key))
    assert ran["app"].state.https is True                               # --cert implies --https
    assert (ran["ssl_certfile"], ran["ssl_keyfile"]) == (str(cert.resolve()), str(key.resolve()))


def test_session_cookie_is_secure_under_https_from_main(monkeypatch, tmp_path):
    s, ran = _run_main(monkeypatch, tmp_path, "--https")
    s.accounts.add_user("admin", PASSWORD, "admin")
    c = TestClient(ran["app"], client=LOCAL, base_url="https://localhost")
    r = login(c, username="admin")
    assert r.status_code == 303 and "Secure" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]


def test_main_data_flag_and_env(monkeypatch, tmp_path, capsys):
    _, ran = _run_main(monkeypatch, tmp_path, "--data", str(tmp_path / "flag"))
    assert ran["paths"].root == tmp_path / "flag"
    monkeypatch.setenv("PLATESCAN_DATA", str(tmp_path / "env"))
    _, ran = _run_main(monkeypatch, tmp_path)
    assert ran["paths"].root == tmp_path / "env"


def test_log_file_rotates_and_no_secret_is_logged_at_startup(monkeypatch, tmp_path, capsys):
    import logging
    import logging.handlers

    from platescan.server import LOG_FILE_BYTES, LOG_FILE_COUNT
    log_file = tmp_path / "logs" / "platescan.log"
    log_file.parent.mkdir(mode=0o755)                                          # an existing, open folder
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        s, ran = _run_main(monkeypatch, tmp_path, "--log-file", str(log_file),
                           "--camera", "rtsp://admin:s3cret-pw@cam.local/live?token=t0k3n")
        files = [h for h in root.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
        assert len(files) == 1 and files[0].maxBytes == LOG_FILE_BYTES == 10 * 1024 * 1024
        assert files[0].backupCount == LOG_FILE_COUNT == 5
        logging.getLogger("platescan").warning("camera failed: %s", "rtsp://admin:s3cret-pw@cam.local/live?token=t0k3n")
        files[0].flush()
        text = log_file.read_text()
        assert "camera failed: rtsp://admin:•••@cam.local/live?token=•••" in text
        out = capsys.readouterr()
        for secret in ("s3cret-pw", "t0k3n", PASSWORD):
            assert secret not in text and secret not in out.out and secret not in out.err
    finally:
        for h in root.handlers[:]:
            if h not in before:
                root.removeHandler(h)
                h.close()


def test_log_file_is_private_and_tracebacks_are_masked(tmp_path):
    import logging
    import stat

    from platescan.server import MaskSecrets, configure_logging

    log_file = tmp_path / "logs" / "platescan.log"
    log_file.parent.mkdir(mode=0o755)                                          # an existing, open folder
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        configure_logging(log_file)
        added = [h for h in root.handlers if h not in before]
        try:
            raise RuntimeError("cannot open rtsp://admin:hunter2@cam.local/stream")
        except RuntimeError:
            logging.getLogger("platescan").exception("camera failed")
        for h in added:
            h.flush()
        text = log_file.read_text()
        assert "camera failed" in text and "RuntimeError" in text
        assert "hunter2" not in text and "admin:•••@cam.local" in text
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(log_file.parent.stat().st_mode) == 0o700
        for h in added:
            h.doRollover()                                                     # a new file after rotation
            h.flush()
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "logs" / "platescan.log.1").stat().st_mode) == 0o600
    finally:
        for h in [h for h in root.handlers if h not in before]:
            root.removeHandler(h)
            h.close()
        for h in root.handlers:
            for f in [f for f in h.filters if isinstance(f, MaskSecrets)]:
                h.removeFilter(f)


def test_data_folder_is_private(tmp_path):
    import stat

    from platescan.services import Paths, Services

    root = tmp_path / "data"
    root.mkdir(mode=0o755)
    s = Services(Paths(root), photo_reader=None, frame_reader_factory=None, vehicles=None, notifiers=[],
                 start_threads=False)
    try:
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
    finally:
        s.stop()


def test_uvicorn_tracebacks_are_masked_and_reach_the_log_file(tmp_path):
    """An exception uvicorn itself logs (an error escaping a route) goes through the root
    logger's handlers: masked, and into --log-file."""
    import logging
    import socket
    import threading
    import time

    import httpx
    import uvicorn
    from fastapi import FastAPI

    from platescan.server import MaskSecrets, configure_logging, server_config

    app = FastAPI()

    @app.get("/boom")
    def boom():
        raise RuntimeError("cannot open rtsp://admin:hunter2@cam.local/stream")

    log_file = tmp_path / "logs" / "platescan.log"
    root = logging.getLogger()
    before = list(root.handlers)
    # an earlier test's uvicorn.Config (its default logging) gave uvicorn's loggers their own handlers
    logging.getLogger("uvicorn").addHandler(logging.StreamHandler())
    logging.getLogger("uvicorn").propagate = False
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    try:
        configure_logging(log_file)
        server = uvicorn.Server(server_config(app, lifespan="off", log_level="warning"))
        t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        t.start()
        deadline = time.time() + 5
        while not server.started and time.time() < deadline:
            time.sleep(0.02)
        assert httpx.get(f"http://127.0.0.1:{sock.getsockname()[1]}/boom", timeout=5).status_code == 500
        server.should_exit = True
        t.join(5)
        for h in root.handlers:
            h.flush()
        text = log_file.read_text()
        assert "Exception in ASGI application" in text and "RuntimeError" in text
        assert "hunter2" not in text and "admin:•••@cam.local" in text
    finally:
        sock.close()
        for h in [h for h in root.handlers if h not in before]:
            root.removeHandler(h)
            h.close()
        for h in root.handlers:
            for f in [f for f in h.filters if isinstance(f, MaskSecrets)]:
                h.removeFilter(f)

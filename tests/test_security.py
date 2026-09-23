import socket
import subprocess

import pytest
from fastapi.testclient import TestClient

from platescan import security
from platescan.security import Guard, ensure_cert, is_loopback, lan_addresses, new_access_code
from platescan.server import create_app
from platescan.services import Paths, Services

REMOTE = ("192.168.1.50", 5000)
LOCAL = ("127.0.0.1", 5000)
LOCAL_URL = "http://127.0.0.1:8765"  # the Host a browser on this Mac sends


@pytest.fixture
def svc(tmp_path):
    made = []

    def make(sub="a", code="ABCD2345"):
        s = Services(Paths(tmp_path / sub), photo_reader=None, frame_reader_factory=None, vehicles=None,
                     notifiers=[], start_threads=False)
        if code is not None:
            s.update_settings({"access_code": code})
        made.append(s)
        return s

    yield make
    for s in made:
        s.stop()


def test_access_code_alphabet():
    c = new_access_code()
    assert len(c) == 8 and not set(c) & set("0O1IL")
    assert len({new_access_code() for _ in range(50)}) == 50


def test_guard_cookie_roundtrip():
    g = Guard(b"k" * 32, lambda: "ABCD2345", https=False)
    v = g.cookie_value(now=1000.0)
    assert g.valid(v, now=1000.0 + 86400) and not g.valid(v, now=1000.0 + 31 * 86400)
    assert not g.valid(v.replace(".", ".x"), now=1000.0) and not g.valid("", now=1000.0)
    assert g.check_code("abcd2345") and not g.check_code("ABCD2346")


def test_guard_rejects_malformed_and_foreign_cookies():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    v = g.cookie_value(now=1000.0)
    expiry, sig = v.split(".", 1)
    for bad in (None, "nodot", f"{expiry}.{sig}é", f"²{expiry}.{sig}", f"{int(expiry) + 1}.{sig}", f".{sig}"):
        assert not g.valid(bad, now=1000.0)  # never raises, never passes
    assert not Guard(b"j" * 32, lambda: "ABCD2345").valid(v, now=1000.0)  # another secret


def test_changing_the_access_code_signs_everyone_out():
    code = {"v": "ABCD2345"}
    g = Guard(b"k" * 32, lambda: code["v"])
    v = g.cookie_value(now=1000.0)
    code["v"] = "WXYZ6789"
    assert not g.valid(v, now=1000.0)
    code["v"] = ""
    assert not g.valid(g.cookie_value(now=1000.0), now=1000.0) and not g.check_code("")


def test_check_code_forgives_dash_space_case_and_rejects_non_ascii():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    assert g.check_code("abcd-2345") and g.check_code(" ABCD 2345 ")
    assert not g.check_code("ÄBCD2345") and not g.check_code("ABCD234")


def test_lan_mode_requires_login_for_remote_clients(svc):
    app = create_app(svc(), lan=True)
    remote = TestClient(app, client=REMOTE)
    r = remote.get("/api/health", follow_redirects=False)
    assert r.status_code == 401
    assert remote.get("/plates", follow_redirects=False).headers["location"].startswith("/login")
    assert remote.get("/login").status_code == 200
    bad = remote.post("/login", data={"code": "WRONG123"}, follow_redirects=False)
    assert bad.status_code == 200 and "not right" in bad.text
    ok = remote.post("/login", data={"code": "ABCD2345", "next": "/plates"}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/plates" and "ps_auth" in ok.cookies
    assert remote.get("/api/health").status_code == 200


def test_login_cookie_flags(svc):
    for https in (False, True):
        remote = TestClient(create_app(svc(f"h{https}"), lan=True, https=https), client=REMOTE)
        cookie = remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=2592000" in cookie
        assert ("Secure" in cookie) is https


def test_guarded_responses_by_kind(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE)
    assert remote.get("/media/x.jpg").status_code == 401
    assert remote.post("/api/alerts/ack", json={}).status_code == 401
    assert remote.delete("/api/data").status_code == 401
    assert remote.post("/plates").status_code == 401          # a write is never redirected
    loc = remote.get("/plates/AB12?x=1&y=2", follow_redirects=False).headers["location"]
    assert loc == "/login?next=/plates/AB12%3Fx%3D1%26y%3D2"
    assert remote.get("/login?next=/plates/AB12%3Fx%3D1").text.count('value="/plates/AB12?x=1"') == 1
    assert remote.get("/static/favicon.svg").status_code == 200   # the login page needs it
    assert remote.get("/docs", follow_redirects=False).status_code == 303


def test_login_never_redirects_off_site(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE)
    for nxt in ("//evil.example", "https://evil.example", "/\\evil.example", "/\t/evil.example", "evil", "/login"):
        r = remote.post("/login", data={"code": "ABCD2345", "next": nxt}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/", nxt
    page = remote.get("/login", params={"next": '/"><script>x</script>'}).text
    assert "<script>x" not in page


def test_login_form_post_under_the_csrf_check(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url="http://192.168.1.121:8765")
    same = remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False,
                       headers={"Origin": "http://192.168.1.121:8765", "Sec-Fetch-Site": "same-origin"})
    assert same.status_code == 303
    cross = TestClient(create_app(svc("b"), lan=True), client=REMOTE, base_url="http://192.168.1.121:8765")
    r = cross.post("/login", data={"code": "ABCD2345"}, follow_redirects=False,
                   headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and "ps_auth" not in r.cookies


def test_login_body_is_capped(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE)
    r = remote.post("/login", content=b"code=" + b"A" * 100_000,
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


def test_loopback_is_exempt_and_default_has_no_guard(svc):
    app = create_app(svc(), lan=True)
    assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/api/health").status_code == 200
    v6 = TestClient(app, client=("::1", 5000), base_url=LOCAL_URL)  # TestClient can't parse an IPv6 base_url
    assert v6.get("/api/health", headers={"Host": "[::1]:8765"}).status_code == 200
    assert TestClient(app, client=("127.0.0.1", 1), base_url="http://localhost:8765") \
        .get("/api/health").status_code == 200
    assert TestClient(create_app(svc("b")), client=REMOTE).get("/api/health").status_code == 200


def test_loopback_exemption_is_not_spoofable(svc):
    app = create_app(svc(), lan=True)
    # the default TestClient peer name is not an address, so it gets no exemption
    assert TestClient(app).get("/api/health").status_code == 401
    # a forwarding header never grants loopback, and a proxied loopback request loses it
    spoof = TestClient(app, client=REMOTE, base_url=LOCAL_URL, headers={"X-Forwarded-For": "127.0.0.1"})
    assert spoof.get("/api/health").status_code == 401
    for h in ({"X-Forwarded-For": "203.0.113.9"}, {"Forwarded": "for=203.0.113.9"}, {"X-Real-IP": "203.0.113.9"}):
        assert TestClient(app, client=LOCAL, base_url=LOCAL_URL, headers=h).get("/api/health").status_code == 401
    # DNS rebinding: a page on another name that resolves to 127.0.0.1 is not this Mac's browser tab
    assert TestClient(app, client=LOCAL, base_url="http://evil.example:8765").get("/api/health").status_code == 401


def test_is_loopback():
    assert is_loopback("127.0.0.1") and is_loopback("127.8.9.1") and is_loopback("::1")
    assert is_loopback("::ffff:127.0.0.1")
    for h in ("testclient", "localhost", "192.168.1.50", "", None, "::ffff:192.168.1.5"):
        assert not is_loopback(h)


def test_login_rate_limit(svc):
    remote = TestClient(create_app(svc(), lan=True), client=("192.168.1.77", 5000))
    codes = [remote.post("/login", data={"code": "NOPE9999"}).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429
    # even the right code waits, and another address is not affected
    assert remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).status_code == 429
    other = TestClient(remote.app, client=("192.168.1.78", 5000))
    assert other.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).status_code == 303


def test_rate_limit_window_expires():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    assert all(g.allow_attempt("ip", now=100.0 + i) for i in range(10))
    assert not g.allow_attempt("ip", now=200.0)
    assert g.allow_attempt("ip", now=100.0 + 301 + 9)


def test_no_access_code_means_no_remote_login(svc):
    remote = TestClient(create_app(svc(code=None), lan=True), client=REMOTE)
    assert remote.post("/login", data={"code": ""}, follow_redirects=False).status_code == 200
    assert remote.get("/api/health").status_code == 401


def test_session_secret_is_private_and_stable(svc, tmp_path):
    s = svc()
    create_app(s, lan=True)
    key = s.paths.tls / "session.key"
    assert key.stat().st_mode & 0o777 == 0o600 and len(key.read_bytes()) == 32
    before = key.read_bytes()
    create_app(s, lan=True)
    assert key.read_bytes() == before


def test_lan_endpoint(svc):
    app = create_app(svc(), lan=True, https=True)
    d = TestClient(app, client=("127.0.0.1", 1), base_url="https://127.0.0.1:8830").get("/api/lan").json()
    assert d["lan"] is True and d["https"] is True and d["access_code"] == "ABCD2345"
    assert all(u.startswith("https://") and u.endswith(":8830") for u in d["urls"])
    assert d["qr_svg"] is None or d["qr_svg"].lstrip().startswith("<?xml") or "<svg" in d["qr_svg"]


def test_lan_endpoint_urls_and_qr(svc, monkeypatch):
    monkeypatch.setattr(security, "lan_addresses", lambda: ["192.168.1.121", "10.0.0.4"])
    app = create_app(svc(), lan=True)
    d = TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/api/lan").json()
    assert d["urls"] == ["http://192.168.1.121:8765", "http://10.0.0.4:8765"]
    assert d["qr_svg"].startswith("<svg") and "#1f3b8f" in d["qr_svg"]
    off = TestClient(create_app(svc("b")), client=LOCAL).get("/api/lan").json()
    assert off == {"lan": False, "https": False, "urls": [], "access_code": None, "qr_svg": None}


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

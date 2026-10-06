"""Compliance settings, jurisdiction rules and the checklist."""
import re

import pytest

from platescan import compliance
from platescan.server import create_app
from platescan.services import Paths, Services, validate_settings

from .conftest import make_user, signed_in
from .test_api import LOCAL, R


@pytest.fixture
def svc(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    s.filevault = lambda: True
    s.test_app = create_app(s, static_dir=tmp_path / "nostatic")
    yield s
    s.stop()


def states(items):
    return {i["key"]: i["state"] for i in items}


def test_every_rule_is_complete():
    want = {"US-CA", "US-AR", "US-NH", "US-ME", "US-VT", "US-NE", "US-MT", "US-UT", "US-CT", "US-WA", "US-IL",
            "US-MN", "US-other", "CA-ON", "CA-AB", "CA-BC", "CA-QC", "CA-other", "EU", "UK", "other"}
    assert want <= set(compliance.JURISDICTIONS)
    for code, r in compliance.JURISDICTIONS.items():
        assert r["status"] in ("blocked", "restricted", "ok") and r["label"] and r["notes"], code
        assert 1 <= len(re.split(r"(?<=[.!?:])\s+(?=[A-Z])", r["notes"])) <= 3, code
    assert {c for c, r in compliance.JURISDICTIONS.items() if r["status"] == "blocked"} == {"US-NH", "US-ME", "US-VT"}
    assert compliance.JURISDICTIONS["US-AR"]["max_retention_days"] == 60
    assert compliance.JURISDICTIONS["US-UT"]["max_retention_days"] == 30
    assert "not legal advice" in compliance.DISCLAIMER and "2026-10-03" in compliance.DISCLAIMER


def test_settings_validation():
    ok = validate_settings({"operator_name": "  Acme   Parking ", "operator_contact": "privacy@acme.test",
                            "operator_website": "https://acme.test/", "jurisdiction": "US-CA",
                            "sharing_statement": "We never share.", "signage_confirmed": True,
                            "blocked_override": False})
    assert ok["operator_name"] == "Acme Parking"
    assert validate_settings({"operator_website": ""})["operator_website"] == ""
    for bad, words in (({"jurisdiction": "XX"}, "from the list"), ({"operator_website": "acme.test"}, "https://"),
                       ({"operator_website": "javascript:alert(1)"}, "https://"),
                       ({"operator_name": 5}, "must be text"), ({"operator_name": "x" * 101}, "up to 100"),
                       ({"signage_confirmed": "yes"}, "on or off")):
        with pytest.raises(ValueError, match=words):
            validate_settings(bad)


def test_checklist_follows_the_settings(svc):
    make_user(svc, "boss")
    s = states(compliance.status(svc, filevault=lambda: None))
    assert s["admin"] == "ok" and s["operator"] == "fail" and s["jurisdiction"] == "fail"
    assert s["filevault"] == "warn" and s["signage"] == "warn" and s["https"] == "ok" and s["webhook"] == "ok"
    svc.update_settings({"operator_name": "Acme", "operator_contact": "privacy@acme.test", "jurisdiction": "US-CT",
                         "retention_days": 30, "signage_confirmed": True, "operator_website": "https://acme.test/lpr",
                         "webhook_url": "https://hooks.example.com/secret-token"})
    items = compliance.status(svc, lan=True, https=False, filevault=lambda: False)
    s = states(items)
    assert s["operator"] == s["jurisdiction"] == s["privacy"] == s["signage"] == "ok"
    assert s["retention"] == "fail" and s["https"] == "fail" and s["filevault"] == "fail"
    hook = next(i for i in items if i["key"] == "webhook")
    assert hook["state"] == "warn" and "hooks.example.com" in hook["detail"] and "secret" not in hook["detail"]
    svc.update_settings({"retention_days": 21})
    assert states(compliance.status(svc, lan=True, https=True))["retention"] == "ok"
    # Utah's 30 days is guidance (a warrant condition): a warning, not a failure
    svc.update_settings({"jurisdiction": "US-UT", "retention_days": 60})
    assert states(compliance.status(svc, filevault=lambda: True))["retention"] == "warn"


def test_changing_jurisdiction_does_not_touch_retention(svc):
    svc.update_settings({"retention_days": 90})
    svc.update_settings({"jurisdiction": "US-AR"})
    assert svc.settings()["retention_days"] == 90
    s = states(compliance.status(svc, filevault=lambda: True))
    assert s["retention"] == "fail" and s["allowed"] == "warn"


def test_blocked_jurisdiction_fails_without_override(svc):
    svc.update_settings({"jurisdiction": "US-NH"})
    assert states(compliance.status(svc, filevault=lambda: True))["allowed"] == "fail"
    assert compliance.is_blocked(svc.settings())
    svc.update_settings({"blocked_override": True})
    assert states(compliance.status(svc, filevault=lambda: True))["allowed"] == "warn"
    assert not compliance.is_blocked(svc.settings())


def test_california_needs_the_privacy_fields(svc):
    svc.update_settings({"jurisdiction": "US-CA"})
    item = next(i for i in compliance.status(svc, filevault=lambda: True) if i["key"] == "privacy")
    assert item["state"] == "fail" and "operator's name" in item["detail"]


def test_the_policy_counts_as_posted_only_on_a_public_website(svc):
    svc.update_settings({"operator_name": "Acme", "operator_contact": "privacy@acme.test", "jurisdiction": "US-CT"})
    item = next(i for i in compliance.status(svc, filevault=lambda: True) if i["key"] == "privacy")
    assert item["label"] == "Policy posted publicly" and item["state"] == "warn"
    assert "preview" in item["detail"] and "not for the public" in item["detail"]
    svc.update_settings({"jurisdiction": "US-CA"})
    assert states(compliance.status(svc, filevault=lambda: True))["privacy"] == "fail"
    svc.update_settings({"operator_website": "https://acme.test/lpr"})
    item = next(i for i in compliance.status(svc, filevault=lambda: True) if i["key"] == "privacy")
    assert item["state"] == "ok" and "https://acme.test/lpr" in item["detail"]


def test_the_override_counts_only_for_the_jurisdiction_it_was_attested_for(svc):
    svc.update_settings({"jurisdiction": "US-NH", "blocked_override": True})
    assert svc.settings()["blocked_override_for"] == "US-NH" and not compliance.is_blocked(svc.settings())
    assert "override" not in states(compliance.status(svc, filevault=lambda: True))
    svc.update_settings({"jurisdiction": "US-VT"})                 # moved: the attestation is stale
    s = svc.settings()
    assert s["blocked_override"] is True and compliance.is_blocked(s)
    items = states(compliance.status(svc, filevault=lambda: True))
    assert items["override"] == "fail" and items["allowed"] == "fail"
    svc.update_settings({"blocked_override_for": "US-VT"})          # can't be set directly
    assert compliance.is_blocked(svc.settings())
    svc.update_settings({"blocked_override": True})                 # attested again, for here
    assert not compliance.is_blocked(svc.settings())
    svc.update_settings({"blocked_override": False})
    assert svc.settings()["blocked_override_for"] == ""


def test_renewing_a_stale_override_through_the_api_needs_a_reason_and_is_audited(svc):
    admin = signed_in(svc.test_app, base_url=LOCAL)
    assert admin.patch("/api/settings", json={"jurisdiction": "US-NH", "blocked_override": True,
                                              "blocked_override_reason": "Counsel letter"}).status_code == 200
    assert admin.patch("/api/settings", json={"jurisdiction": "US-VT"}).status_code == 200
    assert compliance.is_blocked(svc.settings())
    r = admin.patch("/api/settings", json={"blocked_override": True})
    assert r.status_code == 400 and "Say why" in r.json()["detail"]
    assert admin.patch("/api/settings", json={"blocked_override": True,
                                              "blocked_override_reason": "Vermont counsel letter"}).status_code == 200
    assert not compliance.is_blocked(svc.settings())
    rows = svc.store.audit_rows(limit=5, action="override_on")[0]
    assert [r["target"] for r in rows] == ["US-VT", "US-NH"]
    # sending the same attestation again changes nothing and needs no reason
    assert admin.patch("/api/settings", json={"blocked_override": True}).status_code == 200


def test_api(svc):
    admin = signed_in(svc.test_app, base_url=LOCAL)
    assert signed_in(svc.test_app, "operator", base_url=LOCAL).get("/api/compliance").status_code == 403
    svc.update_settings({"jurisdiction": "UK"})
    r = admin.get("/api/compliance").json()
    assert r["jurisdiction"]["code"] == "UK" and r["jurisdiction"]["label"] == "United Kingdom"
    assert r["as_of"] == "2026-10-03" and r["blocked"] is False
    assert {i["key"] for i in r["checklist"]} >= {"admin", "operator", "jurisdiction", "privacy", "retention",
                                                  "signage", "https", "filevault", "webhook", "vehicle_lookup"}
    assert all(set(i) == {"key", "label", "state", "detail", "fix"} for i in r["checklist"])
    assert any(x["code"] == "US-NH" and x["status"] == "blocked" for x in r["rules"])
    bad = admin.patch("/api/settings", json={"jurisdiction": "Mars"})
    assert bad.status_code == 400 and "list" in bad.json()["detail"]


def test_filevault_probe_reads_fdesetup(monkeypatch):
    import subprocess
    from types import SimpleNamespace
    for out, want in (("FileVault is On.\n", True), ("FileVault is Off.\n", False), ("", None)):
        monkeypatch.setattr(compliance, "_fv_cache", None)
        monkeypatch.setattr(compliance.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=out))
        assert compliance.filevault_on() is want
    monkeypatch.setattr(compliance, "_fv_cache", None)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("fdesetup", 5)
    monkeypatch.setattr(compliance.subprocess, "run", boom)
    assert compliance.filevault_on() is None

"""The public privacy policy and the printable signs."""
import re

import pytest
from fastapi.testclient import TestClient

from platescan.server import create_app
from platescan.services import Paths, Services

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


def text(page: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


def test_privacy_is_public_and_says_when_it_is_not_set_up(svc):
    make_user(svc, "boss")
    anon = TestClient(svc.test_app, base_url=LOCAL)
    r = anon.get("/privacy", follow_redirects=False)
    assert r.status_code == 200 and "not set up yet" in r.text and "<script" not in r.text


def test_privacy_covers_every_element(svc):
    make_user(svc, "boss")
    svc.update_settings({"operator_name": "Acme <Parking>", "operator_contact": "privacy@acme.test",
                         "operator_website": "https://acme.test", "jurisdiction": "US-CA", "retention_days": 21,
                         "purposes": ["Parking enforcement", "Access control"],
                         "sharing_statement": "We share with Lot Patrol Inc. to issue notices.",
                         "webhook_url": "https://hooks.example.com/token", "webhook_events": "alerts"})
    r = TestClient(svc.test_app, base_url=LOCAL).get("/privacy")
    assert r.status_code == 200 and "<script" not in r.text
    assert "Acme &lt;Parking&gt;" in r.text and "<Parking>" not in r.text          # escaped
    t = text(r.text)
    for words in ("Parking enforcement", "Access control",                     # purposes
                  "Viewers", "Operators", "Administrators",                    # who may access
                  "compare every read with the photo",                         # training
                  "access log",                                                # monitoring
                  "Lot Patrol Inc.", "not sell", "webhook",                    # sharing
                  "unverified until a person",                                 # accuracy
                  "own account", "FileVault",                                  # security
                  "after 21 days", "legal hold",                               # retention, holds
                  "privacy@acme.test",                                         # requests
                  "California"):
        assert words in t, words
    assert "hooks.example.com" not in t and "token" not in t
    assert re.search(r"\d{4}-\d{2}-\d{2}", t)                                  # dated
    assert "@media print" in r.text and "prefers-color-scheme:dark" in r.text


def test_privacy_keeps_the_host_guard(svc):
    make_user(svc, "boss")
    assert TestClient(svc.test_app, base_url="http://evil.example").get("/privacy").status_code in (400, 403, 421)


def test_signage_is_for_admins_and_follows_the_jurisdiction(svc):
    svc.update_settings({"operator_name": "Acme", "operator_contact": "555-0100", "jurisdiction": "CA-QC",
                         "retention_days": 30})
    assert signed_in(svc.test_app, "operator", base_url=LOCAL).get("/signage").status_code == 403
    admin = signed_in(svc.test_app, base_url=LOCAL)
    svc.update_settings({"operator_website": "https://acme.example/privacy"})
    t = text(admin.get("/signage").text)
    assert "Reconnaissance automatique" in t and "Automated licence plate recognition" in t
    assert t.index("Reconnaissance") < t.index("Automated licence")              # French first in Quebec
    assert "application des règles de stationnement" in t and "30 jours" in t and "Acme" in t
    svc.update_settings({"jurisdiction": "CA-ON"})
    t = text(admin.get("/signage").text)
    assert t.index("Automated licence") < t.index("Reconnaissance")
    svc.update_settings({"jurisdiction": "US-CA"})
    t = text(admin.get("/signage").text)
    assert "License plate recognition in use" in t and "Reconnaissance" not in t
    assert "https://acme.example/privacy" in t and "localhost" not in t
    svc.update_settings({"jurisdiction": "UK"})
    assert "ANPR" in text(admin.get("/signage").text)
    svc.update_settings({"jurisdiction": ""})
    t = text(admin.get("/signage").text)
    assert "ANPR" in t and "Reconnaissance" in t and "License plate" in t
    assert TestClient(svc.test_app, base_url=LOCAL).get("/signage", follow_redirects=False).status_code in (303, 401)


def test_signage_needs_a_public_policy_website(svc):
    svc.update_settings({"operator_name": "Acme", "operator_contact": "555-0100", "jurisdiction": "US-CA"})
    admin = signed_in(svc.test_app, base_url=LOCAL)
    r = admin.get("/signage")
    t = text(r.text)
    assert r.status_code == 200 and "public website" in t and "only opens on this Mac" in t
    assert "License plate recognition in use" not in t and "localhost" not in t and "http://" not in t


def test_privacy_describes_deletion_accurately(svc):
    svc.update_settings({"operator_name": "Acme", "operator_contact": "555-0100", "jurisdiction": "US-CT"})
    t = text(TestClient(svc.test_app, base_url=LOCAL).get("/privacy").text)
    assert "Deleted information is overwritten" not in t                  # photos are unlinked, not overwritten
    assert "database records are overwritten" in t and "photo files are deleted from the disk" in t
    assert svc.store._q("PRAGMA secure_delete")[0][0] == 1                # what makes the first half true


def test_sign_wording_with_no_retention_period_is_grammatical():
    from platescan.policy import signs_html
    for code in ("CA-ON", "CA-QC", "GB", "DE", ""):
        t = signs_html({"jurisdiction": code, "retention_days": 0, "purposes": ["Security"]}, "https://x/privacy")
        assert "Information is kept until they" not in t and "Data is kept until they" not in t, code
    t = signs_html({"jurisdiction": "", "retention_days": 0}, "u")
    assert "Information is kept until it is deleted" in t and "Data is kept until it is deleted" in t
    assert "Records are kept until they are deleted" in t
    assert "Records are kept for 30 days" in signs_html({"jurisdiction": "", "retention_days": 30}, "u")

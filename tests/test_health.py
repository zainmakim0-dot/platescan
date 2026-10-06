"""Camera offline / back online notifications and the webhook heartbeat (clock injected)."""
import json

import pytest

from platescan.health import CameraHealth
from platescan.services import validate_settings

from .test_alerts import setup


class Cams:
    def __init__(self):
        self.cams = {1: {"id": 1, "name": "Gate", "enabled": True, "running": True, "connected": True,
                         "error": None, "source": "rtsp://u:pw@gate"}}

    def states(self):
        return [dict(c) for c in self.cams.values()]


def outbox(st):
    return [json.loads(r[0]) for r in st._q("SELECT body FROM outbox ORDER BY id")]


def test_one_offline_per_outage_and_back_online(tmp_path):
    st, alerts, n, pub = setup(tmp_path, webhook_url="https://hooks.example.com/t")
    cams = Cams()
    h = CameraHealth(cams, alerts, alerts.settings, clock=lambda: 0.0)
    h.check(0.0)
    cams.cams[1].update(connected=False, error="no frames")
    h.check(10.0)
    h.check(100.0)
    assert n.sent == []                                         # failing, but not for 2 minutes yet
    h.check(130.0)
    h.check(200.0)
    h.check(500.0)
    assert [t for t, _, _ in n.sent] == ["Camera offline: Gate"]  # once per outage
    assert pub[-1][0] == "camera.offline" and pub[-1][1]["camera"]["name"] == "Gate"
    hook = outbox(st)[-1]
    assert hook["type"] == "camera_offline" and hook["since"] == 10.0 and "pw" not in json.dumps(hook)
    cams.cams[1].update(connected=True, error=None)
    h.check(510.0)
    assert [t for t, _, _ in n.sent][-1] == "Camera back online: Gate" and pub[-1][0] == "camera.online"
    assert outbox(st)[-1]["type"] == "camera_online"
    # a brief blip later is not an outage
    cams.cams[1].update(connected=False)
    h.check(600.0)
    cams.cams[1].update(connected=True)
    h.check(650.0)
    h.check(800.0)
    assert len(n.sent) == 2


def test_a_camera_turned_off_is_not_offline(tmp_path):
    st, alerts, n, pub = setup(tmp_path)
    cams = Cams()
    h = CameraHealth(cams, alerts, alerts.settings)
    cams.cams[1].update(connected=False, running=False)
    h.check(0.0)
    h.check(1000.0)
    assert n.sent == []


def test_heartbeat(tmp_path):
    st, alerts, n, pub = setup(tmp_path, webhook_url="https://hooks.example.com/t", heartbeat_minutes=5,
                               operator_name="Acme Lot")
    h = CameraHealth(Cams(), alerts, alerts.settings)
    h.check(0.0)
    h.check(60.0)
    h.check(299.0)
    h.check(300.0)
    beats = [b for b in outbox(st) if b.get("type") == "heartbeat"]
    assert len(beats) == 2 and beats[0]["site"] == "Acme Lot" and beats[0]["cameras"][0]["name"] == "Gate"
    assert "source" not in beats[0]["cameras"][0] and n.sent == []      # webhook only


def test_heartbeat_off_without_minutes_or_webhook(tmp_path):
    st, alerts, n, pub = setup(tmp_path, webhook_url="https://hooks.example.com/t")
    assert CameraHealth(Cams(), alerts, alerts.settings).heartbeat(0.0) is False
    (tmp_path / "b").mkdir()
    st2, alerts2, *_ = setup(tmp_path / "b", heartbeat_minutes=5)       # no webhook
    assert CameraHealth(Cams(), alerts2, alerts2.settings).heartbeat(0.0) is False


def test_heartbeat_setting_is_validated():
    assert validate_settings({"heartbeat_minutes": 15})["heartbeat_minutes"] == 15
    for bad in (-1, 1441, 2.5, "5", True):
        with pytest.raises(ValueError, match="heartbeat"):
            validate_settings({"heartbeat_minutes": bad})

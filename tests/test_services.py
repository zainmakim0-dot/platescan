import gc

import pytest

from platescan.engine import PlateRead, PlateReader
from platescan.services import Paths, Services, default_services, validate_settings


class R:
    def read(self, image, tiled=False, robust=False, video=False):
        return [PlateRead("AXJL595", 0.95, (1, 1, 50, 20), (0.95,) * 7)]


def svc(tmp_path, plates=True):
    if plates:
        (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    return Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                    start_threads=False)


def test_wiring_and_registry_reload(tmp_path):
    s = svc(tmp_path)
    assert s.registry is not None and s.photo.registry is s.registry
    assert s.store.path == tmp_path / "platescan.db"
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n1,ZZZZ-999,CODE1\n")
    s.reload_registry()
    assert s.photo.registry.lookup("ZZZZ999").special_code == "CODE1"
    assert s.make_frame_recognizer().registry is s.registry


def test_no_plate_list_means_no_registry(tmp_path):
    s = svc(tmp_path, plates=False)
    assert s.registry is None and s.photo.registry is None


def test_settings_cache_and_validation(tmp_path):
    s = svc(tmp_path)
    assert s.settings()["retention_days"] == 30
    assert s.update_settings({"retention_days": 7})["retention_days"] == 7
    assert s.settings()["retention_days"] == 7
    for bad in ({"home_regions": ["XX-YY"]}, {"min_confidence": 2}, {"webhook_url": "ftp://x"},
                {"retention_days": -1}, {"revisit_gap_s": 1}):
        with pytest.raises(ValueError):
            s.update_settings(bad)


def test_janitor_prunes_by_retention(tmp_path):
    s = svc(tmp_path)
    s.store.add_event(plate="OLD1234", display="OLD1234", source="photo", first_seen=1000.0)
    s.store.add_event(plate="NEW1234", display="NEW1234", source="photo", first_seen=10 * 86400.0)
    s.update_settings({"retention_days": 5})
    assert s.janitor_once(now=11 * 86400.0) == 1
    s.update_settings({"retention_days": 0})
    assert s.janitor_once(now=1e12) == 0


def test_default_services_does_not_load_models_eagerly(tmp_path):
    s = default_services(Paths(tmp_path))
    try:
        assert isinstance(s.photo.reader, PlateReader)
        assert s.photo.reader._alpr is None
    finally:
        s.stop()


# -- fix round 1 -------------------------------------------------------------------------

BAD_TYPE_PATCHES = [
    {"min_confidence": None},
    {"min_confidence": "0.5"},
    {"min_confidence": [0.5]},
    {"min_confidence": {"x": 1}},
    {"min_confidence": True},
    {"retention_days": None},
    {"retention_days": "30"},
    {"retention_days": 5.5},
    {"retention_days": [30]},
    {"retention_days": True},
    {"revisit_gap_s": None},
    {"revisit_gap_s": "600"},
    {"revisit_gap_s": 600.5},
    {"revisit_gap_s": {}},
    {"webhook_url": None},
    {"webhook_url": 123},
    {"webhook_url": ["http://x"]},
    {"home_regions": "CA-ON"},
    {"home_regions": [1, 2]},
    {"home_regions": None},
    {"save_images": 1},
    {"vehicle_attrs": "yes"},
    {"notify_macos": None},
    {"notify_sound": 0},
    {"notify_browser": "true"},
    {"alert_unlisted": 1},
    {"access_code": 123},
    {"purposes": "Parking"},
    {"purposes": [1]},
    {"purposes": []},
    {"require_purpose": "yes"},
    {"audit_retention_days": 364},
    {"audit_retention_days": 3651},
    {"audit_retention_days": "730"},
]


@pytest.mark.parametrize("bad", BAD_TYPE_PATCHES)
def test_validate_settings_rejects_bad_types_with_value_error(bad):
    # Wrong-typed input (None, dict, list, bool-for-number, ...) must raise ValueError, not
    # TypeError or AttributeError, so callers can catch one exception for any bad patch.
    with pytest.raises(ValueError):
        validate_settings(bad)


def test_validate_settings_still_accepts_good_values():
    patch = validate_settings({"retention_days": 5.0, "min_confidence": 0.5, "revisit_gap_s": 30,
                               "home_regions": ["CA-ON"], "webhook_url": "", "save_images": True})
    assert patch["retention_days"] == 5.0


def test_settings_returns_a_copy_not_the_live_cache(tmp_path):
    s = svc(tmp_path)
    d = s.settings()
    d["retention_days"] = 999
    d["injected"] = "hack"
    again = s.settings()
    assert again["retention_days"] == 30
    assert "injected" not in again


def test_frame_recognizers_do_not_leak(tmp_path):
    s = svc(tmp_path)
    assert len(s._recognizers) == 1  # just s.photo
    for _ in range(5):
        s.make_frame_recognizer()  # return value dropped: nothing else should keep it alive
    gc.collect()
    assert len(s._recognizers) == 1


def test_start_stop_idempotent(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                start_threads=True)
    s.start()
    s.start()  # must not spawn a second set of loop threads
    assert len(s._threads) == 3  # janitor, live sessions, camera health
    s.stop()
    s.stop()  # must not raise


def test_second_services_instance_does_not_fail_a_running_video_job(tmp_path):
    # Regression: VideoJobs used to recover stale "queued"/"running" jobs from its __init__, but
    # every Services() builds a VideoJobs -- including a one-shot CLI command (start_threads=
    # False, .start() never called). Opening a second Services on the same data dir (e.g. running
    # `platescan search ...` while the web server has a video job actively running) must not
    # touch that job at all; only Services.start() (the server path) recovers stale jobs.
    s1 = svc(tmp_path)
    jid = s1.store.add_job("clip.mp4")
    s1.store.update_job(jid, status="running", progress=0.4)
    s2 = svc(tmp_path)  # a second, independent Services over the same data dir
    assert s2.store.get_job(jid)["status"] == "running"
    assert s1.store.get_job(jid)["status"] == "running"


def test_validation_messages_name_settings_as_people_see_them():
    with pytest.raises(ValueError, match=r"^Visit gap must be between 10 seconds and 24 hours\.$"):
        validate_settings({"revisit_gap_s": 5})
    with pytest.raises(ValueError, match=r"^There is no access code any more"):
        validate_settings({"access_code": "ABCD2345"})                      # retired with schema v3
    with pytest.raises(ValueError, match=r"^Keep the audit log for a whole number of days, from 365 to 3650\.$"):
        validate_settings({"audit_retention_days": 30})
    with pytest.raises(ValueError, match=r"^Save photos with each read must be on or off\.$"):
        validate_settings({"save_images": "yes"})
    for bad in BAD_TYPE_PATCHES:
        with pytest.raises(ValueError) as e:
            validate_settings(bad)
        assert next(iter(bad)) not in str(e.value), str(e.value)


class WarmSpy:
    """A vehicle model that records being asked to load in the background."""
    ready = False

    def __init__(self):
        self.warmed = 0

    def warm(self):
        self.warmed += 1


@pytest.mark.parametrize("attrs_on", [True, False])
def test_start_warms_the_vehicle_model_only_when_attributes_are_on(tmp_path, attrs_on):
    spy = WarmSpy()
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=spy, notifiers=[],
                 start_threads=True)
    s.update_settings({"vehicle_attrs": attrs_on})
    s.start()
    s.stop()
    assert spy.warmed == (1 if attrs_on else 0)

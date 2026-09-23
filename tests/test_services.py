import pytest

from platescan.engine import PlateRead, PlateReader
from platescan.services import Paths, Services, default_services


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

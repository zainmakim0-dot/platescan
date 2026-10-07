"""History exports stream every matching row, a page at a time (spec §6)."""
import csv
import io
import json

import pytest

from platescan.server import create_app
from platescan.services import Paths, Services
from platescan.store import Store

from .conftest import signed_in
from .test_api import LOCAL, R


@pytest.fixture
def svc(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    yield s
    s.stop()


def test_exports_stream_every_row_in_pages(svc, tmp_path, monkeypatch):
    monkeypatch.setattr(Store, "EXPORT_PAGE", 7)
    pages = []
    real_q = svc.store._q
    monkeypatch.setattr(svc.store, "_q", lambda sql, args=(), con=None: pages.append(sql) or real_q(sql, args, con))
    # 40 reads, some sharing a first_seen (the page boundary must neither repeat nor skip one)
    for i in range(40):
        svc.store.add_event(plate=f"AB{i:03d}", display=f"AB-{i:03d}", source="photo", first_seen=1000.0 + i // 3)
    svc.store.add_event(plate="ZZ999", display="ZZ-999", source="camera", first_seen=5000.0)
    admin = signed_in(create_app(svc, static_dir=tmp_path / "nostatic"), base_url=LOCAL)
    r = admin.get("/api/events.csv", params={"reason": "Audit 7", "source": "photo"})
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert r.status_code == 200 and len(rows) == 40 and len({x["plate"] for x in rows}) == 40
    assert [x["plate"] for x in rows] == sorted((x["plate"] for x in rows), reverse=True)  # newest first
    assert sum("LIMIT" in sql for sql in pages) >= 6  # read in pages of 7, not at once
    lines = admin.get("/api/events.jsonl", params={"reason": "Audit 7"}).text.splitlines()
    assert len(lines) == 41 and json.loads(lines[0])["plate"] == "ZZ999"
    exports = svc.store.audit_rows(limit=10, action="export")[0]
    details = [a["detail"] if isinstance(a["detail"], dict) else json.loads(a["detail"]) for a in exports]
    assert sorted(d["rows"] for d in details) == [40, 41] and all(d["reason"] == "Audit 7" for d in details)

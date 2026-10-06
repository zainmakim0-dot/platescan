"""Two processes (the CLI and the server) appending to one audit log never collide or fork it."""
import threading

from platescan.audit import AuditLog
from platescan.store import Store


def test_two_stores_on_one_file_write_one_unbroken_chain(tmp_path):
    path = tmp_path / "p.db"
    stores = [Store(path), Store(path)]   # two connections, like two processes
    logs = [AuditLog(s) for s in stores]
    errors, per = [], 60
    start = threading.Barrier(4)

    def writer(log, name):
        start.wait()
        try:
            for i in range(per):
                log.write("search", name, query=f"q{i}")
        except Exception as e:  # an IntegrityError or "database is locked" is the bug
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(logs[i % 2], f"user{i}")) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert stores[0].audit_rows(limit=1)[1] == 4 * per
    for log in logs:
        assert log.verify() == {"ok": True, "checked": 4 * per, "broken_at": None}
    for s in stores:
        s.close()


def test_audit_csv_streams_every_row_with_no_cap(tmp_path, monkeypatch):
    import csv
    import io

    from platescan.server import create_app
    from platescan.services import Paths, Services
    from tests.conftest import signed_in
    from tests.test_api import LOCAL, R

    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    try:
        app = create_app(s, static_dir=tmp_path / "nostatic")
        admin = signed_in(app, base_url=LOCAL)
        for i in range(2345):
            s.audit.write("search", "kim", query=f"Q{i}")
        def no_bulk(*a, **kw):
            raise AssertionError("the export must page, not load the log at once")
        monkeypatch.setattr(s.store, "audit_rows", no_bulk)
        r = admin.get("/api/audit.csv", params={"reason": "Annual review", "action": "search"})
        rows = list(csv.DictReader(io.StringIO(r.text)))
        assert r.status_code == 200 and len(rows) == 2345
        assert rows[0]["query"] == "Q2344" and rows[-1]["query"] == "Q0"            # newest first
        assert len({x["id"] for x in rows}) == 2345
        everything = list(csv.DictReader(io.StringIO(admin.get("/api/audit.csv", params={"reason": "x2"}).text)))
        assert sum(x["action"] == "search" for x in everything) == 2345
        assert any(x["action"] == "audit_export" for x in everything)               # the first export's row
    finally:
        s.stop()

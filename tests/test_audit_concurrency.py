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

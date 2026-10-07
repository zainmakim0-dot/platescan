import json
import sys
from pathlib import Path
import time

import cv2
import pytest
import numpy as np

from platescan import cli
from platescan.engine import PlateRead
from platescan.services import Paths, Services


class R:
    def read(self, image, tiled=False, robust=False, video=False):
        return [PlateRead("AXJL595", 0.95, (10, 10, 90, 34), (0.95,) * 7)]


def svc(tmp_path):
    (tmp_path / "plates.csv").write_text("id,plate,special_code\n00440,AXJL-595,84CRO\n")
    return Services(Paths(tmp_path / "d" if False else tmp_path), photo_reader=R(), frame_reader_factory=R,
                    vehicles=None, notifiers=[], start_threads=False)


def photo(path):
    cv2.imwrite(str(path), np.full((240, 320, 3), 90, np.uint8))
    return path


def test_scan_plain_json_save_and_default_subcommand(tmp_path, capsys):
    s = svc(tmp_path)
    p = photo(tmp_path / "a.jpg")
    assert cli.main([str(p)], services=s) == 0
    out = capsys.readouterr().out
    assert "AXJL-595" in out and "95% sure" in out and "84CRO" in out
    assert cli.main(["scan", "--json", "--save", str(p)], services=s) == 0
    line = json.loads(capsys.readouterr().out.strip().splitlines()[0])
    assert line["file"].endswith("a.jpg") and line["plates"][0]["plate"] == "AXJL595"
    assert s.store.search()[1] == 1


def test_scan_folder_and_unreadable(tmp_path, capsys):
    s = svc(tmp_path)
    (tmp_path / "pics").mkdir()
    photo(tmp_path / "pics" / "x.png")
    (tmp_path / "pics" / "bad.jpg").write_bytes(b"nope")
    assert cli.main(["scan", "--csv", str(tmp_path / "pics")], services=s) == 1
    out = capsys.readouterr()
    assert out.out.splitlines()[0].startswith("file,plate,display") and "x.png" in out.out
    assert "bad.jpg" in out.err


def test_search_and_export(tmp_path, capsys):
    s = svc(tmp_path)
    cli.main(["scan", "--save", str(photo(tmp_path / "a.jpg"))], services=s)
    capsys.readouterr()
    assert cli.main(["search", "AXJL*", "--since", "all", "--reason", "test"], services=s) == 0
    assert "AXJL-595" in capsys.readouterr().out
    assert cli.main(["export", "--format", "jsonl", "--reason", "test"], services=s) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[0])["plate"] == "AXJL595"


# -- Fix round 1 (review findings) -------------------------------------------------------


class LowConf:
    """Confident enough to confirm at the Watcher's own default threshold (0.6) -- the point
    is a stronger --min-confidence (0.9) must still block it, not just Watcher's default."""
    def read(self, image, tiled=False, robust=False, video=False):
        return [PlateRead("ZZZ111", 0.75, (10, 10, 90, 34), (0.75,) * 6)]


def clip(path, n=40, fps=20, value=90):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 240))
    for _ in range(n):
        vw.write(np.full((240, 320, 3), value, np.uint8))
    vw.release()


def test_scan_video_without_save_sends_no_webhook(tmp_path, monkeypatch):
    # Finding 1 (critical): a dry-run (no --save) video scan must never fire a real
    # notification channel, no matter what the shared settings say.
    sent = []
    monkeypatch.setattr("platescan.alerts.WebhookNotifier.send", lambda self, *a, **k: sent.append("send"))
    monkeypatch.setattr("platescan.alerts.WebhookNotifier.send_sync",
                        lambda self, *a, **k: (sent.append("send_sync"), (True, "ok"))[1])
    s = svc(tmp_path)
    s.update_settings({"webhook_url": "https://example.invalid/hook", "webhook_events": "all"})
    p = tmp_path / "clip.mp4"
    clip(p)
    assert cli.main(["scan", str(p)], services=s) == 0
    assert sent == []


def test_scan_video_min_confidence_blocks_save(tmp_path, capsys):
    # Finding 2: --min-confidence must stop a weak read from ever being confirmed/saved for
    # a video, not just filter it out of the printed output after the fact.
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=LowConf,
                vehicles=None, notifiers=[], start_threads=False)
    p = tmp_path / "clip.mp4"
    clip(p)
    assert cli.main(["scan", "--save", "--min-confidence", "0.9", str(p)], services=s) == 0
    assert "no plate found" in capsys.readouterr().out
    assert s.store.search()[1] == 0


def test_scan_help_text_save_flag_is_accurate(capsys):
    # Finding 3: --save's help text used to claim videos are "always saved", which is wrong
    # now that a video scan respects --save exactly like a photo scan does.
    assert cli.main(["scan", "--help"]) == 0
    out = capsys.readouterr().out
    assert "save results (photos and videos) to history" in out
    assert "always saved" not in out


def test_export_missing_directory_reports_error(tmp_path, capsys):
    # Finding 4: -o into a directory that doesn't exist must not raise; it's a clean error.
    s = svc(tmp_path)
    bad = tmp_path / "nope" / "out.csv"
    assert cli.main(["export", "-o", str(bad), "--reason", "test"], services=s) == 1
    assert "nope" in capsys.readouterr().err


def test_search_unknown_camera_is_a_usage_error(tmp_path, capsys):
    s = svc(tmp_path)
    assert cli.main(["search", "AXJL*", "--camera", "Nope", "--reason", "test"], services=s) == 2
    err = capsys.readouterr().err
    assert "Nope" in err and "known cameras" in err


def test_scan_empty_folder_reports_error(tmp_path, capsys):
    s = svc(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli.main(["scan", str(empty)], services=s) == 1
    assert "no images or videos found" in capsys.readouterr().err


# -- final review ---------------------------------------------------------------------------

def test_export_csv_neutralises_formulas_like_the_web_export(tmp_path, capsys):
    import csv
    import io

    s = svc(tmp_path)
    for note in ("=1+2", "@SUM(A1)", "-2+3", "plain"):
        eid = s.store.add_event(plate="AXJL595", display="AXJL-595", source="photo", first_seen=time.time())
        s.store.update_event(eid, note=note)
    assert cli.main(["export", "--since", "all", "--reason", "test"], services=s) == 0
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert sorted(r["note"] for r in rows) == sorted(["'=1+2", "'@SUM(A1)", "'-2+3", "plain"])
    assert rows[0]["plate"] == "AXJL595" and rows[0]["camera_id"] == ""       # None is blank, as before


def test_heic_is_not_offered_as_a_photo_type(tmp_path, capsys):
    """OpenCV can't decode HEIC: a folder of them is "nothing to scan", not a failed read each."""
    s = svc(tmp_path)
    assert ".heic" not in cli.IMAGE_EXTS
    (tmp_path / "phone").mkdir()
    (tmp_path / "phone" / "IMG_0001.HEIC").write_bytes(b"\x00\x00\x00\x18ftypheic")
    assert cli.main(["scan", str(tmp_path / "phone")], services=s) == 1
    assert "no images or videos found" in capsys.readouterr().err


def test_plate_status_never_mentions_simulated_records():
    from platescan.registry import Match, MockRegistry, Record
    made_up = MockRegistry().lookup("ABC1234")                    # no id, no special code
    listed = Record("AXJL-595", "clear", "", "", "", 0, "", "On file.", special_code="84CRO", record_id="00440")
    assert cli._status_from_match(Match(made_up, "exact", "ABC1234", 0)) == "on list"
    assert cli._status_from_match(Match(listed, "exact", "AXJL595", 0)) == "id 00440  special code 84CRO"
    assert cli._status_from_match(None) == "not on list"


# -- ship readiness: accounts and the audit log -----------------------------------------------

def test_search_and_export_need_a_reason_and_are_audited(tmp_path, capsys, monkeypatch):
    import getpass
    monkeypatch.setattr(getpass, "getuser", lambda: "kim")
    s = svc(tmp_path)
    assert cli.main(["search", "AXJL*"], services=s) == 2
    assert cli.main(["export"], services=s) == 2
    assert "--reason" in capsys.readouterr().err
    assert cli.main(["search", "AXJL*", "--since", "all", "--reason", "Case 7"], services=s) == 0
    assert cli.main(["export", "--format", "jsonl", "--reason", "Annual report"], services=s) == 0
    rows = list(reversed(s.store.audit_rows()[0]))
    assert [(r["action"], r["username"], r["role"], r["purpose"]) for r in rows] == [
        ("search", "cli:kim", "cli", "Case 7"), ("export", "cli:kim", "cli", "Annual report")]
    assert rows[0]["query"] == "AXJL*" and json.loads(rows[1]["detail"])["reason"] == "Annual report"
    assert s.audit.verify()["ok"]


def test_users_commands(tmp_path, capsys, monkeypatch):
    import io
    import getpass
    monkeypatch.setattr(getpass, "getuser", lambda: "kim")
    s = svc(tmp_path)
    assert cli.main(["users", "list"], services=s) == 0
    assert "No users yet" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO("a very long password\n"))
    assert cli.main(["users", "add", "boss", "--role", "admin", "--password-stdin"], services=s) == 0
    assert s.accounts.authenticate("boss", "a very long password")["role"] == "admin"
    answers = iter(["another long password", "another long password"])
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "sam"], services=s) == 0                     # viewer by default
    assert s.store.get_user(username="sam")["role"] == "viewer"
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert cli.main(["users", "add", "kim", "--password-stdin"], services=s) == 1
    assert "12 characters" in capsys.readouterr().err
    assert cli.main(["users", "set-role", "sam", "operator"], services=s) == 0
    assert cli.main(["users", "set-role", "boss", "viewer"], services=s) == 1     # the last administrator
    assert "at least one active administrator" in capsys.readouterr().err
    token = s.accounts.start_session(s.store.get_user(username="sam"))
    monkeypatch.setattr("sys.stdin", io.StringIO("a brand new password\n"))
    assert cli.main(["users", "reset-password", "sam", "--password-stdin"], services=s) == 0
    assert s.accounts.session_user(token) is None                                 # signed out
    assert s.accounts.authenticate("sam", "a brand new password")
    assert cli.main(["users", "disable", "sam"], services=s) == 0
    assert s.accounts.authenticate("sam", "a brand new password") is None
    assert cli.main(["users", "enable", "sam"], services=s) == 0
    assert cli.main(["users", "disable", "nobody"], services=s) == 1
    capsys.readouterr()
    assert cli.main(["users", "list"], services=s) == 0
    out = capsys.readouterr().out
    assert "boss  admin  active" in out and "sam  operator  active" in out
    acts = [(r["action"], r["username"]) for r in reversed(s.store.audit_rows()[0])]
    assert acts[0] == ("user_add", "cli:kim") and len(acts) == 6 and s.audit.verify()["ok"]


def test_users_without_services_opens_only_the_database(tmp_path, monkeypatch, capsys):
    import platescan.services as services_mod
    monkeypatch.setenv("PLATESCAN_DATA", str(tmp_path))
    monkeypatch.setattr(services_mod, "default_services", lambda *a, **k: (_ for _ in ()).throw(AssertionError("models")))
    assert cli.main(["users", "list"]) == 0
    assert (tmp_path / "platescan.db").exists()


def test_data_folder_flag_env_and_default(tmp_path, monkeypatch):
    from platescan import services as services_mod
    from platescan.services import data_dir, default_data_dir
    monkeypatch.delenv("PLATESCAN_DATA", raising=False)
    checkout = Path(services_mod.__file__).resolve().parent.parent
    assert default_data_dir() == checkout / "data"                     # tests run from the checkout
    assert data_dir() == (checkout / "data").resolve()
    monkeypatch.setenv("PLATESCAN_DATA", str(tmp_path / "env"))
    assert Paths().root == data_dir() == tmp_path / "env"
    assert data_dir(tmp_path / "flag") == tmp_path / "flag"           # --data wins over the variable
    assert data_dir("~/x", environ={}) == Path("~/x").expanduser().resolve()


def test_default_outside_a_checkout_is_application_support(tmp_path, monkeypatch):
    from platescan import services as services_mod
    pkg = tmp_path / "site-packages" / "platescan"
    pkg.mkdir(parents=True)
    monkeypatch.setattr(services_mod, "__file__", str(pkg / "services.py"))
    assert services_mod.default_data_dir() == Path.home() / "Library" / "Application Support" / "platescan"


@pytest.mark.parametrize("argv", [["--data", "{d}", "users", "list"], ["--data={d}", "users", "list"]])
def test_cli_data_flag(tmp_path, monkeypatch, capsys, argv):
    import platescan.services as services_mod
    monkeypatch.setenv("PLATESCAN_DATA", str(tmp_path / "not-this"))
    monkeypatch.setattr(services_mod, "default_services", lambda *a, **k: (_ for _ in ()).throw(AssertionError("models")))
    assert cli.main([a.format(d=tmp_path / "chosen") for a in argv]) == 0
    assert (tmp_path / "chosen" / "platescan.db").exists() and not (tmp_path / "not-this").exists()


def test_cli_web_passes_data_through(monkeypatch, tmp_path):
    from platescan import server
    seen = {}
    monkeypatch.setattr(server, "main", lambda: seen.update(argv=list(sys.argv)))
    cli.main(["--data", str(tmp_path), "web", "--port", "9"])
    assert seen["argv"] == ["platescan-web", "--data", str(tmp_path), "--port", "9"]


def test_cli_reasons_patterns_limits_and_confidence_are_checked(tmp_path, capsys):
    s = svc(tmp_path)
    for argv in (["search", "AXJL*", "--reason", "   "], ["export", "--reason", ""],
                 ["search", "AXJL*", "--reason", "x" * 201], ["search", "AXJL*", "--reason", "r", "--limit", "-1"],
                 ["search", "AXJL*", "--reason", "r", "--limit", "0"],
                 ["scan", str(photo(tmp_path / "a.jpg")), "--min-confidence", "nan"],
                 ["scan", str(tmp_path / "a.jpg"), "--min-confidence", "5"], ["scan", ""], ["search", "%", "--reason", "r"]):
        assert cli.main(argv, services=s) == 2, argv
    assert "Search with letters and digits." in capsys.readouterr().err
    assert s.store.audit_rows()[0] == []                      # nothing refused was audited


def test_cli_version_and_bad_data_flags_are_not_scans(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli._build_parser().parse_args(["--version"])
    assert e.value.code == 0
    assert cli.main(["--version"]) == 0 and "platescan 0." in capsys.readouterr().out
    assert cli.main(["--data"]) == 2 and "--data needs a folder" in capsys.readouterr().err
    (tmp_path / "file.txt").write_text("x")
    assert cli.main(["--data", str(tmp_path / "file.txt"), "search", "A", "--reason", "r"]) == 2
    assert "not a folder" in capsys.readouterr().err


def test_cli_export_pages_every_row_counts_them_and_skips_the_audit_when_it_cannot_write(tmp_path, capsys, monkeypatch):
    s = svc(tmp_path)
    t = time.time()
    for i in range(25):
        s.store.add_event(plate=f"AB{i:03d}C", display="x", source="photo", first_seen=t - i, chars=[])
    monkeypatch.setattr(s.store, "EXPORT_PAGE", 10)
    monkeypatch.setattr(s.store, "search", lambda *a, **k: (_ for _ in ()).throw(AssertionError("search")))
    assert cli.main(["export", "--reason", "Annual report", "-o", str(tmp_path / "nope" / "x.csv")], services=s) == 1
    assert s.store.audit_rows()[0] == []
    assert cli.main(["export", "--reason", "Annual report", "--since", "all"], services=s) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 26
    [row] = s.store.audit_rows()[0]
    assert json.loads(row["detail"])["rows"] == 25


def test_cli_export_into_a_closed_pipe_is_quiet(tmp_path, monkeypatch):
    s = svc(tmp_path)
    s.store.add_event(plate="AB123C", display="x", source="photo", first_seen=time.time(), chars=[])

    class Closed:
        def write(self, *_):
            raise BrokenPipeError
        def flush(self):
            raise BrokenPipeError
        def fileno(self):
            raise ValueError
    monkeypatch.setattr(sys, "stdout", Closed())
    assert cli.main(["export", "--reason", "r", "--since", "all"], services=s) == 0


def test_cli_scan_save_refuses_while_private_readers_are_banned(tmp_path, capsys):
    from platescan.compliance import JURISDICTIONS, is_blocked
    s = svc(tmp_path)
    banned = next(j for j, r in JURISDICTIONS.items() if r["status"] == "blocked")
    s.update_settings({"jurisdiction": banned})
    assert is_blocked(s.settings())
    assert cli.main(["scan", "--save", str(photo(tmp_path / "a.jpg"))], services=s) == 1
    assert "can't be kept" in capsys.readouterr().err and s.store.search()[1] == 0
    assert cli.main(["scan", str(tmp_path / "a.jpg")], services=s) == 0       # a plain scan is still allowed

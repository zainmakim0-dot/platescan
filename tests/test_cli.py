import json

import cv2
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
    assert cli.main(["search", "AXJL*", "--since", "all"], services=s) == 0
    assert "AXJL-595" in capsys.readouterr().out
    assert cli.main(["export", "--format", "jsonl"], services=s) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[0])["plate"] == "AXJL595"

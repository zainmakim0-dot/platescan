"""Measure plate accuracy and speed across degradations.

usage: uv run python scripts/bench_robust.py [--robust] [--save]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent))
from degrade import DEGRADATIONS, reseed  # noqa: E402

from platescan.engine import PlateReader  # noqa: E402
from platescan.normalize import clean_plate  # noqa: E402
from platescan.registry import CsvRegistry  # noqa: E402

TRUTH = {
    "samples/ten_cars.jpg": {"RCKW386", "LVJY164", "DSMM012", "LXZV892", "LLHW824",
                              "RHNP855", "BEPC330", "MXHR133", "RJRH958", "AXJL555"},
    "samples/car1.png": {"5AU5341"},
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--robust", action="store_true", help="use the robust ladder instead of a plain read")
    ap.add_argument("--tiled", action="store_true")
    ap.add_argument("--save", action="store_true", help="write degraded images to /tmp for eyeballing")
    args = ap.parse_args()
    reader = PlateReader(min_confidence=0.0)
    reader.load()
    reg = CsvRegistry("data/plates.csv")
    total_ok = total_snap = total_n = 0
    print(f"{'degradation':18} {'raw':>7} {'+list':>7} {'ms':>7}  misses after list")
    for name, fn in DEGRADATIONS.items():
        ok = snap = n = 0
        ms = 0.0
        misses = []
        for path, truth in TRUTH.items():
            reseed()
            img = fn(cv2.imread(path))
            if args.save:
                out = Path("/private/tmp/claude-504/-Users-zain/0bf63f22-5772-4c92-a777-1d05fb66ca93/scratchpad/degraded"); out.mkdir(exist_ok=True)
                cv2.imwrite(str(out / f"{Path(path).stem}_{name}.jpg"), img)
            kw = {}
            if args.robust:
                kw["robust"] = True
            if args.tiled:
                kw["tiled"] = True
            t0 = time.perf_counter()
            reads = reader.read(img, **kw)
            ms += (time.perf_counter() - t0) * 1000
            got = {clean_plate(r.text) for r in reads}
            snapped = set()
            for r in reads:
                m = reg.match(r.text, r.chars)
                snapped.add(clean_plate(m.record.plate) if m else clean_plate(r.text))
            hit = truth & got
            ok += len(hit); n += len(truth)
            snap += len(truth & snapped)
            misses += sorted(truth - snapped)
        total_ok += ok; total_snap += snap; total_n += n
        print(f"{name:18} {ok:>3}/{n:<3} {snap:>3}/{n:<3} {ms:7.0f}  {' '.join(misses)}")
    print(f"\nTOTAL raw {total_ok}/{total_n} = {100*total_ok/total_n:.0f}%   with list {total_snap}/{total_n} = {100*total_snap/total_n:.0f}%")


if __name__ == "__main__":
    main()

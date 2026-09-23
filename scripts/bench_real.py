"""Accuracy on real photos: the OpenALPR end-to-end benchmark (US + EU).

The images are not in the repo (AGPL, benchmark use only). Fetch them once with:

    git clone --depth 1 --filter=blob:none --sparse https://github.com/openalpr/benchmarks.git data/bench/openalpr
    git -C data/bench/openalpr sparse-checkout set endtoend/us endtoend/eu

usage: uv run python scripts/bench_real.py [--pairs det:ocr ...] [--providers auto|cpu|coreml]
                                           [--mode plain|photo] [--limit N] [--calibration]

A photo counts as correct when any plate read in it equals the labelled plate.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from platescan import engine  # noqa: E402
from platescan.normalize import clean_plate  # noqa: E402

BENCH = ROOT / "data" / "bench" / "openalpr" / "endtoend"


def load_set(name: str, limit: int | None) -> list[tuple[Path, str]]:
    items = []
    for txt in sorted((BENCH / name).glob("*.txt")):
        parts = txt.read_text().split()
        if len(parts) < 6:
            continue
        img = txt.with_name(parts[0])
        if img.exists():
            items.append((img, clean_plate(parts[5])))
    return items[:limit] if limit else items


def run(reader: "engine.PlateReader", items, mode: str) -> tuple[int, float, list[str]]:
    ok = 0
    ms = 0.0
    misses = []
    for img_path, truth in items:
        img = cv2.imread(str(img_path))
        t0 = time.perf_counter()
        reads = reader.read(img, tiled=True, robust=True) if mode == "photo" else reader.read(img)
        ms += (time.perf_counter() - t0) * 1000
        got = [clean_plate(r.text) for r in reads]
        if truth in got:
            ok += 1
        else:
            misses.append(f"{truth}->{got[0] if got else '-'}")
    return ok, ms / max(1, len(items)), misses


def calibration(reader: "engine.PlateReader", items) -> None:
    """How far to trust the OCR's confidence: for each threshold, the share of photos whose
    best plain read reaches it and how often those reads are right. Compare OCR models here
    before reusing PlateReader.CONFIDENT (the robust ladder's "good enough" bar)."""
    rows = []
    for img_path, truth in items:
        reads = reader.read(cv2.imread(str(img_path)))
        if reads:
            rows.append((reads[0].confidence, clean_plate(reads[0].text) == truth))
    for t in (0.80, 0.85, 0.90, 0.95):
        above = [ok for c, ok in rows if c >= t]
        below = [ok for c, ok in rows if c < t]
        print(f"   conf>={t:.2f}: {len(above) / max(1, len(rows)):5.1%} of best reads, "
              f"{sum(above) / max(1, len(above)):5.1%} right; below: {len(below):3} reads, "
              f"{sum(below) / max(1, len(below)):5.1%} right", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", nargs="*", default=[f"{engine.DETECTOR}:{engine.OCR}"])
    ap.add_argument("--providers", default="auto")
    ap.add_argument("--mode", default="plain", choices=["plain", "photo"])
    ap.add_argument("--limit", type=int)
    ap.add_argument("--sets", nargs="*", default=["us", "eu"])
    ap.add_argument("--show-misses", action="store_true")
    ap.add_argument("--calibration", action="store_true", help="also print confidence calibration")
    args = ap.parse_args()
    sets = {s: load_set(s, args.limit) for s in args.sets}
    print(f"mode={args.mode} providers={args.providers}")
    print(f"{'detector':38} {'ocr':24} " + " ".join(f"{s:>14}" for s in sets) + f" {'ms/img':>8}")
    for pair in args.pairs:
        det, ocr = pair.split(":")
        kw = {} if args.providers == "auto" else {"providers": args.providers}
        reader = engine.PlateReader(min_confidence=0.0, detector=det, ocr=ocr, **kw)
        reader.load()
        cols, total_ms, n = [], 0.0, 0
        all_misses = []
        for s, items in sets.items():
            ok, ms, misses = run(reader, items, args.mode)
            cols.append(f"{ok:>4}/{len(items):<4}{ok / max(1, len(items)):5.0%}")
            total_ms += ms * len(items); n += len(items)
            all_misses += [f"{s}:{m}" for m in misses]
        print(f"{det:38} {ocr:24} " + " ".join(f"{c:>14}" for c in cols) + f" {total_ms / max(1, n):8.1f}", flush=True)
        if args.show_misses:
            print("   " + " ".join(all_misses), flush=True)
        if args.calibration:
            calibration(reader, [it for items in sets.values() for it in items])


if __name__ == "__main__":
    main()

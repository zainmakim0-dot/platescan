"""platescan <image>... : print plates found in each image."""
import argparse
import json
import sys
import time

import cv2

from .engine import PlateReader
from .registry import MockRegistry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="platescan", description="Read license plates from images.")
    ap.add_argument("images", nargs="+", help="image files (jpg, png, ...)")
    ap.add_argument("--json", action="store_true", help="emit one JSON object per image")
    ap.add_argument("--min-confidence", type=float, default=0.5, help="drop reads below this (default 0.5)")
    args = ap.parse_args(argv)

    reader = PlateReader(min_confidence=args.min_confidence)
    reader.load()
    registry = MockRegistry()
    failed = 0
    for path in args.images:
        img = cv2.imread(path)
        if img is None:
            print(f"{path}: could not read image", file=sys.stderr)
            failed += 1
            continue
        t0 = time.perf_counter()
        reads = reader.read(img)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        records = registry.lookup_many([r.text for r in reads])
        if args.json:
            plates = [{**r.to_dict(), "record": rec.to_dict() if rec else None} for r, rec in zip(reads, records)]
            print(json.dumps({"file": path, "ms": ms, "plates": plates}))
        elif not reads:
            print(f"{path}: no plate found ({ms} ms)")
        else:
            for r, rec in zip(reads, records):
                status = f"{rec.status.upper()}: {rec.year} {rec.color} {rec.make} {rec.model} (simulated)" if rec else "no record"
                print(f"{path}: {r.text}  ({r.confidence:.0%}, {ms} ms)  {status}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

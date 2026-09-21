"""platescan <image>... : print plates found in each image."""
import argparse
import json
import sys
import time

import cv2

from .engine import PlateReader
from .registry import default_registry, match_any
from .vehicle import default_vehicle_lookup


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="platescan", description="Read license plates from images.")
    ap.add_argument("images", nargs="+", help="image files (jpg, png, ...)")
    ap.add_argument("--json", action="store_true", help="emit one JSON object per image")
    ap.add_argument("--min-confidence", type=float, default=0.5, help="drop reads below this (default 0.5)")
    ap.add_argument("--no-tiles", action="store_true", help="skip the tiled pass (faster, may miss small plates)")
    ap.add_argument("--fast", action="store_true", help="plain read only: no enhancement passes for weak reads")
    ap.add_argument("--state", help="state/province code for the vehicle lookup (default: PLATE_STATE or CA)")
    ap.add_argument("--country", help="country code for the vehicle lookup (default: PLATE_COUNTRY or US)")
    args = ap.parse_args(argv)

    reader = PlateReader(min_confidence=args.min_confidence)
    reader.load()
    registry = default_registry()
    vehicles = default_vehicle_lookup()
    failed = 0
    for path in args.images:
        img = cv2.imread(path)
        if img is None:
            print(f"{path}: could not read image", file=sys.stderr)
            failed += 1
            continue
        t0 = time.perf_counter()
        reads = reader.read(img, tiled=not args.no_tiles, robust=not args.fast)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        matches = [match_any(registry, r.text, r.chars) for r in reads]
        records = [m.record if m else None for m in matches]
        vinfo = []
        for r in reads:
            try:
                if vehicles is None:
                    vinfo.append(None)
                else:
                    kw = {k: v for k, v in (("state", args.state), ("country", args.country)) if v}
                    vinfo.append(vehicles.lookup(r.text, **kw))
            except PermissionError as e:
                print(f"vehicle lookup disabled: {e}", file=sys.stderr)
                vehicles = None
                vinfo.append(None)
        if args.json:
            plates = [{**r.to_dict(), "record": m.to_dict() if m else None, "vehicle": v.to_dict() if v else None}
                      for r, m, v in zip(reads, matches, vinfo)]
            print(json.dumps({"file": path, "ms": ms, "plates": plates}))
        elif not reads:
            print(f"{path}: no plate found ({ms} ms)")
        else:
            for r, rec, v in zip(reads, records, vinfo):
                car = f"  {v.year or ''} {v.color or ''} {v.make or ''} {v.model or ''}".rstrip() if v else ""
                m = matches[reads.index(r)]
                if rec is None:
                    status = "not in database"
                elif rec.special_code is not None:
                    status = f"id {rec.record_id}  special code {rec.special_code}"
                    if m.kind == "near":
                        status = f"{rec.plate} (near match, read {m.read})  " + status
                else:
                    status = f"{rec.status.upper()}: {rec.year} {rec.color} {rec.make} {rec.model} (simulated)"
                print(f"{path}: {r.text}  ({r.confidence:.0%}, {ms} ms)  {status}{car}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

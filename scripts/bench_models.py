"""Compare detector / OCR model pairs on the degradation set and the demo videos.

usage: uv run python scripts/bench_models.py [--pairs det:ocr ...] [--photo-only]
                                             [--providers auto|cpu|coreml] [--confident X]

Prints, per pair: raw and list-snapped accuracy on the degraded stills (robust + tiled, the
photo path), mean ms per still, and mean ms per plain frame read (the live path).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
from degrade import DEGRADATIONS, reseed  # noqa: E402

from platescan import engine  # noqa: E402
from platescan.normalize import clean_plate  # noqa: E402
from platescan.registry import CsvRegistry  # noqa: E402

TRUTH = {
    "samples/ten_cars.jpg": {"RCKW386", "LVJY164", "DSMM012", "LXZV892", "LLHW824",
                              "RHNP855", "BEPC330", "MXHR133", "RJRH958", "AXJL555"},
    "samples/car1.png": {"5AU5341"},
}

DEFAULT_PAIRS = [
    "yolo-v9-t-384-license-plate-end2end:cct-xs-v1-global-model",
    "yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model",
    "yolo-v9-t-512-license-plate-end2end:cct-s-v2-global-model",
    "yolo-v9-t-640-license-plate-end2end:cct-s-v2-global-model",
    "yolo-v9-s-608-license-plate-end2end:cct-s-v2-global-model",
    "yolo-v9-t-640-license-plate-end2end:cct-xs-v2-global-model",
]


def bench_pair(det: str, ocr: str, reg: CsvRegistry, photo_only: bool, providers: str = "auto") -> dict:
    reader = engine.PlateReader(min_confidence=0.0, detector=det, ocr=ocr, providers=providers)
    reader.load()
    ok = snap = n = 0
    ms_still = 0.0
    stills = 0
    ms_frame = 0.0
    frames = 0
    misses: list[str] = []
    for name, fn in DEGRADATIONS.items():
        for path, truth in TRUTH.items():
            reseed()
            img = fn(cv2.imread(str(ROOT / path)))
            t0 = time.perf_counter()
            reads = reader.read(img, tiled=True, robust=True)
            ms_still += (time.perf_counter() - t0) * 1000
            stills += 1
            if not photo_only:
                t0 = time.perf_counter()
                reader.read(img)
                ms_frame += (time.perf_counter() - t0) * 1000
                frames += 1
            got = {clean_plate(r.text) for r in reads}
            snapped = set()
            for r in reads:
                m = reg.match(r.text, r.chars)
                snapped.add(clean_plate(m.record.plate) if m else clean_plate(r.text))
            ok += len(truth & got)
            snap += len(truth & snapped)
            n += len(truth)
            misses += [f"{name}:{p}" for p in sorted(truth - snapped)]
    return {"raw": ok / n, "list": snap / n, "n": n, "ms_still": ms_still / stills,
            "ms_frame": (ms_frame / frames) if frames else 0.0, "misses": misses}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", nargs="*", default=DEFAULT_PAIRS)
    ap.add_argument("--photo-only", action="store_true")
    ap.add_argument("--providers", default=getattr(engine, "PROVIDERS", "auto"))
    ap.add_argument("--confident", type=float, help="override PlateReader.CONFIDENT (robust ladder)")
    args = ap.parse_args()
    if args.confident is not None:
        engine.PlateReader.CONFIDENT = args.confident
    reg = CsvRegistry(ROOT / "data" / "plates.csv")
    print(f"providers={args.providers} CONFIDENT={engine.PlateReader.CONFIDENT}")
    print(f"{'detector':38} {'ocr':24} {'raw':>6} {'+list':>6} {'ms/still':>9} {'ms/frame':>9}")
    for pair in args.pairs:
        det, ocr = pair.split(":")
        r = bench_pair(det, ocr, reg, args.photo_only, args.providers)
        print(f"{det:38} {ocr:24} {r['raw']:6.1%} {r['list']:6.1%} {r['ms_still']:9.0f} {r['ms_frame']:9.1f}", flush=True)
        print(f"   misses: {' '.join(r['misses'][:40])}", flush=True)


if __name__ == "__main__":
    main()

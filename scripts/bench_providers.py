"""Which execution provider should each model use? CoreML vs CPU, per model.

1. Batch-size switches. The OCR reads one crop per plate in a single batch, so the batch size
   changes with the number of plates in view. This times OCR calls whose batch size goes
   1, 2, 1, 2, 3, ... on each provider.
2. Layouts. Plain reads over the real photos (threads=2, like the frame reader) and photo mode
   on a subset (threads=4, like the photo reader), for three layouts: everything on CoreML,
   everything on CPU, and the split that engine's "auto" uses (detector on CoreML, OCR on CPU).
   The layouts run interleaved in chunks, so they all see the same background load. The table
   reports wall ms and process CPU ms per image.

usage: uv run python scripts/bench_providers.py [--pair det:ocr] [--photo-n N] [--skip-layouts]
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
from bench_real import load_set  # noqa: E402

from platescan import engine  # noqa: E402
from platescan.normalize import clean_plate  # noqa: E402

CPU = ["CPUExecutionProvider"]
COREML = ["CoreMLExecutionProvider", "CPUExecutionProvider"]
LAYOUTS = {"all-coreml": ("coreml", COREML, COREML), "all-cpu": ("cpu", CPU, CPU),
           "split (auto)": ("auto", COREML, CPU)}


def batch_switches(det: str, ocr: str) -> None:
    car = cv2.imread(str(ROOT / "samples" / "car1.png"))
    print(f"OCR ms per call as the batch size changes ({ocr})")
    for prov in ("coreml", "cpu"):
        r = engine.PlateReader(detector=det, ocr=ocr, providers=prov)
        r.load()
        x1, y1, x2, y2 = r.read(car)[0].box
        crop = car[y1:y2, x1:x2]
        out = []
        for b in (1, 2, 1, 2, 3, 1, 3, 2, 1):
            t0 = time.perf_counter()
            r._ocr.read([crop] * b)
            out.append(f"b{b}:{(time.perf_counter() - t0) * 1000:.0f}")
        print(f"  {prov:6} " + " ".join(out), flush=True)


def layouts(det: str, ocr: str, photo_n: int) -> None:
    items = load_set("us", None) + load_set("eu", None)
    data = [(cv2.imread(str(p)), t) for p, t in items]

    def bench(mode: str, threads: int, rows, chunk: int) -> None:
        readers = {}
        for name, (prov, dp, op) in LAYOUTS.items():
            r = engine.PlateReader(min_confidence=0.0, detector=det, ocr=ocr, providers=prov, threads=threads)
            assert r._provider_lists(prov) == (dp, op)
            r.load()
            r.read(rows[0][0])  # warm-up
            readers[name] = r
        stats = {name: [0, 0.0, 0.0] for name in readers}
        for i in range(0, len(rows), chunk):
            for name, r in readers.items():
                for img, truth in rows[i:i + chunk]:
                    w0, c0 = time.perf_counter(), time.process_time()
                    reads = r.read(img, tiled=mode == "photo", robust=mode == "photo")
                    stats[name][1] += (time.perf_counter() - w0) * 1000
                    stats[name][2] += (time.process_time() - c0) * 1000
                    stats[name][0] += truth in [clean_plate(x.text) for x in reads]
        n = len(rows)
        print(f"{mode} mode, threads={threads}, {n} photos, {det} + {ocr}")
        print(f"  {'layout':13} {'correct':>9} {'wall ms/img':>12} {'cpu ms/img':>11}")
        for name, (ok, wall, cpu) in stats.items():
            print(f"  {name:13} {ok:4}/{n:<4} {wall / n:12.1f} {cpu / n:11.1f}", flush=True)

    bench("plain", 2, data, 30)
    step = max(1, len(data) // photo_n)
    bench("photo", 4, data[::step][:photo_n], 5)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pair", default=":".join(engine.FRAME_MODELS))
    ap.add_argument("--photo-n", type=int, default=30)
    ap.add_argument("--skip-layouts", action="store_true")
    args = ap.parse_args()
    det, ocr = args.pair.split(":")
    batch_switches(det, ocr)
    if not args.skip_layouts:
        layouts(det, ocr, args.photo_n)


if __name__ == "__main__":
    main()

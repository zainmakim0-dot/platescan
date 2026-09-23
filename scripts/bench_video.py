"""Run the watcher offline over a video and score confirmed plates against the truth."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent))
from platescan.engine import PlateReader  # noqa: E402
from platescan.normalize import clean_plate  # noqa: E402
from platescan.registry import CsvRegistry  # noqa: E402
from platescan.watch import Watcher  # noqa: E402

TRUTH = {"RCKW386", "LVJY164", "DSMM012", "LXZV892", "LLHW824", "RHNP855", "BEPC330", "MXHR133", "RJRH958", "AXJL555"}


def run(path: str, reader: PlateReader, reg: CsvRegistry) -> None:
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 10
    w = Watcher(path, reader, reg, min_frames=3)
    n = 0; ms = 0.0; t = 0.0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t0 = time.perf_counter()
        w.process_frame(frame, now=t)
        ms += (time.perf_counter() - t0) * 1000
        n += 1; t += 1.0 / fps
    got = {clean_plate(s.plate) for s in w.sightings()}
    wrong = sorted(got - TRUTH)
    missed = sorted(TRUTH - got)
    print(f"{Path(path).name:20} frames {n:4}  {ms/n:6.1f} ms/frame  confirmed {len(got & TRUTH)}/10"
          f"  wrong {wrong}  missed {missed}")


if __name__ == "__main__":
    import argparse

    from platescan import engine
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="*", default=["samples/lot.mp4", "samples/driving.mp4", "samples/driving_night.mp4"])
    ap.add_argument("--pair", help="det:ocr (default: engine.FRAME_MODELS, the live-camera pair)")
    ap.add_argument("--providers", help="auto|cpu|coreml (default: engine.PROVIDERS)")
    ap.add_argument("--confident", type=float, help="override PlateReader.CONFIDENT (robust ladder)")
    args = ap.parse_args()
    if args.confident is not None:
        engine.PlateReader.CONFIDENT = args.confident
    det, ocr = args.pair.split(":") if args.pair else engine.FRAME_MODELS
    providers = args.providers or engine.PROVIDERS
    # same settings as make_reader("frame", min_confidence=0.3)
    reader = PlateReader(min_confidence=0.3, detector=det, ocr=ocr, providers=providers, threads=2)
    reader.load()
    print(f"{det} + {ocr}  providers={providers}  CONFIDENT={PlateReader.CONFIDENT}")
    reg = CsvRegistry("data/plates.csv")
    for p in args.videos:
        run(p, reader, reg)

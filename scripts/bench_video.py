"""Run the camera watcher offline over a video and score confirmed plates against the truth.

Every frame is fed with the video's own clock. Columns: wall ms per frame, `cpu` (process
CPU seconds per second of video: above 1.0 a live camera at this frame rate would fall
behind on one core), and `skipped` (the share of frames the motion gate let through
without a read).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from platescan.engine import PlateReader, make_reader  # noqa: E402
from platescan.pipeline import Recognizer  # noqa: E402
from platescan.registry import CsvRegistry  # noqa: E402
from platescan.watcher import Watcher  # noqa: E402

TRUTH = {"RCKW386", "LVJY164", "DSMM012", "LXZV892", "LLHW824", "RHNP855", "BEPC330", "MXHR133", "RJRH958", "AXJL555"}


def run(path: str, rec: Recognizer) -> None:
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 10
    got: set[str] = set()

    def confirm(track, result, frame, now):
        got.add(result.key)

    w = Watcher(path, rec, min_frames=3, publish=False, on_confirm=confirm)
    n = 0; ms = 0.0; t = 0.0
    cpu0 = time.process_time()
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t0 = time.perf_counter()
        w.process_frame(frame, now=t)
        ms += (time.perf_counter() - t0) * 1000
        n += 1; t += 1.0 / fps
    cpu = time.process_time() - cpu0
    cap.release()
    w.stop()
    if n == 0:
        print(f"{Path(path).name:20} no frames")
        return
    wrong = sorted(got - TRUTH)
    missed = sorted(TRUTH - got)
    print(f"{Path(path).name:20} frames {n:4}  {ms/n:6.1f} ms/frame  cpu {cpu / (n / fps):5.2f} s/s"
          f"  skipped {w.frames_skipped / n:4.0%}  confirmed {len(got & TRUTH)}/10  wrong {wrong}  missed {missed}")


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
    if args.pair or args.providers:
        det, ocr = args.pair.split(":") if args.pair else engine.FRAME_MODELS
        reader = PlateReader(min_confidence=0.3, detector=det, ocr=ocr,
                             providers=args.providers or engine.PROVIDERS, threads=2)
    else:
        reader = make_reader("frame", min_confidence=0.3)  # exactly what a camera uses
    reader.load()
    print(f"{reader.detector} + {reader.ocr}  providers={reader.providers}  CONFIDENT={PlateReader.CONFIDENT}")
    rec = Recognizer(reader, CsvRegistry("data/plates.csv"))
    for p in args.videos:
        run(p, rec)

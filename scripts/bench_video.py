"""Run the camera watcher offline over a video and score confirmed plates against the truth.

Every frame is fed with the video's own clock; `--loops N` replays the video N times back to
back on one continuous clock (a static scene then reaches its steady state). Columns: wall ms
per frame, `cpu` (process CPU seconds, all threads, spent inside process_frame per second of
video: above 1.0 a live camera at this frame rate would fall behind on one core), `skipped`
(the share of frames the motion gate let through without a read) and `reads` (OCR passes run).

`--old DIR` drives the pre-overhaul watcher instead (platescan/watch.py from branch main,
extracted with `git archive main platescan | tar -x -C DIR`) with its own reader and registry,
exactly as it ran: every frame read with the robust ladder and a JPEG encoded per frame.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
TRUTH = {"RCKW386", "LVJY164", "DSMM012", "LXZV892", "LLHW824", "RHNP855", "BEPC330", "MXHR133", "RJRH958", "AXJL555"}


def frames(path: str, loops: int):
    """Yield (loop, frame, video time, fps) over `loops` back-to-back plays of the video."""
    t = 0.0
    for loop in range(loops):
        cap = cv2.VideoCapture(path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 10
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            yield loop, frame, t, fps
            t += 1.0 / fps
        cap.release()


def drive(w, path: str, loops: int) -> tuple[int, float, list[float], float]:
    """Feed every frame; return (frames, wall ms, cpu s per loop, fps). Decoding is not timed."""
    n, ms, cpu, fps = 0, 0.0, [0.0] * loops, 10.0
    for loop, frame, t, fps in frames(path, loops):
        c0, t0 = time.process_time(), time.perf_counter()
        w.process_frame(frame, now=t)
        ms += (time.perf_counter() - t0) * 1000
        cpu[loop] += time.process_time() - c0
        n += 1
    return n, ms, cpu, fps


def report(path: str, n: int, ms: float, cpu: list[float], fps: float, skipped: int, reads: int,
           got: set[str]) -> None:
    if n == 0:
        print(f"{Path(path).name:20} no frames")
        return
    wrong, missed = sorted(got - TRUTH), sorted(TRUTH - got)
    per_loop = ""
    if len(cpu) > 1:  # the first play includes the startup reads; later plays are the steady state
        loop_s = n / fps / len(cpu)
        per_loop = "  per play [" + " ".join(f"{c / loop_s:.3f}" for c in cpu) + "]"
    print(f"{Path(path).name:20} frames {n:4}  {ms / n:6.1f} ms/frame  cpu {sum(cpu) / (n / fps):5.3f} s/s"
          f"  skipped {skipped / n:4.0%}  reads {reads:4}  confirmed {len(got & TRUTH)}/10"
          f"  wrong {wrong}  missed {missed}{per_loop}", flush=True)


def run_new(args) -> None:
    sys.path.insert(0, str(ROOT))
    from platescan import engine
    from platescan.engine import PlateReader, make_reader
    from platescan.pipeline import Recognizer
    from platescan.registry import CsvRegistry
    from platescan.watcher import Watcher

    if args.confident is not None:
        engine.PlateReader.CONFIDENT = args.confident
    if args.pair or args.providers:
        det, ocr = args.pair.split(":") if args.pair else engine.FRAME_MODELS
        reader = PlateReader(min_confidence=0.3, detector=det, ocr=ocr,
                             providers=args.providers or engine.PROVIDERS, threads=2)
    else:
        reader = make_reader("frame", min_confidence=0.3)  # exactly what a camera uses
    reader.load()
    # the Watcher's own default threshold unless --threshold overrides it (what a camera uses)
    gate_kw = {} if args.threshold is None else {"motion_threshold": args.threshold}
    rec = Recognizer(reader, CsvRegistry(str(ROOT / "data/plates.csv")))
    for i, p in enumerate(args.videos):
        got: set[str] = set()
        w = Watcher(p, rec, min_frames=3, publish=args.publish, gate=not args.no_gate,
                    on_confirm=lambda tr, res, f, now: got.add(res.key), **gate_kw)
        if i == 0:
            print(f"new watcher: {reader.detector} + {reader.ocr}  providers={reader.providers}"
                  f"  CONFIDENT={PlateReader.CONFIDENT}  gate={'off' if w.gate is None else w.gate.threshold}"
                  f"  publish={args.publish}  loops={args.loops}", flush=True)
        n, ms, cpu, fps = drive(w, p, args.loops)
        w.stop()
        report(p, n, ms, cpu, fps, w.frames_skipped, w.reads_run, got)


def run_old(args) -> None:
    sys.path.insert(0, args.old)  # ahead of the installed package
    from platescan.engine import PlateReader
    from platescan.registry import CsvRegistry
    from platescan.watch import Watcher

    import platescan
    assert Path(platescan.__file__).resolve().is_relative_to(Path(args.old).resolve()), platescan.__file__
    reader = PlateReader(min_confidence=0.3)
    reader.load()
    import platescan.engine as old_engine
    print(f"old watcher ({platescan.__file__}): {old_engine.DETECTOR} + {old_engine.OCR}"
          f"  (fast-alpr default providers)  loops={args.loops}", flush=True)
    reg = CsvRegistry(str(ROOT / "data/plates.csv"))
    for p in args.videos:
        got: set[str] = set()
        w = Watcher(p, reader, reg, min_frames=3, on_confirm=lambda s: got.add(s.plate.replace("-", "")))
        n, ms, cpu, fps = drive(w, p, args.loops)
        report(p, n, ms, cpu, fps, 0, n, got)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="*", default=["samples/lot.mp4", "samples/driving.mp4", "samples/driving_night.mp4"])
    ap.add_argument("--loops", type=int, default=1, help="replay each video N times on one continuous clock")
    ap.add_argument("--no-gate", action="store_true", help="turn the motion gate off (read every frame)")
    ap.add_argument("--threshold", type=float, help="MotionGate threshold (default: the Watcher's)")
    ap.add_argument("--publish", action="store_true", help="encode the annotated JPEG as a live camera does")
    ap.add_argument("--old", metavar="DIR", help="drive the pre-overhaul watcher extracted into DIR")
    ap.add_argument("--pair", help="det:ocr (default: engine.FRAME_MODELS, the live-camera pair)")
    ap.add_argument("--providers", help="auto|cpu|coreml (default: engine.PROVIDERS)")
    ap.add_argument("--confident", type=float, help="override PlateReader.CONFIDENT (robust ladder)")
    args = ap.parse_args()
    (run_old if args.old else run_new)(args)

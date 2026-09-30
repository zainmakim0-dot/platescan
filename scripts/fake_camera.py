"""Fake network cameras for testing, served the way cheap IP cameras do: an MJPEG stream over
plain HTTP.

By default it runs a made-up parking lot (scripts/fake_scene.py): cars drive up to the
entrance barrier, park for a while, and later leave through the exit, all through deliberately
bad cameras (low resolution, grain, blocky JPEG, a date stamp, the odd frozen frame).

usage: uv run python scripts/fake_camera.py [--quality ok|bad|awful] [--rain] [--port 8090]
       uv run python scripts/fake_camera.py --source samples/lot.mp4     (play a file on a loop)

Then add cameras in platescan with the addresses it prints:
    http://127.0.0.1:8090/entrance     cars coming in
    http://127.0.0.1:8090/exit         cars going out
    http://127.0.0.1:8090/both         both lanes side by side on one feed
    http://127.0.0.1:8090              the same as /both for a camera; the viewing page in a browser

Like real cameras they are live: the lot keeps going whether anyone is watching or not, and
everyone who connects sees the same moment. Ctrl+C stops it and the cameras "go offline",
which is handy for testing what platescan does when a camera drops out.

It listens on this Mac only (127.0.0.1) unless you pass --host 0.0.0.0.
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
BOUNDARY = "frame"
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


class Channel:
    """The newest JPEG of one feed; viewers wait here for the next one."""

    def __init__(self) -> None:
        self.jpeg: bytes | None = None
        self.seq = 0
        self.cond = threading.Condition()
        self.stopped = False

    def publish(self, jpeg: bytes) -> None:
        with self.cond:
            self.jpeg, self.seq = jpeg, self.seq + 1
            self.cond.notify_all()

    def wait_next(self, seen: int, timeout: float = 5.0) -> tuple[int, bytes | None]:
        with self.cond:
            self.cond.wait_for(lambda: self.seq != seen or self.stopped, timeout)
            return self.seq, self.jpeg

    def stop(self) -> None:
        with self.cond:
            self.stopped = True
            self.cond.notify_all()


def _pace(fps: float, stopped: threading.Event):
    """Yield once per frame at `fps`, on wall-clock time, until stopped."""
    step, due = 1 / fps, time.monotonic()
    while not stopped.is_set():
        yield
        due += step
        lag = due - time.monotonic()
        if lag < -1:          # fell far behind (the Mac slept): don't race to catch up
            due = time.monotonic()
        stopped.wait(max(0.0, lag))


def play_file(source: Path, fps: float | None, width: int, quality: int, out: Channel, stopped: threading.Event) -> None:
    """The old mode: a video on a loop, or a still photo sent a few times a second."""
    def encode(frame):
        if width and frame.shape[1] > width:
            frame = cv2.resize(frame, (width, round(frame.shape[0] * width / frame.shape[1])), interpolation=cv2.INTER_AREA)
        return cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()

    if source.suffix.lower() in PHOTO_EXTS:
        img = cv2.imread(str(source))
        if img is None:
            sys.exit(f"cannot read the photo {source}")
        jpeg = encode(img)
        for _ in _pace(fps or 2.0, stopped):
            out.publish(jpeg)
        return
    while not stopped.is_set():
        cap = cv2.VideoCapture(str(source))
        if not cap.isOpened():
            sys.exit(f"cannot open the video {source}")
        for _ in _pace(fps or cap.get(cv2.CAP_PROP_FPS) or 15.0, stopped):
            ok, frame = cap.read()
            if not ok:
                break  # the end of the file: start it again
            out.publish(encode(frame))
        cap.release()


def run_lot(args, channels: dict[str, Channel], stopped: threading.Event) -> None:
    """The parking lot: step the traffic, draw both gates, send each through its bad camera."""
    import fake_scene as fs

    lot = fs.Lot(fs.build_sprites(), every=args.every, stay=args.stay, seed=args.seed)
    cams = {"entrance": fs.Camera("CAM01 ENTRANCE", args.quality, args.rain, 1),
            "exit": fs.Camera("CAM02 EXIT", args.quality, args.rain, 2)}
    dt = 1 / args.fps
    for _ in _pace(args.fps, stopped):
        now = time.time()
        for side, plate in lot.step(dt):   # a log to check the app against: every car through a barrier
            print(f"  {time.strftime('%H:%M:%S', time.localtime(now))}  {'in ' if side == 'entrance' else 'out'}  {plate}", flush=True)
        pics = {side: cams[side].picture(lot.render(side), now) for side in cams}
        channels["entrance"].publish(cams["entrance"].jpeg(pics["entrance"]))
        channels["exit"].publish(cams["exit"].jpeg(pics["exit"]))
        # both lanes on one feed, like a cheap recorder's split screen
        both = np.hstack([pics["entrance"], np.full((pics["entrance"].shape[0], 2, 3), 10, np.uint8), pics["exit"]])
        channels["both"].publish(cams["entrance"].jpeg(both))


def make_handler(channels: dict[str, Channel], routes: dict[str, str]):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args) -> None:
            pass

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            if path == "/":
                # a browser gets the page to watch on; anything else (platescan, VLC) gets video,
                # so the bare address works as a camera link too
                if "text/html" in self.headers.get("Accept", ""):
                    return self.page()
                path = "/" + routes[""]
            name, snap = path.lstrip("/"), False
            for ext in (".jpg", ".mjpg"):
                if name.endswith(ext):
                    name, snap = name[:-len(ext)], ext == ".jpg"
            name = routes.get(name, name)
            if name not in channels:
                return self.send_error(404, "try " + ", ".join("/" + r for r in routes if r and routes[r] == r))
            return self.snapshot(channels[name]) if snap else self.stream(channels[name], name)

        def stream(self, ch: Channel, name: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            who = self.client_address[0]
            print(f"  viewer connected to /{name} ({who})", flush=True)
            seen = -1
            try:
                while not ch.stopped:
                    seen, jpeg = ch.wait_next(seen)
                    if jpeg is None:
                        continue
                    self.wfile.write(
                        f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n".encode())
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            print(f"  viewer left /{name} ({who})", flush=True)

        def snapshot(self, ch: Channel) -> None:
            _, jpeg = ch.wait_next(-1)
            if jpeg is None:  # just started: wait for the first picture
                _, jpeg = ch.wait_next(0, timeout=10)
            if jpeg is None:
                return self.send_error(503, "no picture yet")
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg)))
            self.send_header("Cache-Control", "no-cache, no-store")
            self.end_headers()
            self.wfile.write(jpeg)

        def page(self) -> None:
            feeds = [n for n in ("entrance", "exit") if n in channels] or list(channels)
            imgs = "".join(f"<figure><img src='/{n}' alt='{n}'><figcaption>/{n}</figcaption></figure>" for n in feeds)
            body = ("<!doctype html><title>Fake cameras</title><style>"
                    "body{margin:0;background:#111;color:#bbb;font:14px system-ui;display:flex;flex-wrap:wrap;"
                    "gap:12px;padding:12px;justify-content:center}figure{margin:0}img{max-width:min(640px,96vw)}"
                    f"</style>{imgs}").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def _stay(text: str) -> tuple[float, float]:
    lo, _, hi = text.partition("-")
    lo, hi = float(lo), float(hi or lo)
    if lo <= 0 or hi < lo:
        raise argparse.ArgumentTypeError("use MIN-MAX seconds, like 30-300")
    return lo, hi


def main() -> None:
    ap = argparse.ArgumentParser(description="Fake MJPEG network cameras: a parking lot with cars coming and going, or a file.")
    ap.add_argument("--source", help="play this video file or photo instead of the parking lot")
    ap.add_argument("--quality", choices=("ok", "bad", "awful"), default="bad", help="how bad the cameras are (default bad)")
    ap.add_argument("--rain", action="store_true", help="make it rain")
    ap.add_argument("--every", type=float, default=12.0, help="about how many seconds between arriving cars (default 12)")
    ap.add_argument("--stay", type=_stay, default=(30.0, 300.0), help="how long cars stay parked, MIN-MAX seconds (default 30-300)")
    ap.add_argument("--seed", type=int, help="the same number gives the same traffic")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--host", default="127.0.0.1", help="127.0.0.1 = this Mac only; 0.0.0.0 = your network too")
    ap.add_argument("--fps", type=float, help="frames per second (default 8 for the lot; a file's own rate)")
    ap.add_argument("--width", type=int, default=1280, help="file mode: shrink wider frames to this width")
    ap.add_argument("--jpeg", type=int, default=80, help="file mode: JPEG quality 1-100 (default 80)")
    args = ap.parse_args()

    stopped = threading.Event()
    if args.source:
        source = Path(args.source)
        if not source.is_absolute() and not source.exists():
            source = ROOT / source
        if not source.is_file():
            sys.exit(f"no such file: {args.source}")
        channels = {"video": Channel()}
        routes = {"": "video", "video": "video", "mjpeg": "video", "snapshot": "video", "entrance": "video"}
        work = threading.Thread(target=play_file, daemon=True,
                                args=(source, args.fps, args.width, max(1, min(100, args.jpeg)), channels["video"], stopped))
        what = f"{source.name} on a loop"
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        args.fps = args.fps or 8.0
        channels = {"entrance": Channel(), "exit": Channel(), "both": Channel()}
        routes = {"": "both", "entrance": "entrance", "exit": "exit", "both": "both",
                  "video": "entrance", "mjpeg": "entrance", "snapshot": "entrance"}
        work = threading.Thread(target=run_lot, args=(args, channels, stopped), daemon=True)
        what = f"a parking lot, {args.quality} cameras" + (", in the rain" if args.rain else "")

    work.start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(channels, routes))
    server.daemon_threads = True
    shown = "127.0.0.1" if args.host in ("127.0.0.1", "0.0.0.0") else args.host
    print(f"Fake cameras: {what}.")
    for name in channels:
        label = {"entrance": "cars coming in", "exit": "cars going out", "both": "both lanes on one feed",
                 "video": "the video"}[name]
        print(f"  http://{shown}:{args.port}/{name:<9}  {label}")
    print(f"  Watch them in a browser: http://{shown}:{args.port}/  (as a camera link, that address")
    print(f"  sends {'both lanes' if 'both' in channels else 'the video'})")
    print("  Ctrl+C to stop (the cameras go offline).", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        for ch in channels.values():
            ch.stop()
        server.server_close()


if __name__ == "__main__":
    main()

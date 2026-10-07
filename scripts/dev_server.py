"""Run the web app on its own port with its own data folder, for UI work and screenshots.

usage: uv run python scripts/dev_server.py --port 8801 --data /tmp/ps-8801 [--camera samples/lot.mp4 --loop]
                                           [--seed]

The data folder gets a copy of data/plates.csv so the plate list works. --seed scans the
sample photos once (saved to history) so views have something to show. A scratch folder with no
accounts gets an administrator, DEV_USER / DEV_PASSWORD (printed), so the app can be signed in
to at once; --setup leaves it without one, to see the setup page. Nothing touches the real
data/ folder.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
DEV_USER, DEV_PASSWORD = "dev", "platescan-dev-password"  # scratch data only, never the real folder
sys.path.insert(0, str(ROOT))


def main() -> None:
    from platescan.server import camera_source, create_app, serve
    from platescan.services import Paths, default_services

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--data", required=True, help="a scratch folder (created if missing)")
    ap.add_argument("--camera", help="add a camera with this source (index, URL, or video file)")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--seed", action="store_true", help="scan the sample photos into history once")
    ap.add_argument("--setup", action="store_true", help="make no account, to see the first-run setup page")
    ap.add_argument("--vehicle-lookup", action="store_true",
                    help="use the vehicle lookup key in the environment or apikey.txt (off by default: "
                         "scans would send plates to the provider)")
    args = ap.parse_args()

    data = Path(args.data).resolve()
    if data == (ROOT / "data").resolve():
        sys.exit("refusing to use the real data/ folder; pick a scratch folder")
    data.mkdir(parents=True, exist_ok=True)
    if not (data / "plates.csv").exists() and (ROOT / "data" / "plates.csv").exists():
        shutil.copy(ROOT / "data" / "plates.csv", data / "plates.csv")

    svc = default_services(Paths(data))
    if not args.vehicle_lookup:
        svc.vehicle_lookup = None  # a repo apikey.txt must not send scratch plates to Auto.dev
    source = camera_source(args.camera) if args.camera else None
    if source and not any(c["source"] in (source, args.camera) for c in svc.store.list_cameras()):
        svc.store.add_camera(Path(args.camera).stem or "Camera", source, loop=args.loop)
    if args.seed and svc.store.search(limit=1)[1] == 0:
        for name in ("ten_cars.jpg", "car1.png"):
            img = cv2.imread(str(ROOT / "samples" / name))
            results = svc.photo.analyze(img, "photo")
            svc.photo.save(svc.store, results, img, "photo")
    if not args.setup and svc.accounts.needs_setup():
        svc.accounts.add_user(DEV_USER, DEV_PASSWORD, "admin")
    app = create_app(svc, start=True)
    print(f"dev server on http://127.0.0.1:{args.port} (data: {data})", flush=True)
    if svc.store.get_user(username=DEV_USER):
        print(f"sign in as {DEV_USER} / {DEV_PASSWORD}", flush=True)
    # Ctrl+C ends open SSE/MJPEG streams first (server.Server); 3 s is the backstop.
    serve(app, host="127.0.0.1", port=args.port, log_level="warning", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()

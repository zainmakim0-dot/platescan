# platescan

Reads license plates from photos or a live camera on your Mac. Everything runs locally
(a small YOLO plate detector plus a CNN OCR model on ONNX/CoreML), so a frame takes about
5 to 30 ms once the models are warm. No API keys, no network after the first run.

## Setup

```bash
cd ~/platescan
uv sync
```

The first scan downloads about 10 MB of model files into `~/.cache`.

## Website

```bash
uv run platescan-web
```

Open <http://127.0.0.1:8765>. Drop, paste, or choose a photo. Every plate in it is read
locally, numbered left to right on the photo, and listed with its make, model, year, and
color from Auto.dev (needs your key in `apikey.txt`, see below) plus its special code if it
is in `data/plates.csv`. To let other devices on your network use it:

```bash
uv run platescan-web --host 0.0.0.0
```

then open `http://<your-mac-ip>:8765` from a phone or another computer.

## Parking lot camera

```bash
uv run platescan-web --camera 0                                   # USB webcam
uv run platescan-web --camera rtsp://user:pass@192.168.1.20/stream  # IP camera
uv run platescan-web --camera samples/lot.mp4 --loop              # demo video
```

Open <http://127.0.0.1:8765/lot>. The watcher reads every frame with a bounded per-frame
budget, upscales low-resolution feeds (anything under 900 px), tracks each plate across
frames, and confirms it once three recent frames agree. Confirmed sightings go to
`data/sightings.csv` and the page (arrival time, frames seen, special code). A stream
that drops is reconnected automatically.

`uv run python scripts/make_videos.py` builds three synthetic test videos from the
ten-car photo (a 640x360 rainy lot camera, a rainy dashcam pass with varying motion blur,
and a night dashcam pass); `uv run python scripts/bench_video.py` scores the watcher on them.

## Live camera

```bash
uv run platescan-web
```

Open <http://127.0.0.1:8765/live>. Click **Start camera** (the built-in webcam or an iPhone via
Continuity Camera both work), point it at a plate, and the readout updates several times a
second. You can also drop, paste, or choose a photo. Every plate seen is logged on the right,
with a CSV download.

## Registry lookup (simulated)

Every plate read is run against a registry the moment it is read. Right now that registry
is `MockRegistry` in `platescan/registry.py`: there is no real database. Each plate gets a
deterministic made-up record (status, vehicle, registration date) derived from a hash of
its text, so the same plate always returns the same result, and lookups are dictionary hits
that take well under a microsecond each after the first call.

Statuses: `clear` (about 80% of plates), `expired` (15%), `flagged` (5%). Demo plates:
`DEMO000` is clear, `DEMO007` is expired, `DEMO020` is flagged. `GET /lookup/<plate>` runs a
plate by hand.

To plug in a real database, write a class with `lookup(plate)` and `lookup_many(plates)`
that return `Record` objects and pass it to `create_app(reader, registry=...)`.

## Vehicle lookup (Auto.dev)

Put your Auto.dev API key on its own in `~/platescan/apikey.txt` (git-ignored), or in
`.env` as `PLATE_API_KEY=...`. Auto.dev's Plate-to-VIN endpoint requires their Scale plan
and covers US plates only; set the state with `PLATE_STATE=NY` in `.env` (default CA).
When the plan or key is rejected, the site shows Auto.dev's message and keeps scanning.
A CarsXE provider is also included (`carsxe_key.txt` or `CARSXE_API_KEY`) if you ever
want a free sandbox or Canadian coverage.

## Bad weather and bad cameras

Reads escalate only as far as needed, so good frames stay fast and bad ones get more work:

1. Plain read. A live camera frame with confident reads returns here, in about 5 ms.
2. Tiled read at 1x and 2x (photos), so small plates on distant cars get enough pixels.
3. If any plate is still weak: sharpened, local-contrast, and deblurred variants of the
   image, plus a 3x zoom on each weak plate, with a per-character vote across every read.
4. The plate list repairs what is left: a read that is one character off, or has one
   character missing or extra, is snapped to the only plate on file it fits, and shown as
   a near match with the raw read. A confident read is never snapped (see
   `SNAP_BELOW` in `registry.py`), and an ambiguous read is never guessed.
5. On the live camera, reads are voted across the last few frames so a raindrop that
   hides one character for a frame does not change the displayed plate.

`uv run python scripts/bench_robust.py --robust --tiled` measures all of this against
synthetic rain, fog, blur, noise, darkness, low resolution, and heavy JPEG on the sample
photos. Strong motion blur is the one case that still fails.

## Command line

```bash
uv run platescan photo.jpg another.png
uv run platescan --json photo.jpg
uv run platescan --min-confidence 0.8 photo.jpg
```

## Tests

```bash
uv run pytest
```

`tests/test_engine_integration.py` runs the real models on `samples/car1.png`; the rest use
a fake reader so they run in well under a second.

## Layout

- `platescan/engine.py`: wraps the detector and OCR, returns `PlateRead(text, confidence, box)`.
- `platescan/registry.py`: simulated registry; swap for a real client via the `Registry` protocol.
- `platescan/normalize.py`: cleans OCR output and collapses per-character confidence to one number.
- `platescan/server.py`: FastAPI app with `/scan`, `/history`, `/history.csv`, and the web page.
- `platescan/cli.py`: `platescan` command.
- `platescan/static/index.html`: the web UI.

## Notes

- Confidence is the weakest character in the plate, so 100% means every character was certain.
- The web app only shows plates at 50% confidence or higher. Lower that in `server.py` if you
  want to see shakier reads.
- The OCR model is trained on plates from many countries, so it reads US, EU, and others.

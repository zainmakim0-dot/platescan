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

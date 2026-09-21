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

## Live camera / web app

```bash
uv run platescan-web
```

Open <http://127.0.0.1:8765>. Click **Start camera** (the built-in webcam or an iPhone via
Continuity Camera both work), point it at a plate, and the readout updates several times a
second. You can also drop, paste, or choose a photo. Every plate seen is logged on the right,
with a CSV download.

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
- `platescan/normalize.py`: cleans OCR output and collapses per-character confidence to one number.
- `platescan/server.py`: FastAPI app with `/scan`, `/history`, `/history.csv`, and the web page.
- `platescan/cli.py`: `platescan` command.
- `platescan/static/index.html`: the web UI.

## Notes

- Confidence is the weakest character in the plate, so 100% means every character was certain.
- The web app only shows plates at 50% confidence or higher. Lower that in `server.py` if you
  want to see shakier reads.
- The OCR model is trained on plates from many countries, so it reads US, EU, and others.

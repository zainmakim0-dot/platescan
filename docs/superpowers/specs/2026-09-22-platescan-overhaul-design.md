# Platescan overhaul: design

Date: 2026-09-22. Ask: "Make it 1,000 times better... make every feature better... look at
others and make it as good as them." The user asked not to be quizzed on choices, so every
default below is picked and stated; each one is easy to change later.

## Where it stands (2026-09-22)

Working today: a photo page (drop one photo, numbered boxes, the list's special code,
vehicle info from Auto.dev), a live webcam page (frames posted to `/scan`, votes across
frames, an in-memory log), a parking-lot watcher (one camera, RTSP, or video file), a CLI,
a 10k-plate CSV list with fuzzy snapping, and 65 passing tests.

Problems found while exploring:

1. **CPU burn.** The demo watcher has been using about 750% CPU for 24 hours. It re-reads
   a static scene at full rate with no motion gating, and ONNX threads are uncapped.
2. **Home page button is dead.** The overlay `<canvas>` sits on top of the "Choose photo"
   label, so clicking it does nothing. Only drag, drop, and paste work.
3. **Nothing persists.** The live log is in memory, and lot sightings go to an append-only
   CSV. There are no saved images, no search, and no per-plate history.
4. **Duplicate log rows.** A looping video (or a car that sits all day) is logged again
   every time its track drops for about 6 seconds: 1,765 rows in a day for 10 cars.
5. **The vehicle panel is effectively always empty.** Auto.dev needs a paid plan, and
   every scan shows that notice.
6. **Ontario-only corrections.** The shape correction only knows the list's AAAA-123
   format, hard-coded in `registry.py`.
7. **Three separate pages.** Each copies its own CSS and JS. Fonts come from a CDN, so the
   pages are not offline. The UI is dark-only, with no favicon.
8. **One camera only.** Cameras are started from a CLI flag and cannot be managed from the
   UI.
9. **No alerts.** There is no watchlist, notification, or webhook, although every
   commercial ALPR treats these as table stakes.
10. **Duplicated logic.** Registry matching and vehicle lookups are reimplemented in
    `server.py`, `cli.py`, and `watch.py`.
11. `python-dotenv` is imported but only installed transitively.

## Goals

Match what the leading products do for a single local user (see "Competitive bar"), keep
everything on this Mac with no cloud dependency, and fix every problem above. Success is
measured:

- Accuracy on `bench_robust` and `bench_video` is at least today's figures (82% raw / 86%
  with the list, and 9/10 on each video), with the target above them.
- Watcher CPU on a static scene drops by 80% or more, with no loss of confirmations on the
  three videos.
- Every page loads with zero console errors, works at 390 px and 1440 px widths, and in
  light and dark modes.
- The full test suite passes, and the real model runs in the integration tests.

Non-goals: cloud accounts, multi-user roles, and training our own models. The app also
will not look up owners or any personal information behind a plate. Vehicle attributes
(type, color, make/model) are in scope; driver or owner identity is not.

## Competitive bar

Surveyed: Plate Recognizer (Snapshot, Stream, ParkPow), Rekor Scout, Sighthound ALPR+,
Genetec AutoVu, Frigate 0.16+ LPR, Doubango ultimateALPR, the CodeProject.AI ALPR module,
and ALPR-Database (open source).

**Table stakes, which we lack today and will build:**
- The plate crop as evidence.
- Stored images per event.
- Searchable history, including partial and fuzzy matches.
- Known-plate lists with alerts.
- One event per vehicle pass, not one per frame.
- Multiple cameras.
- Webhook output.
- CSV and JSONL export.
- Retention settings.

**Differentiators we will build:**
- The plate's region or country, with a score.
- Alternative candidate readings.
- Fuzzy watchlist matching (Frigate-style wildcards plus a lookalike distance).
- An allow-list mode ("alert on any plate not on my list", as in Rekor and AutoVu permit
  enforcement).
- Dwell time and live occupancy.
- Direction of travel.
- Vehicle type and colour.
- Per-camera detection zone and minimum plate size.
- A manual-correction loop that exports a labelled dataset (as ALPR-Database does).

**Deliberately skipped:**
- Local make/model recognition. The free models are weak (about 50% top-1) or trained on
  data whose licence is non-commercial or unknown, so the optional online providers stay.
- Speed estimation and redaction.
- Recording vehicles with no readable plate.
- MQTT (webhooks cover Home Assistant).

### Model choices (all MIT or Apache-2.0, all local ONNX)

- **OCR:** `cct-xs-v1-global-model` → **`cct-s-v2-global-model`**.
  - Plate accuracy on the publisher's validation splits: 96.0% → 97.9% (US 90.5% →
    94.6%).
  - It also outputs the plate's country (65 classes, 99.4%). The US is one class, so there
    is no state. Our formats layer adds the province or state guess from the home regions.
  - Confirmed by our own benchmark before switching. If `cct-s` is slower than the live
    budget allows, the `frame` mode uses `cct-xs-v2`.
- **Plate detector:** benchmark `t-384` (current) against `t-512`, `t-640`, and `s-608`
  (mAP50 0.920 / 0.948 / 0.958 / 0.966). Pick the best accuracy per millisecond for each
  mode. The expected result is `t-640` or `s-608` for photos and `t-384` or `t-512` for
  frames.
- **Vehicle detector:** `rf-detr-nano-384-coco` (Apache-2.0, about 120 MB, already
  registered in open-image-models 0.6).
  - It supplies the vehicle box and type: car, truck, bus, motorcycle, bicycle.
  - It downloads lazily on first use and can be switched off in Settings.
  - It runs once per photo, and once per camera track at confirmation, never on every
    frame.
- **Colour:** a local estimator (no model download) on the vehicle box. It takes the body
  region below the windows, masks glass, shadow, and road, clusters in LAB, and maps to
  named colours (white, black, gray, silver, red, blue, green, yellow, orange, brown,
  beige). It is labelled "colour (estimated)" in the UI.
- **Make/model:** Auto.dev or CarsXE, only when a key with a plan is present.

## Architecture

One Python package, one SQLite file, and one single-page web app served by FastAPI. There
is still no build step and no Node.

```
platescan/
  engine.py        detector + OCR + robust ladder (kept; thread caps, model choice)
  formats.py       NEW  plate formats per region: validate, correct, display, candidates
  attrs.py         NEW  vehicle attributes: vehicle box, type, color
  pipeline.py      NEW  one Recognizer used by every entry point: read -> format ->
                        list match -> watchlist -> attributes -> PlateResult
  store.py         NEW  SQLite (WAL): events, cameras, watchlist, alerts, settings; media files
  bus.py           NEW  in-process pub/sub feeding Server-Sent Events
  alerts.py        NEW  watchlist matching + notifiers (SSE, macOS, webhook)
  watch.py         Watcher: motion gating, stationary skip, direction, dwell, visit merge
  cameras.py       NEW  CameraManager: many watchers, started from the DB
  videojobs.py     NEW  uploaded video files processed in the background
  registry.py      plate list (CSV) + mock; format logic moves to formats.py
  vehicle.py       optional online make/model providers (kept, quieter)
  security.py      NEW  LAN access code + cookie; self-signed HTTPS helper
  server.py        app factory + page routes; API split into routers under api/
  api/             scan.py, events.py, cameras.py, watchlist.py, settings.py, stream.py
  cli.py           subcommands: scan (default), search, export, web
  static/          index.html (SPA shell), app.css, app.js, views/*.js, fonts/, icons
```

### Data model (SQLite at `data/platescan.db`)

- `events`: one row per *visit* of a plate to a source. For a photo, that is each plate
  in the photo. For live or camera sources, a continuous presence, merged across short
  gaps. Columns: plate key, display text, raw read, confidence, per-character confidences,
  region, source (`photo|live|camera|video`), camera id, video job id, first/last seen,
  frames, match kind, record id, special code, vehicle type/color/make/model, direction,
  box, frame and crop image paths, `corrected` flag, note.
- `cameras`: name, source (index, URL, or file), enabled, loop, per-camera settings.
- `watchlist`: pattern (`*`/`?` wildcards), label, fuzzy flag, active, created_at.
- `alerts`: event id, watchlist id (null for the "unlisted vehicle" rule), time,
  acknowledged.
- `settings`: key/value JSON.
- Schema version lives in `PRAGMA user_version`, and migrations run on open.
- Images go to `data/media/YYYY-MM-DD/<event>-frame.jpg` (at most 1280 px wide, q80) and
  `<event>-plate.jpg` (the plate crop, upscaled to at least 240 px wide). A retention
  janitor deletes events and their media after N days (default 30), hourly.
- `data/platescan.db*` and `data/media/` are git-ignored.

### Recognition pipeline

`Recognizer.analyze(image, mode)` returns `PlateResult`s. It is the only path the web app,
watcher, video jobs, and CLI use. The mode is `photo` (tiled + robust), `frame` (fast
live path), or `crop` (already zoomed). Steps:

1. `engine.read` (existing ladder), with ONNX intra-op threads capped (default 2 per
   session).
2. `formats.resolve(read)`: pick the best format among the user's home regions. It applies
   lookalike fixes only where the format demands a letter or digit. It produces display
   text (`AXJL-595`), the region, and ranked alternative candidates built from
   low-confidence characters and their lookalikes.
3. List match (exact / corrected / near), as today, but it consumes the candidates.
4. Watchlist check, which produces alerts.
5. Attributes: the vehicle box that contains the plate, the vehicle type, and a color
   estimate. Photos compute these always. Camera and live sources compute them once per
   track, at confirmation.
6. Result: the read plus crop bytes for saving, and everything above as JSON.

### Camera watcher

- **Motion gate:** compare a 160 px grayscale version of each frame with a running
  background. When nothing moved and every track is confirmed, skip OCR and just refresh
  `last_seen`. Re-verify with a full read every 5 seconds.
- **Frame rate and threads:** default 8 fps per camera, with ONNX threads capped.
- **One event per visit:** the same plate at the same camera within `revisit_gap`
  (default 10 minutes) of its last sighting updates the same event instead of adding a
  row. This fixes the 1,765-row log.
- **Direction:** growing box = approaching, shrinking = leaving, otherwise
  left-to-right or right-to-left by centroid drift, and "parked" when stationary for over
  30 seconds.
- **Dwell:** events carry first and last seen. The camera view lists "in view now" with
  a live timer.
- **Evidence:** the best-confidence frame of each track is saved as the event's frame and
  crop.
- **Streaming:** frames stream as MJPEG (`/api/cameras/{id}/stream.mjpg`), and state is
  pushed over SSE.
- **CameraManager:** reads cameras from the DB and runs one watcher thread (with its own
  reader) per enabled camera. Cameras can be added, tested, started, stopped, and removed
  from the UI. The old `--camera` flag registers or updates a camera row.

### Alerts

- **Watchlist rules:**
  - A `*`/`?` pattern against the plate key.
  - Fuzzy (default on): also a one-character lookalike difference when that character's
    confidence is below 0.95.
  - An optional "not on my list" rule (default off) for permit-style lots.
- **Notifiers**, each switchable in Settings:
  - In-app toast plus chime over SSE (always on).
  - Browser notification (asks permission on first enable).
  - macOS notification through `osascript` (default on).
  - Webhook POST of the event JSON (optional URL, with a "send test" button).
- A notifier failure is logged and never breaks the read loop.

### Web app

- **Shell:** one `index.html`, History-API routing, and view modules with mount/unmount.
  - Desktop: left sidebar. Phone: bottom tab bar.
  - Global parts: a plate search (⌘K / `/`), SSE connection status, alert toasts, and a
    light/dark theme that follows the system, with a toggle.
  - Fonts are vendored into `static/fonts/`, so the app works offline.
- **Overview:**
  - Tiles: plates today, unique plates, on-list share, open alerts.
  - A reads-per-hour chart (hand-built SVG) for 24 hours or 7 days.
  - Camera tiles with live thumbnails, a recent-events feed with plate crops, and open
    alerts.
- **Scan:** drop, paste, or pick many photos, or a video.
  - Photos show numbered boxes. Clicking a box or a row zooms that plate.
  - Each result card shows:
    - The plate crop next to the read.
    - Per-character confidence: shaky characters are underlined.
    - A region badge and the vehicle type with a color swatch.
    - List status: the special code, a near-match explanation, or "not on list".
    - Any watchlist hit and the alternative candidates.
    - Actions: copy, correct, watch, and open the plate's history.
  - Batches show a thumbnail strip with per-photo counts.
  - Videos show a progress bar, then a timeline of plates with timestamps and thumbnails.
- **Live:** the webcam page, improved.
  - Adaptive frame rate (the next frame is sent when the previous one returns).
  - A new-plate flash and chime, and confirmed plates saved as events with crops.
  - Alert banners and a camera picker.
- **Cameras:** a grid of cards, each with an MJPEG view, status, fps, and ms per frame.
  - A per-card "in view now" list with dwell timers, plus recent sightings.
  - An "Add camera" dialog with a connection test.
- **Plates (search):**
  - Wildcard search, an optional lookalike toggle, date presets and custom ranges, and
    filters for source, camera, list status, and alerts only.
  - A table with crop thumbnails, pagination, and CSV export of the current filter.
  - The plate detail view shows:
    - Stats: visits, first and last seen, average dwell, cameras.
    - The list record, the sighting timeline with images, notes, a watch toggle, and a
      "correct this read" action.
- **Watchlist:** rules with hit counts and last hit, plus alert history with
  acknowledgement.
- **Settings:**
  - Recognition: home regions, minimum confidence, photo effort.
  - Storage: save images, retention days, database size, delete all.
  - Notifications, plus the plate list (count, replace by CSV upload).
  - Vehicle lookup provider status, shown once here instead of on every scan.
  - LAN access: access code and QR code.
  - About: models and versions.

### Security and LAN use

- The default bind stays 127.0.0.1, with no login.
- With `--host 0.0.0.0`, an access code is required from every non-loopback client. It
  is generated once, stored in settings, printed at startup, and shown in Settings. The
  code sets an HMAC-signed cookie.
- `--https` creates a self-signed certificate with the system `openssl` in `data/tls/`.
  Phones need HTTPS for the camera: the browser shows a one-time warning, and then the
  Live page works on a phone. Settings shows a QR code for the phone URL.
- Uploads are capped at 25 MB for images and 500 MB for videos. Decoding errors return
  400. Webhook URLs must be http or https.

### CLI

- `platescan scan PATH...` takes files, folders, and video files. `platescan photo.jpg`
  keeps working, because `scan` is the default subcommand. Options: `--json`, `--csv`,
  and `--save` (write events to the DB).
- `platescan search PATTERN [--since 24h] [--camera NAME]`.
- `platescan export [--since 7d] > out.csv`.
- `platescan web` is the same as `platescan-web`, which stays.

## Error handling

- A camera that fails to open or drops is retried with backoff. Its state shows the last
  error and the next retry time.
- The DB is opened in WAL mode with one writer lock, and writes are small. A failure to
  save media still records the event (without images) and logs a warning.
- Online vehicle lookups are off unless a key exists. A plan or key error disables the
  provider for the rest of the session and shows once in Settings.
- Video jobs report `failed` with the reason. A partially processed video keeps the events
  it already found.

## Testing

- **Unit:** formats (validate, correct, display, candidates), store (CRUD, migrations,
  retention), watchlist matching, bus, direction and dwell, motion gate, color naming,
  visit merge, security (code, cookie, loopback exemption).
- **API:** a FastAPI TestClient with a fake reader covering every endpoint, including the
  SSE handshake and CSV export.
- **Integration:** the real model on `samples/car1.png` and `samples/ten_cars.jpg` through
  the pipeline.
- **Benchmarks:** `bench_robust` and `bench_video` before and after. `bench_video` gains a
  CPU-time column. Results go in the README.
- **UI:** a Playwright walk-through of every page at 1440 px and 390 px, in light and dark
  modes, with zero console errors. It covers photo scan, batch, video job, search, plate
  detail, watchlist alert end-to-end (a watched plate in the demo video raises a toast),
  and settings.

## Research notes

- The installed packages are the latest on PyPI: fast-alpr 0.4.0, fast-plate-ocr 1.1.0,
  open-image-models 0.6.0.
- The v2 OCR models fill `OcrResult.region` / `region_confidence` automatically. The v1
  models have no region output.
- Frigate's known-plate model (wildcard, regex, `match_distance`) and Plate Recognizer
  Stream's one-event-per-vehicle rule (`memory_decay`, `max_prediction_delay`) informed
  the watchlist and visit-merge designs.
- Sources: PyPI; the fast-plate-ocr model zoo and release val results; the
  open-image-models hub; Plate Recognizer API, Stream, and ParkPow docs; Rekor Scout docs;
  Sighthound; Genetec 2025 AutoVu press; Frigate LPR docs; Doubango docs; ALPR-Database.

## Additions from the research (folded into the sections above)

- **Per-camera settings:** a detection zone (a rectangle drawn on the camera preview) and
  a minimum plate width in pixels.
- **Live occupancy:** the "in view now" count per camera, shown on Overview.
- **Corrections dataset:** every human correction keeps its crop.
  `GET /api/export/corrections.zip` returns the crops plus a `labels.csv`, ready for
  fine-tuning fast-plate-ocr.
- **JSONL export** alongside CSV.

# platescan

Reads license plates from photos, videos, and cameras on your Mac, and keeps a searchable
history with the picture behind every read. It watches any number of cameras, logs one
visit per car, and alerts you when a plate you care about turns up.

Everything runs on this Mac: a small plate detector, an OCR model, and a vehicle detector,
all on ONNX, with the plate detector on CoreML. There is no account and no cloud service.
Only two things ever leave the Mac, and only if you set them up: a webhook, and an online
make/model lookup.

## Setup

```bash
cd ~/platescan
uv sync
```

The plate models (about 16 MB) download into `~/.cache` the first time they are needed. The
vehicle detector (about 115 MB) downloads the first time a photo or a camera finds a plate.
Before loading a model file, platescan checks its SHA-256 against the one pinned in
`platescan/models.py` (the files the accuracy figures were measured with). If a file doesn't
match, platescan refuses to load it and names the file. Delete that file and it downloads
again. `PLATESCAN_SKIP_MODEL_HASH=1` turns the check off, for trying other models in
development (the `scripts/bench_*` runs that compare unpinned models need it).

## Run

```bash
uv run platescan-web
```

Open <http://127.0.0.1:8765>. The first time, platescan asks you to create the administrator
account (at `/setup`, which only a browser on this Mac can open) and to accept the terms of
use. After that everyone signs in with their own account, on this Mac too, and says why they
are opening platescan (the **reason for access**, kept in the audit log). By default only this
Mac can use it: the server listens on 127.0.0.1 and only answers requests addressed to
`localhost` or `127.0.0.1`. A name like `mymac.local` gets a 403.

| flag | what it does |
|---|---|
| `--port N` | listen on another port (default 8765) |
| `--camera SOURCE` | add a camera, or turn on the one with that source: a USB index (`0`), an RTSP or HTTP URL, or a video file (saved as an absolute path) |
| `--loop` | with `--camera` and a video file: play it in a loop |
| `--host 0.0.0.0` | let phones and other computers on your network connect; they sign in with their accounts |
| `--https` | serve HTTPS with a self-signed certificate; phone browsers need it for the camera |
| `--cert PATH --key PATH` | serve HTTPS with your own certificate and key (PEM) instead of the self-signed one |
| `--insecure-http` | allow `--host 0.0.0.0` without HTTPS (not recommended: passwords and plates cross the network unencrypted) |
| `--data DIR` | keep the data somewhere else (see Data and privacy); `PLATESCAN_DATA=DIR` does the same |
| `--log-file PATH` | also write the log to PATH, rotated at 10 MB with 5 old files kept |
| `--allow-host NAME` | also answer at NAME, for example a tunnel's host name (repeatable; needs `--host 0.0.0.0`) |

```bash
uv run platescan-web --camera 0                                     # USB webcam
uv run platescan-web --camera rtsp://user:pass@192.168.1.20/stream  # IP camera
uv run platescan-web --camera samples/lot.mp4 --loop                # demo video
```

A camera added with `--camera` is saved, so the next start runs it without the flag. You can
also add, change, and remove cameras on the Cameras page.

`--host 0.0.0.0` needs `--https` or `--cert`/`--key`; without either, platescan exits with an
error unless you add `--insecure-http`.

### Run it in the background

```bash
uv run platescan service install                       # same flags as above: --host, --port, --https, --cert, --key, --insecure-http
uv run platescan service status
uv run platescan service uninstall
```

`install` adds a LaunchAgent (`~/Library/LaunchAgents/com.platescan.web.plist`) that starts
platescan when you log in and restarts it if it stops. It runs under `caffeinate`, so the Mac
doesn't idle-sleep while platescan is watching cameras, and logs to
`~/Library/Logs/platescan/platescan.log`. The data folder is fixed when you install, so pass
`--data DIR` before `service` to use another one (`platescan --data DIR service install`).
Installing again replaces the agent. `status` says whether it is installed and loaded, and the
process id while it runs.

### Use it on your phone

```bash
uv run platescan-web --host 0.0.0.0 --https
```

1. The terminal prints this Mac's network addresses. **Settings → Use on your phone** shows
   the same, with a QR code for the first address.
2. Open the address on the phone. The phone warns once that the certificate is
   self-signed. That is expected on your own network; continue past it.
3. Sign in with your username, password and reason for access. The phone stays signed in for
   up to 7 days (12 hours without use ends it sooner).

The Live page can then use the phone's back camera. Without `--https`, phone browsers block
the camera. (`--new-code` and the shared access code are gone: give each person an account.)

In this mode platescan answers only at this Mac's own names: its network addresses,
`<name>.local`, and loopback. `--allow-host NAME` adds a name (a tunnel, or your own DNS
name); it only works with `--host 0.0.0.0`, since otherwise the server listens on this Mac only.

### Accounts and roles

- **Viewer**: the overview, live view, cameras, plate search and plate pages, alerts.
- **Operator**: a viewer who can also scan photos and videos, use live scanning, correct and
  note reads, acknowledge alerts, and edit the watchlist.
- **Administrator**: everything, including settings, cameras, users, the audit log, exports
  (each needs a reason), deletes, the plate list, and the test alert.

The API enforces these roles. Passwords are at least 12 characters, stored as scrypt hashes.
Sign-in allows 10 tries per address (an IPv6 /64 counts as one) every 5 minutes, and 10 wrong
passwords for one account in 15 minutes lock it for 15 minutes. Changing someone's role or
password, or disabling them, signs them out everywhere. platescan always keeps at least one
active administrator.

```bash
uv run platescan users add sam --role operator      # asks for the password twice
uv run platescan users list
uv run platescan users set-role sam viewer
uv run platescan users reset-password sam           # also: --password-stdin for scripts
uv run platescan users disable sam                  # and: users enable sam
```

### Audit log

Every sign-in (and failed sign-in), sign-out, change of reason for access, plate search, plate
page and read viewed, correction, note, deletion, export (with its reason), watchlist change,
alert acknowledgement, settings change (the names of the settings, never their values), camera
change, user change, plate list import, delete-all and test alert is recorded with who, when,
from which address, and why. The same search repeated within 10 seconds is one row; opening
the history unfiltered or a camera's recent reads is not a search. The CLI's `search` and
`export` are recorded as `cli:<your macOS user>`.

Each row's hash covers the previous row's, so an edited or deleted row is found by
`GET /api/audit/verify`. The log is kept for **audit_retention_days** (730 by default, 365 to
3650), separately from plate history; pruning keeps the chain verifiable.

## Pages

- **Overview.** For the last 24 hours, 7 days, or 30 days: plates read, different plates,
  how many were on your list, and open alerts. A reads-over-time chart, the most-seen plates,
  the latest reads as they happen, open alerts, and a still from each camera.
- **Scan.** Drop, paste, or choose photos (one or a batch) or a video. Every plate is read,
  numbered on the photo, and saved to your history with its crop. Each result shows the crop;
  the read, with a line under it that breaks into dashes under characters the reader was less
  than 95% sure of (red under 80%); the region; the vehicle type and estimated colour; whether
  it is on your list, with its special code; any watchlist hit; and other likely readings
  ("Could also be"). With a vehicle lookup set up, it also shows the make and model. From
  there you can copy, correct, or watch it, or open its history. A video is read in the
  background: you see a progress bar, then each plate with its time in the clip. Photos can be
  up to 25 MB, videos up to 500 MB.
- **Live.** Reads plates from this computer's camera, or a phone's, while the page is open.
  The next frame goes as soon as the last one is read, so the rate adapts to the Mac. A plate
  is confirmed after three agreeing frames, saved with its crop, and listed beside the picture.
- **Cameras.** One panel per camera: the live picture with boxes, what is in view now with a
  time-in-view timer, the last five visits, and Edit, Stop or Start, and Remove. **Add
  camera** tests the connection first.
- **Plates.** Every sighting, searchable by plate or pattern (`*` for any run of characters,
  `?` for one), optionally with lookalikes (O/0, B/8, S/5, and so on), and filtered by time,
  source, camera, list status, and alerts. 50 to a page; download the current filter as CSV
  or JSONL. Click a plate for its page: first and last seen, visits, average time in view,
  cameras, its list record and watch rules, and a timeline of every sighting with its frame
  and crop. There you can correct a read, add a note, or delete it.
- **Watchlist.** The plates and patterns you want to hear about, the "Alert on any plate not
  on my list" switch, hit counts, and the alert history with photos.
- **Settings.** Home regions, minimum confidence, and vehicle type and colour on or off; the
  visit gap; saving photos, how long to keep history, storage used, and **Delete all
  history**; notifications and the webhook, with a test button; **Use on your phone**; your
  plate list (replace it with a CSV); vehicle lookup status; exports; and the model versions.

Search from any page with ⌘K or `/`. The theme follows the system; the button at the top
switches it. On a phone the menu moves to a tab bar at the bottom.

It looks like a native Mac app: white or black, soft grey and one blue, set in the system
font, with a sidebar like Finder's and grouped lists like System Settings. Green, orange and
red appear only as status; the photos and plates are the colour. Motion is quiet and only
answers something that happened: a read fades in, its boxes settle onto the plates, numbers
count up, and new rows tint briefly. If your system asks for reduced motion, every page shows
its final state at once and nothing loops. Screenshots of every page, in
both themes, are in `docs/screenshots/`.

Set your **home regions** first. Plates are formatted and repaired with those regions' plate
shapes (a digit where the shape needs a letter becomes the lookalike letter, and so on). The
default is Ontario.

## Cameras

A camera is a USB index (`0` is usually the built-in one), an RTSP or HTTP stream URL, or a
video file. Each enabled camera runs its own watcher at up to 8 frames a second. A stream that
drops is reopened after 1 second, then 2, 4, and so on up to 30, and the panel shows the error
meanwhile. Frames under 900 px on their long side are read at twice the size.

Under **Edit** each camera has:

- **Detection zone.** Drag a rectangle on the picture; only plates whose centre is inside it
  count. With the keyboard, Enter draws a zone, the arrow keys move it, and Shift with the
  arrow keys resizes it.
- **Minimum plate width.** Plates narrower than this many pixels are ignored (0 reads every
  size).
- **Frames per second** (1 to 30) and **Loop** (for video files).

**Visits.** A plate is confirmed once 3 of its last 12 reads agree and the voted read is
either at least 60% sure or a plate on your list. Confirmation makes one event, with
the best frame and its plate crop kept as evidence. While the plate stays in view, the
event's last-seen time keeps moving, so its dwell time is how long the car was there. A plate
that comes back to the same camera within the visit gap (10 minutes by default, in Settings)
continues the same event instead of adding a row. Each visit gets a direction: approaching
(the plate grows), leaving (it shrinks), left to right, right to left, or parked (in view for
30 seconds without moving).

**The motion gate.** Before reading a frame, the watcher compares a small grayscale copy
(160 px wide) with a running background. When less than 1% of it changed and every plate in
view is settled, it skips the read. Parked cars stay in view and get a full read every 5
seconds; a car that two of those reads in a row don't find is let go. On the demo parking lot
this skips 85% of frames, and the watcher uses 0.29 to 0.43 CPU seconds per second of video,
against 6.1 to 9.4 before the overhaul (over 93% less). The cost: a plate the reader can
barely make out, on a scene where nothing moves, confirms more slowly than before, because
only the 5-second reads come (see Limits). A moving camera, like a dashcam, never skips a
frame; there the new watcher uses 35% to 55% of the old CPU.

## Alerts

Add rules on the Watchlist page, or with **Watch** on any read or plate page.

- **Patterns.** `AXJL595` matches that plate exactly. `AXJL*` matches any plate that starts
  with AXJL, and `?` stands for one character. Dashes and spaces don't matter.
- **Lookalikes** (on by default for each rule). A rule without wildcards also fires, as a
  "Possible match", on a read of the same length that differs in one character, when that
  character is a lookalike (0/O, 8/B, 5/S, 1/I, and so on) or the reader was less than 90%
  sure of it. Any rule also fires as a possible match when one of the read's other likely
  readings matches it.
- **Not on my list.** One switch: alert on every plate that is not on your plate list, for a
  lot where only listed vehicles belong. It is off by default. With an empty list, every read
  would alert.

Each rule alerts once per event. For a camera, that is once per visit, at confirmation, so a
rule you add while a car is in view fires on its next visit.

Where alerts go:

- **In the app**, always: a banner on every open page, and a chime (**Settings → Sound**).
- **macOS Notification Centre** on the Mac running platescan (on by default).
- **Browser notifications** (off by default). An administrator's **Settings → Allow browser
  notifications** only allows them; then anyone signed in, whatever their role, turns on
  **Notifications in this browser** for their own browser (the browser asks permission then).
  Each browser and device chooses for itself.
- **A webhook**: an HTTP POST of JSON to the address in Settings, for either only alerts or
  every read. **Send test alert** tries every channel that is on.

A failed notification is logged and never stops reading. Webhook posts are queued on disk
and retried with backoff (10 s, 20 s, ... up to an hour apart) for a day.

**Verify before acting.** Every alert is an unverified machine read, and says so everywhere
it goes (the app, macOS, the webhook, the API): "Unverified machine read — compare the photo
with the plate before acting." Answering an alert (`POST /api/alerts/ack`) records what the
person found: `confirmed` (they compared the photo and it matches), `misread` or
`dismissed`, with who answered and when, in the alert and the audit log.

**Camera offline.** A camera that has been failing for 2 minutes raises one "Camera offline"
notification (macOS, the webhook, the app's live stream) per outage, and "Camera back online"
when it recovers. These are logged, not audited. The webhook gets
`{"type": "camera_offline" | "camera_online", "camera": {"id", "name", ...}, "since": ...}`.

**Heartbeat.** Set `heartbeat_minutes` (1 to 1440; 0, the default, is off) and the webhook
receives `{"type": "heartbeat", "site": <operator name>, "at": ..., "cameras": [...]}` that
often, so a monitor elsewhere notices when the site goes quiet.

The webhook body for an alert looks like this. `reason` is `watchlist`, `watchlist-possible`,
or `unlisted` (then `watch_id` is null), and the title starts with "Possible match:" for a
lookalike hit. `event` is the whole event, as `GET /api/events/{id}` returns it (shortened
here). `verified` is always false: the alert is a machine read until a person checks it. `frame_url` and `crop_url` are relative `/media/...` paths on this Mac, not full
addresses. With `--host 0.0.0.0` they also need the sign-in cookie, so a webhook receiver
elsewhere can't fetch the pictures. It gets the plate text and the other details only.

```json
{
  "title": "Plate alert: AXJL-595",
  "body": "Stolen. Unverified machine read — compare the photo with the plate before acting.",
  "alert": {"id": 1, "event_id": 1, "watch_id": 1, "reason": "watchlist", "label": "Stolen",
            "plate": "AXJL595", "display": "AXJL-595", "verified": false, "notice": "Unverified machine read — ..."},
  "event": {"id": 1, "plate": "AXJL595", "display": "AXJL-595", "read": "AXJL595",
            "confidence": 0.97, "chars": [0.99, 0.98, 0.99, 0.97, 0.99, 0.98, 0.99],
            "region": "CA-ON", "region_name": "Ontario", "source": "photo", "camera_id": null,
            "first_seen": 1790134951.56, "last_seen": 1790134951.56, "dwell": 0.0,
            "match_kind": "exact", "record_id": "00440", "special_code": "84CRO",
            "vehicle_type": null, "vehicle_color": "gray", "direction": null,
            "box": [10, 10, 90, 34], "frame_url": "/media/2026-09-22/1-frame.jpg",
            "crop_url": "/media/2026-09-22/1-plate.jpg"},
  "watch_id": 1,
  "verified": false,
  "notice": "Unverified machine read — compare the photo with the plate before acting."
}
```

With "every read", each new read or visit also posts `{"title": "Plate new: AXJL-595",
"body": "camera", "event": {...}, "kind": "new"}`, and so does each change to one (a return
within the visit gap, the car leaving, a correction) with `"kind": "update"`. The test
button posts `{"title": "platescan test", "body": "If you can read this, alerts reach you.",
"test": true, "time": ...}`.

## Accuracy

Measured before (branch `main`) and after the overhaul on an M4 Mac. `docs/results.md` has
every table, the miss lists, and the exact commands.

| test | before | after |
|---|---|---|
| Real photos on the Scan page, US (222 photos) | 186 (84%) | 198 (89%) |
| Real photos on the Scan page, EU (108 photos) | 100 (93%) | 101 (94%) |
| Real photos, one plain read with the camera model, US | 182 (82%) | 185 (83%) |
| Real photos, one plain read with the camera model, EU | 101 (94%) | 101 (94%) |
| Synthetic rain, fog, blur, and so on (176 plates): read right | 127 (72%) | 128 (73%) |
| The same, after the plate list's repair | 141 (80%) | 135 (77%) |
| Demo videos (`lot`, `driving`, `driving_night`): plates confirmed | 9/10 each | 9/10 each |
| Camera CPU on the static demo lot (CPU s per video s) | 6.1 to 9.4 | 0.29 to 0.43 |

- The real photos are the OpenALPR end-to-end benchmark. Seven of the EU labels have the
  letter O where the plate shows the digit 0, so about 101 of 108 is the best possible EU score.
- The synthetic set got worse with the plate list: the new photo model reads strong motion
  blur less well (all 6 lost plates are in the motion-blur cases).
- On the videos, `AXJL555` is missed before and after, and on `lot.mp4` it is read as
  `AXJL595` and matched to that plate on the list.

To rerun them, fetch the real photos first. They are AGPL, for benchmarking only, so they
are not in the repo; they go in `data/bench/`, which git ignores:

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/openalpr/benchmarks.git data/bench/openalpr
git -C data/bench/openalpr sparse-checkout set endtoend/us endtoend/eu
```

Then:

```bash
uv run python scripts/bench_real.py --mode photo --show-misses     # real photos, Scan page
uv run python scripts/bench_real.py --pairs yolo-v9-t-384-license-plate-end2end:cct-xs-v2-global-model  # one plain read
uv run python scripts/bench_models.py --photo-only --pairs yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model  # synthetic
uv run python scripts/bench_video.py                               # the three demo videos
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish  # camera CPU
```

`scripts/bench_robust.py --robust --tiled` runs the same synthetic set with the photo reader.
`scripts/make_videos.py` rebuilds the demo videos from `samples/ten_cars.jpg`.
`scripts/bench_video.py --old DIR` drives the old watcher from a `git archive main platescan`
extracted into DIR.

## Command line

```bash
uv run platescan photo.jpg                           # same as: platescan scan photo.jpg
uv run platescan scan ~/Pictures/lot clip.mp4 --csv > reads.csv
uv run platescan scan --json --save photo.jpg
uv run platescan search 'AXJL*' --since 30d --reason "Gate incident 14"
uv run platescan search ABC123 --lookalike --camera "Front gate" --reason "Tow request"
uv run platescan export --since all --format jsonl -o history.jsonl --reason "Monthly report"
uv run platescan web --host 0.0.0.0 --https         # same as platescan-web
```

```
samples/ten_cars.jpg  LVJY-164  100% sure  id 04685  special code EFSSS  gray car  [Ontario]
samples/ten_cars.jpg  AXJL-555  100% sure  not on list  blue car  [Ontario]
```

- `scan` takes photos, videos (mp4, mov, m4v, avi, mkv), and folders (searched all the way
  down). Photos get the same read as the Scan page; `--fast` does one plain read instead. A
  video goes through the camera tracker and prints one line per vehicle with its time in the
  clip. Output is one line per plate, `--json` (one object per file), or `--csv`.
- Without `--save`, `scan` writes nothing and sends no alerts. With it, reads go to your
  history and alerts fire as in the app.
- `--min-confidence X` (0 to 1) works differently for photos and videos. For photos it can
  only raise the bar: reads below the **Minimum confidence** setting (50% by default) are
  already dropped. For videos it replaces the tracker's confirmation threshold (60% by
  default), so it can also lower it, down to the camera reader's own floor of 30%.
- `search` matches a pattern (`*`, `?`; plain text matches anywhere in the plate) in the last
  `--since 24h|7d|30d|all` (default 7d), optionally `--camera NAME`, `--lookalike`, and
  `--limit N` (default 50).
- `export` writes your history as CSV (default) or `--format jsonl`, to stdout or `-o FILE`,
  for `--since` (default 7d).
- `search` and `export` need `--reason`; both are written to the audit log.
- `users` manages accounts (see Accounts and roles).
- `service` runs the web app in the background (see Run it in the background).
- A leading `--data DIR` (`platescan --data DIR search …`) works for every command.
- `platescan --help` and `platescan <command> --help` list everything.

## API

The web app is a JSON API under `/api`. Open <http://127.0.0.1:8765/docs> for the OpenAPI page
with every parameter. Scripts on this Mac (curl and the like) can call it directly.

| endpoint | what it does |
|---|---|
| `POST /api/scan?save=true` | read the photo in form field `image` (up to 25 MB); `save` keeps it in history |
| `POST /scan` | the old endpoint, for scripts: the same read, never saved |
| `POST /api/live/{session}` | one frame from a browser camera (form field `image`) |
| `GET /api/events` | sightings: `q`, `lookalike`, `since`, `until`, `source`, `camera_id`, `listed`, `alerts_only`, `hold=1` (only reads on legal hold), `limit`, `offset` |
| `GET /api/events.csv`, `GET /api/events.jsonl` | the same filters, as a download |
| `GET`, `PATCH`, `DELETE /api/events/{id}` | one sighting; PATCH takes `plate` (a correction) and `note`, and from an administrator `hold` with a `reason`; DELETE of a held sighting is 409 |
| `GET /api/plates/{plate}` | everything about one plate, even one never seen |
| `GET /api/plates/{plate}/export.zip?reason=…` | an access request: every sighting of that plate (read as it, or corrected to or away from it) as JSON, with the plate crops (not the whole pictures, which show other people's plates) and a README (administrators) |
| `DELETE /api/plates/{plate}?reason=…` | a deletion request: every sighting not on hold, with its alerts and photos; returns `{deleted, held_back}` (administrators) |
| `GET /api/stats?range=24h\|7d\|30d` | counts and the reads-over-time series |
| `GET /api/export/corrections.zip` | your corrected crops with a `labels.csv`, for training an OCR |
| `GET`, `POST /api/cameras`; `GET`, `PATCH`, `DELETE /api/cameras/{id}` | cameras (`name`, `source`, `enabled`, `loop`, `config`: `zone`, `min_plate_px`, `max_fps`) |
| `POST /api/cameras/probe` | test a source |
| `GET /api/cameras/{id}/frame.jpg`, `GET /api/cameras/{id}/stream.mjpg` | the latest picture, or the MJPEG stream |
| `GET`, `POST /api/videos`; `GET`, `DELETE /api/videos/{id}` | video jobs (form field `video`, up to 500 MB); DELETE cancels |
| `GET`, `POST /api/watchlist`; `PATCH`, `DELETE /api/watchlist/{id}` | watch rules (`pattern`, `label`, `fuzzy`, `active`); POST with a pattern that has a rule returns that rule, turned back on |
| `GET /api/alerts?open=true&plate=KEY`, `POST /api/alerts/ack` | alerts (`plate` narrows them to one plate); ack takes `{"id": n, "outcome": "confirmed" \| "misread" \| "dismissed"}` for one alert, or `{"outcome": "dismissed", "ids": [...]}` to dismiss the open alerts among those ids (only dismissed; alerts not named stay open) |
| `GET`, `PATCH /api/settings` | settings, storage used, the region list, and the vehicle lookup (`provider`, and `error` once the provider refuses the key) |
| `GET`, `POST /api/list` | the plate list; POST replaces it with the CSV in form field `file` |
| `POST /api/notify/test` | send a test alert |
| `GET /api/lan` | phone addresses and QR code (LAN mode only) |
| `DELETE /api/data` | delete all history except sightings on hold; returns `{ok, held_kept}` |
| `GET /api/compliance` | the jurisdiction's rules, the compliance checklist and the jurisdiction list (administrators) |
| `GET /privacy`, `GET /signage` | the public privacy policy; printable signs (administrators) |
| `GET /api/stream` | Server-Sent Events: new and updated events, alerts, settings changes |
| `GET /api/health` | version and models (open without signing in) |
| `GET /api/me`; `POST /api/me/purpose`, `POST /api/me/password` | who is signed in, their role and reason for access; change the reason (`{"purpose"}`) or their password (`{"current", "new"}`) |
| `GET`, `POST /api/users`; `PATCH`, `DELETE /api/users/{id}` | accounts, administrators only (`username`, `password`, `role`; PATCH `role`, `active`, `password`) |
| `GET /api/audit`, `GET /api/audit.csv?reason=…`, `GET /api/audit/verify` | the audit log, administrators only (filters `user`, `action`, `since`, `until`, `q`) |
| `POST /login`, `POST /logout` | sign in (form fields `username`, `password`, `purpose`, `purpose_other`, `next`) and out |

Every route but `/login`, `/setup`, `/logout`, `/privacy`, `/api/health` and `/static/` needs
a signed-in session (cookie `ps_session`): without one the API answers 401, and a role too low
for the route gets 403. `/api/events.csv`, `/api/events.jsonl` and
`/api/export/corrections.zip` are for administrators and need `?reason=` (up to 200
characters).

Request bodies are JSON (`Content-Type: application/json`) except the uploads.

## Compliance

*Not legal advice.* [docs/compliance/](docs/compliance/README.md) has the research, templates
and a pre-deployment checklist. In the app (administrators, `PATCH /api/settings`):

- **Operator and jurisdiction.** `operator_name`, `operator_contact`, `operator_website`
  (optional), `jurisdiction` (a code from `platescan/compliance.py`: US states with their own
  rules, `US-other`, Canadian provinces, `EU`, `UK`, `other`), `sharing_statement`,
  `signage_confirmed`. The rules are a summary as of 2026-10-03.
- **Checklist.** `GET /api/compliance` checks each item (ok, warn or fail, with what to do):
  an administrator exists, operator name and contact, jurisdiction, the privacy page's
  fields, retention within the jurisdiction's limit, signs confirmed, HTTPS in LAN mode,
  FileVault, and whether a webhook or vehicle lookup sends data off the Mac. Choosing a
  jurisdiction never changes retention by itself; the checklist flags it.
- **Blocked jurisdictions** (New Hampshire, Maine, Vermont). Cameras don't start, and turning
  one on is refused (409); photo scans still work. An administrator with legal advice that
  the use is lawful can set `blocked_override` with a `blocked_override_reason`, which is
  audited.
- **Privacy policy** at `/privacy`: public, no sign-in, written from Settings (purposes, who
  may access, training, the audit log, sharing, accuracy, security, retention and holds, how
  to ask for access or deletion). Until the operator name is filled in it says the policy is
  not set up yet.
- **Signs** at `/signage`: printable text for the US, Canada (English and French; French
  first in Quebec) or the UK/EU, by jurisdiction.
- **Legal hold.** An administrator can hold a sighting (`PATCH /api/events/{id}` with
  `{"hold": true, "reason": "..."}`). Held sightings survive retention, the storage cap, a
  deletion request and **Delete all history** until the hold is lifted (with a reason too).
- **Access and deletion requests** for one plate: export everything as a zip, or delete every
  sighting not on hold. Both need a reason and are audited.

## Data and privacy

Everything platescan keeps is in one data folder: `--data DIR`, else `$PLATESCAN_DATA`, else
`data/` when run from a source checkout (as here), else `~/Library/Application
Support/platescan`. The web app prints which one it uses at start. In a checkout, git ignores
the database, the photos, uploads, and certificates:

- `data/platescan.db` (SQLite): sightings, cameras, the watchlist, alerts, video jobs, and
  settings (including the webhook address), user accounts (scrypt password hashes), sign-in
  sessions (only a hash of each cookie), and the audit log.
- `data/media/<date>/`: for each sighting, the frame (at most 1280 px wide) and the plate
  crop. Turn off **Save photos with each read** to keep neither.
- `data/uploads/`: an uploaded video while it is read. It is deleted when the job ends, or at
  the next start if platescan stopped first.
- `data/tls/`: the HTTPS certificate and key.
- `data/plates.csv`: your plate list (`id`, `plate`, `special_code`). `data/sightings.csv` is
  the old version's log; the app no longer writes it.

Sightings older than **Keep history for** (30 days by default; 0 keeps everything) are deleted
with their photos and alerts; the check runs at start and then every hour. **Delete all
history** (type DELETE to confirm) removes every sighting, photo, alert, and video job, except
sightings on legal hold, and keeps your watchlist, plate list, cameras, and settings.

Photos and history together are capped at **max_storage_gb** (20 GB by default; 0 means no
cap; set it with `PATCH /api/settings`). Past the cap, the oldest sightings go first, with their
photos and alerts. Sightings on hold are never deleted by the cap or by **Keep history for**,
though they still take up space. When the disk has less than 2 GB free, reads are still saved
but without photos, and the log says so (at most once an hour).

Nothing leaves the Mac except:

- the webhook, if you set an address;
- the vehicle lookup, if you add a key: each plate read on the Scan page is sent to Auto.dev
  or CarsXE, with `PLATE_STATE` (default CA) and, for CarsXE, `PLATE_COUNTRY` (default US).
  Put the key in `apikey.txt` (Auto.dev) or `carsxe_key.txt` (CarsXE) in the project folder,
  or in `.env` (see `.env.example`). The answer is shown on the Scan page and not saved.

The model downloads on first use are the only other network traffic.

**On your network** (`--host 0.0.0.0`):

- Everyone signs in with their own account (see Accounts and roles), in this mode and on
  this Mac alike.
- Signing in sets the `ps_session` cookie: a random token of which only a SHA-256 hash is
  stored. It lasts at most 7 days, ends after 12 hours unused or at sign-out, is HttpOnly and
  SameSite=Lax, and is Secure under `--https`.
- Before the first account exists, only a browser on this Mac may create it: the request must
  come from loopback, be addressed to a loopback name, and carry no proxy headers
  (`X-Forwarded-For` and the like). A local proxy or tunnel therefore can't pass the whole
  internet off as this Mac.
- **Rebinding protection.** A request addressed to any other name gets a 403 before it
  reaches sign-in (in the default mode, any name but `localhost` and 127.0.0.1). So a web
  page that points its own name at this Mac can't read or change anything.
- **CSRF protection.** A write (POST, PUT, PATCH, DELETE) that a browser sends for another
  site gets a 403, going by its `Sec-Fetch-Site` and `Origin` headers, and JSON bodies must be
  sent as `application/json`. Requests without those headers, like curl, pass. A reverse proxy
  that rewrites the Host header will see browser writes refused.
- **No framing.** Every response carries `X-Frame-Options: DENY` and
  `Content-Security-Policy: frame-ancestors 'none'`, so another site can't show platescan in
  a frame and trick clicks out of you.

## Tests

```bash
uv run pytest -q
```

380 tests, in under a minute once the models are cached. `tests/test_engine_integration.py`,
`tests/test_tiled.py`, `tests/test_attrs_integration.py`, and two checks in
`tests/test_engine_logging.py` run the real models (on `samples/car1.png` and
`samples/ten_cars.jpg`). The rest use a fake reader, and anything that
saves uses a temporary data folder; only `data/plates.csv` is read, by the list-matching tests.

## Layout

- `platescan/engine.py`: the plate detector and OCR, the robust ladder (tiles, enhanced
  copies, zoomed crops, deblur), and the vote across reads; `make_reader("photo"|"frame")`.
- `platescan/ocr.py`: batched OCR that keeps each character's runners-up and the country guess.
- `platescan/enhance.py`: sharpen, local contrast, and upscale, for weak reads.
- `platescan/deblur.py`: motion-deblur kernels for blurred plate crops.
- `platescan/normalize.py`: plate text cleanup; confidence is the weakest character's.
- `platescan/formats.py`: plate shapes per region: lookalike repair, display text, other readings.
- `platescan/registry.py`: the plate list (CSV) with exact, corrected, and near matches.
- `platescan/attrs.py`: vehicle type (RF-DETR nano) and the colour estimate.
- `platescan/pipeline.py`: `Recognizer`, the one path from pixels to a result and a saved event.
- `platescan/watcher.py`: the per-camera tracker: motion gate, voting, confirmation,
  direction, dwell, and the annotated picture.
- `platescan/cameras.py`: one event per visit (`VisitRecorder`), the running cameras
  (`CameraManager`), and browser-camera sessions (`LiveSessions`).
- `platescan/videojobs.py`: uploaded videos, read in the background; `scan_video` for the CLI too.
- `platescan/store.py`: SQLite and the media folder: events, cameras, watchlist, alerts, jobs,
  settings; search, stats, and retention.
- `platescan/alerts.py`: watchlist matching, and the Mac and webhook notifiers.
- `platescan/bus.py`: in-process messages behind `/api/stream`.
- `platescan/services.py`: builds and owns everything above; settings checks; the retention job.
- `platescan/security.py`: Host checks, "is this Mac", LAN addresses, and the certificate.
- `platescan/accounts.py`: users, passwords, roles, sessions, and sign-in limits.
- `platescan/signin.py`: the sign-in and setup pages, sign-out, and the session middleware.
- `platescan/audit.py`: the hash-chained audit log.
- `platescan/vehicle.py`: the optional online make/model lookup (Auto.dev, CarsXE).
- `platescan/server.py`: the FastAPI app, the CSRF check, and `platescan-web`.
- `platescan/cli.py`: `platescan scan|search|export|users|service|web`.
- `platescan/launchagent.py`: the LaunchAgent behind `platescan service`.
- `platescan/models.py`: the pinned SHA-256 of each model file, checked before it loads.
- `platescan/api/`: the API routes: `scan.py`, `events.py`, `cameras.py`, `manage.py`
  (watchlist, alerts, settings, list, data), `stream.py`, `users.py` (`/api/me`, `/api/users`),
  `auditlog.py`, and `deps.py` (shared checks and roles).
- `platescan/static/`: `index.html` (the shell), `app.css` and `css/<page>.css`,
  `js/app.js` (routing, events, alerts, search, theme), `js/api.js`, `js/ui.js`,
  `js/motion.js` (the animations), `js/views/<page>.js`, and the fonts, so it works offline.
- `scripts/`: the benchmarks (`bench_real`, `bench_models`, `bench_robust`, `bench_video`,
  `bench_providers`), `degrade.py`, `make_videos.py`, `dev_server.py` (the app on its own port
  and data folder), `screenshot.py`, and `check_contrast.py` (every colour pair, both themes).

## Limits

- **Heavy combined blur.** A photo with strong motion blur plus rain, low resolution, and
  heavy JPEG (the synthetic "driving" case) reads 0 of 11 plates, before and after. Strong
  motion blur alone reads about half.
- **No US state.** The OCR reports the country only ("United States"). The region shown comes
  from your home regions' plate shapes, so it is a guess, and the vehicle lookup always sends
  `PLATE_STATE`.
- **Colour is an estimate** from the paint beside the plate. Glossy black paint can read as
  blue (a sky reflection) or gray: 8 of the 10 cars in `samples/ten_cars.jpg` get the right
  colour.
- **Make and model need a paid online plan.** Auto.dev's plate lookup needs its Scale plan and
  covers the US only; CarsXE's free sandbox has 100 calls. The lookup runs on Scan page photos
  only, not on cameras.
- **Rarely readable plates on a still scene confirm more slowly than before.** When nothing
  moves, only one read comes every 5 seconds; the old watcher read every frame, at 20 to 27
  times the CPU on the demo lot. In a simulation of a plate found on a quarter of reads, 67% to
  91% confirm within 60 seconds, against 96% to 100% for an earlier version of the new watcher
  that kept reading at the full rate for longer (`docs/results.md`).
- **Self-signed certificate.** Each phone warns once, and again whenever the certificate is
  remade (when this Mac's addresses change, or a week before it expires).
- **CoreML.** The plate detector runs on CoreML, 3 to 4 times faster than on the CPU. The OCR
  stays on the CPU: CoreML rebuilds it every time the number of plates in view changes, which
  costs 1 to 3 seconds for the photo model. The vehicle detector runs on the CPU. With an
  onnxruntime that has no CoreML, everything runs on the CPU.
- **The zone and minimum width filter reads, not CPU.** The motion gate looks at the whole
  frame, so movement outside the zone still wakes it.
- **Matching against the plate list** is built for the Ontario list: its lookalike fix
  assumes the AAAA-123 shape, and its near matches assume 7 characters. A list of plates of
  another length gets exact matches only.
- A camera visit that merges into an earlier one keeps the first visit's photos.

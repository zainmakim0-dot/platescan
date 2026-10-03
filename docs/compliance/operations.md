# Operations

*Not legal advice. How to run platescan at a customer site, as specified for the
`ship-ready` release.*

## Install

1. A Mac (Apple silicon) with FileVault on (System Settings → Privacy & Security →
   FileVault), automatic login off, and a standard user account for the service.
2. Install platescan and its dependencies (`uv sync` in the release folder). The models
   download on first use and are refused if their SHA-256 does not match the pinned hash.
   Read [licensing-risks.md](licensing-risks.md) item 1 before choosing how OpenCV is
   installed.
3. Pick the data folder: `--data DIR` or `PLATESCAN_DATA`. The default is
   `~/Library/Application Support/platescan` (or `data/` inside a source checkout).
4. Start it once and, **in a browser on this Mac**, open `/setup` to create the first admin
   and accept the acceptable-use terms. Until then, every other request is refused.
5. Fill in Settings → Compliance (operator, contact, jurisdiction, purposes, retention,
   sharing statement), then work through the [pre-deployment checklist](README.md).

## Run as a service

```bash
platescan service install     # writes ~/Library/LaunchAgents/com.platescan.web.plist
platescan service status
platescan service uninstall
```

The LaunchAgent starts at login (RunAtLoad), restarts on crash (KeepAlive), and runs under
`/usr/bin/caffeinate -is` so the Mac does not sleep. Logs go to `~/Library/Logs/platescan/`
(rotated, 10 MB × 5). Because it is a LaunchAgent, the service user must be logged in:
after a power cut, set the Mac to start automatically (System Settings → Energy) and plan for
someone to log in, since automatic login is incompatible with FileVault.

**Network access.** Other devices need `--host 0.0.0.0 --https`; the server refuses plain
HTTP on the LAN unless `--insecure-http` (do not use it). Prefer a real certificate
(`--cert`, `--key`) over the self-signed one. Never port-forward platescan to the internet;
use a VPN for remote access.

## The data folder

| path | contents |
|---|---|
| `platescan.db` (+ `-wal`, `-shm`) | Reads, alerts, cameras, watchlist, settings, users, sessions, audit log, webhook outbox |
| `media/<date>/` | Frame and plate crop per read |
| `uploads/` | Videos being scanned (deleted when done) |
| `tls/` | HTTPS certificate and key |
| `plates.csv` | The site's plate list |

Secrets (camera passwords, webhook URL, lookup key) live here; protect the folder and its
backups like the data itself.

## Backups

Either stop the service and copy the whole folder:

```bash
platescan service uninstall           # or: launchctl bootout gui/$(id -u)/com.platescan.web
rsync -a "$PLATESCAN_DATA/" /Volumes/Backup/platescan-$(date +%F)/
platescan service install
```

or, without stopping, take a consistent database copy and then the media:

```bash
sqlite3 "$PLATESCAN_DATA/platescan.db" ".backup '/Volumes/Backup/platescan-$(date +%F).db'"
rsync -a "$PLATESCAN_DATA/media/" /Volumes/Backup/media/
```

Rules: back up to an **encrypted** volume; keep backups no longer than the retention period
(rotate them, or old backups defeat deletion and data-subject requests); test a restore
every quarter by starting platescan with `--data` pointed at the restored copy.

## Updates

1. Read the release notes. Back up (above).
2. Stop the service, install the new version (`uv sync`), start the service.
3. The database migrates itself on start (idempotent). Check `GET /api/health` for the
   version and models, and Settings → Compliance for a clean checklist.
4. If a model hash check fails, the app refuses to load it: re-download or roll back; never
   bypass the check.
5. Regenerate `THIRD_PARTY_NOTICES.md` (`uv run python scripts/third_party_notices.py`)
   for every release whose `uv.lock` or models changed.

## Monitoring

- **Camera offline alerts:** a camera failing for 2 minutes raises "camera offline" once
  per outage (macOS notification, webhook, app) and "back online" on recovery.
- **Heartbeat:** set `heartbeat_minutes` (for example 15) and point the webhook at an uptime
  monitor that alerts when heartbeats stop.
- **Disk:** below 2 GB free, new reads are saved without images and Settings warns.
- **Webhook outbox:** failed sends retry with backoff for 24 hours; check logs for give-ups.
- Assign a named person to each of these.

## Storage sizing

About **63 KB per saved read** (frame + crop + row). Disk needed ≈ reads per day × retention
days × 63 KB:

| reads/day | 7 days | 30 days | 90 days |
|---|---|---|---|
| 500 | 0.2 GB | 0.9 GB | 2.8 GB |
| 5,000 | 2.2 GB | 9.5 GB | 28 GB |
| 20,000 | 8.8 GB | 38 GB | 113 GB |

Set `max_storage_gb` (default 20; 0 = no cap) below the free space: when it is reached the
oldest unheld reads are deleted first, which can shorten effective retention. Turning off
**Save photos with each read** saves most of the storage but removes the evidence needed to
verify reads.

## Users

```bash
platescan users add NAME --role viewer|operator|admin
platescan users list
platescan users set-role NAME ROLE
platescan users reset-password NAME
platescan users disable NAME
```

Exact options: `platescan users --help`. Or Settings → Users. One account per person, never shared. Disable accounts the day someone
leaves; disabling, role changes and password resets end that user's sessions. Review the
user list quarterly. Passwords are at least 12 characters; sign-ins lock for 15 minutes after
10 failures.

## Audit verification

- `GET /api/audit/verify` (admin) walks the hash chain; run it monthly and after any
  incident, and record the result.
- `GET /api/audit` / `GET /api/audit.csv` for review (the export is itself logged). Look for
  vague purposes, bulk searches, exports, deletes and settings changes.
- CLI `search` and `export` need `--reason` and are logged as `cli:<OS user>`.
- Audit entries are kept `audit_retention_days` (default 730), independent of plate
  retention.

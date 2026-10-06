# Licensing risks

*Not legal advice. From the licence audit of 2026-10-03. Items 1–3 must be resolved, or
signed off by counsel, before platescan is sold or installed at customer sites.*

## Blockers

### 1. macOS OpenCV wheel bundles a GPL-3.0 FFmpeg

`opencv-python-headless` 5.0.0.93 for macOS arm64 bundles `cv2/.dylibs/libavcodec` and
friends built with `--enable-gpl --enable-version3` ("GPL version 3 or later"), plus GPL
libraries libx264, libx265, librubberband and libvidstab. The wheel's
`LICENSE-3RD-PARTY.txt` wrongly describes FFmpeg as LGPL. Distributing these files to
customers (in an installer, a disk image, or a preinstalled Mac) triggers GPL-3.0 duties:
offer the complete corresponding source and license the combined work under GPL terms, which
conflicts with a proprietary EULA.

Running on the developer's own Mac is not distribution; installing on a customer's Mac is.

| option | effort | notes |
|---|---|---|
| Build OpenCV against an LGPL-only FFmpeg (no `--enable-gpl`, no x264/x265), dynamically linked and replaceable; ship LGPL notices and offer FFmpeg source | 2–4 days, plus a build pipeline per release | Cleanest for macOS. RTSP and H.264 *decoding* need no GPL parts. |
| Drop FFmpeg from OpenCV; read RTSP/files with PyAV (LGPL FFmpeg build) or AVFoundation | 3–5 days | Changes `cameras.py`/`watcher.py` capture code; retest every source type. |
| Customer installs OpenCV themselves (`uv sync` on site, from PyPI) | Hours | Vendor never distributes the GPL binary; weaker but common. Counsel to confirm. |
| Accept GPL-3.0 for that component on counsel's advice | Legal time | Must ship source offer; risk to proprietary terms. |

The Linux `manylinux_2_28_x86_64` wheel uses an LGPL-2.1+ FFmpeg (no `--enable-gpl`) but
bundles end-of-life OpenSSL 1.1.1k; not a target platform today.

### 2. Plate detector weights: trained with GPL code on undocumented data

`yolo-v9-t-384-license-plate-end2end` (from ankandrew/open-image-models releases) has no
explicit licence. It was trained with ankandrew/yolov9, a fork of WongKinYiu/yolov9, both
GPL-3.0. Whether GPL reaches trained weights is legally unsettled; the author says "I'm no
legal expert… depends if you distribute" (open-image-models issues #20, #22). Training data
was ~11k images "scrapped from the web (mostly from free/open datasets)" (#14), with unknown
rights. It is the only model on the critical path of every read.

| option | effort | notes |
|---|---|---|
| Counsel's written opinion that using/distributing the weights is acceptable | Legal time | Cheapest if counsel agrees; data provenance risk remains. |
| Retrain a detector with an MIT/Apache trainer (MultimediaTechLab/YOLO, MIT; or RF-DETR, Apache-2.0) on data with known rights (licensed or own-collected, labelled) | 2–4 weeks incl. data collection, labelling, and re-running the benchmarks in `docs/results.md` | Removes the issue; also lets us document data provenance. |
| Ask ankandrew for an explicit licence and data list | Days, uncertain | Helps but does not fix GPL training-code question or data rights. |
| Licence a commercial plate detector | Cost + 1 week integration | Check that the terms allow on-premises redistribution. |

### 3. Vehicle make/model lookup terms

- **Auto.dev** (`vehicle.py`) terms forbid resale, redistribution or sublicensing of
  Automotive Data (§ 4.2), limit use to internal business purposes (§ 4.3), and forbid
  sharing keys between applications or organisations (§ 3.3)
  ([auto.dev/terms](https://www.auto.dev/terms)). **Remediation (done in docs, 0 days):**
  bring-your-own-key — each site signs up and enters its own key; the vendor never supplies
  one. Alternative: a reseller agreement with Auto.dev.
- **CarsXE** terms could not be verified (placeholder page at audit time). Treat as
  bring-your-own-key and do not advertise until terms are read.

## Lower risk, to tidy up

| item | status | action | effort |
|---|---|---|---|
| `samples/car1.png` | From ankandrew/fast-alpr's test image; photographer unknown. Tracked in git and used by tests; not in the wheel | Never ship it in an installer or the source to customers; replace with an own photo for tests | 1 hour |
| `samples/ten_cars*.jpg`, `lot.mp4`, `driving*.mp4`, `docs/screenshots/` | AI-generated (C2PA: Grok Imagine / xAI); xAI terms unverified | Label as AI-generated in marketing; do not imply real customers; review xAI terms or replace with own footage | 1 hour–1 day |
| Weights hosted on one person's GitHub releases | Availability risk. Integrity is covered: every model file is checked against a SHA-256 pinned in `platescan/models.py` before it loads, and a mismatch is refused | Mirror the pinned files on vendor storage, so a release deleted or replaced upstream can't stop new installs | 2 hours |
| RF-DETR | Nano is Apache-2.0; XL/2XL are under the Roboflow Platform Model License | Never switch to XL/2XL | — |
| `certifi`, `tqdm` (MPL-2.0) | Unmodified use | Notice and source pointer in THIRD_PARTY_NOTICES.md (done) | — |
| ONNX Runtime | MIT | Ship ThirdPartyNotices.txt (included in THIRD_PARTY_NOTICES.md) | — |
| `apikey.txt`, `carsxe_key.txt` | Git-ignored, never tracked | Keep out of release artefacts | — |
| `data/bench` (OpenALPR benchmark, AGPL) | Git-ignored, never in history | Benchmark only; never ship | — |
| pyproject.toml has no `license` field | — | Add `license = { file = "LICENSE" }` and a proprietary classifier when packaging | Minutes |

## What is clean

- All runtime Python dependencies are MIT, BSD, Apache-2.0, PSF, MIT-CMU, 0BSD, Zlib or
  CC0, except certifi and tqdm (MPL-2.0, fine unmodified). Full texts in
  `THIRD_PARTY_NOTICES.md`, regenerated by `scripts/third_party_notices.py`.
- GPL-family packages appear only in dev tooling (playwright, pytest, pluggy, iniconfig,
  pyee, greenlet), which is never shipped.
- OCR weights cct-s-v2 / cct-xs-v2: MIT per the author (fast-alpr issue #49); training data
  private and synthetic (not independently verified).
- Vehicle detector RF-DETR Nano: Apache-2.0, Copyright 2025 Roboflow, Inc.; COCO
  annotations CC BY 4.0.
- Pillow's bundled libraries: permissive.
- Barlow Condensed font: OFL-1.1, no Reserved Font Name, `OFL.txt` shipped beside it.
- Favicon: original. `data/plates.csv`, `plates.xlsx`: fake data. `data/sightings.csv`: from
  an AI-generated image.

# Before and after the overhaul: measured results

Measured on 2026-09-22 on an Apple M4 (10 cores, 32 GB), macOS 26.5.2, with onnxruntime
1.30.0, OpenCV 5.0.0, fast-alpr 0.4.0, fast-plate-ocr 1.1.0, and open-image-models 0.6.0.

- **Before** is branch `main` (`bb340cf`): `t-384` detector + `cct-xs-v1` OCR, both on
  CoreML (fast-alpr's default providers), and the old `watch.py` watcher.
- **After** is branch `overhaul`: `t-384` + `cct-s-v2` for photos, `t-384` + `cct-xs-v2` for
  cameras, the detector on CoreML and the OCR on the CPU, and the new `watcher.py`.

The accuracy numbers are exact and repeat run to run. Times are not: other agents were running
tests and benchmarks throughout, and the 1-minute load average ranged from 3 to 65. CPU
comparisons were therefore interleaved, old and new, so both saw the same load.

Two earlier write-ups hold the working behind these numbers:
`docs/superpowers/plans/model-choice.md` (model and provider choice) and
`docs/superpowers/plans/cpu-and-video-results.md` (watcher CPU, videos, gate latency).

## Summary

| test | before | after |
|---|---|---|
| Real photos, photo mode (Scan page), US | 186/222 (83.8%) | 198/222 (89.2%) |
| Real photos, photo mode (Scan page), EU | 100/108 (92.6%) | 101/108 (93.5%) |
| Real photos, one plain read, US | 182/222 (82.0%) | 185/222 (83.3%) camera model; 194/222 (87.4%) photo model |
| Real photos, one plain read, EU | 101/108 (93.5%) | 101/108 (93.5%) both models |
| Synthetic degradations, raw | 127/176 (72.2%) | 128/176 (72.7%) |
| Synthetic degradations, after the plate list | 141/176 (80.1%) | 135/176 (76.7%) |
| `lot.mp4` / `driving.mp4` / `driving_night.mp4` confirmed | 9/10, 9/10, 9/10 | 9/10, 9/10, 9/10 |
| Watcher CPU, `lot.mp4` looped 3 times (CPU s per video s) | 6.10 to 9.38 | 0.29 to 0.43 |
| Watcher CPU, the dashcam videos (CPU s per video s) | 6.80 to 7.18 | 2.63 to 3.59 |

## Real photos

The OpenALPR end-to-end benchmark: 222 US photos and 108 EU photos, most with one plate. A
photo counts as correct when any read in it equals the label. The images are AGPL and for
benchmarking only, so they are not in the repo. Fetch them into `data/bench/` (git-ignored):

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/openalpr/benchmarks.git data/bench/openalpr
git -C data/bench/openalpr sparse-checkout set endtoend/us endtoend/eu
```

**Photo mode** is what the Scan page and `platescan scan` do: tiles at 1x and 2x, then the
robust ladder (enhanced copies, zoomed crops, deblur) for weak reads, and a vote.

| | US | EU | total |
|---|---|---|---|
| before | 186 (83.8%) | 100 (92.6%) | 286 (86.7%) |
| after | **198 (89.2%)** | **101 (93.5%)** | **299 (90.6%)** |

```bash
uv run python scripts/bench_real.py --mode photo --show-misses        # after
# before: see "Running the old code" below
```

**One plain read** (no tiles, no ladder) is what a camera frame gets first.

| | US | EU | total |
|---|---|---|---|
| before, `cct-xs-v1` | 182 (82.0%) | 101 (93.5%) | 283 |
| after, camera model `cct-xs-v2` | 185 (83.3%) | 101 (93.5%) | 286 |
| after, photo model `cct-s-v2` | 194 (87.4%) | 101 (93.5%) | 295 |

```bash
uv run python scripts/bench_real.py --pairs \
  yolo-v9-t-384-license-plate-end2end:cct-xs-v2-global-model \
  yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model
```

**The EU ceiling.** Seven EU labels have the letter O where the plate shows the digit 0
(`RKO99AN`, `RKO26AJ`, `RKO82AL`, `RK6O5AB`, `RK3OOAG`, `OYO9FEU`, `4BO4979`). Every model
reads a 0 there, so about 101/108 is the best possible EU score. The one other EU photo the
old photo mode lost, `VW4X4WP` read as `VW4X4W`, was a tile edge cutting the plate; the new
vote no longer lets such partial reads win (model-choice.md, "Step 1: photo mode").

**What the new photo mode still misses** (24 US photos, label → read):

```
0SG719->OSG719 08E6CK->08EGCK UH1F0F->UH1FOF L781601->LTB1601 YF2L6G->YF216G UH1F0F->UH1FOF
CK0A1F->CK0AIF DG2Z6U->DG276U HB6L0Z->HB6LDZ CEMENT0->CEMNT1 8951283->B951283 WSG979->KSG979
WTC249->MTC249 5DJ0529->BDJ0529 CJ8P4V->CJBP4V 4FCW533->AFCW533 CJ1P5G->CJIP5G SH0R7X->SHQR7X
SH0R7X->SHDR7X AG4V3U->AGAV3U 5L0D951->5LOD951 6TIX874->6MTP929 59E21P1->59321P1 UJ3V0J->UJ3VOJ
```

Most differ in one lookalike character (0/O, 1/I, 8/B, 6/G, 4/A). The benchmark scores the
raw read, without the home-region formats or a plate list.

**Speed.** Not compared on an idle machine. In these runs photo mode took 613 ms per photo
before and 960 ms after, but the load rose from 7 to 65 while they ran, so that gap is not a
measurement. What is known: the new photo OCR costs about 13 ms per plate crop on the CPU,
against about 2 ms for the old one (model-choice.md), so photo scans are likely somewhat
slower. At a load of about 3, model-choice.md measured the new layout (detector on CoreML, OCR
on the CPU) at 13 ms per photo for a plain read and 305 ms per photo in photo mode.

## Synthetic degradations

Sixteen degradations of `samples/ten_cars.jpg` (10 plates) and `samples/car1.png` (1 plate),
176 plates in all, read in photo mode. "+list" counts a read snapped to the plate list
(`data/plates.csv`) as right when the snap is right. The degradations are seeded, so every run
gives the same images.

| degradation | before raw | before +list | after raw | after +list |
|---|---|---|---|---|
| clean | 11 | 11 | 11 | 11 |
| blur | 11 | 11 | 11 | 11 |
| motion_blur | 6 | 8 | 5 | **5** |
| noise | 11 | 11 | 11 | 11 |
| dark | 11 | 11 | 11 | 11 |
| fog | 11 | 11 | 11 | 11 |
| low_res | 3 | 8 | 4 | 8 |
| jpeg | 9 | 10 | 9 | 10 |
| rain | 11 | 11 | 11 | 11 |
| rain_heavy | 8 | 9 | 9 | 9 |
| lens_drops | 9 | 9 | 9 | 9 |
| night | 11 | 11 | 11 | 11 |
| rain_dark_lowres | 11 | 11 | 11 | 11 |
| driving | 0 | 0 | 0 | 0 |
| driving_fast | 3 | 7 | 4 | **5** |
| driving_night | 1 | 2 | 0 | **1** |
| **total** | **127 (72.2%)** | **141 (80.1%)** | **128 (72.7%)** | **135 (76.7%)** |

- Raw reads are one better. With the list, the new photo model loses 6 plates, all in the
  three motion-blur cases (`motion_blur`, `driving_fast`, `driving_night`).
- Model choice accepted this loss: its guard allowed up to 5 points below the old "+list"
  score, 75.1% (model-choice.md, "Step 2"). Against it, the new photo mode reads 13 more real
  photos (above).
- `driving` (motion blur, rain, low resolution, and heavy JPEG together) reads nothing,
  before or after.
- The design spec quoted today's figures as 82% raw and 86% with the list. `main` does not
  reproduce those: it scores 72% / 80% with `--robust --tiled` (above) and 52% / 56% with
  `--robust` alone.

```bash
uv run python scripts/bench_robust.py --robust --tiled                 # after (the per-degradation table)
uv run python scripts/bench_models.py --photo-only --pairs \
  yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model            # after, same totals
# before: see "Running the old code" below
```

## Demo videos

`samples/lot.mp4` (a 640x360 rainy lot camera, 12 s at 10 fps), `samples/driving.mp4` (a
rainy dashcam pass with varying motion blur, 8 s at 15 fps), and `samples/driving_night.mp4`
(a night dashcam pass), all made from `samples/ten_cars.jpg` by `scripts/make_videos.py`. The
watcher reads every frame of the file on the video's own clock.

| video | before confirmed | after confirmed | wrong (both) | missed (both) |
|---|---|---|---|---|
| lot.mp4 | 9/10 | 9/10 | `AXJL595`, the list snap of `AXJL555` | `AXJL555` |
| lot.mp4, 2026-10-05 snap fix | | 10/10 | none | none |
| driving.mp4 | 9/10 | 9/10 | none | `AXJL555` |
| driving_night.mp4 | 9/10 | 9/10 | none | `AXJL555` |

The "after" column holds for every version of the new watcher measured: fix round 1
(`4707ca9`), fix round 2 (`80db274`), and each gate threshold tried
(cpu-and-video-results.md). A re-run for this document at `80db274` gave the same: 9/10 on
each video, 49 reads with 59% of frames skipped on one play of `lot.mp4`, and 54 reads with
85% skipped on three plays.

```bash
uv run python scripts/bench_video.py                                   # after
uv run python scripts/bench_video.py --old /tmp/platescan-old samples/lot.mp4 samples/driving.mp4 samples/driving_night.mp4
```

## Watcher CPU

`cpu` is `time.process_time()` around each `process_frame` call (every thread, video
decoding excluded), divided by the video's length. Above 1.0, a live camera at that frame
rate would need more than one core. It does not count work on the Neural Engine or GPU, which
favours the old watcher, whose OCR also ran on CoreML.

**The static lot**, `lot.mp4` played 3 times back to back (360 frames, 36 s of video), at the
final defaults (motion gate threshold 0.01), interleaved old and new (cpu-and-video-results.md,
new watcher at fix round 1, `4707ca9`):

| round | load (1 min) | watcher | ms/frame | cpu s/s | per play | skipped | reads | reduction |
|---|---|---|---|---|---|---|---|---|
| 1 | 7.4 | new | 10.9 | **0.295** | 0.809 / 0.043 / 0.032 | 85% | 54 | |
| 1 | 7.0 → 19.9 | old | 135.3 | **6.631** | 7.153 / 7.156 / 5.584 | 0% | 360 | 95.6% |
| 2 | 19.9 | new | 12.5 | **0.339** | 0.951 / 0.037 / 0.029 | 85% | 54 | |
| 2 | 18.9 → 19.7 | old | 141.5 | **8.988** | 8.791 / 9.035 / 9.137 | 0% | 360 | 96.2% |
| 3 | 19.7 | new | 15.3 | **0.405** | 1.128 / 0.049 / 0.039 | 85% | 54 | |
| 3 | 20.6 → 20.4 | old | 149.8 | **8.300** | 7.918 / 8.728 / 8.254 | 0% | 360 | 95.1% |
| — | 20.4 | new, gate off | 231.5 | 4.095 | 4.004 / 3.960 / 4.320 | 0% | 360 | |

- The spec's target was 80% less CPU on a static scene. Every pairing is 95% to 96% lower.
  The worst new run (0.427, from the threshold trials) against the lowest of the session's 20
  old runs (6.104) is 93.0% lower.
- After fix round 2 (`80db274`), one check run measured 0.293, with 54 reads and 85% skipped,
  beside an old run of 6.849.
- The first play includes the start-up reads that confirm the ten plates. In plays 2 and 3,
  the new watcher makes only its re-check reads, one every 5 seconds: 0.03 to 0.05 CPU s per
  video second.
- With the gate off, the new watcher still uses about half the old CPU: the 2-thread reader,
  the OCR on the CPU, and the cheap read path once every plate in view is confirmed.

**The gate threshold.** The same test at each threshold tried, old and new interleaved:

| gate threshold | new cpu s/s (3 runs) | old cpu s/s (3 runs) | reduction per pairing | reads | skipped | confirmed |
|---|---|---|---|---|---|---|
| 0.004 (the first default) | 1.231 / 1.584 / 1.809 | 7.222 / 8.666 / 7.567 | 83.0% / 81.7% / 76.1% | 244 | 32% | 9/10 |
| 0.006 | 1.212 / 1.624 / 1.265 | 7.558 / 7.669 / 9.247 | 84.0% / 78.8% / 86.3% | 168 | 53% | 9/10 |
| **0.01 (the default)** | 0.427 / 0.359 / 0.384 | 8.888 / 9.163 / 9.375 | 95.2% / 96.1% / 95.9% | 54 | 85% | 9/10 |

At 0.004 and 0.006 the gate woke about 7 and 3 times per 12-second play of the still lot, on
flicker of 0.4% to 0.7% of the frame. A car close enough to read covers well over 1% as it
moves, so 0.01 still wakes for real arrivals and departures.

**Every video, one play each** (cpu-and-video-results.md):

| video | watcher | load | ms/frame | cpu s/s | skipped | reads |
|---|---|---|---|---|---|---|
| lot.mp4 | old | 27.3 | 152.4 | 7.189 | 0% | 120 |
| driving.mp4 | old | 27.3 | 103.3 | 7.178 | 0% | 120 |
| driving_night.mp4 | old | 27.3 | 94.3 | 6.796 | 0% | 120 |
| lot.mp4 | new, fix round 1 | 32.4 | 64.3 | 1.557 | 59% | 49 |
| driving.mp4 | new, fix round 1 | 32.4 | 78.3 | 3.263 | 0% | 120 |
| driving_night.mp4 | new, fix round 1 | 32.4 | 83.0 | 3.585 | 0% | 120 |
| lot.mp4 | new, fix round 2 | 20.3 | 45.1 | 1.180 | 59% | 49 |
| driving.mp4 | new, fix round 2 | 20.3 | 61.6 | 2.626 | 0% | 120 |
| driving_night.mp4 | new, fix round 2 | 20.3 | 59.4 | 2.641 | 0% | 120 |

A dashcam moves all the time, so the gate never skips a frame there; the new watcher uses 35%
to 55% of the old CPU across these runs. A single play of `lot.mp4` is mostly the start-up
reads that confirm the ten plates; the looped test above shows the steady state.

```bash
mkdir -p /tmp/platescan-old && git archive main platescan | tar -x -C /tmp/platescan-old
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish                 # new
uv run python scripts/bench_video.py --old /tmp/platescan-old samples/lot.mp4 --loops 3  # old
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish --threshold 0.004
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish --no-gate
```

`--publish` makes the new watcher encode its MJPEG frame as a live camera does; the old one
always did. Run old and new one after the other, several times, and compare pairs.

## What the motion gate costs

On a scene where nothing moves, the new watcher reads once every 5 seconds, once every plate
in view has settled. A plate the detector finds only now and then therefore takes longer to
confirm. A simulation from the watcher review (`gate_sim.py`, 300 seeds; not in the repo)
drives the watcher with a scripted gate and a flaky reader. `p` is the share of reads that
find the plate, `q` the share of those that read it right (the rest garble one character).
The car pulls up over the arrival time shown, then waits. Each cell is the share confirmed by
10 s / 30 s / 60 s, with the mean reads until confirmation.

Neither column is `main`'s watcher, which had no gate and read every frame. "Earlier" is the
new watcher before its tuning (`72a207c`): it kept reading at the full rate until it had
*seen* a plate 12 times, which cost 53 to 79 reads a minute on a flaky plate that never
confirms. "Now" settles after 12 read passes, seen or not (18 for a plate one agreeing read
short of confirming).

| p | q | arrival | motion blips | earlier | now |
|---|---|---|---|---|---|
| 1.00 | 0.5 | 1 s | none | 0.99 / 1.00 / 1.00 (6) | 1.00 / 1.00 / 1.00 (6) |
| 1.00 | 0.3 | 1 s | none | 0.82 / 0.90 / 0.98 (10) | 0.89 / 0.95 / 0.99 (10) |
| 0.50 | 0.5 | 3 s | none | 0.99 / 1.00 / 1.00 (12) | 0.97 / 0.99 / 1.00 (12) |
| 0.50 | 0.3 | 3 s | none | 0.85 / 0.91 / 0.98 (20) | 0.79 / 0.88 / 0.93 (19) |
| 0.25 | 0.5 | 3 s | none | 0.97 / 0.99 / 1.00 (25) | 0.70 / 0.81 / 0.91 (24) |
| 0.25 | 0.3 | 1 s | none | 0.72 / 0.84 / 0.94 (41) | 0.17 / 0.28 / 0.48 (26) |
| 0.25 | 0.3 | 3 s | none | 0.79 / 0.86 / 0.96 (42) | 0.37 / 0.53 / 0.67 (33) |
| 0.25 | 0.3 | 3 s | every 4 s | 0.81 / 0.94 / 0.99 (40) | 0.45 / 0.80 / 0.96 (39) |

The "now" column is fix round 2 (`80db274`). Fix round 1 gave the same figures except 0.68
instead of 0.67 by 60 s in the second-last row, one seed in 300. The full 20-row table is in
cpu-and-video-results.md.

A readable plate confirms as fast as before. A plate found on a quarter of reads, on a
perfectly still scene, confirms by 60 s in 67% to 91% of runs, against 96% to 100% earlier.
Closing that gap would give back most of the CPU saving, so it stays as a documented limit.
Two tests in `tests/test_watcher.py` hold the line: a plate found half the time confirms
within 10 s in at least 90 of 100 seeded runs, and a plate found a quarter of the time, with
a motion blip every 4 s, confirms within 60 s in at least 90 of 100.

## Running the old code

None of this touches the working tree. Extract `main`'s package once:

```bash
mkdir -p /tmp/platescan-old && git archive main platescan | tar -x -C /tmp/platescan-old
```

`bench_video.py --old /tmp/platescan-old` drives the old watcher directly. The photo benchmarks
import `platescan` by name, so import the old package first and let the scripts reuse it:

```bash
# synthetic degradations, before
uv run python -c '
import sys, runpy
sys.path.insert(0, "/tmp/platescan-old"); import platescan.engine, platescan.registry  # the old package
sys.argv = ["bench_robust.py", "--robust", "--tiled"]
runpy.run_path("scripts/bench_robust.py", run_name="__main__")'

# real photos, before ("photo" or "plain")
uv run python -c '
import sys, runpy
sys.path.insert(0, "/tmp/platescan-old"); import platescan.engine as old  # the old package
b = runpy.run_path("scripts/bench_real.py")
r = old.PlateReader(); r.load()
for s in ("us", "eu"):
    items = b["load_set"](s, None); ok, ms, misses = b["run"](r, items, "photo")
    print(s, ok, len(items), " ".join(misses))'
```

The old `PlateReader` takes no model or provider arguments, so it runs exactly as `main` did:
`cct-xs-v1` with fast-alpr's default providers (CoreML first).

## 2026-10-05: a sure character is never snapped

A user saw AXJL-555 on the demo lot read as AXJL-595 (on the plate list). The reader was
right (`read` = AXJL555, the last 5 at 100%); the list snap allowed any substitution once any
character was under 97%, here the L at 75%. Now every character a near match changes must
itself be under 95%, or one format repair had to change. `scripts/bench_robust.py --robust
--tiled`: +list 135 → 134/176 (low_res loses BEPC330, driving_fast loses LLHW824: correct
snaps of confidently wrong characters; rain_heavy gains AXJL555, which every case used to
snap to AXJL595). `scripts/bench_video.py`: lot.mp4 9/10 with one wrong plate → 10/10, none
wrong; driving videos unchanged. Accepted: a wrong plate is worse than a missed match.

Refined the same day after a browser walkthrough: the demo camera read RHNP-855 (on the list)
as RHMP855 with the M at 97.5%, which the first fix left unmatched. A changed character may now
also be a lookalike of the listed one (M/N/H, 5/S, 8/B, 0/O/Q/D, ...) read under 99%; 5 for 9 is
not a lookalike, so AXJL-555 stays itself. Benchmarks unchanged: +list 134/176, lot.mp4 10/10
with none wrong.

## 2026-10-06: plate-list matching follows confidence, home formats and true ambiguity

Bug hunt round 2, batch R. The plate list snapped confident, valid reads when a character was
missing or extra (HFK268, a valid Ontario LLL-DDD read at 99.9%, became VHFK-268: 1.64% of
random confident unlisted LLL-DDD reads were snapped), fell through to the clipped-read lookup
when two plates were one insertion away (HFK268 fits HFEK-268 and VHFK-268), and repaired
shapes as Ontario 4+3 regardless of the home regions or confidence (New York AAC-4576 at 99.9%
became AACA-576). Now:

- a missing, extra or clipped character needs the same evidence as a substitution: the read is
  not a valid plate in a home region's format, or a character beside the gap (or the extra one)
  was under 95%;
- the closest plate must be the only one that close counting every kind of edit within two
  (a symmetric-deletion index), and a stronger lookup that finds two plates never falls through
  to a weaker one;
- shape repair is `formats.resolve` over the configured home regions, and a repaired character
  only counts as damaged under 99% (lookalike) or 95%.

Separately, the watchlist always checks the camera's own reading (and its home-shape repair),
not only the listed plate it was snapped to, and search finds the raw read.

| | before | after |
|---|---|---|
| `bench_robust.py --robust --tiled` | raw 128/176, +list 134/176 | raw 128/176, +list 134/176 (same misses per case) |
| `bench_video.py` lot / driving / night | 10/10 none wrong, 9/10, 9/10 | 10/10 none wrong, 9/10, 10/10 (none wrong) |
| `bench_real.py --mode photo` us / eu | 198/222, 101/108 | 198/222, 101/108 (it doesn't use the plate list) |
| confident unlisted reads snapped (20,000 each of LLLDDD, LLLDDDD, LLLLDDD) | 1.64% for LLLDDD (others not measured) | 0, 0, 0 |
| fuzz: near snaps not to the unique nearest plate | 31/3000 | 0/1000 |

One case was lost midway and won back: low_res read DSMM-012 as DSM012 with the second M at
89.5%; the alignment put the gap beside the sure M. A missing character's neighbours now
include the whole run of that character. driving_night's extra plate comes from the watcher
(plates seen briefly before the end of a clip now get the same leaving-the-view chance on
stop()).

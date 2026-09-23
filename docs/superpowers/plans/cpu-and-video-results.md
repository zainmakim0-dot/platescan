# Camera watcher CPU and video accuracy (Plan 2, Task 8)

Measured on 2026-09-22 on an Apple M4 (10 cores, 32 GB), macOS 26.5.2, onnxruntime 1.30.0,
OpenCV 5.0.0.

- **Old** is `platescan/watch.py` from branch `main`:
  - models: `t-384` + `cct-xs-v1`
  - providers: fast-alpr's defaults, so CoreML runs both models
  - threads: ONNX Runtime's default count
- **New** is `platescan/watcher.py` on `overhaul`, as of commit `80db274`:
  - reader: `make_reader("frame")`, which runs `t-384` on CoreML and `cct-xs-v2` on the CPU
    with 2 threads
  - the four watcher tuning items and review fix rounds 1 and 2 (described below)
  - the motion gate's default threshold, which is now **0.01**

## Result

| acceptance check | result |
|---|---|
| CPU per video-second on `lot.mp4` looped 3 times is at least 80% lower than old | **met at gate threshold 0.01**. New runs measured 0.295 to 0.427 s/s. The session's 20 old runs (all listed below) measured 6.104 to 9.375 s/s, including the 6.185 run under a load of 17.8 → 39.3. The worst new run against the lowest old run (0.427 against 6.104) is still 93.0% lower. Every interleaved pairing is 95.1% to 96.2% lower. |
| each video confirms at least 9/10 | **met**: 9/10 on all three videos, for old and new alike, at every threshold tried |
| no wrong confirmations beyond `AXJL555` → `AXJL595` | **met**: that list snap on `lot.mp4` is the only wrong plate, for old and new alike |
| `MotionGate.threshold` tuning | Tried 0.004, then 0.006, then 0.01. Only 0.01 meets the target in every pairing, so 0.01 is now the default. |

Every threshold tried, on `lot.mp4` looped 3 times, with old and new runs interleaved. Each
"reduction" compares a new run with the old run beside it.

| gate threshold | new cpu s/s (3 runs) | old cpu s/s (3 runs) | reduction per pairing | worst new run against the lowest old run (6.104) | reads | skipped | confirmed |
|---|---|---|---|---|---|---|---|
| 0.004 (the old default) | 1.231 / 1.584 / 1.809 | 7.222 / 8.666 / 7.567 | 83.0% / 81.7% / **76.1%** | **70.4%** | 244 | 32% | 9/10 |
| 0.006 | 1.212 / 1.624 / 1.265 | 7.558 / 7.669 / 9.247 | 84.0% / **78.8%** / 86.3% | **73.4%** | 168 | 53% | 9/10 |
| 0.01 (the new default) | 0.427 / 0.359 / 0.384 | 8.888 / 9.163 / 9.375 | 95.2% / 96.1% / 95.9% | 93.0% | 54 | 85% | 9/10 |
| 0.01, final run at defaults | 0.295 / 0.339 / 0.405 | 6.631 / 8.988 / 8.300 | 95.6% / 96.2% / 95.1% | 93.4% | 54 | 85% | 9/10 |

**Why 0.01 is safe:**

- At 0.004 and 0.006, the gate woke about 7 and 3 times per 12 s play of the static lot.
- Each wake-up changed only 0.41% to 0.74% of the 160 px frame, as scattered pixels across
  its whole width. That is flicker, not a moving object.
- Every such wake-up forces a full-rate read until each plate in view is seen again. An
  intermittently read plate can take a few seconds to be seen again.
- A car close enough to read covers well over 1% of the frame as it moves, so 0.01 still
  wakes the gate for real arrivals and departures.
- Departures that slip past the gate are still caught by the re-verify misses.

## How it was measured

`scripts/bench_video.py` feeds every frame of a video to `Watcher.process_frame` on the
video's own clock. Its options:

- `--loops N` plays the video N times back to back on one continuous clock, so the static
  lot reaches its steady state.
- `--old DIR` drives the old watcher instead, set up exactly as `main` ran it: a robust read
  of every frame and a JPEG encoded for every frame.
- `--publish` makes the new watcher encode its MJPEG frame the way a live camera does. The
  old watcher always does this.
- Without `--threshold`, the new watcher uses the Watcher's default gate threshold, which is
  what a camera uses. The bench prints the value in effect.

`cpu` is `time.process_time()` measured around each `process_frame` call. It covers every
thread in the process and leaves out video decoding. It is divided by the video's length in
seconds, so above 1.0 the watcher needs more than one core to keep up at this frame rate.
Both watchers read every frame of the file: 10 fps for `lot.mp4` and 15 fps for the driving
videos. A live camera is capped at 8 fps (new) or 12 fps (old).

```bash
mkdir -p /tmp/platescan-old && git archive main platescan | tar -x -C /tmp/platescan-old
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish                  # new, CPU
uv run python scripts/bench_video.py --old /tmp/platescan-old samples/lot.mp4 --loops 3   # old, CPU
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish --threshold 0.004  # a trial value
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish --no-gate        # new, gate off
uv run python scripts/bench_video.py samples/lot.mp4 samples/driving.mp4 samples/driving_night.mp4
uv run python scripts/bench_video.py --old /tmp/platescan-old samples/lot.mp4 samples/driving.mp4 samples/driving_night.mp4
```

**Load caveat:**

- Other agents were running tests, dev servers and benchmarks at the same time. The 1-minute
  load average ranged from 3 to 44 during these runs.
- `process_time` is less sensitive to load than wall time, but it is not immune to it. The
  same code at 0.004 measured anywhere from 1.11 to 1.81 s/s.
- Old and new runs were interleaved so both saw the same load.
- The results above therefore come in two forms: per interleaved pairing, and the worst new
  run against the lowest of all 20 old runs in the session. The lowest was 6.104 s/s, next
  6.185 s/s, which was measured under a load of 17.8 → 39.3.
- `process_time` does not count work done on the Neural Engine or GPU, or in other
  processes. This favors the old watcher, which also runs its OCR on CoreML.
  - The system's `ANECompilerService` gained 1.3 to 2.9 s of CPU time per run, for old and
    new alike.
  - The exceptions were 6 to 17 s during a few runs, all during load spikes from other
    agents. This service is shared with the rest of the machine, so these gains can't be
    fully attributed to the benchmark.
- Commit `399fb59` from another agent (watcher labels and `in_view` fields) landed at 23:02
  local time, partway through the 0.004 rounds. It only touches drawing and the state
  output, so its effect on CPU is negligible.

## CPU at the final defaults: `lot.mp4` looped 3 times (360 frames, 36 s of video)

Interleaved, in the order shown. "Per play" splits the CPU figure across the three plays of
the video. The first play includes the start-up reads that confirm the ten plates.

| round | load (1 min) | watcher | ms/frame | cpu s/s | per play | skipped | reads | reduction |
|---|---|---|---|---|---|---|---|---|
| 1 | 7.4 | new | 10.9 | **0.295** | 0.809 / 0.043 / 0.032 | 85% | 54 | |
| 1 | 7.0 → 19.9 | old | 135.3 | **6.631** | 7.153 / 7.156 / 5.584 | 0% | 360 | 95.6% |
| 2 | 19.9 | new | 12.5 | **0.339** | 0.951 / 0.037 / 0.029 | 85% | 54 | |
| 2 | 18.9 → 19.7 | old | 141.5 | **8.988** | 8.791 / 9.035 / 9.137 | 0% | 360 | 96.2% |
| 3 | 19.7 | new | 15.3 | **0.405** | 1.128 / 0.049 / 0.039 | 85% | 54 | |
| 3 | 20.6 → 20.4 | old | 149.8 | **8.300** | 7.918 / 8.728 / 8.254 | 0% | 360 | 95.1% |
| — | 20.4 | new, gate off | 231.5 | 4.095 | 4.004 / 3.960 / 4.320 | 0% | 360 | |

In the steady state (plays 2 and 3), the new watcher at 0.01 makes only its re-verify reads,
one per `reverify_s`. That costs about 0.03 to 0.05 CPU s per video-second.

**History of the new watcher on this test** (all at gate threshold 0.004 unless stated):

| version | cpu s/s | reads | skipped |
|---|---|---|---|
| before the tuning items (HEAD `019bd0c`) | 1.87 to 2.69 | 274 | 24% |
| with tuning items a to d | 1.05 to 1.30 | 246 | 32% |
| items a to d, plus the rule that expired settled unconfirmed tracks unread after motion (`38c4602`); reverted in fix round 1 | 0.53 to 0.83 | 112 | 69% |
| fix round 1 at 0.004 | 1.11 to 1.81 | 244 | 32% |
| fix round 1 at 0.006 | 1.21 to 1.62 | 168 | 53% |
| fix round 1 at 0.01 | 0.30 to 0.43 | 54 | 85% |
| fix round 2 at 0.01 (final; one check run, old beside it 6.849) | 0.293 | 54 | 85% |

**Every old-watcher run in the session** (`lot.mp4` looped 3 times). Each run is listed with
the new run beside it, so the figures can be traced. Times are local; the load is the
1-minute average before and after the old run.

| time | load | old cpu s/s | new run beside it (cpu s/s, gate threshold, version) |
|---|---|---|---|
| 22:03 | 17.8 → 39.3 | 6.185 | 2.688, 0.004, HEAD `019bd0c` before the tuning items |
| 22:15 | 3.2 → 7.6 | **6.104** (lowest) | 1.052, 0.004, items a to d |
| 22:15 | 6.5 → 16.6 | 6.562 | 1.150, 0.004, items a to d |
| 22:16 | 12.9 → 11.0 | 8.573 | 1.297, 0.004, items a to d |
| 22:20 | 6.7 → 21.8 | 7.807 | 0.555, 0.004, `38c4602` |
| 22:21 | 20.5 → 15.7 | 8.238 | 0.528, 0.004, `38c4602` |
| 22:22 | 14.4 → 27.0 | 7.071 | 0.614, 0.004, `38c4602` |
| 23:01 | 8.6 → 17.4 | 7.222 | 1.231, 0.004, fix round 1 |
| 23:02 | 17.5 → 13.8 | 8.666 | 1.584, 0.004, fix round 1 |
| 23:03 | 11.8 → 16.8 | 7.567 | 1.809, 0.004, fix round 1 |
| 23:10 | 13.2 → 17.1 | 7.558 | 1.212, 0.006, fix round 1 |
| 23:11 | 25.2 → 37.9 | 7.669 | 1.624, 0.006, fix round 1 |
| 23:12 | 28.9 → 20.9 | 9.247 | 1.265, 0.006, fix round 1 |
| 23:14 | 13.1 → 16.8 | 8.888 | 0.427, 0.01, fix round 1 |
| 23:15 | 15.7 → 17.4 | 9.163 | 0.359, 0.01, fix round 1 |
| 23:16 | 16.4 → 18.3 | 9.375 | 0.384, 0.01, fix round 1 |
| 23:18 | 7.0 → 19.9 | 6.631 | 0.295, 0.01, fix round 1 (final defaults) |
| 23:19 | 18.9 → 19.7 | 8.988 | 0.339, 0.01, fix round 1 (final defaults) |
| 23:20 | 20.6 → 20.4 | 8.300 | 0.405, 0.01, fix round 1 (final defaults) |
| 23:48 | 15.3 → 100.3 | 6.849 | 0.293, 0.01, fix round 2 |

## Accuracy: every video, one play each, final defaults

| video | watcher | load | ms/frame | cpu s/s | skipped | reads | confirmed | wrong | missed |
|---|---|---|---|---|---|---|---|---|---|
| lot.mp4 | new | 32.4 | 64.3 | 1.557 | 59% | 49 | **9/10** | AXJL595 (list snap) | AXJL555 |
| driving.mp4 | new | 32.4 | 78.3 | 3.263 | 0% | 120 | **9/10** | none | AXJL555 |
| driving_night.mp4 | new | 32.4 | 83.0 | 3.585 | 0% | 120 | **9/10** | none | AXJL555 |
| lot.mp4 | old | 27.3 | 152.4 | 7.189 | 0% | 120 | 9/10 | AXJL595 (list snap) | AXJL555 |
| driving.mp4 | old | 27.3 | 103.3 | 7.178 | 0% | 120 | 9/10 | none | AXJL555 |
| driving_night.mp4 | old | 27.3 | 94.3 | 6.796 | 0% | 120 | 9/10 | none | AXJL555 |
| lot.mp4 | new, fix round 2 | 20.3 | 45.1 | 1.180 | 59% | 49 | **9/10** | AXJL595 (list snap) | AXJL555 |
| driving.mp4 | new, fix round 2 | 20.3 | 61.6 | 2.626 | 0% | 120 | **9/10** | none | AXJL555 |
| driving_night.mp4 | new, fix round 2 | 20.3 | 59.4 | 2.641 | 0% | 120 | **9/10** | none | AXJL555 |

- The new watcher gives the same 9/10, with the same single list snap on `lot.mp4`, at
  thresholds 0.004 and 0.006, and on every looped run.
- `AXJL555` is read as `AXJL595` on the lot and snapped to that list entry, which is the
  known list snap. On the driving videos it is never confirmed at all.
- The dashcam videos move all the time, so the gate never skips a frame there. The new
  watcher still uses 35% to 55% of the old CPU on them, across this session's runs. It gets this from the 2-thread
  reader with the OCR on the CPU, and from the cheap read path once every plate in view is
  confirmed.
- A wrong confirmation found during fix round 1:
  - Carrying reads let a strong misread in a confirmed plate's box (`MXR113` over
    `MXHR133`) build up agreement across expiries. On the looped lot it confirmed as a
    second plate, `MXH113`.
  - The fix: reads are never carried into a track in a confirmed plate's box (`7705a33`).
    The looped lot is back to the single list snap.

## Watcher tuning items (from the Task 3 review)

Each item has a focused test in `tests/test_watcher.py`. Each of those tests fails on HEAD
`019bd0c` and passes now.

**a. Direction: end medians scale with the window.**
- `k = max(2, min(16, len(window) // 3))`, down from `min(5, n // 3)`.
- A track in view for 30 s or more is judged on the plate's linear size (the square root of
  the area ratio) rather than its area. It is still while its chunk medians stay within
  1.25× in linear size, and approaching or leaving needs 1.35× or 0.75× in linear size.
- The reason: on a still scene the window is mostly sparse re-verify samples, and ±3 px of
  jitter per edge is about ±30% of a 36×20 px plate's area.
- A 36×20 px parked plate with ±3 px per-edge jitter, over 1000 seeded trials:

  | sampling | before | after |
  |---|---|---|
  | 8 fps for 40 s | 97.7% parked | 100% |
  | one re-verify read per 5 s for 60 s | 94.9% | 100% |
  | a 12-read burst, then one read per 5 s | 94.3% | 99.9% |

- A parked car that then pulls away still reads as leaving or left-to-right.

**b. Settling counts read passes, not sightings, and makes progress-aware exceptions.**
- An unconfirmed plate settles to the re-verify pace after `settle_reads` (12) read passes.
  A pass counts whether or not the plate was seen.
- Fix round 1 added two exceptions:
  - A plate one agreeing read short of `min_frames` gets `SETTLE_EXTRA` (6) more passes.
  - A plate first found by a re-verify read gets only `min_frames` passes. Nothing moved
    since the last full read, so it was there and simply missed. With a gate blip every 4 s
    (p=.25, q=.3), giving it the full 12 passes did not change confirmation by 60 s (0.95),
    but it raised the cost of a never-confirming plate by about 50%. That is why this rule
    stays.
- Fix round 1 also added carried reads:
  - When an unconfirmed track expires, its reads are remembered for `CARRY_S` (30 s).
  - A new track whose first read is at an overlapping box (IoU > 0.3 or containment > 0.6)
    and within one edit of those reads inherits them, so agreement continues across
    expiries.
  - Reads are never carried into a track in a confirmed plate's box.
- Fix round 2 made sure carried reads never decide a plate on their own:
  - A track holding carried reads confirms only a voted text that one of its own reads
    states exactly.
  - The carried reads are dropped once the track's own reads agree (2 or more) on a text
    other than the carried reads' voted text.
  - An unconfirmed track that expires in a confirmed plate's box is not remembered.
  - Without these rules, a car one edit apart from the last one in the same spot (fleet
    plates at a depot gate) could confirm the last car's plate. In the reviewer's repro, car
    A's two strong `ABC1234` reads outweighed car B's `ABC1235` reads in the character
    vote, and B's track confirmed `ABC1234`.
  - The reviewer's depot-gate simulation (`/tmp/rv8fix/fleet.py`, 200 seeds): A is read
    rarely, waits 20 s and leaves; B arrives 2 s or 10 s later and waits 30 s (p=.5, q=.5).
    Each cell is the count of B windows, out of 200, that confirmed A's plate, then the count
    that confirmed B's own plate:

    | plates | A reads | fix round 1 | fix round 2 | no carry at all |
    |---|---|---|---|---|
    | one edit apart | p=.25, q=.3 | 32 / 147 | 0 / 199 | 0 / 199 |
    | one edit apart | p=.5, q=.3 | 21 / 173 | 0 / 198 | 0 / 197 |
    | distinct | p=.25, q=.3 | 0 / 199 | 0 / 199 | not run |
    | distinct | p=.5, q=.3 | 0 / 198 | 0 / 198 | not run |

    Each row is the same at a 2 s and a 10 s gap. Carrying still helps car A itself: with
    carry, A confirmed during its stay in 93 of 200 runs, against 81 without it
    (p=.25, q=.3).
  - With fix round 2, the latency table below is unchanged except for one cell: p=.25,
    q=.3, 3 s arrival, no blips, by 60 s went from 0.68 to 0.67, which is one seed in 300.
- `38c4602` let a settled unconfirmed track expire unread after motion. Fix round 1 reverted
  that rule because it hurt gate latency.
- A never-confirming plate that the detector finds on only a fraction of reads, over 60 s of
  a still scene (40 seeds; the re-verify pace alone is 12 reads):

  | detection rate | reads before (avg / max) | reads now (avg / max) |
  |---|---|---|
  | 100% | 23 / 23 | 23 / 23 |
  | 50% | 53 / 86 | 21 / 27 |
  | 25% | 79 / 165 | 20 / 30 |

- The test checks 10 seeds with a cap of 30 reads. The worst of those 10 seeds is 27.

**Confirmation latency at a gate** (the reviewer's simulation, `/tmp/rv8/gate_sim.py`, 300
seeds):

- The plate is found on a fraction p of reads. A fraction q of those read it correctly
  (0.7), and the rest garble one character (0.55).
- The car pulls up for the arrival time shown (motion throughout), then waits. It sits
  either still or with a 1-frame motion blip every 4 s.
- Each cell is the share confirmed by 10 s / 30 s / 60 s, with the mean number of reads
  until confirmation in parentheses.
- The new watcher's rows are the same with or without the threshold change, because the
  simulation scripts the gate.

| p | q | arrival | blips | old `72a207c` | before fix `38c4602` | after fix round 1 |
|---|---|---|---|---|---|---|
| 1.00 | 0.5 | 1 s | none | 0.99 / 1.00 / 1.00 (6) | 0.99 / 1.00 / 1.00 (6) | 1.00 / 1.00 / 1.00 (6) |
| 1.00 | 0.5 | 3 s | none | 1.00 / 1.00 / 1.00 (6) | 1.00 / 1.00 / 1.00 (6) | 1.00 / 1.00 / 1.00 (6) |
| 1.00 | 0.3 | 1 s | none | 0.82 / 0.90 / 0.98 (10) | 0.82 / 0.90 / 0.98 (10) | 0.89 / 0.95 / 0.99 (10) |
| 1.00 | 0.3 | 1 s | every 4 s | 0.84 / 0.93 / 0.99 (10) | 0.84 / 0.93 / 0.99 (10) | 0.91 / 0.97 / 0.99 (10) |
| 0.50 | 0.5 | 1 s | none | 0.98 / 1.00 / 1.00 (12) | 0.75 / 0.83 / 0.90 (13) | 0.88 / 0.95 / 0.98 (12) |
| 0.50 | 0.5 | 3 s | none | 0.99 / 1.00 / 1.00 (12) | 0.96 / 0.97 / 0.98 (12) | 0.97 / 0.99 / 1.00 (12) |
| 0.50 | 0.5 | 1 s | every 4 s | 0.99 / 1.00 / 1.00 (12) | 0.80 / 0.97 / 1.00 (14) | 0.93 / 0.99 / 1.00 (12) |
| 0.50 | 0.5 | 3 s | every 4 s | 0.99 / 0.99 / 1.00 (12) | 0.97 / 0.99 / 1.00 (12) | 0.97 / 0.99 / 1.00 (12) |
| 0.50 | 0.3 | 1 s | none | 0.83 / 0.90 / 0.98 (21) | 0.39 / 0.50 / 0.59 (19) | 0.58 / 0.74 / 0.87 (18) |
| 0.50 | 0.3 | 3 s | none | 0.85 / 0.91 / 0.98 (20) | 0.76 / 0.79 / 0.81 (20) | 0.79 / 0.88 / 0.93 (19) |
| 0.50 | 0.3 | 1 s | every 4 s | 0.88 / 0.93 / 0.98 (20) | 0.43 / 0.69 / 0.90 (28) | 0.67 / 0.85 / 0.95 (19) |
| 0.50 | 0.3 | 3 s | every 4 s | 0.87 / 0.93 / 0.98 (20) | 0.76 / 0.88 / 0.95 (24) | 0.80 / 0.91 / 0.98 (20) |
| 0.25 | 0.5 | 1 s | none | 0.89 / 0.96 / 0.99 (25) | 0.26 / 0.32 / 0.36 (22) | 0.44 / 0.55 / 0.73 (21) |
| 0.25 | 0.5 | 3 s | none | 0.97 / 0.99 / 1.00 (25) | 0.57 / 0.60 / 0.63 (25) | 0.70 / 0.81 / 0.91 (24) |
| 0.25 | 0.5 | 1 s | every 4 s | 0.91 / 0.97 / 0.99 (25) | 0.30 / 0.48 / 0.66 (34) | 0.59 / 0.92 / 0.99 (25) |
| 0.25 | 0.5 | 3 s | every 4 s | 0.98 / 1.00 / 1.00 (25) | 0.58 / 0.71 / 0.82 (31) | 0.77 / 0.98 / 1.00 (25) |
| 0.25 | 0.3 | 1 s | none | 0.72 / 0.84 / 0.94 (41) | 0.10 / 0.12 / 0.15 (25) | 0.17 / 0.28 / 0.48 (26) |
| 0.25 | 0.3 | 3 s | none | 0.79 / 0.86 / 0.96 (42) | 0.28 / 0.29 / 0.32 (32) | 0.37 / 0.53 / 0.68 (33) |
| 0.25 | 0.3 | 1 s | every 4 s | 0.76 / 0.91 / 0.98 (39) | 0.13 / 0.22 / 0.34 (45) | 0.30 / 0.67 / 0.91 (38) |
| 0.25 | 0.3 | 3 s | every 4 s | 0.81 / 0.94 / 0.99 (40) | 0.29 / 0.39 / 0.50 (48) | 0.45 / 0.80 / 0.96 (39) |

Two regression tests pin the ruling's targets, each over 100 seeds with the same random
streams:

- `test_a_plate_read_half_the_time_at_a_gate_confirms_within_10_s`: p=.5, q=.5, 3 s arrival,
  no blips. 99 of 100 runs confirm within 10 s, against a threshold of 90.
- `test_a_rarely_read_plate_at_a_gate_still_confirms_within_60_s`: p=.25, q=.3, 3 s arrival,
  a blip every 4 s. 95 of 100 runs confirm within 60 s, against a threshold of 90.

**Residual regression:** a plate that is rarely read (p=.25) on a scene that stays perfectly
still after arrival still confirms more slowly than with the old watcher.

- By 60 s: 0.68 to 0.91, against the old watcher's 0.96 to 1.00.
- On a still scene only the re-verify reads come, one per 5 s.
- The old watcher read 12 *sightings* (about 48 passes at p=.25) before settling. It paid for
  that with 53 to 79 reads a minute on never-confirming plates.
- Variants tried during the fix, on 100 seeds, confirmation by 60 s for p=.25, q=.3, 3 s
  arrival, no blips:

  | variant | confirmed by 60 s | never-confirming flaky plate, reads avg / max |
  |---|---|---|
  | `SETTLE_EXTRA` 6 (chosen) | 0.68 | 21 / 27 at p=.5 |
  | `SETTLE_EXTRA` 12 | 0.73 | 21 / 27 at p=.5; a varying garble costs 28 / 54 |
  | no re-verify-born budget | 0.76 | 33 / 45 |
  | both | 0.80 | 33 / 45, and 43 / 73 for a varying garble |

- None of them closes the gap without giving back much of the settling saving, so the
  ruled values stay.

**c. A weak garble over a confirmed plate counts as seen.**
- On a re-verify read, a weak read (below `min_conf`) that is dropped because it
  contradicts a confirmed plate in its box now marks that track as seen, and its miss
  counter resets.
- `last_seen` is left alone, so a real newcomer that is only read weakly still gets its own
  track once the old one expires.

**d. An old track with fewer than 3 samples in its window reads `parked`.**
- This used to return `None`.
- A track's age is now `last_seen - first_seen`, the same as the dwell time the UI shows.

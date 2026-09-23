# Camera watcher CPU and video accuracy (Plan 2, Task 8)

Measured on 2026-09-22 on an Apple M4 (10 cores, 32 GB), macOS 26.5.2, onnxruntime 1.30.0,
OpenCV 5.0.0. "Old" is `platescan/watch.py` from branch `main` (`t-384` + `cct-xs-v1`,
fast-alpr's default providers, so CoreML for both models, and ONNX Runtime's default thread
count). "New" is `platescan/watcher.py` on `overhaul` with `make_reader("frame")`
(`t-384` on CoreML + `cct-xs-v2` on CPU, 2 threads), the motion gate at its default
threshold of 0.004, and the four watcher tuning items below.

## Result

| acceptance check | result |
|---|---|
| CPU per video-second on `lot.mp4` looped 3 times is at least 80% lower than old | **met**: 0.53 to 0.83 s/s new against 7.07 to 8.24 s/s old, 88% to 94% lower in every pairing (median runs: 0.555 against 7.807, 93% lower) |
| each video confirms at least 9/10 | **met**: 9/10 on all three, for old and new alike |
| no wrong confirmations beyond `AXJL555` → `AXJL595` | **met**: that list snap on `lot.mp4` is the only wrong plate, for old and new alike |
| `MotionGate.threshold` tuning | not needed; 0.004 is the only value tried |

Before the tuning items the new watcher only managed 1.87 to 2.69 s/s on the same test,
65% to 75% lower than old, which misses the target. The items, especially counting read
passes rather than sightings, are what got it to the target.

## How it was measured

`scripts/bench_video.py` feeds every frame of a video to `Watcher.process_frame` on the
video's own clock. `--loops N` plays the video N times back to back on one continuous clock,
so the static lot reaches its steady state. `--old DIR` drives the old watcher instead, set up
exactly as `main` ran it: a robust read of every frame and a JPEG encoded for every frame.
`--publish` makes the new watcher encode its MJPEG frame the way a live camera does. The old
watcher always does this.

`cpu` is `time.process_time()` measured around each `process_frame` call. This covers every
thread in the process, and video decoding is left out. It is divided by the video's length
in seconds, so above 1.0 the watcher needs more than one core to keep up at this frame rate.
Both watchers read every frame of the file: 10 fps for `lot.mp4` and 15 fps for the driving
videos. A live camera is capped at 8 fps (new) or 12 fps (old).

```bash
mkdir -p /tmp/platescan-old && git archive main platescan | tar -x -C /tmp/platescan-old
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish          # new, CPU
uv run python scripts/bench_video.py --old /tmp/platescan-old samples/lot.mp4 --loops 3   # old, CPU
uv run python scripts/bench_video.py samples/lot.mp4 --loops 3 --publish --no-gate  # new, gate off
uv run python scripts/bench_video.py samples/lot.mp4 samples/driving.mp4 samples/driving_night.mp4
uv run python scripts/bench_video.py --old /tmp/platescan-old samples/lot.mp4 samples/driving.mp4 samples/driving_night.mp4
```

**Load caveat:**

- Other agents were running tests, dev servers and benchmarks at the same time. The 1-minute
  load average ranged from 3 to 27 during these runs.
- `process_time` is less sensitive to load than wall time, but it is not immune to it: the
  same new run measured anywhere from 0.53 to 0.83 s/s.
- Old and new runs were interleaved so both saw the same load. Every pairing clears the
  target, including the worst new run against the best old run (0.833 against 7.071, 88%).
- `process_time` does not count work done on the Neural Engine or GPU, or in other
  processes. This favors the old watcher, which runs its OCR on CoreML as well. The
  system's `ANECompilerService` gained about 1.4 s of CPU time per run for old and new
  alike. The one exception, 17 s during an old run, coincided with a load spike from other
  agents.

## CPU: `lot.mp4` looped 3 times (360 frames, 36 s of video)

Interleaved, in the order shown. "Per play" splits the CPU figure across the three plays of
the video. The first play includes the start-up reads that confirm the ten plates.

| round | load (1 min) | watcher | ms/frame | cpu s/s | per play | skipped | reads | reduction |
|---|---|---|---|---|---|---|---|---|
| 1 | 7.0 | new | 20.9 | **0.555** | 0.634 / 0.575 / 0.457 | 69% | 112 | |
| 1 | 6.7 → 21.8 | old | 118.1 | **7.807** | 8.060 / 7.548 / 7.815 | 0% | 360 | 92.9% |
| 2 | 21.8 | new | 19.6 | **0.528** | 0.690 / 0.462 / 0.433 | 69% | 112 | |
| 2 | 20.5 → 15.7 | old | 110.7 | **8.238** | 8.164 / 8.357 / 8.193 | 0% | 360 | 93.6% |
| 3 | 15.7 | new | 23.2 | **0.614** | 0.814 / 0.525 / 0.503 | 69% | 112 | |
| 3 | 14.4 → 27.0 | old | 130.7 | **7.071** | 8.114 / 7.192 / 5.908 | 0% | 360 | 91.3% |
| later | 13.6 → 18.3 | new | 39.5 | **0.833** | 1.240 / 0.666 / 0.592 | 69% | 112 | 88.2% against the lowest old |

For reference, from the same session:

| variant | load | cpu s/s | skipped | reads | confirmed |
|---|---|---|---|---|---|
| new, gate off (`--no-gate`) | 27.0 | 2.594 | 0% | 360 | 9/10 |
| new before the tuning items (HEAD `019bd0c`), first run | 7.6 → 17.8 | 2.688 | 24% | 274 | 9/10 |
| new before the tuning items (HEAD `019bd0c`), rerun | 19.5 → 15.4 | 1.872 | 24% | 274 | 9/10 |
| new with items a to d only (before the after-motion part of item b) | 3.4 to 16.6 | 1.052 / 1.150 / 1.297 | 32% | 246 | 9/10 |
| old, first run (heavy load) | 17.8 → 39.3 | 6.185 | 0% | 360 | 9/10 |

**Where the new watcher still reads, per 12 s play.** Each read is classified by the
watcher's state just before it:

| play | reads (of 120 frames) | gate saw motion | still, waiting to see a confirmed plate again | still, an unconfirmed track settling | re-verify only |
|---|---|---|---|---|---|
| 1 | 42 | 15 | 11 | 16 | 0 |
| 2 | 35 | 7 | 20 | 8 | 0 |
| 3 | 35 | 7 | 20 | 8 | 0 |

- `lot.mp4` has a few moving frames in every play, and the loop seam adds one more. After
  each of them, every confirmed plate has to be seen again before stillness vouches for it.
  This is by design, so that a car that left while the scene was moving is noticed.
- Intermittently detected plates, `RHNP855` above all, take several reads to be seen again.
- The motion also produces new garbled tracks (`1LFW824`, `MXR113`), which get their settle
  passes.
- Motion comes every few seconds, so `reverify_s` (5 s) never runs out on its own. The pure
  re-verify pace would be 2.4 reads per play, and a real lot with less motion should come
  closer to it than this demo video does.

## Accuracy: every video, one play each

| video | watcher | load | ms/frame | cpu s/s | skipped | reads | confirmed | wrong | missed |
|---|---|---|---|---|---|---|---|---|---|
| lot.mp4 | new | 18.6 | 30.3 | 0.798 | 65% | 42 | **9/10** | AXJL595 (list snap) | AXJL555 |
| driving.mp4 | new | 18.6 | 66.2 | 2.773 | 0% | 120 | **9/10** | none | AXJL555 |
| driving_night.mp4 | new | 18.6 | 72.7 | 3.081 | 0% | 120 | **9/10** | none | AXJL555 |
| lot.mp4 | old | 14.3 | 105.0 | 7.883 | 0% | 120 | 9/10 | AXJL595 (list snap) | AXJL555 |
| driving.mp4 | old | 14.3 | 69.8 | 8.164 | 0% | 120 | 9/10 | none | AXJL555 |
| driving_night.mp4 | old | 14.3 | 73.2 | 8.212 | 0% | 120 | 9/10 | none | AXJL555 |
| lot.mp4 | new before the tuning items | 15.4 | 81.8 | 2.028 | 17% | 100 | 9/10 | AXJL595 (list snap) | AXJL555 |
| driving.mp4 | new before the tuning items | 15.4 | 91.5 | 3.433 | 0% | 120 | 9/10 | none | AXJL555 |
| driving_night.mp4 | new before the tuning items | 15.4 | 58.9 | 2.629 | 0% | 120 | 9/10 | none | AXJL555 |

- `AXJL555` is read as `AXJL595` on the lot and snapped to that list entry, which is the
  known list snap. On the driving videos it is never confirmed at all. Old and new behave
  the same way here.
- The looped runs in the CPU table also confirmed 9/10, with the same single list snap.
- The dashcam videos move all the time, so the gate never skips a frame there. The new
  watcher still uses about a third of the old CPU on them. It gets this from the 2-thread
  reader with the OCR on the CPU, and from the cheap read path once every plate in view is
  confirmed.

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

- A parked car that then pulls away still reads as leaving or left-to-right. Existing tests
  for approaching, left-to-right, and a car that drove in and sat still are unchanged.

**b. Settling counts read passes, not sightings.**
- `Track.attempts` counts the read passes run while the track was in view, whether or not
  the plate was seen. An unconfirmed plate settles after `settle_reads` passes.
- A plate first found by a re-verify read gets only `min_frames` passes. Nothing moved since
  the last full read, so it was there all along and simply missed. Without this rule, every
  re-find after an expiry restarted a full set of robust reads.
- After motion, a settled unconfirmed track no longer holds the scene at the full frame rate
  until it is seen again. Stillness only vouches for a plate that has been read since the
  last motion, so a garble that doesn't reappear simply expires.
- Confirmed tracks keep the old rule: they are read until seen again or expired, so a
  visit ends when the car really leaves.
- The after-motion part goes slightly beyond the review item. On this video it cut reads
  from 246 to 112 and CPU from about 1.1 to about 0.55 s/s, with the same accuracy.
- A still scene over 60 s with a never-confirming plate that the detector finds on only a
  fraction of reads (40 seeds; the re-verify pace alone is 12 reads):

  | detection rate | reads before (avg / max) | reads after (avg / max) |
  |---|---|---|
  | 100% | 23 / 23 | 23 / 23 |
  | 50% | 53 / 86 | 20 / 27 |
  | 25% | 79 / 165 | 18 / 27 |

**c. A weak garble over a confirmed plate counts as seen.**
- On a re-verify read, a weak read (below `min_conf`) that is dropped because it
  contradicts a confirmed plate in its box now marks that track as seen, and its miss
  counter resets.
- `last_seen` is left alone, so a real newcomer that is only read weakly still gets its own
  track once the old one expires.
- Before this change, a parked car whose re-verify reads came back garbled was let go after
  two re-verifies (13.2 s in the test).

**d. An old track with fewer than 3 samples in its window reads `parked`.**
- This used to return `None`.
- A track's age is now `last_seen - first_seen`, the same as the dwell time the UI shows.
  It used to be the time of the last sample in the direction window minus `first_seen`.

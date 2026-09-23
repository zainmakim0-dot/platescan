# Model choice (Plan 1, Task 6)

Measured on 2026-09-22 on an Apple M4 (10 cores, 32 GB), macOS 26. Software: onnxruntime 1.30.0,
fast-alpr 0.4.0, fast-plate-ocr 1.1.0 and open-image-models 0.6.0. Available providers:
CoreML, Azure and CPU.

## Result

| setting | value | set in |
|---|---|---|
| `PHOTO_MODELS` | `yolo-v9-t-384-license-plate-end2end` + `cct-s-v2-global-model` | `platescan/engine.py` |
| `FRAME_MODELS` | `yolo-v9-t-384-license-plate-end2end` + `cct-xs-v2-global-model` (coordinator ruling, fix round 1) | `platescan/engine.py` |
| `PROVIDERS` | `"auto"`: the detector gets `["CoreMLExecutionProvider", "CPUExecutionProvider"]` (just CPU when this onnxruntime has no CoreML) and the OCR gets `["CPUExecutionProvider"]` | `PlateReader._provider_lists` |
| `PlateReader.CONFIDENT` | 0.90 (unchanged) | `platescan/engine.py` |
| Step 4b ensemble | not adopted | |

`make_reader(kind="photo"|"frame", min_confidence, threads)` builds a reader from these
values. `DETECTOR, OCR = PHOTO_MODELS` keeps the old names working.

**What changed from the old defaults:**

- For photos, the OCR moves from `cct-xs-v1` to `cct-s-v2`. For frames, it moves to
  `cct-xs-v2`, by the coordinator's ruling in fix round 1 (see Step 2).
- The detector stays at `t-384`.
- `"auto"` no longer puts the OCR on CoreML. The next section explains why.

**Fix round 1 also changed** (details in the sections named):

- `vote_text` and `merge_reads` no longer let partial reads from a tile edge beat the full
  plate. Photo mode gets back the 4 EU plates it lost, and nothing else changes (Step 1,
  photo mode).
- CoreML's harmless empty-frame error is silenced (Follow-ups, item 3).

**Timing caveat:**

- Other agents were running tests and benchmarks at the same time, and the 1-minute load
  average ranged from 3 to 24.
- Accuracy numbers are exact and can be repeated. Wall-clock ms are noisy.
- For the ms criteria, this document uses the preflight table, which was measured on an
  idle machine, together with interleaved re-timings of the finalists. The interleaved runs
  give every configuration the same load.

## The CoreML finding (why "auto" changed)

CoreML rebuilds the OCR model every time the batch size changes. `BatchOcr` reads all the
plates in an image as one batch, so the batch size is the number of plates in view. On
CoreML, every change in the number of plates costs about 1 to 3 s with `cct-s-v2`, and
about 0.1 to 0.5 s with `cct-xs-v1`. The CPU has no such cost. Even at a fixed batch size,
CoreML runs the OCR no faster than the CPU. The detector's input size is fixed, so it
never rebuilds, and it runs 3 to 4 times faster on CoreML.

`uv run python scripts/bench_providers.py --pair yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model`
(this was the FRAME pair when it ran, and it is still the PHOTO pair). It prints the ms per
OCR call as the batch size changes:

```
coreml b1:13 b2:1009 b1:830 b2:1108 b3:1205 b1:941 b3:1223 b2:1101 b1:946
cpu    b1:16 b2:50   b1:13  b2:48   b3:52   b1:13  b3:65   b2:65   b1:15
```

An earlier run of the same test, using onnxruntime's default provider list, measured about
3 s per change for `cct-s-v2`: `b1:17 b2:2947 b1:2837 b2:2910 b3:2220 b1:3492 ...`. The same
run measured about 0.1 to 0.5 s per change for `cct-xs-v1`. In the same session,
the `t-384` detector took 4.2 ms on CoreML and 16.8 ms on CPU.

The same script also compares three provider layouts. Each runs `t-384` with `cct-s-v2` over
all 330 real photos, interleaved in chunks of 30:

```
plain mode, threads=2, 330 photos                photo mode (tiled+robust), threads=4, 30 photos
  layout          correct  wall ms  cpu ms          layout          correct  wall ms  cpu ms
  all-coreml     295/330     87.4    63.0           all-coreml      27/30    2037.4  3313.3
  all-cpu        297/330     23.1    65.4           all-cpu         27/30     766.2  4101.1
  split (auto)   295/330     16.3    44.0           split (auto)    27/30     393.4  2263.4
```

Two earlier runs of the same layout test put the split first every time:

- Load about 3: plain 12.8, 19.5 and 72.3 ms; photo 305, 511 and 1455 ms (split, CPU, CoreML).
- Load about 10: plain 19.2, 28.2 and 150.6 ms; photo 391, 743 and 2853 ms.

These runs gave the detector onnxruntime's default provider list, which is CoreML, then
Azure, then CPU. Since fix round 1 the detector gets the explicit list
`["CoreMLExecutionProvider", "CPUExecutionProvider"]`, which runs on the same provider.

The split is the fastest layout in both modes, and it uses the least CPU time: about 33%
less than all-CPU. That matters for the spec's CPU-burn goal. In the plain run the split
reads 2 fewer photos than all-CPU (295 vs 297). The cause is the CoreML detector's slightly
different numerics, and all-CoreML shows the same 295.

The old `"auto"` put everything on CoreML. That hid the rebuild cost in single-plate tests,
and it is why the synthetic benchmark measured 29 s per still with `cct-s-v2` on the old
layout (see the table below).

## Step 1: real photos, plain mode (both providers)

The data is the OpenALPR end-to-end benchmark: 222 US photos and 108 EU photos. A photo
counts as correct when any read equals the label. These runs used the old `"auto"`, with
everything on CoreML, so its ms column includes the rebuild cost.

```bash
uv run python scripts/bench_real.py --providers auto --show-misses --pairs <6 pairs>
uv run python scripts/bench_real.py --providers cpu  --show-misses --pairs <6 pairs>
```

| pair | auto US | auto EU | sum | ms (loaded) | cpu US | cpu EU | sum | ms (loaded) | preflight auto US/EU/ms | preflight cpu US/EU/ms |
|---|---|---|---|---|---|---|---|---|---|---|
| t-384 + xs-v1 (old) | 182 (82%) | 101 (94%) | 283 | 13.6 | 183 (82%) | 100 (93%) | 283 | 14.8 | 82/94/5.2 | 82/93/13.7 |
| **t-384 + s-v2** | 194 (87%) | 101 (94%) | **295** | 116.8 | 196 (88%) | 101 (94%) | **297** | 27.5 | 87/94/15.3 | 88/94/24.0 |
| t-384 + xs-v2 | 185 (83%) | 101 (94%) | 286 | 40.1 | 186 (84%) | 101 (94%) | 287 | 15.8 | 83/94/6.7 | 84/94/14.2 |
| t-640 + s-v2 | 195 (88%) | 100 (93%) | 295 | 108.4 | 193 (87%) | 100 (93%) | 293 | 45.5 | 88/93/19.6 | 87/93/40.1 |
| s-608 + s-v2 | 193 (87%) | 100 (93%) | 293 | 140.9 | 195 (88%) | 100 (93%) | 295 | 72.4 | 87/93/21.7 | 88/93/61.1 |
| t-640 + xs-v1 | 189 (85%) | 100 (93%) | 289 | 20.4 | 190 (86%) | 100 (93%) | 290 | 57.4 | not measured | not measured |

Top 3 across both providers: t-384 + s-v2 (592 across the two runs), then t-640 + s-v2
and s-608 + s-v2 (588 each). t-640 + xs-v1 is fourth (579).

**The EU set has a ceiling.** Seven of the 108 EU labels have the letter O where the plate
shows the digit 0. Every pair reads these plates with a 0:

`RKO99AN`, `RKO26AJ`, `RKO82AL`, `RK6O5AB`, `RK3OOAG`, `OYO9FEU`, `4BO4979`

The best possible EU score is therefore about 101/108, and the EU set barely separates the
pairs. The US set decides.

## Step 1: real photos, photo mode (tiled + robust), top 3

```bash
uv run python scripts/bench_real.py --mode photo --providers auto --show-misses --pairs \
  yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model \
  yolo-v9-t-640-license-plate-end2end:cct-s-v2-global-model \
  yolo-v9-s-608-license-plate-end2end:cct-s-v2-global-model
```

These runs use `"auto"`, which here means the split.

| pair | US | EU | US + EU | ms/photo (loaded) |
|---|---|---|---|---|
| **t-384 + s-v2** | 198 (89%) | 97 (90%) | **295** | 603 |
| t-640 + s-v2 | 199 (90%) | 95 (88%) | 294 | 456 |
| s-608 + s-v2 | 193 (87%) | 96 (89%) | 289 | 717 |

A first attempt ran on the old all-CoreML `"auto"`. It measured 198 / 97 for t-384 +
s-v2 at 2466 ms per photo, and it was stopped because of the rebuild cost.

Photo mode compared with plain mode, for t-384 + s-v2:

- US gains 4 photos (194 to 198).
- EU loses 4 photos (101 to 97). All four reads are truncated: `VW4X4WP→VW4X4W`,
  `RK755AJ→RK755A`, `SI819AK→SI819` and `RK346AL→RK346`.

Plain mode reads all four correctly. In photo mode, the 2x tiles cut through each plate
and produce partial reads, for example `RK346` and `K346AL` beside the full `RK346AL`. The
partial reads are as confident as the full read (about 1.0) and just as numerous, so the
length vote in `vote_text` ties. The tie goes to the most confident read, and that is a
partial one. This was checked by inspecting the reads before the merge.

**Fixed in fix round 1.** A read now counts as a truncation of a longer read (see
`_truncation_of`) when all of these hold:

- its text is a strict substring of the longer text;
- at least 75% of its box lies inside the longer read's box;
- its box stops short of the longer box on one side by at least 10% of the longer width.

Truncations of a read at 0.8 × best confidence or more take no part in the length vote. On
equal votes, a length with a strong read wins, then the longer text. The result's box,
country and alternatives come from the most confident read of the winning length (fix
round 2; before that, a read of a different length could supply them). `merge_reads` also
drops a partial read that ended up in a group of its own, such as `4WP` beside `VW4X4WP`,
when a confident full read covers it.

A first version counted any narrower box (≤ 95% width) as cut. It regressed two US photos:

- `us7` (`5VCF203`): two reads took the plate frame for a leading `1`. Eight full-width
  `5VCF203` reads were then treated as truncations of `15VCF203`, so `15VCF203` won. The
  one-sided 10% cut fixes this, because those boxes span the same plate.
- `wts-lg-000135` (`CWM3083`): the voted `WH3083` borrowed the confidence of the most
  confident 6-character read. That made it look confident enough to skip the rest of the
  robust ladder. The confidence floor again comes only from the most confident read
  overall.

Both cases are unit tests in `tests/test_vote.py`.

Fix round 2 changed where the box and country come from, not the confidence rule. The
photo-mode and synthetic numbers below were re-run after it and did not change: 198 + 101,
76.7% "+list", with identical miss lists.

```bash
uv run python scripts/bench_real.py --mode photo --show-misses --pairs \
  yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model
```

| t-384 + s-v2, photo mode | US | EU | US + EU |
|---|---|---|---|
| before the fix | 198 (89%) | 97 (90%) | 295 |
| **after the fix** | **198 (89%)** | **101 (94%)** | **299** |

Comparing the miss lists before and after the fix:

- The only change is that `RK346AL`, `RK755AJ`, `SI819AK` and `VW4X4WP` are read again.
- No US miss changed.
- The 7 remaining EU misses are the label ceiling.

The synthetic guard is also unchanged: 72.7% raw and 76.7% "+list", with an identical miss
list (`bench_models.py --photo-only --pairs <PHOTO pair>`). Plain mode never reaches
`vote_text` or `merge_reads`, so the plain tables above still hold.

## Step 1: synthetic guard (bench_models, "+list")

```bash
uv run python scripts/bench_models.py --providers auto --confident 0.90 --pairs \
  yolo-v9-t-384-license-plate-end2end:cct-xs-v1-global-model \
  yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model \
  yolo-v9-t-640-license-plate-end2end:cct-s-v2-global-model \
  yolo-v9-s-608-license-plate-end2end:cct-s-v2-global-model
```

The set is 16 degradations of `ten_cars.jpg` and `car1.png`, 176 plates in total. The guard
is a "+list" score of at least 80.1 − 5 = 75.1%.

| pair | raw | +list | guard | ms/still (loaded) | ms/frame (loaded) |
|---|---|---|---|---|---|
| t-384 + xs-v1 (old) | 72.2% | 80.1% (141/176) | baseline | 1508 | 29.6 |
| **t-384 + s-v2** | 72.7% | 76.7% (135/176) | **pass** | 2925 | 133.2 |
| t-640 + s-v2 | 72.2% | 73.9% (130/176) | fail | 2024 | 92.8 |
| s-608 + s-v2 | 73.3% | 75.0% (132/176) | fail (by 1 plate) | 2294 | 113.1 |

A first run on the old all-CoreML `"auto"` measured the following:

- t-384 + xs-v1: 72.2% / 80.1% at 2671 ms per still.
- t-384 + s-v2: 72.7% / 76.7% at **28985 ms per still** and 1174 ms per frame. That run was
  stopped.

## Step 2: decisions

- **PHOTO_MODELS = t-384 + s-v2.**
  - It has the highest US + EU score in photo mode (295, against 294 and 289).
  - It is the only one of the top 3 that passes the synthetic guard (76.7% ≥ 75.1%).
  - The spec expected t-640 or s-608 for photos. The measurement does not support that:
    both fail the guard, and neither beats t-384 in photo mode.
- **FRAME_MODELS = t-384 + xs-v2**, by the coordinator's ruling in fix round 1.
  - The brief's rule (highest plain-mode accuracy at ≤ 25 ms per photo) first picked
    t-384 + s-v2: 295 on `auto` and 297 on `cpu`, against 286 and 287 for xs-v2. t-640 +
    s-v2 tied at 295 and lost on ms.
  - The ruling overrides the rule for three reasons:
    - Live cameras vote across frames, so single-frame accuracy matters less.
    - The rule's ms figure is measured on real photos, which mostly hold one plate.
    - On the demo videos, with up to 10 plates per frame, xs-v2 confirms as many plates as
      s-v2 at about 30% of the cost per frame (the Video check table below).
  - Evidence: `scripts/bench_video.py` with the new frame reader gives 9/10 on each video,
    the same as s-v2. The ≥ 9/10 bar is met, so the change stands.
- **PROVIDERS = "auto"**, meaning the detector on CoreML and the OCR on CPU.
  - The rule says to use CoreML unless CPU measures faster for the chosen pairs.
  - Once the batch size changes, CPU is faster for the OCR, and CoreML is 3 to 4 times
    faster for the detector.
  - Applying the rule to each model gives the split. The split beats all-CPU in both modes
    (16.3 vs 23.1 ms plain, 393 vs 766 ms per photo) and uses about 33% less CPU time.
  - `"cpu"` and `"coreml"` still put both models on one provider, for experiments.

## Step 4: robust ladder threshold (CONFIDENT)

**Calibration.** Does `cct-s-v2` mean the same thing by 0.90 as `cct-xs-v1` did? This test
uses the best plain read per real photo:

```bash
uv run python scripts/bench_real.py --providers cpu --calibration --pairs \
  yolo-v9-t-384-license-plate-end2end:cct-xs-v1-global-model \
  yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model
```

| threshold | xs-v1: share ≥ t | xs-v1: right when ≥ t | s-v2: share ≥ t | s-v2: right when ≥ t |
|---|---|---|---|---|
| 0.80 | 85.4% | 93.6% | 91.2% | 94.7% |
| 0.85 | 84.2% | 93.9% | 90.0% | 94.9% |
| 0.90 | 82.1% | 94.8% | 87.8% | 95.2% |
| 0.95 | 75.4% | 95.6% | 85.4% | 95.4% |

The two models have the same precision above each threshold, within half a point. The
remaining errors are mostly the EU label ceiling and O/0 or I/1 confusions. `cct-s-v2`
simply reaches the threshold more often, because it is more accurate. The calibration has
not changed, so the rule does not call for a re-tune.

**Sweep, for confirmation.** `uv run python scripts/bench_models.py --providers auto
--confident <C> --pairs yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model`

| CONFIDENT | raw | +list | ms/still (loaded, not interleaved) |
|---|---|---|---|
| 0.85 | 72.7% | 76.7% | 2019 |
| 0.90 | 72.7% | 76.7% | 2925 |
| 0.95 | 72.7% | 76.7% | 4335 |

Accuracy is the same at all three thresholds. The ms column is not a like-for-like
comparison, because the load changed between runs. CONFIDENT stays at 0.90.

**Video check (first round).** At this point `scripts/bench_video.py` ran the old
`watch.Watcher` with `min_frames=3`, threads=2 and the providers of the time. The load was
about 4.

| OCR (t-384) | lot.mp4 | driving.mp4 | driving_night.mp4 | ms/frame (lot / driving / night) |
|---|---|---|---|---|
| xs-v1 (old) | 9/10 | 9/10 | 9/10 | 63 / 47 / 44 |
| s-v2 | 10/10 | 9/10 | 9/10 | 243 / 180 / 175 |
| xs-v2 | 10/10 | 9/10 | 9/10 | 69 / 53 / 54 |

- Every pair reports one wrong read on lot.mp4, `AXJL595`, which is the lookalike of
  `AXJL555`. The driving videos miss `AXJL555` with every pair.
- Each frame in these videos holds up to 10 plates. The s-v2 OCR costs about 13 ms per
  plate on CPU, against about 2 ms for xs-v1 or xs-v2, so a busy frame costs about 3.5
  times as much.

**Video check (fix round 1, the ruled frame reader).** Plan 2 has since moved
`scripts/bench_video.py` to the new `platescan.watcher.Watcher`. That watcher adds motion
gating and cheap reads for confirmed scenes, and it counts each confirmation's
`result.key`. By default it uses `make_reader("frame", min_confidence=0.3)`. These runs use
the fixed `vote_text`, and the load was about 4.

```bash
uv run python scripts/bench_video.py
uv run python scripts/bench_video.py --pair yolo-v9-t-384-license-plate-end2end:cct-s-v2-global-model
```

| OCR (t-384) | lot.mp4 | driving.mp4 | driving_night.mp4 | ms/frame (lot / driving / night) | CPU s per video s (lot / driving / night) |
|---|---|---|---|---|---|
| **xs-v2 (FRAME_MODELS)** | **9/10** | **9/10** | **9/10** | 46 / 42 / 44 | 1.26 / 1.87 / 2.02 |
| s-v2 | 9/10 | 9/10 | 9/10 (+1 wrong `FVZM054`) | 63 / 156 / 171 | 1.38 / 5.31 / 5.93 |

- xs-v2 keeps ≥ 9/10 on every video. It avoids s-v2's extra wrong read on
  driving_night, and on the driving videos it uses about a third of s-v2's CPU.
- The motion gate skips 17% of lot.mp4 frames with xs-v2 and 63% with s-v2. With the
  heavier model, fewer reads run on the still scene.
- Both miss `AXJL555` and report `AXJL595` on lot.mp4, as every pair did before.

## Step 4b: optional ensemble (not adopted)

**What was tested:** a second OCR (`cct-xs-v1`, on CPU) re-read every weak plate's zoomed
crops in the robust ladder, and the per-character vote included both models' reads. The
engine code was not changed. The test used a throwaway subclass whose `read()` was the real
one with that single call swapped.

**Result on the synthetic set:**

| | raw | +list |
|---|---|---|
| t-384 + s-v2 alone | 72.7% | 76.7% |
| t-384 + s-v2 with ensemble | 73.3% | 76.7% |

The "+list" score did not rise. The rule requires both the real photo-mode score and
"+list" to rise, so the ensemble fails. The real-photo run was skipped.

## Tests

- `uv run pytest tests/test_engine_integration.py tests/test_ocr_decode.py tests/test_vote.py
  tests/test_tiled.py tests/test_frame_voter.py tests/test_make_reader.py
  tests/test_engine_logging.py -q` gives 40 passed after fix round 1 (26 in the first
  round).
- After fix round 1, `uv run pytest -q` gives 238 passed.
  - `test_real_model_returns_alternatives` now also checks the OCR's country guess, because
    `cct-s-v2` has a region head.
- In the first round, `uv run pytest -q --ignore=tests/test_static.py` gave 138 passed and
  2 failed, with `tests/test_watcher.py` also ignored. That file was being edited by another task at the
  time. Both failures were there before this task: `tests/test_server.py` and
  `tests/test_server_lookup.py` serve `live.html` and `lot.html`, which the new web shell
  removed.
- `tests/test_make_reader.py` covers:
  - PHOTO vs FRAME model selection;
  - `PROVIDERS`;
  - rejection of an unknown `kind`;
  - the provider split for `"auto"`, including the CPU fallback without CoreML;
  - the ruled FRAME and PHOTO pairs.
- `tests/test_vote.py` covers the tile-truncation cases (`RK346AL`, `VW4X4WP`), the
  longer-text tie-break, and the two regressions of the first fix attempt (`us7`,
  `wts-lg-000135`).
- `tests/test_engine_logging.py` covers:
  - the empty-frame filter, which drops only that message;
  - `_quiet_onnx`, which installs the filter once on the detector's own logger;
  - a subprocess check with CoreML: three flat gray frames print nothing to stderr. The
    old setup printed 6 lines for them.

## Follow-ups this measurement surfaced

1. **Tile truncation in photo mode: fixed in fix round 1.** Photo mode read 295/330 and now
   reads 299/330. See Step 1, photo mode.
2. **Busy live scenes: resolved in fix round 1.** `FRAME_MODELS` now uses `cct-xs-v2`.
3. **CoreML log noise: fixed in fix round 1.**
   - The problem: on some frames with no plates (a flat gray frame reproduces it; an
     all-black frame does not), the CoreML detector's NMS gets a zero-size tensor.
     open-image-models catches the error and correctly returns no plates, but it logged a
     WARNING and onnxruntime printed an E-line for every such frame.
   - The fix has two parts, both in `_quiet_onnx`:
     - `_CoreMLEmptyFrameFilter` drops only records that contain both "has a dynamic
       shape" and "zero elements". It is installed on `open_image_models` and on
       `open_image_models.detection.core.yolo_v9.inference`, because a filter on a parent
       logger never sees a child logger's records.
     - `ort.set_default_logger_severity(4)` hides onnxruntime's C++ E-lines. Real inference
       errors still raise in Python.

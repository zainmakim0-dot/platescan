"""Wrapper around the detector + OCR models. Loads lazily, returns plain data."""
from __future__ import annotations

import logging
import os
from dataclasses import asdict, dataclass, replace
from typing import Protocol

import cv2
import numpy as np

from .normalize import clean_plate, confidence_score

# Chosen by measurement: docs/superpowers/plans/model-choice.md has the tables and the rule.
# PHOTO: highest real-photo accuracy in photo mode (tiled + robust).
# FRAME: highest plain-mode accuracy at <= 25 ms per image (live cameras).
PHOTO_MODELS = ("yolo-v9-t-384-license-plate-end2end", "cct-s-v2-global-model")
FRAME_MODELS = ("yolo-v9-t-384-license-plate-end2end", "cct-s-v2-global-model")
PROVIDERS = "auto"  # detector on CoreML when available, OCR on CPU (PlateReader._provider_lists)
DETECTOR, OCR = PHOTO_MODELS  # kept for callers that import the old names


@dataclass(frozen=True)
class PlateRead:
    text: str
    confidence: float  # 0..1, weakest character
    box: tuple[int, int, int, int]  # x1, y1, x2, y2 in source-image pixels
    chars: tuple[float, ...] = ()  # per-character confidence, same length as text (may be empty)
    country: str | None = None  # the OCR's country guess (v2 models), e.g. "Canada"
    country_conf: float = 0.0
    alts: tuple = ()  # per character: ((char, prob), ...) most likely first; may be empty

    def to_dict(self) -> dict:
        d = asdict(self)
        d["box"] = list(self.box)
        d["chars"] = list(self.chars)
        d["alts"] = [[list(p) for p in slot] for slot in self.alts]
        return d


def _moved(r: PlateRead, box) -> PlateRead:
    """Rebuild a read with a new box, keeping its country/alts instead of dropping them."""
    return replace(r, box=tuple(int(v) for v in box))


def vote_text(reads: list["PlateRead"]) -> "PlateRead":
    """Combine several reads of the same physical plate.

    If the most common text length wins, vote per character weighted by that character's
    confidence; otherwise fall back to the most confident single read. The returned box is
    the most confident read's box."""
    best = max(reads, key=lambda r: r.confidence)
    if len(reads) == 1:
        return best
    from collections import Counter, defaultdict
    # Reads far below the best one are noise (tile edges, blur, spurious boxes); they must
    # not outvote a single confident read just by being numerous.
    floor = max(0.25, 0.5 * best.confidence)
    reads = [r for r in reads if r.confidence >= floor] or [best]
    lengths = Counter(len(r.text) for r in reads)
    L, _ = max(lengths.items(), key=lambda kv: (kv[1], kv[0] == len(best.text)))
    same = [r for r in reads if len(r.text) == L]
    if len(same) == 1:
        return same[0] if same[0].confidence >= best.confidence * 0.8 else best
    text, confs = [], []
    for i in range(L):
        score: dict[str, float] = defaultdict(float)
        for r in same:
            c = r.chars[i] if len(r.chars) == L else r.confidence
            score[r.text[i]] += c + 1e-3
        ch, total = max(score.items(), key=lambda kv: kv[1])
        text.append(ch)
        confs.append(min(1.0, total / max(1, len(same))))
    voted = "".join(text)
    conf = round(min(confs), 4) if confs else 0.0
    # never report lower confidence than the best single read of the same text
    if voted == best.text:
        conf = max(conf, best.confidence)
    alts = best.alts if len(best.alts) == L and best.text == voted else ()
    return PlateRead(voted, conf, best.box, tuple(round(c, 4) for c in confs),
                     best.country, best.country_conf, alts)


class Reader(Protocol):
    def read(self, image: np.ndarray) -> list[PlateRead]: ...


def _quiet_onnx() -> None:
    # onnxruntime prints CoreML partition warnings on every model load.
    os.environ.setdefault("ORT_LOGGING_LEVEL", "3")
    logging.getLogger("open_image_models").setLevel(logging.ERROR)
    try:
        import onnxruntime as ort
        ort.set_default_logger_severity(3)
    except Exception:  # pragma: no cover - logging only
        pass


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])
    return inter / float(area(a) + area(b) - inter)


def _overlap_of_smaller(a, b) -> float:
    """Intersection as a fraction of the smaller box: catches a partial read of a plate
    that a tile edge sliced through, whose box sits inside the full plate's box."""
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area = lambda r: max(1, (r[2] - r[0]) * (r[3] - r[1]))
    return inter / float(min(area(a), area(b)))


def merge_reads(reads: list[PlateRead], iou_threshold: float = 0.4,
                containment: float = 0.6, vote: bool = True) -> list[PlateRead]:
    """Group detections of the same physical plate (from overlapping tiles / passes) and
    collapse each group to one read: a per-character vote when `vote`, else the most
    confident read. Result is sorted by confidence."""
    groups: list[list[PlateRead]] = []
    for r in sorted(reads, key=lambda p: p.confidence, reverse=True):
        for g in groups:
            k = g[0]
            if _iou(r.box, k.box) > iou_threshold or _overlap_of_smaller(r.box, k.box) > containment:
                g.append(r)
                break
        else:
            groups.append([r])
    out = [vote_text(g) if vote else g[0] for g in groups]
    out.sort(key=lambda p: p.confidence, reverse=True)
    return out


def tile_windows(w: int, h: int, tile: int = 640, overlap: float = 0.2):
    """Yield (x, y, x2, y2) windows covering the image with some overlap."""
    if max(w, h) <= tile:
        yield (0, 0, w, h)
        return
    step = int(tile * (1 - overlap))
    xs = list(range(0, max(1, w - tile + 1), step)) or [0]
    ys = list(range(0, max(1, h - tile + 1), step)) or [0]
    if xs[-1] + tile < w:
        xs.append(w - tile)
    if ys[-1] + tile < h:
        ys.append(h - tile)
    for y in ys:
        for x in xs:
            yield (max(0, x), max(0, y), min(w, x + tile), min(h, y + tile))


class PlateReader:
    """Detects plates in a BGR image and reads their text.

    Model files download to ~/.cache on first use (about 10 MB total).
    """

    def __init__(self, min_confidence: float = 0.0, detector: str = DETECTOR, ocr: str = OCR,
                 providers: str = "auto", threads: int = 0) -> None:
        self.min_confidence = min_confidence
        self.detector = detector
        self.ocr = ocr
        self.providers = providers
        self.threads = threads
        self._alpr = None
        self._ocr = None

    def load(self) -> None:
        if self._alpr is None:
            _quiet_onnx()
            import onnxruntime as ort
            from fast_alpr import ALPR

            det_prov, ocr_prov = self._provider_lists(self.providers)
            opts = None
            if self.threads:
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = self.threads
                opts.inter_op_num_threads = 1
            self._alpr = ALPR(detector_model=self.detector, ocr_model=self.ocr,
                              detector_providers=det_prov, ocr_providers=ocr_prov,
                              detector_sess_options=opts, ocr_sess_options=opts)
            from .ocr import BatchOcr
            self._ocr = BatchOcr(self._alpr.ocr.ocr_model)

    @staticmethod
    def _provider_lists(providers: str) -> tuple[list[str] | None, list[str]]:
        """(detector, OCR) execution providers; None means onnxruntime's default (CoreML
        first on a Mac).

        "auto" puts only the detector on CoreML. Its input is a fixed size, and it runs 3-4x
        faster there. The OCR stays on CPU. The OCR batch is one crop per plate, and CoreML
        rebuilds the model every time that batch size changes. That takes about 3 s for
        cct-s-v2, and CoreML is no faster than CPU even at a fixed batch size
        (docs/superpowers/plans/model-choice.md)."""
        cpu = ["CPUExecutionProvider"]
        coreml = ["CoreMLExecutionProvider", "CPUExecutionProvider"]
        return {"auto": (None, cpu), "cpu": (cpu, cpu), "coreml": (coreml, coreml)}[providers]

    CONFIDENT = 0.90

    def read(self, image: np.ndarray, tiled: bool = False, robust: bool = False,
             video: bool = False) -> list[PlateRead]:
        """Read plates in a BGR image.

        tiled:  also scan overlapping 640px windows at 1x and 2x so small plates in a
                wide photo are seen at a usable resolution (~0.25 s for a 12 MP photo).
        robust: escalate only as far as needed. A confident plain read returns in a few
                ms; otherwise add enhanced variants (sharpen / local contrast / deblur),
                re-read each weak plate from a 3x upscaled crop, and vote per character
                across everything that was seen.
        video:  a frame from a stream: keep the per-frame cost bounded (one enhanced
                variant, crop zoom, no tiles, no deblur). Consecutive frames and the
                tracker's vote do the rest."""
        self.load()
        reads = self._read_once(image)
        if not tiled and not robust:
            reads.sort(key=lambda p: p.confidence, reverse=True)
            return reads

        def confident(rs: list[PlateRead]) -> bool:
            return bool(rs) and all(r.confidence >= self.CONFIDENT for r in rs)

        if robust and not tiled and confident(reads):
            return merge_reads(reads)  # fast path: good frame, done in one pass

        if tiled:
            reads += self._read_tiles(image)
        merged = merge_reads(reads)
        if not robust or confident(merged):
            return merged

        # Weak or empty: enhanced full-image variants (tiled when the still was tiled).
        from .enhance import VARIANTS, sharpen, upscale
        for _, fn in (VARIANTS[:1] if video else VARIANTS):
            variant = fn(image)
            reads += self._read_once(variant)
            if tiled:
                reads += self._read_tiles(variant, scales=(1.0,))
        merged = merge_reads(reads)

        # Zoom in on plates that are still weak: 3x upscale of the crop, sharpened.
        h, w = image.shape[:2]
        for r in merged:
            if r.confidence >= self.CONFIDENT:
                continue
            x1, y1, x2, y2 = r.box
            mx, my = int((x2 - x1) * 0.6) + 8, int((y2 - y1) * 0.8) + 8
            cx1, cy1, cx2, cy2 = max(0, x1 - mx), max(0, y1 - my), min(w, x2 + mx), min(h, y2 + my)
            crop = image[cy1:cy2, cx1:cx2]
            if crop.size == 0:
                continue
            for img in (upscale(crop, 3.0), sharpen(upscale(crop, 3.0))):
                for c in self._read_once(img):
                    bx1, by1, bx2, by2 = c.box
                    box = (cx1 + bx1 // 3, cy1 + by1 // 3, cx1 + bx2 // 3, cy1 + by2 // 3)
                    reads.append(_moved(c, box))
        merged = merge_reads(reads)

        if video:
            return merged
        # Still garbage on plate-shaped boxes: assume camera motion and deblur the crops.
        weak = [r for r in merged if r.confidence < self.DEBLUR_BELOW and self._plate_shaped(r, w, h)]
        strong = [r for r in merged if r.confidence >= self.CONFIDENT]
        if weak and (not strong or len(weak) >= max(2, len(strong) // 2)):
            reads += self._deblur_pass(image, weak[: self.DEBLUR_MAX_CROPS])
            merged = merge_reads(reads)
        return merged

    @staticmethod
    def _plate_shaped(r: PlateRead, w: int, h: int) -> bool:
        bw, bh = r.box[2] - r.box[0], r.box[3] - r.box[1]
        if bw < 16 or bh < 6:
            return False
        return 1.5 <= bw / bh <= 7.0 and bw <= 0.4 * w

    DEBLUR_BELOW = 0.6
    DEBLUR_GOOD = 0.95
    DEBLUR_MAX_CROPS = 12

    def _deblur_pass(self, image: np.ndarray, weak: list[PlateRead]) -> list[PlateRead]:
        """Try motion-deblur kernels on each weak plate crop; remember what worked."""
        from .deblur import candidate_kernels, motion_kernel, wiener
        from .enhance import upscale
        h, w = image.shape[:2]
        out: list[PlateRead] = []
        best_kernel: tuple[int, float] | None = None
        for r in weak:
            x1, y1, x2, y2 = r.box
            mx, my = (x2 - x1) // 2 + 16, (y2 - y1) + 16
            cx1, cy1, cx2, cy2 = max(0, x1 - mx), max(0, y1 - my), min(w, x2 + mx), min(h, y2 + my)
            crop = image[cy1:cy2, cx1:cx2]
            if crop.size == 0:
                continue
            scale = min(3.0, 540.0 / max(1, crop.shape[1]))  # keep the FFT small
            big = upscale(crop, scale) if scale > 1.0 else crop
            best: tuple[float, PlateRead | None, tuple[int, float] | None] = (r.confidence, None, None)
            tried = 0
            for L, ang in candidate_kernels(best_kernel):
                tried += 1
                for c in self._read_once(wiener(big, motion_kernel(L, ang))):
                    if c.confidence > best[0]:
                        bx1, by1, bx2, by2 = c.box
                        box = (cx1 + int(bx1 / scale), cy1 + int(by1 / scale), cx1 + int(bx2 / scale), cy1 + int(by2 / scale))
                        best = (c.confidence, _moved(c, box), (L, ang))
                if best[0] >= self.DEBLUR_GOOD:
                    break
                if best_kernel is not None and tried >= 4 and best[0] < 0.3:
                    break  # the shared kernel and a few neighbours did nothing: give up on this crop
            if best[1] is not None:
                out.append(best[1])
                if best[0] >= self.DEBLUR_GOOD:
                    best_kernel = best[2]
        return out

    def _read_tiles(self, image: np.ndarray, scales=(1.0, 2.0)) -> list[PlateRead]:
        """Overlapping windows at the given scales; boxes mapped back to image coords."""
        out: list[PlateRead] = []
        for scale in scales:
            img = image if scale == 1.0 else cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            h, w = img.shape[:2]
            for x1, y1, x2, y2 in tile_windows(w, h):
                for r in self._read_once(img[y1:y2, x1:x2]):
                    bx1, by1, bx2, by2 = r.box
                    box = tuple(int(v / scale) for v in (bx1 + x1, by1 + y1, bx2 + x1, by2 + y1))
                    out.append(_moved(r, box))
        return out

    def _read_once(self, image: np.ndarray) -> list[PlateRead]:
        h, w = image.shape[:2]
        crops, boxes = [], []
        for d in self._alpr.detector.predict(image):
            b = d.bounding_box
            x1, y1, x2, y2 = max(0, int(b.x1)), max(0, int(b.y1)), min(w, int(b.x2)), min(h, int(b.y2))
            if x2 - x1 < 4 or y2 - y1 < 3:
                continue
            crops.append(image[y1:y2, x1:x2])
            boxes.append((x1, y1, x2, y2))
        reads: list[PlateRead] = []
        for box, o in zip(boxes, self._ocr.read(crops)):
            conf = round(confidence_score(list(o.chars)), 4) if o.chars else 0.0
            if not o.text or conf < self.min_confidence:
                continue
            reads.append(PlateRead(o.text, conf, box, o.chars, o.country, o.country_conf, o.alts))
        return reads


def make_reader(kind: str = "photo", min_confidence: float = 0.0, threads: int = 2) -> PlateReader:
    """A reader with the measured defaults: `kind` is "photo" (stills) or "frame" (live video)."""
    if kind not in ("photo", "frame"):
        raise ValueError(f"kind must be 'photo' or 'frame', not {kind!r}")
    det, ocr = PHOTO_MODELS if kind == "photo" else FRAME_MODELS
    return PlateReader(min_confidence=min_confidence, detector=det, ocr=ocr,
                       providers=PROVIDERS, threads=threads)


class FrameVoter:
    """Smooths live-camera reads across consecutive frames.

    Each incoming read is matched to a recent track by box overlap; the track's text is
    a confidence-weighted vote over its last `window` reads, so a raindrop or a glitchy
    frame that corrupts one character does not change the displayed plate. Tracks that
    have not been seen for `max_age` seconds are dropped."""

    def __init__(self, window: int = 7, max_age: float = 2.0) -> None:
        self.window = window
        self.max_age = max_age
        self._tracks: list[dict] = []

    def update(self, reads: list[PlateRead], now: float | None = None) -> list[PlateRead]:
        import time as _t
        now = _t.time() if now is None else now
        self._tracks = [t for t in self._tracks if now - t["last"] <= self.max_age]
        out: list[PlateRead] = []
        for r in reads:
            track = None
            for t in self._tracks:
                if _iou(r.box, t["box"]) > 0.3 or _overlap_of_smaller(r.box, t["box"]) > 0.6:
                    track = t
                    break
            if track is None:
                track = {"reads": [], "box": r.box, "last": now}
                self._tracks.append(track)
            track["reads"] = (track["reads"] + [r])[-self.window:]
            track["box"] = r.box
            track["last"] = now
            voted = vote_text(track["reads"])
            out.append(replace(voted, box=r.box))
        return out

    def reset(self) -> None:
        self._tracks.clear()

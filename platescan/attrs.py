"""Vehicle type and colour, locally.

Type comes from a small COCO detector (RF-DETR nano, Apache-2.0) run once per photo or once
per confirmed camera track. Colour is estimated from the body panel next to the plate: the
bumper band beside it and the bonnet/boot band above it, with glass, the plate and the
panel's own glare/shadow extremes trimmed out, then named in LAB by a per-pixel majority
vote. It is shown as an estimate.
"""
from __future__ import annotations

import logging
import threading
from collections import Counter
from dataclasses import asdict, dataclass

import cv2
import numpy as np

log = logging.getLogger("platescan")
KINDS = {"car": "car", "truck": "truck", "bus": "bus", "motorcycle": "motorcycle", "bicycle": "bicycle"}


@dataclass(frozen=True)
class Vehicle:
    kind: str | None
    score: float
    box: tuple[int, int, int, int] | None
    color: str | None
    rgb: tuple[int, int, int] | None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["box"] = list(self.box) if self.box else None
        d["rgb"] = list(self.rgb) if self.rgb else None
        return d


class VehicleDetector:
    MODEL = "rf-detr-nano-384-coco"

    def __init__(self, model: str = MODEL, threads: int = 2, min_score: float = 0.4) -> None:
        self.model, self.threads, self.min_score = model, threads, min_score
        self._det = None
        self._lock = threading.Lock()
        self._warming: threading.Thread | None = None
        self._warming_lock = threading.Lock()

    @property
    def ready(self) -> bool:
        """Loaded: detect() won't wait on the model (its first run downloads 115 MB)."""
        return self._det is not None

    def warm(self) -> None:
        """Load the model in a background thread, once. Callers that must not wait (a camera
        confirming a plate) skip attributes until `ready`."""
        with self._warming_lock:
            if self._det is not None or self._warming is not None:
                return
            self._warming = threading.Thread(target=self._warm, name="platescan-vehicle-model", daemon=True)
        self._warming.start()

    def _warm(self) -> None:
        try:
            self.load()
        except Exception as e:  # no network on the first run, say: photos still get plates
            log.warning("vehicle detector unavailable: %s", e)

    def load(self) -> None:
        # Double-checked locking: the cheap unlocked check keeps the common case (already
        # loaded) lock-free, while the lock around the actual build stops two threads that
        # both see `_det is None` from each constructing (and leaking) an ONNX session.
        # This is safe with a plain Lock -- load() finishes and releases before detect()
        # below takes the same lock again for predict(), so it's never re-entered.
        if self._det is None:
            with self._lock:
                if self._det is None:
                    self._det = self._build()

    def _build(self):
        from .engine import _quiet_onnx
        _quiet_onnx()
        import onnxruntime as ort
        from open_image_models import create_detector

        from .models import ensure_detection_model
        ensure_detection_model(self.model)  # refuses a file that isn't the pinned one
        opts = ort.SessionOptions()
        if self.threads:
            opts.intra_op_num_threads = self.threads
        return create_detector(self.model, conf_thresh=self.min_score, providers=["CPUExecutionProvider"],
                               sess_options=opts)

    def detect(self, image: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        self.load()
        with self._lock:
            results = self._det.predict(image)
        out = []
        for r in results:
            kind = KINDS.get(str(r.label).lower())
            if kind:
                b = r.bounding_box
                out.append((kind, round(float(r.confidence), 3), (int(b.x1), int(b.y1), int(b.x2), int(b.y2))))
        return out


def name_color(lab) -> str:
    """Name an OpenCV 8-bit LAB colour (L 0..255, a/b centred on 128)."""
    L, a, b = (float(v) for v in lab)
    da, db = a - 128.0, b - 128.0
    chroma = (da * da + db * db) ** 0.5
    if chroma < 16:
        if L > 215:
            return "white"
        if L > 150:
            return "silver"
        if L > 70:
            return "gray"
        return "black"
    # Hue bins measured on OpenCV LAB of reference paints: red ~34, orange ~64, brown ~54 (dark),
    # yellow ~97, beige ~90 (low chroma), green ~141, blue ~290, purple ~321.
    hue = (np.degrees(np.arctan2(db, da)) + 360.0) % 360.0
    if L < 35 and chroma < 25:
        return "black"
    if hue < 50 or hue >= 345:
        return "brown" if (L < 90 and chroma < 40) else "red"
    if hue < 80:
        if L < 120:
            return "brown"
        return "beige" if chroma < 30 else "orange"
    if hue < 115:
        if chroma < 30:
            return "beige"
        return "brown" if L < 120 else "yellow"
    if hue < 200:
        return "green"
    if hue < 305:
        return "blue"
    return "purple"


def _clip(box, w, h):
    x1, y1, x2, y2 = box
    return max(0, int(x1)), max(0, int(y1)), min(w, int(x2)), min(h, int(y2))


def _panels(plate_box, vehicle_box, w, h) -> list[tuple[int, int, int, int]]:
    px1, py1, px2, py2 = plate_box
    pw, ph = max(1, px2 - px1), max(1, py2 - py1)
    cx = (px1 + px2) / 2.0
    if vehicle_box:
        vx1, vy1, vx2, vy2 = vehicle_box
        vw, vh = vx2 - vx1, vy2 - vy1
        # The bonnet/boot band is centred on the *plate*, not the vehicle box: on a tightly
        # packed row of cars the detector's box often bleeds into a neighbour, and a band
        # centred on the plate stays over the right car. It targets roughly a fifth to half
        # of the way down the box, above where the grille (dark, chrome, not paint) starts.
        panels = [
            (max(vx1, cx - 1.0 * pw), vy1 + 0.20 * vh, min(vx2, cx + 1.0 * pw), min(vy1 + 0.50 * vh, py1 - 0.05 * ph)),
            (max(vx1 + 0.05 * vw, px1 - 1.5 * pw), py1, px1 - 0.15 * pw, py2),           # bumper, left of plate
            (px2 + 0.15 * pw, py1, min(vx2 - 0.05 * vw, px2 + 1.5 * pw), py2),           # bumper, right of plate
        ]
    else:
        panels = [
            (cx - 1.0 * pw, py1 - 3.2 * ph, cx + 1.0 * pw, py1 - 1.0 * ph),
            (px1 - 1.4 * pw, py1, px1 - 0.15 * pw, py2),
            (px2 + 0.15 * pw, py1, px2 + 1.4 * pw, py2),
        ]
    out = []
    for p in panels:
        x1, y1, x2, y2 = _clip(p, w, h)
        if x2 - x1 >= 4 and y2 - y1 >= 3:
            out.append((x1, y1, x2, y2))
    return out


def estimate_color(image: np.ndarray, plate_box, vehicle_box=None):
    h, w = image.shape[:2]
    pix = [image[y1:y2, x1:x2].reshape(-1, 3) for x1, y1, x2, y2 in _panels(plate_box, vehicle_box, w, h)]
    if not pix:
        return None
    px = np.concatenate(pix).astype(np.uint8)
    if len(px) < 30:
        return None
    if len(px) > 6000:
        px = px[np.random.default_rng(0).choice(len(px), 6000, replace=False)]
    lab = cv2.cvtColor(px.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    # Drop the darkest and brightest 30% of the panel: on a glossy bonnet that's mostly the
    # sky's specular streak and the shadow near the grille, not the paint itself. What is
    # left is named pixel by pixel and the panel's colour is whichever name wins the most
    # pixels -- steadier than clustering, which on a small, noisy panel can tip either way.
    lo, hi = np.percentile(lab[:, 0], (30.0, 70.0))
    mid = lab[(lab[:, 0] >= lo) & (lab[:, 0] <= hi)]
    if len(mid) < 10:
        mid = lab
    names = [name_color(p) for p in mid]
    winner = Counter(names).most_common(1)[0][0]
    swatch = mid[[n == winner for n in names]].mean(axis=0)
    bgr = cv2.cvtColor(np.uint8([[np.clip(swatch, 0, 255)]]), cv2.COLOR_LAB2BGR)[0, 0]
    return winner, (int(bgr[2]), int(bgr[1]), int(bgr[0]))


def describe(image: np.ndarray, plate_box, detections) -> Vehicle | None:
    px = (plate_box[0] + plate_box[2]) / 2
    py = (plate_box[1] + plate_box[3]) / 2
    inside = [d for d in detections if d[2][0] <= px <= d[2][2] and d[2][1] <= py <= d[2][3]]
    best = min(inside, key=lambda d: (d[2][2] - d[2][0]) * (d[2][3] - d[2][1])) if inside else None
    color = estimate_color(image, plate_box, best[2] if best else None)
    if best is None and color is None:
        return None
    return Vehicle(best[0] if best else None, best[1] if best else 0.0, best[2] if best else None,
                   color[0] if color else None, color[1] if color else None)

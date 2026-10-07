"""The one path from pixels to a plate result, shared by the web app, cameras, video jobs
and the CLI: read -> plate format -> plate list -> vehicle -> (optionally) saved event."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import numpy as np

from . import formats
from .attrs import Vehicle, describe
from .engine import PlateRead
from .normalize import clean_plate
from .registry import Match, match_any
from .store import DEFAULT_SETTINGS

log = logging.getLogger("platescan")


def crop_plate(image: np.ndarray, box, pad: float = 0.15) -> np.ndarray:
    h, w = image.shape[:2]
    x1, y1, x2, y2 = box
    px, py = int((x2 - x1) * pad) + 2, int((y2 - y1) * pad) + 2
    return image[max(0, y1 - py):min(h, y2 + py), max(0, x1 - px):min(w, x2 + px)].copy()


@dataclass
class PlateResult:
    read: PlateRead
    key: str
    display: str
    region: str | None
    region_name: str | None
    corrected: bool
    candidates: list[dict]
    match: Match | None
    vehicle: Vehicle | None
    crop: np.ndarray | None = None
    event_id: int | None = None
    alerts: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = self.read.to_dict()
        d.update(plate=self.key, display=self.display, region=self.region, region_name=self.region_name,
                 corrected=self.corrected, candidates=self.candidates,
                 record=self.match.to_dict() if self.match else None,
                 vehicle=self.vehicle.to_dict() if self.vehicle else None,
                 event_id=self.event_id, alerts=self.alerts)
        return d


class Recognizer:
    def __init__(self, reader, registry=None, vehicles=None, settings=None) -> None:
        self.reader = reader
        self.registry = registry
        self.vehicles = vehicles
        self.settings = settings or (lambda: DEFAULT_SETTINGS)
        self._vehicles_broken = False

    def analyze(self, image: np.ndarray, mode: str = "photo") -> list[PlateResult]:
        """One picture: "photo" runs the whole robust ladder and estimates the vehicle, "plain"
        is a single read (the CLI's --fast). Camera frames go through a Watcher instead."""
        if mode == "photo":
            reads = self.reader.read(image, tiled=True, robust=True)
        elif mode == "plain":
            reads = self.reader.read(image)
        else:
            raise ValueError(f'mode must be "photo" or "plain", not {mode!r}')
        s = self.settings()
        reads = [r for r in reads if r.confidence >= s["min_confidence"]]
        attrs = mode == "photo"
        dets = self.vehicle_detections(image) if attrs and reads else []
        return [self.resolve(r, image, dets, attrs) for r in reads]

    def detector_loading(self) -> bool:
        """True while the vehicle model is not loaded yet (its first run downloads 115 MB), and
        starts loading it in the background. A caller that must not wait on it skips attributes."""
        v = self.vehicles
        if v is None or self._vehicles_broken or not self.settings()["vehicle_attrs"] or getattr(v, "ready", True):
            return False
        warm = getattr(v, "warm", None)
        if warm is not None:
            warm()
        return True

    def vehicle_detections(self, image: np.ndarray) -> list:
        if self.vehicles is None or self._vehicles_broken or not self.settings()["vehicle_attrs"]:
            return []
        try:
            return self.vehicles.detect(image)
        except Exception as e:  # a missing model download must not break plate reading
            log.warning("vehicle detector unavailable: %s", e)
            self._vehicles_broken = True
            return []

    def resolve(self, read: PlateRead, image: np.ndarray | None = None, detections=(),
                attrs: bool = False) -> PlateResult:
        s = self.settings()
        regions = s["home_regions"]
        res = formats.resolve(read.text, read.chars, regions)
        m = match_any(self.registry, read.text, read.chars, regions) if self.registry is not None else None
        if m is not None:
            key, display = clean_plate(m.record.plate), m.record.plate
        else:
            key, display = res.key, res.display
        cands = []
        for c in formats.candidates(read.text, read.chars, read.alts, regions):
            if c.key == key:
                continue
            listed = bool(self.registry is not None and self.registry.lookup_exact(c.key))
            cands.append({"plate": c.key, "display": c.display, "score": c.score, "listed": listed})
        vehicle = None
        if attrs and image is not None and s["vehicle_attrs"]:
            try:
                vehicle = describe(image, read.box, detections)
            except Exception as e:  # a bad crop or model hiccup must not break plate reading
                log.warning("vehicle attributes unavailable: %s", e)
        crop = crop_plate(image, read.box) if image is not None else None
        region = res.region if res.key == key or m is None else formats.resolve(key, (), regions).region
        region_name = formats.REGIONS[region].name if region else None
        return PlateResult(read, key, display, region, region_name, res.corrected, cands, m, vehicle, crop)

    def event_fields(self, r: PlateResult, source: str, when: float, camera_id=None, job_id=None,
                     video_ts=None, image: np.ndarray | None = None) -> dict:
        """The event row for a result. `image` is the picture the read came from: its size is
        the coordinate space of `box` (the saved frame may be scaled down), so a viewer can
        scale the box onto whatever copy it shows."""
        rec = r.match.record if r.match else None
        h, w = image.shape[:2] if image is not None else (None, None)
        return dict(
            plate=r.key, display=r.display, read=r.read.text, confidence=r.read.confidence,
            chars=list(r.read.chars), region=r.region, country=r.read.country, source=source,
            camera_id=camera_id, job_id=job_id, video_ts=video_ts, first_seen=when, last_seen=when,
            match_kind=r.match.kind if r.match else None,
            record_id=rec.record_id if rec else None, special_code=rec.special_code if rec else None,
            vehicle_type=r.vehicle.kind if r.vehicle else None,
            vehicle_color=r.vehicle.color if r.vehicle else None,
            vehicle_rgb=list(r.vehicle.rgb) if r.vehicle and r.vehicle.rgb else None,
            box=list(r.read.box), image_w=w, image_h=h,
        )

    def save(self, store, results: list[PlateResult], image: np.ndarray | None, source: str,
             when: float | None = None, camera_id=None, job_id=None, video_ts=None) -> list[int]:
        when = time.time() if when is None else when
        save_images = self.settings()["save_images"]
        ids = []
        for r in results:
            eid = store.add_event(**self.event_fields(r, source, when, camera_id, job_id, video_ts, image))
            if save_images:
                try:
                    store.save_media(eid, frame=image, crop=r.crop, when=when)
                except Exception as e:  # disk full etc.: keep the event, lose the pictures
                    log.warning("could not save images for event %s: %s", eid, e)
            r.event_id = eid
            ids.append(eid)
        return ids

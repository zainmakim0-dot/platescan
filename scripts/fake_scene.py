"""A made-up parking lot with cars coming and going, drawn live for scripts/fake_camera.py.

Two gate cameras, the way real parking-lot plate cameras are set up: one faces the entrance
lane, one faces the exit lane, and each sees cars drive toward it, stop at the barrier while
the arm lifts, and drive on underneath. A car that comes in parks for a while (unseen), then
leaves through the exit, so the same plate shows up on the entrance camera and later on the
exit camera.

The cars are the nine fully visible fronts from samples/ten_cars.jpg (their plates are real
reads for the app). The windscreens and roofs above the hood are drawn, because in that photo
they overlap the neighbouring cars. The lane is that photo's own sky, trees and asphalt.

Everything is made to look like a cheap camera: low resolution, washed-out colour, grain,
blocky JPEG, a slow frame rate, a date stamp, and now and then a frozen or torn frame.
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
PHOTO = ROOT / "samples" / "ten_cars.jpg"

# Plate boxes in samples/ten_cars.jpg, left to right (AXJL-555 is cut off by the photo's edge).
PLATES = [
    ("RCKW-386", (50, 542, 129, 577)), ("LVJY-164", (217, 517, 292, 565)), ("DSMM-012", (343, 500, 413, 539)),
    ("LXZV-892", (477, 493, 543, 537)), ("LLHW-824", (583, 493, 646, 535)), ("RHNP-855", (699, 491, 760, 533)),
    ("BEPC-330", (797, 495, 861, 535)), ("MXHR-133", (899, 487, 960, 523)), ("RJRH-958", (1009, 482, 1068, 517)),
]

W, H = 960, 540          # drawn at this size, then degraded to the output size
HORIZON = 128            # where the lane meets the tree line (the camera is up a pole, looking down)
CAR_M = 1.8              # a car's width in metres
F = 1500.0               # focal length in pixels (sets how big a car is at a distance)
CAM_H = 2.1              # camera height in metres
K = F * CAM_H            # a point on the ground Z metres away is at HORIZON + K / Z
STOP_Z = 9.0             # where the first car's bumper waits for the barrier
ARM_Z = 8.2
GAP_Z = 7.5              # queued cars keep this far apart
FAR_Z = 48.0             # where a car appears
GONE_Z = 1.1             # past this it has driven under the camera

QUALITY = {
    #          output size     jpeg  noise  blur  washed
    "ok":    ((960, 540),     70,   3.0,   0,    0.10),
    "bad":   ((640, 360),     32,   7.0,   3,    0.28),
    "awful": ((480, 270),     18,  11.0,   3,    0.38),
}


# ---- the cars ------------------------------------------------------------------------------

@dataclass
class Sprite:
    plate: str
    rgba: np.ndarray       # the car front, with alpha
    body_w: float          # the car's width in sprite pixels
    ground_y: float        # the row where the tyres meet the ground


def _front(img: np.ndarray, plate: str, pbox) -> Sprite:
    """Cut one car's front out of the photo and draw its windscreen and roof above the hood."""
    ih, iw = img.shape[:2]
    px0, py0, px1, py1 = pbox
    pw = px1 - px0
    cx = (px0 + px1) / 2

    def P(fx, fy):
        return [cx + fx * pw, py1 + fy * pw]

    # the real pixels: bumper, lights, grille and hood (a little narrower on the right, where
    # the next car along starts)
    body = np.array([P(-.9, .42), P(-1.07, -.2), P(-1.05, -1.0), P(-.92, -1.75), P(-.78, -2.12),
                     P(.74, -2.12), P(.86, -1.75), P(.96, -1.0), P(.98, -.2), P(.84, .42)], np.int32)
    mask = np.full((ih, iw), cv2.GC_BGD, np.uint8)
    cv2.fillPoly(mask, [body], cv2.GC_PR_FGD)
    core = cv2.erode(np.where(mask == cv2.GC_PR_FGD, 255, 0).astype(np.uint8),
                     np.ones((int(pw * .35),) * 2, np.uint8))
    mask[core > 0] = cv2.GC_FGD
    cv2.grabCut(img, mask, None, np.zeros((1, 65)), np.zeros((1, 65)), 4, cv2.GC_INIT_WITH_MASK)
    alpha = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    alpha = cv2.morphologyEx(alpha, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    x0, x1 = int(cx - 1.25 * pw), int(cx + 1.25 * pw)
    y0, y1 = int(py1 - 3.3 * pw), int(py1 + .5 * pw)
    cw, ch = x1 - x0, y1 - y0
    rgb = np.zeros((ch, cw, 3), np.uint8)
    a = np.zeros((ch, cw), np.uint8)
    sx0, sy0, sx1, sy1 = max(0, x0), max(0, y0), min(iw, x1), min(ih, y1)
    rgb[sy0 - y0:sy1 - y0, sx0 - x0:sx1 - x0] = img[sy0:sy1, sx0:sx1]
    a[sy0 - y0:sy1 - y0, sx0 - x0:sx1 - x0] = alpha[sy0:sy1, sx0:sx1]

    # the hood's colour, and where its top edge really is
    hood = np.zeros((ih, iw), np.uint8)
    cv2.fillPoly(hood, [np.array([P(-.6, -1.95), P(.6, -1.95), P(.7, -1.45), P(-.7, -1.45)], np.int32)], 255)
    sel = img[(hood > 0) & (alpha > 0)]
    colour = np.median(sel, axis=0) if len(sel) else np.array([120, 120, 120])
    mid = slice(int(cx - .45 * pw - x0), int(cx + .45 * pw - x0))
    rows = np.nonzero(a[:, mid].max(axis=1) > 0)[0]
    hood_top = (rows.min() if len(rows) else int(py1 - 2.1 * pw - y0)) + 3

    def L(fx, y):
        return [cx + fx * pw - x0, y]

    cab_h = .72 * pw
    top = hood_top - cab_h
    cabin = np.array([L(-.84, hood_top), L(-.64, top + .08 * pw), L(-.54, top), L(.54, top),
                      L(.64, top + .08 * pw), L(.84, hood_top)], np.int32)
    drawn = np.zeros_like(a)
    cv2.fillPoly(drawn, [cabin], 255)
    drawn[a > 0] = 0  # never paint over real pixels
    ys, xs = np.nonzero(drawn)
    shade = 0.75 + 0.25 * (ys - top) / max(1.0, hood_top - top)
    rgb[ys, xs] = np.clip(colour[None, :] * shade[:, None] * 0.9, 0, 255).astype(np.uint8)

    glass = np.array([L(-.75, hood_top), L(-.57, top + .13 * pw), L(.57, top + .13 * pw), L(.75, hood_top)], np.int32)
    gm = np.zeros_like(a)
    cv2.fillPoly(gm, [glass], 255)
    gm[a > 0] = 0
    ys, xs = np.nonzero(gm)
    if len(ys):
        t = (ys - ys.min()) / max(1, ys.max() - ys.min())             # 0 at the top of the glass
        u = (xs - xs.min()) / max(1, xs.max() - xs.min())
        streak = np.exp(-((u - .25 - .3 * t) ** 2) / .006)            # one soft reflection
        col = (np.array([26, 23, 21], np.float32) * (.8 + .4 * t[:, None])
               + np.array([80, 74, 68], np.float32) * ((1 - t) * .3)[:, None]
               + 45 * streak[:, None])
        rgb[ys, xs] = np.clip(col, 0, 255).astype(np.uint8)
    for sgn in (-1, 1):  # mirrors
        m = np.array([L(sgn * .84, hood_top - .02 * pw), L(sgn * 1.04, hood_top - .08 * pw),
                      L(sgn * 1.03, hood_top + .1 * pw), L(sgn * .84, hood_top + .1 * pw)], np.int32)
        cv2.fillPoly(rgb, [m], tuple(int(c * .5) for c in colour))
        cv2.fillPoly(drawn, [m], 255)
    rng = np.random.default_rng(hash(plate) & 0xFFFF)
    grain = rng.normal(0, 4, rgb.shape)
    rgb = np.where((drawn > 0)[..., None], np.clip(rgb + grain, 0, 255), rgb).astype(np.uint8)
    a = np.maximum(a, drawn).astype(np.float32)
    gy = int(py1 + .12 * pw - y0)
    fade = np.clip(1 - (np.arange(ch) - gy) / max(1.0, .28 * pw), 0, 1)
    a = cv2.GaussianBlur((a * fade[:, None]).astype(np.uint8), (3, 3), 0)
    return Sprite(plate, np.dstack([rgb, a]), body_w=2.05 * pw, ground_y=py1 + .42 * pw - y0)


def build_sprites() -> list[Sprite]:
    img = cv2.imread(str(PHOTO))
    if img is None:
        raise SystemExit(f"cannot read {PHOTO}")
    return [_front(img, plate, box) for plate, box in PLATES]


# ---- the lane --------------------------------------------------------------------------------

def _homography(cx: float) -> np.ndarray:
    """Ground plane (X metres across, Z metres ahead) -> screen, for the camera up its pole."""
    return np.array([[F, cx, 0.0], [0.0, HORIZON, K], [0.0, 1.0, 0.0]])


def build_lane(side: str, seed: int) -> np.ndarray:
    """The empty view from one gate camera: sky and trees from the photo, then the asphalt lane
    in perspective with its lines, kerbs and grass verges. The barrier is drawn per frame."""
    img = cv2.imread(str(PHOTO))
    rng = np.random.default_rng(seed)
    out = np.zeros((H, W, 3), np.uint8)

    # sky, towers and trees: the top of the photo (above the parked cars' roofs)
    band = img[0:272]                        # stop above the darkest tree bases
    if side == "exit":
        band = band[:, ::-1]
    scale = W * 1.25 / band.shape[1]
    band = cv2.resize(band, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    off = int((band.shape[1] - W) * (0.2 if side == "entrance" else 0.7))
    band = band[:, off:off + W]
    base = int(HORIZON + K / 89) + 4        # the far end of the asphalt: the trees stand there
    bh = min(band.shape[0], base)
    out[base - bh:base] = band[band.shape[0] - bh:]
    if base - bh > 0:  # top up the sky if the band is short
        out[:base - bh] = band[0:1].mean(axis=(0, 1))

    # a flat ground texture: X from -32 to 32 m (wide enough to fill the frame's far corners),
    # Z from 1 to 90 m, 32 px per metre
    ppm, half = 32, 32
    tw, th = 2 * half * ppm, 89 * ppm
    patch = img[700:784, 300:1160]
    reps = (th // patch.shape[0] + 1, tw // patch.shape[1] + 1)
    tex = np.tile(patch, (reps[0], reps[1], 1))[:th, :tw].copy()
    tex = cv2.addWeighted(tex, .85, cv2.GaussianBlur(tex, (0, 0), 25), .15, 0)

    def u(x):  # metres across -> texture column
        return int((x + half) * ppm)

    def v(z):  # metres ahead -> texture row (row 0 is the far end)
        return int((90 - z) * ppm)

    lane = 1.9
    # verges: the photo's foliage, darkened and blurred into rough grass
    leaf = cv2.GaussianBlur(img[150:290, 380:780], (0, 0), 2)
    leaf = cv2.resize(leaf, (tw // 3, leaf.shape[0] * 2))
    grass = np.tile(leaf, (th // leaf.shape[0] + 1, tw // leaf.shape[1] + 1, 1))[:th, :tw]
    grass = (grass.astype(np.float32) * np.array([.8, .94, .82])).astype(np.uint8)
    tex[:, :u(-lane - 1.2)] = grass[:, :u(-lane - 1.2)]
    tex[:, u(lane + 1.2):] = grass[:, u(lane + 1.2):]
    for x in (-lane - 1.2, lane + 1.2):  # kerbs
        cv2.rectangle(tex, (u(x) - 8, 0), (u(x) + 8, th), (150, 150, 146), -1)
    for x in (-lane, lane):  # solid edge lines
        cv2.rectangle(tex, (u(x) - 5, 0), (u(x) + 5, th), (182, 182, 178), -1)
    cv2.rectangle(tex, (u(-lane), v(ARM_Z - .4)), (u(lane), v(ARM_Z - .4) + 16), (190, 190, 186), -1)  # stop line
    for z in np.arange(12, 60, 6.0):  # chevrons painted up the lane
        cv2.line(tex, (u(-.7), v(z)), (u(0), v(z + .9)), (170, 170, 166), 10)
        cv2.line(tex, (u(.7), v(z)), (u(0), v(z + .9)), (170, 170, 166), 10)
    stains = rng.integers(0, 255, (th // 8, tw // 8)).astype(np.float32)
    stains = cv2.resize(cv2.GaussianBlur(stains, (0, 0), 3), (tw, th))
    tex = np.clip(tex.astype(np.float32) * (0.92 + 0.08 * stains[..., None] / 255), 0, 255).astype(np.uint8)

    cx = W / 2 + (40 if side == "entrance" else -40)
    A = np.array([[1 / ppm, 0, -half], [0, -1 / ppm, 90], [0, 0, 1]])  # texture (u, v) -> ground (X, Z)
    Hm = _homography(cx) @ A
    ground = cv2.warpPerspective(tex, Hm, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    covered = cv2.warpPerspective(np.full((th, tw), 255, np.uint8), Hm, (W, H))
    covered[:HORIZON + 2] = 0
    far_y = HORIZON + K / 89
    haze = (np.clip((np.arange(H) - far_y) / 55.0, 0, 1) ** .8)[:, None, None]  # the far end fades into haze
    ground = (ground * haze + np.array([150, 155, 150]) * (1 - haze)).astype(np.uint8)
    out = np.where(covered[..., None] > 0, ground, out)
    return out


@dataclass
class Gate:
    side: str                        # entrance | exit
    base: np.ndarray                 # the empty lane
    cx: float
    post_x: float = 0.0
    arm: float = 0.0                 # 0 down, 1 up
    cars: list = field(default_factory=list)


def _screen(cx, X, Z):
    return cx + F * X / Z, HORIZON + K / Z


def _draw_car(frame: np.ndarray, sprite: Sprite, cx: float, Z: float, lateral: float, blur: int) -> None:
    w_px = F * CAR_M / Z
    s = w_px / sprite.body_w
    if s <= 0.02:
        return
    sw, sh = max(1, int(sprite.rgba.shape[1] * s)), max(1, int(sprite.rgba.shape[0] * s))
    if sw > 4 * W:
        return
    spr = cv2.resize(sprite.rgba, (sw, sh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    if blur > 1:
        k = np.zeros((blur, 1), np.float32)
        k[:] = 1 / blur
        spr = cv2.filter2D(spr, -1, k)
    x_mid, y_ground = _screen(cx, lateral, Z)
    _shadow(frame, x_mid, y_ground, w_px)
    x0 = int(x_mid - sw / 2)
    y0 = int(y_ground - sprite.ground_y * s)
    fx0, fy0 = max(0, x0), max(0, y0)
    fx1, fy1 = min(W, x0 + sw), min(H, y0 + sh)
    if fx0 >= fx1 or fy0 >= fy1:
        return
    part = spr[fy0 - y0:fy1 - y0, fx0 - x0:fx1 - x0]
    al = part[:, :, 3:4].astype(np.float32) / 255
    dst = frame[fy0:fy1, fx0:fx1]
    frame[fy0:fy1, fx0:fx1] = (part[:, :, :3] * al + dst * (1 - al)).astype(np.uint8)


def _shadow(frame: np.ndarray, x: float, y: float, w: float) -> None:
    """Darken the road in a soft oval under a car."""
    rx, ry = w * .62, max(2.0, w * .07)
    x0, x1 = int(max(0, x - rx * 1.4)), int(min(W, x + rx * 1.4))
    y0, y1 = int(max(0, y - ry * 3)), int(min(H, y + ry * 2))
    if x0 >= x1 or y0 >= y1:
        return
    yy, xx = np.mgrid[y0:y1, x0:x1]
    d = ((xx - x) / rx) ** 2 + ((yy - (y - ry * .6)) / ry) ** 2
    k = (1 - .55 * np.exp(-d * 1.6))[..., None]
    frame[y0:y1, x0:x1] = (frame[y0:y1, x0:x1] * k).astype(np.uint8)


def _draw_barrier(frame: np.ndarray, g: Gate) -> None:
    side = 1 if g.side == "entrance" else -1
    X = side * 2.35
    px, py = _screen(g.cx, X, ARM_Z)
    scale = F / ARM_Z                    # pixels per metre at the barrier
    post_h = 1.05 * scale                # a 1.05 m post
    top = int(py - post_h)
    pw = max(4, int(.28 * scale))
    cv2.rectangle(frame, (int(px - pw / 2), top), (int(px + pw / 2), int(py)), (40, 150, 215), -1)  # yellow post
    for i in range(3):
        yy = int(top + post_h * (.2 + .25 * i))
        cv2.rectangle(frame, (int(px - pw / 2), yy), (int(px + pw / 2), yy + max(2, pw // 3)), (25, 25, 25), -1)
    # the arm: 4.4 m long, pivots at the top of the post, lifts to about 80 degrees
    ang = math.radians(80 * g.arm)
    length = 4.4 * scale
    ex = px - side * length * math.cos(ang)
    ey = top + 6 - length * math.sin(ang)
    thick = max(3, int(.09 * scale))
    n = 8
    for i in range(n):
        t0, t1 = i / n, (i + 1) / n
        p0 = (int(px + (ex - px) * t0), int(top + 6 + (ey - top - 6) * t0))
        p1 = (int(px + (ex - px) * t1), int(top + 6 + (ey - top - 6) * t1))
        cv2.line(frame, p0, p1, (40, 40, 205) if i % 2 == 0 else (235, 235, 235), thick, cv2.LINE_AA)


# ---- traffic ---------------------------------------------------------------------------------

@dataclass
class Car:
    sprite: Sprite
    Z: float = FAR_Z
    v: float = 0.0
    lateral: float = 0.0
    waited: float = 0.0        # seconds stopped at the barrier
    wait_for: float = 2.0
    through: bool = False      # the barrier has let it through
    idx: int = 0               # which sprite, so the lot knows where it went


class Lot:
    """Cars outside, cars parked, and the two gates. step() moves everything by dt seconds."""

    def __init__(self, sprites: list[Sprite], every: float, stay: tuple[float, float], seed: int | None = None):
        self.rng = random.Random(seed)
        self.every, self.stay = every, stay
        self.sprites = sprites
        idx = list(range(len(sprites)))
        self.rng.shuffle(idx)
        now = 0.0
        self.t = now
        # a few cars are already parked when the camera "switches on", so the exit is busy soon
        self.parked = {i: now + self.rng.uniform(15, stay[1]) for i in idx[:4]}
        self.outside = {i: now for i in idx[4:]}          # car -> earliest time it may come back
        self.next_arrival = now + self.rng.uniform(2, 5)
        self.gates = {"entrance": Gate("entrance", build_lane("entrance", 1), W / 2 + 40),
                      "exit": Gate("exit", build_lane("exit", 2), W / 2 - 40)}

    def _send(self, gate: Gate, i: int) -> None:
        gate.cars.append(Car(self.sprites[i], Z=FAR_Z, v=self.rng.uniform(5.5, 8.0),
                             lateral=self.rng.uniform(-.25, .25), wait_for=self.rng.uniform(1.4, 3.0), idx=i))

    def step(self, dt: float) -> list[tuple[str, str]]:
        """Move everything on by dt seconds. Returns the cars the barriers let through in that
        time, as (gate side, plate), so the caller can log them."""
        self.t += dt
        self.passed: list[tuple[str, str]] = []
        now = self.t
        ent, ext = self.gates["entrance"], self.gates["exit"]
        if now >= self.next_arrival:
            ready = [i for i, t in self.outside.items() if t <= now]
            if ready:
                i = self.rng.choice(ready)
                del self.outside[i]
                self._send(ent, i)
            self.next_arrival = now + self.rng.expovariate(1 / self.every) + 2.5
        for i, leave in list(self.parked.items()):
            if now >= leave:
                del self.parked[i]
                self._send(ext, i)
        for g in (ent, ext):
            self._drive(g, dt)
        return self.passed

    def _drive(self, g: Gate, dt: float) -> None:
        first = g.cars[0] if g.cars else None
        # the barrier lifts once the first car has waited a moment, and drops behind it
        if first and not first.through and first.Z <= STOP_Z + .15 and first.v < .3:
            first.waited += dt
            if first.waited > .6:
                g.arm = min(1.0, g.arm + dt / 1.1)
            if g.arm >= 1.0 and first.waited > first.wait_for:
                first.through = True
                self.passed.append((g.side, first.sprite.plate))
        elif not first or first.Z < ARM_Z - 1.5:
            g.arm = max(0.0, g.arm - dt / 1.4)
        ahead = None
        for car in g.cars:
            if car.through:
                target, vmax = 0.0, 7.0
            elif ahead is None:
                target, vmax = STOP_Z, 9.0
            else:
                target, vmax = max(STOP_Z, ahead.Z + GAP_Z), 9.0
            gap = car.Z - target
            want = min(vmax, math.sqrt(max(0.0, 2 * 2.8 * gap)))   # brake to stop at the target
            car.v += max(-4.0 * dt, min(2.2 * dt, want - car.v))
            car.Z = max(0.2, car.Z - car.v * dt)
            ahead = car
        gone = [c for c in g.cars if c.Z < GONE_Z]
        for c in gone:
            g.cars.remove(c)
            if g.side == "entrance":
                self.parked[c.idx] = self.t + self.rng.uniform(*self.stay)
            else:
                self.outside[c.idx] = self.t + self.rng.uniform(20, 60)

    def render(self, side: str) -> np.ndarray:
        g = self.gates[side]
        frame = g.base.copy()
        arm_front = []
        for car in sorted(g.cars, key=lambda c: -c.Z):   # far cars first
            blur = int(min(9, car.v * 7 / max(1.5, car.Z))) | 1 if car.v > 2 else 0
            if car.Z < ARM_Z:
                arm_front.append(car)
                continue
            _draw_car(frame, car.sprite, g.cx, car.Z, car.lateral, blur)
        _draw_barrier(frame, g)
        for car in arm_front:                             # past the barrier: in front of it
            blur = int(min(15, car.v * 7 / max(1.0, car.Z))) | 1 if car.v > 2 else 0
            _draw_car(frame, car.sprite, g.cx, car.Z, car.lateral, blur)
        return frame


# ---- the cheap camera ------------------------------------------------------------------------

class Camera:
    """Turns clean frames into what a cheap security camera sends."""

    def __init__(self, name: str, quality: str, rain: bool, seed: int):
        self.name, self.rain = name, rain
        self.size, self.jpeg_q, self.noise, self.blur, self.washed = QUALITY[quality]
        self.rng = np.random.default_rng(seed)
        self.frozen: np.ndarray | None = None
        self.freeze_left = 0
        self.vignette = self._vignette()

    def _vignette(self) -> np.ndarray:
        w, h = self.size
        yy, xx = np.mgrid[0:h, 0:w]
        r = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2)
        return (1 - .28 * np.clip(r - .45, 0, 1) ** 1.4)[..., None].astype(np.float32)

    def picture(self, frame: np.ndarray, when: float) -> np.ndarray:
        """The degraded picture, date stamp included (still uncompressed)."""
        if self.freeze_left > 0:            # the stream hiccups: the same picture again
            self.freeze_left -= 1
            return self.frozen
        img = cv2.resize(frame, self.size, interpolation=cv2.INTER_AREA).astype(np.float32)
        if self.rain:
            img = self._rain(img)
        grey = img.mean(axis=2, keepdims=True)
        img = img * (1 - self.washed * .9) + grey * (self.washed * .9)              # faded colour
        img = img * (1 - self.washed) + 118 * self.washed                           # lifted blacks
        img = img * np.array([.96, 1.03, 1.0], np.float32)                          # cheap sensor tint
        img = img * self.vignette
        if self.blur:
            img = cv2.GaussianBlur(img, (self.blur, self.blur), 0)
        n = self.rng.normal(0, self.noise, img.shape[:2])[..., None]
        img = img + n + self.rng.normal(0, self.noise * .5, img.shape)
        img = np.clip(img, 0, 255).astype(np.uint8)
        if self.rng.random() < .006:        # a torn frame: a band of rows slips sideways
            y = int(self.rng.integers(0, img.shape[0] - 30))
            hgt = int(self.rng.integers(8, 30))
            img[y:y + hgt] = np.roll(img[y:y + hgt], int(self.rng.integers(-40, 40)), axis=1)
        self._stamp(img, when)
        if self.rng.random() < .008:
            self.frozen, self.freeze_left = img, int(self.rng.integers(3, 10))
        return img

    def jpeg(self, img: np.ndarray) -> bytes:
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_q])
        return buf.tobytes()

    def shoot(self, frame: np.ndarray, when: float) -> bytes:
        return self.jpeg(self.picture(frame, when))

    def _rain(self, img: np.ndarray) -> np.ndarray:
        h, w = img.shape[:2]
        layer = np.zeros((h, w), np.float32)
        for _ in range(int(w * h / 900)):
            x, y = int(self.rng.integers(0, w)), int(self.rng.integers(0, h))
            ln = int(self.rng.integers(6, 14))
            cv2.line(layer, (x, y), (x - 2, y + ln), 1.0, 1)
        return img * .9 + cv2.GaussianBlur(layer, (3, 3), 0)[..., None] * 60 + 14

    def _stamp(self, img: np.ndarray, when: float) -> None:
        h, w = img.shape[:2]
        fs = w / 1150
        th = max(1, int(round(w / 480)))
        text = time.strftime("%Y-%m-%d  %H:%M:%S", time.localtime(when))
        for s, pos in ((text, (int(w * .02), int(h * .075))),
                       (self.name, (int(w * .02), int(h * .95)))):
            # a dark outline from offset copies (a thicker stroke would also widen the letter spacing)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 1)):
                cv2.putText(img, s, (pos[0] + dx, pos[1] + dy), cv2.FONT_HERSHEY_SIMPLEX, fs, (15, 15, 15), th, cv2.LINE_AA)
            cv2.putText(img, s, pos, cv2.FONT_HERSHEY_SIMPLEX, fs, (235, 235, 235), th, cv2.LINE_AA)

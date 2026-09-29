// Night drive motion: the helpers every view animates with. Colour comes from road light
// and motion from what the camera does, so each helper stands for one act: something
// arriving (reveal), a number settling (countUp), a plate being read (flipIn, glint), the
// reader at work (scanSweep, lockOn), attention (pulse, headlight) and moving between pages
// (routeTransition, slideIndicator, segPill), a switch flipped (springSwitch).
// readSequence strings them into "the read"; sequence() is how any moment is played.
//
// Rules every helper keeps:
// - Data is never delayed. The text is in the DOM before a helper runs; a helper only
//   changes how it is presented while it arrives.
// - Only transform, opacity, filter and clip are animated, so nothing shifts the layout.
// - Under prefers-reduced-motion: reduce, every helper shows the final state at once and
//   resolves straight away; nothing loops.
// - Loops (scanSweep, and the CSS loops through html.is-hidden) pause while the tab is hidden.
// - Keyframes are explicit, first and last, and the parts of one moment start together (a
//   sequence()), so Chromium runs them on the compositor: see sequence() below.
//
// Every helper that animates returns a Promise that resolves (never rejects) when it is done.
// This module imports nothing, so ui.js and app.js can both import it.

const RM = typeof matchMedia === 'function' ? matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };

/** True when the person asked for reduced motion. Checked on every call, so a change in
 *  the system setting applies to the next animation. */
export const reducedMotion = () => RM.matches;

/** The motion tokens, mirrored from app.css (--ease-out, --ease-spring, --t-*). */
export const EASE = {
  out: 'cubic-bezier(.2,.8,.2,1)',
  spring: 'cubic-bezier(.34,1.56,.64,1)',
  inOut: 'cubic-bezier(.45,0,.55,1)',
  settle: 'cubic-bezier(.3,1.18,.5,1)', // a spring with a small overshoot, for things inside a frame
};
export const DUR = { fast: 160, base: 260, slow: 480, hero: 900 };

const canAnimate = el => Boolean(el) && typeof el.animate === 'function';
const settle = anim => (anim ? anim.finished.then(() => undefined, () => undefined) : Promise.resolve());
const settleAll = anims => Promise.all(anims.filter(Boolean).map(settle)).then(() => undefined);
const span = (cls, text) => {
  const el = document.createElement('span');
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
};
const hidden = el => { el.setAttribute('aria-hidden', 'true'); return el; };

// ---- hidden tab: loops pause --------------------------------------------------------------

const loops = new Map(); // running WAAPI loop -> {alive(), end()}
let loopCheck = null;

// A loop whose element left the page (its container removed without stop()) ends itself:
// checked about once a second while any loop runs, and on every visibility change.
function sweepLoops() {
  for (const [a, { alive, end }] of loops) {
    if (alive()) continue;
    loops.delete(a);
    try { a.cancel(); } catch { /* already gone */ }
    try { end(); } catch (err) { console.error('motion: loop cleanup failed', err); }
  }
  if (!loops.size && loopCheck) { clearInterval(loopCheck); loopCheck = null; }
}

function syncHidden() {
  const off = document.hidden;
  // CSS loops (atmosphere drift, status pulses, the alert beacon, empty-state lanes) pause
  // through this class; WAAPI loops are paused one by one.
  document.documentElement.classList.toggle('is-hidden', off);
  sweepLoops();
  for (const a of loops.keys()) {
    try { if (off) a.pause(); else a.play(); } catch { /* finished or cancelled */ }
  }
}
if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', syncHidden);
  syncHidden();
}

/** Register an infinite animation: it pauses while the tab is hidden, and it is cancelled
 *  (then `end` runs) once `alive()` turns false, e.g. its element was removed. */
function loop(anim, { alive = () => true, end = () => {} } = {}) {
  loops.set(anim, { alive, end });
  if (document.hidden) anim.pause();
  const drop = () => loops.delete(anim);
  anim.finished.then(drop, drop);
  if (!loopCheck) loopCheck = setInterval(sweepLoops, 1000);
  return anim;
}

// ---- sequence: one moment, one start ---------------------------------------------------------
//
// Chromium runs an animation on the compositor only when its keyframes are all explicit: an
// implicit end, as in [{opacity: 0, offset: 0}], is sampled on the main thread every frame.
// And every animation that starts at its own moment (a delay, a stagger) costs main-thread
// frames of its own. So each moment is one sequence: every animation in it starts in the
// same frame and lasts the whole sequence, holding its first keyframe until its turn and its
// last one after. Measured on one plate's flip: about 14 main-thread frames instead of 51.

/** A set of animations that start together (see above). The helpers below build on it, and
 *  a view can join them into one moment by passing the same sequence as `{seq}`.
 *    const seq = sequence();
 *    seq.add(row, [{opacity: 0, transform: 'translateX(-22px)'}, {opacity: 1, transform: 'none'}], {at: 0, dur: 380});
 *    flipIn(row.querySelector('.plate'), {seq, delay: 60, stagger: 40});
 *    seq.then(() => row.classList.add('seen')).play();
 *  add(el, frames, {at, dur, easing, fill, id}): play `frames` (explicit keyframes, the last
 *  one included; a frame's own `easing` wins) from `at` to `at + dur` ms. Offsets are
 *  optional: missing ones are spaced evenly between their neighbours, as WAAPI does. A frame
 *  list that WAAPI would refuse (offsets out of order or outside 0..1) is skipped, never
 *  thrown. Once play() has run, add() does nothing (`started` says so).
 *  then(fn): run fn once all have finished. play(): start them all, once; returns a Promise
 *  that resolves when they end (never rejects). `finished` is that Promise. Under reduced
 *  motion nothing plays and the then() callbacks run at once.
 *  Every animation lasts the whole sequence and holds its first keyframe before its turn and
 *  its last one after, so until the sequence ends a hover or class change on those elements
 *  (to opacity or transform) does not show; it applies when the sequence ends. */
export function sequence() {
  const jobs = [];
  const after = [];
  let resolveDone;
  let started = false;
  let ended = false;
  const finished = new Promise(res => { resolveDone = res; });
  const run = fn => {
    try { fn(); } catch (err) { console.error('motion: a sequence callback failed', err); }
  };
  const finish = () => {
    ended = true;
    for (const fn of after.splice(0)) run(fn);
    resolveDone();
  };
  const seq = {
    finished,
    get size() { return jobs.length; },
    get started() { return started; },
    add(el, frames, { at = 0, dur = 380, easing = EASE.out, fill = 'none', id = '' } = {}) {
      if (!started && canAnimate(el) && Array.isArray(frames) && frames.length > 1) {
        jobs.push({ el, frames, at: Math.max(0, at), dur: Math.max(1, dur), easing, fill, id });
      }
      return seq;
    },
    then(fn) {
      if (ended) run(fn); else after.push(fn);
      return seq;
    },
    play() {
      if (started) return finished;
      started = true;
      if (!jobs.length || reducedMotion()) { finish(); return finished; }
      const total = Math.max(...jobs.map(j => j.at + j.dur));
      const anims = jobs.map(({ el, frames, at, dur, easing, fill, id }) => {
        const offsets = spacedOffsets(frames);
        if (!offsets) {
          console.error('motion: keyframe offsets out of order or outside 0..1; skipped', frames);
          return null;
        }
        const a = at / total;
        const z = (at + dur) / total;
        const n = frames.length - 1;
        const kf = frames.map((f, i) => ({ ...f, offset: a + offsets[i] * (z - a), easing: f.easing || easing }));
        // explicit first and last keyframes for the whole sequence (see above)
        if (kf[0].offset > 0) kf.unshift({ ...frames[0], offset: 0, easing: 'linear' });
        if (kf[kf.length - 1].offset < 1) kf.push({ ...frames[n], offset: 1, easing: 'linear' });
        try {
          const anim = el.animate(kf, { duration: total, fill });
          if (id) anim.id = id;
          return anim;
        } catch (err) { // never thrown to the caller: the rest of the moment still plays
          console.error('motion: an animation in a sequence could not start', err);
          return null;
        }
      });
      settleAll(anims).then(finish);
      return finished;
    },
  };
  return seq;
}

/** Each frame's offset in 0..1, as WAAPI computes it: the first defaults to 0, the last to 1,
 *  and missing ones are spaced evenly between the explicit ones around them. null when the
 *  explicit offsets are out of order or outside 0..1 (WAAPI would throw). */
function spacedOffsets(frames) {
  const off = frames.map(f => (f && typeof f.offset === 'number' ? f.offset : null));
  const n = off.length;
  if (off[0] === null) off[0] = 0;
  if (off[n - 1] === null) off[n - 1] = 1;
  for (let i = 1; i < n - 1; i++) {
    if (off[i] !== null) continue;
    let j = i;
    while (off[j] === null) j += 1;
    for (let k = i; k < j; k++) off[k] = off[i - 1] + ((off[j] - off[i - 1]) * (k - i + 1)) / (j - i + 1);
    i = j;
  }
  for (let i = 0; i < n; i++) {
    if (!(off[i] >= 0 && off[i] <= 1) || (i && off[i] < off[i - 1])) return null;
  }
  return off;
}

/** Where an element rests (its opacity and transform with none of our animations on it):
 *  the explicit last keyframe of an entrance, so an element with its own transform or a
 *  dimmed one (a stopped camera's still) lands where it already was. `id` animations
 *  already running on it are cancelled first. */
function restOf(el, id) {
  if (id) for (const a of el.getAnimations()) if (a.id === id) a.cancel();
  const cs = getComputedStyle(el);
  return { opacity: cs.opacity === '' ? '1' : cs.opacity, transform: cs.transform || 'none' };
}

// ---- reveal ---------------------------------------------------------------------------------

const revealed = new WeakSet();
const REVEAL = {
  rise: { from: { opacity: 0, transform: 'translateY(10px)' }, easing: EASE.out },
  pop: { from: { opacity: 0, transform: 'scale(.6)' }, easing: EASE.spring, dur: 340 },
  fade: { from: { opacity: 0 }, easing: EASE.out },
};

/** One element's entrance in a sequence: rise (default), pop or fade (its data-reveal). */
function addReveal(seq, el, { at = 0, duration = 420, kind } = {}) {
  const k = REVEAL[kind || el.dataset.reveal] ? kind || el.dataset.reveal : 'rise';
  const { from, easing, dur } = REVEAL[k];
  const rest = restOf(el, 'reveal');
  const to = k === 'fade' ? { opacity: rest.opacity } : rest;
  seq.add(el, [from, to], { at, dur: dur || duration, easing, id: 'reveal' });
}

/** A badge (or any small thing) pops in on the spring, in a sequence. */
function addPop(seq, el, at) {
  seq.add(el, [{ opacity: 0, transform: 'scale(.6)' }, restOf(el, 'pop')], { at, dur: 320, easing: EASE.spring, id: 'pop' });
}

function targetsOf(root, selector) {
  const roots = root instanceof Element ? [root] : root ? [...root] : [];
  const out = [];
  for (const r of roots) {
    if (!(r instanceof Element)) continue;
    if (!selector || r.matches(selector)) out.push(r);
    if (selector) out.push(...r.querySelectorAll(selector));
  }
  return out;
}

/** Elements rise 10 px and fade in, one after another. `root` is an element (it and its
 *  descendants matching `selector` animate) or a list of elements. `data-reveal="pop"` pops
 *  with the spring instead (badges), `data-reveal="fade"` only fades. An element animates
 *  once: run reveal again after inserting rows and only the new ones arrive
 *  ({again: true} replays them all). The stagger stops growing after `max` elements, so a
 *  long list never takes long. `{seq}` adds the entrances to a caller's sequence() instead
 *  of playing them (the caller plays it; `delay` is then the time within it).
 *    reveal(view)                                  // every [data-reveal] in the view
 *    reveal(newRows, null)                         // these rows themselves
 *    reveal(tbody, 'tr', {stagger: 30})            */
export function reveal(root, selector = '[data-reveal]', { stagger = 45, delay = 0, duration = 420, max = 12, again = false, seq } = {}) {
  const els = targetsOf(root, selector).filter(el => again || !revealed.has(el));
  for (const el of els) revealed.add(el);
  if (!els.length || reducedMotion()) return seq ? seq.finished : Promise.resolve();
  const s = seq || sequence();
  els.forEach((el, i) => { if (canAnimate(el)) addReveal(s, el, { at: delay + Math.min(i, max) * stagger, duration }); });
  return seq ? s.finished : s.play();
}

// ---- countUp: an odometer -------------------------------------------------------------------

const counting = new WeakMap(); // el -> finish(apply)
const isDigit = ch => ch >= '0' && ch <= '9';

/** A number rolls into place like an odometer: each digit is a strip of numerals that
 *  slides (transform only) to its value, the right-hand digits spinning further. The
 *  element's box has its final width from the first frame, and its final text replaces the
 *  odometer when it stops. Screen readers get the final value at once (a visually hidden
 *  copy, and aria-label while it rolls). While it rolls, the element's textContent and
 *  innerText are the wheels (every numeral on them): code and tests that read the number
 *  mid-roll read aria-label, or await the promise first.
 *    countUp(el, 1284)                                  // "1,284"
 *    countUp(el, 0.9, {format: v => pct(v)})            // "90%": only the digits roll
 *    countUp(el, n, {from: previous})                   // a live count moving on */
export function countUp(el, to, { from = 0, duration = 900, format, delay = 0 } = {}) {
  if (!el) return Promise.resolve();
  const fmt = typeof format === 'function' ? format : n => Number(n).toLocaleString();
  const finalText = String(fmt(to));
  const running = counting.get(el);
  if (running) running(false);
  if (reducedMotion() || !canAnimate(el)) { el.textContent = finalText; return Promise.resolve(); }

  const startDigits = [...String(fmt(from))].filter(isDigit);
  const chars = [...finalText];
  const up = !(Number(to) < Number(from));
  const delta = Math.abs(Number(to) - Number(from));
  const known = Number.isFinite(delta);
  let right = chars.filter(isDigit).length; // digits from here to the right, this one included
  const odo = hidden(span('odo'));
  const anims = [];

  for (const ch of chars) {
    if (!isDigit(ch)) { odo.append(span('odo-sep', ch)); continue; }
    right -= 1; // 0 for the right-hand digit
    const end = Number(ch);
    const si = startDigits.length - 1 - right;
    const start = si >= 0 ? Number(startDigits[si]) : 0;
    const d = up ? (end - start + 10) % 10 : (start - end + 10) % 10;
    // How far this wheel turns: the real distance in its unit, at most two extra turns.
    const units = known ? Math.floor(delta / 10 ** right) : d + 10;
    const travel = d + 10 * Math.min(2, Math.max(0, Math.floor((units - d) / 10)));
    if (!travel) { odo.append(span('odo-digit', ch)); continue; }
    const strip = span('odo-strip');
    const first = up ? start : end;
    for (let k = 0; k <= travel; k++) strip.append(span(null, String((first + k) % 10)));
    const col = span('odo-col');
    col.append(strip);
    odo.append(col);
    const endY = `${(-travel / (travel + 1)) * 100}%`;
    anims.push(strip.animate(
      up ? [{ transform: 'translateY(0)' }, { transform: `translateY(${endY})` }]
        : [{ transform: `translateY(${endY})` }, { transform: 'translateY(0)' }],
      { duration, delay, easing: EASE.out, fill: 'both' }));
  }

  const hadLabel = el.getAttribute('aria-label');
  const sr = span('sr-only', finalText);
  el.replaceChildren(odo, sr);
  el.setAttribute('aria-label', finalText);
  el.classList.add('is-counting');

  let done = false;
  const finish = apply => {
    if (done) return;
    done = true;
    counting.delete(el);
    for (const a of anims) a.cancel();
    el.classList.remove('is-counting');
    if (hadLabel === null) el.removeAttribute('aria-label'); else el.setAttribute('aria-label', hadLabel);
    // A view that rewrote the element meanwhile keeps its own text.
    if (apply && odo.parentNode === el) el.textContent = finalText;
  };
  counting.set(el, finish);
  return settleAll(anims).then(() => finish(true));
}

// ---- flipIn: a split-flap read --------------------------------------------------------------

/** The plate's characters flip in left to right like a split-flap board: a blank card
 *  drops, then the character lands on it. Then the confidence ticks draw in, lane-line
 *  style (scaleX from the left). The chip's text is already there; only its presentation
 *  moves. `{glint: true}` ends with a glint (the plate detail hero). `{seq}` joins a
 *  caller's sequence() so the flip starts with the rest of that moment (a row sliding in,
 *  its badges popping); the caller plays it, and `delay` is the time within it.
 *    flipIn(plateChip({display: 'AXJL-595', chars}))            // after inserting it
 *    flipIn(chip, {delay: 200, stagger: 40})                    */
export function flipIn(chip, { stagger = 55, delay = 0, ticks = true, glint: shine = false, seq } = {}) {
  if (!chip || reducedMotion() || !canAnimate(chip)) return seq ? seq.finished : Promise.resolve();
  const s = seq || sequence();
  const landed = addFlip(s, chip, { at: delay, stagger, ticks });
  const done = seq ? s.finished : s.play();
  if (!shine) return done;
  // the light catches the plate as its last characters settle, so a hero flip and its
  // glint end within about 1.2 s
  return Promise.all([done, glint(chip, { delay: Math.max(0, landed - 160) })]).then(() => undefined);
}

const FLIP_MS = 300; // one character: the card drops, then the glyph lands on it

/** The split-flap flip of one chip, added to `seq` from `at` ms. For each character a blank
 *  card with a hinge drops (linear), then the glyph lands on it (each keyframe segment
 *  eased, so the card has landed before the character shows); separators fade in. Then
 *  the ticks draw, `min(28, stagger / 2)` ms apart. Returns when the last glyph has landed
 *  (ms into the sequence). The cards go once the sequence ends. */
function addFlip(seq, chip, { at = 0, stagger = 55, ticks = true } = {}) {
  if (seq.started) return at; // too late to join: no cards that nothing would take away
  for (const old of chip.querySelectorAll('.plate-text > .flip-card')) old.remove(); // a flip cut short
  const glyphs = [...chip.querySelectorAll('.plate-text > span')];
  const fs = parseFloat(getComputedStyle(chip).fontSize) || 28;
  const p = `perspective(${Math.round(fs * 7)}px)`;
  const cards = [];
  let i = 0;
  for (const g of glyphs) {
    const t = at + i * stagger;
    if (g.classList.contains('sep')) {
      seq.add(g, [{ opacity: 0 }, { opacity: 1 }], { at: t, dur: 140, easing: 'linear' });
      continue;
    }
    i += 1;
    const card = hidden(span('flip-card'));
    card.style.gridArea = `1 / ${g.style.gridColumnStart || i}`;
    g.before(card);
    cards.push(card);
    seq.add(card, [
      { transform: `${p} rotateX(-90deg)`, opacity: 1 },
      { transform: `${p} rotateX(0deg)`, opacity: 1, offset: 0.38 },
      { transform: `${p} rotateX(0deg)`, opacity: 1, offset: 0.55 },
      { transform: `${p} rotateX(0deg)`, opacity: 0, offset: 0.8 },
      { transform: `${p} rotateX(0deg)`, opacity: 0, offset: 1 },
    ], { at: t, dur: FLIP_MS, easing: 'linear', fill: 'forwards' });
    seq.add(g, [
      { transform: `${p} rotateX(-95deg)`, opacity: 0 },
      { transform: `${p} rotateX(-95deg)`, opacity: 0, offset: 0.42 },
      { transform: `${p} rotateX(10deg)`, opacity: 1, offset: 0.82 },
      { transform: `${p} rotateX(0deg)`, opacity: 1, offset: 1 },
    ], { at: t, dur: FLIP_MS, easing: EASE.out });
  }
  const landed = at + Math.max(0, i - 1) * stagger + FLIP_MS * 0.8;
  if (ticks) {
    const tickStep = Math.min(28, stagger / 2); // the ticks keep pace with a tighter flip
    chip.querySelectorAll('.tick').forEach((tk, k) => {
      seq.add(tk, [{ transform: 'scaleX(0)' }, { transform: 'scaleX(1)' }], { at: landed - 120 + k * tickStep, dur: 200 });
    });
  }
  if (cards.length) seq.then(() => { for (const c of cards) c.remove(); });
  return landed;
}

// ---- glint: retroreflective sheen ------------------------------------------------------------

/** One light sweep across a plate chip, like headlights catching retroreflective sheeting.
 *  Hover and keyboard focus play it through CSS alone; call glint() for a read that lands.
 *  Works on any element with rounded corners (it adds a .plate-sheen layer when missing). */
export function glint(el, { delay = 0 } = {}) {
  if (!el || reducedMotion()) return Promise.resolve();
  let sheen = el.querySelector(':scope > .plate-sheen');
  if (!sheen) {
    sheen = hidden(span('plate-sheen'));
    if (getComputedStyle(el).position === 'static') el.style.position = 'relative';
    el.append(sheen);
  }
  return new Promise(resolve => {
    setTimeout(() => {
      sheen.classList.remove('run');
      void sheen.offsetWidth; // restart the CSS animation
      sheen.classList.add('run');
      setTimeout(() => { sheen.classList.remove('run'); resolve(); }, 820);
    }, delay);
  });
}

// ---- scanSweep: the reader at work -----------------------------------------------------------

/** A xenon scan line with a soft trailing glow sweeps down over an image or video box, and
 *  keeps sweeping until stop(). Use it while the server reads. The container becomes
 *  position: relative if it was static. Under reduced motion the box gets a still xenon
 *  tint and edge instead.
 *    const sweep = scanSweep(photoBox);
 *    try { result = await upload(...) } finally { await sweep.stop(); }  */
export function scanSweep(container, { duration = 1500 } = {}) {
  const noop = { el: null, stop: () => Promise.resolve() };
  if (!container) return noop;
  const layer = hidden(span('scan-sweep'));
  const line = span('scan-line');
  layer.append(line);
  const restorePosition = getComputedStyle(container).position === 'static';
  if (restorePosition) container.style.position = 'relative';
  container.append(layer);

  let anim = null;
  let stopping = null;
  const teardown = () => {
    if (anim) anim.cancel();
    layer.remove();
    if (restorePosition) container.style.position = '';
  };
  if (reducedMotion() || !canAnimate(line)) {
    layer.classList.add('is-still');
  } else {
    layer.animate([{ opacity: 0 }, { opacity: 1 }], { duration: DUR.fast, easing: EASE.out });
    // The line box is 30% of the container: -100% is just above it, 334% just below.
    // A container removed without stop() ends the loop by itself (within about a second).
    anim = loop(line.animate(
      [{ transform: 'translateY(-100%)' }, { transform: 'translateY(334%)' }],
      { duration, iterations: Infinity, easing: EASE.inOut }),
    { alive: () => layer.isConnected, end: () => { stopping = stopping || Promise.resolve(); teardown(); } });
  }

  const stop = () => {
    if (stopping) return stopping;
    const out = !reducedMotion() && canAnimate(layer) && layer.isConnected
      ? layer.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200, easing: EASE.out, fill: 'forwards' }) : null;
    stopping = settle(out).then(teardown);
    return stopping;
  };
  return { el: layer, stop };
}

// ---- lockOn: boxes lock onto plates ----------------------------------------------------------

/** A detection box locks on: its corner brackets close in from 1.4x to the box, then the
 *  box's number (`.box-num` or `[data-box-num]` inside it) pops with the spring. The
 *  brackets stay as the box's corners (colour: --lock-color, default xenon). The box
 *  should be positioned (absolute over the photo); a static one becomes relative.
 *    boxes.sort(byLeft).forEach((b, i) => lockOn(b, {delay: i * 70}));
 *  Several boxes are cheaper as one moment: pass the same sequence() as `{seq}` to each
 *  (then play it). For a <canvas> overlay, see lockOnAt() and drawLockBrackets(). */
export function lockOn(boxEl, { delay = 0, number = '.box-num, [data-box-num]', seq } = {}) {
  if (!boxEl) return seq ? seq.finished : Promise.resolve();
  let lock = boxEl.querySelector(':scope > .lock');
  if (!lock) {
    lock = hidden(span('lock'));
    for (let k = 0; k < 4; k++) lock.append(document.createElement('i'));
    if (getComputedStyle(boxEl).position === 'static') boxEl.style.position = 'relative';
    boxEl.append(lock);
  }
  if (reducedMotion() || !canAnimate(lock)) return seq ? seq.finished : Promise.resolve();
  const s = seq || sequence();
  addLock(s, boxEl, lock, { at: delay, number });
  return seq ? s.finished : s.play();
}

function addLock(seq, boxEl, lock, { at = 0, number = '.box-num, [data-box-num]' } = {}) {
  seq.add(boxEl, [{ opacity: 0 }, { opacity: restOf(boxEl).opacity }], { at, dur: 120, easing: 'linear' });
  seq.add(lock, [
    { transform: 'scale(1.4)', opacity: 0 },
    { opacity: 1, offset: 0.35 },
    { transform: 'scale(1)', opacity: 1 },
  ], { at, dur: 320 });
  const num = number ? boxEl.querySelector(number) : null;
  if (num) seq.add(num, [{ transform: 'scale(.3)', opacity: 0 }, restOf(num)], { at: at + 220, dur: 320, easing: EASE.spring });
}

function cubicBezier(x1, y1, x2, y2) {
  const bx = t => 3 * x1 * t * (1 - t) ** 2 + 3 * x2 * t * t * (1 - t) + t ** 3;
  const by = t => 3 * y1 * t * (1 - t) ** 2 + 3 * y2 * t * t * (1 - t) + t ** 3;
  return x => {
    if (x <= 0) return 0;
    if (x >= 1) return 1;
    let lo = 0;
    let hi = 1;
    for (let k = 0; k < 24; k++) { const mid = (lo + hi) / 2; if (bx(mid) < x) lo = mid; else hi = mid; }
    return by((lo + hi) / 2);
  };
}
const easeOut = cubicBezier(0.2, 0.8, 0.2, 1);
const easeSpring = cubicBezier(0.34, 1.56, 0.64, 1);

/** lockOn for canvas overlays: where the lock stands `elapsed` ms after a box appeared.
 *  {scale} goes 1.4 -> 1 (the brackets), {alpha} 0 -> 1, {pop} 0 -> 1 with the spring's
 *  overshoot (the box number), {done} once all have settled. Reduced motion: settled. */
export function lockOnAt(elapsed) {
  if (reducedMotion() || !(elapsed >= 0)) return { scale: 1, alpha: 1, pop: 1, done: true };
  const t = Math.min(1, elapsed / 320);
  return {
    scale: 1.4 - 0.4 * easeOut(t),
    alpha: Math.min(1, elapsed / 112),
    pop: easeSpring(Math.min(1, Math.max(0, (elapsed - 220) / 320))),
    done: elapsed >= 540,
  };
}

/** Draw the four corner brackets of a box on a 2D canvas, closing in as lockOnAt(elapsed)
 *  says. Call it from the overlay's draw loop with the ms since the box first appeared.
 *    drawLockBrackets(ctx, x, y, w, h, {elapsed: now - box.seenAt, color: '#45D4FF'}) */
export function drawLockBrackets(ctx, x, y, w, h, { elapsed = Infinity, color = '#45D4FF', lineWidth = 2, len } = {}) {
  const { scale, alpha } = lockOnAt(elapsed);
  const cx = x + w / 2;
  const cy = y + h / 2;
  const sw = w * scale;
  const sh = h * scale;
  const l = len || Math.max(6, Math.min(16, Math.min(sw, sh) * 0.3));
  const x0 = cx - sw / 2;
  const y0 = cy - sh / 2;
  const x1 = cx + sw / 2;
  const y1 = cy + sh / 2;
  ctx.save();
  ctx.globalAlpha *= alpha;
  ctx.strokeStyle = color;
  ctx.lineWidth = lineWidth;
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(x0, y0 + l); ctx.lineTo(x0, y0); ctx.lineTo(x0 + l, y0);
  ctx.moveTo(x1 - l, y0); ctx.lineTo(x1, y0); ctx.lineTo(x1, y0 + l);
  ctx.moveTo(x1, y1 - l); ctx.lineTo(x1, y1); ctx.lineTo(x1 - l, y1);
  ctx.moveTo(x0 + l, y1); ctx.lineTo(x0, y1); ctx.lineTo(x0, y1 - l);
  ctx.stroke();
  ctx.restore();
}

// ---- pulse: attention -----------------------------------------------------------------------

/** An attention pulse for something new that needs a look (a new alert, a count going up):
 *  a ring swells out of the element and fades, `times` times. Small elements (a count
 *  pill, a badge) also bump. A table row tints its cells instead. `tone` is any CSS
 *  colour (default tail-light red). A new pulse on an element that is still pulsing takes
 *  over (one ring, one bump), so a burst never swells it further.
 *    pulse(alertRow)                       pulse(countEl, {tone: 'var(--amber)'}) */
export function pulse(el, { tone = 'var(--stop)', times = 2 } = {}) {
  if (!el || reducedMotion() || !canAnimate(el)) return Promise.resolve();
  const rect = el.getBoundingClientRect();
  if (el instanceof HTMLTableRowElement) {
    el.style.setProperty('--pulse-tone', tone);
    const cells = [...el.cells].map(td => {
      const tint = hidden(span('pulse-tint'));
      if (getComputedStyle(td).position === 'static') td.style.position = 'relative';
      td.append(tint);
      return tint;
    });
    const anims = cells.map(t => t.animate([{ opacity: 0 }, { opacity: 1, offset: 0.3 }, { opacity: 0 }],
      { duration: 900, iterations: times, easing: EASE.inOut }));
    return settleAll(anims).then(() => { for (const t of cells) t.remove(); });
  }
  // A pulse that arrives while one is still running (a burst of alerts) takes over from it:
  // its ring replaces the old one, and the bump carries on from the scale it has reached, so
  // bumps never stack up past 1.12.
  for (const old of el.querySelectorAll(':scope > .pulse-ring')) old.remove();
  const ring = hidden(span('pulse-ring'));
  ring.style.setProperty('--pulse-tone', tone);
  if (getComputedStyle(el).position === 'static') el.style.position = 'relative';
  el.append(ring);
  const sx = 1 + 20 / Math.max(rect.width, 1);
  const sy = 1 + 20 / Math.max(rect.height, 1);
  const anims = [ring.animate([
    { transform: 'scale(1)', opacity: 0.9 },
    { transform: `scale(${sx}, ${sy})`, opacity: 0 },
  ], { duration: 900, iterations: times, easing: EASE.out })];
  if (rect.width < 120 && rect.height < 60) {
    let from = 1;
    for (const a of el.getAnimations()) {
      if (a.id !== BUMP) continue;
      const p = a.effect.getComputedTiming().progress; // after the easing; keyframes are linear
      const f0 = bumpFrom.get(a) ?? 1;
      if (p !== null) from = p < BUMP_PEAK ? f0 + ((BUMP_SCALE - f0) * p) / BUMP_PEAK : BUMP_SCALE - ((BUMP_SCALE - 1) * (p - BUMP_PEAK)) / (1 - BUMP_PEAK);
      a.cancel();
    }
    const bump = el.animate([
      { transform: `scale(${from})` }, { transform: `scale(${BUMP_SCALE})`, offset: BUMP_PEAK }, { transform: 'scale(1)' },
    ], { duration: 900, iterations: times, easing: EASE.out, composite: 'add' });
    bump.id = BUMP;
    bumpFrom.set(bump, from);
    anims.push(bump);
  }
  return settleAll(anims).then(() => ring.remove());
}
const BUMP = 'pulse-bump';
const bumpFrom = new WeakMap(); // a running bump -> the scale it started from
const BUMP_SCALE = 1.12;
const BUMP_PEAK = 0.3;

/** A brief headlight sweep across a row: a soft xenon band passes left to right once.
 *  Use it to point at a row that just arrived (Overview's latest reads). */
export function headlight(el, { delay = 0 } = {}) {
  if (!el || reducedMotion() || !canAnimate(el)) return Promise.resolve();
  const band = hidden(span('headlight'));
  if (getComputedStyle(el).position === 'static') el.style.position = 'relative';
  el.append(band);
  const beam = span('headlight-beam');
  band.append(beam);
  const a = beam.animate([{ transform: 'translateX(-100%)' }, { transform: 'translateX(400%)' }],
    { duration: 900, delay, easing: EASE.inOut, fill: 'backwards' });
  return settle(a).then(() => band.remove());
}

// ---- moving between pages -------------------------------------------------------------------

const routes = new WeakMap(); // viewEl -> {gen, anim}

/** Run a swap callback; a throw is logged, never passed on (the helpers never reject). */
async function runSwap(swap) {
  if (!swap) return undefined;
  try {
    return await swap();
  } catch (err) {
    console.error('routeTransition: the swap failed', err);
    return undefined;
  }
}

/** The page change. With `swap`: the outgoing view fades out (120 ms), `await swap()`
 *  replaces the content, then the incoming view rises in (240 ms); resolves with swap's
 *  result. Without `swap`: only the rise in, for content a view replaces by itself. Only
 *  opacity and transform move, so focus, scroll and the view's own listeners are untouched.
 *  A newer call on the same element takes over: the older one stops animating it, and the
 *  fade carries on from wherever the view is (never back up to full opacity first). If
 *  swap() throws, the error is logged, the view still rises in, and the promise resolves
 *  with undefined.
 *    await routeTransition(viewEl, async () => { unmount(); mount(viewEl) });  */
export async function routeTransition(viewEl, swap) {
  if (!viewEl) return runSwap(swap);
  const state = routes.get(viewEl) || { gen: 0, anim: null };
  routes.set(viewEl, state);
  const gen = ++state.gen;
  const mine = () => state.gen === gen;
  const still = reducedMotion() || !canAnimate(viewEl);
  // Where the view stands now: mid-fade, faded out while an older swap waits, or mid-rise.
  let from = { opacity: 1, transform: 'none' };
  if (state.anim) {
    const cs = getComputedStyle(viewEl);
    from = { opacity: Number(cs.opacity), transform: cs.transform };
    state.anim.cancel();
    state.anim = null;
  }
  if (swap && !still && viewEl.childElementCount) {
    // A fresh fade takes 120 ms; one that carries on takes only what is left of it.
    const left = Math.max(0, Math.min(1, Number.isFinite(from.opacity) ? from.opacity : 1));
    const out = viewEl.animate([from, { opacity: 0, transform: 'translateY(-4px)' }],
      { duration: Math.max(1, Math.round(120 * left)), easing: left < 1 ? 'linear' : 'cubic-bezier(.4,0,1,1)', fill: 'forwards' });
    state.anim = out;
    await settle(out);
    if (!mine()) return undefined; // a newer page change owns the view now
  }
  const result = await runSwap(swap);
  if (!mine()) return result;
  if (state.anim) { state.anim.cancel(); state.anim = null; }
  if (!still) {
    const inn = viewEl.animate([{ opacity: 0, transform: 'translateY(10px)' }, { opacity: 1, transform: 'none' }],
      { duration: 240, easing: EASE.out });
    state.anim = inn;
    settle(inn).then(() => { if (state.anim === inn) state.anim = null; });
  }
  return result;
}

const indicatorAt = new WeakMap(); // indicator -> {pos, size, anim}

/** Slide a marker (the rail's amber lane line, the tab bar's) onto `target` along `axis`
 *  ('y' or 'x'): the final place is set at once and the move is played from the old place
 *  (FLIP), stretching like a light streak on the way. A new target mid-slide carries on
 *  from where the marker is now. `null` hides it. The marker is absolutely positioned in
 *  the same offset parent as the targets' container. */
export function slideIndicator(indicator, target, { axis = 'y', animate = true } = {}) {
  if (!indicator) return;
  if (!target || !target.getClientRects().length) { indicator.hidden = true; return; }
  const box = indicator.offsetParent || indicator.parentElement;
  if (!box) return;
  const r = target.getBoundingClientRect();
  const b = box.getBoundingClientRect();
  const pos = axis === 'y' ? r.top - b.top + box.scrollTop : r.left - b.left + box.scrollLeft;
  const size = axis === 'y' ? r.height : r.width;
  const was = indicatorAt.get(indicator);
  const wasHidden = indicator.hidden;
  if (was && was.pos === pos && was.size === size && !wasHidden) return; // already there (or on its way)
  // Mid-slide, the marker is where its animation has it, not at the last target: read that
  // before the new place is set, then take over from it.
  let now = null;
  if (was && was.anim && was.anim.playState === 'running') {
    const t = getComputedStyle(indicator).transform;
    if (t && t !== 'none') now = t;
  }
  if (was && was.anim) was.anim.cancel();
  indicator.hidden = false;
  indicator.style.setProperty(axis === 'y' ? 'height' : 'width', `${size}px`);
  const move = v => (axis === 'y' ? `translate3d(0, ${v}px, 0)` : `translate3d(${v}px, 0, 0)`);
  indicator.style.transform = move(pos);
  const at = { pos, size, anim: null };
  indicatorAt.set(indicator, at);
  if (!animate || wasHidden || !was || reducedMotion() || !canAnimate(indicator)) return;
  let fromPos = was.pos;
  if (now) {
    const m = new DOMMatrixReadOnly(now);
    fromPos = axis === 'y' ? m.f : m.e;
  }
  if (Math.abs(fromPos - pos) < 0.5) return; // only the size changed
  const stretch = axis === 'y' ? 'scaleY(1.5)' : 'scaleX(1.35)';
  at.anim = indicator.animate([
    { transform: now || move(fromPos) },
    { transform: `${move((fromPos + pos) / 2)} ${stretch}`, offset: 0.45 },
    { transform: move(pos) },
  ], { duration: 380, easing: EASE.out });
}

const pills = new WeakMap(); // group -> its segPill controller

/** Give a segmented control a sliding pill: `group` holds items (`item` selector, default
 *  '.seg-item') that each wrap a radio. The pill sits under the checked item and slides to
 *  a new one with the spring (FLIP: the new size and place are set at once, the move is a
 *  transform). The group gets .has-pill, which turns off the per-item checked background of
 *  .seg (a view's own markup needs its own .has-pill rule), and becomes position: relative
 *  if it was static. Items must be position: relative (or z-index above the pill) to sit on
 *  top of it. Returns {update, destroy}. Markup: app.css .seg > .seg-item > input + span, or
 *  a view's own (Overview's range, Plates' presets, Settings' webhook choice).
 *  It follows the checked radio however it changes: a click or arrow key (change/input
 *  events), code setting `radio.checked = true` (the group's radios report it), and radios
 *  added later. Anything else that moves the checked state without touching `.checked`
 *  (form.reset()) needs a call to update(). Calling segPill() again on the same group
 *  returns the same controller (a different `item` selector replaces it).
 *    segPill(rangeEl, {item: 'label'})  */
export function segPill(group, { item = '.seg-item' } = {}) {
  if (!group) return { update() {}, destroy() {} };
  const existing = pills.get(group);
  if (existing) {
    if (existing.item === item) { existing.update({ animate: false }); return existing; }
    existing.destroy();
  }
  let pill = group.querySelector(':scope > .seg-pill');
  if (!pill) { pill = hidden(span('seg-pill')); group.prepend(pill); }
  if (getComputedStyle(group).position === 'static') group.style.position = 'relative'; // the pill's frame
  group.classList.add('has-pill');
  let last = null;
  const update = ({ animate = true } = {}) => {
    const on = [...group.querySelectorAll(item)].find(el => el.querySelector('input:checked'));
    if (!on) { pill.hidden = true; last = null; return; }
    pill.hidden = false;
    // Where the pill sits untransformed, from its box minus its current transform (a
    // <fieldset> places absolute children inside its padding, other boxes at their padding
    // edge, so offsets alone would be off by that much). The pill scales from its left edge.
    const t = getComputedStyle(pill).transform;
    const m = t && t !== 'none' ? new DOMMatrixReadOnly(t) : { e: 0, f: 0 };
    const pr = pill.getBoundingClientRect();
    const r = on.getBoundingClientRect();
    const x = Math.round((r.left - (pr.left - m.e)) * 100) / 100;
    const y = Math.round((r.top - (pr.top - m.f)) * 100) / 100;
    const w = on.offsetWidth;
    const hgt = on.offsetHeight;
    pill.style.width = `${w}px`;
    pill.style.height = `${hgt}px`;
    pill.style.transform = `translate(${x}px, ${y}px)`;
    const prev = last;
    last = { x, y, w };
    if (!animate || !prev || (prev.x === x && prev.y === y && prev.w === w) || reducedMotion() || !canAnimate(pill)) return;
    // A second change mid-slide carries on from where the pill is now (its width is
    // already the new one, so its current scale is rebased onto it).
    const moving = pill.getAnimations().length > 0 && m.a !== undefined;
    for (const a of pill.getAnimations()) a.cancel();
    const from = moving ? `translate(${m.e}px, ${m.f}px) scaleX(${(m.a * prev.w) / w})`
      : `translate(${prev.x}px, ${prev.y}px) scaleX(${prev.w / w})`;
    pill.animate([{ transform: from }, { transform: `translate(${x}px, ${y}px) scaleX(1)` }],
      { duration: 380, easing: EASE.settle }); // a softer spring: the pill never leaves the control
  };
  let live = true;
  let queued = false;
  const soon = () => { // one update after the current task's changes (unchecking one radio, checking another)
    if (queued) return;
    queued = true;
    queueMicrotask(() => { queued = false; if (live) update(); });
  };
  // `radio.checked = true` in code fires no event: each radio's own `checked` setter wraps
  // the native one and reports the change. destroy() puts the native one back.
  const native = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'checked');
  const watched = new Set();
  const watch = () => {
    if (!native || !native.set) return;
    for (const input of group.querySelectorAll('input[type="radio"]')) {
      if (watched.has(input)) continue;
      watched.add(input);
      Object.defineProperty(input, 'checked', {
        configurable: true,
        enumerable: true,
        get() { return native.get.call(this); },
        set(v) { native.set.call(this, v); soon(); },
      });
    }
  };
  watch();
  const onChange = () => update();
  group.addEventListener('change', onChange);
  group.addEventListener('input', onChange);
  const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(() => update({ animate: false })) : null;
  if (ro) ro.observe(group);
  // Items added or replaced later: watch their radios, and place the pill without a slide.
  const mo = typeof MutationObserver === 'function'
    ? new MutationObserver(() => { watch(); update({ animate: false }); }) : null;
  if (mo) mo.observe(group, { childList: true, subtree: true });
  update({ animate: false });
  const controller = {
    item,
    update,
    destroy() {
      if (!live) return;
      live = false;
      pills.delete(group);
      group.removeEventListener('change', onChange);
      group.removeEventListener('input', onChange);
      if (ro) ro.disconnect();
      if (mo) mo.disconnect();
      for (const input of watched) delete input.checked; // the native accessor again
      watched.clear();
      pill.remove();
      group.classList.remove('has-pill');
    },
  };
  pills.set(group, controller);
  return controller;
}

// ---- the read -------------------------------------------------------------------------------

const READ_CAP = 1200; // "the read" ends by then, however many boxes and rows

/** "The read", the signature sequence, once the server has answered (stop the scanSweep
 *  first): boxes lock on left to right, each result row rises with its plate flipping in
 *  and its ticks drawing, and the rows' badges pop in last. It ends by 1.2 s whatever the
 *  count: a large read shortens every delay and stagger by one factor (the animations
 *  themselves keep their length). All the data is already in the DOM. `light: true` skips
 *  the boxes and tightens the timing (Live, Overview's latest reads, the plate detail).
 *  `delay` starts the whole read later (after a view's own entrance); the 1.2 s cap is
 *  counted from there. It all plays as one sequence(), so it costs the main thread about
 *  as much as a single animation.
 *    await sweep.stop();
 *    readSequence({boxes: [...frame.querySelectorAll('.box')], rows: [...list.children]});  */
export function readSequence({ boxes = [], rows = [], chip = '.plate', badges = '.badge', light = false, delay = 0 } = {}) {
  if (reducedMotion()) {
    for (const b of boxes) lockOn(b);
    return Promise.resolve();
  }
  const ordered = [...boxes].sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
  const boxStep = ordered.length > 1 ? Math.min(70, 280 / (ordered.length - 1)) : 0;
  const rowsAt = ordered.length ? 160 + Math.min(280, (ordered.length - 1) * boxStep) : 0;
  const list = [...rows];
  const rowStep = list.length > 1 ? Math.min(light ? 60 : 90, 300 / (list.length - 1)) : 0;
  const flipStep = light ? 40 : 55;
  const badgeAt = light ? 420 : 560;
  const plan = list.map((row, i) => {
    const plate = chip ? (row.matches(chip) ? row : row.querySelector(chip)) : null;
    return {
      row,
      plate,
      at: rowsAt + i * rowStep,
      glyphs: plate ? plate.querySelectorAll('.plate-text > span:not(.sep):not(.flip-card)').length : 0,
      ticks: plate ? plate.querySelectorAll('.tick').length : 0,
      pops: badges ? [...row.querySelectorAll(badges)].filter(canAnimate) : [],
    };
  });

  // When each part ends, as [the part that scales, the part that does not] (ms). The
  // delays and staggers scale; each animation's own length does not. (A part whose own
  // length alone passed READ_CAP would squeeze every delay to 0; the longest here is 540.)
  const ends = [];
  if (ordered.length) ends.push([(ordered.length - 1) * boxStep, 540]); // lockOn: 220 + 320
  for (const p of plan) {
    ends.push([p.at, 360]);
    if (p.plate) { // flipIn: the last card lands, then the last tick draws (ticks step at half the stagger)
      ends.push([p.at + 60 + Math.max(0, p.glyphs - 1) * flipStep + Math.max(0, p.ticks - 1) * (flipStep / 2), 320]);
    }
    if (p.pops.length) ends.push([p.at + badgeAt + (p.pops.length - 1) * 50, 320]);
  }
  const k = Math.min(1, ...ends.map(([s, f]) => (s > 0 ? Math.max(0, READ_CAP - f) / s : 1)));

  const seq = sequence();
  const d = Math.max(0, delay);
  ordered.forEach((b, i) => lockOn(b, { delay: d + i * boxStep * k, seq }));
  for (const p of plan) {
    const at = d + p.at * k;
    reveal(p.row, null, { delay: at, again: true, duration: 360, seq });
    if (p.plate) addFlip(seq, p.plate, { at: at + 60 * k, stagger: flipStep * k });
    p.pops.forEach((badge, j) => addPop(seq, badge, at + (badgeAt + j * 50) * k));
  }
  return seq.play();
}

// ---- switches -------------------------------------------------------------------------------

/** A switch that was just flipped gives a small spring: the track squashes and settles
 *  (the knob's own slide is CSS). Call it from the input's change handler.
 *    input.addEventListener('change', () => springSwitch(input));  */
export function springSwitch(input) {
  if (!input || reducedMotion() || !canAnimate(input)) return Promise.resolve();
  return settle(input.animate([
    { transform: 'scale(1)' },
    { transform: 'scale(1.14, .86)', offset: 0.3 },
    { transform: 'scale(.97, 1.04)', offset: 0.62 },
    { transform: 'scale(1)' },
  ], { duration: 460, easing: EASE.out }));
}

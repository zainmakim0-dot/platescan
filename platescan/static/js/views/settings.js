// Settings: recognition, camera visits, storage, notifications, the plate list, vehicle
// lookup, exports and version. Every control saves itself with PATCH /api/settings and says
// "Saved" (or the server's reason it was not) right next to it.
//
// Night drive: each group stands by a round road sign in the colour of the page it belongs
// with (the rail's colours), and the sign and title stay beside their panel while it scrolls.
// Groups rise in as they come into view; what is in them answers then: the usage and list
// counts roll, the list's first plates flip in, and on the phone panel the QR code is swept
// slowly by a reader line while it is on screen and the access code flips in. A save says
// "Saved" with a spring and its check drawing; a region you pick catches the light.
import { get, send, upload } from '../api.js';
import { bus, setTitle } from '../app.js';
import { EASE, countUp, flipIn, glint, lockOn, reducedMotion, reveal, scanSweep, segPill } from '../motion.js';
import {
  coalesce, copyText, debounce, dialog, emptyState, errMessage, failed, fmtBytes, h, icon, lookupFailed, pairs, pct, plateChip,
  sentence, svg, toast, uid,
} from '../ui.js';

const SAVED_MS = 2500;
const LAN_COMMAND = 'uv run platescan-web --host 0.0.0.0 --https';
const NEW_CODE_COMMAND = 'uv run platescan-web --new-code';

const nf = new Intl.NumberFormat();

/** "ABCD2345" -> "ABCD-2345", the way the sign-in page shows it. */
function formatCode(code) {
  const c = String(code || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  return c.length === 8 ? `${c.slice(0, 4)}-${c.slice(4)}` : c;
}

// ---- the QR code: the server's SVG, rebuilt from an allowlist -------------------------
// Only <svg>, <g>, <path> and <rect>, only these attributes, and only plain values: no
// scripts, no event handlers, no links, no styles, no url() paints. A fresh tree is built
// with svg(), so no node of the parsed document ever enters the page.
const QR_TAGS = {
  svg: ['width', 'height', 'viewBox'],
  g: ['transform', 'fill', 'stroke', 'stroke-width'],
  path: ['d', 'fill', 'stroke', 'stroke-width', 'fill-rule', 'transform'],
  rect: ['x', 'y', 'width', 'height', 'fill', 'stroke', 'stroke-width', 'transform'],
};
const PAINT_VALUE = /^(#[0-9a-f]{3,8}|none|[a-z]{3,20})$/i;
const QR_VALUES = {
  d: /^[MmLlHhVvZzCcSsQqTtAa0-9\s.,+-]+$/,
  fill: PAINT_VALUE,
  stroke: PAINT_VALUE,
  'fill-rule': /^(nonzero|evenodd)$/,
  transform: /^(\s*(scale|translate)\(\s*-?[\d.]+(\s*[, ]\s*-?[\d.]+)?\s*\))+\s*$/,
  viewBox: /^-?[\d.]+([\s,]+-?[\d.]+){3}$/,
};
const QR_NUMBER = /^-?[\d.]+$/;
const SVG_NS = 'http://www.w3.org/2000/svg';

/** The QR code as a clean <svg> labelled `label`, or null when it is not a plain drawing. */
function cleanQr(markup, label) {
  let doc;
  try {
    doc = new DOMParser().parseFromString(String(markup || ''), 'image/svg+xml');
  } catch {
    return null;
  }
  const top = doc && doc.documentElement;
  if (!top || top.localName !== 'svg' || doc.getElementsByTagName('parsererror').length) return null;
  const copy = node => {
    const tag = node.localName;
    if (!Object.hasOwn(QR_TAGS, tag) || (node.namespaceURI && node.namespaceURI !== SVG_NS)) return null;
    const attrs = {};
    for (const name of QR_TAGS[tag]) {
      const v = node.getAttribute(name);
      if (v === null) continue;
      const rule = QR_VALUES[name] || QR_NUMBER;
      if (rule.test(v.trim())) attrs[name] = v.trim();
    }
    return { tag, attrs, kids: [...node.children].map(copy).filter(Boolean) };
  };
  const tree = copy(top);
  if (!tree || !tree.kids.length) return null;
  const build = n => svg(n.tag, n.attrs, n.kids.map(build));
  const out = build(tree);
  // Sized by CSS: a viewBox from the drawn size, and crisp module edges.
  const w = Number(tree.attrs.width);
  const ht = Number(tree.attrs.height);
  if (!tree.attrs.viewBox && w > 0 && ht > 0) out.setAttribute('viewBox', `0 0 ${w} ${ht}`);
  out.removeAttribute('width');
  out.removeAttribute('height');
  out.setAttribute('shape-rendering', 'crispEdges');
  out.setAttribute('class', 's-qr-code');
  out.setAttribute('role', 'img');
  out.setAttribute('aria-label', label);
  return out;
}

/** replaceChildren that skips null and false, like h() does. */
const fill = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false));

// Two signs ui.js has no icon for, drawn the same way (24 px grid, 1.75 px stroke).
const SIGNS = {
  storage: [['ellipse', { cx: 12, cy: 6, rx: 7.5, ry: 2.75 }],
    ['path', { d: 'M4.5 6v12c0 1.52 3.36 2.75 7.5 2.75s7.5-1.23 7.5-2.75V6M4.5 12c0 1.52 3.36 2.75 7.5 2.75s7.5-1.23 7.5-2.75' }]],
  phone: [['rect', { x: 6.5, y: 2.5, width: 11, height: 19, rx: 2.5 }], ['path', { d: 'M10.5 18h3' }]],
};
function sign(name) {
  if (!SIGNS[name]) return icon(name);
  return svg('svg', {
    class: `icon icon-${name}`, viewBox: '0 0 24 24', width: 24, height: 24, fill: 'none', stroke: 'currentColor',
    'stroke-width': 1.75, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false',
  }, SIGNS[name].map(([tag, attrs]) => svg(tag, attrs)));
}

/** A switch that was just flipped gives a small spring: it squashes and settles. */
function springSwitch(input) {
  if (reducedMotion() || typeof input.animate !== 'function') return;
  input.animate([
    { transform: 'scale(1)' },
    { transform: 'scale(1.14, .86)', offset: 0.3 },
    { transform: 'scale(.97, 1.04)', offset: 0.62 },
    { transform: 'scale(1)' },
  ], { duration: 460, easing: EASE.out });
}

export function mount(root) {
  setTitle('Settings');
  let alive = true;
  let current = null; // the last settings the server confirmed
  const syncers = []; // (settings) -> void: show server values in controls the user is not editing
  const pending = new Set(); // in-flight PATCHes; the test alert waits for them
  const timers = new Set();
  const dialogs = new Set();
  const offs = [];
  const life = new AbortController(); // leaving the page aborts the loads in flight
  const opts = { signal: life.signal };

  const later = (fn, ms) => {
    const t = setTimeout(() => { timers.delete(t); fn(); }, ms);
    timers.add(t);
    return t;
  };

  // ---- groups come into view ---------------------------------------------------------
  // A group rises in the first time it comes into view (the ones on screen at once, one
  // after another), its sign popping on the spring. Then what is in it plays its own
  // entrance (onSeen): counts roll, plates flip. Nothing is hidden before that: a group
  // below the fold is fully drawn and only animates as it arrives.
  const seenGroups = new WeakSet();
  const seenHooks = new Map(); // group -> [fn] waiting for it to come into view
  let groupWatch = null; // IntersectionObserver for the groups below the fold

  function onSeen(groupEl, fn) {
    if (seenGroups.has(groupEl)) { fn(); return; }
    if (!seenHooks.has(groupEl)) seenHooks.set(groupEl, []);
    seenHooks.get(groupEl).push(fn);
  }

  /** A group comes into view: it rises in with its sign popping, or, when it arrived already
   *  mostly on screen (a jump, find in page, Page Down), only fades in briefly. */
  function markSeen(groupEl, delay = 0, { jump = false } = {}) {
    if (seenGroups.has(groupEl)) return;
    seenGroups.add(groupEl);
    const parts = [...groupEl.children];
    if (jump) {
      for (const el of parts) el.dataset.reveal = 'fade';
      reveal(parts, null, { stagger: 0, duration: 180 });
      for (const el of parts) delete el.dataset.reveal;
    } else {
      reveal(parts, null, { delay, stagger: 70 });
    }
    const signEl = groupEl.querySelector('.s-sign');
    if (!jump && signEl && !reducedMotion() && typeof signEl.animate === 'function') {
      signEl.animate([{ opacity: 0, transform: 'scale(.4) rotate(-24deg)' }, { opacity: 1, transform: 'none' }],
        { duration: 460, delay: delay + 80, easing: EASE.spring, fill: 'backwards' });
    }
    const hooks = seenHooks.get(groupEl) || [];
    seenHooks.delete(groupEl);
    if (!hooks.length) return;
    if (reducedMotion()) hooks.forEach(fn => fn());
    else later(() => { if (alive) hooks.forEach(fn => fn()); }, jump ? 60 : delay + 160);
  }

  function watchGroups(groups) {
    if (reducedMotion() || typeof IntersectionObserver !== 'function') { groups.forEach(g => markSeen(g)); return; }
    const below = [];
    let k = 0;
    for (const g of groups) {
      if (g.getBoundingClientRect().top < window.innerHeight) markSeen(g, (k++) * 90);
      else below.push(g);
    }
    if (!below.length) return;
    groupWatch = new IntersectionObserver(entries => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        groupWatch.unobserve(e.target);
        // Scrolling brings a group in a few pixels at a time; a jump lands it well inside.
        markSeen(e.target, 0, { jump: e.intersectionRect.height > 160 || e.intersectionRatio > 0.5 });
      }
    });
    below.forEach(g => groupWatch.observe(g));
  }

  // ---- save plumbing -----------------------------------------------------------------

  /** A status slot that says "Saved" for a moment after a save lands: it springs in with its
   *  check drawing left to right, and fades away. */
  function savedSlot() {
    const el = h('span', { class: 's-saved', role: 'status' });
    let gen = 0;
    const still = () => reducedMotion() || typeof el.animate !== 'function';
    el.show = () => {
      clearTimeout(el.timer);
      timers.delete(el.timer);
      const mine = ++gen;
      for (const a of el.getAnimations()) a.cancel();
      const check = icon('check');
      el.replaceChildren(check, 'Saved');
      if (!still()) {
        el.animate([{ opacity: 0, transform: 'translateX(-6px) scale(.86)' }, { opacity: 1, transform: 'none' }],
          { duration: 380, easing: EASE.spring });
        check.animate([{ clipPath: 'inset(0 100% 0 0)' }, { clipPath: 'inset(0 0 0 0)' }],
          { duration: 300, delay: 100, easing: EASE.out, fill: 'backwards' });
      }
      el.timer = later(() => {
        if (still()) { el.replaceChildren(); return; }
        el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 240, easing: EASE.out, fill: 'forwards' })
          .finished.then(() => {
            if (mine !== gen) return; // saved again meanwhile: that "Saved" stays
            el.replaceChildren();
            for (const a of el.getAnimations()) a.cancel();
          }, () => {});
      }, SAVED_MS);
    };
    el.clear = () => {
      gen += 1;
      clearTimeout(el.timer);
      for (const a of el.getAnimations()) a.cancel();
      el.replaceChildren();
    };
    return el;
  }

  /** An error line tied to one or more controls through aria-describedby. */
  function errorLine() {
    return h('p', { class: 's-error', id: uid('s-err'), role: 'alert' });
  }

  function setError(line, controls, msg) {
    line.textContent = msg || '';
    for (const c of controls) {
      if (msg) c.setAttribute('aria-invalid', 'true');
      else c.removeAttribute('aria-invalid');
    }
  }

  /** PATCH one change. Returns the settings the server confirmed, or null when it refused. */
  async function save(patch, { saved, error, controls = [] } = {}) {
    const job = send('PATCH', '/api/settings', patch);
    pending.add(job);
    try {
      const r = await job;
      if (!alive) return null;
      applyPayload(r, { sync: false });
      if (error) setError(error, controls, '');
      if (saved) saved.show();
      return (r && r.settings) || current;
    } catch (err) {
      if (!alive) return null;
      if (saved) saved.clear();
      if (error) setError(error, controls, failed('This setting', 'save', err));
      else toast(failed('This setting', 'save', err), { kind: 'error' });
      return null;
    } finally {
      pending.delete(job);
    }
  }

  /** Hold toggles while their PATCH is in flight, so a second click cannot race the first.
   *  aria-disabled plus a cancelled click (not the disabled property, which would drop
   *  keyboard focus); the checked state is left exactly as it was. Returns the release. */
  function hold(inputs) {
    for (const el of inputs) el.setAttribute('aria-disabled', 'true');
    return () => { for (const el of inputs) el.removeAttribute('aria-disabled'); };
  }
  const held = el => el.getAttribute('aria-disabled') === 'true';
  function guard(el) {
    el.addEventListener('click', e => { if (held(el)) e.preventDefault(); });
    // Arrow keys move a radio group's choice without a click.
    el.addEventListener('keydown', e => { if (held(el) && e.key.startsWith('Arrow')) e.preventDefault(); });
  }

  // A control shows the server's value unless the user is in the middle of editing it.
  const editing = el => document.activeElement === el || el.getAttribute('aria-invalid') === 'true';

  function describe(input, ...ids) {
    input.setAttribute('aria-describedby', ids.filter(Boolean).join(' '));
  }

  // ---- building blocks ---------------------------------------------------------------

  function switchRow({ key, label, hint, before, after }) {
    const input = h('input', { type: 'checkbox', role: 'switch', name: key });
    const saved = savedSlot();
    const error = errorLine();
    const hintEl = hint ? h('p', { class: 's-hint', id: uid('s-hint') }, hint) : null;
    describe(input, hintEl && hintEl.id, error.id);
    guard(input);
    input.addEventListener('change', async () => {
      const want = input.checked;
      const release = hold([input]);
      springSwitch(input);
      try {
        if (before && !(await before(want, { error, input }))) {
          input.checked = current ? !!current[key] : !want;
          return;
        }
        const confirmed = await save({ [key]: want }, { saved, error, controls: [input] });
        if (!alive) return;
        // Success or not, the switch ends up showing what the server holds.
        input.checked = confirmed ? !!confirmed[key] : current ? !!current[key] : !want;
        if (confirmed && after) after(input.checked);
      } finally {
        release();
      }
    });
    syncers.push(s => { if (!editing(input) && !held(input)) input.checked = !!s[key]; });
    return {
      input, error, hintEl,
      el: h('div', { class: 's-row is-switch' },
        h('div', { class: 's-line' }, h('label', { class: 'switch' }, input, h('span', null, label)), saved),
        hintEl, error),
    };
  }

  /** A number inside a sentence: "Keep history for [30] days". */
  function numberRow({ key, before, after, hint, width = 5, min, max, toServer, fromServer, check }) {
    const input = h('input', {
      type: 'number', inputmode: 'decimal', name: key, min, max, step: 'any', class: 's-num', style: { '--w': `${width}ch` },
    });
    const saved = savedSlot();
    const error = errorLine();
    const hintEl = hint ? h('p', { class: 's-hint', id: uid('s-hint') }, hint) : null;
    describe(input, hintEl && hintEl.id, error.id);
    let committed = '';

    async function commit() {
      const raw = input.value.trim();
      if (raw === committed && input.getAttribute('aria-invalid') !== 'true') return;
      const v = Number(raw);
      const problem = raw === '' || !Number.isFinite(v) ? 'Enter a number.' : check(v);
      if (problem) { saved.clear(); setError(error, [input], problem); return; }
      const confirmed = await save({ [key]: toServer(v) }, { saved, error, controls: [input] });
      if (confirmed) committed = raw;
    }
    input.addEventListener('change', commit);
    input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); commit(); } });
    syncers.push(s => {
      if (editing(input) || s[key] === undefined) return;
      input.value = committed = fromServer(s[key]);
    });
    return {
      input,
      el: h('div', { class: 's-row' },
        h('div', { class: 's-line' }, h('label', { class: 's-sentence' }, before, input, after), saved),
        hintEl, error),
    };
  }

  /** A group: its sign, name and a line of direction, then the panel of controls. `tone`
   *  and `mark` pick the sign: the colour and icon of the page the group belongs with. */
  function group(id, { tone, mark }, title, lede, ...body) {
    const titleId = `s-${id}-title`;
    return h('section', { class: 's-group', id: `s-${id}`, 'aria-labelledby': titleId, 'data-tone': tone },
      h('div', { class: 's-intro' },
        h('span', { class: 's-sign', 'aria-hidden': 'true' }, sign(mark)),
        h('div', { class: 's-intro-text' },
          h('h2', { id: titleId }, title), lede ? h('p', { class: 's-lede' }, lede) : null)),
      h('div', { class: 'panel s-panel' }, body));
  }

  // ---- recognition -------------------------------------------------------------------
  const regionsSaved = savedSlot();
  const regionsError = errorLine();
  const regionsHint = h('p', { class: 's-hint', id: uid('s-hint') }, 'Plates are formatted and repaired using these regions’ shapes.');
  const regionsList = h('div', { class: 's-regions' });
  const regionsTitleId = uid('s-regions');
  let regionInputs = [];

  function renderRegions(regions) {
    regionInputs = regions.map(r => {
      const place = r.country && r.country !== r.name ? `${r.name}, ${r.country}` : r.name;
      const input = h('input', {
        type: 'checkbox', name: 'home_regions', value: r.code, 'aria-label': `${place}, plates like ${r.example}`,
      });
      describe(input, regionsHint.id, regionsError.id);
      guard(input);
      const chip = plateChip({ display: r.example, size: 'sm', title: `A ${r.name} plate` });
      input.addEventListener('change', onRegionChange);
      // A region you pick catches the light.
      input.addEventListener('change', () => { if (input.checked) glint(chip); });
      return { r, input, chip };
    });
    regionsList.replaceChildren(...regionInputs.map(({ r, input, chip }) => h('label', { class: 's-region' },
      input,
      h('span', { class: 's-region-name' },
        h('span', null, r.name),
        r.country && r.country !== r.name ? h('span', { class: 's-region-country' }, r.country) : null),
      chip)));
  }

  function showRegions(codes) {
    const want = new Set(codes || []);
    for (const { r, input } of regionInputs) input.checked = want.has(r.code);
  }

  // The PATCH carries the whole list, so every region waits for it, not just the one clicked.
  async function onRegionChange() {
    const codes = regionInputs.filter(x => x.input.checked).map(x => x.r.code);
    const release = hold(regionInputs.map(x => x.input));
    try {
      const confirmed = await save({ home_regions: codes }, { saved: regionsSaved, error: regionsError, controls: [] });
      if (!alive) return;
      const truth = confirmed || current;
      if (truth) showRegions(truth.home_regions);
    } finally {
      release();
    }
  }
  syncers.push(s => {
    if (regionInputs.some(x => held(x.input))) return;
    showRegions(s.home_regions);
  });

  const confInput = h('input', { type: 'range', min: 0.3, max: 0.9, step: 0.05, name: 'min_confidence', class: 's-range' });
  const confOut = h('output', { class: 's-range-value' });
  const confSaved = savedSlot();
  const confError = errorLine();
  const confHint = h('p', { class: 's-hint', id: uid('s-hint') },
    'For photo scans only: a read less sure than this is dropped. Lower keeps more plates; higher keeps fewer mistakes. '
    + 'Cameras, Live and videos confirm a plate over several frames instead.');
  const confId = uid('s-conf');
  confInput.id = confId;
  describe(confInput, confHint.id, confError.id);
  const showConf = () => {
    confOut.textContent = pct(confInput.value);
    confInput.setAttribute('aria-valuetext', pct(confInput.value));
    // how far along the track the thumb is, for the amber fill up to it (settings.css)
    const at = (Number(confInput.value) - Number(confInput.min)) / (Number(confInput.max) - Number(confInput.min));
    confInput.style.setProperty('--at', `${Math.round(Math.min(1, Math.max(0, at)) * 1000) / 10}%`);
  };
  const saveConf = debounce(async () => {
    const v = Math.round(Number(confInput.value) * 100) / 100;
    if (current && Math.abs((current.min_confidence ?? -1) - v) < 1e-9) return;
    await save({ min_confidence: v }, { saved: confSaved, error: confError, controls: [confInput] });
  }, 300);
  confInput.addEventListener('input', showConf);
  confInput.addEventListener('change', saveConf);
  syncers.push(s => {
    if (document.activeElement === confInput || typeof s.min_confidence !== 'number') return;
    confInput.value = String(s.min_confidence);
    showConf();
  });

  const attrs = switchRow({
    key: 'vehicle_attrs', label: 'Estimate vehicle type and colour',
    hint: 'A local model looks at the car around each plate.',
  });

  const recognition = group('recognition', { tone: 'amber', mark: 'scan' }, 'Recognition', 'How plates are read and written.',
    h('div', { class: 's-row', role: 'group', 'aria-labelledby': regionsTitleId },
      h('div', { class: 's-line' }, h('h3', { id: regionsTitleId }, 'Home regions'), regionsSaved),
      regionsHint, regionsList, regionsError),
    h('div', { class: 's-row' },
      h('div', { class: 's-line' }, h('label', { for: confId, class: 's-label' }, 'Minimum confidence'), confSaved),
      h('div', { class: 's-range-row' },
        h('div', { class: 's-range-col' }, confInput,
          h('div', { class: 's-range-scale', 'aria-hidden': 'true' }, h('span', null, '30%'), h('span', null, '90%'))),
        confOut),
      confHint, confError),
    attrs.el);

  // ---- camera visits -----------------------------------------------------------------
  const minutes = s => { const m = s / 60; return String(Math.round(m * 100) / 100); };
  const gap = numberRow({
    key: 'revisit_gap_s', before: 'Count a return within ', after: ' minutes as the same visit',
    hint: 'A car that leaves and comes back sooner than this stays one visit.',
    min: 1, max: 1440, width: 5,
    check: v => (v < 1 || v > 1440 ? 'Enter between 1 and 1440 minutes.' : null),
    toServer: v => Math.round(v * 60), fromServer: minutes,
  });
  const visits = group('visits', { tone: 'go', mark: 'camera' }, 'Camera visits', 'When a returning car starts a new visit.', gap.el);

  // ---- storage -----------------------------------------------------------------------
  const photos = switchRow({
    key: 'save_images', label: 'Save photos with each read',
    hint: 'The plate crop and the whole frame, so you can check a read later.',
  });
  const retention = numberRow({
    key: 'retention_days', before: 'Keep history for ', after: ' days (0 keeps everything)',
    hint: 'Older sightings and their photos are deleted every hour, and when platescan starts.',
    min: 0, max: 3650, width: 6,
    check: v => (!Number.isInteger(v) || v < 0 || v > 3650 ? 'Enter a whole number of days, from 0 to 3650.' : null),
    toServer: v => v, fromServer: v => String(v),
  });
  const usage = h('div', { class: 's-usage' }, h('p', { class: 'muted' }, 'Measuring…'));

  /** A number as the page shows it: {text, value, format}. `value` is the shown number (4.5
   *  for "4.5 MB") and `format` writes any number the same way, so a roll moves in shown
   *  units. A size whose shown form cannot be rebuilt exactly gets no format (no roll). */
  const countShown = n => ({ text: nf.format(n), value: n, format: v => nf.format(v) });
  function sizeShown(n) {
    const text = fmtBytes(n) || '0 B';
    const unit = text.slice(text.lastIndexOf(' ') + 1);
    let x = Math.max(0, n);
    let steps = 0;
    while (x >= 1000 && steps < 8) { x /= 1000; steps += 1; }
    const digits = steps === 0 || x >= 10 ? 0 : 1; // as fmtBytes rounds
    const nfSize = new Intl.NumberFormat(undefined, { maximumFractionDigits: digits });
    const format = v => `${nfSize.format(v)} ${unit}`;
    const value = Number(x.toFixed(digits));
    return format(value) === text ? { text, value, format } : { text, value: null, format: null };
  }
  const USAGE = [['Sightings', 'events', countShown], ['Database', 'db_bytes', sizeShown], ['Images', 'media_bytes', sizeShown]];
  let usageShown = null; // what was last shown, so only a change in the shown text rolls
  const digitCount = text => text.replace(/\D/g, '').length;

  function renderUsage(st) {
    if (!st) return;
    const now = USAGE.map(([, key, shownAs]) => shownAs(Number(st[key]) || 0));
    const was = usageShown;
    usageShown = now;
    usage.replaceChildren(pairs(USAGE.map(([label], i) => [label, now[i].text])));
    if (was && was.every((w, i) => w.text === now[i].text)) return;
    const dds = [...usage.querySelectorAll('dd')];
    onSeen(storage, () => dds.forEach((dd, i) => {
      const to = now[i];
      const from = was && was[i];
      if (!dd.isConnected || !to.format || (from && from.text === to.text)) return;
      if (!from) { // first view: rolls up from 0
        countUp(dd, to.value, { format: to.format, delay: i * 80 });
        return;
      }
      // A live change rolls from the old shown number, in the same unit and digit count;
      // anything else (KB to MB) just shows the new text.
      const sameUnit = from.format && from.format(from.value) === from.text && to.format(from.value) === from.text;
      if (sameUnit && digitCount(from.text) === digitCount(to.text)) {
        countUp(dd, to.value, { from: from.value, format: to.format, duration: 500 });
      }
    }));
  }

  const deleteBtn = h('button', { type: 'button', class: 'btn danger' }, icon('trash'), 'Delete all history');
  deleteBtn.addEventListener('click', confirmDeleteAll);

  function confirmDeleteAll() {
    const inputId = uid('s-confirm');
    const input = h('input', {
      id: inputId, type: 'text', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'characters',
      class: 's-confirm-input',
    });
    const d = dialog({
      title: 'Delete all history?',
      body: [
        h('p', null, 'Every sighting, photo and alert is deleted for good. Your watchlist, plate list, cameras and settings stay.'),
        h('div', { class: 'field' }, h('label', { for: inputId }, 'Type DELETE to confirm'), input),
      ],
      actions: [
        { label: 'Cancel' },
        {
          label: 'Delete all history', kind: 'danger', icon: 'trash', failed: ['Deleting the history', 'work'],
          fn: async () => {
            if (input.value.trim() !== 'DELETE') { input.focus(); return false; }
            await send('DELETE', '/api/data');
            if (!alive) return undefined;
            toast('Deleted all history.', { kind: 'ok' });
            loadSettings();
            return undefined;
          },
        },
      ],
      onClose: () => dialogs.delete(d),
    });
    dialogs.add(d);
    const confirmBtn = d.el.querySelector('.dialog-foot .btn.danger');
    const sync = () => { if (confirmBtn) confirmBtn.disabled = input.value.trim() !== 'DELETE'; };
    input.addEventListener('input', sync);
    // Enter confirms once the word is typed (the dialog's own Enter only runs primary actions).
    input.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.isComposing && confirmBtn && !confirmBtn.disabled) { e.preventDefault(); confirmBtn.click(); }
    });
    sync();
  }

  const storage = group('storage', { tone: 'dusk', mark: 'storage' }, 'Storage', 'What is kept, and for how long.',
    photos.el,
    retention.el,
    h('div', { class: 's-row' }, h('h3', null, 'Usage'), usage),
    h('div', { class: 's-row s-danger' },
      h('div', { class: 's-line' }, deleteBtn),
      h('p', { class: 's-hint' }, 'Deletes every sighting, photo and alert. Your watchlist, plate list and settings stay.')));

  // ---- notifications -----------------------------------------------------------------
  const sound = switchRow({ key: 'notify_sound', label: 'Sound', hint: 'A chime in this browser when an alert arrives.' });
  const mac = switchRow({
    key: 'notify_macos', label: 'Mac notifications',
    hint: 'Alerts show in Notification Centre on the Mac running platescan.',
  });
  const canNotify = 'Notification' in window;
  const BLOCKED = 'This browser blocks notifications from platescan. Allow them for this site in the browser’s settings, then turn this on again.';
  const browser = switchRow({
    key: 'notify_browser', label: 'Browser notifications',
    hint: canNotify ? 'A system notification from this browser when an alert arrives, even in another tab.'
      : 'This browser cannot show notifications.',
    before: async (want, { error }) => {
      if (!want) return true;
      if (!canNotify) return false;
      let perm = Notification.permission;
      if (perm === 'default') {
        try { perm = await Notification.requestPermission(); } catch { perm = 'denied'; }
      }
      if (!alive) return false;
      if (perm !== 'granted') { setError(error, [], BLOCKED); return false; }
      return true;
    },
  });
  // On, but this browser said no: say why nothing will show here.
  syncers.push(s => {
    if (!canNotify || !s.notify_browser) return;
    if (Notification.permission === 'denied') setError(browser.error, [], BLOCKED);
  });
  if (!canNotify) browser.input.disabled = true;

  const hookId = uid('s-hook');
  const hookInput = h('input', {
    id: hookId, type: 'url', inputmode: 'url', name: 'webhook_url', autocomplete: 'off', spellcheck: 'false',
    placeholder: 'https://example.com/platescan', class: 's-url',
  });
  const hookSaved = savedSlot();
  const hookError = errorLine();
  const hookHint = h('p', { class: 's-hint', id: uid('s-hint') }, 'platescan posts each alert here as JSON. Leave it empty to turn the webhook off.');
  describe(hookInput, hookHint.id, hookError.id);
  let hookCommitted = '';
  // The server's own rule (http or https, with a host), checked here first so a typo
  // is answered at once instead of by a refused request.
  const hookProblem = v => {
    if (!v) return null;
    let u = null;
    try { u = new URL(v); } catch { /* not an address at all */ }
    return u && (u.protocol === 'http:' || u.protocol === 'https:') && u.host ? null
      : 'The webhook address must start with http:// or https://, like https://example.com/platescan.';
  };
  async function commitHook() {
    const v = hookInput.value.trim();
    if (v === hookCommitted && hookInput.getAttribute('aria-invalid') !== 'true') return;
    const problem = hookProblem(v);
    if (problem) { hookSaved.clear(); setError(hookError, [hookInput], problem); return; }
    const confirmed = await save({ webhook_url: v }, { saved: hookSaved, error: hookError, controls: [hookInput] });
    if (confirmed) hookCommitted = v;
  }
  hookInput.addEventListener('change', commitHook);
  hookInput.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); commitHook(); } });
  syncers.push(s => { if (!editing(hookInput)) hookInput.value = hookCommitted = s.webhook_url || ''; });

  const eventsSaved = savedSlot();
  const eventsError = errorLine();
  const eventsName = uid('s-events');
  const eventsTitleId = uid('s-events-title');
  const eventRadios = [['alerts', 'Only alerts'], ['all', 'Every read']].map(([value, text]) => {
    const input = h('input', { type: 'radio', name: eventsName, value });
    guard(input);
    input.addEventListener('change', async () => {
      if (!input.checked) return;
      const release = hold(eventRadios.map(x => x.input));
      try {
        const confirmed = await save({ webhook_events: value }, { saved: eventsSaved, error: eventsError, controls: [] });
        if (!alive) return;
        const truth = confirmed || current;
        if (truth) syncEvents(truth);
      } finally {
        release();
      }
    });
    return { input, el: h('label', { class: 'seg-item s-seg' }, input, h('span', null, text)) };
  });
  const eventsSegs = h('div', { class: 'seg s-segs' }, eventRadios.map(r => r.el));
  const eventsPill = segPill(eventsSegs); // slides on a change; update() follows a value set here
  function syncEvents(s) {
    for (const { input } of eventRadios) input.checked = input.value === (s.webhook_events || 'alerts');
    eventsPill.update();
  }
  syncers.push(s => {
    if (!eventRadios.some(r => r.input === document.activeElement || held(r.input))) syncEvents(s);
  });

  const testBtn = h('button', { type: 'button', class: 'btn' }, icon('bell'), 'Send test alert');
  const testResult = h('div', { class: 's-test-result', role: 'status' });
  testBtn.addEventListener('click', async () => {
    testBtn.disabled = true;
    testResult.replaceChildren(h('p', { class: 'muted' }, 'Sending…'));
    try {
      await Promise.allSettled([...pending]); // a webhook address typed a moment ago is saved first
      const r = await send('POST', '/api/notify/test');
      if (!alive) return;
      testResult.replaceChildren(...testLines(r));
      reveal([...testResult.children], null, { stagger: 110, again: true });
    } catch (err) {
      if (alive) testResult.replaceChildren(resultLine(false, 'Test alert', `Did not send: ${sentence(errMessage(err))}`));
    } finally {
      testBtn.disabled = false;
    }
  });

  function resultLine(ok, what, detail) {
    return h('p', { class: ['s-result', ok === true ? 'is-ok' : ok === false ? 'is-bad' : 'is-off'] },
      h('span', { class: 's-result-icon' }, icon(ok === true ? 'check' : ok === false ? 'x' : 'bell')),
      h('span', { class: 's-result-what' }, what), detail);
  }

  function testLines(r) {
    const lines = [];
    const hook = r && r.webhook;
    if (!hook) lines.push(resultLine(null, 'Webhook', 'No address saved, so nothing was sent.'));
    else if (hook[0]) lines.push(resultLine(true, 'Webhook', `Delivered (${hook[1]}).`));
    // "[Errno 61] Connection refused" -> "Connection refused."
    else lines.push(resultLine(false, 'Webhook', `Did not deliver: ${sentence(String(hook[1] || '').replace(/^\[Errno -?\d+\]\s*/, ''))}`));
    lines.push(r && r.macos ? resultLine(true, 'Mac', 'Notification sent.') : resultLine(null, 'Mac', 'Mac notifications are off.'));
    lines.push(resultLine(true, 'This browser', 'A test alert banner is showing at the top.'));
    return lines;
  }

  const notifications = group('notifications', { tone: 'stop', mark: 'bell' }, 'Notifications', 'How alerts reach you.',
    sound.el, mac.el, browser.el,
    h('div', { class: 's-row' },
      h('div', { class: 's-line' }, h('label', { for: hookId, class: 's-label' }, 'Webhook address'), hookSaved),
      hookInput, hookHint, hookError),
    h('div', { class: 's-row', role: 'radiogroup', 'aria-labelledby': eventsTitleId },
      h('div', { class: 's-line' }, h('span', { class: 's-label', id: eventsTitleId }, 'Send to webhook'), eventsSaved),
      eventsSegs,
      eventsError),
    h('div', { class: 's-row' },
      h('div', { class: 's-line' }, testBtn),
      h('p', { class: 's-hint' }, 'Sends a sample alert through every channel that is on.'),
      testResult));

  // ---- use on your phone -------------------------------------------------------------
  const phone = group('phone', { tone: 'xenon', mark: 'phone' }, 'Use on your phone', 'Read plates and get alerts on a phone on the same network.',
    h('div', { class: 's-row' }, h('p', { class: 'muted' }, 'Checking how platescan was started…')));
  const phonePanel = phone.querySelector('.s-panel');
  let lanSig = '';
  let phoneMotion = null; // {stop()}: the QR code's reader line and what starts it

  /** The phone panel's entrance, once it is on screen: a camera's brackets lock onto the QR
   *  code, then a reader line sweeps it slowly for as long as it is in view (not at all under
   *  reduced motion: the code stays clear to scan), and the access code flips in and catches
   *  the light. */
  function phoneEntrance() {
    if (phoneMotion) { phoneMotion.stop(); phoneMotion = null; }
    const chip = phonePanel.querySelector('.s-code-chip');
    const box = phonePanel.querySelector('.s-qr');
    if (!chip && !box) return;
    let stopped = false;
    let io = null;
    let sweep = null;
    phoneMotion = {
      stop() {
        stopped = true;
        if (io) io.disconnect();
        if (sweep) { sweep.stop(); sweep = null; }
      },
    };
    onSeen(phone, () => {
      if (stopped) return;
      if (chip && chip.isConnected) flipIn(chip, { delay: 260, stagger: 60, ticks: false, glint: true });
      if (!box || !box.isConnected) return;
      lockOn(box).then(() => {
        if (stopped || reducedMotion() || typeof IntersectionObserver !== 'function') return;
        io = new IntersectionObserver(([e]) => {
          if (e.isIntersecting && !sweep) sweep = scanSweep(box, { duration: 3600 });
          else if (!e.isIntersecting && sweep) { sweep.stop(); sweep = null; }
        });
        io.observe(box);
      });
    });
  }

  function copyButton(text, what, { label = 'Copy', iconOnly = false } = {}) {
    const onCopy = async () => {
      try {
        await copyText(text);
        toast(`Copied ${what}`, { kind: 'ok' });
      } catch (err) {
        toast(sentence(errMessage(err)), { kind: 'error' });
      }
    };
    return iconOnly
      ? h('button', { type: 'button', class: 'icon-btn sm', 'aria-label': `Copy ${what}`, title: `Copy ${what}`, onClick: onCopy }, icon('copy'))
      : h('button', { type: 'button', class: 'btn sm', onClick: onCopy }, icon('copy'), label);
  }

  /** A command to run in Terminal, with a button that copies it. A narrow screen wraps it
   *  between words, never inside one ("--host" stays whole). */
  function command(text, what) {
    const words = text.split(' ').map((w, i) => [i ? ' ' : null, h('span', { class: 's-word' }, w)]);
    return h('div', { class: 's-cmd' }, h('code', null, words), copyButton(text, what, { label: 'Copy command' }));
  }

  const PRIVACY = 'Anyone on your network who has the access code can see your plate history.';

  /** Loopback only: how to open it to the network. */
  function phoneOff() {
    return [
      h('div', { class: 's-row' },
        h('p', null, 'platescan only accepts connections from this Mac. To use a phone, restart it with:'),
        command(LAN_COMMAND, 'the command')),
      h('div', { class: 's-row' }, h('p', { class: 's-hint' }, PRIVACY)),
    ];
  }

  /** Open to the network: the QR code, the addresses, and the access code, in the order a
   *  phone needs them. */
  function phoneOn(r) {
    const urls = Array.isArray(r.urls) ? r.urls.filter(u => typeof u === 'string' && /^https?:\/\//.test(u)) : [];
    const code = formatCode(r.access_code);
    const qr = urls.length && r.qr_svg ? cleanQr(r.qr_svg, `QR code that opens ${urls[0]}`) : null;
    const steps = [];
    steps.push(h('li', null,
      h('h3', null, 'Open platescan on the phone'),
      urls.length
        ? [h('p', null, qr ? 'Point the phone’s camera at the code, or type the address:' : 'Type the address in the phone’s browser:'),
          h('ul', { class: 's-urls' }, urls.map(u => h('li', null,
            h('a', { href: u, target: '_blank', rel: 'noopener', class: 's-url-link' }, u),
            copyButton(u, 'the address', { iconOnly: true }))))]
        : h('p', null, 'This Mac has no network address right now. Connect it to Wi-Fi, then reload this page.')));
    if (r.https) {
      steps.push(h('li', null,
        h('h3', null, 'Continue past the warning'),
        h('p', null, 'Your phone will warn that the certificate is self-signed; that is expected on your own network.')));
    }
    steps.push(h('li', null,
      h('h3', null, 'Enter the access code'),
      code
        ? h('div', { class: 's-code' }, codeChip(code), copyButton(code, 'the access code', { label: 'Copy code' }))
        : h('p', { class: 's-error' }, 'No access code is set. Restart platescan to make one.')));
    const rows = [
      h('div', { class: ['s-row', 's-phone', qr ? null : 'no-qr'] },
        qr ? h('div', { class: 's-qr' }, qr) : null,
        h('ol', { class: 's-steps' }, steps)),
    ];
    if (!r.https) {
      rows.push(h('div', { class: 's-row' }, h('p', { class: 's-hint' },
        'This address is not encrypted, so a phone’s browser will not let Live use its camera. To use it, restart with ',
        h('code', null, '--https'), ' as well.')));
    }
    rows.push(h('div', { class: 's-row' },
      h('p', { class: 's-hint' }, PRIVACY, ' To change the code, and sign every phone out, restart platescan with:'),
      command(NEW_CODE_COMMAND, 'the command')));
    return rows;
  }

  /** The access code as a plate: the one thing to read off this screen and type in. */
  function codeChip(code) {
    const chip = plateChip({ display: code, size: 'md' });
    chip.setAttribute('aria-label', `Access code ${[...code].filter(c => c !== '-').join(' ')}`);
    chip.classList.add('s-code-chip');
    return chip;
  }

  async function loadLan() {
    let r;
    try {
      r = await get('/api/lan', null, opts);
    } catch (err) {
      if (!alive) return;
      lanSig = '';
      if (phoneMotion) { phoneMotion.stop(); phoneMotion = null; }
      fill(phonePanel, h('div', { class: 's-row' },
        h('p', { class: 's-error' }, failed('How to reach platescan from a phone', 'load', err))));
      return;
    }
    if (!alive || !r) return;
    const sig = JSON.stringify([r.lan, r.https, r.urls, r.access_code, r.qr_svg]);
    if (sig === lanSig) return; // unchanged: keep focus and the page where they are
    lanSig = sig;
    const hadFocus = phonePanel.contains(document.activeElement);
    fill(phonePanel, r.lan ? phoneOn(r) : phoneOff());
    phoneEntrance();
    if (hadFocus) { // what had focus is gone: keep it in this group
      const title = phone.querySelector('h2');
      title.tabIndex = -1;
      title.focus({ preventScroll: true });
    }
  }

  // ---- plate list --------------------------------------------------------------------
  const listSummary = h('div', { class: 's-list' }, h('p', { class: 'muted' }, 'Loading your plate list…'));
  const fileInput = h('input', { type: 'file', accept: '.csv,text/csv', class: 'sr-only', tabindex: -1, 'aria-hidden': 'true' });
  const replaceBtn = h('button', { type: 'button', class: 'btn' }, icon('upload'), 'Replace list…');
  const listResult = h('p', { class: 's-list-result', role: 'status' });
  const listError = errorLine();
  let listCount = null;
  replaceBtn.addEventListener('click', () => fileInput.click());
  fileInput.addEventListener('change', () => {
    const file = fileInput.files && fileInput.files[0];
    fileInput.value = '';
    if (file) confirmReplace(file);
  });

  let listShown = null; // the count and first plates last shown, so a refresh with the same list stays still

  function renderList(r) {
    const count = Number(r && r.count) || 0;
    const was = listCount;
    listCount = count;
    const sample = (r && Array.isArray(r.sample) ? r.sample : []).slice(0, 5);
    const numEl = h('strong', null, nf.format(count));
    fill(listSummary,
      h('p', { class: 's-count' }, numEl, count === 1 ? ' plate on your list' : ' plates on your list'),
      sample.length ? h('div', { class: 's-chips', 'aria-label': 'The first plates on your list', role: 'group' },
        sample.map(rec => plateChip({ display: rec.plate || '', size: 'sm' }))) : null,
      count === 0 ? h('p', { class: 's-hint' }, 'Reads are not checked against a list until you add one.') : null);
    const sig = JSON.stringify([count, sample.map(rec => rec.plate)]);
    if (sig === listShown) return;
    listShown = sig;
    const chips = [...listSummary.querySelectorAll('.s-chips .plate')];
    onSeen(plateList, () => {
      if (!numEl.isConnected) return;
      countUp(numEl, count, { from: was || 0, duration: was ? 600 : 900 });
      chips.forEach((chip, i) => flipIn(chip, { delay: 120 + i * 80, stagger: 30, ticks: false }));
    });
  }

  function confirmReplace(file) {
    const d = dialog({
      title: 'Replace your plate list?',
      body: h('p', null, listCount
        ? `The ${nf.format(listCount)} plates on your list now are replaced by the plates in ${file.name}. Sightings already saved keep their matches.`
        : `The plates in ${file.name} become your list.`),
      actions: [
        { label: 'Cancel' },
        {
          label: 'Replace list', kind: 'primary', icon: 'upload', failed: ['The plate list', 'upload'],
          fn: async () => {
            listResult.textContent = `Uploading ${file.name}…`;
            setError(listError, [], '');
            let r;
            try {
              r = await upload('/api/list', 'file', file);
            } catch (err) {
              // The dialog stays open and says why in its footer; the reason also stays by the
              // Replace button once the dialog is closed.
              if (alive) { listResult.textContent = ''; setError(listError, [], failed('The plate list', 'upload', err)); }
              throw err;
            }
            if (!alive) return undefined;
            renderList(r);
            listResult.textContent = `Replaced. ${nf.format(Number(r.count) || 0)} ${Number(r.count) === 1 ? 'plate' : 'plates'} on your list.`;
            return undefined;
          },
        },
      ],
      onClose: () => dialogs.delete(d),
    });
    dialogs.add(d);
  }

  const plateList = group('list', { tone: 'go', mark: 'plates' }, 'Plate list', 'The plates each read is checked against.',
    h('div', { class: 's-row' }, listSummary),
    h('div', { class: 's-row' },
      h('div', { class: 's-line' }, replaceBtn, fileInput),
      h('p', { class: 's-hint' }, 'A CSV with the columns id, plate, special_code.'),
      listResult, listError));

  // ---- vehicle lookup ----------------------------------------------------------------
  const lookupStatus = h('p', { class: 's-lookup' });
  const lookupError = h('p', { class: 's-error', hidden: true });
  const lookupHint = h('p', { class: 's-hint' });
  function renderLookup(v) {
    const name = (v && v.provider) || null; // the service's own name, such as Auto.dev
    // Why the service refused (a key or plan it would not accept), when it has this session.
    const refused = v && typeof v.error === 'string' && v.error.trim() ? v.error.trim() : null;
    fill(lookupStatus,
      h('span', { class: `dot ${name ? 'go' : refused ? 'stop' : 'fog'}` }),
      h('span', { class: 's-lookup-name' }, name || 'Off'),
      name ? h('span', { class: 'muted' }, 'Looks up make and model for plates in photos you scan on the Scan page. The results show there and are not saved to your history.') : null);
    lookupError.textContent = refused ? lookupFailed(refused) : '';
    lookupError.hidden = !refused;
    // The "how to turn it on" steps only make sense while it is off.
    lookupHint.textContent = name
      ? `If ${name} refuses the key or the plan, lookup turns off until platescan restarts.`
      : refused
        ? 'Lookup is off until platescan restarts. Check the key and the plan with the service, then restart platescan.'
        : 'To turn it on, put an Auto.dev key in apikey.txt, or a CarsXE key in carsxe_key.txt, in the platescan folder, then restart platescan. Online lookups need a paid plan with either service.';
  }
  const lookup = group('lookup', { tone: 'xenon', mark: 'search' }, 'Vehicle lookup', 'Make and model from an online service.',
    h('div', { class: 's-row' }, lookupStatus, lookupError, lookupHint));

  // ---- data export -------------------------------------------------------------------
  const exportsGroup = group('export', { tone: 'dusk', mark: 'download' }, 'Data export', 'Your history as files.',
    h('div', { class: 's-row' },
      h('div', { class: 's-line' },
        h('a', { class: 'btn', href: '/api/events.csv', download: 'platescan-events.csv' }, icon('download'), 'Download all history (CSV)')),
      h('p', { class: 's-hint' }, 'One row per sighting, with its plate, time, source and vehicle.')),
    h('div', { class: 's-row' },
      h('div', { class: 's-line' },
        h('a', { class: 'btn', href: '/api/export/corrections.zip', download: 'platescan-corrections.zip' }, icon('download'), 'Download corrections for training (ZIP)')),
      h('p', { class: 's-hint' }, 'The plate photos you corrected, each with the right text.')));

  // ---- about -------------------------------------------------------------------------
  const aboutBody = h('div', { class: 's-about' }, h('p', { class: 'muted' }, 'Loading…'));
  const about = group('about', { tone: 'fog', mark: 'settings' }, 'About', null, h('div', { class: 's-row' }, aboutBody));

  async function loadAbout() {
    try {
      const r = await get('/api/health', null, opts);
      if (!alive) return;
      const models = r && r.models ? r.models : {};
      const list = xs => (Array.isArray(xs) && xs.length
        ? h('ul', { class: 's-models' }, xs.map(m => h('li', null, m))) : 'None');
      aboutBody.replaceChildren(h('dl', { class: 's-about-list' },
        h('div', null, h('dt', null, 'Version'), h('dd', { class: 'tabular' }, (r && r.version) || 'Unknown')),
        h('div', null, h('dt', null, 'Photo scans'), h('dd', null, list(models.photo))),
        h('div', null, h('dt', null, 'Cameras and videos'), h('dd', null, list(models.frame)))));
    } catch (err) {
      if (alive) aboutBody.replaceChildren(h('p', { class: 's-error' }, failed('Version details', 'load', err)));
    }
  }

  // ---- load and live updates ---------------------------------------------------------
  const view = h('div', { class: 'v-settings' }, h('p', { class: 'muted' }, 'Loading settings…'));
  root.append(view);
  let built = false;

  function applyPayload(r, { sync = true } = {}) {
    if (!r || !r.settings) return;
    current = r.settings;
    if (r.regions && !regionInputs.length) renderRegions(r.regions);
    if (sync) for (const fn of syncers) fn(current);
    renderUsage(r.storage);
    renderLookup(r.vehicle_lookup);
  }

  async function loadSettings() {
    try {
      const r = await get('/api/settings', null, opts);
      if (!alive) return;
      if (!built) {
        built = true;
        const groups = [recognition, visits, storage, notifications, phone, plateList, lookup, exportsGroup, about];
        view.replaceChildren(...groups);
        applyPayload(r);
        watchGroups(groups);
        return;
      }
      applyPayload(r);
    } catch (err) {
      if (!alive || built) return;
      view.replaceChildren(emptyState({
        icon: 'settings', title: 'Settings did not load',
        body: sentence(errMessage(err)),
        action: { label: 'Try again', kind: 'primary', fn: loadSettings },
      }));
    }
  }

  async function loadList() {
    try {
      const r = await get('/api/list', null, opts);
      if (alive) renderList(r);
    } catch (err) {
      if (alive) listSummary.replaceChildren(h('p', { class: 's-error' }, failed('The plate list', 'load', err)));
    }
  }

  loadSettings();
  loadList();
  loadAbout();
  loadLan();

  const refresh = debounce(loadSettings, 250);
  // New sightings grow the database. A coalesce, not a debounce: a camera sends sightings
  // steadily, and a debounce that restarts on each one would never fire.
  const refreshUsage = coalesce(loadSettings, 3000);
  offs.push(
    bus.on('settings', () => refresh()),
    bus.on('data.cleared', () => refresh()),
    bus.on('event.new', () => refreshUsage()),
    bus.on('list', () => loadList()),
    // back online: platescan may have been restarted, perhaps open to the network now
    bus.on('connection', s => { if (s && s.online) { refresh(); loadList(); loadLan(); } }),
  );

  return () => {
    alive = false;
    life.abort();
    offs.forEach(off => off());
    refresh.cancel();
    refreshUsage.cancel();
    saveConf.cancel();
    if (groupWatch) groupWatch.disconnect();
    if (phoneMotion) phoneMotion.stop();
    eventsPill.destroy();
    timers.forEach(clearTimeout);
    timers.clear();
    dialogs.forEach(d => d.close());
    dialogs.clear();
  };
}

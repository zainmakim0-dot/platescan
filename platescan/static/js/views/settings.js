// Settings: recognition, camera visits, storage, notifications, the plate list, vehicle
// lookup, exports and version. Every control saves itself with PATCH /api/settings and says
// "Saved" (or the server's reason it was not) right next to it.
//
// Laid out like macOS System Settings: each group has a small icon tile, a title and a line
// of direction, then inset grouped boxes of rows (the label on the left, the control on the
// right) with footers under them. On a wide screen an index of the groups stays beside them.
// Groups fade in as they come into view; what is in them answers then: the usage and list
// counts roll and the list's first plates fade in. A save says "Saved" beside its label.
import { get, send, upload } from '../api.js';
import { bus, notifyHere, setNotifyHere, setTitle } from '../app.js';
import { isAdmin } from '../session.js';
import { accessGroup, auditGroup, usersGroup } from './settings-accounts.js';
import { complianceGroup, complianceNote } from './settings-compliance.js';
import { EASE, countUp, flipIn, reducedMotion, reveal, segPill, sequence } from '../motion.js';
import {
  coalesce, copyText, debounce, dialog, emptyState, errMessage, exportWithReason, failed, fmtBytes, h, icon, lookupFailed, pairs, pct, plateChip,
  roleNote, sentence, svg, toast, uid,
} from '../ui.js';

const SAVED_MS = 2500;
const LAN_COMMAND = 'uv run platescan-web --host 0.0.0.0 --https';

const nf = new Intl.NumberFormat();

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

// Two icons ui.js has no icon for, drawn the same way (24 px grid, 1.75 px stroke).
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

export function mount(root) {
  setTitle('Settings');
  // Only an administrator changes settings: everyone else sees them, with every control off
  // and the parts that only act (delete, test, replace, export) left out.
  const admin = isAdmin();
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
  // A group fades in the first time it comes into view (the ones on screen at once, one
  // after another). Then what is in it plays its own entrance (onSeen): counts roll, plates
  // fade in. Nothing is hidden before that: a group below the fold is fully drawn and only
  // animates as it arrives.
  const seenGroups = new WeakSet();
  const seenHooks = new Map(); // group -> [fn] waiting for it to come into view
  let groupWatch = null; // IntersectionObserver for the groups below the fold

  function onSeen(groupEl, fn) {
    if (seenGroups.has(groupEl)) { fn(); return; }
    if (!seenHooks.has(groupEl)) seenHooks.set(groupEl, []);
    seenHooks.get(groupEl).push(fn);
  }

  /** A group comes into view: it rises in, or, when it arrived already mostly on screen (a
   *  jump, find in page, Page Down), only fades in briefly. */
  function markSeen(groupEl, delay = 0, { jump = false } = {}) {
    if (seenGroups.has(groupEl)) return;
    seenGroups.add(groupEl);
    const parts = [...groupEl.children];
    if (jump) {
      for (const el of parts) el.dataset.reveal = 'fade';
      reveal(parts, null, { stagger: 0, duration: 180 });
      for (const el of parts) delete el.dataset.reveal;
    } else {
      reveal(parts, null, { delay });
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
      if (g.getBoundingClientRect().top < window.innerHeight) markSeen(g, Math.min(k++, 4) * 60);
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

  /** A status slot that says "Saved" for a moment after a save lands: it fades in, and
   *  fades away. */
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
        el.animate([{ opacity: 0, transform: 'scale(.96)' }, { opacity: 1, transform: 'none' }],
          { duration: 200, easing: EASE.out });
      }
      el.timer = later(() => {
        if (still()) { el.replaceChildren(); return; }
        el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 300, easing: EASE.out, fill: 'forwards' })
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

  /** The left side of a row: its label (with the "Saved" slot beside it) and an optional
   *  hint under it, as in System Settings. `label` is a node or text. */
  function rowText(label, saved, hintEl) {
    return h('div', { class: 's-text' }, h('div', { class: 's-label-line' }, label, saved), hintEl);
  }

  /** A switch row: the label and hint on the left, the switch on the right. */
  function switchRow({ key, label, hint, before, after }) {
    const id = uid('s-sw');
    const input = h('input', { type: 'checkbox', role: 'switch', name: key, id });
    const saved = savedSlot();
    const error = errorLine();
    const hintEl = hint ? h('p', { class: 's-hint', id: uid('s-hint') }, hint) : null;
    describe(input, hintEl && hintEl.id, error.id);
    guard(input);
    input.addEventListener('change', async () => {
      const want = input.checked;
      const release = hold([input]);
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
        rowText(h('label', { class: 's-label', for: id }, label), saved, hintEl),
        h('div', { class: 's-ctl' }, h('span', { class: 'switch' }, input)),
        error),
    };
  }

  /** A number row: "Keep history for" on the left, [30] days on the right. */
  function numberRow({ key, label, unit, hint, width = 5, min, max, toServer, fromServer, check }) {
    const id = uid('s-num');
    const input = h('input', {
      id, type: 'number', inputmode: 'decimal', name: key, min, max, step: 'any', class: 's-num', style: { '--w': `${width}ch` },
    });
    const saved = savedSlot();
    const error = errorLine();
    const hintEl = hint ? h('p', { class: 's-hint', id: uid('s-hint') }, hint) : null;
    const unitEl = h('span', { class: 's-unit', id: uid('s-unit') }, unit);
    describe(input, unitEl.id, hintEl && hintEl.id, error.id);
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
        rowText(h('label', { class: 's-label', for: id }, label), saved, hintEl),
        h('div', { class: 's-ctl' }, input, unitEl),
        error),
    };
  }

  /** A box of rows, as in System Settings: an optional title above it, the rows on an inset
   *  grouped card, and an optional footer under it. */
  function box(rows, { title = null, titleId = null, aside = null, foot = null, className = null, attrs = {} } = {}) {
    return h('div', { class: 's-box' },
      title ? h('div', { class: 's-box-title' }, h('h3', { id: titleId }, title), aside) : null,
      h('div', { class: ['s-panel', className], ...attrs }, rows),
      foot ? h('p', { class: 's-foot' }, foot) : null);
  }

  /** A group: its icon tile, name and a line of direction, then its boxes. */
  const GROUPS = []; // [{id, title, mark}] for the index
  function group(id, mark, title, lede, ...boxes) {
    const titleId = `s-${id}-title`;
    GROUPS.push({ id, title, mark });
    return h('section', { class: 's-group', id: `s-${id}`, 'aria-labelledby': titleId },
      h('header', { class: 's-intro' },
        h('span', { class: 's-tile', 'aria-hidden': 'true' }, sign(mark)),
        h('div', { class: 's-intro-text' },
          h('h2', { id: titleId, tabindex: -1 }, title), lede ? h('p', { class: 's-lede' }, lede) : null)),
      boxes);
  }

  // ---- recognition -------------------------------------------------------------------
  const regionsSaved = savedSlot();
  const regionsError = errorLine();
  const regionsHint = h('p', { class: 's-foot', id: uid('s-hint') }, 'Plates are formatted and repaired using these regions’ shapes.');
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
      input.disabled = !admin;
      const chip = plateChip({ display: r.example, size: 'sm', title: `A ${r.name} plate` });
      input.addEventListener('change', onRegionChange);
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

  const confInput = h('input', {
    type: 'range', min: 0.3, max: 0.9, step: 0.05, name: 'min_confidence', class: 's-range', 'aria-label': 'Minimum confidence',
  });
  const confOut = h('output', { class: 's-range-value' });
  const confSaved = savedSlot();
  const confError = errorLine();
  const confHint = h('p', { class: 's-foot', id: uid('s-hint') },
    'For photo scans only: a read less sure than this is dropped. Lower keeps more plates; higher keeps fewer mistakes. '
    + 'Cameras, Live and videos confirm a plate over several frames instead.');
  const confId = uid('s-conf');
  confInput.id = confId;
  describe(confInput, confHint.id, confError.id);
  const showConf = () => {
    confOut.textContent = pct(confInput.value);
    confInput.setAttribute('aria-valuetext', pct(confInput.value));
    // how far along the track the thumb is, for the accent fill up to it (settings.css)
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

  const recognition = group('recognition', 'scan', 'Recognition', 'How plates are read and written.',
    box([regionsList], {
      title: 'Home regions', titleId: regionsTitleId, aside: regionsSaved,
      attrs: { role: 'group', 'aria-labelledby': regionsTitleId },
    }),
    regionsError,
    regionsHint,
    box([
      h('div', { class: 's-row s-conf' },
        rowText(h('label', { for: confId, class: 's-label' }, 'Minimum confidence'), confSaved, null),
        h('div', { class: 's-ctl s-range-ctl' },
          h('div', { class: 's-range-col' }, confInput,
            h('div', { class: 's-range-scale', 'aria-hidden': 'true' }, h('span', null, '30%'), h('span', null, '90%'))),
          confOut),
        confError),
    ]),
    confHint,
    box([attrs.el]));

  // ---- camera visits -----------------------------------------------------------------
  const minutes = s => { const m = s / 60; return String(Math.round(m * 100) / 100); };
  const gap = numberRow({
    key: 'revisit_gap_s', label: 'Count a return as the same visit within', unit: 'minutes',
    hint: 'A car that leaves and comes back sooner than this stays one visit.',
    min: 1, max: 1440, width: 5,
    check: v => (v < 1 || v > 1440 ? 'Enter between 1 and 1440 minutes.' : null),
    toServer: v => Math.round(v * 60), fromServer: minutes,
  });
  const visits = group('visits', 'camera', 'Camera visits', 'When a returning car starts a new visit.', box([gap.el]));

  // ---- compliance (administrators; a short note for everyone else) --------------------
  const compliance = admin
    ? complianceGroup({ group, box, errorLine, savedSlot, setError, save, switchRow, syncers, dialogs, alive: () => alive })
    : { ...complianceNote({ group, box }), retentionGuide: null };

  // ---- storage -----------------------------------------------------------------------
  const photos = switchRow({
    key: 'save_images', label: 'Save photos with each read',
    hint: 'The plate crop and the whole frame, so you can check a read later.',
  });
  const retention = numberRow({
    key: 'retention_days', label: 'Keep history for', unit: 'days',
    hint: '0 keeps everything. Older sightings and their photos are deleted every hour, and when platescan starts.',
    min: 0, max: 3650, width: 6,
    check: v => (!Number.isInteger(v) || v < 0 || v > 3650 ? 'Enter a whole number of days, from 0 to 3650.' : null),
    toServer: v => v, fromServer: v => String(v),
  });
  // The jurisdiction's longest period, right under the control it limits.
  if (compliance.retentionGuide) retention.el.append(compliance.retentionGuide);
  const auditKeep = numberRow({
    key: 'audit_retention_days', label: 'Keep the audit log for', unit: 'days',
    hint: 'Who signed in, and what they searched, opened, changed and exported. From 365 days to 10 years.',
    min: 365, max: 3650, width: 6,
    check: v => (!Number.isInteger(v) || v < 365 || v > 3650 ? 'Enter a whole number of days, from 365 to 3650.' : null),
    toServer: v => v, fromServer: v => String(v),
  });
  const storageCap = numberRow({
    key: 'max_storage_gb', label: 'Keep at most', unit: 'GB',
    hint: 'Photos and history together, sightings on legal hold included. Past it, the oldest sightings are deleted first, but never ones on legal hold. 0 means no limit.',
    min: 0, max: 10000, width: 6,
    check: v => (v < 0 || v > 10000 ? 'Enter a number of GB, from 0 (no limit) to 10000.' : null),
    toServer: v => v, fromServer: v => String(v),
  });
  const usage = h('div', { class: 's-usage' }, h('p', { class: 'muted' }, 'Measuring…'));
  // The disk platescan writes to is nearly full: said at the top of Storage (and on the Overview).
  const lowDisk = h('div', { class: 's-low-disk', role: 'status', hidden: true });
  function renderLowDisk(st) {
    lowDisk.hidden = !(st && st.low_disk);
    if (lowDisk.hidden) { lowDisk.replaceChildren(); return; }
    const free = Number(st.free_bytes);
    lowDisk.replaceChildren(icon('warn'), h('div', null,
      h('p', { class: 's-low-title' }, Number.isFinite(free) ? `The disk is almost full: ${fmtBytes(free)} free.` : 'The disk is almost full.'),
      h('p', { class: 's-hint' }, 'New sightings are saved without photos until there is room. Free space on this Mac, or lower “Keep history for” or “Keep at most”.')));
  }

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

  const deleteBtn = h('button', { type: 'button', class: 'btn danger' }, 'Delete all history…');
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
        h('p', null, 'Every sighting, photo and alert is deleted for good, except sightings on legal hold. Your watchlist, plate list, cameras and settings stay.'),
        h('div', { class: 'field' }, h('label', { for: inputId }, 'Type DELETE to confirm'), input),
      ],
      actions: [
        { label: 'Cancel' },
        {
          label: 'Delete all history', kind: 'danger', icon: 'trash', failed: ['Deleting the history', 'work'],
          fn: async () => {
            if (input.value.trim() !== 'DELETE') { input.focus(); return false; }
            const r = await send('DELETE', '/api/data');
            if (!alive) return undefined;
            const kept = Number(r && r.held_kept) || 0;
            toast(kept ? `Deleted all history except ${kept === 1 ? '1 sighting' : `${nf.format(kept)} sightings`} on legal hold.`
              : 'Deleted all history.', { kind: 'ok' });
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

  const storage = group('storage', 'storage', 'Storage', 'What is kept, and for how long.',
    lowDisk,
    box([photos.el, retention.el, storageCap.el, auditKeep.el]),
    box([usage], { title: 'Usage' }),
    admin ? box([h('div', { class: 's-row' },
      rowText(h('span', { class: 's-label' }, 'Delete all history'), null,
        h('p', { class: 's-hint' }, 'Every sighting, photo and alert, except sightings on legal hold. Your watchlist, plate list and settings stay.')),
      h('div', { class: 's-ctl' }, deleteBtn))]) : null);

  // ---- notifications -----------------------------------------------------------------
  const sound = switchRow({ key: 'notify_sound', label: 'Sound', hint: 'A chime in this browser when an alert arrives.' });
  const mac = switchRow({
    key: 'notify_macos', label: 'Mac notifications',
    hint: 'Alerts show in Notification Centre on the Mac running platescan.',
  });
  const canNotify = 'Notification' in window;
  const BLOCKED = 'This browser blocks notifications from platescan. Allow them for this site in the browser’s settings, then turn this on again.';
  // The server setting only allows browser notifications; each browser then turns them on for
  // itself (below), whoever is signed in, since the permission belongs to the browser.
  const browser = switchRow({
    key: 'notify_browser', label: 'Allow browser notifications',
    hint: 'Lets anyone signed in turn on system notifications in their own browser.',
    after: () => syncHere(current),
  });

  const hereId = uid('s-sw');
  // data-local: kept in this browser, so a viewer may change it too (see the !admin lock below).
  const hereInput = h('input', { type: 'checkbox', role: 'switch', name: 'notify_here', id: hereId, 'data-local': '' });
  const hereHint = h('p', { class: 's-hint', id: uid('s-hint') });
  const hereError = errorLine();
  describe(hereInput, hereHint.id, hereError.id);
  const here = {
    input: hereInput,
    el: h('div', { class: 's-row is-switch' },
      rowText(h('label', { class: 's-label', for: hereId }, 'Notifications in this browser'), null, hereHint),
      h('div', { class: 's-ctl' }, h('span', { class: 'switch' }, hereInput)),
      hereError),
  };
  function syncHere(s) {
    const allowed = !!(s && s.notify_browser);
    hereInput.disabled = !canNotify || !allowed;
    hereInput.checked = canNotify && allowed && notifyHere() && Notification.permission === 'granted';
    hereHint.textContent = !canNotify ? 'This browser cannot show notifications.'
      : !allowed ? (admin ? 'Turn on “Allow browser notifications” first.' : 'An administrator has not allowed browser notifications.')
        : 'A system notification from this browser when an alert arrives, even in another tab. Only this browser on this device.';
    // On here, but the browser said no since: say why nothing will show.
    setError(hereError, [], canNotify && allowed && notifyHere() && Notification.permission === 'denied' ? BLOCKED : '');
  }
  hereInput.addEventListener('change', async () => {
    const want = hereInput.checked;
    if (!want) { setNotifyHere(false); setError(hereError, [], ''); return; }
    let perm = Notification.permission;
    if (perm === 'default') {
      try { perm = await Notification.requestPermission(); } catch { perm = 'denied'; }
    }
    if (!alive) return;
    if (perm !== 'granted') { hereInput.checked = false; setError(hereError, [], BLOCKED); return; }
    if (!setNotifyHere(true)) {
      hereInput.checked = false;
      setError(hereError, [], 'This browser does not let platescan keep the choice. Allow site data for platescan, then try again.');
      return;
    }
    setError(hereError, [], '');
  });
  syncers.push(syncHere);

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
  // The server shows a saved address shortened (https://host/…): sent back unchanged, it keeps
  // the stored one, so only an edit is saved.
  syncers.push(s => {
    if (!editing(hookInput)) hookInput.value = hookCommitted = s.webhook_url || '';
    hookHint.textContent = s.webhook_set
      ? 'platescan posts each alert here as JSON. The saved address is shortened here; type a new one to replace it, or empty the field to turn the webhook off.'
      : 'platescan posts each alert here as JSON. Leave it empty to turn the webhook off.';
  });

  // How webhook deliveries are going: retried in the background, so failures show here.
  const hookStatus = h('div', { class: 's-hook-status', role: 'status' });
  const deliveryRow = h('div', { class: 's-row is-stack', hidden: true }, rowText(h('span', { class: 's-label' }, 'Delivery'), null, null), hookStatus);
  function renderHookStatus(ws) {
    deliveryRow.hidden = !ws || !current || !current.webhook_set;
    if (deliveryRow.hidden) { hookStatus.replaceChildren(); return; }
    const pending = Number(ws.pending) || 0;
    const dead = Number(ws.dead) || 0;
    const dropped = Number(ws.dropped) || 0;
    const lines = [];
    if (!pending && !dead && !dropped && !ws.last_error) lines.push(resultLine(true, 'Deliveries', 'Everything sent has been delivered.'));
    if (pending) lines.push(resultLine(null, 'Waiting', `${nf.format(pending)} ${pending === 1 ? 'message is' : 'messages are'} waiting to be delivered, and will be retried.`));
    if (dead) lines.push(resultLine(false, 'Gave up', `${nf.format(dead)} ${dead === 1 ? 'message' : 'messages'} could not be delivered after every retry.`));
    if (dropped) lines.push(resultLine(false, 'Dropped', `${nf.format(dropped)} ${dropped === 1 ? 'message was' : 'messages were'} dropped because too many were waiting.`));
    if (ws.last_error) lines.push(resultLine(false, 'Last problem', sentence(ws.last_error)));
    hookStatus.replaceChildren(...lines);
  }
  const heartbeat = numberRow({
    key: 'heartbeat_minutes', label: 'Heartbeat every', unit: 'minutes',
    hint: 'Posts “still running” to the webhook this often, so a missing heartbeat tells you platescan or this Mac is down. 0 turns it off.',
    min: 0, max: 1440, width: 5,
    check: v => (!Number.isInteger(v) || v < 0 || v > 1440 ? 'Enter a whole number of minutes, from 0 (off) to 1440.' : null),
    toServer: v => v, fromServer: v => String(v),
  });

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

  const testBtn = h('button', { type: 'button', class: 'btn' }, 'Send test alert');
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

  const notifications = group('notifications', 'bell', 'Notifications', 'How alerts reach you.',
    box([sound.el, mac.el, browser.el, here.el]),
    !admin ? null : box([
      h('div', { class: 's-row is-stack' },
        rowText(h('label', { for: hookId, class: 's-label' }, 'Webhook address'), hookSaved, hookHint),
        hookInput, hookError),
      h('div', { class: 's-row', role: 'radiogroup', 'aria-labelledby': eventsTitleId },
        rowText(h('span', { class: 's-label', id: eventsTitleId }, 'Send to webhook'), eventsSaved, null),
        h('div', { class: 's-ctl' }, eventsSegs),
        eventsError),
      heartbeat.el,
      deliveryRow,
    ], { title: 'Webhook' }),
    !admin ? null : box([h('div', { class: 's-row' },
      rowText(h('span', { class: 's-label' }, 'Test alert'), null,
        h('p', { class: 's-hint' }, 'Sends a sample alert through every channel that is on.')),
      h('div', { class: 's-ctl' }, testBtn),
      testResult)]));

  // ---- use on your phone -------------------------------------------------------------
  const phone = group('phone', 'phone', 'Use on your phone', 'Read plates and get alerts on a phone on the same network.',
    box([h('div', { class: 's-row' }, h('p', { class: 'muted' }, 'Checking how platescan was started…'))]));
  const phonePanel = phone.querySelector('.s-panel');
  let lanSig = '';
  let phoneGen = 0; // bumped on each redraw, so a late entrance never plays on a newer panel

  /** The phone panel's entrance, once it is on screen: the QR code fades in, then stays
   *  still (clear to scan). */
  function phoneEntrance() {
    const mine = ++phoneGen;
    const qr = phonePanel.querySelector('.s-qr');
    if (!qr) return;
    onSeen(phone, () => {
      if (mine !== phoneGen || reducedMotion()) return;
      if (qr.isConnected && typeof qr.animate === 'function') {
        qr.animate([{ opacity: 0, transform: 'scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 300, easing: EASE.out });
      }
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

  const PRIVACY = 'Anyone on your network can reach the sign-in page, but only people with an account get past it, '
    + 'and everything they look at is recorded in the audit log.';

  /** Loopback only: how to open it to the network. */
  function phoneOff() {
    return [
      h('div', { class: 's-row is-block' },
        h('p', null, 'platescan only accepts connections from this Mac. To use a phone, restart it with:'),
        command(LAN_COMMAND, 'the command')),
      h('div', { class: 's-row is-block' }, h('p', { class: 's-hint' }, PRIVACY)),
    ];
  }

  /** Open to the network: the QR code, the addresses, and how to sign in, in the order a
   *  phone needs them. */
  function phoneOn(r) {
    const urls = Array.isArray(r.urls) ? r.urls.filter(u => typeof u === 'string' && /^https?:\/\//.test(u)) : [];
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
      h('h3', null, 'Sign in with your own account'),
      h('p', null, 'Each person signs in on the phone with their own username and password, and says why they are looking. ',
        isAdmin() ? 'Add an account for everyone who needs one under Users.' : 'An administrator adds accounts.')));
    const rows = [
      h('div', { class: ['s-row', 's-phone', qr ? null : 'no-qr'] },
        qr ? h('div', { class: 's-qr' }, qr) : null,
        h('ol', { class: 's-steps' }, steps)),
    ];
    if (!r.https) {
      rows.push(h('div', { class: 's-row is-block' }, h('p', { class: 's-hint' },
        'This address is not encrypted, so a phone’s browser will not let Live use its camera. To use it, restart with ',
        h('code', null, '--https'), ' as well.')));
    }
    rows.push(h('div', { class: 's-row is-block' }, h('p', { class: 's-hint' }, PRIVACY)));
    return rows;
  }

  async function loadLan() {
    let r;
    try {
      r = await get('/api/lan', null, opts);
    } catch (err) {
      if (!alive) return;
      lanSig = '';
      phoneGen += 1;
      fill(phonePanel, h('div', { class: 's-row' },
        h('p', { class: 's-error' }, failed('How to reach platescan from a phone', 'load', err))));
      return;
    }
    if (!alive || !r) return;
    const sig = JSON.stringify([r.lan, r.https, r.urls, r.qr_svg]);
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
  const replaceBtn = h('button', { type: 'button', class: 'btn' }, 'Replace list…');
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
      h('p', { class: 's-count' }, h('span', { class: 's-label' }, count === 1 ? 'Plate on your list' : 'Plates on your list'), ' ', numEl),
      sample.length ? h('div', { class: 's-chips', 'aria-label': 'The first plates on your list', role: 'group' },
        sample.map(rec => plateChip({ display: rec.plate || '', size: 'sm' }))) : null,
      count === 0 ? h('p', { class: 's-hint s-list-empty' }, 'Reads are not checked against a list until you add one.') : null);
    const sig = JSON.stringify([count, sample.map(rec => rec.plate)]);
    if (sig === listShown) return;
    listShown = sig;
    const chips = [...listSummary.querySelectorAll('.s-chips .plate')];
    onSeen(plateList, () => {
      if (!numEl.isConnected) return;
      countUp(numEl, count, { from: was || 0, duration: was ? 600 : 900 });
      const seq = sequence();
      chips.forEach((chip, i) => flipIn(chip, { delay: 120 + i * 80, stagger: 30, ticks: false, seq }));
      seq.play();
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

  const plateList = group('list', 'plates', 'Plate list', 'The plates each read is checked against.',
    box([
      h('div', { class: 's-row is-block' }, listSummary),
      !admin ? null : h('div', { class: 's-row' },
        rowText(h('span', { class: 's-label' }, 'Replace the list'), null,
          h('p', { class: 's-hint' }, 'A CSV with the columns id, plate, special_code.')),
        h('div', { class: 's-ctl' }, replaceBtn, fileInput),
        listResult, listError),
    ]));

  // ---- vehicle lookup ----------------------------------------------------------------
  const lookupStatus = h('span', { class: 's-lookup' });
  const lookupError = h('p', { class: 's-error s-foot-error', hidden: true });
  const lookupHint = h('p', { class: 's-foot' });
  function renderLookup(v) {
    const name = (v && v.provider) || null; // the service's own name, such as Auto.dev
    // Why the service refused (a key or plan it would not accept), when it has this session.
    const refused = v && typeof v.error === 'string' && v.error.trim() ? v.error.trim() : null;
    fill(lookupStatus,
      h('span', { class: `dot ${name ? 'green' : refused ? 'red' : 'neutral'}`, 'aria-hidden': 'true' }),
      h('span', { class: 's-lookup-name' }, name || 'Off'));
    lookupError.textContent = refused ? lookupFailed(refused) : '';
    lookupError.hidden = !refused;
    // The "how to turn it on" steps only make sense while it is off.
    lookupHint.textContent = name
      ? 'Looks up make and model for plates in photos you scan on the Scan page. The results show there and are not '
        + `saved to your history. If ${name} refuses the key or the plan, lookup turns off until platescan restarts.`
      : refused
        ? 'Lookup is off until platescan restarts. Check the key and the plan with the service, then restart platescan.'
        : 'To turn it on, put an Auto.dev key in apikey.txt, or a CarsXE key in carsxe_key.txt, in the platescan folder, then restart platescan. Online lookups need a paid plan with either service.';
  }
  const lookup = group('lookup', 'search', 'Vehicle lookup', 'Make and model from an online service.',
    box([h('div', { class: 's-row' },
      rowText(h('span', { class: 's-label' }, 'Service'), null, null),
      h('div', { class: 's-ctl' }, lookupStatus))]),
    lookupError, lookupHint);

  // ---- data export -------------------------------------------------------------------
  // Each download asks why first; the audit log keeps the reason.
  const exportRow = (label, hint, href, file, text, aria, what) => h('div', { class: 's-row' },
    rowText(h('span', { class: 's-label' }, label), null, h('p', { class: 's-hint' }, hint)),
    h('div', { class: 's-ctl' }, h('button', {
      type: 'button', class: 'btn', 'aria-label': aria, onClick: () => exportWithReason({ href, file, what }),
    }, text)));
  const exportsGroup = group('export', 'download', 'Data export', 'Your history as files. Each download asks why, for the audit log.',
    box([
      exportRow('All history', 'One row per sighting, with its plate, time, source and vehicle.',
        '/api/events.csv', 'platescan-events.csv', 'Download CSV', 'Download CSV of all history', 'all history as CSV'),
      exportRow('Corrections for training', 'The plate photos you corrected, each with the right text.',
        '/api/export/corrections.zip', 'platescan-corrections.zip', 'Download ZIP', 'Download ZIP of corrections for training',
        'corrections as a ZIP'),
    ]));

  // ---- users and sign-in (administrators) ---------------------------------------------
  const kit = {
    group, box, errorLine, savedSlot, setError, save, switchRow, syncers, dialogs, alive: () => alive,
  };
  const users = usersGroup(kit);
  const access = accessGroup(kit);
  const auditLink = auditGroup(kit);

  // ---- about -------------------------------------------------------------------------
  const aboutBody = h('div', { class: 's-about' }, h('div', { class: 's-row' }, h('p', { class: 'muted' }, 'Loading…')));
  const about = group('about', 'settings', 'About', null, box([aboutBody]));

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
      if (alive) aboutBody.replaceChildren(h('div', { class: 's-row' }, h('p', { class: 's-error' }, failed('Version details', 'load', err))));
    }
  }

  // ---- the index (wide screens): the groups, as System Settings' sidebar ---------------
  let indexWatch = null;
  const indexLinks = new Map(); // group id -> link

  function indexNav() {
    const list = h('ul', null, GROUPS.map(g => {
      const link = h('a', { href: `#s-${g.id}`, class: 's-index-link' },
        h('span', { class: 's-tile sm', 'aria-hidden': 'true' }, sign(g.mark)), g.title);
      // The router owns the address; a jump scrolls and moves focus to the group's title.
      link.addEventListener('click', e => {
        e.preventDefault();
        const target = document.getElementById(`s-${g.id}`);
        if (!target) return;
        target.scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'start' });
        target.querySelector('h2')?.focus({ preventScroll: true });
        markCurrent(g.id);
      });
      indexLinks.set(g.id, link);
      return h('li', null, link);
    }));
    return h('nav', { class: 's-index', 'aria-label': 'Settings groups' }, list);
  }

  function markCurrent(id) {
    for (const [gid, link] of indexLinks) {
      if (gid === id) link.setAttribute('aria-current', 'true');
      else link.removeAttribute('aria-current');
    }
  }

  /** The index marks the group at the top of the window. */
  function watchIndex(groups) {
    markCurrent(GROUPS[0].id);
    if (typeof IntersectionObserver !== 'function') return;
    const visible = new Set();
    indexWatch = new IntersectionObserver(entries => {
      for (const e of entries) {
        if (e.isIntersecting) visible.add(e.target);
        else visible.delete(e.target);
      }
      const top = groups.find(g => visible.has(g));
      if (top) markCurrent(top.id.slice(2));
    }, { rootMargin: '-12% 0px -60% 0px' });
    groups.forEach(g => indexWatch.observe(g));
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
    renderLowDisk(r.storage);
    renderHookStatus(r.webhook_status);
    renderLookup(r.vehicle_lookup);
  }

  async function loadSettings() {
    try {
      const r = await get('/api/settings', null, opts);
      if (!alive) return;
      if (!built) {
        built = true;
        const groups = admin
          ? [recognition, visits, compliance.el, storage, notifications, phone, users.el, access.el, auditLink.el, plateList, lookup, exportsGroup, about]
          : [recognition, visits, storage, notifications, phone, plateList, lookup, compliance.el, about];
        // The index lists the groups shown, in their order.
        GROUPS.splice(0, GROUPS.length, ...groups.map(g => GROUPS.find(x => `s-${x.id}` === g.id)));
        view.replaceChildren(h('div', { class: 's-layout' }, indexNav(), h('div', { class: 's-main' },
          admin ? null : h('div', { class: 's-role' }, roleNote('Only an administrator can change settings. You can see how platescan is set up.')),
          groups)));
        watchIndex(groups);
        applyPayload(r);
        if (!admin) {
          for (const c of view.querySelectorAll('.s-main :is(input, select, textarea):not([data-local])')) c.disabled = true;
        } else {
          users.load();
        }
        watchGroups(groups);
        // A link to one group (/settings#s-compliance, from the Overview) lands on it.
        const target = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
        if (target && target.classList.contains('s-group')) {
          later(() => { target.scrollIntoView({ block: 'start' }); target.querySelector('h2')?.focus({ preventScroll: true }); }, 0);
        }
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
    if (compliance.cancel) compliance.cancel();
    if (groupWatch) groupWatch.disconnect();
    if (indexWatch) indexWatch.disconnect();
    phoneGen += 1;
    eventsPill.destroy();
    timers.forEach(clearTimeout);
    timers.clear();
    dialogs.forEach(d => d.close());
    dialogs.clear();
  };
}

// DOM helpers, the icon set, the plate chip, formatters and small UI parts, plus the words
// every view shares (sources, directions, alert reasons, list and vehicle wording) and the
// one watch dialog. Every node is built with createElement and text nodes: server and user
// text is never parsed as markup.

// api.js imports toast() from here, so the two modules import each other. That is safe:
// neither calls the other while it is being loaded, only later, from inside functions.
import { get, send } from './api.js';
import { reducedMotion } from './motion.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
// Set as DOM properties (after children, so a <select> already has its options).
const PROPS = new Set(['value', 'checked', 'selected', 'disabled', 'indeterminate', 'multiple', 'muted',
  'defaultValue', 'defaultChecked', 'srcObject', 'playsInline', 'autoplay']);

function isChildish(x) {
  return x == null || typeof x !== 'object' || Array.isArray(x) || x instanceof Node;
}

function appendKids(el, kids) {
  for (const c of kids) {
    if (c == null || c === false || c === true) continue;
    if (Array.isArray(c)) appendKids(el, c);
    else el.append(c instanceof Node ? c : String(c));
  }
}

function build(ns, tag, attrs, kids) {
  const el = ns ? document.createElementNS(ns, tag) : document.createElement(tag);
  const props = [];
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null) continue;
    if (/^on/i.test(k)) {
      // Listeners only: a string here would become an inline handler, so it is dropped.
      if (typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (k === 'style' && typeof v === 'object') {
      for (const [p, val] of Object.entries(v)) {
        if (val === undefined || val === null) continue;
        if (p.includes('-')) el.style.setProperty(p, String(val));
        else el.style[p] = val;
      }
    } else if (k === 'class' || k === 'className') {
      const cls = Array.isArray(v) ? v.filter(Boolean).join(' ') : String(v);
      if (cls) el.setAttribute('class', cls);
    } else if (!ns && PROPS.has(k)) {
      props.push([k, v]);
    } else if (k.startsWith('aria-') && typeof v === 'boolean') {
      el.setAttribute(k, String(v));
    } else if (v === false) {
      continue;
    } else {
      el.setAttribute(k, v === true ? '' : String(v));
    }
  }
  appendKids(el, kids);
  for (const [k, v] of props) el[k] = v;
  return el;
}

/** h('a', {href, class, onClick, style: {...}, 'aria-label': ...}, ...children) -> HTMLElement.
 *  Strings become text nodes, arrays are flattened, null/false are skipped. attrs may be omitted. */
export function h(tag, attrs, ...children) {
  if (isChildish(attrs)) return build(null, tag, null, [attrs, ...children]);
  return build(null, tag, attrs, children);
}

/** el.replaceChildren(...kids), but like h(): arrays are flattened and null/false skipped.
 *  The native call would print "null" or join an array into text. Returns el. */
export function fill(el, ...kids) {
  el.replaceChildren();
  appendKids(el, kids);
  return el;
}

/** el.append(...kids) with h()'s rules for arrays and null/false. Returns el. */
export function add(el, ...kids) {
  appendKids(el, kids);
  return el;
}

/** The SVG twin of h(), for charts and overlays: svg('rect', {x, y, width, height}). */
export function svg(tag, attrs, ...children) {
  if (isChildish(attrs)) return build(SVG_NS, tag, null, [attrs, ...children]);
  return build(SVG_NS, tag, attrs, children);
}

// 24 px grid, 1.75 px stroke, currentColor. Each icon is a list of [tag, attrs].
const ICONS = {
  overview: [['rect', { x: 3.5, y: 3.5, width: 7, height: 9, rx: 1.5 }], ['rect', { x: 13.5, y: 3.5, width: 7, height: 5, rx: 1.5 }],
    ['rect', { x: 13.5, y: 11.5, width: 7, height: 9, rx: 1.5 }], ['rect', { x: 3.5, y: 15.5, width: 7, height: 5, rx: 1.5 }]],
  scan: [['path', { d: 'M3.5 8V6a2.5 2.5 0 0 1 2.5-2.5h2M16 3.5h2A2.5 2.5 0 0 1 20.5 6v2M20.5 16v2a2.5 2.5 0 0 1-2.5 2.5h-2M8 20.5H6A2.5 2.5 0 0 1 3.5 18v-2' }],
    ['rect', { x: 7, y: 9.5, width: 10, height: 5, rx: 1 }]],
  live: [['circle', { cx: 12, cy: 10, r: 6.5 }], ['circle', { cx: 12, cy: 10, r: 2.5 }], ['path', { d: 'M12 16.5v4M8.5 20.5h7' }]],
  camera: [['rect', { x: 2.5, y: 6.5, width: 13, height: 11, rx: 2 }], ['path', { d: 'm15.5 10.5 6-3.5v10l-6-3.5' }]],
  plates: [['rect', { x: 2.5, y: 6, width: 19, height: 12, rx: 2 }], ['path', { d: 'M6.5 14h4.5M13.5 14h4' }],
    ['path', { d: 'M7 9.5h.01M17 9.5h.01', 'stroke-width': 2.25 }]],
  watch: [['path', { d: 'M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z' }], ['circle', { cx: 12, cy: 12, r: 3 }]],
  settings: [['path', { d: 'M4 7h8.5M17.5 7H20M4 17h2.5M11.5 17H20' }], ['circle', { cx: 15, cy: 7, r: 2.5 }], ['circle', { cx: 9, cy: 17, r: 2.5 }]],
  search: [['circle', { cx: 10.5, cy: 10.5, r: 6.5 }], ['path', { d: 'm20 20-4.8-4.8' }]],
  upload: [['path', { d: 'M12 15V4.5M7.5 9 12 4.5 16.5 9M4 15v3a2.5 2.5 0 0 0 2.5 2.5h11A2.5 2.5 0 0 0 20 18v-3' }]],
  download: [['path', { d: 'M12 4.5V15M7.5 10.5 12 15l4.5-4.5M4 15v3a2.5 2.5 0 0 0 2.5 2.5h11A2.5 2.5 0 0 0 20 18v-3' }]],
  video: [['rect', { x: 3.5, y: 3.5, width: 17, height: 17, rx: 2 }], ['path', { d: 'M8 3.5v17M16 3.5v17M3.5 8.5H8M3.5 15.5H8M16 8.5h4.5M16 15.5h4.5' }]],
  check: [['path', { d: 'm5 12.5 4.5 4.5L19 7.5' }]],
  x: [['path', { d: 'M6.5 6.5l11 11M17.5 6.5l-11 11' }]],
  bell: [['path', { d: 'M18 16.5v-5.5a6 6 0 1 0-12 0v5.5L4.5 18h15z' }], ['path', { d: 'M10 21h4' }]],
  play: [['path', { d: 'M7.5 5v14l11-7z' }]],
  stop: [['rect', { x: 6, y: 6, width: 12, height: 12, rx: 1.5 }]],
  edit: [['path', { d: 'M4.5 19.5h4l10.5-10.5-4-4L4.5 15.5z' }], ['path', { d: 'm13 7 4 4' }]],
  trash: [['path', { d: 'M4 7h16M9.5 7V4.5h5V7M6 7l1 13h10l1-13M10 11v5.5M14 11v5.5' }]],
  more: [['path', { d: 'M5.5 12h.01M12 12h.01M18.5 12h.01', 'stroke-width': 3 }]],
  copy: [['rect', { x: 8.5, y: 8.5, width: 12, height: 12, rx: 2 }], ['path', { d: 'M15.5 8.5V5.5a2 2 0 0 0-2-2h-8a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h3' }]],
  person: [['circle', { cx: 12, cy: 8, r: 4 }], ['path', { d: 'M4.5 20.5a7.5 7.5 0 0 1 15 0' }]],
  key: [['circle', { cx: 8, cy: 15.5, r: 4.5 }], ['path', { d: 'M11.2 12.3 20 3.5M16.5 7l2.5 2.5M14 9.5l2 2' }]],
  'sign-out': [['path', { d: 'M14.5 4.5h-8a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h8M10 12h10.5M17 8.5l3.5 3.5-3.5 3.5' }]],
  warn: [['path', { d: 'M12 4 2.8 19.5h18.4z' }], ['path', { d: 'M12 10v4.5M12 17.2h.01' }]],
  hold: [['rect', { x: 5, y: 10.5, width: 14, height: 10, rx: 2 }], ['path', { d: 'M8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3' }]],
  link: [['path', { d: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1' }]],
  print: [['path', { d: 'M7 9V3.5h10V9M7 17.5H5a1.5 1.5 0 0 1-1.5-1.5v-5.5A1.5 1.5 0 0 1 5 9h14a1.5 1.5 0 0 1 1.5 1.5V16a1.5 1.5 0 0 1-1.5 1.5h-2' }],
    ['rect', { x: 7, y: 14, width: 10, height: 6.5, rx: 1 }]],
  law: [['path', { d: 'M12 3.5v17M7.5 20.5h9M4.5 7h15' }], ['path', { d: 'm6.5 7-3 6.5a3 3 0 0 0 6 0zM17.5 7l-3 6.5a3 3 0 0 0 6 0z' }]],
  shield: [['path', { d: 'M12 3.5 4.5 6.5v5c0 4.5 3.2 8 7.5 9 4.3-1 7.5-4.5 7.5-9v-5z' }], ['path', { d: 'm8.5 12 2.5 2.5 4.5-5' }]],
  'chevron-left': [['path', { d: 'm14.5 6-6 6 6 6' }]],
  'chevron-right': [['path', { d: 'm9.5 6 6 6-6 6' }]],
  'chevron-down': [['path', { d: 'm6 9.5 6 6 6-6' }]],
  sun: [['circle', { cx: 12, cy: 12, r: 4 }],
    ['path', { d: 'M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4' }]],
  moon: [['path', { d: 'M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10z' }]],
  contrast: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'M12 3.5a8.5 8.5 0 0 1 0 17z', fill: 'currentColor', stroke: 'none' }]],
};

/** icon('scan') -> a 24 px inline SVG (aria-hidden). Size it with CSS (.icon is 20 px by default). */
export function icon(name) {
  const el = svg('svg', {
    class: `icon icon-${name}`, viewBox: '0 0 24 24', width: 24, height: 24, fill: 'none', stroke: 'currentColor',
    'stroke-width': 1.75, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false',
  });
  for (const [tag, attrs] of ICONS[name] || []) el.append(svg(tag, attrs));
  return el;
}

const SEPARATORS = new Set(['-', ' ']);
const plateKeyOf = text => String(text ?? '').toUpperCase().replace(/[^A-Z0-9]/g, '');

/** Letters and digits only, upper case: the key the server files a plate under. */
export const plateKey = plateKeyOf;

/** What is wrong with a plate someone typed, or null. Only A–Z, 0–9 and separators (dash,
 *  space, dot) are allowed: anything else (Ä, ß, *) would be silently dropped from the key,
 *  saving a different plate from the one typed. Full-width letters count as plain ones. */
export function plateProblem(text) {
  const s = String(text ?? '').normalize('NFKC').trim();
  if (/[^A-Za-z0-9\s.\-]/.test(s)) return 'Use only letters A–Z and digits. Dashes and spaces are fine.';
  const key = plateKeyOf(s);
  if (!key) return 'Enter the plate as it is on the car.';
  if (key.length > 10) return 'A plate is 1 to 10 letters or digits.';
  return null;
}

/** The address of a plate's page. */
export const plateHref = plate => `/plates/${encodeURIComponent(plate)}`;

/** The lane marking under one character of a plate: 'sure', 'maybe' or 'unsure'.
 *  `g` is {conf, read, near} (see glyphsOf; plateChip passes just {conf}):
 *  - a confidence of 0.95 or more is sure, 0.80 or more maybe (look again), less unsure;
 *    a missing confidence counts as sure;
 *  - a character the reader saw as something else (`read`) is 'maybe' when a format repair
 *    or a lookalike correction changed it (O for 0), and 'unsure' when it was matched to a
 *    different plate on your list (`near`); a read of another length leaves every
 *    character 'maybe'. */
export function tickKind({ conf = null, read = null, near = false } = {}) {
  if (read) return read.length === 1 && near ? 'unsure' : 'maybe';
  if (typeof conf !== 'number' || !Number.isFinite(conf)) return 'sure';
  return conf >= 0.95 ? 'sure' : conf >= 0.8 ? 'maybe' : 'unsure';
}

/** The plate chip. `chars` are per-character confidences aligned to `display` with the
 *  separators ("-" and space) skipped. A missing confidence counts as sure. */
export function plateChip({ display, chars = [], size = 'md', href, title } = {}) {
  const text = String(display ?? '');
  const glyphs = [...text];
  const conf = Array.isArray(chars) ? chars : [];
  const letters = [];
  const ticks = [];
  let k = 0;
  glyphs.forEach((ch, i) => {
    const sep = SEPARATORS.has(ch);
    // Explicit columns: each character and its tick share one grid column.
    letters.push(h('span', { class: sep ? 'sep' : null, style: { gridColumn: String(i + 1) } }, ch));
    if (sep) return;
    const c = conf[k++];
    const known = typeof c === 'number' && Number.isFinite(c);
    const kind = tickKind({ conf: c });
    ticks.push(h('span', {
      class: `tick ${kind}`, title: known ? `${ch}: ${pct(c)} sure` : null, style: { gridColumn: String(i + 1) },
    }));
  });
  const attrs = { class: `plate ${size}`, 'aria-label': `Plate ${text}`, title, style: { '--n': glyphs.length || 1 } };
  const kids = [h('span', { class: 'plate-text', 'aria-hidden': 'true' }, letters),
    h('span', { class: 'ticks', 'aria-hidden': 'true' }, ticks)];
  // A link chip gets an invisible 44 px hit area on touch screens (app.css): the rivets
  // already use the chip's ::before and ::after.
  if (href) return h('a', { ...attrs, href }, kids, h('span', { class: 'plate-hit', 'aria-hidden': 'true' }));
  return h('span', { ...attrs, role: 'img' }, kids);
}

// ---- how a plate was read --------------------------------------------------------------

/** How each character of `display` was read, one {ch, conf, read, near} per character that
 *  has a tick (plateChip skips "-" and spaces). `chars` are the confidences of `read`, the
 *  text the reader saw, which can differ from the plate shown: a format repair, a lookalike
 *  correction, or a match to a plate on your list (`match` 'near'). A character read as
 *  something else gets `read` (what was seen there); a read of another length leaves every
 *  character with `read` set to the whole read and no confidence. With no `read` at all,
 *  `chars` are taken as the display's own when the lengths agree. */
export function glyphsOf(display, read, chars, match = null) {
  const shown = [...String(display ?? '')].filter(ch => !SEPARATORS.has(ch)).map(ch => ch.toUpperCase());
  const got = read === undefined || read === null ? shown.join('') : plateKeyOf(read);
  const conf = Array.isArray(chars) && chars.length === got.length ? chars : [];
  const aligned = got.length === shown.length;
  const near = match === 'near';
  return shown.map((ch, i) => ({
    ch,
    conf: aligned && typeof conf[i] === 'number' && Number.isFinite(conf[i]) ? conf[i] : null,
    read: !got || (aligned && got[i] === ch) ? null : aligned ? got[i] : got,
    near,
  }));
}

/** The read laid out like the display ("AXJL555" like "AXJL-595" gives "AXJL-555"). */
export function likeDisplay(read, display) {
  const got = plateKeyOf(read);
  const text = String(display ?? '');
  if (got.length !== [...text].filter(ch => !SEPARATORS.has(ch)).length) return got;
  let i = 0;
  return [...text].map(ch => (SEPARATORS.has(ch) ? ch : got[i++])).join('');
}

/** The reader saw something other than the plate shown. */
export function readDiffers(display, read) {
  return Boolean(read) && plateKeyOf(read) !== plateKeyOf(display);
}

/** A plate chip whose ticks come from the read behind it: plateChip's options plus `read`,
 *  `match` (the list match kind) and `corrected`. A character read as something else says
 *  what was read in its title ("9: read as 5"). A plate a person corrected has no reader's
 *  marks: every tick is solid. */
export function readChip({ display, read, chars, match = null, corrected = false, ...rest } = {}) {
  if (corrected) return plateChip({ display, ...rest });
  const glyphs = glyphsOf(display, read, chars, match);
  const chip = plateChip({ display, chars: glyphs.map(g => g.conf), ...rest });
  const ticks = chip.querySelectorAll('.tick');
  glyphs.forEach((g, i) => {
    if (!g.read || !ticks[i]) return;
    ticks[i].className = `tick ${tickKind(g)}`;
    ticks[i].title = g.read.length > 1 ? `Read as ${likeDisplay(read, display)}` : `${g.ch}: read as ${g.read}`;
  });
  return chip;
}

// ---- shared words --------------------------------------------------------------------

/** Why an alert fired, by the server's reason. "Unlisted plate" is deliberately not "Not on
 *  your list", which is the neutral list badge. */
export const REASONS = { watchlist: 'On your watchlist', 'watchlist-possible': 'Possible match', unlisted: 'Unlisted plate' };

/** Where a sighting came from, by the server's source. */
export const SOURCES = { photo: 'Photo scan', live: 'Live camera', video: 'Video', camera: 'Camera' };

/** Which way a car went, by the server's direction. */
export const DIRECTIONS = {
  approaching: 'Arriving', leaving: 'Leaving', 'left-to-right': 'Passing left to right',
  'right-to-left': 'Passing right to left', parked: 'Parked',
};

const cap = s => (s ? String(s).charAt(0).toUpperCase() + String(s).slice(1) : '');

/** A lookalike read of a watched plate: a softer signal, shown in orange rather than red. */
export const isPossible = reason => reason === 'watchlist-possible';

/** What an alert is called: its rule's label, else the reason ("Unlisted plate"). An
 *  unlisted plate's alert always says "Unlisted plate", whatever label the server sent. */
export function alertLabel({ reason, label } = {}) {
  if (reason !== 'unlisted' && label) return String(label);
  return REASONS[reason] || 'Plate alert';
}

/** An alert badge with the bell: orange for a lookalike read of a watched plate, red for
 *  every other alert. Given one alert ({reason, label}) it names it ("Stolen", "Possible
 *  match: Stolen", "Unlisted plate"). Given a sighting ({alert_count, alert_reasons}) it
 *  sums them up as "Possible match" (every alert a lookalike) or "Alert", with the reasons
 *  in its title, and is null when the sighting raised none. */
export function alertBadge(x) {
  if (x && typeof x.reason === 'string') {
    const possible = isPossible(x.reason);
    const text = possible && x.label ? `${REASONS[x.reason]}: ${x.label}` : alertLabel(x);
    return h('span', { class: ['badge', possible ? 'orange' : 'red', 'alert-badge'], title: REASONS[x.reason] || null },
      icon('bell'), text);
  }
  const reasons = Array.isArray(x && x.alert_reasons) ? x.alert_reasons : [];
  if (!(Number(x && x.alert_count) > 0) && !reasons.length) return null;
  const possible = reasons.length > 0 && reasons.every(isPossible);
  const why = reasons.map(r => REASONS[r] || r).join(', ');
  return h('span', { class: ['badge', possible ? 'orange' : 'red', 'alert-badge'], title: why || null },
    icon('bell'), possible ? REASONS['watchlist-possible'] : 'Alert');
}

// ---- alert outcomes: verify before acting --------------------------------------------

/** What every alert says until a person has compared the photo with the plate. */
export const VERIFY_NOTICE = 'Unverified machine read — compare the photo with the plate before acting.';

/** How a person answered an alert, by the server's outcome. */
export const OUTCOMES = {
  confirmed: { badge: 'Checked: it’s this plate', tone: 'red', done: 'Marked as checked: it’s this plate.' },
  misread: { badge: 'Misread', tone: 'neutral', done: 'Marked as a misread.' },
  dismissed: { badge: 'Dismissed', tone: 'neutral', done: 'Alert dismissed.' },
};

/** The unverified-read notice, shown next to the photo until the alert is answered. */
export function verifyNotice(text, { compact = false } = {}) {
  return h('p', { class: ['verify-notice', compact && 'is-compact'], role: 'note' },
    icon('warn'), h('span', null, text || VERIFY_NOTICE));
}

/** Answer one alert with an outcome. Several at once: confirmDismissAll(ids). */
export function ackAlert(id, outcome) {
  return send('POST', '/api/alerts/ack', { id, outcome });
}

/** "Dismiss all", asked first: dismisses exactly `ids` (the open alerts the person is
 *  looking at), so an alert that arrives meanwhile, or one beyond the list shown, stays open.
 *  Resolves to the server's answer ({acked, outcome}), or null when cancelled. */
export function confirmDismissAll(ids) {
  const n = ids.length;
  const what = n === 1 ? '1 open alert' : `${n} open alerts`;
  return new Promise(resolve => {
    let answer = null;
    dialog({
      title: `Dismiss ${what}?`,
      body: 'Dismissing says nobody compared these photos with the plates. Only the alerts listed now are dismissed: any that arrive meanwhile stay open.',
      actions: [
        { label: 'Cancel' },
        {
          label: `Dismiss ${what}`, kind: 'primary', failed: ['Dismissing the alerts', 'work'],
          // a bulk answer can only be "dismissed": nobody checked each photo
          fn: async () => { answer = await send('POST', '/api/alerts/ack', { outcome: 'dismissed', ids }); },
        },
      ],
      onClose: () => resolve(answer),
    });
  });
}

/** The three answers to an alert, as a small button group: "I checked the photo: it's this
 *  plate" (confirmed), "Misread", "Dismiss". onPick(outcome, button) runs on a click; the
 *  group is aria-disabled while it runs (a promise), so focus stays on the button. */
export function outcomeChoice({ display = 'this plate', onPick, size = 'sm' } = {}) {
  const group = h('div', { class: 'outcome-choice', role: 'group', 'aria-label': `What did you find for ${display}?` });
  const pick = outcome => async e => {
    if (group.getAttribute('aria-disabled') === 'true') return;
    group.setAttribute('aria-disabled', 'true');
    try { await onPick(outcome, e.currentTarget); } finally { if (group.isConnected) group.removeAttribute('aria-disabled'); }
  };
  group.append(
    h('button', { type: 'button', class: `btn ${size} primary`, 'data-outcome': 'confirmed', onClick: pick('confirmed') },
      icon('check'), 'I checked the photo: it’s this plate'),
    h('button', { type: 'button', class: `btn ${size}`, 'data-outcome': 'misread', onClick: pick('misread') }, 'Misread'),
    h('button', { type: 'button', class: `btn ${size} plain`, 'data-outcome': 'dismissed', onClick: pick('dismissed') }, 'Dismiss'));
  return group;
}

/** An answered alert: its outcome as a badge, then who answered and when. */
export function outcomeLine(a = {}) {
  const o = OUTCOMES[a.outcome];
  const when = a.acked_at ? fmtTime(a.acked_at) : '';
  const who = a.acked_by ? `by ${a.acked_by}` : '';
  return h('p', { class: 'outcome-line' },
    h('span', { class: ['badge', o ? o.tone : 'neutral'] }, o ? o.badge : 'Answered'),
    who || when ? h('span', { class: 'outcome-who' }, [who, when].filter(Boolean).join(', ')) : null);
}

/** "On legal hold": a sighting kept by retention, the storage cap and deletion requests
 *  until an administrator releases it. null when not held. */
export function holdBadge(ev) {
  if (!ev || !ev.hold) return null;
  return h('span', { class: 'badge blue hold-badge', title: 'Kept until an administrator releases the hold' },
    icon('hold'), 'On legal hold');
}

/** The list status as a badge, from the list match kind: "On your list" (exact), "Matched
 *  to <display>" (a lookalike or near match to a listed plate; its title says what was
 *  read), or "Not on your list". `read` is what the reader saw; pass null for a plate a
 *  person corrected. */
export function listBadge(match, display, read) {
  if (match === 'exact') return h('span', { class: 'badge green' }, 'On your list');
  if (match) {
    return h('span', { class: 'badge orange', title: readDiffers(display, read) ? `Read as ${likeDisplay(read, display)}` : null },
      `Matched to ${display}`);
  }
  return h('span', { class: 'badge neutral' }, 'Not on your list');
}

/** "Gray car", "Car", "Gray vehicle", or '' when nothing is known. */
export function vehicleText(type, color) {
  if (!type && !color) return '';
  if (!type) return `${cap(color)} vehicle`;
  return color ? `${cap(color)} ${type}` : cap(type);
}

/** What is known about the car: make and model from an online lookup (Scan only), then a
 *  paint swatch with "Gray car (estimated)", or a muted "Vehicle not identified". The swatch
 *  is the measured paint (`rgb`) when known, else the tone for the colour's name. */
export function vehicleNode({ type, color, rgb, lookup } = {}) {
  const text = vehicleText(type, color);
  const model = lookup && (lookup.make || lookup.model)
    ? [lookup.year, lookup.make, lookup.model].filter(Boolean).join(' ') : null;
  if (!text && !model) return h('span', { class: 'muted' }, 'Vehicle not identified');
  return h('span', { class: 'veh' },
    model ? h('span', { class: 'veh-model' }, model) : null,
    text ? h('span', { class: 'veh-line' },
      color ? swatch(rgb, color) : null,
      h('span', null, text),
      color ? h('span', { class: 'veh-est', title: 'The colour is estimated from the paint beside the plate.' }, '(estimated)') : null)
      : null);
}

/** Where a sighting came from, as a labelled pair: ['Camera', its name] or ['Source',
 *  "Photo scan"]. `names` is a Map of camera id -> name, or a function of the id. */
export function whereOf(ev, names) {
  const id = ev && ev.camera_id;
  if (id !== null && id !== undefined) {
    const name = typeof names === 'function' ? names(id) : names && names.get(id);
    // A removed camera's sightings keep its name (events.camera_name): show it, marked removed.
    if (!name && ev.camera_name) return ['Camera', `${ev.camera_name} (removed)`];
    return ['Camera', name || `Camera ${id}`];
  }
  const source = ev && ev.source;
  return ['Source', SOURCES[source] || cap(source) || 'Unknown'];
}

// ---- formatting ----------------------------------------------------------------------

/** Server text as a sentence: capitalised, with one full stop at the end
 *  ("webhook url must ..." -> "Webhook url must ....", never ".."). */
export function sentence(text) {
  const s = String(text ?? '').trim() || 'Something went wrong';
  const t = s.charAt(0).toUpperCase() + s.slice(1);
  return /[.!?…]$/.test(t) ? t : `${t}.`;
}

/** The message of an error (or of anything thrown). */
export function errMessage(err) {
  return err && err.message ? err.message : String(err ?? '');
}

/** Every failure reads the same way: what did not happen, then the reason as a sentence.
 *  failed('The note', 'save', err) -> "The note did not save: Note is too long." */
export function failed(what, verb, err) {
  return `${what} did not ${verb}: ${sentence(errMessage(err))}`;
}

/** A refused vehicle lookup. The server says "Auto.dev: <why>"; this names the service:
 *  "The Auto.dev lookup did not work: Invalid key." */
export function lookupFailed(text) {
  const [service, ...why] = String(text ?? '').split(': ');
  return why.length ? failed(`The ${service} lookup`, 'work', why.join(': ')) : failed('The vehicle lookup', 'work', service);
}

function toDate(ts) {
  if (ts === undefined || ts === null || ts === '') return null;
  if (ts instanceof Date) return Number.isNaN(ts.getTime()) ? null : ts;
  const n = Number(ts);
  if (Number.isFinite(n)) return new Date(n < 1e12 ? n * 1000 : n); // seconds (server) or ms
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? null : d;
}

const TIME = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
const DAY_TIME = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
const FULL_TIME = new Intl.DateTimeFormat(undefined,
  { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
const DATE = new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
const RELATIVE = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });

/** Time of day for today, with the date otherwise ("14:05", "Sep 21, 14:05"). */
export function fmtTime(ts) {
  const d = toDate(ts);
  if (!d) return '';
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return TIME.format(d);
  return (d.getFullYear() === now.getFullYear() ? DAY_TIME : FULL_TIME).format(d);
}

export function fmtDate(ts) {
  const d = toDate(ts);
  return d ? DATE.format(d) : '';
}

/** An ISO timestamp for a <time datetime>, or null when the time is unusable. */
export function isoTime(ts) {
  const d = toDate(ts);
  return d ? d.toISOString() : null;
}

/** Seconds into a video as a clock: "0:12", "12:05", "1:02:05". */
export function fmtClock(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const hh = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, '0');
  return hh ? `${hh}:${String(mm).padStart(2, '0')}:${ss}` : `${mm}:${ss}`;
}

/** "now", "5 minutes ago", "yesterday", "3 months ago". */
export function timeAgo(ts) {
  const d = toDate(ts);
  if (!d) return '';
  const s = (d.getTime() - Date.now()) / 1000;
  const a = Math.abs(s);
  if (a < 45) return RELATIVE.format(0, 'second');
  if (a < 3600) return RELATIVE.format(Math.round(s / 60), 'minute');
  if (a < 86400) return RELATIVE.format(Math.round(s / 3600), 'hour');
  if (a < 86400 * 30) return RELATIVE.format(Math.round(s / 86400), 'day');
  if (a < 86400 * 365) return RELATIVE.format(Math.round(s / (86400 * 30)), 'month');
  return RELATIVE.format(Math.round(s / (86400 * 365)), 'year');
}

/** "45 s", "12 min", "3 h 05 min", "2 d 4 h". */
export function fmtDuration(seconds) {
  const s = Number(seconds);
  if (seconds === null || seconds === undefined || !Number.isFinite(s) || s < 0) return '';
  if (s < 60) return `${Math.floor(s)} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min`;
  const hrs = Math.floor(m / 60);
  if (hrs < 24) return `${hrs} h ${String(m % 60).padStart(2, '0')} min`;
  return `${Math.floor(hrs / 24)} d ${hrs % 24} h`;
}

const BYTE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

export function fmtBytes(n) {
  let x = Number(n);
  if (n === null || n === undefined || !Number.isFinite(x) || x < 0) return '';
  let i = 0;
  while (x >= 1000 && i < BYTE_UNITS.length - 1) { x /= 1000; i += 1; }
  const digits = i === 0 || x >= 10 ? 0 : 1;
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: digits }).format(x)} ${BYTE_UNITS[i]}`;
}

/** 0.973 -> "97%". */
export function pct(x) {
  const v = Number(x);
  if (x === null || x === undefined || !Number.isFinite(v)) return '';
  return `${Math.round(v * 100)}%`;
}

// ---- small parts ---------------------------------------------------------------------

// Paint tones for the vehicle colour names the server emits (platescan/attrs.py). They show
// a car's colour, so they are data rather than interface colours: real, slightly muted paint,
// never the interface's own red, orange or green.
const PAINT = {
  white: [238, 238, 234], silver: [180, 184, 190], gray: [118, 123, 131], black: [28, 30, 34],
  red: [176, 44, 46], pink: [204, 128, 146], orange: [218, 120, 42], brown: [110, 74, 48],
  beige: [214, 200, 164], yellow: [228, 194, 54], green: [54, 120, 74], blue: [44, 88, 162],
  purple: [104, 66, 140],
};
PAINT.grey = PAINT.gray;

/** paint('red') -> [r, g, b] for a vehicle colour name, or null for an unknown name. */
export function paint(name) {
  const rgb = PAINT[String(name ?? '').trim().toLowerCase()];
  return rgb ? [...rgb] : null;
}

/** A colour dot for a vehicle colour. `rgb` is [r, g, b], a colour name from the server
 *  ("red", through paint()) or any CSS colour; with no colour, the name is tried. The view
 *  writes the colour's name next to it. */
export function swatch(rgb, name) {
  const value = rgb === undefined || rgb === null || rgb === '' ? name : rgb;
  const tone = Array.isArray(value) ? value : paint(value);
  const color = tone ? `rgb(${tone.slice(0, 3).map(v => Math.round(Number(v) || 0)).join(' ')})`
    : String(rgb || 'transparent');
  return h('span', { class: 'swatch', style: { '--swatch': color }, title: name || null, 'aria-hidden': 'true' });
}

/** Put text on the clipboard. Without the async clipboard (plain http on the network) it
 *  selects the text in an off-screen field and copies that, then gives focus back. Throws
 *  when the browser allows neither. */
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch { /* not allowed here: select and copy instead */ }
  const back = document.activeElement;
  const ta = h('textarea', { readonly: true, tabindex: '-1', class: 'copy-buffer' });
  ta.value = text;
  document.body.append(ta);
  ta.focus({ preventScroll: true });
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove();
  if (back && back !== document.body && back.isConnected) back.focus({ preventScroll: true });
  if (!ok) throw new Error('The browser did not allow copying. Select the text and copy it by hand.');
}

/** Labelled pairs: pairs([['First seen', 'Sep 21'], ['Visits', '4']]) -> <dl class="pairs">. */
export function pairs(items) {
  return h('dl', { class: 'pairs' },
    items.filter(Boolean).map(([k, v]) => h('div', null, h('dt', null, k), h('dd', null, v))));
}

/** A button or link styled as a button: btn({label, kind, icon, href | fn}). */
export function btn({ label, kind = '', icon: name, href, fn, attrs = {} } = {}) {
  const cls = ['btn', kind].filter(Boolean).join(' ');
  const kids = [name && icon(name), label];
  if (href) return h('a', { class: cls, href, ...attrs }, kids);
  return h('button', { type: 'button', class: cls, onClick: fn, ...attrs }, kids);
}

/** An empty state: a large line icon (48 px, --text-3), a title, a sentence of direction,
 *  and its actions ({label, href | fn, kind, icon}; one is best). `level` is the title's
 *  heading level: 2 on its own, 3 inside a section that already has an h2 (the icon is a
 *  little smaller there). `icon` names the icon (default 'plates'). The icon sits in
 *  `.empty-art` (`.empty-icon` with `art: false`); both look the same. */
export function emptyState({ title, body, action, icon: name, level = 2, art = true } = {}) {
  const actions = [action].flat().filter(Boolean);
  return h('section', { class: 'empty' },
    h('span', { class: [art ? 'empty-art' : 'empty-icon', level === 3 && 'is-compact'], 'aria-hidden': 'true' },
      icon(name && ICONS[name] ? name : 'plates')),
    title ? h(`h${level === 3 ? 3 : 2}`, null, title) : null,
    body ? (body instanceof Node || Array.isArray(body) ? body : h('p', null, body)) : null,
    actions.length ? h('div', { class: 'actions' }, actions.map(a => btn(a))) : null);
}

/** Where a whole page or section needs a higher role than the signed-in one: the empty
 *  state's look, with the person icon. */
export function needsRole({ title, body, level = 2 } = {}) {
  return emptyState({ icon: 'person', title, body, level });
}

/** A one-line note where some controls are missing for this role. */
export function roleNote(text) {
  return h('p', { class: 'role-note' }, icon('person'), h('span', null, text));
}

let uidCounter = 0;
export function uid(prefix = 'ps') { uidCounter += 1; return `${prefix}-${uidCounter}`; }

// Every open dialog() (and anything else that registers), so a route change can close them.
const openDialogs = new Set();
// Bumped on every route change: a dialog still being prepared (watchPlate waits for the
// watchlist first) for a page that has gone never opens.
let pageEpoch = 0;

/** Close every open dialog() without moving focus back to its opener: the router calls this
 *  on a route change, where the opener is about to leave the page. Each onClose still runs. */
export function closeDialogs() {
  pageEpoch += 1;
  for (const quit of [...openDialogs]) {
    try { quit(); } catch (err) { console.error('closing a dialog failed', err); }
  }
}

/** A modal <dialog>. Each action is {label, kind, icon, fn, failed}; fn({el, close, button})
 *  may return false (or a promise of false) to keep the dialog open. When fn throws, the
 *  dialog stays open and says why in its footer: "<failed[0]> did not <failed[1]>: <reason>"
 *  when `failed` is given (['The note', 'save']), else the reason alone. (A toast would sit
 *  behind the modal.) Escape and a click outside close it, and focus returns to what had it
 *  before. A route change closes it. `required`: nothing but an action closes it (no close
 *  button, Escape and a click outside do nothing, a route change leaves it open), for a step
 *  that must come first. Returns {el, close}. */
export function dialog({ title, body, actions = [], className = '', onClose, required = false } = {}) {
  const opener = document.activeElement;
  const titleId = uid('dialog-title');
  let closed = false;
  let downOnBackdrop = false;

  const finish = restoreFocus => {
    if (closed) return;
    closed = true;
    openDialogs.delete(quit);
    if (el.open) el.close();
    el.remove();
    if (restoreFocus && opener && opener.isConnected && typeof opener.focus === 'function') opener.focus();
    if (onClose) onClose();
  };
  const close = () => finish(true);
  const quit = () => finish(false);

  // The reason an action failed, in the footer above the buttons. A new role="alert" line
  // each time, so a screen reader says it again when the same error repeats.
  let errorLine = null;
  const clearError = () => { if (errorLine) { errorLine.remove(); errorLine = null; } };
  const showError = (a, err) => {
    clearError();
    const text = Array.isArray(a.failed) ? failed(a.failed[0], a.failed[1], err) : sentence(errMessage(err));
    errorLine = h('p', { class: 'dialog-error', role: 'alert' }, text);
    if (foot) foot.prepend(errorLine);
  };

  const actionButtons = actions.map(a => {
    const b = h('button', {
      type: 'button', class: ['btn', a.kind].filter(Boolean).join(' '),
      onClick: async () => {
        if (!a.fn) { close(); return; }
        b.disabled = true;
        clearError();
        try {
          const keep = await a.fn({ el, close, button: b });
          if (keep !== false) close();
        } catch (err) {
          if (!closed) showError(a, err);
        } finally {
          if (!closed) b.disabled = false;
        }
      },
    }, a.icon ? icon(a.icon) : null, a.label);
    return b;
  });
  const foot = actionButtons.length ? h('div', { class: 'dialog-foot' }, actionButtons) : null;

  const bodyNode = body === undefined || body === null ? null
    : body instanceof Node || Array.isArray(body) ? h('div', { class: 'dialog-body' }, body)
      : h('div', { class: 'dialog-body' }, h('p', null, body));

  const el = h('dialog', { class: ['dialog', className].filter(Boolean).join(' '), 'aria-labelledby': titleId },
    h('div', { class: 'dialog-inner' },
      h('div', { class: 'dialog-head' },
        h('h2', { id: titleId }, title || ''),
        required ? null : h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Close', onClick: close }, icon('x'))),
      bodyNode,
      foot));

  if (required) {
    // Escape asks to cancel; refuse. A browser may close it anyway (repeated Escape without a
    // click in between): open it again.
    el.addEventListener('cancel', e => e.preventDefault());
    el.addEventListener('close', () => { if (!closed) el.showModal(); });
  } else {
    el.addEventListener('close', close);
    el.addEventListener('pointerdown', e => { downOnBackdrop = e.target === el; });
    el.addEventListener('click', e => { if (e.target === el && downOnBackdrop) close(); });
  }
  // Enter in a single-line field runs the primary action.
  el.addEventListener('keydown', e => {
    if (e.key !== 'Enter' || e.isComposing || !(e.target instanceof HTMLInputElement)) return;
    if (['checkbox', 'radio', 'button', 'submit', 'file'].includes(e.target.type)) return;
    const primary = actionButtons.find(b => b.classList.contains('primary') && !b.disabled);
    if (primary) { e.preventDefault(); primary.click(); }
  });

  document.body.append(el);
  el.showModal();
  if (!required) openDialogs.add(quit);
  const field = el.querySelector('.dialog-body input:not([type=hidden]), .dialog-body select, .dialog-body textarea');
  if (field) field.focus();
  return { el, close };
}

const TOAST_ICONS = { ok: 'check', error: 'x', alert: 'bell' };
const TOAST_LIMIT = 4;

/** toast('Saved AXJL-596', {kind: 'info'|'ok'|'error'|'alert', action: {label, fn}, timeout}).
 *  Alert toasts stay until dismissed. Every kind is read out once by the #toasts live region
 *  (errors too: a role="alert" inside it would be read twice). Returns {el, close}. */
export function toast(message, { kind = 'info', action, timeout = 5000 } = {}) {
  const box = document.getElementById('toasts');
  let timer = null;
  // It rises in at the bottom centre (app.css) and fades out, settling slightly smaller.
  const close = () => {
    clearTimeout(timer);
    if (!el.isConnected || el.classList.contains('is-leaving') || reducedMotion() || !el.animate) { el.remove(); return; }
    el.classList.add('is-leaving');
    const out = el.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.96)' }],
      { duration: 150, easing: 'cubic-bezier(.42,0,1,1)', fill: 'forwards' });
    out.finished.then(() => el.remove(), () => el.remove());
  };
  const el = h('div', { class: `toast ${kind}` },
    TOAST_ICONS[kind] ? h('span', { class: 'toast-icon' }, icon(TOAST_ICONS[kind])) : null,
    h('p', { class: 'toast-msg' }, message),
    action ? h('button', {
      type: 'button', class: 'btn sm plain', onClick: () => { close(); if (action.fn) action.fn(); },
    }, action.label) : null,
    h('button', { type: 'button', class: 'icon-btn sm', 'aria-label': 'Dismiss', onClick: close }, icon('x')));
  if (!box) return { el, close };
  const sticky = kind === 'alert' || !timeout;
  const arm = () => { clearTimeout(timer); if (!sticky) timer = setTimeout(close, timeout); };
  const hold = () => clearTimeout(timer);
  el.addEventListener('pointerenter', hold);
  el.addEventListener('pointerleave', arm);
  el.addEventListener('focusin', hold);
  el.addEventListener('focusout', arm);
  box.append(el);
  while (box.children.length > TOAST_LIMIT) box.firstElementChild.remove();
  arm();
  return { el, close };
}

// ---- exports: the reason first -------------------------------------------------------

export const MAX_REASON = 200;

/** The shared reason dialog: anything the audit log records with a reason (a download, a
 *  legal hold, a deletion request) asks for it here first. `intro` (text or nodes) goes above
 *  the field; fn(reason, ctx) runs with the cleaned reason and may throw to keep the dialog
 *  open with the error (or return false). Returns the dialog. */
export function askReason({
  title, intro, question = 'Why?', placeholder = 'Like: Police request 2026-118',
  hint = 'The audit log records this with your name and this reason.', action = {}, fn, onClose,
} = {}) {
  const id = uid('reason');
  const hintId = uid('reason-hint');
  const input = h('input', {
    id, type: 'text', maxlength: MAX_REASON, autocomplete: 'off', 'aria-describedby': hintId, placeholder,
  });
  return dialog({
    title,
    onClose,
    body: [
      intro ? (intro instanceof Node || Array.isArray(intro) ? intro : h('p', null, intro)) : null,
      h('div', { class: 'field' }, h('label', { for: id }, question), input,
        h('p', { class: 'hint', id: hintId }, hint)),
    ],
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: action.label || 'Continue', kind: action.kind || 'primary', icon: action.icon, failed: action.failed,
        fn: ctx => {
          const reason = input.value.replace(/\s+/g, ' ').trim().slice(0, MAX_REASON);
          if (!reason) { input.focus(); throw new Error('Say why first: the audit log keeps the reason.'); }
          return fn(reason, ctx);
        },
      },
    ],
  });
}

/** Every export asks why first: the reason goes in the audit log with the export. Then
 *  `href` (which may carry filters) is fetched with ?reason= and saved: fetched first, so a
 *  refusal shows its reason in the dialog instead of a "Downloading" toast over a failed
 *  download. `what` names the file for the title ("history as CSV"). */
export function exportWithReason({ href, file, what, intro }) {
  return askReason({
    title: `Download ${what}`,
    intro,
    question: 'Why are you downloading this?',
    hint: 'The audit log records every download with your name and this reason.',
    action: { label: 'Download', icon: 'download', failed: ['The download', 'start'] },
    fn: async reason => {
      const u = new URL(href, location.href);
      u.searchParams.set('reason', reason);
      // A preflight, not the file: an export can be far bigger than this tab's memory, so the
      // browser saves it from an ordinary link. /api/me answers 401 once the session has ended
      // (thrown here, shown in the dialog, and api.js goes to sign-in); the role that may
      // download is already known here, since only it is offered the button.
      await get('/api/me');
      const a = h('a', { href: u.pathname + u.search, download: file || '', hidden: true });
      document.body.append(a);
      a.click();
      a.remove();
      toast(`Started the download of ${what}`, { kind: 'ok' });
    },
  });
}

// ---- watching a plate ----------------------------------------------------------------

/** Save a watch rule: turn a paused `rule` back on with this label and lookalike choice, or
 *  add a new one. For a duplicate pattern the server answers with its existing rule, turned
 *  back on, so two tabs racing never make a second rule. Resolves to the saved rule. */
export function saveWatch({ pattern, label, fuzzy, rule = null }) {
  return rule
    ? send('PATCH', `/api/watchlist/${rule.id}`, { label, fuzzy, active: true })
    : send('POST', '/api/watchlist', { pattern, label, fuzzy });
}

let watchOpening = false;

/** The one watch dialog, for every "Watch" button (Scan, the plate page). It looks in the
 *  watchlist first: a plate already watched gets "Already watching AXJL-595" instead of a
 *  form, and a paused rule opens with its label and is turned back on. onDone(rule) runs
 *  after a save; onClose once the dialog, or the notice, is done. */
export async function watchPlate({ plate, display, onDone, onClose } = {}) {
  const key = plateKeyOf(plate);
  const shown = display || key;
  if (!key || watchOpening) return;
  watchOpening = true;
  const epoch = pageEpoch;
  let rule = null;
  try {
    const rules = await get('/api/watchlist');
    rule = (Array.isArray(rules) ? rules : []).find(r => r.pattern === key) || null;
  } catch { /* not known: add one, and the server answers a duplicate with its rule */ } finally {
    watchOpening = false;
  }
  if (epoch !== pageEpoch) return; // the page changed while the watchlist loaded
  if (rule && rule.active) {
    toast(`Already watching ${shown}`, { kind: 'info' });
    if (onClose) onClose();
    return;
  }
  const labelId = uid('watch-label');
  const labelHint = uid('watch-label-hint');
  const fuzzyHint = uid('watch-fuzzy-hint');
  const label = h('input', {
    id: labelId, type: 'text', placeholder: 'What is this plate?', maxlength: 80, autocomplete: 'off',
    'aria-describedby': labelHint, value: rule && rule.label ? rule.label : '',
  });
  const fuzzy = h('input', { type: 'checkbox', role: 'switch', checked: rule ? Boolean(rule.fuzzy) : true, 'aria-describedby': fuzzyHint });
  dialog({
    title: `Watch ${shown}`,
    onClose,
    body: [
      h('p', null, rule ? 'You paused this plate’s watch. Watching it again turns its alerts back on.'
        : 'You get an alert every time a scan or a camera reads this plate.'),
      h('div', { class: 'field' }, h('label', { for: labelId }, 'Label'), label,
        h('p', { class: 'hint', id: labelHint }, 'The label is what the alert says, for example “Stolen” or “Neighbour’s van”.')),
      h('div', { class: 'field' },
        h('label', { class: 'switch' }, fuzzy, h('span', null, 'Also alert on lookalike reads')),
        h('p', { class: 'hint', id: fuzzyHint },
          'A read one lookalike character away, like 0 for O or 8 for B, alerts as a possible match.')),
    ],
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Watch this plate', kind: 'primary', icon: 'watch', failed: ['The watch', 'save'],
        fn: async () => {
          const saved = await saveWatch({ pattern: key, label: label.value.trim(), fuzzy: fuzzy.checked, rule });
          toast(rule ? `Watching ${shown} again` : `Watching ${shown}`, { kind: 'ok' });
          if (onDone) setTimeout(() => onDone(saved), 0); // after the dialog has closed and returned focus
        },
      },
    ],
  });
}

// ---- listeners -----------------------------------------------------------------------

export function debounce(fn, ms = 150) {
  let t = null;
  const d = (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  d.cancel = () => clearTimeout(t);
  return d;
}

/** Run fn once, ms after the first of a burst of calls. Unlike a debounce, a steady stream
 *  of calls (a camera's sightings) cannot postpone it forever. Has .cancel(). */
export function coalesce(fn, ms) {
  let t = null;
  const c = () => { if (t === null) t = setTimeout(() => { t = null; fn(); }, ms); };
  c.cancel = () => { clearTimeout(t); t = null; };
  return c;
}

export const isMac = /Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent || '');
/** The label for the platform's shortcut modifier: "⌘" on Apple devices, "Ctrl" elsewhere. */
export const modKey = isMac ? '⌘' : 'Ctrl';

/** True when the event target is a place the user types into. */
export function isTyping(target) {
  if (!(target instanceof Element)) return false;
  if (target.isContentEditable) return true;
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return true;
  if (target instanceof HTMLInputElement) {
    return !['checkbox', 'radio', 'button', 'submit', 'reset', 'range', 'color', 'file'].includes(target.type);
  }
  return false;
}

/** onKey('mod+k', fn) -> off. Parts: mod (⌘ on Apple, Ctrl elsewhere), ctrl, meta, alt,
 *  shift, then a key name as KeyboardEvent.key reports it ("k", "/", "escape").
 *  Combos without ctrl/meta/alt are ignored while the user is typing in a field. */
export function onKey(combo, fn, { inFields = false } = {}) {
  const parts = combo.toLowerCase().split('+');
  const key = parts.pop();
  const has = p => parts.includes(p);
  const wantCtrl = has('ctrl') || (has('mod') && !isMac);
  const wantMeta = has('meta') || (has('mod') && isMac);
  const wantAlt = has('alt');
  const handler = e => {
    if (e.isComposing || e.repeat) return;
    if ((e.key || '').toLowerCase() !== key) return;
    if (e.ctrlKey !== wantCtrl || e.metaKey !== wantMeta || e.altKey !== wantAlt) return;
    if (has('shift') && !e.shiftKey) return;
    if (!wantCtrl && !wantMeta && !wantAlt && !inFields && isTyping(e.target)) return;
    e.preventDefault();
    fn(e);
  };
  document.addEventListener('keydown', handler);
  return () => document.removeEventListener('keydown', handler);
}

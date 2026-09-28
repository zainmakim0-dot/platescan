// Watchlist: the plates and patterns to hear about, the "not on my list" alarm, and the
// history of every alert with its photo.
//
// Night drive: the blank plate you type onto sits under a streetlight; open alerts glow like
// tail lights (amber for a possible match) and go dark when dismissed. Motion answers what
// changed: the rules reveal on arrival, a new rule flips in with a green pulse, the active
// switch springs (a resumed rule's plate catches the light again), a new alert rises, flips
// and pulses, and the counts roll.
import { get, send } from '../api.js';
import { bus, setTitle } from '../app.js';
import { EASE, countUp, flipIn, glint, pulse, reducedMotion, reveal } from '../motion.js';
import {
  REASONS, debounce, dialog, emptyState, failed, fmtTime, h, icon, isPossible, pairs, plateChip, plateHref, readChip, saveWatch,
  timeAgo, toast, uid, whereOf,
} from '../ui.js';

const ALERT_LIMIT = 100; // the server's default page for GET /api/alerts
// A refresh can bring many alerts at once (back online after a night of cameras). Only the
// newest few get the full arrival, and only the newest two pulse; the rest fade in together,
// so the whole batch settles in about 0.6 s and nothing waits on its animation.
const ARRIVE_FULL = 5;
const ARRIVE_PULSE = 2;
const WILDCARD = /[*?]/;

// The server keeps letters, digits, * and ? (upper case); do the same so duplicates are caught here.
const patternKey = raw => String(raw || '').toUpperCase().replace(/[^\p{L}\p{N}*?]/gu, '');

/** How a rule is written: an exact plate as the server formats it (RCKW-386), a pattern as typed. */
const shown = rule => rule.display || rule.pattern;

/** A rule's pattern: the plate chip when it names one plate, the pattern text otherwise. */
function patternView(pattern, size = 'sm') {
  if (!WILDCARD.test(pattern)) return plateChip({ display: pattern, size });
  return h('span', { class: 'wl-pattern', title: '* is any run of characters, ? is any one character' },
    [...pattern].map(ch => (ch === '*' || ch === '?' ? h('span', { class: 'wl-wild' }, ch) : ch)));
}

/** Hold a switch while its PATCH is in flight, so a second click cannot race the first.
 *  aria-disabled plus a cancelled click, not the disabled property, which drops keyboard focus. */
const held = el => el.getAttribute('aria-disabled') === 'true';
function hold(el) {
  el.setAttribute('aria-disabled', 'true');
  return () => el.removeAttribute('aria-disabled');
}
function guard(el) {
  el.addEventListener('click', e => { if (held(el)) e.preventDefault(); });
  return el;
}

/** A switch that was just flipped gives a small spring: it squashes toward the knob's side
 *  and settles (transform only, on the input itself). */
function springSwitch(input) {
  if (reducedMotion() || typeof input.animate !== 'function') return;
  input.animate([
    { transform: 'scale(1)' },
    { transform: 'scale(1.14, .86)', offset: 0.3 },
    { transform: 'scale(.97, 1.04)', offset: 0.62 },
    { transform: 'scale(1)' },
  ], { duration: 460, easing: EASE.out });
}

/** New words in a small status slot arrive with a short spring from below. */
function popText(el) {
  if (reducedMotion() || typeof el.animate !== 'function') return;
  el.animate([{ opacity: 0, transform: 'translateY(6px) scale(.9)' }, { opacity: 1, transform: 'none' }],
    { duration: 320, easing: EASE.spring });
}

/** Re-render inside `box` and put keyboard focus back on the control with the same data-focus. */
function keepFocus(box, fallback, fn) {
  const active = document.activeElement;
  const key = active && box.contains(active) ? active.dataset.focus : null;
  fn();
  if (!key) return;
  const again = box.querySelector(`[data-focus="${CSS.escape(key)}"]`);
  const target = again && !again.disabled ? again : typeof fallback === 'function' ? fallback() : fallback;
  if (target) target.focus({ preventScroll: true });
}

export function mount(root) {
  setTitle('Watchlist');
  let alive = true;
  let rules = null; // null while loading
  let alerts = null;
  let rulesError = null;
  let alertsError = null;
  let listCount = null;
  const cameraNames = new Map();
  const dialogs = new Set();
  const timers = new Set();
  const offs = [];
  let rulesSeq = 0;
  let alertsSeq = 0;
  const life = new AbortController(); // leaving the page aborts the loads in flight
  const opts = { signal: life.signal };

  const later = (fn, ms) => { const t = setTimeout(() => { timers.delete(t); fn(); }, ms); timers.add(t); };

  // What the last paint showed, so the next one animates only what changed.
  let rulesPainted = false; // the rules have been shown once (their reveal has played)
  let addedId = null; // the rule just added or turned back on here: it flips in
  const hitsShown = new Map(); // rule id -> hits last shown: a rising count rolls
  let alertsSeen = null; // alert ids last shown (null until the first paint)
  let openShown = new Set(); // ids of the alerts last shown open
  let openCountShown = 0;

  // ---- add form ----------------------------------------------------------------------
  const ids = { pattern: uid('wl-pattern'), label: uid('wl-label'), hint: uid('wl-hint'), err: uid('wl-err'),
    fuzzyHint: uid('wl-fuzzy'), unlistedHint: uid('wl-unl') };
  const patternInput = h('input', {
    id: ids.pattern, class: 'wl-plate-input', type: 'text', name: 'pattern', autocomplete: 'off', spellcheck: 'false',
    autocapitalize: 'characters', maxlength: 16, placeholder: 'AXJL*', 'aria-describedby': `${ids.hint} ${ids.err}`,
    'data-focus': 'pattern',
  });
  const labelInput = h('input', {
    id: ids.label, type: 'text', name: 'label', maxlength: 80, autocomplete: 'off',
    placeholder: 'Who it is, like Neighbour’s van',
  });
  const fuzzyInput = h('input', { type: 'checkbox', role: 'switch', name: 'fuzzy', checked: true, 'aria-describedby': ids.fuzzyHint });
  const patternError = h('p', { class: 'error', id: ids.err, role: 'alert' });
  fuzzyInput.addEventListener('change', () => springSwitch(fuzzyInput));
  const formStatus = h('p', { class: 'wl-form-status', role: 'status' });
  const addBtn = h('button', { type: 'submit', class: 'btn primary' }, icon('watch'), 'Add to watchlist');

  function setPatternError(msg) {
    patternError.textContent = msg || '';
    if (msg) patternInput.setAttribute('aria-invalid', 'true');
    else patternInput.removeAttribute('aria-invalid');
  }

  patternInput.addEventListener('input', () => {
    const { selectionStart: s, selectionEnd: e } = patternInput;
    const up = patternInput.value.toUpperCase();
    if (up !== patternInput.value) {
      patternInput.value = up;
      try { patternInput.setSelectionRange(s, e); } catch { /* not a text selection */ }
    }
    setPatternError('');
    formStatus.textContent = '';
  });

  async function onAdd(e) {
    e.preventDefault();
    const key = patternKey(patternInput.value);
    if (!key.replace(/[*?]/g, '')) {
      setPatternError('Enter a plate, or a pattern with at least one letter or digit.');
      patternInput.focus();
      return;
    }
    // One rule per pattern: a watched one says so, and a paused one is turned back on with
    // this label and lookalike choice (the server does the same for a duplicate it is sent).
    const existing = (rules || []).find(r => r.pattern === key) || null;
    if (existing && existing.active) {
      setPatternError(`Already watching ${shown(existing)}.`);
      patternInput.focus();
      return;
    }
    addBtn.disabled = true;
    try {
      const rule = await saveWatch({ pattern: key, label: labelInput.value.trim(), fuzzy: fuzzyInput.checked, rule: existing });
      if (!alive) return;
      rules = [rule, ...(rules || []).filter(r => r.id !== rule.id)];
      rulesError = null;
      addedId = rule.id;
      renderRules();
      patternInput.value = '';
      labelInput.value = '';
      fuzzyInput.checked = true;
      setPatternError('');
      formStatus.textContent = existing ? `Watching ${shown(rule)} again.` : `Added ${shown(rule)} to your watchlist.`;
      popText(formStatus);
      patternInput.focus();
    } catch (err) {
      if (alive) { setPatternError(failed('The rule', 'save', err)); patternInput.focus(); }
    } finally {
      addBtn.disabled = false;
    }
  }

  // The blank plate sits under a streetlight: it glows brighter while you type on it, and
  // catches the light (a glint) as you come to it, unless it is showing a problem.
  const plateFrame = h('span', { class: 'wl-plate-frame' },
    h('span', { class: 'wl-plate-light', 'aria-hidden': 'true' }), patternInput);
  patternInput.addEventListener('focus', () => {
    if (patternInput.getAttribute('aria-invalid') !== 'true') glint(plateFrame);
  });

  const form = h('form', { class: 'panel wl-add', novalidate: true, onSubmit: onAdd, 'aria-labelledby': 'wl-add-title' },
    h('h2', { id: 'wl-add-title' }, 'Watch a plate'),
    h('div', { class: 'field' },
      h('label', { for: ids.pattern }, 'Plate or pattern'),
      plateFrame,
      h('p', { class: 'hint', id: ids.hint }, 'Use * for any run of characters and ? for one, like AXJL*.'),
      patternError),
    h('div', { class: 'field' },
      h('label', { for: ids.label }, 'Label'),
      labelInput),
    h('div', { class: 'wl-fuzzy' },
      h('label', { class: 'switch' }, fuzzyInput, h('span', null, 'Also alert on lookalike reads')),
      h('p', { class: 'hint', id: ids.fuzzyHint },
        'A read one lookalike character away, like 0 for O or 8 for B, alerts as a possible match.')),
    h('div', { class: 'wl-add-foot' }, addBtn, formStatus));

  // ---- "not on my list" --------------------------------------------------------------
  const unlistedInput = guard(h('input', {
    type: 'checkbox', role: 'switch', disabled: true, 'aria-describedby': ids.unlistedHint, 'data-focus': 'unlisted',
  }));
  let unlistedConfirmed = null; // the server's value as last seen
  const unlistedSaved = h('span', { class: 'wl-saved', role: 'status' });
  const unlistedError = h('p', { class: 'error', role: 'alert' });
  const unlistedNote = h('p', { class: 'hint wl-note' });

  function renderUnlistedNote() {
    unlistedNote.replaceChildren();
    if (listCount === 0) {
      unlistedNote.append('Your plate list is empty, so every read would alert. ',
        h('a', { href: '/settings' }, 'Add a plate list in Settings'), '.');
    }
    unlistedNote.hidden = listCount !== 0;
  }

  unlistedInput.addEventListener('change', async () => {
    const want = unlistedInput.checked;
    const release = hold(unlistedInput);
    springSwitch(unlistedInput);
    unlistedError.textContent = '';
    unlistedSaved.replaceChildren();
    try {
      const r = await send('PATCH', '/api/settings', { alert_unlisted: want });
      if (!alive) return;
      unlistedConfirmed = !!(r && r.settings && r.settings.alert_unlisted);
      unlistedSaved.replaceChildren(icon('check'), 'Saved');
      popText(unlistedSaved);
      later(() => unlistedSaved.replaceChildren(), 2500);
    } catch (err) {
      if (!alive) return;
      if (unlistedConfirmed === null) unlistedConfirmed = !want;
      unlistedError.textContent = failed('This setting', 'save', err);
    } finally {
      release();
    }
    unlistedInput.checked = unlistedConfirmed;
  });

  const unlistedPanel = h('section', { class: 'panel wl-unlisted', 'aria-label': 'Plates not on your list' },
    h('div', { class: 'wl-unlisted-row' },
      h('label', { class: 'switch' }, unlistedInput, h('span', null, 'Alert on any plate not on my list')),
      unlistedSaved),
    h('p', { class: 'hint', id: ids.unlistedHint }, 'For a lot where only listed vehicles belong.'),
    unlistedNote, unlistedError);
  unlistedNote.hidden = true;

  // ---- rules table -------------------------------------------------------------------
  const rulesCount = h('span', { class: 'wl-count' });
  const rulesBody = h('div', { class: 'wl-rules-body' }, h('p', { class: 'muted' }, 'Loading your watchlist…'));
  const rulesSection = h('section', { class: 'wl-rules', 'aria-labelledby': 'wl-rules-title' },
    h('div', { class: 'wl-head' }, h('h2', { id: 'wl-rules-title' }, 'Watched plates'), rulesCount),
    rulesBody);

  async function patchRule(rule, field, input, onText) {
    const want = input.checked;
    const release = hold(input);
    try {
      const updated = await send('PATCH', `/api/watchlist/${rule.id}`, { [field]: want });
      if (!alive) return;
      Object.assign(rule, updated);
    } catch (err) {
      if (!alive) return;
      toast(failed(`The rule for ${shown(rule)}`, 'save', err), { kind: 'error' });
    } finally {
      release();
    }
    // Success or not, the switch shows what the server holds (the rule as last confirmed).
    input.checked = !!rule[field];
    onText();
  }

  function toggleCell(rule, field, onWord, offWord, name) {
    const text = h('span', { class: 'wl-toggle-text' });
    const input = guard(h('input', {
      type: 'checkbox', role: 'switch', checked: !!rule[field], 'aria-label': `${name} for ${shown(rule)}`,
      'data-focus': `${field}-${rule.id}`,
    }));
    const setText = () => {
      const word = rule[field] ? onWord : offWord;
      const changed = text.textContent !== '' && text.textContent !== word;
      text.textContent = word;
      if (!changed) return;
      popText(text);
      if (field !== 'active') return;
      const row = input.closest('tr');
      row?.classList.toggle('is-paused', !rule.active);
      // Watching again: the plate catches the light. Paused: it dims (CSS).
      const chip = rule.active && row ? row.querySelector('.wl-pattern-cell .plate') : null;
      if (chip) glint(chip, { delay: 120 });
    };
    input.addEventListener('change', () => {
      springSwitch(input);
      patchRule(rule, field, input, setText);
    });
    setText();
    return h('label', { class: 'switch wl-toggle' }, input, text);
  }

  function confirmDelete(rule) {
    const d = dialog({
      title: 'Delete this rule?',
      body: [
        h('div', { class: 'wl-dialog-rule' }, patternView(shown(rule), 'md'), rule.label ? h('span', null, rule.label) : null),
        h('p', null, 'platescan stops alerting on it. Past alerts stay in the history.'),
      ],
      actions: [
        { label: 'Cancel' },
        {
          label: 'Delete rule', kind: 'danger', icon: 'trash', failed: ['Deleting the rule', 'work'],
          fn: async ({ close }) => {
            await send('DELETE', `/api/watchlist/${rule.id}`);
            if (!alive) return;
            // Focus moves to the next rule's delete button, or to the form when none is left.
            const idx = rules.findIndex(r => r.id === rule.id);
            rules = rules.filter(r => r.id !== rule.id);
            const next = rules[Math.min(idx, rules.length - 1)];
            renderRules();
            close();
            const target = next ? rulesBody.querySelector(`[data-focus="delete-${next.id}"]`) : patternInput;
            (target || patternInput).focus();
            toast(`Deleted the rule for ${shown(rule)}.`, { kind: 'ok' });
          },
        },
      ],
      onClose: () => dialogs.delete(d),
    });
    dialogs.add(d);
  }

  function ruleRow(rule) {
    const del = h('button', {
      type: 'button', class: 'icon-btn sm wl-delete', 'aria-label': `Delete the rule for ${shown(rule)}`,
      title: 'Delete rule', 'data-focus': `delete-${rule.id}`,
    }, icon('trash'));
    del.addEventListener('click', () => confirmDelete(rule));
    const hits = Number(rule.hits) || 0;
    const row = h('tr', { class: rule.active ? null : 'is-paused', 'data-id': rule.id },
      h('td', { class: 'wl-pattern-cell' }, patternView(shown(rule))),
      h('td', { class: 'wrap wl-label' }, rule.label ? rule.label : h('span', { class: 'muted' }, 'No label')),
      h('td', { class: 'wl-fuzzy-cell', 'data-label': 'Lookalikes' }, toggleCell(rule, 'fuzzy', 'On', 'Off', 'Lookalike reads')),
      h('td', { class: 'wl-active-cell', 'data-label': 'Active' }, toggleCell(rule, 'active', 'Watching', 'Paused', 'Active')),
      h('td', { class: 'num wl-hits', 'data-label': 'Hits' }, hits ? String(hits) : h('span', { class: 'muted' }, '0')),
      h('td', { class: 'wl-last', 'data-label': 'Last hit' }, rule.last_hit
        ? h('time', { title: fmtTime(rule.last_hit) }, timeAgo(rule.last_hit))
        : h('span', { class: 'muted' }, 'Never')),
      h('td', { class: 'wl-actions' }, del));
    return row;
  }

  function renderRules() {
    keepFocus(rulesBody, patternInput, () => {
      if (rules === null && rulesError) {
        rulesCount.textContent = '';
        rulesBody.replaceChildren(h('div', { class: 'wl-error' },
          h('p', null, failed('Your watchlist', 'load', rulesError)),
          h('button', { type: 'button', class: 'btn sm', onClick: loadRules }, 'Try again')));
        return;
      }
      if (rules === null) return;
      rulesCount.textContent = rules.length ? String(rules.length) : '';
      if (!rules.length) {
        rulesBody.replaceChildren(emptyState({
          icon: 'watch', title: 'No plates watched', level: 3,
          body: 'Add a plate, or a pattern like AXJL*, to hear about it the moment it is read.',
        }));
        return;
      }
      rulesBody.replaceChildren(h('div', { class: 'table-wrap' },
        h('table', { class: 'table wl-table' },
          h('thead', null, h('tr', null,
            h('th', { scope: 'col' }, 'Plate or pattern'),
            h('th', { scope: 'col' }, 'Label'),
            h('th', { scope: 'col' }, 'Lookalikes'),
            h('th', { scope: 'col' }, 'Active'),
            h('th', { scope: 'col', class: 'num' }, 'Hits'),
            h('th', { scope: 'col' }, 'Last hit'),
            h('th', { scope: 'col' }, h('span', { class: 'sr-only' }, 'Delete')))),
          h('tbody', null, rules.map(ruleRow)))));
    });
    animateRules();
  }

  /** After a paint: the first time, the rules reveal one after another. Later, a rule just
   *  added flips in with a green pulse, and a rule whose hits went up rolls its count. */
  function animateRules() {
    const rows = [...rulesBody.querySelectorAll('tbody tr[data-id]')];
    const byId = id => rows.find(r => r.dataset.id === String(id));
    if (!rules || !rules.length) { rulesPainted = rulesPainted || rules !== null; addedId = null; return; }
    if (!rulesPainted) {
      rulesPainted = true;
      reveal(rows, null, { stagger: 40, max: 10 });
    } else if (addedId !== null) {
      const row = byId(addedId);
      if (row) {
        reveal(row, null, { duration: 360 });
        const chip = row.querySelector('.wl-pattern-cell .plate');
        if (chip) flipIn(chip, { delay: 60, stagger: 40, ticks: false });
        pulse(row, { tone: 'var(--go)', times: 1 });
      }
    }
    addedId = null;
    for (const rule of rules) {
      const hits = Number(rule.hits) || 0;
      const was = hitsShown.get(rule.id);
      hitsShown.set(rule.id, hits);
      if (was === undefined || hits <= was) continue;
      const cell = byId(rule.id)?.querySelector('.wl-hits');
      if (cell) countUp(cell, hits, { from: was, duration: 600 });
    }
  }

  async function loadRules() {
    const mine = ++rulesSeq;
    try {
      const list = await get('/api/watchlist', null, opts);
      if (!alive || mine !== rulesSeq) return;
      rules = Array.isArray(list) ? list : [];
      rulesError = null;
    } catch (err) {
      if (!alive || mine !== rulesSeq) return;
      rulesError = err;
      if (rules !== null) { toast(failed('The watchlist', 'refresh', err), { kind: 'error' }); return; }
    }
    renderRules();
  }

  // ---- alert history -----------------------------------------------------------------
  const openCount = h('span', { class: 'wl-count wl-open' });
  const dismissAllBtn = h('button', { type: 'button', class: 'btn sm', disabled: true, 'data-focus': 'dismiss-all' },
    icon('check'), 'Dismiss all');
  const alertsBody = h('div', { class: 'wl-alerts-body' }, h('p', { class: 'muted' }, 'Loading alerts…'));
  const historyTitle = h('h2', { id: 'wl-history-title', tabindex: -1 }, 'Alert history');
  const alertsSection = h('section', { class: 'wl-history', 'aria-labelledby': 'wl-history-title' },
    h('div', { class: 'wl-head' }, historyTitle, openCount,
      h('div', { class: 'wl-head-actions' }, dismissAllBtn)),
    alertsBody);

  async function ack(id) {
    const body = id === undefined ? {} : { id };
    try {
      await send('POST', '/api/alerts/ack', body);
      if (!alive || !alerts) return;
      for (const a of alerts) if (id === undefined || a.id === id) a.acked = true;
      renderAlerts();
    } catch (err) {
      if (alive) toast(failed(id === undefined ? 'Dismissing the alerts' : 'Dismissing the alert', 'work', err), { kind: 'error' });
    }
  }

  dismissAllBtn.addEventListener('click', () => ack(undefined));

  function alertRow(a) {
    // The reason's own words; a lookalike read (a possible match) is amber, other alerts red.
    const reason = REASONS[a.reason]
      ? { text: REASONS[a.reason], tone: isPossible(a.reason) ? 'amber' : 'stop' }
      : { text: a.reason || 'Alert', tone: 'fog' };
    const display = a.display || a.plate || '';
    const seen = a.created_at || a.first_seen;
    const label = a.label || (a.watch_id !== null && a.watch_id !== undefined && !a.pattern ? 'Deleted rule' : null);
    const info = [];
    if (a.pattern) {
      const rule = (rules || []).find(r => r.pattern === a.pattern);
      info.push(['Rule', rule ? shown(rule) : a.pattern]);
    }
    info.push(whereOf(a, cameraNames));
    // An open alert glows like a tail light on its left edge: red, or amber for a possible match.
    return h('li', { class: ['wl-alert', a.acked ? 'is-dismissed' : 'is-open', `tone-${reason.tone}`], 'data-id': a.id },
      a.crop_url
        ? h('img', { class: 'wl-crop', src: a.crop_url, alt: `Photo of plate ${display}`, loading: 'lazy', decoding: 'async' })
        : h('span', { class: 'wl-crop is-empty', 'aria-hidden': 'true' }, icon('plates')),
      h('div', { class: 'wl-alert-plate' },
        readChip({
          display, read: a.read, chars: a.chars, match: a.match_kind, corrected: a.corrected, size: 'sm',
          href: a.plate ? plateHref(a.plate) : undefined,
        })),
      h('div', { class: 'wl-alert-what' },
        h('div', { class: 'wl-alert-title' },
          h('span', { class: `badge ${reason.tone}` }, reason.text),
          label ? h('strong', null, label) : null),
        pairs(info)),
      h('div', { class: 'wl-alert-when' },
        h('time', { title: timeAgo(seen) }, fmtTime(seen)),
        a.acked ? h('span', { class: 'wl-state muted' }, 'Dismissed')
          : h('span', { class: 'wl-state is-open' }, h('span', { class: 'dot stop' }), 'Open')),
      h('div', { class: 'wl-alert-act' },
        a.acked ? null : h('button', {
          type: 'button', class: 'btn sm', 'data-focus': `ack-${a.id}`, onClick: () => ack(a.id),
          'aria-label': `Dismiss the alert for ${display}`,
        }, 'Dismiss')));
  }

  function renderAlerts() {
    // A dismissed row loses its button: focus the next open alert, else the section title.
    const nextFocus = () => alertsBody.querySelector('[data-focus^="ack-"]') || historyTitle;
    keepFocus(alertsSection, nextFocus, () => {
      if (alerts === null && alertsError) {
        showOpenCount(0);
        dismissAllBtn.disabled = true;
        dismissAllBtn.hidden = true;
        alertsBody.replaceChildren(h('div', { class: 'wl-error' },
          h('p', null, failed('Alerts', 'load', alertsError)),
          h('button', { type: 'button', class: 'btn sm', onClick: loadAlerts }, 'Try again')));
        return;
      }
      if (alerts === null) return;
      const open = alerts.filter(a => !a.acked).length;
      showOpenCount(open);
      dismissAllBtn.disabled = open === 0;
      dismissAllBtn.hidden = alerts.length === 0;
      if (!alerts.length) {
        alertsBody.replaceChildren(emptyState({
          icon: 'bell', title: 'No alerts yet', level: 3,
          body: 'When a watched plate is read, the alert shows here with its photo.',
        }));
        return;
      }
      alertsBody.replaceChildren(h('ul', { class: 'wl-alerts' }, alerts.map(alertRow)));
      if (alerts.length >= ALERT_LIMIT) alertsBody.append(h('p', { class: 'hint wl-more' }, `Showing the latest ${ALERT_LIMIT} alerts.`));
    });
    animateAlerts();
  }

  /** "3 open" as a tail-light pill: the number rolls when it changes, and bumps when it rises. */
  function showOpenCount(open) {
    const was = openCountShown;
    openCountShown = open;
    if (!open) { openCount.replaceChildren(); return; }
    const text = n => `${n} open`;
    if (!was || was === open) { openCount.textContent = text(open); return; }
    countUp(openCount, open, { from: was, duration: 500, format: text });
    if (open > was) pulse(openCount, { times: 1 });
  }

  /** After a paint: the first time, the alerts reveal one after another. Later, an alert that
   *  was not there before rises in, its plate flips and it pulses red (amber for a possible
   *  match); an alert just dismissed puts its tail light out. */
  function animateAlerts() {
    const list = alerts || [];
    const rows = [...alertsBody.querySelectorAll('.wl-alert[data-id]')];
    const rowOf = id => rows.find(r => r.dataset.id === String(id));
    const first = alertsSeen === null;
    const seen = alertsSeen || new Set();
    alertsSeen = new Set(list.map(a => a.id));
    const wasOpen = openShown;
    openShown = new Set(list.filter(a => !a.acked).map(a => a.id));
    if (alerts === null) { alertsSeen = null; return; }
    if (first) {
      reveal(rows, null, { stagger: 35, max: 10 });
      return;
    }
    const fresh = list.filter(a => !seen.has(a.id) && rowOf(a.id));
    fresh.slice(0, ARRIVE_FULL).forEach((a, i) => {
      const row = rowOf(a.id);
      const delay = i * 60; // the fifth starts at 240 ms and has risen by 600 ms
      reveal(row, null, { delay, duration: 360 });
      const chip = row.querySelector('.wl-alert-plate .plate');
      if (chip) flipIn(chip, { delay: delay + 40, stagger: 30 });
      if (i < ARRIVE_PULSE && !a.acked) later(() => arrivalPulse(a), delay + 300);
    });
    // The rest fade in together, at once.
    if (fresh.length > ARRIVE_FULL && !reducedMotion()) {
      for (const a of fresh.slice(ARRIVE_FULL)) {
        const row = rowOf(a.id);
        if (typeof row.animate === 'function') row.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 300, easing: EASE.out });
      }
    }
    for (const a of list) if (a.acked && wasOpen.has(a.id)) lightOut(rowOf(a.id));
  }

  /** A new alert asks for a look: its row glows from the inside in its tail-light colour
   *  (red, or amber for a possible match), staying within the list's rounded shape, and its
   *  reason badge pulses (motion.js pulse). The row is looked up when this runs, so a
   *  re-render in the meantime (another refresh, a dismissal) still gets the pulse. */
  function arrivalPulse(a) {
    if (reducedMotion()) return;
    const row = alertsBody.querySelector(`.wl-alert[data-id="${CSS.escape(String(a.id))}"]`);
    if (!row || !row.classList.contains('is-open') || typeof row.animate !== 'function') return;
    const tone = isPossible(a.reason) ? 'var(--amber)' : 'var(--stop)';
    const glow = h('span', { class: 'wl-flash', 'aria-hidden': 'true' });
    row.append(glow);
    glow.animate([{ opacity: 0 }, { opacity: 1, offset: 0.3 }, { opacity: 0 }], { duration: 900, iterations: 2, easing: EASE.inOut })
      .finished.then(() => glow.remove(), () => glow.remove());
    const badge = row.querySelector('.wl-alert-title .badge');
    if (badge) pulse(badge, { tone });
  }

  /** A dismissed alert's tail light fades and shrinks away (a temporary copy of the edge). */
  function lightOut(row) {
    if (!row || reducedMotion() || typeof row.animate !== 'function') return;
    const edge = h('span', { class: 'wl-edge-out', 'aria-hidden': 'true' });
    row.prepend(edge);
    edge.animate([{ opacity: 1, transform: 'scaleY(1)' }, { opacity: 0, transform: 'scaleY(.2)' }],
      { duration: 420, easing: EASE.out, fill: 'forwards' })
      .finished.then(() => edge.remove(), () => edge.remove());
  }

  async function loadAlerts() {
    const mine = ++alertsSeq;
    try {
      const list = await get('/api/alerts', null, opts);
      if (!alive || mine !== alertsSeq) return;
      alerts = Array.isArray(list) ? list : [];
      alertsError = null;
    } catch (err) {
      if (!alive || mine !== alertsSeq) return;
      alertsError = err;
      if (alerts !== null) { toast(failed('Alerts', 'refresh', err), { kind: 'error' }); return; }
    }
    renderAlerts();
  }

  // Loaded with the page; the alert rows are redrawn with the names only when one needs them.
  async function loadCameras() {
    try {
      const cams = await get('/api/cameras', null, opts);
      if (!alive) return;
      for (const c of Array.isArray(cams) ? cams : []) cameraNames.set(c.id, c.name);
      if ((alerts || []).some(a => a.camera_id !== null && a.camera_id !== undefined)) renderAlerts();
    } catch { /* keep "Camera <id>" */ }
  }

  // ---- settings and list (for the "not on my list" switch) ---------------------------
  async function loadSettings() {
    try {
      const r = await get('/api/settings', null, opts);
      if (!alive || !r || !r.settings) return;
      unlistedConfirmed = !!r.settings.alert_unlisted;
      if (!held(unlistedInput) && (document.activeElement !== unlistedInput || unlistedInput.disabled)) {
        unlistedInput.checked = unlistedConfirmed;
      }
      unlistedInput.disabled = false;
    } catch (err) {
      if (alive && unlistedInput.disabled) unlistedError.textContent = failed('This setting', 'load', err);
    }
  }

  async function loadList() {
    try {
      const r = await get('/api/list', null, opts);
      if (!alive) return;
      listCount = Number(r && r.count) || 0;
      renderUnlistedNote();
    } catch { /* the note is optional */ }
  }

  // ---- layout, live updates, cleanup -------------------------------------------------
  // Wide: the form stands in its own column beside the rules and the history. Narrow: one
  // column, in reading order.
  root.append(h('div', { class: 'v-watchlist' }, h('div', { class: 'wl-layout' },
    h('div', { class: 'wl-side' }, form, unlistedPanel),
    rulesSection,
    alertsSection)));

  loadRules();
  loadAlerts();
  loadCameras();
  loadSettings();
  loadList();

  const refreshAlerts = debounce(() => { loadAlerts(); loadRules(); }, 250);
  const refreshSettings = debounce(loadSettings, 250);
  offs.push(
    bus.on('alert', data => { if (data && !data.test) refreshAlerts(); }),
    bus.on('alerts.ack', () => refreshAlerts()),
    bus.on('data.cleared', () => refreshAlerts()),
    bus.on('settings', () => refreshSettings()),
    bus.on('list', () => loadList()),
    bus.on('connection', s => { if (s && s.online) { refreshAlerts(); refreshSettings(); loadList(); } }),
  );

  return () => {
    alive = false;
    life.abort();
    offs.forEach(off => off());
    refreshAlerts.cancel();
    refreshSettings.cancel();
    timers.forEach(clearTimeout);
    timers.clear();
    dialogs.forEach(d => d.close());
    dialogs.clear();
  };
}

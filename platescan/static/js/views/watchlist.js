// Watchlist: the plates and patterns to hear about, the "not on my list" alarm, and the
// history of every alert with its photo.
//
// Laid out like Reminders and System Settings: you type onto a blank plate; the rules are an
// inset grouped list with iOS switches; the alert history is a grouped list where an open
// alert carries a status dot (red, orange for a possible match), like an unread message.
// Motion answers what changed: the rules fade in on arrival, a new rule fades in with a soft
// tint, a new alert rises and tints once, and the counts roll.
import { get, send } from '../api.js';
import { bus, setTitle } from '../app.js';
import { canOperate, isAdmin } from '../session.js';
import { EASE, countUp, flipIn, pulse, reducedMotion, reveal, sequence } from '../motion.js';
import {
  OUTCOMES, REASONS, ackAlert, add, confirmDismissAll, debounce, dialog, emptyState, failed, fmtTime, h, icon, isPossible, pairs, plateChip, plateHref, readChip, roleNote, saveWatch,
  outcomeChoice, outcomeLine, timeAgo, toast, uid, verifyNotice, whereOf,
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

/** New words in a small status slot fade in. */
function popText(el) {
  if (reducedMotion() || typeof el.animate !== 'function') return;
  el.animate([{ opacity: 0, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }],
    { duration: 200, easing: EASE.out });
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
  // Viewers see the list and the alerts; operators add, change and dismiss; only an
  // administrator turns the unlisted-plate alert on or off (it is a setting).
  const operate = canOperate();
  const admin = isAdmin();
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
  const fuzzyId = uid('wl-fz');
  const fuzzyInput = h('input', {
    id: fuzzyId, type: 'checkbox', role: 'switch', name: 'fuzzy', checked: true, 'aria-describedby': ids.fuzzyHint,
  });
  const patternError = h('p', { class: 'error', id: ids.err, role: 'alert' });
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

  // The blank plate you type onto, with the plate's rivets.
  const plateFrame = h('span', { class: 'wl-plate-frame' }, patternInput);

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
    h('div', { class: 'wl-switch-row wl-fuzzy' },
      h('div', { class: 'wl-switch-text' },
        h('label', { for: fuzzyId }, 'Also alert on lookalike reads'),
        h('p', { class: 'hint', id: ids.fuzzyHint },
          'A read one lookalike character away, like 0 for O or 8 for B, alerts as a possible match.')),
      h('span', { class: 'switch' }, fuzzyInput)),
    h('div', { class: 'wl-add-foot' }, addBtn, formStatus));

  // ---- "not on my list" --------------------------------------------------------------
  const unlistedId = uid('wl-unl-sw');
  const unlistedInput = guard(h('input', {
    id: unlistedId, type: 'checkbox', role: 'switch', disabled: true, 'aria-describedby': ids.unlistedHint, 'data-focus': 'unlisted',
  }));
  let unlistedConfirmed = null; // the server's value as last seen
  const unlistedSaved = h('span', { class: 'wl-saved', role: 'status' });
  const unlistedError = h('p', { class: 'error', role: 'alert' });
  const unlistedNote = h('p', { class: 'hint wl-note' });

  function renderUnlistedNote() {
    unlistedNote.replaceChildren();
    if (listCount === 0) {
      add(unlistedNote, 'Your plate list is empty, so every read would alert.',
        admin ? [' ', h('a', { href: '/settings' }, 'Add a plate list in Settings'), '.'] : null);
    }
    unlistedNote.hidden = listCount !== 0;
  }

  unlistedInput.addEventListener('change', async () => {
    const want = unlistedInput.checked;
    const release = hold(unlistedInput);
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
    h('div', { class: 'wl-switch-row' },
      h('div', { class: 'wl-switch-text' },
        h('div', { class: 'wl-label-line' },
          h('label', { for: unlistedId }, 'Alert on any plate not on my list'), unlistedSaved),
        h('p', { class: 'hint', id: ids.unlistedHint }, 'For a lot where only listed vehicles belong.')),
      h('span', { class: 'switch' }, unlistedInput)),
    admin ? null : roleNote('Only an administrator can change this.'),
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

  /** A labelled switch in a rule's row. `words` gives the caption for on and off (the same
   *  word twice for a caption that only names the switch). */
  function toggleCell(rule, field, [onWord, offWord], name) { // name(rule): the switch's accessible name
    const text = h('span', { class: 'wl-toggle-text', 'aria-hidden': 'true' });
    const input = guard(h('input', {
      type: 'checkbox', role: 'switch', checked: !!rule[field], 'aria-label': name(rule),
      'data-focus': `${field}-${rule.id}`, disabled: !operate,
    }));
    const setText = () => {
      const word = rule[field] ? onWord : offWord;
      const changed = text.textContent !== '' && text.textContent !== word;
      text.textContent = word;
      input.setAttribute('aria-label', name(rule)); // the name starts with the visible word
      if (field === 'active') input.closest('.wl-rule')?.classList.toggle('is-paused', !rule.active);
      if (changed) popText(text);
    };
    input.addEventListener('change', () => patchRule(rule, field, input, setText));
    setText();
    return h('label', { class: ['wl-toggle', `wl-${field}-cell`] }, text, h('span', { class: 'switch' }, input));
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

  const hitsText = n => `${n} ${n === 1 ? 'hit' : 'hits'}`;

  function ruleRow(rule) {
    const del = h('button', {
      type: 'button', class: 'icon-btn sm wl-delete', 'aria-label': `Delete the rule for ${shown(rule)}`,
      title: 'Delete rule', 'data-focus': `delete-${rule.id}`,
    }, icon('trash'));
    del.addEventListener('click', () => confirmDelete(rule));
    const hits = Number(rule.hits) || 0;
    const row = h('li', { class: ['wl-rule', rule.active ? null : 'is-paused'], 'data-id': rule.id },
      h('div', { class: 'wl-pattern-cell' }, patternView(shown(rule))),
      h('div', { class: 'wl-rule-text' },
        h('span', { class: ['wl-label', rule.label ? null : 'is-empty'] }, rule.label || 'No label'),
        h('span', { class: 'wl-meta' },
          hits ? h('span', { class: 'wl-hits' }, hitsText(hits)) : h('span', { class: 'wl-hits' }, 'No hits yet'),
          rule.last_hit ? [', last ', h('time', { title: fmtTime(rule.last_hit) }, timeAgo(rule.last_hit))] : null)),
      h('div', { class: 'wl-toggles' },
        toggleCell(rule, 'fuzzy', ['Lookalikes', 'Lookalikes'], r => `Lookalikes for ${shown(r)}`),
        toggleCell(rule, 'active', ['Watching', 'Paused'], r => `${r.active ? 'Watching' : 'Paused'} ${shown(r)}`)),
      operate ? h('div', { class: 'wl-actions' }, del) : null);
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
          body: operate ? 'Add a plate, or a pattern like AXJL*, to hear about it the moment it is read.'
            : 'When an operator watches a plate, it shows here with its hits.',
        }));
        return;
      }
      rulesBody.replaceChildren(h('ul', { class: 'wl-list wl-rule-list', 'aria-labelledby': 'wl-rules-title' }, rules.map(ruleRow)));
    });
    animateRules();
  }

  /** After a paint: the first time, the rules reveal one after another. Later, a rule just
   *  added fades in with a soft accent tint, and a rule whose hits went up rolls its count. */
  function animateRules() {
    const rows = [...rulesBody.querySelectorAll('.wl-rule[data-id]')];
    const byId = id => rows.find(r => r.dataset.id === String(id));
    if (!rules || !rules.length) { rulesPainted = rulesPainted || rules !== null; addedId = null; return; }
    if (!rulesPainted) {
      rulesPainted = true;
      reveal(rows, null, { stagger: 40, max: 10 });
    } else if (addedId !== null) {
      const row = byId(addedId);
      if (row) {
        const seq = sequence();
        reveal(row, null, { duration: 360, seq });
        const chip = row.querySelector('.wl-pattern-cell .plate');
        if (chip) flipIn(chip, { delay: 60, stagger: 40, ticks: false, seq });
        seq.play();
        pulse(row, { tone: 'var(--accent)' });
      }
    }
    addedId = null;
    for (const rule of rules) {
      const hits = Number(rule.hits) || 0;
      const was = hitsShown.get(rule.id);
      hitsShown.set(rule.id, hits);
      if (was === undefined || hits <= was || !was) continue;
      const cell = byId(rule.id)?.querySelector('.wl-hits');
      if (cell) countUp(cell, hits, { from: was, duration: 600, format: hitsText });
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
  const openCount = h('span', { class: 'badge red wl-open' });
  const dismissAllBtn = h('button', { type: 'button', class: 'btn sm', disabled: true, 'data-focus': 'dismiss-all' },
    'Dismiss all open');
  const alertsBody = h('div', { class: 'wl-alerts-body' }, h('p', { class: 'muted' }, 'Loading alerts…'));
  const historyTitle = h('h2', { id: 'wl-history-title', tabindex: -1 }, 'Alert history');
  const alertsSection = h('section', { class: 'wl-history', 'aria-labelledby': 'wl-history-title' },
    h('div', { class: 'wl-head' }, historyTitle, openCount,
      h('div', { class: 'wl-head-actions' }, dismissAllBtn)),
    alertsBody);

  // Answer one alert with what the person found.
  async function ack(id, outcome) {
    try {
      await ackAlert(id, outcome);
      if (!alive || !alerts) return;
      for (const a of alerts) if (a.id === id) Object.assign(a, { acked: true, outcome });
      renderAlerts();
      toast(OUTCOMES[outcome].done, { kind: 'ok' }); // the stream's alerts.ack reloads the list
    } catch (err) {
      if (alive) toast(failed('Answering the alert', 'work', err), { kind: 'error' });
    }
  }

  // Every open alert in the list, as "dismissed" (a bulk answer cannot say anyone checked
  // each photo), after asking. Only those shown: one arriving meanwhile stays open.
  dismissAllBtn.addEventListener('click', async () => {
    if (!alerts) return;
    const ids = alerts.filter(a => !a.acked).map(a => a.id);
    if (!ids.length) return;
    const r = await confirmDismissAll(ids); // errors are shown in the dialog
    if (!r || !alive || !alerts) return;
    const gone = new Set(ids);
    for (const a of alerts) if (gone.has(a.id)) Object.assign(a, { acked: true, outcome: 'dismissed' });
    renderAlerts();
    const n = Number.isFinite(Number(r.acked)) ? Number(r.acked) : ids.length;
    toast(n ? `Dismissed ${n === 1 ? '1 alert' : `${n} alerts`}.` : 'Those alerts were already answered.', { kind: 'ok' });
  });

  function answerControls(a, display) {
    const group = outcomeChoice({ display, onPick: outcome => ack(a.id, outcome) });
    for (const b of group.querySelectorAll('button')) b.dataset.focus = `ack-${a.id}-${b.dataset.outcome}`;
    return group;
  }

  function alertRow(a) {
    // The reason's own words; a lookalike read (a possible match) is orange, other alerts red.
    const reason = REASONS[a.reason]
      ? { text: REASONS[a.reason], tone: isPossible(a.reason) ? 'orange' : 'red' }
      : { text: a.reason || 'Alert', tone: 'neutral' };
    const display = a.display || a.plate || '';
    const seen = a.created_at || a.first_seen;
    const label = a.label || (a.watch_id !== null && a.watch_id !== undefined && !a.pattern ? 'Deleted rule' : null);
    const info = [];
    if (a.pattern) {
      const rule = (rules || []).find(r => r.pattern === a.pattern);
      info.push(['Rule', rule ? shown(rule) : a.pattern]);
    }
    info.push(whereOf(a, cameraNames));
    // An open alert carries a status dot, like an unread message: red, or orange for a
    // possible match. The word under the time says it too.
    return h('li', { class: ['wl-alert', a.acked ? 'is-dismissed' : 'is-open', `tone-${reason.tone}`], 'data-id': a.id },
      h('span', { class: 'wl-unread', 'aria-hidden': 'true' }),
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
        pairs(info),
        // Open: the unverified-read notice beside the photo, and the three answers.
        // Answered: what was found, by whom and when.
        a.acked ? outcomeLine(a) : verifyNotice(a.notice, { compact: true }),
        a.acked || !operate ? null : answerControls(a, display)),
      h('div', { class: 'wl-alert-when' },
        h('time', { title: timeAgo(seen) }, fmtTime(seen)),
        a.acked ? h('span', { class: 'wl-state' }, 'Answered')
          : h('span', { class: 'wl-state is-open' }, 'Open')),
      h('div', { class: 'wl-alert-act' }));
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
      dismissAllBtn.hidden = alerts.length === 0 || !operate;
      if (!alerts.length) {
        alertsBody.replaceChildren(emptyState({
          icon: 'bell', title: 'No alerts yet', level: 3,
          body: 'When a watched plate is read, the alert shows here with its photo.',
        }));
        return;
      }
      alertsBody.replaceChildren(h('ul', { class: 'wl-list wl-alerts', 'aria-labelledby': 'wl-history-title' }, alerts.map(alertRow)));
      if (alerts.length >= ALERT_LIMIT) alertsBody.append(h('p', { class: 'hint wl-more' }, `Showing the latest ${ALERT_LIMIT} alerts.`));
    });
    animateAlerts();
  }

  /** "3 open" as a red badge: the number rolls when it changes, and bumps when it rises. */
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
   *  was not there before rises in, its plate fades in and the row tints once (red, or orange
   *  for a possible match). */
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
    const seq = sequence(); // the rows and their flips start as one moment
    fresh.slice(0, ARRIVE_FULL).forEach((a, i) => {
      const row = rowOf(a.id);
      const delay = i * 60; // the fifth starts at 240 ms and has risen by 600 ms
      reveal(row, null, { delay, duration: 360, seq });
      const chip = row.querySelector('.wl-alert-plate .plate');
      if (chip) flipIn(chip, { delay: delay + 40, stagger: 30, seq });
      if (i < ARRIVE_PULSE && !a.acked) later(() => arrivalPulse(a), delay + 200);
    });
    seq.play();
    // The rest fade in together, at once.
    if (fresh.length > ARRIVE_FULL && !reducedMotion()) {
      for (const a of fresh.slice(ARRIVE_FULL)) {
        const row = rowOf(a.id);
        if (typeof row.animate === 'function') row.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 300, easing: EASE.out });
      }
    }
    for (const a of list) if (a.acked && wasOpen.has(a.id)) dotOut(rowOf(a.id));
  }

  /** A new alert asks for a look: its row tints once in its status colour (red, or orange
   *  for a possible match). The row is looked up when this runs, so a re-render in the
   *  meantime (another refresh, a dismissal) still gets it. */
  function arrivalPulse(a) {
    if (reducedMotion()) return;
    const row = alertsBody.querySelector(`.wl-alert[data-id="${CSS.escape(String(a.id))}"]`);
    if (!row || !row.classList.contains('is-open')) return;
    pulse(row, { tone: isPossible(a.reason) ? 'var(--orange)' : 'var(--red)' });
  }

  /** A dismissed alert's status dot fades away (a temporary copy of it). */
  function dotOut(row) {
    const slot = row && row.querySelector('.wl-unread');
    if (!slot || reducedMotion() || typeof slot.animate !== 'function') return;
    const dot = h('span', { class: 'wl-unread-out', 'aria-hidden': 'true' });
    slot.append(dot);
    dot.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.5)' }],
      { duration: 300, easing: EASE.out, fill: 'forwards' })
      .finished.then(() => dot.remove(), () => dot.remove());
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
      unlistedInput.disabled = !admin;
    } catch (err) {
      if (alive && unlistedInput.disabled && admin) unlistedError.textContent = failed('This setting', 'load', err);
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
    h('div', { class: 'wl-side' },
      operate ? form : h('section', { class: 'panel wl-add', 'aria-labelledby': 'wl-add-title' },
        h('h2', { id: 'wl-add-title' }, 'Watch a plate'),
        roleNote('Adding and changing watched plates needs an operator account. Ask an administrator if you need to.')),
      unlistedPanel),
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

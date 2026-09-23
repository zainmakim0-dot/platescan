// Plate detail: everything known about one plate. The facts (first and last seen, visits,
// time in view, cameras), its list record, watch rules, the latest vehicle, and a timeline
// of every sighting with its frame and crop, where a read can be corrected, annotated or
// deleted. A plate that was never seen and is not on the list can still be watched.
import { get, send } from '../api.js';
import { bus, navigate, setTitle } from '../app.js';
import {
  alertBadge, dialog, emptyState, fmtDate, fmtDuration, fmtTime, h, icon, pairs, pct, plateChip, readChip, sentence, timeAgo,
  toast, uid,
} from '../ui.js';
import {
  DIRECTIONS, clock, coalesce, hasDwell, isoTime as iso, listBadge, loadCameraNames, none, plateHref, plateKey, vehicleNode,
  whereOf,
} from './plates.js';

const STATUS_BADGES = { expired: ['amber', 'Registration expired'], flagged: ['stop', 'Flagged'] };

function dayLabel(ts) {
  const d = new Date(ts * 1000);
  const today = new Date();
  const yesterday = new Date();
  yesterday.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return 'Today';
  if (d.toDateString() === yesterday.toDateString()) return 'Yesterday';
  return fmtDate(d);
}

/** "Watched: Stolen (pattern AXJL*)", with the watch icon. */
function watchedLine(rule) {
  return h('p', { class: 'pd-watched' }, icon('watch'),
    h('span', null, 'Watched', rule.label ? [': ', h('strong', null, rule.label)] : null, ` (pattern ${rule.pattern})`));
}

/** The large chip of a plate nothing has read yet: no confidence marks, as there is no read. */
function unreadChip(display) {
  const chip = plateChip({ display, size: 'lg' });
  chip.classList.add('pd-unread');
  return chip;
}

/** The measured paint of the latest sighting that shows the summary's vehicle colour. */
function latestRgb(s) {
  const ev = (s.events || []).find(e => e.vehicle_color === s.vehicle_color && Array.isArray(e.vehicle_rgb));
  return ev ? ev.vehicle_rgb : null;
}

const TIME_OF_DAY = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
const timeOfDay = ts => (iso(ts) ? TIME_OF_DAY.format(new Date(ts * 1000)) : '');

/** The watch dialog, the same one Scan uses: a label and the lookalike switch. */
export function openWatchDialog({ plate, display, onDone, onClose }) {
  const labelId = uid('watch-label');
  const label = h('input', { id: labelId, type: 'text', placeholder: 'What is this plate?', maxlength: 80, autocomplete: 'off' });
  const fuzzy = h('input', { type: 'checkbox', role: 'switch', checked: true });
  dialog({
    title: `Watch ${display}`,
    onClose,
    body: [
      h('p', null, 'You get an alert every time a scan or a camera reads this plate.'),
      h('div', { class: 'field' }, h('label', { for: labelId }, 'Label'), label),
      h('label', { class: 'switch' }, fuzzy, h('span', null, 'Also alert on lookalike reads')),
    ],
    actions: [
      { label: 'Cancel' },
      {
        label: 'Watch this plate', kind: 'primary', icon: 'watch',
        fn: async () => {
          const body = { label: label.value.trim(), fuzzy: fuzzy.checked };
          // Re-watching a plate turns its stopped rule back on instead of adding a duplicate.
          let old = null;
          try {
            const rules = await get('/api/watchlist');
            old = (Array.isArray(rules) ? rules : []).find(r => !r.active && r.pattern === plate) || null;
          } catch { /* add a new rule */ }
          if (old) await send('PATCH', `/api/watchlist/${old.id}`, { ...body, active: true });
          else await send('POST', '/api/watchlist', { pattern: plate, ...body });
          toast(`Watching ${display}`, { kind: 'ok' });
          if (onDone) setTimeout(onDone, 0);
        },
      },
    ],
  });
}

export function mount(root, params) {
  const key = plateKey(params.plate);
  setTitle(key || 'Plate');
  const view = h('div', { class: 'v-plate' });
  root.append(view);

  let alive = true;
  let seq = 0;
  let summary = null;
  let cameraNames = new Map();
  let cache = new Map(); // event id -> {sig, node}: unchanged sightings keep their DOM (and loaded images)
  let focusAfter = null;
  let movedTo = null; // where the last corrected sighting went, in case this page empties
  let loadCtl = null; // the summary request in flight: a newer one, or leaving, aborts it
  const life = new AbortController();
  const offs = [];
  const ids = { timeline: uid('plate-timeline') };

  /** The address does not name a plate: the server keeps plates of 1 to 10 letters and digits. */
  const notAPlate = () => emptyState({
    icon: 'plates', title: 'That is not a plate',
    body: 'A plate is 1 to 10 letters or digits. Search for one instead.',
    action: { label: 'Search plates', href: '/plates', kind: 'primary', icon: 'search' },
  });
  if (!key || key.length > 10) {
    view.append(notAPlate());
    return () => {};
  }

  // -- actions --
  function reload(focusKey) {
    if (focusKey) focusAfter = focusKey;
    // After a dialog has closed and returned focus.
    setTimeout(() => { if (alive) load(); }, 0);
  }

  // A live update can re-render the button that opened a dialog; put focus back on its twin.
  const refocus = k => () => setTimeout(() => {
    if (!alive || focusAfter) return; // a reload after the action places focus itself
    const a = document.activeElement;
    if (a && a !== document.body && a.isConnected) return;
    const t = view.querySelector(`[data-key="${CSS.escape(k)}"]`);
    if (t) t.focus({ preventScroll: true });
  }, 0);

  function correct(ev) {
    const inputId = uid('correct');
    const input = h('input', {
      id: inputId, type: 'text', value: ev.display || ev.plate, autocomplete: 'off', spellcheck: 'false',
      autocapitalize: 'characters', class: 'pd-plate-input',
    });
    const error = h('p', { class: 'error', role: 'alert', hidden: true });
    input.addEventListener('input', () => { error.hidden = true; });
    dialog({
      title: 'Correct read',
      onClose: refocus(`correct-${ev.id}`),
      body: [
        h('p', null, `Read as ${ev.read || ev.display}. Type what the plate says.`),
        h('div', { class: 'field' }, h('label', { for: inputId }, 'Plate'), input,
          h('p', { class: 'hint' }, 'Letters and digits. Dashes and spaces are ignored.'), error),
      ],
      actions: [
        { label: 'Cancel' },
        {
          label: 'Save', kind: 'primary', icon: 'check',
          fn: async () => {
            const next = plateKey(input.value);
            if (!next || next.length > 10) {
              error.textContent = 'A plate is 1 to 10 letters or digits.';
              error.hidden = false;
              input.focus();
              return false;
            }
            if (next === ev.plate) return true;
            const saved = await send('PATCH', `/api/events/${ev.id}`, { plate: next });
            const shown = saved.display || saved.plate;
            if (lastSighting()) { // nothing is left here: follow the sighting to its plate
              toast(`Saved ${shown}`, { kind: 'ok' });
              setTimeout(() => { if (alive) navigate(plateHref(saved.plate), { replace: true }); }, 0);
              return true;
            }
            toast(`Saved ${shown}`, {
              kind: 'ok', action: { label: `Open ${shown}`, fn: () => navigate(plateHref(saved.plate)) },
            });
            movedTo = saved.plate;
            reload('timeline');
            return true;
          },
        },
      ],
    });
  }

  function editNote(ev) {
    const noteId = uid('note');
    const text = h('textarea', { id: noteId, maxlength: 2000, rows: 4, placeholder: 'What should you remember about this sighting?' });
    text.value = ev.note || '';
    dialog({
      title: ev.note ? 'Edit note' : 'Add note',
      onClose: refocus(`note-${ev.id}`),
      body: h('div', { class: 'field' }, h('label', { for: noteId }, 'Note'), text),
      actions: [
        { label: 'Cancel' },
        {
          label: 'Save note', kind: 'primary', icon: 'check',
          fn: async () => {
            const note = text.value.trim();
            if (note === (ev.note || '')) return true;
            await send('PATCH', `/api/events/${ev.id}`, { note });
            toast(note ? 'Note saved' : 'Note removed', { kind: 'ok' });
            reload(`note-${ev.id}`);
            return true;
          },
        },
      ],
    });
  }

  function remove(ev) {
    const [, where] = whereOf(ev, cameraNames);
    dialog({
      title: 'Delete this sighting?',
      onClose: refocus(`delete-${ev.id}`),
      body: `The sighting from ${fmtTime(ev.first_seen)} (${where}) and its images are deleted. This cannot be undone.`,
      actions: [
        { label: 'Cancel' },
        {
          label: 'Delete sighting', kind: 'danger', icon: 'trash',
          fn: async () => {
            const last = lastSighting();
            await send('DELETE', `/api/events/${ev.id}`);
            toast('Sighting deleted', { kind: 'ok' });
            reload(last ? 'watch' : 'timeline'); // with none left, the page offers to watch it
            return true;
          },
        },
      ],
    });
  }

  async function stopWatching(rule) {
    try {
      await send('PATCH', `/api/watchlist/${rule.id}`, { active: false });
    } catch (err) {
      toast(`Still watching: ${err.message}`, { kind: 'error' });
      return;
    }
    const what = rule.pattern === key ? displayName() : `pattern ${rule.pattern}`;
    toast(`Stopped watching ${what}`, {
      kind: 'ok',
      action: {
        label: 'Undo',
        fn: async () => {
          try { await send('PATCH', `/api/watchlist/${rule.id}`, { active: true }); } catch (err) {
            toast(`Not watching: ${err.message}`, { kind: 'error' });
          }
          if (alive) reload('watch');
        },
      },
    });
    reload('watch');
  }

  function watch() {
    openWatchDialog({
      plate: key, display: displayName(), onDone: () => { if (alive) reload('watch'); }, onClose: refocus('watch'),
    });
  }

  const displayName = () => (summary && summary.display) || key;
  /** This page's only sighting, of a plate not on the list: once it goes, the plate is unknown. */
  const lastSighting = () => Boolean(summary && !summary.record && (summary.events || []).length === 1);

  // -- frame viewer --
  function openFrame(ev) {
    const img = h('img', { src: ev.frame_url, alt: `Frame from ${fmtTime(ev.first_seen)} with plate ${ev.display}` });
    const canvas = h('canvas', { class: 'pd-frame-box', 'aria-hidden': 'true' });
    const note = h('p', { class: 'hint' }, 'The amber box marks the plate that was read.');
    const box = h('div', { class: 'pd-frame-fit' }, img, canvas);
    const draw = () => {
      const b = Array.isArray(ev.box) ? ev.box.map(Number) : null;
      const W = img.naturalWidth;
      const H = img.naturalHeight;
      if (W && H) box.style.setProperty('--ar', String(W / H));
      // The box is in the pixels the plate was read at (image_w × image_h); the saved frame
      // can be smaller. Older sightings did not record that size, so their box is not drawn
      // rather than drawn in the wrong place.
      const iw = Number(ev.image_w);
      const ih = Number(ev.image_h);
      if (!W || !H) return;
      if (!b || b.length < 4 || !b.every(Number.isFinite)) {
        note.textContent = 'The plate box is not shown for this frame.';
        return;
      }
      if (!(iw > 0) || !(ih > 0)) {
        note.textContent = 'Box not shown for older sightings.';
        return;
      }
      canvas.width = W;
      canvas.height = H;
      void img.offsetWidth; // lay out at the new size before measuring
      const ctx = canvas.getContext('2d');
      const kx = W / iw;
      const ky = H / ih;
      const scale = W / Math.max(1, img.clientWidth); // frame pixels per screen pixel
      const pad = 4 * scale;
      ctx.lineWidth = 3 * scale;
      ctx.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue('--amber-fill').trim() || 'orange';
      ctx.strokeRect(b[0] * kx - pad, b[1] * ky - pad, (b[2] - b[0]) * kx + 2 * pad, (b[3] - b[1]) * ky + 2 * pad);
    };
    if (img.complete && img.naturalWidth) requestAnimationFrame(draw);
    else img.addEventListener('load', () => requestAnimationFrame(draw), { once: true });
    img.addEventListener('error', () => { note.textContent = 'This frame could not be loaded.'; }, { once: true });
    const [whereKey, where] = whereOf(ev, cameraNames);
    dialog({
      title: `Frame from ${fmtTime(ev.first_seen)}`,
      className: 'pd-frame-dialog',
      onClose: refocus(`frame-${ev.id}`),
      body: [
        h('div', { class: 'pd-frame-stage' }, box),
        h('div', { class: 'pd-frame-foot' },
          pairs([['Plate', ev.display], [whereKey, where], ['Seen', fmtTime(ev.first_seen)]]), note),
      ],
    });
  }

  // -- rendering --
  function factsNode(s) {
    const cams = (s.cameras || []).map(id => cameraNames.get(id) || `Camera ${id}`);
    return h('dl', { class: 'pd-facts' },
      [
        ['First seen', s.first_seen ? h('time', { datetime: iso(s.first_seen) }, fmtTime(s.first_seen)) : none('Never')],
        ['Last seen', s.last_seen
          ? [h('time', { datetime: iso(s.last_seen) }, fmtTime(s.last_seen)), h('span', { class: 'pd-ago' }, timeAgo(s.last_seen))]
          : none('Never')],
        ['Visits', String(s.visits || 0)],
        ['Average time in view', s.avg_dwell ? fmtDuration(s.avg_dwell) : none('Only measured by cameras, live, and video')],
        ['Cameras', cams.length ? cams.join(', ') : none('No camera has seen it')],
      ].map(([k, v]) => h('div', null, h('dt', null, k), h('dd', null, v))));
  }

  function listPanel(s) {
    const rec = s.record;
    const recordId = (rec && rec.record_id) || s.record_id;
    const code = (rec && rec.special_code) || s.special_code;
    if (!rec) { // a sighting may still carry the record it matched before the list was replaced
      return h('section', { class: 'pd-side-part', 'aria-label': 'List record' },
        h('h2', null, 'List record'),
        h('p', null, h('span', { class: 'badge fog' }, 'Not on your list')),
        recordId ? h('p', { class: 'hint' }, `When it was read, it matched record ${recordId}.`) : null);
    }
    const status = rec && STATUS_BADGES[rec.status];
    const car = rec ? [rec.year || '', rec.make, rec.model].filter(Boolean).join(' ') : '';
    return h('section', { class: 'pd-side-part', 'aria-label': 'List record' },
      h('h2', null, 'List record'),
      h('p', { class: 'pd-badges' }, h('span', { class: 'badge go' }, 'On your list'),
        status ? h('span', { class: `badge ${status[0]}` }, status[1]) : null),
      pairs([
        ['Record', recordId || '–'],
        ['Special code', code || '–'],
        rec && rec.plate && plateKey(rec.plate) !== key ? ['Listed as', rec.plate] : null,
        car ? ['On file', [car, rec.color ? `, ${rec.color.toLowerCase()}` : ''].join('')] : null,
        rec && rec.registration_expires ? ['Registration expires', rec.registration_expires] : null,
      ]));
  }

  function watchPanel(rules) {
    const part = h('section', { class: 'pd-side-part', 'aria-label': 'Watch' }, h('h2', null, 'Watch'));
    if (!rules.length) {
      part.append(
        h('p', { class: 'muted' }, 'Not watched. Watch it to get an alert whenever it is read.'),
        h('div', { class: 'actions' },
          h('button', { type: 'button', class: 'btn', 'data-key': 'watch', onClick: watch }, icon('watch'), 'Watch this plate')));
      return part;
    }
    part.append(h('ul', { class: 'pd-rules' }, rules.map(r => h('li', null,
      watchedLine(r),
      r.fuzzy ? h('p', { class: 'hint' }, 'Lookalike reads alert too.') : null,
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'btn sm', 'data-key': 'watch', onClick: () => stopWatching(r) }, 'Stop watching'))))));
    return part;
  }

  function vehiclePanel(s) {
    return h('section', { class: 'pd-side-part', 'aria-label': 'Vehicle' },
      h('h2', null, 'Vehicle'),
      h('p', null, vehicleNode(s.vehicle_type, s.vehicle_color, latestRgb(s))),
      s.vehicle_type || s.vehicle_color ? h('p', { class: 'hint' }, 'Estimated from the latest sighting that showed it.') : null);
  }

  function entry(ev) {
    const [whereKey, where] = whereOf(ev, cameraNames);
    const when = fmtTime(ev.first_seen);
    const facts = [
      [whereKey, ev.source === 'video' && ev.video_ts !== null && ev.video_ts !== undefined ? `${where}, at ${clock(ev.video_ts)}` : where],
      hasDwell(ev) ? ['Time in view', fmtDuration(ev.dwell) || '0 s'] : null,
      ev.direction ? ['Direction', DIRECTIONS[ev.direction] || ev.direction] : null,
      ['Confidence', pct(ev.confidence)],
      ev.vehicle_type || ev.vehicle_color ? ['Vehicle', vehicleNode(ev.vehicle_type, ev.vehicle_color, ev.vehicle_rgb)] : null,
    ];
    return h('li', { class: 'pd-entry', id: `sighting-${ev.id}` },
      h('div', { class: 'pd-when' },
        h('time', { datetime: iso(ev.first_seen), title: when }, timeOfDay(ev.first_seen)),
        h('span', { class: 'pd-ago' }, timeAgo(ev.first_seen))),
      ev.frame_url
        ? h('button', {
          type: 'button', class: 'pd-frame', 'data-key': `frame-${ev.id}`, 'aria-label': `Open the frame from ${when}`,
          onClick: () => openFrame(ev),
        }, h('img', { src: ev.frame_url, alt: '', loading: 'lazy', decoding: 'async' }))
        : h('div', { class: 'pd-frame pd-frame-none' }, 'No frame saved'),
      h('div', { class: 'pd-entry-body' },
        h('div', { class: 'pd-read' },
          ev.crop_url ? h('img', { class: 'pd-crop', src: ev.crop_url, alt: `Plate crop, read as ${ev.read || ev.display}`, loading: 'lazy' }) : null,
          readChip({
            display: ev.display || ev.plate, read: ev.read, chars: ev.chars, match: ev.match_kind, corrected: ev.corrected,
            size: 'sm',
          }),
          listBadge(ev), alertBadge(ev)),
        pairs(facts),
        ev.corrected ? h('p', { class: 'pd-corrected' }, icon('edit'), `Corrected from ${ev.original || ev.read}`) : null,
        ev.note ? h('p', { class: 'pd-note' }, h('span', { class: 'pd-note-label' }, 'Note'), ' ', ev.note) : null,
        h('div', { class: 'actions pd-actions' },
          h('button', { type: 'button', class: 'btn sm', 'data-key': `correct-${ev.id}`, onClick: () => correct(ev) }, icon('edit'), 'Correct read'),
          h('button', { type: 'button', class: 'btn sm', 'data-key': `note-${ev.id}`, onClick: () => editNote(ev) }, ev.note ? 'Edit note' : 'Add note'),
          h('button', { type: 'button', class: 'btn sm danger', 'data-key': `delete-${ev.id}`, onClick: () => remove(ev) }, icon('trash'), 'Delete'))));
  }

  function timelineNode(events) {
    const heading = h('h2', { id: ids.timeline, tabindex: -1, 'data-key': 'timeline' },
      events.length === 1 ? '1 sighting' : `${events.length} sightings`);
    if (!events.length) {
      return h('section', { class: 'pd-timeline', 'aria-labelledby': ids.timeline }, heading,
        h('p', { class: 'muted pd-none' }, 'Not seen yet. Sightings show here when a scan or a camera reads this plate.'));
    }
    const next = new Map();
    const groups = [];
    let current = null;
    for (const ev of events) {
      const sig = `${JSON.stringify(ev)}|${cameraNames.get(ev.camera_id) || ''}|${timeAgo(ev.first_seen)}`;
      const hit = cache.get(ev.id);
      const node = hit && hit.sig === sig ? hit.node : entry(ev);
      next.set(ev.id, { sig, node });
      const label = dayLabel(ev.first_seen);
      if (!current || current.label !== label) {
        current = { label, items: [] };
        groups.push(current);
      }
      current.items.push(node);
    }
    cache = next;
    return h('section', { class: 'pd-timeline', 'aria-labelledby': ids.timeline },
      h('div', { class: 'pd-timeline-head' }, heading, h('p', { class: 'muted' }, 'Newest first')),
      groups.map(g => h('div', { class: 'pd-day' },
        h('h3', { class: 'pd-day-label' }, g.label),
        h('ol', { class: 'pd-entries' }, g.items))));
  }

  function render(s) {
    summary = s;
    const display = s.display || key;
    setTitle(display);
    const events = Array.isArray(s.events) ? s.events : [];
    const latest = events[0];
    const active = document.activeElement;
    const keep = focusAfter || (active && view.contains(active) ? active.dataset.key : null);
    focusAfter = null;
    view.replaceChildren(
      h('header', { class: 'pd-head' },
        latest && plateKey(latest.display || latest.plate) === plateKey(display)
          ? readChip({
            display, read: latest.read, chars: latest.chars, match: latest.match_kind, corrected: latest.corrected, size: 'lg',
          })
          : unreadChip(display),
        factsNode(s)),
      h('div', { class: 'pd-about' },
        listPanel(s), watchPanel(Array.isArray(s.watch) ? s.watch : []), vehiclePanel(s)),
      timelineNode(events));
    if (keep) {
      const target = view.querySelector(`[data-key="${CSS.escape(keep)}"]`) || view.querySelector('[data-key="timeline"]');
      if (target) target.focus({ preventScroll: true });
    }
  }

  /** A plate never seen and not on your list (the server answers found: false, no record). */
  function renderMissing(s) {
    summary = s;
    cache = new Map();
    const display = s.display || key;
    setTitle(display);
    const rules = Array.isArray(s.watch) ? s.watch : [];
    const keep = focusAfter;
    focusAfter = null;
    const watched = rules.length > 0;
    const body = watched
      ? h('div', { class: 'pd-missing-body' },
        rules.map(watchedLine),
        h('p', null, 'You get an alert the first time a scan or a camera reads it.'))
      : 'Watch it to get an alert the first time a scan or a camera reads it.';
    const empty = emptyState({
      title: `Never seen ${display}, and it is not on your list.`,
      body,
      action: [
        watched
          ? { label: 'Stop watching', fn: () => stopWatching(rules[0]), attrs: { 'data-key': 'watch' } }
          : { label: 'Watch this plate', kind: 'primary', icon: 'watch', fn: watch, attrs: { 'data-key': 'watch' } },
        { label: 'Search similar', href: `/plates?q=${encodeURIComponent(key)}&lookalike=1`, icon: 'search' },
      ],
    });
    view.replaceChildren(h('header', { class: 'pd-head' }, unreadChip(display)), empty);
    if (keep) {
      const t = view.querySelector(`[data-key="${CSS.escape(keep)}"]`) || view.querySelector('[data-key="watch"]');
      if (t) t.focus({ preventScroll: true });
    }
  }

  function renderError(err) {
    view.replaceChildren(emptyState({
      icon: 'x', title: `${key} did not load`,
      body: sentence(err && err.message ? err.message : err),
      action: { label: 'Try again', kind: 'primary', fn: () => load() },
    }));
  }

  async function load() {
    const mine = ++seq;
    if (loadCtl) loadCtl.abort();
    const ctl = new AbortController();
    loadCtl = ctl;
    view.setAttribute('aria-busy', 'true');
    try {
      const s = await get(`/api/plates/${encodeURIComponent(key)}`, null, { signal: ctl.signal });
      if (!alive || mine !== seq) return;
      if (s && s.found === false && !s.record) { // never seen, and not on your list
        if (movedTo && movedTo !== key) { // its only sighting was corrected to another plate: follow it
          navigate(plateHref(movedTo), { replace: true });
          return;
        }
        renderMissing(s);
      } else {
        render(s);
      }
    } catch (err) {
      if (!alive || mine !== seq) return;
      if (err && err.status === 400) { // the server's own check of the plate: an input error
        summary = null;
        setTitle('Plate');
        view.replaceChildren(notAPlate());
      } else {
        renderError(err);
      }
    } finally {
      if (alive && mine === seq) view.removeAttribute('aria-busy');
      if (loadCtl === ctl) loadCtl = null;
    }
    movedTo = null;
  }

  // -- live updates --
  const soon = coalesce(() => { if (alive) load(); }, 800);
  const mine = data => {
    const ev = data && data.event;
    return Boolean(ev && (ev.plate === key || (summary && (summary.events || []).some(e => e.id === ev.id))));
  };
  offs.push(bus.on('event.new', data => { if (mine(data)) soon(); }));
  offs.push(bus.on('event.update', data => { if (mine(data)) soon(); }));
  offs.push(bus.on('list', () => soon()));
  offs.push(bus.on('data.cleared', () => soon()));

  load();
  loadCameraNames(life.signal).then(names => {
    if (!alive || !names.size) return;
    cameraNames = names;
    if (summary && !(summary.found === false && !summary.record)) render(summary);
  });

  return () => {
    alive = false;
    soon.cancel();
    for (const off of offs) off();
    if (loadCtl) loadCtl.abort();
    life.abort();
  };
}

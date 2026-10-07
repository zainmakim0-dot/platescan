// Plate detail: everything known about one plate. The facts (first and last seen, visits,
// time in view, cameras), its list record, watch rules, the latest vehicle, and a timeline
// of every sighting with its frame and crop, where a read can be corrected, annotated or
// deleted. A plate that was never seen and is not on the list can still be watched.
// The look: the plate is the hero, the facts beside it are big numbers, the record, watch
// and vehicle share one card, and the sightings are inset grouped lists, one per day.
// Motion (restrained): on arrival the plate settles in, the counts count up, and the blocks
// fade up once. A sighting that arrives live fades in and its row tints once.
// Nothing waits for the camera names: the page renders at once with "Camera 2" and the names
// are written into those places when they come.
import { get, send, url } from '../api.js';
import { bus, navigate, setTitle } from '../app.js';
import { canOperate, isAdmin } from '../session.js';
import { countUp, flipIn, pulse, reducedMotion, reveal, sequence } from '../motion.js';
import {
  DIRECTIONS, OUTCOMES, ackAlert, alertBadge, alertLabel, askReason, exportWithReason, holdBadge, coalesce, dialog, emptyState, errMessage, failed, fill, fmtClock, fmtDate, fmtDuration, fmtTime, h, icon,
  isoTime as iso, listBadge, pairs, pct, plateChip, plateHref, plateKey, readChip, sentence, timeAgo, toast, uid, vehicleNode,
  outcomeChoice, outcomeLine, plateProblem, verifyNotice, watchPlate, whereOf,
} from '../ui.js';
import { hasDwell, loadCameraNames, none } from './plates.js';

const STATUS_BADGES = { expired: ['orange', 'Registration expired'], flagged: ['red', 'Flagged'] };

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

/** A sighting's status colour for the tint it gets when it arrives live: red for an alert,
 *  orange for a possible match or a lookalike of a listed plate, else the accent. `alert` is
 *  the sighting's alertBadge(). */
function toneOf(ev, alert) {
  if (alert) return alert.classList.contains('orange') ? 'var(--orange)' : 'var(--red)';
  if (ev.match_kind && ev.match_kind !== 'exact') return 'var(--orange)';
  return 'var(--accent)';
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
  const ids = { timeline: uid('plate-timeline'), requests: uid('plate-requests') };
  let painted = false; // the entrance has played (it plays once, on the first answer)
  let shownIds = null; // the sightings the last render showed: new ones arrive with motion
  let visitsShown = null;
  let alertsByEvent = new Map(); // event id -> its alerts (newest first), from /api/alerts
  let hero = null; // {sig, chip}: an unchanged plate keeps its node, so a re-render never cuts its entrance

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
          label: 'Save', kind: 'primary', icon: 'check', failed: ['The correction', 'save'],
          fn: async () => {
            const problem = plateProblem(input.value);
            const next = plateKey(input.value.normalize('NFKC'));
            if (problem) {
              error.textContent = problem;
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
          label: 'Save note', kind: 'primary', icon: 'check', failed: ['The note', 'save'],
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
          label: 'Delete sighting', kind: 'danger', icon: 'trash', failed: ['Deleting the sighting', 'work'],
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

  /** A legal hold (administrators): asks why, as the audit log keeps the reason. */
  function setHold(ev, on) {
    askReason({
      title: on ? 'Put this sighting on legal hold?' : 'Release the legal hold?',
      intro: on
        ? 'A held sighting is kept past the retention period, the storage cap and deletion requests, and cannot be deleted until the hold is released.'
        : 'Once released, this sighting is deleted by the retention period like any other, and it can be deleted by hand.',
      question: on ? 'Why is it on hold?' : 'Why release it?',
      placeholder: on ? 'Like: Insurance claim 4471' : 'Like: Claim closed',
      action: { label: on ? 'Put on hold' : 'Release hold', icon: 'hold', failed: [on ? 'The hold' : 'Releasing the hold', 'work'] },
      onClose: refocus(`hold-${ev.id}`),
      fn: async reason => {
        await send('PATCH', `/api/events/${ev.id}`, { hold: on, reason });
        toast(on ? 'Sighting on legal hold' : 'Legal hold released', { kind: 'ok' });
        reload(`hold-${ev.id}`);
      },
    });
  }

  /** A request from the plate's owner (administrators): everything about it, as a zip. */
  function exportPlate() {
    const display = (summary && summary.display) || key;
    exportWithReason({
      href: `/api/plates/${encodeURIComponent(key)}/export.zip`, file: `platescan-${key}.zip`,
      what: `everything about ${display}`,
      intro: 'For an access request: every sighting of this exact plate still kept, with its photos and alerts, in one zip file.',
    });
  }

  /** A deletion request: every sighting not on legal hold goes, with its photos and alerts. */
  function deletePlate() {
    const display = (summary && summary.display) || key;
    const events = (summary && summary.events) || [];
    const held = events.filter(ev => ev.hold).length;
    const n = events.length - held;
    const many = k => (k === 1 ? '1 sighting' : `${k.toLocaleString()} sightings`);
    askReason({
      title: `Delete every sighting of ${display}?`,
      intro: [
        h('p', null, `${many(n)} of ${display}, with ${n === 1 ? 'its' : 'their'} photos and alerts, will be deleted. This cannot be undone.`),
        held ? h('p', null, `${many(held)} on legal hold ${held === 1 ? 'stays' : 'stay'} until the hold is released.`) : null,
      ],
      question: 'Why are you deleting this?',
      placeholder: 'Like: Deletion request from the owner, 2026-10-06',
      action: { label: `Delete ${many(n)}`, kind: 'primary danger', icon: 'trash', failed: ['Deleting the sightings', 'work'] },
      onClose: refocus('delete-plate'),
      fn: async reason => {
        const r = await send('DELETE', url(`/api/plates/${encodeURIComponent(key)}`, { reason }));
        const kept = Number(r && r.held_back) || 0;
        toast(`Deleted ${many(Number(r && r.deleted) || 0)}.${kept ? ` ${many(kept)} on legal hold kept.` : ''}`, { kind: 'ok' });
        reload(kept ? 'timeline' : 'watch');
      },
    });
  }

  function requestsNode(s) {
    if (!isAdmin() || !(s.events || []).length) return null;
    return h('section', { class: 'panel pd-requests', 'aria-labelledby': ids.requests },
      h('div', null,
        h('h2', { id: ids.requests }, 'Requests about this plate'),
        h('p', { class: 'hint' }, 'When the owner of this plate asks for their data, or asks for it to be deleted.')),
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'btn sm', 'data-key': 'export-plate', onClick: exportPlate },
          icon('download'), 'Export everything for this plate'),
        h('button', { type: 'button', class: 'btn sm danger', 'data-key': 'delete-plate', onClick: deletePlate },
          icon('trash'), 'Delete every sighting of this plate')));
  }

  async function stopWatching(rule) {
    try {
      await send('PATCH', `/api/watchlist/${rule.id}`, { active: false });
    } catch (err) {
      toast(failed('Stopping the watch', 'work', err), { kind: 'error' });
      return;
    }
    const what = rule.pattern === key ? displayName() : `pattern ${rule.pattern}`;
    toast(`Stopped watching ${what}`, {
      kind: 'ok',
      action: {
        label: 'Undo',
        fn: async () => {
          try { await send('PATCH', `/api/watchlist/${rule.id}`, { active: true }); } catch (err) {
            toast(failed('Undo', 'work', err), { kind: 'error' });
          }
          if (alive) reload('watch');
        },
      },
    });
    reload('watch');
  }

  function watch() {
    watchPlate({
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
    const note = h('p', { class: 'hint' }, 'The yellow box marks the plate that was read.');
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
      ctx.lineWidth = 2 * scale;
      ctx.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue('--box-yellow').trim() || '#FFD60A';
      // A rounded rectangle, as the Camera app draws what it has found.
      const [x, y] = [b[0] * kx - pad, b[1] * ky - pad];
      const [w, hgt] = [(b[2] - b[0]) * kx + 2 * pad, (b[3] - b[1]) * ky + 2 * pad];
      ctx.beginPath();
      if (typeof ctx.roundRect === 'function') ctx.roundRect(x, y, w, hgt, Math.min(w, hgt) / 4);
      else ctx.rect(x, y, w, hgt);
      ctx.stroke();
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
  /** The facts, and the counts in them that roll in (`rolls`: [element, value, options]).
   *  The times do not roll (a clock's digits spinning past 1:98 PM reads as a glitch); they
   *  rise with their fact. */
  function factsNode(s) {
    const ids = Array.isArray(s.cameras) ? s.cameras : [];
    const rolls = [];
    const clock = ts => h('time', { datetime: iso(ts) }, fmtTime(ts));
    const visits = Number(s.visits) || 0;
    const visitsEl = h('span', { class: 'pd-visits' }, visits.toLocaleString());
    rolls.push([visitsEl, visits, {}]);
    let dwell = none('Only measured by cameras, live, and video');
    if (s.avg_dwell) {
      dwell = h('span', null, fmtDuration(s.avg_dwell));
      rolls.push([dwell, s.avg_dwell, { format: fmtDuration }]);
    }
    // The two counts lead as big numbers; the times and cameras follow a size down.
    const node = h('dl', { class: 'pd-facts' },
      [
        ['Visits', visitsEl, 'big'],
        ['Average time in view', dwell, 'big'],
        ['First seen', s.first_seen ? clock(s.first_seen) : none('Never')],
        ['Last seen', s.last_seen ? [clock(s.last_seen), h('span', { class: 'pd-ago' }, timeAgo(s.last_seen))] : none('Never')],
        ['Cameras', ids.length
          ? h('span', { class: 'pd-cams', 'data-cams': ids.join(',') }, camerasText(ids)) : none('No camera has seen it')],
      ].map(([k, v, big]) => h('div', { class: ['pd-fact', big && 'is-big'] }, h('dt', null, k), h('dd', null, v))));
    return { node, rolls, visitsEl, visits };
  }

  const cameraName = id => cameraNames.get(Number(id)) || `Camera ${id}`;
  const camerasText = ids => ids.map(cameraName).join(', ');

  /** The camera names came after the page was drawn: write them into the places that show a
   *  camera, in place, so nothing is rebuilt and no entrance is cut short. */
  function patchCameraNames() {
    for (const el of view.querySelectorAll('[data-cam]')) {
      const text = cameraName(el.dataset.cam) + (el.dataset.at ? `, at ${el.dataset.at}` : '');
      if (el.textContent !== text) el.textContent = text;
    }
    for (const el of view.querySelectorAll('[data-cams]')) {
      const text = camerasText(el.dataset.cams.split(','));
      if (el.textContent !== text) el.textContent = text;
    }
    for (const c of cache.values()) c.name = cameraNames.get(c.cam) || ''; // the entries now say what a render would
  }

  /** Under the hero plate: it is watched, and how many alerts it has raised. */
  function statusNode(s) {
    const watched = Array.isArray(s.watch) && s.watch.length > 0;
    const n = Number(s.alerts) || 0;
    if (!watched && !n) return null;
    return h('p', { class: 'pd-status' },
      watched ? h('span', { class: 'badge blue', 'data-reveal': 'pop' }, icon('watch'), 'Watched') : null,
      n ? h('span', { class: 'badge red', 'data-reveal': 'pop' }, icon('bell'), n === 1 ? '1 alert' : `${n.toLocaleString()} alerts`) : null);
  }

  function listPanel(s) {
    const rec = s.record;
    const recordId = (rec && rec.record_id) || s.record_id;
    const code = (rec && rec.special_code) || s.special_code;
    if (!rec) { // a sighting may still carry the record it matched before the list was replaced
      return h('section', { class: 'pd-side-part', 'aria-label': 'List record' },
        h('h2', null, 'List record'),
        h('p', null, h('span', { class: 'badge neutral' }, 'Not on your list')),
        recordId ? h('p', { class: 'hint' }, `When it was read, it matched record ${recordId}.`) : null);
    }
    const status = rec && STATUS_BADGES[rec.status];
    const car = rec ? [rec.year || '', rec.make, rec.model].filter(Boolean).join(' ') : '';
    return h('section', { class: 'pd-side-part', 'aria-label': 'List record' },
      h('h2', null, 'List record'),
      h('p', { class: 'pd-badges' }, h('span', { class: 'badge green' }, 'On your list'),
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
        h('p', { class: 'muted' }, canOperate() ? 'Not watched. Watch it to get an alert whenever it is read.' : 'Not watched.'),
        ...(canOperate() ? [h('div', { class: 'actions' },
          h('button', { type: 'button', class: 'btn', 'data-key': 'watch', onClick: watch }, icon('watch'), 'Watch this plate'))] : []));
      return part;
    }
    part.append(h('ul', { class: 'pd-rules' }, rules.map(r => h('li', null,
      watchedLine(r),
      r.fuzzy ? h('p', { class: 'hint' }, 'Lookalike reads alert too.') : null,
      canOperate() ? h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'btn sm', 'data-key': 'watch', onClick: () => stopWatching(r) }, 'Stop watching')) : null))));
    return part;
  }

  function vehiclePanel(s) {
    return h('section', { class: 'pd-side-part', 'aria-label': 'Vehicle' },
      h('h2', null, 'Vehicle'),
      h('p', null, vehicleNode({ type: s.vehicle_type, color: s.vehicle_color, rgb: latestRgb(s) })),
      s.vehicle_type || s.vehicle_color ? h('p', { class: 'hint' }, 'Estimated from the latest sighting that showed it.') : null);
  }

  function entry(ev) {
    const [whereKey, where] = whereOf(ev, cameraNames);
    const when = fmtTime(ev.first_seen);
    const alert = alertBadge(ev);
    const at = ev.source === 'video' && ev.video_ts !== null && ev.video_ts !== undefined ? fmtClock(ev.video_ts) : null;
    const hasCam = ev.camera_id !== null && ev.camera_id !== undefined;
    const whereText = at ? `${where}, at ${at}` : where;
    const facts = [
      [whereKey, hasCam ? h('span', { 'data-cam': ev.camera_id, 'data-at': at }, whereText) : whereText],
      hasDwell(ev) ? ['Time in view', fmtDuration(ev.dwell) || '0 s'] : null,
      ev.direction ? ['Direction', DIRECTIONS[ev.direction] || ev.direction] : null,
      ['Confidence', pct(ev.confidence)],
      ev.vehicle_type || ev.vehicle_color
        ? ['Vehicle', vehicleNode({ type: ev.vehicle_type, color: ev.vehicle_color, rgb: ev.vehicle_rgb })] : null,
    ];
    return h('li', { class: 'row pd-entry', id: `sighting-${ev.id}`, 'data-tone': toneOf(ev, alert) },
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
          listBadge(ev.match_kind, ev.display || ev.plate, ev.corrected ? null : ev.read), alert, holdBadge(ev)),
        alertsNode(ev),
        pairs(facts),
        ev.corrected ? h('p', { class: 'pd-corrected' }, icon('edit'), `Corrected from ${ev.original || ev.read}`) : null,
        ev.note ? h('p', { class: 'pd-note' }, h('span', { class: 'pd-note-label' }, 'Note'), ' ', ev.note) : null,
        // Correcting and notes are for operators; deleting, administrators.
        canOperate() ? h('div', { class: 'actions pd-actions' },
          h('button', { type: 'button', class: 'btn sm', 'data-key': `correct-${ev.id}`, onClick: () => correct(ev) }, icon('edit'), 'Correct read'),
          h('button', { type: 'button', class: 'btn sm', 'data-key': `note-${ev.id}`, onClick: () => editNote(ev) }, ev.note ? 'Edit note' : 'Add note'),
          isAdmin() ? h('button', {
            type: 'button', class: 'btn sm', 'data-key': `hold-${ev.id}`, onClick: () => setHold(ev, !ev.hold),
          }, icon('hold'), ev.hold ? 'Release hold' : 'Legal hold') : null,
          // A held sighting cannot be deleted: the button stays, disabled, with the reason.
          isAdmin() ? h('button', {
            type: 'button', class: 'btn sm danger', 'data-key': `delete-${ev.id}`, onClick: () => remove(ev), disabled: Boolean(ev.hold),
            'aria-describedby': ev.hold ? `held-${ev.id}` : null,
          }, icon('trash'), 'Delete') : null)
          : null,
        isAdmin() && ev.hold ? h('p', { class: 'pd-held-note', id: `held-${ev.id}` }, 'On legal hold: release the hold before deleting.') : null));
  }

  /** The alerts this sighting raised: open ones carry the unverified-read notice beside the
   *  photo and, for operators, the three answers; answered ones say what was found, by whom. */
  function alertsNode(ev) {
    const list = alertsByEvent.get(ev.id) || [];
    if (!list.length) return null;
    const display = ev.display || ev.plate;
    return h('div', { class: 'pd-alerts' }, list.map(a => h('div', { class: ['pd-alert', a.acked ? 'is-answered' : 'is-open'] },
      h('p', { class: 'pd-alert-label' }, icon('bell'), h('span', null, alertLabel(a))),
      a.acked ? outcomeLine(a) : [
        verifyNotice(a.notice),
        canOperate() ? outcomeChoice({ display, onPick: outcome => answer(a, outcome) }) : null,
      ])));
  }

  async function answer(a, outcome) {
    try {
      await ackAlert(a.id, outcome);
      toast(OUTCOMES[outcome].done, { kind: 'ok' });
      reload(); // for who answered and when
    } catch (err) {
      toast(failed('Answering the alert', 'work', err), { kind: 'error' });
    }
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
      const json = JSON.stringify([ev, alertsByEvent.get(ev.id) || []]);
      const name = cameraNames.get(ev.camera_id) || '';
      const ago = timeAgo(ev.first_seen);
      const hit = cache.get(ev.id);
      const node = hit && hit.json === json && hit.name === name && hit.ago === ago ? hit.node : entry(ev);
      next.set(ev.id, { json, name, ago, node, cam: ev.camera_id });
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
        h('ol', { class: 'rows pd-entries' }, g.items))));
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
    const read = latest && plateKey(latest.display || latest.plate) === plateKey(display) ? latest : null;
    const heroSig = JSON.stringify(read
      ? [display, read.read, read.chars, read.match_kind, read.corrected] : [display]);
    if (!hero || hero.sig !== heroSig) {
      hero = {
        sig: heroSig,
        chip: read
          ? readChip({ display, read: read.read, chars: read.chars, match: read.match_kind, corrected: read.corrected, size: 'lg' })
          : unreadChip(display),
      };
    }
    const { chip } = hero; // moved, not rebuilt: an entrance in progress carries on
    const status = statusNode(s);
    const facts = factsNode(s);
    const about = h('div', { class: 'panel pd-about' },
      listPanel(s), watchPanel(Array.isArray(s.watch) ? s.watch : []), vehiclePanel(s));
    const timeline = timelineNode(events);
    fill(view,
      h('header', { class: 'pd-head' }, h('div', { class: 'pd-hero' }, chip, status), facts.node),
      about,
      timeline,
      requestsNode(s));
    if (keep) {
      const target = view.querySelector(`[data-key="${CSS.escape(keep)}"]`) || view.querySelector('[data-key="timeline"]');
      if (target) target.focus({ preventScroll: true });
    }

    const was = shownIds;
    shownIds = new Set(events.map(ev => ev.id));
    const visitsWere = visitsShown;
    visitsShown = facts.visits;
    if (!painted) {
      painted = true;
      entrance({ chip, status, facts, about, timeline });
      return;
    }
    // Later answers: what is new arrives; the rest stays still.
    if (visitsWere !== null && visitsWere !== facts.visits) {
      countUp(facts.visitsEl, facts.visits, { from: visitsWere, duration: 500 });
    }
    const fresh = was ? events.filter(ev => !was.has(ev.id)) : [];
    const seq = sequence();
    fresh.forEach((ev, i) => {
      const li = timeline.querySelector(`#sighting-${ev.id}`);
      if (!li) return;
      reveal(li, null, { again: true, delay: i * 40, seq });
      flipIn(li.querySelector('.plate'), { delay: 60 + i * 40, seq });
      pulse(li, { tone: li.dataset.tone });
    });
    seq.play();
    if (latest && fresh.some(ev => ev.id === latest.id)) flipIn(chip);
  }

  /** The first answer's arrival: the plate settles in, its status badges fade in, the counts
   *  count up, and the facts, the record card and the sightings fade up in turn. About 0.7 s
   *  from first to last; every value is already on the page. */
  function entrance({ chip, status, facts, about, timeline }) {
    if (reducedMotion()) return;
    const seq = sequence(); // the whole arrival: one moment
    flipIn(chip, { seq });
    if (status) reveal(status.children, null, { delay: 200, stagger: 40, seq });
    facts.rolls.forEach(([el, to, opts], i) => countUp(el, to, { ...opts, delay: 80 + i * 40 }));
    reveal([...facts.node.children, about, timeline], null, { delay: 60, stagger: 30, seq });
    seq.play();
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
      : canOperate() ? 'Watch it to get an alert the first time a scan or a camera reads it.'
        : 'An operator can watch it, to get an alert the first time a scan or a camera reads it.';
    const empty = emptyState({
      title: `Never seen ${display}, and it is not on your list.`,
      body,
      action: [
        !canOperate() ? null : watched
          ? { label: 'Stop watching', fn: () => stopWatching(rules[0]), attrs: { 'data-key': 'watch' } }
          : { label: 'Watch this plate', kind: 'primary', icon: 'watch', fn: watch, attrs: { 'data-key': 'watch' } },
        { label: 'Search similar', href: `/plates?q=${encodeURIComponent(key)}&lookalike=1`, icon: 'search' },
      ],
    });
    shownIds = new Set();
    hero = null;
    const chip = unreadChip(display);
    view.replaceChildren(h('header', { class: 'pd-head' }, h('div', { class: 'pd-hero' }, chip)), empty);
    if (!painted) {
      painted = true;
      const seq = sequence();
      flipIn(chip, { ticks: false, seq });
      reveal(empty, null, { delay: 120, seq });
      seq.play();
    }
    if (keep) {
      const t = view.querySelector(`[data-key="${CSS.escape(keep)}"]`) || view.querySelector('[data-key="watch"]');
      if (t) t.focus({ preventScroll: true });
    }
  }

  function renderError(err) {
    view.replaceChildren(emptyState({
      icon: 'x', title: `${key} did not load`,
      body: sentence(errMessage(err)),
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
      const [s, alerts] = await Promise.all([
        get(`/api/plates/${encodeURIComponent(key)}`, null, { signal: ctl.signal }),
        // This plate's alerts, for their notices and answers. Without them the sightings
        // still show (with their alert badges).
        // The server filters by plate (an older server ignores `plate` and sends the newest
        // alerts of every plate: the filter below still keeps only this plate's).
        get('/api/alerts', { plate: key, limit: 500 }, { signal: ctl.signal }).catch(() => null),
      ]);
      if (!alive || mine !== seq) return;
      if (Array.isArray(alerts)) {
        alertsByEvent = new Map();
        for (const a of alerts) {
          if (a.plate !== key) continue;
          if (!alertsByEvent.has(a.event_id)) alertsByEvent.set(a.event_id, []);
          alertsByEvent.get(a.event_id).push(a);
        }
      }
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
  offs.push(bus.on('alert', data => { if (mine(data)) soon(); }));
  offs.push(bus.on('alerts.ack', () => { if (alertsByEvent.size) soon(); }));

  load();
  loadCameraNames(life.signal).then(names => {
    if (!alive || !names.size) return;
    cameraNames = names;
    patchCameraNames(); // before the first answer this finds nothing, and that render uses the names
  });

  return () => {
    alive = false;
    soon.cancel();
    for (const off of offs) off();
    if (loadCtl) loadCtl.abort();
    life.abort();
  };
}

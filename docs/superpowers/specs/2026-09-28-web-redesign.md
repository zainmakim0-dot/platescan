# Web redesign: "Night drive"

Date: 2026-09-28. Ask: "Make the website better, with a lot of animations and good colors. It's
so crappy right now." The user asked not to be quizzed, so every choice below is made and
stated.

This spec supersedes the Plan 3 design system's two restraint rules: "motion: one moment
only" and "no gradients". Those produced the flat grey UI the user rejected. Everything else
stays: no framework, offline, accessibility, the copy rules, the plate chip as the hero
object, and no `innerHTML`.

## Diagnosis of the current UI
- **Colour.** Nearly monochrome: grey backgrounds, grey panels, slate-grey chart bars. Amber
  is the only accent, and it appears rarely. Nothing says "live system".
- **Motion.** Almost none. A plate being read, which is the product's core act, happens
  invisibly.
- **Hierarchy.** Every panel has the same weight. Overview opens with a thin row of numbers
  and no hero.

## Direction: Night drive
The world is a road at night. Colour comes from road light, and motion comes from what the
camera does.

### Colour tokens (implement exactly; both themes)

| Token | Night (dark, default) | Daylight (light) | Meaning |
|---|---|---|---|
| `--road` | `#0B1026` | `#F3F5FC` | page base (under the atmosphere layer) |
| `--road-2` | `#131A3A` | `#FFFFFF` | panels |
| `--road-3` | `#1B2450` | `#F6F7FE` | raised: inputs, hover, dialogs |
| `--line` | `#2A3566` | `#DCE1F2` | borders |
| `--ink` | `#E9EDFB` | `#0F1533` | text |
| `--fog` | `#9AA6CF` | `#505A80` | secondary text |
| `--amber` | `#FFB224` | `#9A5B00` | sodium streetlight: primary, focus, attention (text use) |
| `--amber-fill` | `#FFB224` | `#FFB224` | primary button fill (text `--amber-ink` `#1F1400`) |
| `--go` | `#2FD07F` | `#0B7D46` | highway-sign green: on your list, connected, saved |
| `--stop` | `#FF4D6A` | `#C8233F` | tail light: alerts, errors, delete |
| `--xenon` | `#45D4FF` | `#006FA8` | headlight: live, scanning, links, info |
| `--dusk` | `#8B6CFF` | `#5B3FD6` | dusk violet: data/secondary accent (chart gradient, tags) |
| `--plate` / `--plate-ink` | `#F4F0E2` / `#1F3B8F` | same | plate face and characters |

- **Contrast.** Every text token must reach 4.5:1 on `--road`, `--road-2` and `--road-3`
  in its theme. Borders and non-text graphics must reach 3:1. Badge backgrounds are the
  token mixed about 16% into the surface, with the token (or a darker or lighter mix of it)
  as the text colour. Verify every pair with a script and list the ratios in the report.
- **Atmosphere.** A fixed, full-viewport layer behind everything, with three soft radial
  glows:
  - amber at the bottom left, like streetlight;
  - xenon at the top right, like headlights;
  - dusk faintly in the middle.

  At night their alphas are about 0.10–0.14; in daylight about 0.06–0.08. They drift very
  slowly (60–90 s loop, transform only), with a faint film-grain noise overlay (an inline
  SVG `feTurbulence` data URI at about 3–4% opacity). Panels are slightly translucent
  (`--road-2` at about 88% with a 12 px backdrop blur), so the atmosphere reads through at
  the edges. Blur is not applied to large scrolling lists if it costs performance; measure
  that.
- **Gradients.** Gradients carry meaning, never pure decoration:
  - chart bars go xenon → dusk;
  - the hero read line is an amber streak;
  - the primary button gets a subtle top highlight;
  - the alert banner gets a moving beacon sweep.

### Motion system (new `platescan/static/js/motion.js`, CSS in `app.css`)
- **Motion tokens:**
  - `--ease-out: cubic-bezier(.2,.8,.2,1)`
  - `--ease-spring: cubic-bezier(.34,1.56,.64,1)`
  - `--t-fast: 160ms`, `--t: 260ms`, `--t-slow: 480ms`, `--t-hero: 900ms`
- **Reduced motion.** Every animation is off under `prefers-reduced-motion: reduce`: final
  states show at once and nothing loops. JS helpers check `matchMedia` and skip. Looping
  animations also pause when `document.hidden`.
- **Helpers, all exported from `motion.js`:**
  - `reveal(root, selector = '[data-reveal]', {stagger = 45})`: elements rise 10 px and fade
    in, staggered. Run on mount and on newly inserted rows.
  - `countUp(el, to, {from = 0, duration = 900, format})`: numbers roll like an odometer.
    `format` defaults to `toLocaleString`, and the element's final text stays correct for
    screen readers (set `aria-label` to the final value).
  - `flipIn(plateChipEl, {stagger = 55})`: plate characters flip in left to right, like a
    split-flap board. Use `rotateX` on each glyph span, with a brief blank "card" before each
    character lands. After that the confidence ticks draw in, lane-line style (`scaleX`
    from 0).
  - `glint(el)`: a one-shot retroreflective light sweep across a plate chip. It also runs on
    `:hover` and `:focus-visible` through CSS alone.
  - `scanSweep(container, {duration})`: a xenon scan line with a soft trailing glow that
    sweeps top to bottom over an image or video box. It returns a controller with `stop()`
    and loops while a read is in progress.
  - `lockOn(boxEl)`: detection box corner brackets animate from 1.4× in to the box, then the
    box number pops (spring). Used on the Scan photo, the Live overlay and camera frames
    where the DOM draws boxes. Canvas overlays get an equivalent in their draw code.
  - `pulse(el)`: an attention pulse, used for new alerts.
  - `routeTransition(viewEl)`: the outgoing view fades out quickly (120 ms) and the incoming
    one rises in (240 ms). Wire it into `app.js` render without breaking focus management.
- **Signature moment, "the read":**
  1. The scan sweep plays while the server reads.
  2. Boxes lock on in left-to-right order.
  3. Each result row reveals with its plate flipping in and its ticks drawing.
  4. The list, alert and vehicle badges pop in last.

  The Scan page shows it in full. Live, Overview's latest reads and the plate detail hero
  use lighter versions. One read sequence takes about 1.2 s end to end at most. Never delay
  data: the text is in the DOM immediately, and animation only changes its presentation.

### Components (restyle in `app.css`)
- **Rail nav.** Glassy panel. The active item has a glowing amber "lane line" bar on its left
  edge that slides between items when the route changes (FLIP). Icons light up in their
  colour on hover.
- **Header.** The title gets the display treatment (Barlow Condensed 700, 34 px at desktop),
  with a subtle amber underline streak that draws in on route change.
- **Buttons.**
  - Primary: amber fill with a top highlight; hover lifts 1 px with an amber glow; press
    scales to 0.98.
  - Ghost: transparent with a line border; hover fills `--road-3`.
  - Danger: tail-light red text or border.
- **Panels.** 16 px radius, glassy (see Atmosphere), a 1 px `--line` border plus a faint top
  inner highlight. Hover lifts only on interactive panels.
- **Badges.** Pill badges with a coloured dot:
  - go: on your list;
  - amber: matched / possible match;
  - stop: alert;
  - xenon: live;
  - fog: neutral.
- **Plate chip.** Keep the plate face. Add the retroreflective sheen on hover and focus, a
  deeper emboss shadow at night, and the tick draw-in. Sizes stay the same.
- **Tables.** Row hover shows a xenon left edge and a faint highlight; new rows arrive with
  `reveal`.
- **Inputs.** Search and text fields get a xenon focus glow ring as well as the amber
  focus-visible outline. The amber outline stays the keyboard focus indicator; xenon is
  decoration only.
- **Switches and segmented controls.** The knob slides with the spring easing. The
  segmented control's active pill slides between options (FLIP).
- **Toasts** slide in from the bottom right with a spring and a coloured left glow bar.
  **Dialogs** scale 0.96 → 1 with a backdrop blur.
- **Alert banner.** It drops in from the top with the spring. A tail-light red beacon sweep
  loops slowly across its top edge while it is open; amber for a possible match. The bell
  swings on arrival.
- **Status dots** ("Live" connection, camera "Watching") pulse softly: xenon or green.
- **Empty states** get a small line illustration in inline SVG. Example: a road with dashed
  lane lines moving slowly toward a plate outline for "Nothing read yet". It stays
  lightweight.

### Per-page upgrades
- **Overview.**
  - A hero band: "Today on the road" with the four counts in 44 px display type, each
    counting up. Open alerts glow tail-light red when above 0.
  - The chart: xenon → dusk gradient bars that grow up from the baseline with a stagger; the
    current bucket is amber and glows.
  - Camera tiles show the live still with a scanline shimmer and a pulsing "Live" badge.
  - Latest reads arrive with reveal plus flipIn, and a brief headlight sweep highlights the
    new row.
  - Most-seen bars grow in.
- **Scan.**
  - The drop zone becomes an inviting target with an animated dashed "lane" border. On
    dragover it lights amber and the dashes move faster.
  - The full signature read, and the batch strip thumbnails pop in.
  - Video jobs get a road-style progress bar with lane dashes moving along the filled part,
    and timeline rows reveal.
- **Live.**
  - The viewfinder gets corner brackets, a subtle scanline, and a "REC" style xenon dot.
  - Boxes lock on, and the big readout plate flips on each new confirmed read.
  - The session log reveals new rows.
- **Cameras.**
  - Camera cards have a live frame with a scanline shimmer, a status pulse, and "in view"
    chips that slide in and out.
  - The dwell timers tick. Adding a camera plays a card reveal.
- **Plates.**
  - The filter bar's segmented control slides, and the table rows reveal with a stagger on
    each result change.
  - The count counts up.
  - **Plate detail:** the hero plate flips in with a glint, and the facts count up. The
    timeline is drawn as a road: a vertical dashed lane line connecting sightings, drawing
    downward as it enters.
- **Watchlist.** Rules reveal. The active switch springs. A new alert in the history pulses.
- **Settings.** Panels reveal with a stagger. The phone panel's QR code gets a slow
  scan-sweep, and the access-code plate flips in.

## Constraints
- **No layout shift from animation.** Animate only `transform`, `opacity`, `filter`, and
  clip or mask. Never animate layout properties.
- **Performance.** No long tasks over 50 ms from animation. Idle pages sit near 0% CPU once
  their entrance animations finish; slow atmosphere drift is allowed, and is checked in
  Chrome's performance panel through a headless trace or `requestAnimationFrame` counting.
- **Reduced motion.** It yields a complete, attractive static design.
- **Test rules.** Zero console errors, no horizontal scroll at 390 px, no `innerHTML`, and
  keyboard focus always visible.
- **Screenshots.** Refresh `docs/screenshots/` (the same 32 shots) at the end.

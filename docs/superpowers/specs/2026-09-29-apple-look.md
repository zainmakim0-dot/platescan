# The Apple look

Date: 2026-09-29. Ask: "Make the app like Apple. Use my plugin." The plugin is the user's
`apple-design` skill (`~/.claude/plugins/cache/apple-design-marketplace/apple-design/1.0.0/skills/apple-design/`:
SKILL.md plus references/tokens, components, layouts, animations, responsive, iconography,
dark-mode). It binds this work together with this spec; where they differ, this spec wins and
says why. Nobody is quizzed; every choice is made and stated here.

This replaces the "Night drive" look (spec 2026-09-28-web-redesign.md) on branch `apple`, cut
from `redesign`. What stays from before: no framework, no build, offline (no CDN), no
`innerHTML`, the copy rules, accessibility, performance rules, the plate chip as the hero
object, every feature and flow, and the motion.js helper API (restrained; see Motion).

## The idea
A native Mac app in a browser: Finder, Music, System Settings, Photos. Clarity, deference,
depth. The content (photos, plates, numbers) is the colour; the interface is white or black,
soft grey and one blue. Hierarchy from type size and weight, not boxes and glows. Lots of
breathing room. Motion only answers something that happened.

## Tokens (implement exactly; both themes; the theme follows the Mac unless the user picks one)

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#FFFFFF` | `#000000` | page |
| `--surface` | `#F5F5F7` | `#1C1C1E` | sidebar, grouped backgrounds, wells, table header |
| `--elevated` | `#FFFFFF` on `--surface`, `#FBFBFD` on `--bg` | `#2C2C2E` | cards, popovers, dialogs |
| `--text` | `#1D1D1F` | `#F5F5F7` | primary text (never pure `#FFF` on dark) |
| `--text-2` | `#6E6E73` | `#A1A1A6` | secondary text |
| `--text-3` | `#86868B` | `#8E8E93` | tertiary, only for text ≥ 17 px or non-essential hints ≥ 3:1 |
| `--accent` | `#0071E3` | `#2997FF` | links, primary buttons, focus ring, selection |
| `--separator` | `rgba(0,0,0,.06)` card border / `rgba(0,0,0,.1)` hairlines | `rgba(255,255,255,.08)` / `rgba(255,255,255,.12)` | card borders, dividers |
| `--control-line` | `rgba(0,0,0,.22)` | `rgba(255,255,255,.28)` | outlines of inputs and toggles (≥ 3:1) |
| `--green` / `--green-text` | `#34C759` / `#248A3D` | `#30D158` / `#30D158` | on your list, connected, saved |
| `--orange` / `--orange-text` | `#FF9500` / `#C93400` | `#FF9F0A` / `#FF9F0A` | possible match, attention |
| `--red` / `--red-text` | `#FF3B30` / `#D70015` | `#FF453A` / `#FF6961` | alerts, errors, delete |
| `--yellow` | `#FFD60A` | `#FFD60A` | detection boxes over photos and video (as the Camera app) |
| `--plate` / `--plate-ink` | `#F4F0E2` / `#1F3B8F` | same | plate face |

- **Why two deviations from the plugin.** Its `#86868B` secondary text is 3.6:1 on white and
  fails the project's 4.5:1 rule, so body secondary text is `#6E6E73` (apple.com's own
  secondary). The plugin names no status colours; these are Apple's system colours, with
  darker text variants where the fill colour fails 4.5:1 as text.
- **Shadows** from the plugin (`sm/md/lg`, light ≤ .12, dark ≤ .5). **Radii**: 8 buttons,
  inputs, badges; 12 cards; 18 dialogs and large photos; 980 px pills.
- **Cards: triple defense**, always: a background step, a 1 px `--separator` border, and at
  least `shadow-sm`.
- **Colour budget**: neutrals plus blue. Green, orange and red appear only as status (badges,
  dots, alert rows). No gradients except the plugin's allowed subtle ones; no glows, no
  atmosphere layer, no film grain, no scanlines.

## Type
- System stack: `-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'SF Pro Display', 'Helvetica Neue', Helvetica, Arial, sans-serif`.
  Tabular numbers with `font-variant-numeric: tabular-nums`. Drop Barlow Condensed and any
  other vendored display font (remove the files and their test entries) unless the plate chip
  needs its font: keep only what the plate face uses.
- App scale (a Mac app, not a landing page, so smaller than the plugin's web hero sizes):
  large title 34/700/-0.02em (page titles; 28 at ≤ 600 px), title 22/600 (section and panel
  titles), headline 17/600, body 15/400 line-height 1.47, callout 13/400, caption 12/400.
  Big numbers (Overview counts, plate facts) 40/600 tabular. No all-caps labels.

## Layout and components (restyle in `app.css`; the plugin's components.md and layouts.md)
- **Sidebar** (the rail): a macOS source list on `--surface` with a translucent material
  (backdrop blur allowed here and on the sticky header and floating surfaces only; not on
  scrolling cards). Items 32 px tall, 8 px radius; the selected item is a filled rounded
  highlight (`--accent` at 14% with `--accent` text and icon, or the macOS grey selection;
  pick one and state it). Icons are thin line icons in the SF Symbols style, 18 px. The
  phone tab bar follows iOS: translucent bar, icon over label, selected in `--accent`.
- **Header**: large title left-aligned, the search field (rounded 8, `--surface` fill, magnifier
  icon, ⌘K hint) and the theme control on the right. Sticky with the material when scrolled.
- **Buttons**: primary = `--accent` fill, white text, pill (980 px) or 8 px radius (choose one
  for the whole app); secondary = `--surface` fill with `--accent` text; plain = text only in
  `--accent`; destructive = `--red-text` text or red fill for the final confirm. Hover
  darkens slightly; press scales to .98; no glows.
- **Segmented control**: macOS style: a `--surface` track, the selected segment a white
  (dark: `#636366`) raised thumb with `shadow-sm` that slides (keep segPill).
- **Toggles**: iOS switches: `--green` on, grey off, white knob with a shadow, spring slide.
- **Inputs**: `--elevated`/`--surface` fill, 8 px radius, `--control-line` border; focus is a
  4 px `--accent` ring at 30–40% plus the border in `--accent` (this is the visible keyboard
  focus; it must pass 3:1 against the background).
- **Tables and lists**: inset grouped lists like System Settings: rows on a card, hairline
  separators inset from the left, 44 px minimum row height, hover `--surface`, the selected or
  new row a soft `--accent` tint. No coloured left edges.
- **Badges**: small pills, the status colour at ~14% background with the `-text` colour, a
  6 px dot where it helps. Neutral badges `--surface` with `--text-2`.
- **Plate chip**: keep the plate face and sizes; a quiet shadow (`shadow-sm`), no sheen or
  emboss glow; the confidence ticks stay (thin, `--plate-ink`/red as now).
- **Dialogs and sheets**: 18 px radius, `shadow-xl`, a dimmed backdrop with blur; enter with
  scale .96 → 1 and fade (300 ms, Apple ease).
- **Toasts**: small rounded cards bottom-centre (macOS notification feel), icon + text.
- **Alert banner**: a calm system banner: `--elevated` card with a red (or orange for a
  possible match) icon and text, slides down; no beacon sweep, no swinging bell.
- **Empty states**: a large SF-Symbols-style line icon (48 px, `--text-3`), a title (22/600),
  one line of `--text-2`, and one button. No illustrations.
- **Photos and video**: 12–18 px radius; detection boxes are rounded rectangles in `--yellow`
  (confirmed on your list: `--green`; alert: `--red`), 2 px, with a small label pill; the
  Live viewfinder is black in both themes (a camera view), with the iPhone Camera's yellow.
- **Charts**: bars with rounded tops in `--accent` at 35% opacity, the current bucket solid
  `--accent`; hairline gridlines; `--text-2` axis labels. Most-seen bars the same.

## Motion (the plugin's animations.md; restrained)
- Easing `--ease: cubic-bezier(.25,.1,.25,1)`; spring `cubic-bezier(.34,1.56,.64,1)` only for
  toggles and small confirmations. Durations 150 / 300 / 500 ms.
- Keep the motion.js API (every view calls it) but restrain the helpers:
  - `reveal`: fade + 8 px rise, 300 ms, stagger 30 ms, capped.
  - `countUp`: keep (numbers count on arrival), 600 ms, no odometer blur; plain digits.
  - `flipIn`: no split-flap. The plate fades in with a slight scale (.97 → 1), 300 ms; ticks
    fade in. Same signature and promise.
  - `glint`, `headlight`, `scanSweep` beacons: no sheen sweeps. `glint` becomes a no-op
    promise (keep the export); `headlight` a soft `--accent` tint fading out on the new row.
  - `scanSweep`: a translucent dim over the photo with a small native-looking activity
    spinner and "Reading plates…"; `stop()` fades it. Reduced motion: static dim + text.
  - `lockOn` / `drawLockBrackets`: rounded boxes fade and settle from scale 1.06 → 1, 250 ms;
    no corner brackets.
  - `pulse`: a soft scale 1 → 1.04 → 1 once, or a tint fade for rows.
  - `routeTransition`: fade out 120 ms, fade in 200 ms, no lift beyond 4 px.
  - Remove the atmosphere drift, grain, lane dashes, beacon sweeps, scanline shimmers, the
    sliding "lane line" rail indicator (the selected item simply highlights; a quick 150 ms
    cross-fade is fine) and the header underline streak.
- Theme change cross-fades colours (the plugin's theme transition) on the body and cards
  only, not on every element (performance).
- Reduced motion: nothing moves; everything still looks complete.

## Constraints (unchanged)
- Animate only transform, opacity, filter, clip/mask for anything that runs on data; the theme
  colour transition is the one allowed colour transition and is off under reduced motion.
- Contrast: text 4.5:1 on its surface in both themes, non-text 3:1; `scripts/check_contrast.py`
  updated to the new tokens and passing.
- Zero console errors, no horizontal scroll at 390 px, visible keyboard focus everywhere,
  no `innerHTML`, idle pages near 0% CPU.
- Every existing feature and flow still works; `uv run pytest -q` green; the 32 screenshots in
  `docs/screenshots/` refreshed at the end; the phone sign-in page (`LOGIN_CSS` in
  `platescan/security.py`) restyled to match.

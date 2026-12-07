---
name: Finance
description: A private, read-only money dashboard with the finish of a high-end consumer budgeting app.
colors:
  ground: "#f3f4f8"
  surface: "#ffffff"
  surface-2: "#eceef4"
  ink: "#0f1222"
  ink-2: "#3a3f55"
  muted: "#646a80"
  hairline: "#e6e8ef"
  indigo: "#4b3fe0"
  indigo-glow: "#7a6dff"
  indigo-soft: "#ecebff"
  on-indigo: "#ffffff"
  positive: "#0d8a4a"
  positive-soft: "#e3f6eb"
  negative: "#d23a3f"
  negative-soft: "#fdeceb"
  notice: "#8a5300"
  notice-soft: "#fff3df"
  neutral-soft: "#eceef4"
  ground-dark: "#0a0b10"
  surface-dark: "#15171f"
  surface-2-dark: "#1e212b"
  ink-dark: "#f2f3f8"
  ink-2-dark: "#c3c7d6"
  muted-dark: "#9297ab"
  hairline-dark: "#242734"
  indigo-dark: "#8c82ff"
  indigo-soft-dark: "#23204a"
  positive-dark: "#3fd48a"
  negative-dark: "#ff6f73"
  notice-dark: "#f5bf5c"
  cat-food: "#ef6a17"
  cat-shopping: "#c23fbf"
  cat-transport: "#2b7de9"
  cat-travel: "#0a9fb0"
  cat-home: "#9b4fd6"
  cat-utilities: "#a8b31f"
  cat-fun: "#f0a21a"
  cat-health: "#e04a7f"
  cat-care: "#9a7b0c"
  cat-services: "#2e9c8f"
  cat-loans: "#6b7285"
  cat-fees: "#7d6450"
  cat-gov: "#5c8a3a"
  cat-sent: "#0e5fa8"
  cat-received: "#13a066"
  cat-other: "#8a90a3"
  chart-1: "#4b3fe0"
  chart-2: "#0aa3b5"
  chart-3: "#f2691c"
  chart-4: "#e0398b"
  chart-5: "#12a067"
  chart-6: "#8a90a3"
typography:
  hero:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "3rem"
    fontWeight: 650
    lineHeight: 1.05
    letterSpacing: "-0.04em"
    fontFeature: "tnum"
  hero-laptop:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "3.5rem"
    fontWeight: 650
    lineHeight: 1.05
    letterSpacing: "-0.04em"
    fontFeature: "tnum"
  title:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "1.75rem"
    fontWeight: 700
    lineHeight: 1.1
    letterSpacing: "-0.03em"
  section:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "1.0625rem"
    fontWeight: 600
    letterSpacing: "-0.01em"
  body:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.45
  body-strong:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 550
    lineHeight: 1.45
  small:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 400
  micro:
    fontFamily: "Onest, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 550
  mono:
    fontFamily: "ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "0.75rem"
rounded:
  sm: "12px"
  md: "20px"
  pill: "999px"
  round: "50%"
spacing:
  gutter: "16px"
  panel: "20px"
  stack: "28px"
  row-gap: "12px"
  laptop-gutter: "40px"
components:
  panel:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.md}"
    padding: "20px"
  segmented:
    backgroundColor: "{colors.surface-2}"
    rounded: "{rounded.pill}"
    padding: "3px"
  segmented-item:
    textColor: "{colors.muted}"
    typography: "{typography.small}"
    rounded: "{rounded.pill}"
    height: "36px"
    padding: "0 14px"
  segmented-item-selected:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  icon-button:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.round}"
    size: "44px"
  icon-button-pressed:
    backgroundColor: "{colors.indigo-soft}"
    textColor: "{colors.indigo}"
  text-button:
    textColor: "{colors.indigo}"
    height: "44px"
    padding: "0 4px"
  search-field:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.pill}"
    height: "46px"
    padding: "0 14px"
  filter-input:
    backgroundColor: "{colors.surface-2}"
    rounded: "{rounded.sm}"
    height: "44px"
    padding: "0 12px"
  category-tile:
    rounded: "{rounded.round}"
    size: "40px"
  tag-positive:
    backgroundColor: "{colors.positive-soft}"
    textColor: "{colors.positive}"
    typography: "{typography.micro}"
    rounded: "{rounded.pill}"
    padding: "1px 7px"
  tag-neutral:
    backgroundColor: "{colors.neutral-soft}"
    textColor: "{colors.muted}"
    typography: "{typography.micro}"
    rounded: "{rounded.pill}"
    padding: "1px 7px"
  change-pill:
    backgroundColor: "{colors.positive-soft}"
    textColor: "{colors.positive}"
    rounded: "{rounded.pill}"
    padding: "3px 9px 3px 7px"
  change-pill-down:
    backgroundColor: "{colors.negative-soft}"
    textColor: "{colors.negative}"
  data-note-chip:
    backgroundColor: "{colors.notice-soft}"
    textColor: "{colors.notice}"
    typography: "{typography.small}"
    rounded: "{rounded.pill}"
    height: "28px"
    padding: "0 10px"
  tab-bar-item:
    textColor: "{colors.muted}"
    height: "52px"
  tab-bar-item-active:
    textColor: "{colors.indigo}"
  sidebar-item:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.sm}"
    height: "42px"
    padding: "0 12px"
  sidebar-item-active:
    backgroundColor: "{colors.indigo-soft}"
    textColor: "{colors.indigo}"
  command:
    backgroundColor: "{colors.surface-2}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
    padding: "4px 4px 4px 12px"
  demo-badge:
    backgroundColor: "{colors.indigo}"
    textColor: "{colors.on-indigo}"
    typography: "{typography.micro}"
    rounded: "{rounded.pill}"
    padding: "2px 8px"
---

# Design System: Finance

## Overview

**Creative North Star: "The Private Ledger, Finished Like a Flagship App"**

A personal money app for one owner, built to the finish of the best consumer budgeting apps. Every screen has one confident number, set large in Onest with tabular numerals; everything else steps back so that number and its curve read as the screen itself. Colour carries meaning, never decoration: indigo is the brand and the interactive voice, green and red say money in and money out, amber says "look at this note", and sixteen category colours each own one kind of spending everywhere it appears.

Surfaces are tonal, not boxed. A cool off-white ground holds white raised groups with a soft, diffuse shadow; there are no borders around sections, only hairlines between rows inside a group. Dark mode is a near-black ground with stepped tonal surfaces and brighter, lighter variants of every hue. The density is phone-first and generous: 60px transaction rows, 44px touch targets, 28px between sections. On a laptop the same system spreads into a sidebar and a two-column grid rather than stretching the phone column.

The system rejects the admin-panel default it replaced: grey ground with a bordered white card per section, one teal accent for everything, small grey labels used as titles, monochrome category bars.

**Key Characteristics:**
- One hero figure per screen (48px phone, 56px laptop) with tabular numerals and tight negative tracking.
- Indigo used sparingly: active nav, links, pressed icons, the net-worth curve, focus rings.
- Category colour plus a drawn line icon in a tinted round tile, carried through rows, bars and month stacks.
- Tonal layering with one soft shadow; hairlines only between rows.
- Pills for every chip, tag and segmented control; 20px corners on groups, 12px on inner elements.
- Hidden amounts keep their direction (a green "+" survives the mask).

## Colors

A cool, low-chroma neutral world lit by one indigo brand hue, a strict in/out pair, and a sixteen-colour category palette. Every token has a dark-mode twin, swapped wholesale under `prefers-color-scheme: dark`.

### Primary
- **Signal Indigo** (indigo): the only brand colour. Active tab and sidebar item, links and text buttons, the pressed hide-amounts icon, the net-worth curve and its gradient, focus outlines, caret and form accent, the DEMO badge. Dark mode lifts it to a lavender (indigo-dark) so it holds contrast on near-black.
- **Indigo Glow** (indigo-glow): appears only in the radial highlight of the brand mark.
- **Indigo Wash** (indigo-soft): the background of active sidebar items, pressed icon buttons, selection highlight, and accent tags.

### Secondary
- **Ledger Green** (positive) on **Mint Wash** (positive-soft): money in. Incoming amounts, the upward change pill, Income tags.
- **Debit Red** (negative) on **Blush Wash** (negative-soft): a falling net worth (the curve turns red), negative month totals, error banners, destructive actions.

### Tertiary
- **Amber Note** (notice) on **Cream Wash** (notice-soft): data-quality notes and the offline banner. Informational, never alarming.

### Category palette
Sixteen hues keyed to Plaid primary categories in `categories.ts` (food, shopping, transport, travel, home, utilities, fun, health, care, services, loans, fees, government, sent, received, other). Each colour appears at full strength for the icon stroke, bar fill and month-stack segment, and as a 14% wash behind the icon. Allocation charts on Investments use a separate six-step series (chart-1 to chart-6) that starts on indigo.

### Neutral
- **Cool Mist** (ground): the page ground. On phone the net-worth hero sits directly on it.
- **Paper White** (surface): raised groups, the tab bar, the laptop sidebar, the selected segment.
- **Soft Slate** (surface-2): inset fills: segmented tracks, inputs, the command block, skeleton blocks, hover and selected list rows.
- **Ink Navy** (ink): primary text and figures. **Slate Ink** (ink-2): icon buttons and sidebar labels. **Fog** (muted): metadata, day headings, axis labels, inactive tabs.
- **Hairline** (hairline): the 1px divider between rows inside a group, the sidebar edge, the chart scrub cursor.

### Named Rules
**The Colour Means Something Rule.** Every non-neutral colour on screen maps to one meaning: indigo is interaction, green is in, red is out or wrong, amber is a note, a category hue is that category. A colour never appears decoratively.

**The Category Is Its Colour Rule.** A category's colour and icon come only from `categoryStyle()`; the same category looks identical in a row tile, a progress bar and a month stack. Never assign category colours locally.

## Typography

**Display Font:** Onest (bundled as two woff2 subsets, variable 100 to 900), falling back to -apple-system and Segoe UI
**Body Font:** Onest
**Label/Mono Font:** ui-monospace / SF Mono / Menlo, only for copyable CLI commands

**Character:** A single geometric-humanist sans used at a real scale. Weight does most of the hierarchy work (550 for labels and names, 600 to 700 for figures and titles), and large figures tighten their tracking so numbers feel set rather than typed.

### Hierarchy
- **Hero** (650, 48px phone / 56px laptop, 1.05, -0.04em, tabular): the screen's one big number: net worth, invested total, spending headline.
- **Title** (700, 28px phone / 32px laptop, 1.1, -0.03em): the page title in the sticky header. Exactly one per screen.
- **Section** (600, 17px, -0.01em): headings above groups ("Balances", "Recent"), with an optional 13px indigo "See all" link aligned to the baseline.
- **Body** (400 or 550, 15px, 1.45): row names (550), descriptions and paragraphs (400).
- **Small** (13px): row metadata, freshness line, chips, segmented labels, filter labels.
- **Micro** (12px, 550): tags, axis labels, bar sub-lines, month-bar amounts.

### Named Rules
**The Tabular Money Rule.** Every money figure uses tabular numerals and never wraps, so columns of amounts align and digits don't shift while scrubbing.

**The One Title Rule.** The page title is the only large heading on a screen. Section headings stay at 17px; no uppercase labels, no letter-spaced captions above titles.

## Layout

Phone first. Content sits in a single column (max 680px) with 16px side gutters, sections stacked 28px apart, and bottom padding that clears the fixed tab bar plus the safe-area inset. The header is sticky: the page title on the left, 44px round icon buttons (hide amounts, refresh, settings) on the right, over a translucent ground with a backdrop blur.

At 1024px and above the app becomes a two-column shell: a 248px white sidebar with the brand mark, nav and Settings pinned to the bottom, and content up to 1160px wide with 40px gutters. Overview uses a named grid (hero across roughly two thirds, Balances and Month-to-date on the right, Recent below the hero); other screens use the same 1.65fr / 1fr split where they have a primary and a secondary column.

Inside groups, rows are three-part grids (leading tile or dot, flexible text, trailing amount) with 12px gaps and min-heights of 52 to 60px. Transactions are grouped by day under a muted 13px day heading, 18px between days.

## Elevation & Depth

Depth is tonal first, shadow second. Ground, surface and surface-2 step against each other; a raised group adds one soft two-layer shadow that reads as lift, not outline. Dark mode replaces the lift with a faint inner top highlight and a deep, wide shadow. Nothing else casts a shadow except the selected segment and the settings switch knob, which use small contact shadows.

### Shadow Vocabulary
- **Group lift** (`box-shadow: 0 1px 2px rgb(15 18 34 / 0.04), 0 8px 24px -12px rgb(15 18 34 / 0.12)`; dark: `0 1px 0 rgb(255 255 255 / 0.03) inset, 0 12px 32px -16px rgb(0 0 0 / 0.6)`): panels, the laptop hero, the search field.
- **Segment contact** (`box-shadow: 0 1px 3px rgb(15 18 34 / 0.12)`): the selected item in a segmented control.
- **Halo** (`box-shadow: 0 0 0 4px` of the line colour at 22%): the chart scrub marker and the "now" dot.

### Named Rules
**The No Box Rule.** Sections are never bordered. A group is raised by tone and the group shadow; rows inside it are divided by a 1px hairline. Groups are never nested inside groups.

**The Hero Sits On The Ground Rule.** On phone the net-worth hero and its curve sit directly on the ground, not in a panel; only on laptop does the hero get a raised surface.

## Shapes

Soft and consistent. Raised groups use 20px corners; inner elements (inputs, command blocks, list-row hover fills, sidebar items, month-bar columns, notes) use 12px. Every chip, tag, segmented control, change pill, data-note chip and the search field is a full pill. Category tiles, icon buttons, legend dots and chart markers are circles. Icons are drawn on a 24px grid with round 1.75px strokes and no fills (1.9px inside category tiles). Month-bar stacks round their top more than their base (8px over 4px).

## Components

### Buttons
- **Icon button:** a 44px circle with no fill, slate ink icon; hover fills surface-2; a toggled state (hide amounts) fills indigo-soft and turns the icon indigo.
- **Text button:** indigo, 550 weight, no fill, 44px tall. The default action style; the app is read-only, so filled primary buttons are reserved for the destructive confirm in Settings (red fill, pill).
- **Hover / Focus:** hover only under `(hover: hover)` so touch never sticks; focus is a 2px indigo outline offset 2px.

### Chips
- **Segmented control:** a pill track in surface-2 with 3px inset; the selected segment becomes a white pill with ink text and a contact shadow. Used for range chips under the chart, Spending's view switch and month windows.
- **Tags:** micro pills with a tone pair: neutral (Pending, Refund), positive (Income), accent (Invested), notice (possible reimbursement).
- **Change pill:** a pill under the hero showing the change with an arrow, green on mint or red on blush.
- **Data-note chip:** an amber pill ("1 data note") that expands on tap into a cream-washed list; Accounts opens it in full.

### Cards / Containers
- **Corner Style:** 20px.
- **Background:** surface on the ground.
- **Shadow Strategy:** group lift (see Elevation & Depth).
- **Border:** none; hairlines only between rows.
- **Internal Padding:** 20px (rows inside lists use 20px side padding and 6px top and bottom).

### Inputs / Fields
- **Search field:** a white pill with the group shadow, a leading muted icon and 16px text (prevents iOS zoom); focus adds a 2px indigo ring inside the shadow.
- **Filter inputs and selects:** borderless surface-2 fills with 12px corners, 44px tall, muted 13px labels above.

### Navigation
- **Phone tab bar:** fixed to the bottom on white with a hairline top edge; five icon-over-label items, 11px labels, 52px tall. Inactive items are muted; the active item turns indigo at 650 weight.
- **Laptop sidebar:** white, 248px, hairline right edge; 42px items with 12px corners; hover fills surface-2, active fills indigo-soft with indigo text. The brand mark is a 26px indigo rounded square with a radial glow.

### Category Tile (signature)
A round tile (40px in lists) filled with the category colour at 14% and the category's line icon at full colour, half the tile's size. It leads every transaction row and every category row; it is the stand-in for merchant logos, which are not fetched.

### Net-Worth Curve (signature)
A 2.5px round-capped line in indigo (red when the range falls) over a vertical gradient from 28% to 0% of the line colour, 170px tall on phone and 230px on laptop. Dragging scrubs a hairline cursor and a haloed marker along it and rewrites the hero figure and date. It draws in left to right over 1.1s. With under two points of history it shows a dashed hairline with a "now" dot and a sentence instead of an empty box.

### Money
Every amount renders through one component: tabular, no wrap. As a flow, money in gets a "+" and green; money out stays ink. With Hide amounts on, digits become a dot mask but money in keeps its "+" and green, and the hero mask stays full ink.

### Transaction Row
Day-grouped rows: category tile, name (550, ellipsised) over category and account in muted small text, and the amount (600) over an optional tag on the right. Pending amounts are muted.

### Category Row and Month Bars
Category rows show tile, name, amount, a 6px pill progress bar in the category colour that grows in, and a muted sub-line; tapping expands its transactions. Month bars stack category segments with 2px gaps at 72% opacity, full opacity when selected, under a surface-2 selected column.

### Command
A surface-2 block with the CLI command in 12px monospace (select-all) and a white Copy button that flips to a check for 1.5s. The dashboard never acts; it hands the owner the command.

### Motion
One easing curve (`cubic-bezier(0.22, 1, 0.36, 1)`) for every transition, 0.2 to 0.35s for state changes, a 6px rise-and-fade on entry, bars growing from the left, and the curve drawing in. All entry and loop animation sits behind `prefers-reduced-motion: no-preference`.

## Do's and Don'ts

### Do:
- **Do** give each screen one hero figure in the hero style, and one page title.
- **Do** take a category's colour and icon only from `categoryStyle()`, and show it as a tinted round tile.
- **Do** separate groups by tone and the group lift shadow, and rows by a 1px hairline.
- **Do** use pills for chips, tags, toggles and the search field; 20px corners for groups, 12px inside them.
- **Do** route every amount through Money so tabular numerals, direction and Hide amounts behave the same everywhere.
- **Do** keep indigo for interaction and the curve; use green for in, red for out or error, amber for notes.
- **Do** gate hover styles behind `(hover: hover)` and keep touch targets at 44px or more.
- **Do** design both themes: every new colour needs a dark-mode twin.

### Don't:
- **Don't** put a bordered card around a section, or nest a raised group inside another.
- **Don't** use small grey or uppercase letter-spaced labels as titles or as captions above titles.
- **Don't** colour category bars, tags or tiles with a single shared accent; the category's own hue carries it.
- **Don't** use colour decoratively, or introduce a second brand accent.
- **Don't** load fonts, icons or images from a CDN; everything is bundled (CSP `default-src 'self'`).
- **Don't** render third-party text (merchants, payees, memos) as HTML; plain text, ellipsised.
- **Don't** add filled primary buttons for actions; the dashboard is read-only and points to CLI commands.

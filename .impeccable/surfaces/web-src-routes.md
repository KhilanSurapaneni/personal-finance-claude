---
version: 1
slug: "web-src-routes"
primary_target: "web/src/routes"
related_targets: ["web/src/lib/components","web/src/app.css"]
---

## Scope

Mode: Operate. The whole dashboard PWA (Overview, Spending, Investments, Accounts, Profile, Settings), phone first, laptop second. Read-only; Hide amounts must keep working; third-party text stays plain text; CSP `default-src 'self'` (fonts bundled).

Job: open from the home screen and see net worth, investments and recent money in/out in seconds; dig into spending occasionally.

## Direction contract

THESIS: A private money app with the finish of the best consumer budgeting apps: one confident net-worth moment, colour that means category, and lists you can read at a glance. Refuses the admin-panel default (grey ground, white bordered card per section, one teal accent, small grey labels as titles).

OWN-WORLD: Onest (bundled, tabular numerals) at a real scale: 48px hero, 28px page titles, 17px section titles, 15px body. Cool off-white ground, white raised for grouped lists, and for the hero on laptop; on phone the hero sits on the ground as in Copilot, so the number and curve read as the screen itself rather than a card, no borders (tonal separation and soft shadow). Indigo brand accent used sparingly; positive green, negative red, neutral pending. A 16-colour category palette, each with a drawn line icon in a tinted round tile. Dark mode near-black with tonal surfaces.

STORY: The owner sees their net worth and its direction, scrubs the curve to any day, sees today's and yesterday's transactions with category icons, and taps into a category or a month. Health and data notes are one tap away, never in the way.

FIRST VIEWPORT: Phone: large page title with hide/refresh/settings icons; hero net-worth figure (48px) with change pill; gradient curve below (scrub swaps the hero figure and date); range chips under the chart; then cash/invested/owed breakdown and the start of Recent, grouped by day. Icon tab bar at the bottom. Laptop: left sidebar nav; hero and chart across two thirds with breakdown + month-to-date on the right; Recent and categories below.

FORM: Category standard executed at full fidelity (owner chose the Copilot-style canon). Signature move: the scrubbable gradient net-worth curve that rewrites the hero figure; category colour + icon carried through bars, rows and month stacks. seed: none (pinned) — owner: "I want to model the look and feel of this app like a high end budgeting app like Copilot money", then chose "Copilot-style" and "Redesign + top 5" ("New visual system, then recent transactions, chart, hidden-direction fix, banner and navigation"), which pins this first surface: Recent grouped by day with category tiles, the scrubbable gradient net-worth chart, hidden amounts keeping direction, data notes as a chip, icon tab bar on phone and sidebar on laptop.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Open decisions

- Merchant logos are out (no external fetches); category icon tiles stand in.
- Group totals on Accounts come only from shared queries (overview balances), never UI arithmetic.

---
name: Meeting recorder
description: A departure board for Google Meet recordings, ordered by time, with one lit colour for anything that needs a person.
colors:
  ground: "#E6E8EB"
  surface: "#FFFFFF"
  ink: "#0B0D10"
  slate: "#1C2127"
  steel: "#6B7178"
  rule: "#D9DBDE"
  rule-strong: "#0B0D10"
  alert: "#FFD400"
  alert-ink: "#0B0D10"
  placeholder: "#9AA0A6"
typography:
  display:
    fontFamily: "B612 Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "22px"
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: "0.04em"
  headline:
    fontFamily: "B612 Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "18px"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "normal"
  title:
    fontFamily: "B612 Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "13px"
    fontWeight: 700
    lineHeight: 1.45
    letterSpacing: "0.12em"
  subtitle:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.45
    letterSpacing: "normal"
  body:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "normal"
  body-secondary:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "normal"
  status:
    fontFamily: "B612 Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "0.08em"
  control:
    fontFamily: "B612 Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1
    letterSpacing: "0.1em"
  label:
    fontFamily: "B612 Mono, ui-monospace, SF Mono, Menlo, monospace"
    fontSize: "11px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "0.08em"
rounded:
  sm: "2px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  cell: "14px"
  base: "16px"
  lg: "18px"
  xl: "20px"
  gutter: "24px"
  tail: "72px"
components:
  button-primary:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.surface}"
    typography: "{typography.control}"
    rounded: "{rounded.sm}"
    padding: "10px 16px"
  button-primary-hover:
    backgroundColor: "{colors.slate}"
  button-primary-active:
    backgroundColor: "{colors.alert}"
    textColor: "{colors.alert-ink}"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    typography: "{typography.control}"
    rounded: "{rounded.sm}"
    padding: "10px 16px"
  button-ghost-hover:
    backgroundColor: "{colors.ground}"
  button-ghost-active:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.surface}"
  button-sm:
    padding: "7px 11px"
    typography: "{typography.label}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "9px 10px"
  field-label:
    textColor: "{colors.steel}"
    typography: "{typography.label}"
  panel:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.sm}"
  panel-head:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.title}"
    padding: "14px 18px 10px"
  status:
    textColor: "{colors.ink}"
    typography: "{typography.status}"
    padding: "2px 0"
  status-lit:
    backgroundColor: "{colors.alert}"
    textColor: "{colors.alert-ink}"
    typography: "{typography.status}"
    padding: "2px 8px"
  status-dim:
    textColor: "{colors.steel}"
    typography: "{typography.status}"
  verdict:
    textColor: "{colors.ink}"
    typography: "{typography.display}"
    padding: "2px 6px"
  verdict-lit:
    backgroundColor: "{colors.alert}"
    textColor: "{colors.alert-ink}"
    typography: "{typography.display}"
    padding: "2px 6px"
  nav-link:
    textColor: "{colors.steel}"
    typography: "{typography.control}"
    padding: "4px 0"
  nav-link-active:
    textColor: "{colors.ink}"
  toggle-track:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.sm}"
    width: "44px"
    height: "22px"
  toggle-track-on:
    backgroundColor: "{colors.ink}"
  flash:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.status}"
    padding: "12px 16px"
---

# Design System: Meeting recorder

## Overview

**Creative North Star: "The Gate Board"**

The dashboard is an airport departure board for a team's Google Meet calls. Everything is ordered by time. Paper-white panels sit on a grey concourse floor, edged with a single 1px ink line. Times, labels, status words and controls are set in B612 Mono, the typeface designed for Airbus cockpit displays, in uppercase with wide tracking; meeting titles and explanations are set in the operating system's own sans so they read as ordinary text. There are no cards, no stat tiles, no hero metric and no traffic-light colours.

One colour carries all the meaning: the yellow fill #FFD400 with black type. It appears only when a person has to do something (NOT READY, FAILED, NO BOT WAS SENT, CHECK) and stays until the thing is dealt with. "OK", "DELIVERED" and "WILL RECORD" are plain ink type; a good state does not need a colour. The board is read in the thirty seconds before a call, so density is high and calm: ruled rows, fixed columns, tabular numerals, and a single authored motion (the lit fill fading in once over 600ms).

The world is Operate mode. It accepts the system sans for titles and body on purpose, keeps motion to state changes, and makes every control a plain rectangle. The direction contract placed the wordmark and the person's email inside the status strip; the build moved them to a 56px top bar with the Meetings and Health links, and the strip now carries only the verdict, the last recording and the next meeting. The build is the record.

**Key Characteristics:**
- Time orders everything; rows are sorted by departure and arrivals by date.
- One alert colour, used as a fill, held until a person acts; no green, no red.
- Two faces with fixed jobs: B612 Mono for instrument text, system sans for prose.
- Paper panels with a 1px ink edge and one soft shadow; row dividers are a lighter 1px rule.
- Columns never move; narrow screens drop whole columns and reflow rows as whole cells.
- Controls are rectangles with 2px corners; forms end in a perforated boarding-pass stub.

## Colors

A near-monochrome instrument palette: one grey floor, white paper, ink, two greys for secondary text, and one yellow lamp.

### Primary
- **Gate Lamp** (`alert`, #FFD400): the only chromatic colour in the system. Used as a solid fill behind black type, never as a border, tint, icon colour or text colour. It marks states that need a person: the NOT READY verdict, a FAILED recording, a row where NO BOT WAS SENT, a health check marked FAIL or CHECK, the "!" badge on an error flash, the active press of a primary button, and text selection. It stays lit until the underlying state is resolved.
- **Lamp Ink** (`alert-ink`, #0B0D10): the type colour on a lit fill. Identical to Ink; it exists as its own token so a lit element never has to guess.

### Neutral
- **Concourse** (`ground`, #E6E8EB): the page background and the floor the panels sit on. Also the hover fill of ghost buttons and the background behind inline code in a "To fix" line.
- **Paper** (`surface`, #FFFFFF): panel, input, toggle track, flash and stub backgrounds. Also the text colour on ink buttons and the "OK" badge.
- **Ink** (`ink`, #0B0D10): all primary text, panel edges, column-header rules, button fills, input borders, the live-state dot, the focus ring, link colour and the nine-square mark in the top bar.
- **Slate** (`slate`, #1C2127): the hover fill of a primary button. Nowhere else.
- **Steel** (`steel`, #6B7178): every secondary voice: labels, column headers, reasons under a status word, helper copy, the "who" line in the top bar, inactive nav links, dim status words ("NOT RECORDING", "FINISHED", "—") and the "·" separators.
- **Row Rule** (`rule`, #D9DBDE): the 1px divider between rows of a board. Nowhere else.
- **Structure Rule** (`rule-strong`, #0B0D10): the 1px line around panels, under panel heads, under column headers, under the top bar and between status-strip cells. Same value as Ink, kept as a separate token because it names a different job.
- **Placeholder** (`placeholder`, #9AA0A6): input and textarea placeholder text only.

### Named Rules
**The One Lamp Rule.** #FFD400 is the only colour that is not grey or black, and it is always a fill with black type. It is lit only for a state a person must act on, and it holds until that state is gone. A good state is plain ink type. Never add a green, a red, or a second yellow.

**The Two Lines Rule.** The system draws exactly two kinds of line: a 1px ink line for structure (panel edge, panel head, column header, top bar, strip cell divider, input border) and a 1px #D9DBDE line between rows. A dashed 1px ink line is the one exception and it means "tear here" on a boarding-pass stub.

## Typography

**Display Font:** B612 Mono (with ui-monospace, SF Mono, Menlo, monospace)
**Body Font:** system sans (-apple-system, BlinkMacSystemFont, Segoe UI, Roboto, Helvetica Neue, Arial)
**Label/Mono Font:** B612 Mono, loaded from Google Fonts at 400, 700 and 400 italic

**Character:** A cockpit readout next to ordinary text. B612 Mono does the instrument work (times, labels, status words, counts, control labels, panel titles) and is the only face ever set in uppercase; the platform sans does the human work (meeting titles, reasons, helper copy) at 15px and is never uppercased or tracked. Numerals are tabular everywhere (`font-variant-numeric: tabular-nums` on the body), so times and dates line up down a column.

### Hierarchy
- **Display** (700, 22px, 1.15, 0.04em, uppercase, B612 Mono): the verdict at the top of the page only ("READY TO RECORD" plain, "NOT READY" on a lit fill). One per page.
- **Headline** (700, 18px, 1.2, B612 Mono): the time in the first column of the departures board ("20:11", "NOW") and the "2 h ago" figure in the status strip. Shrinks to 15px under 560px.
- **Title** (700, 13px, 0.12em, uppercase, B612 Mono): panel heads ("DEPARTURES · NEXT 7 DAYS", "RECORD NOW"). The wordmark in the top bar is the same face at 0.14em.
- **Subtitle** (600, 15px, system sans): the name of a meeting in a board row; 16px in the status strip. Links in a title are unadorned until hovered.
- **Body** (400, 15px, 1.45, system sans): the page default; health-check detail text.
- **Body secondary** (400, 13px, system sans, Steel): reasons, helper copy, the people list, stub hints, the "why" line under the verdict. The reason under a status word is 12px.
- **Status** (400, 12px, 0.08em, uppercase, B612 Mono): status words in a row ("WILL RECORD", "DELIVERED", "OK", "FAILED") and the record toggle label (0.06em).
- **Control** (400, 12px, 0.1em, uppercase, B612 Mono, line-height 1): button labels and nav links. Small buttons drop to 11px.
- **Label** (400, 11px, 0.08em, uppercase, B612 Mono, Steel): column headers, field labels, strip labels ("LAST RECORDING", "NEXT UP"), the date line under a time, panel-head meta text, and small mono links ("NOTES ↗", "WATCH ↗", "MEET ↗" at 0.06em).

### Named Rules
**The Instrument Face Rule.** If a string is a time, a count, a label, a status word, a control label or a panel title, it is B612 Mono, uppercase, tracked between 0.06em and 0.14em. If it is a meeting title, a reason or a sentence, it is the system sans, sentence case, untracked. Mono prose appears only inside inputs and in the per-row detail lines of a health check.

**The Tracking Ladder Rule.** Tracking grows with weight and role: 0.06em small links, 0.08em labels and status words, 0.1em controls and nav, 0.12em panel titles, 0.14em the wordmark. Body text is never tracked.

## Layout

One centred column, 1360px wide at most, with a 24px side gutter (14px under 560px). The page is a stack of full-width paper panels separated by 20px: a 56px top bar (mark, wordmark, Meetings and Health links, person and clock on the right), the status strip, the departures board, two boarding-pass forms side by side (420px and the remainder, 20px apart), then the arrivals board. `main` carries 24px top padding and 72px bottom padding.

The status strip is a three-cell grid (1.3fr / 1fr / 1fr, minimum 260/260/220px) with 1px ink dividers and 16px 20px cell padding, 96px minimum height. Boards are real tables: 11px uppercase Steel column headers, 10px 18px header padding, 14px 18px cell padding, a 1px Row Rule between rows, no zebra striping, no hover highlight. The time column is as narrow as its contents (`width: 1%`, nowrap). Forms place their fields 12px apart; the three date/time/minutes fields sit in a 10px-gapped three-column grid.

Responsive behaviour drops whole things rather than squeezing them. At 1000px: the strip becomes two columns with the third cell spanning full width under a top rule, and the boarding passes stack. At 820px: the People column disappears from both boards and the people list reappears under the meeting title; cell padding tightens to 12px; the three-field grid becomes two columns. At 560px: table headers hide, every row becomes a two-column grid (76px time column, then content; the arrivals board uses 96px and four columns so Notes and Watch sit side by side), the strip stacks into one column, panel heads stack, the person and clock leave the top bar, and the three-field grid becomes one column.

### Named Rules
**The Whole Cell Rule.** Columns never shift or shrink text to fit. A narrower screen drops an entire column by priority (People first, then the header row) and reflows each row as whole cells in a grid. Nothing is truncated with an ellipsis.

## Elevation & Depth

Flat paper on a grey floor. Every panel carries the same soft shadow (`0 2px 8px rgba(11,13,16,.08)`) and a 1px ink edge; the edge does the work and the shadow only lifts the paper off the floor. Nothing changes elevation on hover or focus. Inside a panel, depth is tonal and hairline-thin: a 1px ink line under a head, a 1px Row Rule between rows. A lit state is a flat fill, not a raised chip. Inputs are flat white with a 1px ink border; focus draws a 2px ink outline inset by 1px rather than a glow. Buttons have no shadow in any state.

### Shadow Vocabulary
- **Panel lift** (`box-shadow: 0 2px 8px rgba(11,13,16,.08)`): on every `.panel` at rest. The only shadow in the system.

### Named Rules
**The Flat Board Rule.** One shadow, applied to every panel, never to a control, never changed by state. If an element needs to stand out, it gets the lit fill or a 1px ink line, not more shadow.

## Shapes

Rectangles with the corners barely eased: panels, buttons, inputs, textareas and the toggle track all share a 2px radius. Status words and the verdict are sharp-cornered fills. The only circles are the 8px ink dot before a live status word and the two 16px notches cut into the edges of a boarding-pass stub (half-circles of Concourse grey with a 1px ink edge, clipped so the panel border appears to pass through them). The stub itself is a 1px dashed ink line across the panel. The nine-square mark in the top bar is a 3×3 grid of 18px total with 2px gaps. The external-link arrow is a 10px square SVG with a 1.6px stroke and square caps, the one icon in the system.

Lit fills are set with a negative left margin (-6px on the verdict, -8px on a status word) so the type stays on the column's left edge and the fill hangs outside it.

## Components

### Buttons
- **Shape:** rectangle with eased corners (2px); 12px B612 Mono, 0.1em, uppercase, line-height 1; 10px 16px padding; 150ms transition on background and colour.
- **Primary:** Ink fill, Paper text, 1px Ink border. Hover: Slate fill. Active: Gate Lamp fill with Lamp Ink text and border (the press shows the alert colour for the duration of the click). Disabled: 40% opacity, default cursor.
- **Ghost:** transparent fill, Ink text, 1px Ink border. Hover: Concourse fill. Active: Ink fill, Paper text. Used for row-level actions (Switch off, Open Meet, Retry).
- **Small:** 7px 11px padding, 11px type. The row-action size. Under 560px the label may wrap and aligns left.
- **Focus:** the global 2px Ink outline, offset 2px.

### Status words
- **Style:** 12px B612 Mono, 0.08em, uppercase, 2px vertical padding; inline-block.
- **Plain:** Ink text, no fill ("WILL RECORD", "DELIVERED", "OK").
- **Lit:** Gate Lamp fill, Lamp Ink text, 2px 8px padding, -8px left margin; fades in from transparent once over 600ms with the exponential ease-out ("FAILED", "NO BOT WAS SENT", "FAIL", "CHECK"). Reduced-motion users get the fill with no fade.
- **Dim:** Steel text, no fill ("NOT RECORDING", "FINISHED", "—").
- **Live:** Ink text preceded by an 8px filled ink dot, 8px gap, static ("JOINED RECORDING", "TRANSCRIBING").
- **Reason:** an optional 12px Steel sans line under the word, sentence case, untracked, 3px below.

### Verdict
- **Style:** 22px B612 Mono 700, 0.04em, uppercase, 2px 6px padding, -6px left margin, inline-block. One per page, top-left cell of the status strip.
- **Plain:** Ink text ("READY TO RECORD"). **Lit:** Gate Lamp fill, Lamp Ink text ("NOT READY"). A 13px Steel "why" line sits 6px below it.

### Cards / Containers (panels)
- **Corner Style:** 2px.
- **Background:** Paper.
- **Shadow Strategy:** the single panel lift (see Elevation & Depth).
- **Border:** 1px Structure Rule.
- **Head:** flex row, baseline-aligned, 14px 18px 10px padding, 1px Structure Rule underneath; a 13px 700 0.12em uppercase mono title on the left and an 11px Steel mono meta line on the right. Under 560px the two stack with a 4px gap and the meta aligns left.
- **Empty state:** a 14px Steel sans paragraph with 22px 18px padding, written as a plain instruction ("Nothing yet. A recording lands here about ten minutes after a meeting you were in ends.").

### Boards (tables)
- **Style:** full-width, collapsed borders. Column headers are Labels (11px Steel mono uppercase) with 10px 18px padding over a 1px Structure Rule; cells are 14px 18px, top-aligned, divided by 1px Row Rule, no divider after the last row. No zebra, no row hover.
- **Time cell:** 18px mono 700 with an 11px uppercase Steel date line under it ("20:11" / "FRI 16 OCT"; "NOW" / "IN CALL" for a call in progress).
- **Meeting cell:** 15px 600 sans title; a small mono "MEET ↗" link 10px to its right; the people list hidden until the People column drops.
- **Action cell:** right-aligned, as narrow as its ghost small button.
- **Filter:** a 12px 18px row above the arrivals board, under a 1px Structure Rule, holding a Label and a mono input at most 420px wide.

### Inputs / Fields
- **Style:** 1px Ink border, Paper fill, 2px corners, 9px 10px padding, 13px B612 Mono text, Ink caret, Placeholder grey hint text. A Label sits 5px above each field; fields are 12px apart.
- **Focus:** 2px Ink outline inset by 1px, no glow, no colour change.
- **Error / Disabled:** not styled; validation is native HTML (`required`, `pattern`, `type=url`).

### Record toggle
- **Style:** a 44×22px Paper track with a 1px Ink border and 2px corners; a 16px Ink square knob 2px from the top-left; a 12px 0.06em uppercase mono label 10px to the right.
- **On:** track fills Ink, knob turns Paper and slides 22px right over 150ms with the exponential ease-out. Keyboard focus draws the 2px Ink outline around the track.

### Boarding-pass stub
A form panel's footer: a 1px dashed Ink line across the top, 14px 18px padding, a 12px Steel sans hint on the left ("Joins as HireDue Recorder") and the primary button on the right, with 16px half-circle notches cut into both edges at the tear line. The stub is where the submit lives; nothing else goes in it.

### Flash
A 12px mono message under the top bar with a 1px Ink border, Paper fill, 12px 16px padding and 20px below. It opens with a badge: "OK" in Paper on an Ink fill for success, "!" in Lamp Ink on Gate Lamp for an error.

### Navigation
- **Style:** a 56px top bar (52px under 560px) under a 1px Structure Rule: the nine-square Ink mark, the wordmark (13px mono 700, 0.14em, uppercase), then the section links 22px apart, then the person's email and the IST clock on the right in 11px Steel mono.
- **Links:** 12px mono 0.1em uppercase, Steel, 4px vertical padding, 2px transparent bottom border. Hover: Ink. Active page: Ink text with a 2px Ink bottom border. No hover transition.

### Links in text
Ink, underlined with a 1px line offset 3px; hover thickens the line to 2px. External links in mono carry the 10px arrow SVG after the word, 4px gap. Links inside a meeting title are not underlined until hovered.

## Do's and Don'ts

### Do:
- **Do** set every time, count, label, status word, control label and panel title in B612 Mono, uppercase, tracked 0.06em to 0.14em (the Instrument Face Rule).
- **Do** keep meeting titles, reasons and helper copy in the system sans at 15px or 13px, sentence case, untracked.
- **Do** use #FFD400 only as a solid fill with #0B0D10 type, only for a state a person must act on, and keep it lit until that state is resolved (the One Lamp Rule).
- **Do** give every panel the same 1px ink edge, 2px corners and `0 2px 8px rgba(11,13,16,.08)` shadow, and nothing else a shadow.
- **Do** separate rows with a 1px #D9DBDE line and structure with a 1px #0B0D10 line (the Two Lines Rule).
- **Do** put a sentence-case reason under every status word that is not self-explanatory ("no Google Meet link", "bot scheduled").
- **Do** fade a newly lit fill in once over 600ms with `cubic-bezier(.19,1,.22,1)`, and give controls 150ms state transitions; honour `prefers-reduced-motion` by removing the fade.
- **Do** drop whole columns by priority (People at 820px, the header row at 560px) and reflow rows as whole cells.
- **Do** end a form panel in a boarding-pass stub holding the single submit button.
- **Do** use tabular numerals everywhere and keep times in the first column of a board.

### Don't:
- **Don't** add green, red, or any second colour for status. A good state is plain ink type.
- **Don't** use #FFD400 as text, border, icon colour or a tint; it is a fill with black type or nothing.
- **Don't** uppercase or track the system sans, and don't set body prose in the mono face.
- **Don't** build cards, stat tiles, pills with rounded ends or a hero metric; the status strip and the boards are the whole vocabulary.
- **Don't** add hover highlights, zebra stripes or row shadows to a board.
- **Don't** change elevation on hover or focus, or add a second shadow value.
- **Don't** animate anything on page load; the only authored motion is the lit fill's one-time fade and the 150ms control transitions.
- **Don't** truncate text with an ellipsis or let a column shrink its type; drop the column instead.
- **Don't** use a radius larger than 2px on anything that is not the live dot or a stub notch.
- **Don't** introduce an icon beyond the 10px external-link arrow; states are words, not glyphs.

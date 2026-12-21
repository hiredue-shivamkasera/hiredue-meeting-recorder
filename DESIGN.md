---
name: Meeting recorder
description: A shadcn/ui zinc dashboard played straight; white bordered cards on a zinc-50 field, Inter, badges that carry the recorder's state.
colors:
  background: "hsl(0 0% 100%)"
  foreground: "hsl(240 10% 3.9%)"
  primary: "hsl(240 5.9% 10%)"
  primary-foreground: "hsl(0 0% 98%)"
  border: "hsl(240 5.9% 90%)"
  muted: "hsl(240 4.8% 95.9%)"
  muted-foreground: "hsl(240 3.8% 46.1%)"
  ring: "hsl(240 5.9% 10%)"
  page-field: "#fafafa"
  badge-ink: "#18181b"
  badge-ink-soft: "#3f3f46"
  emerald-dot: "#10b981"
  emerald-icon: "#059669"
  emerald-text: "#047857"
  emerald-tint: "#ecfdf5"
  red-dot: "#ef4444"
  red-headline: "#dc2626"
  red-text: "#b91c1c"
  red-line: "#fecaca"
  red-tint: "#fef2f2"
  amber-text: "#92400e"
  amber-tint: "#fffbeb"
typography:
  headline:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "1.5rem"
    fontWeight: 600
    lineHeight: "2rem"
    letterSpacing: "-0.025em"
  title:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 600
    lineHeight: "1.75rem"
    letterSpacing: "normal"
  card-title:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "1rem"
    fontWeight: 600
    lineHeight: 1
    letterSpacing: "-0.025em"
  body:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: "1.25rem"
    letterSpacing: "normal"
    fontFeature: "\"cv11\", \"ss01\", \"tnum\""
  body-strong:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 500
    lineHeight: "1.25rem"
    letterSpacing: "normal"
  label:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 500
    lineHeight: 1
    letterSpacing: "normal"
  small:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 400
    lineHeight: "1rem"
    letterSpacing: "normal"
  group-row:
    fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 500
    lineHeight: "1rem"
    letterSpacing: "0.025em"
rounded:
  lg: "0.5rem"
  md: "calc(0.5rem - 2px)"
  full: "9999px"
spacing:
  "1": "4px"
  "2": "8px"
  "3": "12px"
  "4": "16px"
  "6": "24px"
  "8": "32px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-foreground}"
    typography: "{typography.body-strong}"
    rounded: "{rounded.md}"
    padding: "8px 16px"
    height: "36px"
  button-primary-hover:
    backgroundColor: "rgba(24, 24, 27, 0.9)"
  button-outline:
    backgroundColor: "{colors.background}"
    textColor: "{colors.foreground}"
    typography: "{typography.body-strong}"
    rounded: "{rounded.md}"
    padding: "8px 16px"
    height: "36px"
  button-outline-hover:
    backgroundColor: "{colors.muted}"
    textColor: "{colors.primary}"
  button-sm:
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  button-destructive-outline:
    backgroundColor: "{colors.background}"
    textColor: "{colors.red-text}"
    rounded: "{rounded.md}"
  button-destructive-outline-hover:
    backgroundColor: "{colors.red-tint}"
  input:
    backgroundColor: "transparent"
    textColor: "{colors.foreground}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "4px 12px"
    height: "36px"
  card:
    backgroundColor: "{colors.background}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
    padding: "24px"
  badge-secondary:
    backgroundColor: "{colors.muted}"
    textColor: "{colors.badge-ink}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "2px 8px"
  badge-success:
    backgroundColor: "{colors.emerald-tint}"
    textColor: "{colors.emerald-text}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "2px 8px"
  badge-destructive:
    backgroundColor: "{colors.red-tint}"
    textColor: "{colors.red-text}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "2px 8px"
  badge-warning:
    backgroundColor: "{colors.amber-tint}"
    textColor: "{colors.amber-text}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "2px 8px"
  badge-info:
    backgroundColor: "{colors.muted}"
    textColor: "{colors.badge-ink-soft}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "2px 8px"
  badge-muted:
    backgroundColor: "{colors.muted}"
    textColor: "{colors.muted-foreground}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
    padding: "2px 8px"
  switch-on:
    backgroundColor: "{colors.primary}"
    rounded: "{rounded.full}"
    width: "36px"
    height: "20px"
  switch-off:
    backgroundColor: "{colors.border}"
    rounded: "{rounded.full}"
    width: "36px"
    height: "20px"
  side-link:
    textColor: "{colors.muted-foreground}"
    typography: "{typography.body-strong}"
    rounded: "{rounded.md}"
    padding: "8px 12px"
  side-link-active:
    backgroundColor: "{colors.muted}"
    textColor: "{colors.primary}"
  nav-link:
    textColor: "{colors.muted-foreground}"
    typography: "{typography.body-strong}"
  nav-link-active:
    textColor: "{colors.foreground}"
---

# Design System: Meeting recorder

## Overview

**Creative North Star: "The Category Standard"**

This is a SaaS dashboard in the shadcn/ui zinc idiom, played straight. A white sidebar panel, a zinc-50 page field, white cards with a 1px zinc border and a 1px shadow, Inter at 14px, badges and switches and outline buttons. It refuses nothing the category does and it refuses invention: no themed world, no display face, no signature interaction, no memorable moment by design. The page is used for thirty seconds before a call and should disappear into the task.

Shivam chose this after seeing a themed direction built ("the design is too much. make it look like a saas dashboard using shadcn components"), and PRODUCT.md records it as a standing preference: familiar over expressive, every time. The whole system is therefore one neutral ramp (zinc) carrying every surface and every piece of text, with four status hues that appear only where the recorder's state is being reported: emerald, red, amber and zinc on badges, dots and one headline.

Density is the shadcn default: 24px card padding, 16px table cells, 36px controls. Tables live inside cards on laptops and become stacked rows on phones. Nothing moves except a 150ms colour change on hover and the switch thumb sliding.

**Key Characteristics:**
- shadcn/ui zinc theme compiled once from Tailwind into a committed stylesheet; no runtime framework
- One typeface (Inter 400 to 700) at a four-step ramp: 24, 18, 16, 14, with 12 for metadata
- White cards on a zinc-50 field, separated by 1px zinc-200 borders and a 1px shadow
- Status is a badge with a word in it; colour is never the only carrier
- Tables on screens 768px and wider, stacked rows below that
- Sidebar pinned on the left, collapsible to a 56px rail, remembered per browser

## Colors

A single zinc ramp does all the structural work; four muted status hues sit on top of it, each as a 50-tint background with a 700-shade word.

### Primary
- **Ink** (`hsl(240 5.9% 10%)`, zinc-900): the one filled button per card ("Send the recorder", "Create invite", "Apply"), the switch when on, the logo square, the focus ring, and selected text. Also the text of the secondary and outline badge tones.
- **Near-black text** (`hsl(240 10% 3.9%)`, zinc-950): all body and heading text; the hover colour of muted links.

### Neutral
- **Page field** (`#fafafa`, zinc-50): the body background behind the cards.
- **Surface** (`hsl(0 0% 100%)`): cards, the sidebar panel, the phone top bar, outline buttons, alerts, the switch thumb.
- **Hairline** (`hsl(240 5.9% 90%)`, zinc-200): every border (cards, table rows, inputs, the sidebar's right edge, the footer's top edge) and the switch track when off.
- **Muted fill** (`hsl(240 4.8% 95.9%)`, zinc-100): hover and active fill on sidebar links and outline buttons, the table group row, the avatar circle, the "To fix" box on the Health page, and the secondary, info and muted badge backgrounds.
- **Muted text** (`hsl(240 3.8% 46.1%)`, zinc-500): descriptions, table headers, timestamps, people lists, the footer, inactive nav links, icon tint in card headers.
- **Soft ink** (`#3f3f46`, zinc-700): the info badge word (in-progress states such as "Joined recording").

### Status
- **Emerald** (dot `#10b981`, tint `#ecfdf5`, word `#047857`, icon `#059669`): Ready, Delivered, Will record, In call, OK. The in-call table row gets the tint at 40% opacity.
- **Red** (dot `#ef4444`, tint `#fef2f2`, word `#b91c1c`, headline `#dc2626`, line `#fecaca`): Not ready, Failed, Fail. The headline shade is used once, on the Recorder card's "Not ready"; the line shade borders the Retry button and the error alert.
- **Amber** (tint `#fffbeb`, word `#92400e`): needs a person but is not broken: "Check" on a non-critical health row, "No bot was sent".
- **Zinc** (`{colors.muted}` with `{colors.muted-foreground}` or soft ink): Not recording, Finished, Skipped, and any in-progress state. Off is not an error.

### Dark mode (v5)
Every colour is a CSS variable (`glue/tailwind/input.css`, `:root` for light and `.dark` for dark); Tailwind classes such as `bg-muted`, `text-danger-foreground` and `border-warn-line` read them, so one class works in both themes. Dark is shadcn's zinc dark: page field `#09090b`, surfaces one step lighter (`hsl(240 6% 7%)`), hairlines and muted fills zinc-800, muted text zinc-400, and the ink button turns near-white with dark text. Status tints become deep 950-ish fills with 300/400-shade words, all at WCAG AA or better. The video player, thumbnail overlays and the up-next tiles stay dark in both themes. The choice (System, Light, Dark; System by default) is the button in the sidebar footer and the phone header, stored in localStorage and applied by `boot.js` before first paint. Do not add a raw palette class (`bg-red-50`, `text-zinc-700`) to a template; use the tokens, or the page breaks in dark.

### Folder colours (v6)
A folder can carry one of eight soft pastels: yellow, peach, rose, lavender, sky, mint, sage, sand (`folders.COLORS`). None is the default. Each is three tokens per theme on a `.fc-<name>` class in `input.css`: `--fc` (tile and chip fill), `--fc-ink` (words on it, at least 6.5:1 in light and 8:1 in dark) and `--fc-dot` (dots and a tile's left edge). Colour marks where a recording is filed, not its state, so it never replaces a status badge: missed meetings stay amber and failures stay red. It shows as a tinted folder chip, an 8px dot before a card's date, a dot in the Directories tree, a tinted folder tile, and the fill of calendar blocks.

A recording takes the colour of the folder picked for it in its folder picker (the dot beside a coloured folder). With no pick, or a pick from a folder it has left, it takes its first coloured folder in Directories' tree order: top-level folders by name, each followed by its subfolders by name. A scheduled meeting on the calendar takes the colour of the newest coloured recording in its repeating series. Only HireDue people and founders set a folder's colour; anyone who can file a recording can pick which colour it shows.

### Named Rules
**The Four-Tone Rule.** Emerald means it worked or will work; red means it failed or cannot work; amber means a person should look; zinc means off or still going. A state gets one of these four and nothing else, and the mapping does not change between pages.

**The Badge Carries the Word Rule.** Status colour appears only inside a badge, a 8px dot, or the Recorder card's headline, and the badge always contains the word. No row, cell, or button is coloured to signal state.

**The One Filled Button Rule.** Ink-filled buttons are for the action that submits a form; everything else is an outline button. A card has at most one filled button.

## Typography

**Display Font:** none. The system has no display face.
**Body Font:** Inter when the person has it installed, otherwise the system face (ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial). Since v5 nothing is downloaded from Google Fonts: that was a render-blocking request to another host on every cold load. Only weights 400 to 600 are used.

**Character:** One face at a short ramp, set with Inter's `cv11`, `ss01` and `tnum` features so numerals line up in tables and times. Nothing is tracked wide, nothing is uppercase except the table group row.

### Hierarchy
- **Headline** (600, 24px/32px, -0.025em): the page title ("Dashboard", "Meetings", "Health") and the value line in each of the three summary cards ("Ready", the last recording's title, the next meeting's title). The Recorder card's value turns red-600 when not ready.
- **Title** (600, 18px/28px): the Health page's verdict line ("Ready to record" / "Not ready").
- **Card title** (600, 16px, line-height 1, -0.025em): the heading of every card ("Upcoming", "Schedule a meeting", "Checks").
- **Body** (400, 14px/20px): table cells, card descriptions, inputs, buttons, the page subtitle. Meeting titles and check names are body at 500.
- **Label** (500, 14px, line-height 1): form field labels.
- **Small** (400, 12px/16px): timestamps, people lists, reasons beside a badge, the "Emailed to 2 people" line, the footer, badge text at 500.
- **Group row** (500, 12px, uppercase, 0.025em): the single divider row inside the Meetings table ("UPCOMING", "RECORDED") and its phone equivalent. This is a table section header, not an eyebrow; it appears nowhere else.

### Named Rules
**The One Face Rule.** One sans face for everything (Inter or the system face). Do not introduce a display, serif or monospace face for titles, numbers or status.

**The Numbers Line Up Rule.** `tnum` is on for the whole body, so times, dates and counts sit in columns without extra markup.

## Layout

The shell is a two-column flex layout: a 240px sidebar on the left and a content column that fills the rest. The sidebar is `position: sticky; top: 0; height: 100vh` from 768px up, with its own scroll, so it stays put while the page scrolls. The collapse button sets `data-sidebar="collapsed"` on `<html>`, which narrows the sidebar to 56px, hides every `.label`, centres the icons and flips the chevron; the choice is stored in `localStorage` and restored by an inline script before first paint so the rail never flashes open. Below 768px the sidebar is hidden and a 56px sticky top bar carries the logo square, three text links and the avatar.

Content sits in `main` with 16px side padding and 24px top padding on phones, 32px both from 640px up, inside a centred column capped at 1152px (`max-w-6xl`). The page header (title, one-line subtitle, clock on the right) has 24px below it. Cards stack with 24px gaps; the three summary cards sit in a 3-column grid at 768px and up with 16px gaps. The two action forms share a 5-column grid at 1024px and up (2 columns for "Record a running meeting", 3 for "Schedule a meeting"); below that they stack.

Tables render from 768px up and are replaced by stacked rows (`divide-y`, 24px side padding, 16px vertical) below. The People column hides below 1024px and its content moves under the meeting title as small muted text. The Actions column is fixed at 21rem so Notes, Watch, Email notes and Retry never wrap on the desktop table.

Breakpoints are Tailwind's: 640px (sm), 768px (md), 1024px (lg). Spacing follows Tailwind's 4px grid; the steps in use are 4, 8, 12, 16, 24 and 32px.

## Elevation & Depth

Depth is borders first, shadow second. Every surface sits on the zinc-50 field with a 1px zinc-200 border; a `0 1px 2px 0 rgba(0,0,0,.05)` shadow under cards, inputs and switch tracks is the only lift at rest. The only larger shadow is on the 16px switch thumb, so it reads as a knob on its track. Focus is a 2px ink ring offset by 2px on buttons and switches, and a 1px ink ring with no offset on inputs, selects and textareas. Hover never adds shadow; it changes a background or text colour over 150ms.

### Shadow Vocabulary
- **Rest** (`box-shadow: 0 1px 2px 0 rgba(0,0,0,.05)`): cards, inputs, textareas, selects, switch tracks.
- **Knob** (`box-shadow: 0 10px 15px -3px rgba(0,0,0,.1), 0 4px 6px -4px rgba(0,0,0,.1)`): the switch thumb only.

### Named Rules
**The Hairline Rule.** A surface is defined by its 1px zinc-200 border, not its shadow. If a border is missing, the shadow alone is not enough.

**The Flat Hover Rule.** Hover and active states change colour (muted fill, ink text) and never lift, scale or move.

## Shapes

Three radii. Cards, alerts and the "Record this meeting" row inside the form are 8px (`rounded-lg`). Buttons, inputs, selects, textareas, badges, sidebar links, the logo square and the "To fix" box are 6px (`rounded-md`). Switches, dots, the avatar circle and the Health page's 40px verdict icon are circles (`rounded-full`). Borders are always 1px in zinc-200, except the switch track, which has a 2px transparent border so the thumb sits inside it. Icons are lucide outlines at 16px with a 2px stroke, inlined as SVG; 14px inside small buttons, 20px in the Health verdict circle.

## Components

### Buttons
- **Shape:** 6px radius (`calc(0.5rem - 2px)`), 36px tall, 8px 16px padding, 14px/500, inline-flex with an 8px gap for a leading icon.
- **Primary:** ink on near-white (`{colors.primary}` / `{colors.primary-foreground}`); hover drops to 90% opacity ink. One per form.
- **Outline:** white with a zinc-200 border and foreground text; hover fills zinc-100. This is the default button; all row actions (Notes, Watch, Email notes, Open Meet, All N meetings) are outline.
- **Small:** 32px tall, 12px 0 padding, 12px text; used for every button that sits in a table row or card header.
- **Destructive outline:** red-200 border, red-700 text, white background; hover fills red-50. Used only for Retry on a failed recording.
- **Focus:** 2px ink ring with a 2px white offset. **Disabled:** 50% opacity, no pointer events.
- `.btn-ghost` (no border, hover fill) is compiled but no template uses it.

### Badges
- **Style:** 12px/500, 2px 8px padding, 6px radius, `white-space: nowrap`, a 1px border that is transparent on every tone except outline.
- **Tones:** secondary (zinc-100 / zinc-900), outline (zinc-200 border / zinc-900), success (emerald-50 / emerald-700), destructive (red-50 / red-700), warning (amber-50 / amber-800), info (zinc-100 / zinc-700), muted (zinc-100 / zinc-500).
- **Pairing:** a badge is usually followed by a 12px muted reason ("bot scheduled", "no Google Meet link"). On failed rows the error message sits under the badge in 12px muted text, capped at 20rem.

### Cards / Containers
- **Corner Style:** 8px.
- **Background:** white on the zinc-50 field.
- **Shadow Strategy:** rest shadow (see Elevation).
- **Border:** 1px zinc-200.
- **Internal Padding:** header 24px with a 6px gap between title and description; content 24px with no top padding. Cards that hold a table drop the horizontal and bottom content padding so rows run edge to edge, and the first and last cells carry 24px padding to line up with the header.
- **Summary card:** header padding reduced to 8px below, title at 14px/500 with a 16px muted lucide icon on the right; the value line is the headline style; a 12px muted line and, if there are actions, a row of small outline buttons 12px below.

### Inputs / Fields
- **Style:** transparent background, 1px zinc-200 border, 6px radius, 36px tall, 4px 12px padding, 14px text, rest shadow, muted placeholder. Textarea: 60px minimum, 8px 12px padding. Select: same box as input. Search input: 32px left padding with a 16px muted search icon absolutely placed at 10px.
- **Label:** 14px/500, line-height 1, 8px above the field; an optional hint in 400 muted text inline ("Agenda (optional, appears in the notes)"). Help text under a field is 12px muted.
- **Focus:** 1px ink ring, no offset, border unchanged. **Disabled:** 50% opacity, not-allowed cursor.
- **Form rhythm:** 16px between fields, 8px between a label and its field; related fields (date, time, minutes) sit in a 3-column grid from 640px up.

### Switch
- **Track:** 36 by 20px pill, 2px transparent border, rest shadow; ink when on, zinc-200 when off. 150ms colour transition.
- **Thumb:** 16px white circle with the knob shadow, slides 16px over 150ms.
- **Markup:** a `<button role="switch" aria-checked>` inside a one-field POST form, so it works without JavaScript; the form in "Schedule a meeting" uses a `<label>` around a visually hidden checkbox instead.

### Navigation
- **Sidebar link:** 14px/500 muted text, 16px lucide icon, 12px gap, 8px 12px padding, 6px radius; hover and active fill zinc-100 and turn the text ink. The Health link carries an 8px dot (emerald or red) at its right edge, and a 6px version pinned to the icon's corner when the rail is collapsed.
- **Sidebar frame:** 56px top row with the 24px ink logo square, the name at 14px/600, and a 28px collapse button; 8px padding around the link list; a bottom row with a 32px zinc-100 avatar showing the first two letters of the email, name at 14px/500 and email at 12px muted.
- **Phone top bar:** 56px, sticky, white with a bottom hairline; logo square, three 14px/500 text links (muted, foreground when active, no fill), avatar on the right.

### Table
- **Style:** 14px, full width inside a card. Header cells 40px tall, 16px side padding, 500 weight, muted, left aligned, with a bottom hairline. Body cells 16px padding, middle aligned, a bottom hairline on every row but the last, hover fills zinc-100 at 50%.
- **Group row:** a single full-width cell with zinc-100 at 60%, 8px vertical padding, 12px uppercase 500 muted text; divides "Upcoming" from "Recorded" on the Meetings page.
- **In-call row:** emerald-50 at 40% as the row background, "Now" / "in call" in the When column.
- **Phone rows:** the same data as a stacked block: title at 500, a 12px muted line with date and people, the badge on the right, actions in a wrapping row 12px below.

### Alert
- **Style:** white, 1px border, 8px radius, 12px 16px padding, 14px text, a 16px icon with a 12px gap. Default tone uses the zinc hairline and a check-circle icon; `alert-bad` uses a red-200 border, red-700 text and an alert-circle icon. Used for the flash message after a POST, 24px above the page content.

### Library, watch page and calendar (v2)
- **Navigation:** five sidebar links (Dashboard, Recordings, Calendar, Meetings, Health). Below 768px they move to a fixed bottom tab bar with a 20px icon over an 11px label, because five text links do not fit a 390px top bar.
- **Folder tree:** a card holding 14px tree links (16px folder icon, name, count on the right in 12px muted). Each level indents 14px. The pencil that opens "Edit folder" replaces the count on hover and on the selected folder. Below 1024px the tree becomes a folder `<select>` above the list.
- **Menus and dialogs:** row menus are `<details>` popovers; dialogs are `<dialog>` opened from `#id` links, so both work without JavaScript. Floating layers are the one place a larger shadow is allowed: menus take shadcn's popover shadow (`shadow-md`), dialogs and the Access side sheet `shadow-lg`, over a zinc-950 backdrop at 40%.
- **Player:** a 16:9 zinc-950 frame with an 8px radius; empty states sit inside the frame in zinc-100/zinc-400 text so a missing video reads as "this is where the video would be".
- **Action bar:** one card under the folder line holding a single row: Download, Upload to YouTube, Upload to Drive, Create Google Doc, then (founders only) a ghost Delete in danger ink pushed to the far end. Once the Drive copy exists, Copy Drive link carries a joined icon button that opens it on Drive. Status lines (failures, the YouTube-removed notice, "Notes emailed to N people") sit under a hairline inside the card. Email notes and Access are extra-small ghost buttons at the end of the attendees line, and Folders at the end of the folder line; below 640px they drop under their line, left-aligned. Download is the only filled button. Running actions are disabled outline buttons with a spinner (motion-safe only); failed actions turn into a destructive-outline "Try again" button with the error in a red-50 line below.
- **Transcript:** a two-column list (60px timestamp, text). The speaker name prints once per turn in 12px semibold. The line being spoken gets the muted fill.
- **Up next:** 128 by 72px zinc-900 thumbnails with the length in an 11px badge, YouTube-style, grouped under 12px muted labels ("Earlier in this series", "In <folder>", "Recent").
- **Calendar blocks:** recorded is ink (zinc-900 on white text) because it is the clickable thing; scheduled is a dashed zinc-400 outline; missed is amber-100 with amber-950 text and an amber-300 border, the "a person should look" tone, and starts with the word "Missed" (scheduled blocks with "Scheduled") so the state survives truncation. The grid always reaches the current hour so the now-line is never off the bottom. The week grid's now-line is red-500, Google Calendar's convention; it is a clock, not a status, and is the one red element that does not mean "failed".
- **Micro text:** 11px is used only for tab-bar labels, chips, the hour gutter and thumbnail length badges.

### Upload video and resource usage (v7)
- **Upload video:** an outline button beside Send recorder in the Meetings and Directories headers, for HireDue people and founders only. Its dialog asks for the file, a title (the file name), when it was recorded (the file's date, India time), optional people and optional folders (a checklist indented by depth, with each folder's colour dot). While the file goes up, the fields give way to the file name, a percentage and an 8px ink bar on a muted track; the bar is ink, not a status colour, because an upload in progress is neither good nor bad yet. Cancel upload replaces Close, and Escape or a backdrop click cannot hide a running upload. An uploaded recording's card carries an "Uploaded" tag; its watch page says "Uploaded by" with the uploader's name. An audio file is a transcript-only recording.
- **Resources card on Health:** four tiles (CPU, Memory, Disk, Blob storage) above the checks: a 24px number, a 12px muted line, then a 32px sparkline of the last hour (CPU, memory) or a meter (disk). The number turns warn or danger ink past usage.THRESHOLDS (disk 80/90%, memory 85/95%, CPU's five-minute average 85/95%) and a badge beside the label carries the word (OK, High, Critical), so colour is never alone. Meter fills use the dot shades (emerald, amber, red 500). Blob storage says when it was last counted ("as of 11:45").

### Delete, Recently deleted and the daily check (v8)
- **Delete recording…:** founders only, the last item of a card's ⋮ menu (in danger ink, after a separator) and a ghost "Delete" (red trash icon and word) at the far end of the watch page's action row. It opens one confirmation dialog per page that says what happens (hidden now, restorable 30 days, then removed for good) and names the copies on YouTube, Drive or Docs that stay. The submit is a destructive-outline button, not a filled one.
- **Recently deleted:** the last entry of the Directories sidebar, below a hairline, founders only, with a trash icon and a count. Rows carry a 128 by 72 thumbnail, title, date, "Deleted by X on date · removed for good on date (in N days)", an outline Restore and a destructive-outline Delete now that asks again in a dialog. A deleted recording's watch page opens with an amber banner (a person should look) holding the same two buttons; its action bar is gone.
- **Daily Meet check row on Health:** the usual badge and detail, then the last 14 runs as 8px dots (emerald pass, red fail, muted skipped or interrupted), each with its result in the title. Founders get Run check now and, after a failure, the bot's screenshot, as extra-small outline buttons.

## Do's and Don'ts

### Do:
- **Do** put every new surface in a white 8px card with a 1px zinc-200 border and the rest shadow, on the zinc-50 field.
- **Do** report state as a badge with a word, in one of the four tones (emerald, red, amber, zinc), with the reason in 12px muted text beside it.
- **Do** use outline buttons by default and reserve the ink-filled button for the one action that submits a form.
- **Do** keep tables for 768px and up and provide a stacked `divide-y` row version for phones with the same data.
- **Do** inline lucide outline icons as SVG at 16px (14px in small buttons) with `stroke-width="2"` and `aria-hidden="true"`.
- **Do** make every control work as a plain HTML form; the only script is the sidebar's one-line collapse toggle.
- **Do** keep the type ramp to 24 / 18 / 16 / 14 / 12 in Inter 400 to 600.

### Don't:
- **Don't** introduce a second typeface, a themed world, or a "memorable moment"; the standing brand commitment is the shadcn/ui dashboard idiom, played straight.
- **Don't** colour a row, cell, button or heading to signal status; the Recorder card headline and the Health verdict are the only coloured text, and both sit next to a dot or icon that carries the same state.
- **Don't** use a shadow larger than `0 1px 2px 0 rgba(0,0,0,.05)` on anything but the switch thumb, and don't lift elements on hover.
- **Don't** animate anything beyond 150ms colour transitions and the switch thumb's 150ms slide; no pulsing dots, no entrance motion.
- **Don't** use uppercase or wide tracking outside the table group row.
- **Don't** use solid status fills (emerald-500, red-500) for anything larger than an 8px dot.

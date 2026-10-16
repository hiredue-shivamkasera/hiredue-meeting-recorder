---
version: 1
slug: "glue-recorder-glue-templates-dashboard-html"
primary_target: "glue/recorder_glue/templates/dashboard.html"
related_targets: ["glue/recorder_glue/templates/base.html","glue/recorder_glue/templates/status.html"]
---

# Surface brief: meetings dashboard (glue/recorder_glue/templates/dashboard.html, base.html, status.html)

Scope: the dashboard at /glue/ and the health page at /glue/status. Visitor mode: Operate.
Audience and job: a HireDue team member on a laptop, minutes before or after a Google Meet. Task: see in seconds whether the recorder is good to go and what it will record next; find the Doc and video of a meeting they were in; occasionally send the recorder into a running call, book a meeting, or switch recording off. Proof and content: live health checks, the real calendar, real recordings. Constraints: server-rendered Jinja2, no JS framework, works without JS except the filter box, hiredue.com users only, each person sees only their own meetings.
Chosen direction: Gate Board (user chose this competitive challenger over the assigned Control Room). Memorable moment: a row that changes moves in place and stays lit until someone deals with it.
Unresolved: who else counts as admin.

## Direction contract

THESIS: Meetings are departures. The page is a departure board ordered by time, with one lit colour reserved for anything that changed or went wrong, and a boarding-pass stub for each action. It refuses the card grid with a status pill: no cards, no stat tiles, no hero metric.

OWN-WORLD: The gate-board world's own materials, taken from its quality bar: concourse ground #E6E8EB, white surface panels #FFFFFF with a 1px #0B0D10 rule, ink #0B0D10, slate #1C2127, steel #6B7178 for secondary text, one alert colour #FFD400 as a fill with black type, used only for states that need a person (not ready, failed, no bot) and held until resolved; no green, no red. Two faces: B612 Mono (the Airbus cockpit face, Google Fonts) for every label, time, status word and number, uppercase labels at 11px with 0.08em tracking, times at 18px 700 tabular; the system sans for titles and body at 15px. Rows are ruled by 1px #D9DBDE lines, columns fixed, no zebra, panels carry a 0 2px 8px rgba(11,13,16,.08) shadow. Controls: primary is a black rectangle with white mono uppercase label, 2px radius; secondary a 1px ink outline; inputs 1px ink border, mono text; the boarding-pass panels end in a perforated stub (dashed 1px rule, notched edges) holding the submit control.

STORY: The visitor reads the top strip, "READY TO RECORD, last recording Recorder test T3 2 h ago, delivered", and knows nothing is on fire. They scan the board, find their next meeting by time and see WILL RECORD. If something is amber, they read the reason in the same row and act with the control at its end. After a meeting they scroll to the arrivals board and open Notes or Watch.

FIRST VIEWPORT: Full width, 1440. Row 1, 72px: the status strip, a paper panel: left, "MEETING RECORDER" in uppercase small caps and the person's email; centre, the verdict in 22px 700 uppercase ("READY TO RECORD" plain, or "NOT READY" on amber) with one line of reason; right, "LAST RECORDING" label and "Recorder test T3 · 2 h ago · delivered" with the two links. Row 2: the departures board, a paper panel the full width, ruled rows 56px tall: TIME (20px, tabular), MEETING (title, people under it in secondary ink), RECORDER (uppercase status word + reason), ACTION (switch). "Recording now" rows sit first, with a filled black dot before the status word. Row 3, two boarding passes side by side, 420px each: RECORD NOW (one field, stub with the black button) and BOOK A MEETING (title, date, time, minutes, attendees, agenda, record toggle, stub with the button). The arrivals board (past recordings: DATE, MEETING, PEOPLE, NOTES, WATCH, STATUS) begins at the bottom edge of the viewport with its filter field. Primary action: the switch at the end of the next meeting's row and the RECORD NOW stub.

FORM: Gate Board (boarding pass + live gate board), dealt as challenger 4, verdict competitive, chosen by the user over assigned index 5 (Control Room); seed key b3e599d1. Raises kept from the round: time orders everything; a change holds its colour until seen; columns never move, narrow widths drop whole columns by priority; rows reflow as whole cells. Signature interaction: a row whose state changed (failed, now recording) is lit amber or dotted and holds; the lit fill fades in once over 600ms with an exponential ease-out; nothing else moves. Motion grammar: 150ms state transitions on controls, no page-load choreography.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

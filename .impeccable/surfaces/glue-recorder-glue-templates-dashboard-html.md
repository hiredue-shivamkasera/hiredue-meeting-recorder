---
version: 1
slug: "glue-recorder-glue-templates-dashboard-html"
primary_target: "glue/recorder_glue/templates/dashboard.html"
related_targets: ["glue/recorder_glue/templates/base.html","glue/recorder_glue/templates/status.html","glue/recorder_glue/templates/meetings.html"]
---

# Surface brief: meetings dashboard (glue/recorder_glue/templates/dashboard.html, base.html, status.html)

Scope: the dashboard at /glue/ and the health page at /glue/status. Visitor mode: Operate.
Audience and job: a HireDue team member on a laptop, minutes before or after a Google Meet. Task: see in seconds whether the recorder is good to go and what it will record next; find the Doc and video of a meeting they were in; occasionally send the recorder into a running call, book a meeting, or switch recording off. Proof and content: live health checks, the real calendar, real recordings. Constraints: server-rendered Jinja2, no JS framework, works without JS except the filter box, hiredue.com users only, each person sees only their own meetings.
Chosen direction: the category standard, taken by the user after seeing the Gate Board built ("the design is too much. make it look like a saas dashboard using shadcn components"). Reference products: shadcn/ui's own dashboard examples. Memorable moment: none by design; the page should disappear into the task.
Unresolved: who else counts as admin.

## Direction contract

THESIS: A SaaS dashboard played straight: a page header, a row of summary cards, tables inside cards, outline buttons and badges. It refuses nothing the category does; it refuses invention.

OWN-WORLD: shadcn/ui zinc theme (page field zinc-50 with white bordered cards, sidebar a white panel with a 1px border, foreground zinc-950, muted zinc-100, muted-foreground zinc-500, border zinc-200, primary zinc-900 on white, destructive red-500, radius 0.5rem), Tailwind utilities compiled to one stylesheet, Inter at 14px body with tabular figures, lucide icons at 16px, 1px borders, shadow-sm on cards, inputs and switches. Status colours: emerald for ready and delivered, red for failed and not ready, amber for needs-attention, zinc for off.

STORY: The visitor reads the three cards (Recorder, Last recording, Next up), scans the Upcoming table for their meeting and its badge, uses the switch if needed, and finds past notes and video in the Recorded table with Notes, Watch and Email notes buttons.

FIRST VIEWPORT: 56px header with name, Meetings and Health links, user email. Page title "Meetings". Three cards in a row. Then the Upcoming card with its table. Below the fold: the two action cards and the Recorded card.

FORM: The category standard (canon), chosen by the user over the dealt directions; seed key b3e599d1. Signature interaction: none; switches and buttons use 150ms transitions.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

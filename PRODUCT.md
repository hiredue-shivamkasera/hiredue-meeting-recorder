# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

HireDue's eight-person team, on laptops, between or during Google Meet calls. Primary user: a team member who wants to know, in seconds, whether the recorder will take care of their next meeting, and to find the notes and video of a meeting they were in. Admin user (Shivam, founder): the same, plus every meeting and the health of the system. (Inferred from the brief; not interviewed.)

## Product Purpose

Record every Google Meet the team invites recorder@hiredue.com to, without anyone installing anything: a bot joins, records, transcribes Hindi and English, writes notes into a Google Doc in the team's own template, and uploads the video to YouTube as unlisted. The dashboard is where the team sees that this is happening, finds what was recorded, and intervenes: send the recorder into a running call, schedule a meeting, switch recording off for one meeting. Success: nobody loses a meeting because they assumed the recorder was working when it was not, and nobody has to ask where the notes are.

## Positioning

A recorder that is a member of the Workspace, not an app on anyone's machine: it signs in as recorder@hiredue.com, so Meet admits it without a knock, and everything it produces lands in the team's own Drive, Docs template and YouTube channel, with access following the invite list. (Factual; from the implementation plan.)

## Operating Context

Google Workspace (Calendar, Meet, Drive, Docs), YouTube channel "HireDue Recorder", Attendee (self-hosted bot platform) on an AWS EC2 instance, S3 for the files, Amazon Bedrock for notes and speech to text, Cloudflare Access in front of everything with email-code sign-in for hiredue.com addresses. The dashboard lives at meetings.hiredue.com/glue/ and is used right before a meeting (30-second check), right after one (find the Doc), and occasionally to manage meetings. Mixed Hindi and English transcripts. Times are India Standard Time.

## Capabilities and Constraints

- A meeting is recorded when recorder@hiredue.com is on the invite, the invite has a Google Meet link, the title does not contain [no-rec], and nobody switched it off on the dashboard.
- The bot joins at the start time, waits up to 20 minutes for the first person, leaves 5 minutes after the last person.
- Outputs per meeting: Google Doc (Notes tab in the team template, Transcript tab), unlisted YouTube video with the Doc link in its description, Drive folder Meeting Recordings/YYYY-MM.
- Access: each person sees only meetings they were invited to; admins see all. Docs are shared with invitees (colleagues edit, guests read). The video link is written into the Doc only when every invitee is a colleague; otherwise the Doc points staff to the dashboard.
- Dashboard actions: record a running Meet link now; schedule a meeting on recorder@'s calendar (recorded or not); switch recording off/on per upcoming meeting; email a recording's notes as plain text to the invitees (plus the sender); retry a failed delivery.
- Health: Attendee API and containers, calendar connection, Google tokens, AI models, disk, bots lined up for the next 24 hours, recent recordings. Since v7 it also shows the VM's CPU, memory and disk use and the size of the recordings bucket, read in the background.
- Daily Meet check (v8): every morning the recorder sends a bot into a Meet call of its own and checks it starts recording within 10 minutes; Health shows the result and the last 14 runs, and a failure emails the founders.
- Upload video (v7): HireDue people add a recording made elsewhere (video or audio, up to 8 GB). The file goes from the browser straight to Blob storage; the glue transcribes it in 10-minute chunks through the AI host, writes notes, and makes a thumbnail. After that it is a recording like any other.
- No notes email is sent automatically (decided 2026-10-16); a person sends it from the Recorded table when wanted. Every Doc's header table carries the Meet link. Recordings are kept until a founder deletes one (v8): it is hidden at once, restorable for 30 days from Directories, Recently deleted, then its video, images, transcript and notes on the site are removed; YouTube, Drive and Doc copies stay.
- Server-rendered HTML (FastAPI + Jinja2), no build step, no JavaScript framework. Must work without JavaScript except for the client-side filter box.
- Undecided: who counts as admin beyond Shivam (ADMIN_EMAILS); a Calendly-style booking page (explicitly later).

## Brand Commitments

Name: "Meeting recorder" (internal tool). Voice: plain, direct, no marketing. Shivam's standard for documents is the team's hand-written meeting-notes template: clean, quiet, Google Docs defaults. No logo or brand assets are in play for this tool.

Standing visual preference (Shivam, 2026-10-16, after seeing the gate-board direction built): the dashboard should look like a conventional SaaS dashboard in the shadcn/ui idiom (zinc neutrals, Inter, cards, tables, badges, switches, 0.5rem radius), played straight, with no themed world. Familiar over expressive, every time.

## Evidence on Hand

Real data only: three test recordings on 2026-10-16 (T1 to T3) with Docs and videos; live calendar events; live health checks. Nothing synthetic is needed and nothing must be invented.

## Product Principles

- The answer first: whether the next meeting will be recorded, and whether the last one worked, must be readable in under five seconds from the top of the page.
- Trust is earned by specifics: real names, real times, real reasons ("no Meet link", "switched off"), never a vague status.
- Familiar over clever: this is a tool used in a hurry before a call; standard affordances, dense but calm.
- Access follows the invite: never show someone a meeting they were not part of.
- One place: health, meetings and actions on one page; the detailed health page exists for diagnosis, not for daily use.

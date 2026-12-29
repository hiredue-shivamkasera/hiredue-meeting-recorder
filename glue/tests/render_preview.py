"""Renders every page with realistic fake data (as a founder unless the page names someone else) into .impeccable/review/v6/*.html (or $PREVIEW_OUT) so they can be screenshotted without the VM. Run from the repo root. Not a test."""
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
DB = "/tmp/preview.sqlite3"
os.environ.update({"DB_PATH": DB, "WORK_DIR": "/tmp", "ATTENDEE_WEBHOOK_SECRET": "", "PUBLIC_BASE_URL": "https://meetings.hiredue.com", "SESSION_SECRET": "preview", "ADMIN_URL": ""})  # no ADMIN_URL, so boot.js leaves the preview files open on their own instead of sending them to the admin panel
if os.path.exists(DB):
    os.remove(DB)
from fastapi.testclient import TestClient  # noqa: E402

from recorder_glue import app as app_mod  # noqa: E402
from recorder_glue import signin  # noqa: E402
from recorder_glue import status as status_mod  # noqa: E402
from recorder_glue.config import Settings  # noqa: E402
from recorder_glue.folders import FolderStore  # noqa: E402
from recorder_glue.jobs import JobStore  # noqa: E402

NOW = datetime.now(timezone.utc)
IST = timezone(timedelta(hours=5, minutes=30))
TODAY = NOW.astimezone(IST).date()
MONDAY = TODAY - timedelta(days=TODAY.weekday())

TEAM = {"shivam": "shivam.kasera@hiredue.com", "sanglap": "sanglap.kundu@hiredue.com", "trisha": "trisha.mukherjee@hiredue.com", "rishabh": "rishabh.bagaria@hiredue.com", "mazhar": "mazhar.hossain@hiredue.com"}
NAMES = {"shivam": "Shivam Kasera", "sanglap": "Sanglap Kundu", "trisha": "Trisha Mukherjee", "rishabh": "Rishabh Bagaria", "mazhar": "Mazhar Hossain"}


def at(day_offset_from_monday, hh, mm=0):
    """An IST time in the current week (negative offsets reach back into earlier weeks)."""
    d = MONDAY + timedelta(days=day_offset_from_monday)
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)


def ev(key, name, start, people, bots=(), url="https://meet.google.com/abc-defg-hij", series="", minutes=45):
    att = [{"email": p} for p in people] + [{"email": "recorder@hiredue.com"}]
    return {"id": "evt_" + key, "platform_uuid": key, "name": name, "start_time": start.isoformat(), "end_time": (start + timedelta(minutes=minutes)).isoformat(), "meeting_url": url, "attendees": att, "bots": [{"state": s} for s in bots], "raw": {"organizer": {"email": people[0]}, "attendees": att, "htmlLink": "https://calendar.google.com/x", **({"recurringEventId": series} if series else {})}}


class FakeAttendee:
    def calendar_events(self, cal):
        team3 = [TEAM["shivam"], TEAM["sanglap"], TEAM["trisha"]]
        for i in range(7, 12):  # next week's GTM standups, Monday to Friday
            yield ev(f"gtm{i}", "GTM standup", at(i, 10), [TEAM["sanglap"], TEAM["shivam"], TEAM["rishabh"]], ["scheduled"] if i == 7 else [], series="s_gtm", minutes=15)
        for i in (7, 14, 21):
            yield ev(f"prod{i}", "Weekly product sync", at(i, 11, 30), team3, ["scheduled"] if i == 7 else [], series="s_prod", minutes=60)
        yield ev("int2", "Candidate interview: Arjun Mehta, backend SDE-2", at(8, 15), [TEAM["rishabh"], TEAM["shivam"], "arjun.mehta@gmail.com"], [])
        yield ev("nw", "Partnership intro: Northwind Labs", at(8, 17), ["priya@northwindlabs.io", "dev@northwindlabs.io"], [])
        yield ev("mz", "1:1 with Mazhar", at(9, 12), [TEAM["shivam"], TEAM["mazhar"]], [], url="")
        yield ev("ats", "Vendor demo: ATS integration", at(1, 12), [TEAM["shivam"], "sales@greenhouse-partner.com"], ["ended"])
        yield ev("fin", "Monthly finance review", at(3, 19), [TEAM["shivam"], TEAM["sanglap"]], [])

    def active_bots(self):
        return []


class Worker:
    def __init__(self):
        self.jobs = JobStore(DB)
        self.attendee = FakeAttendee()

    def enqueue(self, *a):
        pass


class PreviewUsage:
    """v7: what the background sampler would hold after an hour on a busy VM (usage.UsageSampler.snapshot)."""

    def snapshot(self):
        import math

        from recorder_glue import usage

        cpu = [22 + 14 * math.sin(i / 9) + (40 if 70 <= i <= 95 else 0) for i in range(120)]
        mem = [61 + 6 * math.sin(i / 25) + i * 0.08 for i in range(120)]
        disk = {"total": 62 * 1024**3, "used": 52.4 * 1024**3, "free": 9.6 * 1024**3}
        return {"measured": True, "cpu": 64.0, "cpu_sustained": 58.1, "cpu_level": usage.level("cpu", 58.1), "cores": 4, "load": (2.61, 2.12, 1.74),
                "memory": {"total": 16 * 1024**3, "used": 11.7 * 1024**3, "available": 4.3 * 1024**3}, "memory_pct": 73.1, "memory_level": usage.level("memory", 73.1), "memory_lxcfs": False,
                "disk": disk, "disk_pct": 84.5, "disk_level": usage.level("disk", 84.5), "disk_path": "/data", "disk_mount": {"mount": "/data", "fstype": "ext4", "source": "/dev/sda1"},
                "cpu_line": usage.sparkline(cpu), "memory_line": usage.sparkline(mem), "history_minutes": 60,
                "blob": {"bytes": 318 * 1024**3, "blobs": 612, "recordings": 141, "recording_bytes": 317.2 * 1024**3, "thumb_bytes": 0.8 * 1024**3}, "blob_error": "", "blob_as_of": "11:45"}


app = app_mod.app
app.state.settings = Settings.from_env()
w = Worker()
w.usage = PreviewUsage()
app.state.worker = w
app.state.folders = fs = FolderStore(DB)

PROD_NOTES = """## Summary
- Onboarding drop-off is at the resume upload step: 41% of new users leave there, up from 33% two weeks ago.
- The LinkedIn Apply rename broke detection for about a third of accounts; the fix is in review and ships Tuesday.
- Campus ambassador sign-ups crossed 120; JU and IIT Kharagpur bring the most.

## Decisions
- Move resume upload after the first job match, so people see value before the hardest step.
- Freeze new portal connectors until the LinkedIn fix is out.

## Action items
- Trisha Mukherjee: mock the new onboarding order in Figma, by Wednesday.
- Sanglap Kundu: ship the LinkedIn Apply detection fix and watch error rates for 48 hours.
- Shivam Kasera: write to the 14 users who dropped at upload this week.

## Open questions
- Do we keep the resume score on the first screen or move it to the dashboard?"""

PROD_TRANSCRIPT = [
    ("00:00:04", "Shivam Kasera", "Okay, sab aa gaye? Let's start, aaj teen cheezein hain: onboarding, LinkedIn fix, aur campus."),
    ("00:00:15", "Shivam Kasera", "Trisha, onboarding numbers se shuru karo."),
    ("00:00:21", "Trisha Mukherjee", "Haan. So resume upload step pe 41% log drop ho rahe hain. Two weeks ago it was 33."),
    ("00:00:34", "Trisha Mukherjee", "Mujhe lagta hai log value dekhne se pehle hi sabse mushkil step pe atak jaate hain."),
    ("00:00:46", "Sanglap Kundu", "Is it the upload itself failing, ya log choose karke chhod dete hain?"),
    ("00:00:55", "Trisha Mukherjee", "Mostly choice. Error rate is under 2%. Bas log page pe aate hain aur tab band kar dete hain."),
    ("00:01:09", "Shivam Kasera", "Toh kya hum first job match pehle dikha dein, aur upload uske baad maangein?"),
    ("00:01:18", "Trisha Mukherjee", "Yes, that's what I wanted to propose. Main Wednesday tak Figma mein mock bana deti hoon."),
    ("00:01:31", "Rishabh Bagaria", "Ek concern: bina resume ke match quality kaafi weak hogi. We only have the LinkedIn headline."),
    ("00:01:44", "Trisha Mukherjee", "True, but even a rough match is better than a blank screen. Hum label kar sakte hain 'improves after upload'."),
    ("00:01:58", "Shivam Kasera", "Theek hai, decision: upload ko first match ke baad le jaate hain. Trisha owns the mock."),
    ("00:02:12", "Shivam Kasera", "Sanglap, LinkedIn wala kya scene hai?"),
    ("00:02:17", "Sanglap Kundu", "So LinkedIn ne Easy Apply ka naam badal ke LinkedIn Apply kar diya hai, but per-account rollout hai."),
    ("00:02:29", "Sanglap Kundu", "Roughly ek-tihai accounts pe hamara detector button dhoondh hi nahi pa raha. Applications silently skip ho rahi hain."),
    ("00:02:43", "Rishabh Bagaria", "Silently? Matlab user ko pata bhi nahi chal raha?"),
    ("00:02:49", "Sanglap Kundu", "Haan, that's the bad part. Fix is in review: dono labels match karta hai, aur miss hone pe telemetry event bhejta hai."),
    ("00:03:04", "Shivam Kasera", "Kab tak ship hoga?"),
    ("00:03:07", "Sanglap Kundu", "Tuesday. Uske baad 48 hours error rates dekhunga Grafana pe."),
    ("00:03:16", "Shivam Kasera", "Good. Tab tak koi naya portal connector nahi, let's freeze that."),
    ("00:03:24", "Rishabh Bagaria", "Instahyre phase two bhi ruk jaayega phir?"),
    ("00:03:29", "Shivam Kasera", "Haan, ek hafte ki baat hai. Pehle jo users already use kar rahe hain unka flow theek karo."),
    ("00:03:41", "Shivam Kasera", "Last: campus. Rishabh?"),
    ("00:03:44", "Rishabh Bagaria", "120 sign-ups cross ho gaye. JU aur IIT Kharagpur se sabse zyada aa rahe hain."),
    ("00:03:56", "Rishabh Bagaria", "Coupon redemptions abhi kam hain though, around 18%."),
    ("00:04:05", "Trisha Mukherjee", "Kya ambassadors ko pata hai ki coupon kaise share karna hai? Shayad ek short video bana dein."),
    ("00:04:15", "Shivam Kasera", "Accha idea. Open question rakhte hain, next week dekhenge."),
    ("00:04:24", "Shivam Kasera", "Ek aur cheez, resume score first screen pe rakhein ya dashboard pe?"),
    ("00:04:33", "Trisha Mukherjee", "I'd say dashboard. First screen already crowded hai."),
    ("00:04:40", "Sanglap Kundu", "Mujhe first screen better lagta hai, it's the hook."),
    ("00:04:47", "Shivam Kasera", "Okay, isko open chhodte hain. Main un 14 users ko likhta hoon jo upload pe drop hue, unse seedha poochte hain."),
    ("00:05:02", "Shivam Kasera", "That's it, thanks everyone."),
]

INTERVIEW_TRANSCRIPT = [
    ("00:00:06", "Rishabh Bagaria", "Hi Priya, thanks for making time. Shall we start with a quick intro?"),
    ("00:00:12", "Priya Nair", "Sure. I'm a backend engineer at a fintech in Bengaluru, mostly Go and Postgres, payments reconciliation."),
    ("00:00:27", "Rishabh Bagaria", "Nice. Aaj hum ek system design problem karenge: a job-application queue that survives a laptop going to sleep."),
    ("00:00:41", "Priya Nair", "Okay, so the client is a desktop app? Then I'd persist the queue locally first, SQLite probably."),
]

INTERVIEW_NOTES = """## Summary
- Priya designed a local-first application queue with SQLite, idempotency keys and a server-side dedupe table.
- Strong on failure modes; asked good questions about rate limits per portal.

## Decisions
- Move Priya to the founder round.

## Action items
- Rishabh Bagaria: send the feedback form to Shivam by Thursday.

## Open questions
- (none)"""


def job(bot, title, start, minutes, people, attended, series="", status="done", notes=None, transcript=None, **extra):
    st = {
        "meta": {"title": title, "date": start.date().isoformat(), "month": start.strftime("%Y-%m"), "start_time": start.astimezone(timezone.utc).isoformat(), "meeting_url": "https://meet.google.com/abc-defg-hij"},
        "event": {"people": [{"email": TEAM.get(p, p), "name": NAMES.get(p, p)} for p in people], "calendar_link": "https://calendar.google.com/x"},
        "attended": [NAMES.get(a, a) for a in attended],
        "duration_s": minutes * 60 + 17,
        "blob_name": f"{bot}-rec.mp4",
        "series_id": series,
        "notes_md": notes if notes is not None else "## Summary\n- Walked through this week's numbers and agreed next steps.\n\n## Action items\n- Unassigned: share the deck in #general.",
        "transcript_lines": [f"[{t}] {n}: {x}" for t, n, x in (transcript or PROD_TRANSCRIPT[:6])],
        **extra,
    }
    w.jobs.seed(bot, **st)
    w.jobs.mark(bot, status, error="RuntimeError: transcription timed out after 30 minutes waiting for Attendee" if status == "failed" else None)
    end = (start + timedelta(minutes=minutes + 4)).astimezone(timezone.utc).isoformat()
    c = sqlite3.connect(DB)
    c.execute("UPDATE jobs SET updated_at=?, created_at=? WHERE bot_id=?", (end, end, bot))
    c.commit()
    c.close()


everyone = ["shivam", "sanglap", "trisha", "rishabh"]
for i, d in enumerate((-14, -7, 0)):
    job(f"prod{i}", "Weekly product sync", at(d, 11, 30), 52 - i * 3, ["shivam", "sanglap", "trisha"], ["shivam", "trisha", "sanglap", "rishabh"] if i == 2 else ["shivam", "trisha", "sanglap"], series="s_prod", notes=PROD_NOTES if i == 2 else None, transcript=PROD_TRANSCRIPT if i == 2 else None, video_shift_s=38.0)
for d in range(0, 5):
    if TODAY >= (MONDAY + timedelta(days=d)):
        job(f"gtm{d}", "GTM standup", at(d, 10), 14 + d, ["sanglap", "shivam", "rishabh"], ["sanglap", "shivam", "rishabh"], series="s_gtm")
job("int1", "Candidate interview: Priya Nair, backend SDE-2", at(2, 15), 55, ["rishabh", "shivam", "priya.nair@gmail.com"], ["rishabh", "Priya Nair"], notes=INTERVIEW_NOTES, transcript=INTERVIEW_TRANSCRIPT)
w.jobs.set_action("int1", "youtube", status="running", error=None, by=TEAM["rishabh"], at=NOW.isoformat())
w.jobs.set_action("int1", "drive_share", status="failed", error="HttpError 403: The domain policy does not allow sharing files with anyone who has the link.", by=TEAM["rishabh"], at=NOW.isoformat())
job("int0", "Candidate interview: Kavya Iyer, backend SDE-2", at(-5, 16), 48, ["rishabh", "shivam", "kavya.iyer@outlook.com"], ["rishabh", "shivam", "Kavya Iyer"])
job("acme", "Acme Corp: pilot kickoff", at(3, 16, 30), 42, ["shivam", "sanglap", "rahul@acmecorp.in"], ["shivam", "sanglap", "Rahul Verma"], video_id="qz2N8IBflaU", video_confirmed="succeeded", doc={"link": "https://docs.google.com/document/d/1x", "id": "1x"}, drive_file={"link": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view", "public": True}, actions={"youtube": {"status": "done"}, "doc": {"status": "done"}, "drive_share": {"status": "done"}}, emailed_text={"to": ["a", "b", "c"], "at": NOW.isoformat(), "by": TEAM["shivam"]})
job("camp", "Campus ambassador onboarding", at(4, 18), 65, ["rishabh", "shivam"], ["rishabh", "shivam", "Ananya Das", "Rohit Sen", "Meera Pillai"])
job("inv", "Investor update: Sailboard", at(-3, 17), 38, ["shivam", "sanglap", "partner@sailboard.vc"], ["shivam", "sanglap", "Neha Kapoor"], blob_name=None)
job("hpr", "Hiring pipeline review", at(4, 12), 31, everyone, ["shivam", "rishabh", "trisha"], status="failed", notes="", transcript=[])
job("dsr", "Design review: onboarding flow", at(5, 14), 47, ["trisha", "shivam"], ["trisha", "shivam"], status="transcribing", notes="", transcript=[])
job("adhoc", "Ad-hoc recording 02 Nov 16:10", at(-12, 16, 10), 23, ["sanglap"], ["sanglap", "shivam"], video_missing=True)
# v7: two uploads, a Zoom call with its video and a phone memo that is audio only.
job("up_zoomacme", "Acme Corp: procurement call (Zoom)", at(2, 18), 38, ["shivam", "sanglap"], [], source="upload", uploaded_by=TEAM["sanglap"], upload={"id": "u1", "filename": "zoom_0.mp4", "size": 412_000_000, "content_type": "video/mp4", "ext": ".mp4", "serve_type": "video/mp4", "audio_only": False}, video_shift_s=0.0, transcript=[("00:00:03", "Speaker", "Okay, can everyone hear me? Let's go through the procurement checklist."), ("00:00:41", "Speaker", "Security review is done; legal wants the DPA redlines by Friday.")])
job("up_memo", "Voice memo: campus visit debrief", at(1, 19, 30), 12, ["rishabh"], [], source="upload", uploaded_by=TEAM["rishabh"], upload={"id": "u2", "filename": "Debrief.m4a", "size": 5_800_000, "content_type": "audio/x-m4a", "ext": ".m4a", "serve_type": "audio/mp4", "audio_only": True}, video_missing=True, video_shift_s=0.0, transcript=[("00:00:02", "Speaker", "Quick debrief from the JU visit: forty students at the session, twelve signed up on the spot.")])
for d in range(-32, -4):  # enough recordings to need a second page of cards
    job(f"gtmold{d}", "GTM standup", at(d, 10), 12 + (d % 5), ["sanglap", "shivam", "rishabh"], ["sanglap", "shivam", "rishabh"], series="s_gtm")
# Thumbnails and the filmstrip: every recording with a playable video has one, except the newest call, still waiting for its frame.
for bot in ("up_zoomacme", "prod0", "prod1", "prod2", "int1", "int0", "acme", "camp", "hpr", *(f"gtm{d}" for d in range(5)), *(f"gtmold{d}" for d in range(-32, -4))):
    if w.jobs.get(bot):
        w.jobs.save_state(bot, thumb=f"thumbs/{bot}.jpg")
w.jobs.save_state("prod2", strip={"interval_s": 30, "cols": 10, "rows": 11, "count": 104, "tile_w": 160, "tile_h": 90})
w.jobs.save_state("prod1", video_id="Rm0vdYt7", video_confirmed="succeeded", youtube_removed={"at": NOW.isoformat(), "reason": "rejected: terms of use"}, actions={"youtube": {"status": "done"}})
w.jobs.add_viewer("acme", TEAM["mazhar"], TEAM["shivam"])
from recorder_glue import notes as notes_mod  # noqa: E402

w.jobs.backfill_blurbs(notes_mod.blurb)  # the one-off start-up pass, so list rows show their summary

hiring = fs.create("Hiring", None, TEAM["rishabh"])
backend = fs.create("Backend SDE-2", hiring["id"], TEAM["rishabh"])
finals = fs.create("Final rounds", backend["id"], TEAM["rishabh"])
campus = fs.create("Campus", hiring["id"], TEAM["rishabh"])
sales = fs.create("Sales", None, TEAM["sanglap"])
acme = fs.create("Acme Corp", sales["id"], TEAM["sanglap"])
product = fs.create("Product", None, TEAM["shivam"])
roadmap = fs.create("Roadmap 2027", product["id"], TEAM["shivam"])
for bot, folder in (("int1", finals), ("int0", backend), ("camp", campus), ("acme", acme), ("prod0", product), ("prod1", product), ("prod2", product)):
    fs.assign(bot, folder["id"])
fs.add("prod2", roadmap["id"])
fs.add("int1", hiring["id"])
# v6: folder colours (Product lavender, Hiring yellow, Acme peach, Campus mint) and the Vocabulary list.
for folder, color in ((product, "lavender"), (hiring, "yellow"), (acme, "peach"), (campus, "mint")):
    fs.set_color(folder["id"], color)
fs.add("gtm0", product["id"])
w.jobs.save_glossary("# Product and people\nHireDue\nLinkedIn Apply\nInstahyre\nSanglap Kundu\nTrisha Mukherjee\nRishabh Bagaria\nGrafana\nhire due, hyredue -> HireDue\nlinked in apply -> LinkedIn Apply\ninsta hire -> Instahyre", TEAM["shivam"])

checks_ok = {
    "attendee_api": status_mod.ok("HTTP 200"), "attendee_containers": status_mod.ok("all 6 containers running, worker up 3 hours"),
    "calendar": status_mod.check_calendar({"state": "connected", "last_successful_sync_at": NOW.isoformat()}), "upcoming": status_mod.ok("2 meeting(s); 0 without a bot", rows=["Mon 10:00 GTM standup: bot scheduled", "Mon 11:30 Weekly product sync: bot scheduled"]),
    "google": status_mod.ok("Drive folder 'Meeting Recordings', template '_Meeting notes template', channel 'HireDue Recorder'"), "ai_models": status_mod.ok("mistral.voxtral-small-24b-2507 and deepseek.v3.2 available"),
    "disk": status_mod.ok("45.4 GB free of 65 GB"), "recent_jobs": status_mod.fail("1 failed among the last 5", rows=["done: GTM standup", "failed: Hiring pipeline review (transcription timed out)"]), "recording_now": status_mod.ok("0 bot(s) in a call", rows=[])}
# v8: the daily Meet check (13 passes, one busy skip, today's pass) and the last bot that recorded; the not-ready page shows a failed check.
from recorder_glue import canary as canary_mod  # noqa: E402

cstore = canary_mod.CanaryStore(DB)
for i in range(14, 0, -1):
    day = NOW - timedelta(days=i - 1)
    t = canary_mod.slot(day, "07:00") + timedelta(seconds=20)
    rid = cstore.start("schedule", t, result="skipped" if i == 9 else "pass")
    cstore.update(rid, seconds_to_recording=44 + (i * 3) % 11, error="3 bots were in calls" if i == 9 else "")
checks_ok["canary"] = canary_mod.check(cstore, NOW)
checks_ok["last_recording"] = status_mod.check_last_recording(w.jobs.listing(), [], NOW)
BAD_DB = "/tmp/preview-canary-bad.sqlite3"
if os.path.exists(BAD_DB):
    os.remove(BAD_DB)
cbad = canary_mod.CanaryStore(BAD_DB)
for i in range(6, 0, -1):
    t = canary_mod.slot(NOW - timedelta(days=i - 1), "07:00") + timedelta(seconds=20)
    rid = cbad.start("schedule", t, result="fail" if i <= 2 else "pass")
    cbad.update(rid, seconds_to_recording=47, state="joining" if i <= 2 else "joined_recording", sub_state="fatal_error: ui_element_not_found" if i <= 2 else "", error="ui_element_not_found" if i <= 2 else "", screenshot="canary/bot_x.png" if i == 1 else "")
checks_bad = dict(checks_ok, google=status_mod.fail("RefreshError: invalid_grant: Token has been expired or revoked."), canary=canary_mod.check(cbad, NOW), last_recording=status_mod.fail("GTM standup, 19 Dec 10:00 IST (2 days ago); but 3 meeting(s) with a bot in the last 24 hours produced no recording", rows=["21 Dec 10:00 GTM standup: fatal_error", "21 Dec 11:30 Weekly product sync: fatal_error"]))
# v8: two recordings in Recently deleted.
w.jobs.soft_delete("inv", TEAM["shivam"])
w.jobs.soft_delete("int0", TEAM["rishabh"])
c = sqlite3.connect(DB)
c.execute("UPDATE jobs SET deleted_at = ? WHERE bot_id = 'int0'", ((NOW - timedelta(days=26)).isoformat(),))
c.commit()
c.close()
w.jobs.save_state("acme", video_id="qz2N8IBflaU")
health_ok = status_mod.summarize({k: dict(v) for k, v in checks_ok.items()}, NOW)
health_bad = status_mod.summarize({k: dict(v) for k, v in checks_bad.items()}, NOW)

OUT = os.environ.get("PREVIEW_OUT", ".impeccable/review/v6")
os.makedirs(OUT, exist_ok=True)
for name in ("app.css", "app.js", "boot.js"):
    shutil.copy(f"glue/recorder_glue/static/{name}", f"{OUT}/{name}")
# The real player streams from Blob behind Cloudflare Access; the preview shows a still frame shaped like Meet's speaker view instead.
with open(f"{OUT}/poster.svg", "w") as f:
    f.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720"><rect width="1280" height="720" fill="#202124"/><rect x="40" y="40" width="960" height="640" rx="12" fill="#3c4043"/><circle cx="520" cy="330" r="96" fill="#5f6368"/><text x="520" y="362" font-family="Inter,Arial" font-size="88" font-weight="500" fill="#e8eaed" text-anchor="middle">TM</text><text x="64" y="600" font-family="Inter,Arial" font-size="26" fill="#e8eaed">Trisha Mukherjee</text>'
            + "".join(f'<rect x="1020" y="{40 + i * 216}" width="220" height="200" rx="10" fill="#3c4043"/><circle cx="1130" cy="{125 + i * 216}" r="40" fill="#5f6368"/><text x="1130" y="{139 + i * 216}" font-family="Inter,Arial" font-size="36" fill="#e8eaed" text-anchor="middle">{n}</text>' for i, n in enumerate(("SK", "SG", "RB")))
            + "</svg>")
_orig_render = app_mod._render


def _preview_render(request, name, **ctx):
    ctx["static_base"] = "."
    return _orig_render(request, name, **ctx)


app_mod._render = _preview_render
folder_of = {"backend": backend["id"], "empty": sales["id"], "hiring": hiring["id"]}
# Frames shaped like Meet's speaker view, one tint per recording, standing in for the JPEGs the glue cuts from each video.
TINTS = ["#3c4043", "#2d3a4a", "#3a3340", "#2f403a", "#40382d"]
os.makedirs(f"{OUT}/thumbs", exist_ok=True)


def frame_svg(seed, initials, x=0, y=0, w=1280, h=720):
    tint = TINTS[seed % len(TINTS)]
    return (f'<g transform="translate({x},{y}) scale({w / 1280},{h / 720})"><rect width="1280" height="720" fill="#202124"/><rect x="40" y="40" width="960" height="640" rx="12" fill="{tint}"/><circle cx="520" cy="330" r="96" fill="#5f6368"/><text x="520" y="362" font-family="Inter,Arial" font-size="88" font-weight="500" fill="#e8eaed" text-anchor="middle">{initials[0]}</text>'
            + "".join(f'<rect x="1020" y="{40 + i * 216}" width="220" height="200" rx="10" fill="{TINTS[(seed + i + 1) % len(TINTS)]}"/><circle cx="1130" cy="{125 + i * 216}" r="40" fill="#5f6368"/><text x="1130" y="{139 + i * 216}" font-family="Inter,Arial" font-size="36" fill="#e8eaed" text-anchor="middle">{n}</text>' for i, n in enumerate(initials[1:4]))
            + "</g>")


PEOPLE = [["TM", "SK", "SG", "RB"], ["SG", "SK", "RB"], ["RB", "PN"], ["SK", "SG", "RV"], ["RB", "AD", "RS", "MP"]]
for i, bot in enumerate(r["bot_id"] for r in w.jobs.recent(5000, include_deleted=True)):
    with open(f"{OUT}/thumbs/{bot}.svg", "w") as f:
        f.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">' + frame_svg(i, PEOPLE[i % len(PEOPLE)]) + "</svg>")
with open(f"{OUT}/strip.svg", "w") as f:
    f.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 990" width="1600" height="990">' + "".join(frame_svg(i // 7, PEOPLE[(i // 9) % len(PEOPLE)], (i % 10) * 160, (i // 10) * 90, 160, 90) for i in range(110)) + "</svg>")
# A real clip and its sprite sheet, when tests/make_preview_video.sh has put them in OUT, let the custom player be tried for real on watch.html.
VIDEO = os.path.exists(f"{OUT}/test.mp4")
if VIDEO:
    import json as _json
    w.jobs.save_state("prod2", strip=_json.load(open(f"{OUT}/test-strip.json")), duration_s=_json.load(open(f"{OUT}/test-strip.json"))["duration_s"])
pages = {
    "status": ("/status", health_ok), "status-notready": ("/status", health_bad),
    "meetings": ("/meetings", health_ok),
    "meetings-list": ("/meetings?view=list", health_ok), "meetings-upcoming": ("/meetings?tab=upcoming", health_ok),
    "directories": ("/directories", None), "directories-folder": (f"/directories/{folder_of['hiring']}", None), "directories-subfolder": (f"/directories/{folder_of['backend']}?view=list", None), "directories-empty": (f"/directories/{folder_of['empty']}", None), "directories-unfiled": ("/directories/unfiled", None),
    "watch": ("/r/prod2", None), "watch-shared": ("/r/acme?ok=Notes+emailed+to+3+people.", None), "watch-busy": ("/r/int1", None), "watch-novideo": ("/r/adhoc", None), "watch-removed": ("/r/prod1", None), "watch-failed": ("/r/hpr", None),
    "calendar": ("/calendar", None), "calendar-all": ("/calendar?all=1", None), "calendar-month": ("/calendar?view=month&all=1", None),
    "vocabulary": ("/vocabulary", None),
    "watch-upload": ("/r/up_zoomacme", None), "watch-audio": ("/r/up_memo", None),
    "directories-deleted": ("/directories/deleted", None), "watch-deleted": ("/r/inv", None),
    "watch-staff": ("/r/prod2", None, TEAM["trisha"]), "watch-viewer": ("/r/acme", None, TEAM["mazhar"]),
}
def rewrite(text):
    """Points images, the sprite, the video and the next page of cards at the files written next to the preview."""
    text = re.sub(r'https://meetings\.hiredue\.com/r/([A-Za-z0-9_-]+)/thumb\.jpg(\?v=\d+)?', r'./thumbs/\1.svg', text)
    text = re.sub(r'https://meetings\.hiredue\.com/r/prod2/strip\.jpg(\?v=\d+)?', "./test-strip.jpg" if VIDEO else "./strip.svg", text)
    if VIDEO:
        text = text.replace('src="https://meetings.hiredue.com/r/prod2/stream"', 'src="./test.mp4"')
    return re.sub(r'https://meetings\.hiredue\.com/data/cards\?folder=all&amp;q=&amp;offset=24', "./cards-2.html", text)


def signed_in(email):
    return {"Cookie": f"{signin.COOKIE}={signin.session_value('preview', signin.Person(email, frozenset(), int(datetime.now(timezone.utc).timestamp())))}"}


r = TestClient(app).get("/data/cards?folder=all&q=&offset=24", headers=signed_in(TEAM["shivam"]))
open(f"{OUT}/cards-2.html", "w").write(rewrite(r.text))
for name, (path, h, *who) in pages.items():
    app_mod._health = lambda request, h=h or health_ok: h
    r = TestClient(app).get(path, headers={**signed_in(who[0] if who else TEAM["shivam"]), "Accept": "text/html"})
    assert r.status_code == 200, (name, r.status_code, r.text[:300])
    html = rewrite(r.text)
    html = html.replace('src="https://meetings.hiredue.com/r/prod2/stream"', 'poster="./poster.svg"').replace('src="https://meetings.hiredue.com/r/prod1/stream"', 'poster="./poster.svg"').replace('src="https://meetings.hiredue.com/r/acme/stream"', 'poster="./poster.svg"').replace('src="https://meetings.hiredue.com/r/int1/stream"', 'poster="./poster.svg"')
    # Full-page screenshots repeat a sticky header mid-page as the capture scrolls; pin it static for the preview only.
    open(f"{OUT}/{name}.html", "w").write(html.replace("</head>", "<style>header{position:static!important}body>div.flex{position:relative}aside.sidebar{position:absolute!important;top:0;bottom:0;height:auto!important}.content{position:relative}.tabbar{position:absolute!important}</style></head>", 1))
    print("wrote", f"{OUT}/{name}.html", len(r.text), "bytes")

"""Renders the dashboard and status pages with realistic fake data into .impeccable/review/*.html so they can be screenshotted without the VM. Not a test."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.update({"DB_PATH": "/tmp/preview.sqlite3", "WORK_DIR": "/tmp", "ATTENDEE_WEBHOOK_SECRET": "", "PUBLIC_BASE_URL": "https://meetings.hiredue.com"})
if os.path.exists("/tmp/preview.sqlite3"):
    os.remove("/tmp/preview.sqlite3")
from fastapi.testclient import TestClient  # noqa: E402

from recorder_glue import app as app_mod  # noqa: E402
from recorder_glue.config import Settings  # noqa: E402
from recorder_glue.folders import FolderStore  # noqa: E402
from recorder_glue.jobs import JobStore  # noqa: E402

NOW = datetime.now(timezone.utc)
IST = timezone(timedelta(hours=5, minutes=30))


def ev(key, name, start, people, bots=(), url="https://meet.google.com/abc-defg-hij", recorder=True):
    att = [{"email": p} for p in people] + ([{"email": "recorder@hiredue.com"}] if recorder else [])
    return {"id": "evt_" + key, "platform_uuid": key, "name": name, "start_time": start.isoformat(), "end_time": (start + timedelta(minutes=45)).isoformat(), "meeting_url": url, "attendees": att, "bots": [{"state": s} for s in bots], "raw": {"organizer": {"email": people[0]}, "attendees": att, "htmlLink": "https://calendar.google.com/x"}}


class FakeAttendee:
    def calendar_events(self, cal):
        yield ev("g1", "Weekly product sync", NOW + timedelta(hours=2), ["shivam.kasera@hiredue.com", "sanglap.kundu@hiredue.com", "trisha.m@hiredue.com"], ["scheduled"])
        yield ev("g2", "Candidate debrief: backend role", NOW + timedelta(hours=5), ["shivam.kasera@hiredue.com", "rishabh.bagaria@hiredue.com"], ["scheduled"])
        yield ev("g3", "Investor intro call", NOW + timedelta(days=1, hours=3), ["shivam.kasera@hiredue.com", "partner@fundexample.com"], [])
        yield ev("g4", "1:1 with Mazhar", NOW + timedelta(days=2), ["shivam.kasera@hiredue.com", "mazhar.hossain@hiredue.com"], [], url="")
        yield ev("g5", "Design review", NOW + timedelta(days=3, hours=1), ["shivam.kasera@hiredue.com", "trisha.m@hiredue.com"], ["scheduled"])

    def active_bots(self):
        return [{"id": "bot_live", "state": "joined_recording", "metadata": {"title": "GTM standup"}, "meeting_url": "https://meet.google.com/zzz-zzzz-zzz"}]


class Worker:
    def __init__(self):
        self.jobs = JobStore("/tmp/preview.sqlite3")
        self.attendee = FakeAttendee()

    def enqueue(self, *a):
        pass


app = app_mod.app
app.state.settings = Settings.from_env()
w = Worker()
app.state.worker = w
app.state.folders = FolderStore("/tmp/preview.sqlite3")
rows = [("b1", "Recorder test T3", "2026-10-16", 2.5, "done"), ("b2", "Recorder test T2", "2026-10-16", 4, "done"), ("b3", "Recorder test T1", "2026-10-16", 6, "done"), ("b4", "Hiring pipeline review", "2026-10-15", 30, "failed"), ("b5", "Campus ambassador kickoff", "2026-10-14", 50, "done")]
for bot, title, date, hours, status in rows:
    w.jobs.seed(bot, meta={"title": title, "date": date, "month": date[:7]}, event={"people": [{"email": "shivam.kasera@hiredue.com", "name": "Shivam Kasera"}, {"email": "sanglap.kundu@hiredue.com", "name": "Sanglap Kundu"}]}, attended=["Shivam Kasera", "Sanglap Kundu"], video_id="qz2N8IBflaU", doc={"link": "https://docs.google.com/document/d/x"}, video_confirmed="succeeded" if status == "done" else None, shared=[], notes_md="## Summary\n- x")
    w.jobs.mark(bot, status, error="RuntimeError: YouTube refused video (uploadStatus rejected)" if status == "failed" else None)
    import sqlite3
    c = sqlite3.connect("/tmp/preview.sqlite3"); c.execute("UPDATE jobs SET updated_at=? WHERE bot_id=?", ((NOW - timedelta(hours=hours)).isoformat(), bot)); c.commit(); c.close()
from recorder_glue import status as status_mod  # noqa: E402

checks_ok = {
    "attendee_api": status_mod.ok("HTTP 200"), "attendee_containers": status_mod.ok("all 6 containers running, worker up 3 hours"),
    "calendar": status_mod.check_calendar({"state": "connected", "last_successful_sync_at": "2026-10-16T13:33:44+05:30"}), "upcoming": status_mod.ok("2 meeting(s); 0 without a bot", rows=["16 Oct 19:30 Weekly product sync: bot scheduled", "16 Oct 22:30 Candidate debrief: bot scheduled"]),
    "google": status_mod.ok("Drive folder 'Meeting Recordings', template '_Meeting notes template', channel 'HireDue Recorder'"), "ai_models": status_mod.ok("gpt-4o-mini-transcribe and deepseek-v4-flash available"),
    "disk": status_mod.ok("45.4 GB free of 65 GB"), "recent_jobs": status_mod.fail("1 failed among the last 5", rows=["done: Recorder test T3", "failed: Hiring pipeline review (RuntimeError: YouTube refused)"]), "recording_now": status_mod.ok("1 bot(s) in a call", rows=["GTM standup: joined recording"])}
checks_bad = dict(checks_ok, google=status_mod.fail("RefreshError: invalid_grant: Token has been expired or revoked."))
health_ok = status_mod.summarize({k: dict(v) for k, v in checks_ok.items()}, NOW)
health_bad = status_mod.summarize({k: dict(v) for k, v in checks_bad.items()}, NOW)
os.makedirs(".impeccable/review", exist_ok=True)
import shutil  # noqa: E402

shutil.copy("glue/recorder_glue/static/app.css", ".impeccable/review/app.css")
_orig_render = app_mod._render


def _preview_render(request, name, **ctx):
    ctx["static_base"] = "."
    return _orig_render(request, name, **ctx)


app_mod._render = _preview_render
for name, h in (("dashboard", health_ok), ("dashboard-notready", health_bad), ("status", health_ok), ("status-notready", health_bad), ("meetings", health_ok), ("meetings-filtered", health_ok)):
    app_mod._health = lambda request, h=h: h
    path = {"status": "/status", "status-notready": "/status", "meetings": "/meetings", "meetings-filtered": "/meetings?status=failed&days=30"}.get(name, "/")
    r = TestClient(app).get(path, headers={"Cf-Access-Authenticated-User-Email": "shivam.kasera@hiredue.com", "Accept": "text/html"})
    assert r.status_code == 200, (name, r.status_code, r.text[:300])
    # Full-page screenshots repeat a sticky header mid-page as the capture scrolls; pin it static for the preview only.
    open(f".impeccable/review/{name}.html", "w").write(r.text.replace("</head>", "<style>header{position:static!important}aside.sidebar{position:static!important;height:auto!important}</style></head>", 1))
    print("wrote", f".impeccable/review/{name}.html", len(r.text), "bytes")

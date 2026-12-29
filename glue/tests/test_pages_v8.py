"""v8: the daily Meet check (canary), the Health row for the last bot that recorded, the weekly Attendee upstream script, and deleting recordings (founders only, soft delete, purge after 30 days)."""
import json
import logging
import os
import re
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from recorder_glue import app as app_mod
from recorder_glue import canary
from recorder_glue import dashboard
from recorder_glue import deletion
from recorder_glue import status as status_mod
from recorder_glue.blob import RecordingBlobs
from recorder_glue.canary import CanaryRunner, CanaryStore
from recorder_glue.deletion import Purger
from recorder_glue.folders import FolderStore
from recorder_glue.jobs import JobStore
from tests.test_app import as_user, post
from tests.test_pages_v4 import ME, site  # noqa: F401  (site is a fixture)
from tests.test_pipeline import make as make_pipeline

FOUNDER = "shivam.kasera@hiredue.com"  # ADMIN_EMAILS in make_client
BOSS = as_user(FOUNDER)
BOSS_HTML = {**BOSS, "Accept": "text/html"}
STAFF_HTML = {**ME, "Accept": "text/html"}  # a@hiredue.com: HireDue, on every seeded invite, not a founder
VIEWER = "v@hiredue.com"  # added on one recording's Access panel
IST = timezone(timedelta(hours=5, minutes=30))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def ist(y, mo, d, h, mi=0, sec=0):
    return datetime(y, mo, d, h, mi, sec, tzinfo=IST).astimezone(timezone.utc)


# 1. Scheduling maths.

def test_the_slot_is_the_last_seven_oclock_in_india():
    assert canary.slot(ist(2026, 12, 21, 6, 59), "07:00") == ist(2026, 12, 20, 7)
    assert canary.slot(ist(2026, 12, 21, 7, 0), "07:00") == ist(2026, 12, 21, 7)
    assert canary.slot(ist(2026, 12, 21, 23, 0), "07:00") == ist(2026, 12, 21, 7)
    assert canary.next_slot(ist(2026, 12, 21, 7, 30), "07:00") == ist(2026, 12, 22, 7)
    assert canary.slot(datetime(2026, 12, 21, 1, 29, tzinfo=timezone.utc), "07:00") == ist(2026, 12, 20, 7)  # 06:59 IST is still yesterday's slot
    assert canary.parse_at("19:45") == (19, 45) and canary.parse_at("nonsense") == (7, 0) and canary.parse_at("25:00") == (7, 0)


def test_a_slot_runs_once_and_missed_days_after_a_restart_run_once_not_many_times():
    at = "07:00"
    now = ist(2026, 12, 21, 7, 0, 30)
    assert canary.due(now, at, [])
    assert not canary.due(now, at, [{"result": "pass", "started_at": now.isoformat()}])
    assert not canary.due(now, at, [{"result": "fail", "started_at": now.isoformat()}])
    # The glue was down from Friday to Monday 10:00: one run now covers it, and nothing more until Tuesday 07:00.
    monday = ist(2026, 12, 21, 10)
    store_runs = []
    assert canary.due(monday, at, store_runs)
    store_runs.append({"result": "pass", "started_at": monday.isoformat()})
    for later in (monday + timedelta(minutes=1), ist(2026, 12, 21, 23), ist(2026, 12, 22, 6, 59)):
        since = canary.slot(later, at)
        assert not canary.due(later, at, [r for r in store_runs if r["started_at"] >= since.isoformat()])
    tuesday = ist(2026, 12, 22, 7, 0, 5)
    assert canary.due(tuesday, at, [r for r in store_runs if r["started_at"] >= canary.slot(tuesday, at).isoformat()])
    # A run cut short by a restart does not settle the slot.
    assert canary.due(now, at, [{"result": "interrupted", "started_at": now.isoformat()}])


def test_busy_skips_are_retried_an_hour_later_at_most_twice():
    at, t0 = "07:00", ist(2026, 12, 21, 7)
    one = [{"result": "skipped", "started_at": t0.isoformat()}]
    assert not canary.due(t0 + timedelta(minutes=59), at, one)
    assert canary.due(t0 + timedelta(minutes=60), at, one)
    two = one + [{"result": "skipped", "started_at": (t0 + timedelta(hours=1)).isoformat()}]
    assert canary.due(t0 + timedelta(hours=2), at, two)
    three = two + [{"result": "skipped", "started_at": (t0 + timedelta(hours=2)).isoformat()}]
    assert not canary.due(t0 + timedelta(hours=5), at, three)


def test_tick_runs_on_schedule_and_only_once_per_slot(tmp_path):
    clock = Clock(ist(2026, 12, 21, 7, 0, 10))
    runner, att, g, _ = make_runner(tmp_path, clock=clock, states=["joined_recording"])
    assert runner.tick()["result"] == "pass"
    clock.now += timedelta(hours=3)
    assert runner.tick() is None
    clock.now = ist(2026, 12, 22, 7, 1)
    assert runner.tick()["result"] == "pass"
    assert len(att.created) == 2


# 2. One check, with a fake Attendee and a fake Google.

class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class FakeAttendee:
    def __init__(self, states, active=(), events=None, fail_create=False, fail=()):
        self.states = list(states)
        self.active = list(active)
        self.events = events or {}
        self.fail_create = fail_create
        self.fail = set(fail)
        self.created, self.left, self.deleted, self.polls = [], [], [], 0
        self.ended = False

    def active_bots(self):
        return self.active

    def create_bot(self, req):
        if self.fail_create:
            raise RuntimeError("Attendee refused the bot (500)")
        self.created.append(req)
        self.ended = False
        return {"id": "bot_canary1"}

    def get_bot(self, bot_id):
        self.polls += 1
        if self.ended:
            return {"id": bot_id, "state": "ended", "events": []}
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {"id": bot_id, "state": state, "metadata": {"canary": True}, "events": self.events.get(state, [])}

    def leave(self, bot_id):
        if "leave" in self.fail:
            raise httpx.ConnectError("down")
        self.left.append(bot_id)
        self.ended = True
        return True

    def delete_data(self, bot_id):
        if "delete_data" in self.fail:
            raise httpx.ConnectError("down")
        self.deleted.append(bot_id)


class FakeGoogle:
    def __init__(self, meet="https://meet.google.com/abc-defg-hij", fail=()):
        self.meet = meet
        self.fail = set(fail)
        self.events, self.deleted, self.emails = [], [], []

    def create_event(self, **kw):
        self.events.append(kw)
        if "create_event" in self.fail:
            raise RuntimeError("Calendar API 503 after creating the event")
        return {"id": kw["event_id"], "link": "", "meet": self.meet}

    @property
    def made(self):
        return [e["event_id"] for e in self.events]

    def delete_event(self, event_id):
        if "delete_event" in self.fail:
            raise RuntimeError("calendar down")
        self.deleted.append(event_id)

    def send_email(self, sender, to, subject, body, plain=False):
        self.emails.append({"from": sender, "to": to, "subject": subject, "body": body, "plain": plain})


SETTINGS = SimpleNamespace(no_rec_tag="[no-rec]", bot_name="HireDue Recorder", admin_emails=(FOUNDER, "rishabh.bagaria@hiredue.com"), email_from="recorder@hiredue.com", public_base_url="https://meetings.hiredue.com", canary_at="07:00")


def make_runner(tmp_path, states=("joined_recording",), clock=None, blobs=None, **att_kw):
    clock = clock or Clock(datetime(2026, 12, 21, 1, 31, tzinfo=timezone.utc))
    att = FakeAttendee(states, **{k: v for k, v in att_kw.items() if k in ("active", "events", "fail_create", "fail")})
    g = FakeGoogle(**{k: v for k, v in att_kw.items() if k in ("meet",)}, fail=att_kw.get("gfail", ()))
    store = CanaryStore(str(tmp_path / "c.sqlite3"))

    def sleep(s):
        clock.now += timedelta(seconds=s)

    runner = CanaryRunner(store=store, attendee=att, google=lambda: g, blobs=blobs, settings=SETTINGS, attendee_commit="e0f9339c", clock=clock, sleep=sleep)
    return runner, att, g, store


def test_a_passing_check_creates_a_quiet_meet_call_and_a_tagged_bot_then_cleans_up(tmp_path, caplog):
    joined = [{"type": "joined_meeting", "created_at": "2026-12-21T01:31:20+00:00"}, {"type": "recording_permission_granted", "created_at": "2026-12-21T01:31:48+00:00"}]
    runner, att, g, store = make_runner(tmp_path, states=["joining", "joining", "joined_recording"], events={"joined_recording": joined})
    with caplog.at_level(logging.INFO, logger="recorder_glue.canary"):
        run = runner.run()
    assert run["result"] == "pass" and run["state"] == "joined_recording" and run["seconds_to_recording"] == 48
    ev = g.events[0]
    assert ev["summary"] == "[no-rec] Recorder daily check" and ev["attendees"] == [] and ev["send_updates"] == "none"
    assert datetime.fromisoformat(ev["end_iso"]) - datetime.fromisoformat(ev["start_iso"]) == timedelta(minutes=15)
    req = att.created[0]
    assert req["meeting_url"] == "https://meet.google.com/abc-defg-hij" and req["bot_name"] == "HireDue Recorder" and req["metadata"]["canary"] == "true" and all(isinstance(v, str) for v in req["metadata"].values()) and req["google_meet_settings"]["use_login"] is True
    assert store.is_canary("bot_canary1") and run["bot_id"] == "bot_canary1" and run["meet_url"] == "https://meet.google.com/abc-defg-hij"
    assert att.left == ["bot_canary1"] and att.deleted == ["bot_canary1"] and g.deleted == g.made
    assert g.emails == []
    assert any(r.levelno == logging.INFO and "recorder canary passed" in r.getMessage() for r in caplog.records)
    assert canary.check(store, runner.clock(), at="07:00")["detail"].startswith("passed 07:01, joined and recording in 48 s")


def test_a_fatal_error_fails_logs_emails_founders_and_still_cleans_up(tmp_path, caplog):
    fatal = [{"type": "join_requested", "created_at": "2026-12-21T01:31:05+00:00"}, {"type": "fatal_error", "sub_type": "ui_element_not_found", "created_at": "2026-12-21T01:33:00+00:00"}]
    runner, att, g, store = make_runner(tmp_path, states=["joining", "fatal_error"], events={"fatal_error": fatal})
    with caplog.at_level(logging.INFO, logger="recorder_glue.canary"):
        run = runner.run()
    assert run["result"] == "fail" and run["state"] == "fatal_error" and run["error"] == "ui_element_not_found" and run["sub_state"] == "fatal_error: ui_element_not_found"
    assert att.left == [] and att.deleted == ["bot_canary1"] and g.deleted == g.made  # already over: no leave, but its data and the event go
    line = [r for r in caplog.records if "recorder canary failed" in r.getMessage()]
    assert line and line[0].levelno == logging.ERROR and "fatal_error" in line[0].getMessage() and "ui_element_not_found" in line[0].getMessage()
    mail = g.emails[0]
    assert mail["subject"] == "Meeting recorder: daily Meet check failed" and mail["to"] == [FOUNDER, "rishabh.bagaria@hiredue.com"] and mail["plain"]
    assert "ui_element_not_found" in mail["body"] and "Last pass: never" in mail["body"] and "ATTENDEE_COMMIT" in mail["body"] and "Run check now" in mail["body"]


def test_still_not_recording_after_ten_minutes_is_a_failure_and_the_bot_is_sent_home(tmp_path):
    runner, att, g, store = make_runner(tmp_path, states=["waiting_room"])
    run = runner.run()
    assert run["result"] == "fail" and run["state"] == "waiting_room" and "not recording after 10 minutes" in run["error"]
    assert att.polls >= canary.WAIT_S // canary.POLL_S + 1
    assert att.left == ["bot_canary1"] and att.deleted == ["bot_canary1"] and g.deleted == g.made
    assert len(g.emails) == 1


def test_an_exception_anywhere_still_cleans_up_and_counts_as_a_failure(tmp_path):
    runner, att, g, store = make_runner(tmp_path, fail_create=True)
    run = runner.run()
    assert run["result"] == "fail" and "Attendee refused the bot" in run["error"]
    assert att.polls == 0 and att.deleted == [] and g.deleted == g.made and len(g.emails) == 1
    # Google gave no Meet link: the half-made event is removed.
    runner, att, g, store = make_runner(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, meet="")
    run = runner.run()
    assert run["result"] == "fail" and "no Meet link" in run["error"] and g.deleted == g.made and att.created == []


def test_each_cleanup_step_is_tried_even_when_an_earlier_one_fails(tmp_path, caplog):
    runner, att, g, store = make_runner(tmp_path, states=["joined_recording"], fail=("leave", "delete_data"))
    with caplog.at_level(logging.WARNING, logger="recorder_glue.canary"):
        run = runner.run()
    assert run["result"] == "pass" and g.deleted == g.made
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "could not make the bot leave" in msgs and "could not delete the bot's data" in msgs


def test_the_check_is_skipped_while_three_bots_are_in_calls(tmp_path):
    busy = [{"state": "joined_recording"}, {"state": "joined_recording"}, {"state": "waiting_room"}, {"state": "scheduled"}]
    runner, att, g, store = make_runner(tmp_path, active=busy)
    run = runner.run()
    assert run["result"] == "skipped" and "3 bots" in run["error"] and g.events == [] and att.created == []
    runner, att, g, store = make_runner(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, active=busy[:2] + [{"state": "joined_recording", "metadata": {"canary": True}}])
    assert runner.run()["result"] == "pass"  # a canary bot does not count as busy


def test_two_checks_never_run_at_once(tmp_path):
    runner, *_ = make_runner(tmp_path)
    runner._busy.acquire()
    assert runner.run("manual:x")["result"] == "already running"
    runner._busy.release()


def test_a_restart_mid_check_marks_it_interrupted_and_cleans_up(tmp_path):
    runner, att, g, store = make_runner(tmp_path, states=["joining"])
    rid = store.start("schedule")
    store.update(rid, bot_id="bot_old", event_id="ev_old")
    runner.recover()
    assert store.get(rid)["result"] == "interrupted" and "bot_old" in att.deleted and "ev_old" in g.deleted


def test_a_failed_check_keeps_attendees_screenshot_before_its_data_is_deleted(tmp_path):
    class Blobs:
        configured = True

        def __init__(self):
            self.put = {}

        def list_recent(self, prefix, since):
            assert prefix == "debug_screenshot_shot_"  # Attendee's name at our pin: debug_screenshot_<object_id>.png, object_id = shot_ + 16 characters
            return [{"name": "debug_screenshot_shot_a.png", "created": since + timedelta(minutes=2)}, {"name": "debug_screenshot_shot_b.png", "created": since + timedelta(minutes=3)}, {"name": "debug_screenshot_shot_b.mhtml", "created": since + timedelta(minutes=3)}]

        def read(self, name):
            return b"png-" + name.encode()

        def put_bytes(self, name, data, ctype):
            self.put[name] = (data, ctype)

    blobs = Blobs()
    runner, att, g, store = make_runner(tmp_path, states=["fatal_error"], blobs=blobs)
    run = runner.run()
    assert run["screenshot"] == "canary/bot_canary1.png" and blobs.put["canary/bot_canary1.png"] == (b"png-debug_screenshot_shot_b.png", "image/png")
    assert canary.check(store, runner.clock())["shot_run"] == run["id"]


def test_runs_are_kept_sixty_days(tmp_path):
    runner, att, g, store = make_runner(tmp_path)
    old = store.start("schedule", runner.clock() - timedelta(days=61), result="pass")
    keep = store.start("schedule", runner.clock() - timedelta(days=59), result="pass")
    runner.run()
    ids = [r["id"] for r in store.recent(50)]
    assert old not in ids and keep in ids


# 3. The Health row.

def test_health_row_states(tmp_path):
    store = CanaryStore(str(tmp_path / "c.sqlite3"))
    now = ist(2026, 12, 21, 12)
    never = canary.check(store, now)
    assert never["ok"] is False and never["warn"] and "no check has run yet" in never["detail"]
    off = canary.check(store, now, enabled=False)
    assert off["warn"] and "CANARY_ENABLED=false" in off["detail"]
    p = store.start("schedule", ist(2026, 12, 21, 7, 1), result="pass")
    store.update(p, seconds_to_recording=48)
    good = canary.check(store, now)
    assert good["ok"] and good["detail"] == "passed 07:01, joined and recording in 48 s" and [d["tone"] for d in good["dots"]] == ["pass"]
    stale = canary.check(store, now + timedelta(hours=31))
    assert stale["ok"] is False and not stale.get("warn") and "no check has passed in 30 hours" in stale["detail"]
    f = store.start("manual:x", ist(2026, 12, 21, 9), result="fail")
    store.update(f, state="joining", error="not recording after 10 minutes")
    bad = canary.check(store, now)
    assert bad["ok"] is False and not bad.get("warn") and bad["detail"].startswith("failed 09:00: state joining; not recording after 10 minutes. Last pass: 07:01.")
    for i in range(20):
        store.start("schedule", ist(2026, 12, 21, 10) + timedelta(minutes=i), result="skipped")
    assert len(canary.check(store, now)["dots"]) == 14


def test_a_failed_check_makes_health_not_ready_but_a_warning_does_not():
    now = datetime.now(timezone.utc)
    bad = status_mod.summarize({"canary": {"ok": False, "detail": "failed"}, "attendee_api": {"ok": True, "detail": ""}}, now)
    assert bad["ready"] is False and "daily Meet check" in bad["verdict"]
    warn = status_mod.summarize({"canary": {"ok": False, "warn": True, "detail": "not run yet"}}, now)
    assert warn["ready"] is True and warn["warnings"] == ["canary"]
    assert status_mod.LABELS["canary"] == "Daily Meet check" and status_mod.LABELS["last_recording"] == "Last bot that recorded"


def _health_with(monkeypatch, checks):
    summary = status_mod.summarize(checks, datetime.now(timezone.utc))
    monkeypatch.setattr(app_mod, "_health", lambda request: summary)


def test_the_health_page_shows_dots_and_founders_get_run_now_and_the_screenshot(site, monkeypatch):
    client, worker = site
    dots = [{"tone": "pass", "label": "Sat 07:01: passed"}, {"tone": "fail", "label": "07:00: failed"}]
    _health_with(monkeypatch, {"canary": {"ok": False, "detail": "failed 07:00: state joining", "dots": dots, "shot_run": 7}})
    html = client.get("/status", headers=BOSS_HTML).text
    assert "Daily Meet check" in html and html.count('class="run-dot run-dot-') == 2 and 'title="07:00: failed"' in html
    assert 'action="https://meetings.hiredue.com/status/canary/run"' in html and "Run check now" in html and "/status/canary/7/screenshot" in html
    assert ">Fail<" in html.replace("</span>", "<").replace('">', ">") or "Fail" in html
    staff = client.get("/status", headers=STAFF_HTML).text
    assert "run-dot" in staff and "/status/canary/run" not in staff and "screenshot" not in staff


def test_run_check_now_is_founders_only_and_starts_a_check(site, monkeypatch, tmp_path):
    client, worker = site
    started = threading.Event()

    class Runner:
        refusal = ""

        def manual_refusal(self):
            return self.refusal

        def run(self, trigger):
            started.trigger = trigger
            started.set()

    worker.canary = Runner()
    assert client.post("/status/canary/run", headers=STAFF_HTML, follow_redirects=False).status_code == 403
    assert client.post("/status/canary/run", headers=as_user("guest@example.com"), follow_redirects=False).status_code == 403
    r = client.post("/status/canary/run", headers=BOSS_HTML, follow_redirects=False)
    assert r.status_code == 303 and "/status?ok=Check+started" in r.headers["location"]
    assert started.wait(2) and started.trigger == f"manual:{FOUNDER}"
    assert client.post("/status/canary/run", headers={**BOSS, "Origin": "https://evil.example"}).status_code == 403  # cross-site form refused
    worker.canary.refusal = "A check is already running. This page shows the result when it ends."
    r = client.post("/status/canary/run", headers={**BOSS, "Accept": "application/json"})
    assert r.status_code == 409 and "already running" in r.json()["detail"]
    r = client.post("/status/canary/run", headers=BOSS_HTML, follow_redirects=False)
    assert r.status_code == 303 and "err=A+check+is+already+running" in r.headers["location"]


def test_manual_checks_are_refused_while_one_runs_and_more_than_once_in_ten_minutes(tmp_path):
    runner, att, g, store = make_runner(tmp_path)
    assert runner.manual_refusal() == ""
    runner._busy.acquire()
    assert "already running" in runner.manual_refusal()
    runner._busy.release()
    store.start("schedule", runner.clock())  # a run left 'running' (another process, or a write that failed)
    assert "already running" in runner.manual_refusal()
    store.update(store.recent(1)[0]["id"], result="pass")
    store.start("manual:x", runner.clock() - timedelta(minutes=9), result="pass")
    assert "one manual check per 10 minutes" in runner.manual_refusal()
    runner.clock.now += timedelta(minutes=2)
    assert runner.manual_refusal() == ""


def test_the_screenshot_link_is_founders_only_and_signed(site):
    client, worker = site
    store = worker.canary_store = CanaryStore(worker.jobs._path)
    rid = store.start("schedule", result="fail")
    store.update(rid, screenshot="canary/bot_x.png")
    assert client.get(f"/status/canary/{rid}/screenshot", headers=ME, follow_redirects=False).status_code == 403
    r = client.get(f"/status/canary/{rid}/screenshot", headers=BOSS, follow_redirects=False)
    assert r.status_code == 302 and "/canary/bot_x.png?" in r.headers["location"] and "X-Amz-Signature=" in r.headers["location"] and r.headers["cache-control"] == "no-store"
    assert client.get(f"/status/canary/{rid + 1}/screenshot", headers=BOSS, follow_redirects=False).status_code == 404


def test_compute_health_has_both_new_rows_and_hides_canary_bots_from_recording_now(tmp_path):
    from recorder_glue.config import Settings

    os.environ.update({"DB_PATH": str(tmp_path / "h.sqlite3"), "WORK_DIR": str(tmp_path)})
    s = Settings.from_env()
    jobs = JobStore(s.db_path)

    class Att:
        def active_bots(self):
            return [{"id": "b1", "state": "joined_recording", "metadata": {"title": "Real"}}, {"id": "b2", "state": "joined_recording", "metadata": {"canary": True, "title": "Recorder daily check"}}]

        def ping(self):
            return "HTTP 200"

        def calendar(self, cal):
            return {"state": "connected"}

        def calendar_events(self, cal):
            return []

    w = SimpleNamespace(jobs=jobs, attendee=Att(), canary_store=CanaryStore(s.db_path), events_cache=None)
    w.google = SimpleNamespace(probe=lambda a, b: "ok")
    h = app_mod.compute_health(s, w)
    assert h["checks"]["recording_now"]["rows"] == ["Real: joined recording"]
    assert "canary" in h["checks"] and "last_recording" in h["checks"]


# 4. The last bot that recorded.

def test_last_bot_that_recorded():
    now = ist(2026, 12, 21, 18)
    jobs = [
        {"bot_id": "b1", "created_at": "", "state": {"meta": {"title": "GTM standup", "start_time": ist(2026, 12, 21, 10).isoformat()}, "attended": ["Asha"]}},
        {"bot_id": "b0", "created_at": "", "state": {"meta": {"title": "Older", "start_time": ist(2026, 12, 19, 10).isoformat()}, "attended": ["Asha"]}},
        {"bot_id": "up_1", "created_at": "", "state": {"meta": {"title": "Upload", "start_time": ist(2026, 12, 21, 17).isoformat()}, "source": "upload", "attended": []}},
        {"bot_id": "b2", "created_at": "", "state": {"meta": {"title": "Nobody came", "start_time": ist(2026, 12, 21, 16).isoformat()}, "attended": [], "skipped": "nobody joined"}},
    ]
    got = status_mod.check_last_recording(jobs, [], now)
    assert got["ok"] and got["detail"].startswith("GTM standup, 21 Dec 10:00 IST (8 h ago)")
    ev = {"id": "e1", "name": "Sales call", "start_time": ist(2026, 12, 21, 11).isoformat(), "end_time": ist(2026, 12, 21, 12).isoformat(), "bots": [{"state": "fatal_error"}]}
    assert status_mod.check_last_recording(jobs, [ev], now)["ok"]  # something recorded within 24 h
    later = now + timedelta(hours=20)
    warn = status_mod.check_last_recording(jobs, [{**ev, "start_time": (later - timedelta(hours=3)).isoformat(), "end_time": (later - timedelta(hours=2)).isoformat()}], later)
    assert warn["ok"] is False and "1 meeting(s) with a bot in the last 24 hours produced no recording" in warn["detail"] and "Sales call: fatal_error" in warn["rows"][0]
    quiet = status_mod.check_last_recording(jobs, [], later)
    assert quiet["ok"]  # nothing was scheduled, so nothing is wrong
    canary_ev = {**ev, "name": "[no-rec] Recorder daily check", "start_time": (later - timedelta(hours=3)).isoformat(), "end_time": (later - timedelta(hours=2)).isoformat()}
    assert status_mod.check_last_recording(jobs, [canary_ev], later)["ok"]
    assert "last_recording" not in status_mod.CRITICAL  # amber, never red


# 5. Canary bots stay out of everything.

def test_the_webhook_ignores_canary_bots_by_metadata_and_by_id(tmp_path):
    from tests.test_app import make_client

    client, worker = make_client(tmp_path)
    worker.canary_store = CanaryStore(str(tmp_path / "j.sqlite3"))
    done = {"trigger": "bot.state_change", "data": {"event_type": "post_processing_completed", "new_state": "ended"}}
    r = post(client, {**done, "idempotency_key": "k1", "bot_id": "bot_c1", "bot_metadata": {"canary": True}})
    assert r.json()["status"].startswith("ignored") and worker.queued == []
    worker.canary_store.add_bot("bot_c2")
    assert post(client, {**done, "idempotency_key": "k2", "bot_id": "bot_c2", "bot_metadata": {}}).json()["status"].startswith("ignored")
    assert post(client, {"idempotency_key": "k3", "bot_id": "bot_c2", "trigger": "participant_events.join_leave", "data": {"event_type": "leave"}}).json()["status"].startswith("ignored")
    assert worker.queued == [] and worker.jobs.get("bot_c1") is None
    assert post(client, {**done, "idempotency_key": "k4", "bot_id": "bot_real"}).json()["status"] == "recording queued"


def test_the_pipeline_never_turns_a_canary_bot_into_a_recording(tmp_path):
    p, att, g, jobs = make_pipeline(tmp_path)
    p.is_canary = lambda b: b == "bot_known"
    assert p.run("bot_known") == {} and jobs.get("bot_known") is None
    real = att.get_bot
    att.get_bot = lambda b: {**real(b), "metadata": {"canary": True, "title": "Recorder daily check"}}
    assert p.run("bot_meta") == {} and jobs.get("bot_meta") is None and jobs.listing() == []


def test_the_canary_event_never_shows_on_meetings_the_calendar_or_health(site):
    client, worker = site
    now = datetime.now(timezone.utc)
    t = now + timedelta(minutes=5)
    ev = {"id": "ev_canary", "name": "[no-rec] Recorder daily check", "start_time": t.isoformat(), "end_time": (t + timedelta(minutes=15)).isoformat(), "meeting_url": "https://meet.google.com/abc-defg-hij", "attendees": [], "bots": [], "raw": {"organizer": {"email": "recorder@hiredue.com"}}}
    worker.attendee.calendar_events = lambda cal, since=None: [ev]
    worker.events_cache = None
    assert "Recorder daily check" not in client.get("/meetings?tab=upcoming", headers=BOSS_HTML).text
    assert "Recorder daily check" not in client.get(f"/calendar?all=1&fresh=1&d={t.astimezone(IST).date().isoformat()}", headers=BOSS_HTML).text
    assert dashboard.upcoming_meetings([ev], FOUNDER, (FOUNDER,), "recorder@hiredue.com", {}, now) == []
    assert status_mod.check_upcoming([{**ev, "attendees": [{"email": "recorder@hiredue.com"}]}], "recorder@hiredue.com", now)["rows"] == []


# 6. Deleting recordings: who may.

def _grant_viewer(worker, bot_id="bot_03"):
    worker.jobs.add_viewer(bot_id, VIEWER, "a@hiredue.com")


@pytest.mark.parametrize("path", ["/r/bot_03/delete", "/r/bot_03/restore", "/r/bot_03/purge"])
def test_only_founders_may_delete_restore_or_purge(site, path):
    client, worker = site
    _grant_viewer(worker)
    for who in ("a@hiredue.com", VIEWER, "guest@example.com"):
        assert client.post(path, headers={**as_user(who), "Accept": "application/json"}).status_code == 403, who
    assert worker.jobs.get("bot_03")["deleted_at"] is None
    assert client.post("/r/nope/delete", headers={**BOSS, "Accept": "application/json"}).status_code == 404


def test_delete_ends_the_watch_pages_single_action_row_in_red(site):
    client, worker = site
    boss = client.get("/r/bot_03", headers=BOSS_HTML).text
    main = re.search(r'<div class="act-row">(.*?)</div>', boss, re.S).group(1)
    assert re.search(r'class="btn btn-ghost btn-sm act-del" href="#delete-recording" data-dialog[^>]*aria-label="Delete recording">.*?<span class="act-label">Delete</span></a>\s*$', main, re.S)
    assert "act-del" not in client.get("/r/bot_03", headers=STAFF_HTML).text
    css = open(os.path.join(os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    rules = "".join(re.findall(r'\.act-row>\.act-del[^{]*\{([^}]*)\}', css))
    assert "margin-left:auto" in rules and "var(--danger-foreground)" in rules


def test_delete_controls_are_shown_to_founders_only(site):
    client, worker = site
    for path in ("/meetings", "/directories", "/r/bot_03", "/data/cards?folder=all&offset=24"):
        boss = client.get(path, headers=BOSS_HTML).text
        staff = client.get(path, headers=STAFF_HTML).text
        assert "Delete recording" in boss, path
        assert "Delete recording" not in staff and "delete-recording" not in staff, path
    assert 'href="https://meetings.hiredue.com/directories/deleted"' in client.get("/directories", headers=BOSS_HTML).text
    assert "Recently deleted" not in client.get("/directories", headers=STAFF_HTML).text
    assert client.get("/directories/deleted", headers=STAFF_HTML).status_code == 404


# 7. A deleted recording disappears for everyone but founders.

def _delete(client, bot_id="bot_03", back="/meetings"):
    return client.post(f"/r/{bot_id}/delete", data={"back": back}, headers=BOSS_HTML, follow_redirects=False)


def test_delete_without_javascript_posts_and_redirects_with_a_message(site):
    client, worker = site
    r = _delete(client, back="/directories")
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/directories?ok=Deleted+")
    job = worker.jobs.get("bot_03")
    assert job["deleted_by"] == FOUNDER and job["deleted_at"]
    r = client.post("/r/bot_03/delete", data={"back": "/r/bot_03"}, headers=BOSS_HTML, follow_redirects=False)
    assert r.headers["location"].startswith("https://meetings.hiredue.com/meetings?ok=")  # never back to a page the others can no longer open
    assert client.post("/r/bot_04/delete", headers={**BOSS, "Accept": "application/json", "Content-Type": "application/json"}, json={}).json()["status"] == "deleted"


def test_a_deleted_recording_is_gone_from_every_list_count_and_search(site):
    client, worker = site
    _grant_viewer(worker)
    fs = app_mod.app.state.folders
    f = fs.create("Sales", None, FOUNDER)
    fs.add("bot_03", f["id"])
    _delete(client)
    for who in ("a@hiredue.com", VIEWER, FOUNDER):
        h = {**as_user(who), "Accept": "text/html"}
        assert 'data-bot="bot_03"' not in client.get("/meetings?show=all", headers=h).text, who
        assert 'data-bot="bot_03"' not in client.get("/directories?show=all", headers=h).text, who
        assert 'data-bot="bot_03"' not in client.get(f"/directories/{f['id']}", headers=h).text, who
        assert "bot_03" not in client.get("/data/cards?folder=all&offset=0&q=Sync+number+03", headers=h).text, who
        assert all(i["bot_id"] != "bot_03" for i in client.get("/data/library", headers=as_user(who)).json()["items"]), who
        assert "bot_03" not in client.get("/meetings?q=Sync+number+03", headers=h).text, who
        assert all(r["bot_id"] != "bot_03" for r in client.get(f"/data/folders/{f['id']}/recordings", headers=as_user(who)).json()), who
        tree = client.get("/data/folders", headers=as_user(who)).json()["tree"]
        assert [n["count"] for n in tree if n["id"] == f["id"]] == [0], who
        cal = client.get("/calendar?d=2026-11-04", headers=h).text
        assert "/r/bot_03" not in cal, who
        if who != VIEWER:  # the viewer was given bot_03 only
            assert "/r/bot_02" in cal, who
            assert "/r/bot_03" not in client.get("/r/bot_02", headers=h).text, who  # Up next
    assert client.get("/data/cards?bot=bot_03", headers=BOSS).status_code == 404


def test_a_deleted_recording_answers_404_to_non_founders_on_every_route(site):
    client, worker = site
    _grant_viewer(worker)
    worker.jobs.save_state("bot_03", thumb="thumbs/bot_03.jpg", thumb_v=1, strip={"blob": "thumbs/bot_03-strip.jpg"})
    _delete(client)
    routes = [("get", "/r/bot_03"), ("get", "/r/bot_03/stream"), ("get", "/r/bot_03/download"), ("get", "/r/bot_03/thumb.jpg"), ("get", "/r/bot_03/strip.jpg"), ("get", "/data/recordings/bot_03"), ("get", "/data/recordings/bot_03/actions"), ("get", "/data/recordings/bot_03/folders"), ("post", "/r/bot_03/actions/youtube"), ("post", "/recordings/bot_03/email"), ("post", "/recordings/bot_03/retry"), ("post", "/data/recordings/bot_03/access"), ("post", "/data/recordings/bot_03/folders"), ("post", "/data/recordings/bot_03/color")]
    for who in ("a@hiredue.com", VIEWER):
        for method, path in routes:
            r = getattr(client, method)(path, headers={**as_user(who), "Accept": "application/json"}, follow_redirects=False)
            assert r.status_code == 404, (who, path, r.status_code)


def test_founders_can_open_a_deleted_recording_but_not_act_on_it(site, monkeypatch):
    client, worker = site
    worker.jobs.save_state("bot_03", doc={"id": "d1", "link": "https://docs/d1"}, video_id="yt1")
    _delete(client)
    html = client.get("/r/bot_03", headers=BOSS_HTML).text
    assert "data-deleted-banner" in html and "Deleted by Shivam" in html and "It will be removed for good on" in html
    assert 'action="https://meetings.hiredue.com/r/bot_03/restore"' in html and 'href="#purge-bot_03"' in html and 'id="purge-bot_03"' in html
    assert 'id="actions"' not in html and "/actions/youtube" not in html
    assert client.get("/data/recordings/bot_03", headers=BOSS).status_code == 200
    assert client.get("/r/bot_03/stream", headers=BOSS, follow_redirects=False).status_code == 302
    for path in ("/r/bot_03/actions/youtube", "/recordings/bot_03/retry", "/data/recordings/bot_03/access"):
        assert client.post(path, headers={**BOSS, "Accept": "application/json"}, json={"email": "z@hiredue.com"}).status_code == 409, path
    r = client.post("/recordings/bot_03/email", data={"back": "/r/bot_03"}, headers=BOSS_HTML, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"] and "deleted" in r.headers["location"]
    assert client.post("/reprocess/bot_03", headers=BOSS).status_code == 409


def test_deleting_cancels_queued_actions_and_the_action_thread_skips_it(site, tmp_path):
    client, worker = site
    worker.jobs.queue_action("bot_03", "youtube", "a@hiredue.com", lambda st: None)
    worker.jobs.set_action("bot_03", "doc", status="running")
    _delete(client)
    actions = worker.jobs.state("bot_03")["actions"]
    assert actions["youtube"]["status"] == "" and actions["doc"]["status"] == "running"
    assert ("bot_03", "doc") not in worker.jobs.pending_actions()
    p, att, g, jobs = make_pipeline(tmp_path)
    jobs.seed("bot_9", meta={"title": "T", "date": "2026-12-01", "month": "2026-12"}, attended=["A"], notes_md="x", blob_name="b.mp4")
    jobs.queue_action("bot_9", "youtube", "a", lambda st: None)
    jobs.soft_delete("bot_9", FOUNDER)
    p.run_action("bot_9", "youtube")
    assert g.uploads == [] and jobs.state("bot_9")["actions"]["youtube"]["status"] == ""


# 8. Recently deleted, restore.

def test_recently_deleted_lists_who_when_and_how_long_with_restore_and_delete_now(site):
    client, worker = site
    worker.jobs.save_state("bot_05", doc={"id": "d1", "link": "https://docs/d1"})
    _delete(client, "bot_05")
    page = client.get("/directories/deleted", headers=BOSS_HTML).text
    assert "Recently deleted" in page and "Sync number 05" in page and "Deleted by Shivam" in page and "removed for good on" in page and "(in 30 days)" in page
    assert "Stays on Google: Google Doc." in page
    assert 'action="https://meetings.hiredue.com/r/bot_05/restore"' in page and 'href="#purge-bot_05"' in page and 'action="https://meetings.hiredue.com/r/bot_05/purge"' in page
    assert re.search(r'Recently deleted</span><span class="count">1<', page)
    r = client.post("/r/bot_05/restore", data={"back": "/directories/deleted"}, headers=BOSS_HTML, follow_redirects=False)
    assert r.status_code == 303 and "ok=Restored" in r.headers["location"]
    assert worker.jobs.get("bot_05")["deleted_at"] is None
    assert 'data-bot="bot_05"' in client.get("/meetings?show=all", headers=STAFF_HTML).text
    assert "Nothing deleted" in client.get("/directories/deleted", headers=BOSS_HTML).text


def test_the_delete_dialog_says_what_happens_and_names_the_copies_that_stay(site):
    client, worker = site
    worker.jobs.save_state("bot_03", doc={"id": "d1", "link": "https://docs/d1"}, video_id="yt1", drive_file={"id": "f1", "link": "x", "public": True})
    html = client.get("/r/bot_03", headers=BOSS_HTML).text
    dialog = html[html.index('id="delete-recording"'):]
    dialog = dialog[:dialog.index("</dialog>")]
    assert "30 days" in dialog and "video, thumbnails, transcript and notes on this site are removed for good" in dialog
    assert "Not removed: the YouTube video, Google Drive copy and Google Doc" in dialog and 'action="https://meetings.hiredue.com/r/bot_03/delete"' in dialog
    cards = client.get("/meetings?show=all", headers=BOSS_HTML).text
    assert 'data-delete-for="bot_03"' in cards and 'data-copies="YouTube video|Google Drive copy|Google Doc"' in cards and 'href="https://meetings.hiredue.com/r/bot_03#delete-recording"' in cards
    assert "window.confirm" not in open(os.path.join(os.path.dirname(app_mod.__file__), "static", "app.js")).read()


# 9. Purge.

class Gone:
    """RecordingBlobs.delete_blobs, faked."""

    def __init__(self, monkeypatch, fail=False):
        self.names = []
        gone = self

        def delete_blobs(self, names):
            if fail:
                raise RuntimeError("storage down")
            gone.names.extend(names)
            return names

        monkeypatch.setattr(RecordingBlobs, "delete_blobs", delete_blobs)


class DeletingAttendee:
    def __init__(self, status=200):
        self.deleted = []
        self.status = status

    def delete_data(self, bot_id):
        if self.status != 200:
            raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://a"), response=httpx.Response(self.status))
        self.deleted.append(bot_id)


def make_purger(tmp_path, jobs, clock=None, attendee=None):
    return Purger(jobs=jobs, folders=lambda: FolderStore(jobs._path), blobs=RecordingBlobs("stmeetrec", "a2V5", "recordings"), attendee=attendee or DeletingAttendee(), work_dir=str(tmp_path), clock=clock or (lambda: datetime.now(timezone.utc)))


def _seed(jobs, bot_id, **extra):
    jobs.seed(bot_id, meta={"title": "Board call", "date": "2026-11-01", "event_id": "evt_" + bot_id}, attended=["A"], notes_md="## Notes\n- secret", transcript_lines=["[00:00:01] A: secret"], blob_name=f"{bot_id}-rec_1.mp4", thumb=f"thumbs/{bot_id}.jpg", strip={"blob": f"thumbs/{bot_id}-strip.jpg"}, event={"people": [{"email": "a@hiredue.com"}]}, **extra)
    jobs.mark(bot_id, "done")


def test_purge_runs_after_thirty_days_not_before_and_only_once(tmp_path, monkeypatch):
    gone = Gone(monkeypatch)
    jobs = JobStore(str(tmp_path / "p.sqlite3"))
    _seed(jobs, "bot_old")
    _seed(jobs, "bot_new")
    _seed(jobs, "bot_live")
    jobs.soft_delete("bot_old", FOUNDER)
    jobs.soft_delete("bot_new", FOUNDER)
    now = datetime.now(timezone.utc)
    with jobs._conn() as c:
        c.execute("UPDATE jobs SET deleted_at = ? WHERE bot_id = 'bot_old'", ((now - timedelta(days=30, minutes=1)).isoformat(),))
        c.execute("UPDATE jobs SET deleted_at = ? WHERE bot_id = 'bot_new'", ((now - timedelta(days=29, hours=23)).isoformat(),))
    att = DeletingAttendee()
    p = make_purger(tmp_path, jobs, attendee=att)
    assert p.purge_due() == 1 and att.deleted == ["bot_old"]
    assert set(gone.names) == {"bot_old-rec_1.mp4", "thumbs/bot_old.jpg", "thumbs/bot_old-strip.jpg"}
    assert p.purge_due() == 0 and att.deleted == ["bot_old"]  # idempotent
    assert jobs.get("bot_new")["purged_at"] is None and jobs.get("bot_live")["deleted_at"] is None


def test_the_tombstone_keeps_only_what_stops_the_recording_coming_back(tmp_path, monkeypatch):
    Gone(monkeypatch)
    jobs = JobStore(str(tmp_path / "p.sqlite3"))
    _seed(jobs, "bot_1", video_id="yt1", doc={"id": "d1"})
    jobs.add_viewer("bot_1", VIEWER, "a@hiredue.com")
    fs = FolderStore(jobs._path)
    f = fs.create("Board", None, FOUNDER)
    fs.set_color(f["id"], "mint")
    fs.add("bot_1", f["id"])
    fs.pick_color("bot_1", f["id"])
    (tmp_path / "bot_1.mp4").write_bytes(b"x")
    (tmp_path / "bot_1.mp4.part").write_bytes(b"x")
    (tmp_path / "bot_10.mp4").write_bytes(b"keep")
    jobs.soft_delete("bot_1", FOUNDER)
    assert make_purger(tmp_path, jobs).purge("bot_1")
    job = jobs.get("bot_1")
    assert job["state"] == {"meta": {"title": "Board call", "event_id": "evt_bot_1"}, "purged": True}
    assert job["status"] == "purged" and job["deleted_by"] == FOUNDER and job["purged_at"]
    assert jobs.viewers("bot_1") == [] and fs.memberships() == {} and fs.color_picks() == {}
    assert not (tmp_path / "bot_1.mp4").exists() and not (tmp_path / "bot_1.mp4.part").exists() and (tmp_path / "bot_10.mp4").exists()
    # Nothing brings it back: the webhook's upsert, a save from a pipeline still running, retry, restore, calendar sync.
    jobs.upsert("bot_1")
    jobs.save_state("bot_1", notes_md="again")
    jobs.mark("bot_1", "done")
    jobs.reset_for_retry("bot_1")
    assert not jobs.restore("bot_1")
    assert jobs.get("bot_1")["state"] == {"meta": {"title": "Board call", "event_id": "evt_bot_1"}, "purged": True} and jobs.get("bot_1")["status"] == "purged"
    assert "evt_bot_1" in jobs.recorded_event_ids()
    assert jobs.listing() == [] and jobs.pending() == [] and jobs.deleted() == []
    assert not make_purger(tmp_path, jobs).purge("bot_1")


def test_the_pipeline_and_the_webhook_leave_deleted_and_purged_recordings_alone(tmp_path, monkeypatch):
    p, att, g, jobs = make_pipeline(tmp_path)
    jobs.seed("bot_1", meta={"title": "T", "date": "2026-12-01", "month": "2026-12", "event_id": "evt_1"})
    jobs.soft_delete("bot_1", FOUNDER)
    att.get_bot = lambda b: pytest.fail("the pipeline asked Attendee about a deleted recording")
    p.run("bot_1")
    assert jobs.get("bot_1")["status"] == "queued" and "evt_1" in jobs.recorded_event_ids()
    from tests.test_app import make_client

    client, worker = make_client(tmp_path / "w" if (tmp_path / "w").mkdir() is None else tmp_path)
    worker.jobs.seed("bot_2", meta={"title": "T"})
    worker.jobs.soft_delete("bot_2", FOUNDER)
    worker.jobs.upsert("bot_2")
    assert worker.jobs.get("bot_2")["deleted_at"]


def test_purging_an_upload_deletes_its_file_but_never_calls_attendee(tmp_path, monkeypatch):
    gone = Gone(monkeypatch)
    jobs = JobStore(str(tmp_path / "p.sqlite3"))
    jobs.seed("up_abc", meta={"title": "Client call"}, source="upload", blob_name="uploaded/up_abc.mov", upload={"ext": ".mov"}, thumb="thumbs/up_abc.jpg")
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "up_abc-x1").mkdir()
    (tmp_path / "up_abc.mov").write_bytes(b"x")
    jobs.soft_delete("up_abc", FOUNDER)
    att = DeletingAttendee()
    assert make_purger(tmp_path, jobs, attendee=att).purge("up_abc")
    assert att.deleted == [] and "uploaded/up_abc.mov" in gone.names and "thumbs/up_abc.jpg" in gone.names
    assert not (tmp_path / "up_abc.mov").exists() and not (tmp_path / "uploads" / "up_abc-x1").exists()


def test_a_purge_that_cannot_reach_storage_or_attendee_is_left_for_tomorrow(tmp_path, monkeypatch):
    jobs = JobStore(str(tmp_path / "p.sqlite3"))
    _seed(jobs, "bot_1")
    jobs.soft_delete("bot_1", FOUNDER)
    Gone(monkeypatch, fail=True)
    with pytest.raises(RuntimeError):
        make_purger(tmp_path, jobs).purge("bot_1")
    assert jobs.get("bot_1")["purged_at"] is None and len(jobs.deleted()) == 1
    assert jobs.get("bot_1")["purging_at"] and not jobs.restore("bot_1")  # its purge started: never restorable again
    assert jobs.purge_due("2000-01-01T00:00:00+00:00") == ["bot_1"]  # an unfinished purge is picked up by the next pass whatever its age
    Gone(monkeypatch)
    att = DeletingAttendee()
    att.delete_data = lambda b: (_ for _ in ()).throw(httpx.ConnectError("Attendee down"))
    with pytest.raises(httpx.ConnectError):
        make_purger(tmp_path, jobs, attendee=att).purge("bot_1")
    assert jobs.get("bot_1")["purged_at"] is None
    assert make_purger(tmp_path, jobs, attendee=DeletingAttendee(404)).purge("bot_1")  # Attendee no longer has the bot: nothing left to delete there


def test_delete_now_purges_at_once_and_only_from_recently_deleted(site, monkeypatch):
    client, worker = site
    gone = Gone(monkeypatch)
    worker.attendee.delete_data = lambda b: worker.queued.append(("delete_data", b))
    r = client.post("/r/bot_06/purge", headers=BOSS_HTML, follow_redirects=False)
    assert r.status_code == 303 and "err=Delete+the+recording+first" in r.headers["location"]
    _delete(client, "bot_06")
    r = client.post("/r/bot_06/purge", headers=BOSS_HTML, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/directories/deleted?ok=Removed")
    assert ("delete_data", "bot_06") in worker.queued and "bot_06.mp4" in gone.names
    assert client.get("/r/bot_06", headers=BOSS_HTML).status_code == 404
    assert "Sync number 06" not in client.get("/directories/deleted", headers=BOSS_HTML).text
    assert client.post("/r/bot_06/purge", headers={**BOSS, "Accept": "application/json"}).status_code == 404


def test_blob_deletes_refuse_odd_names():
    blobs = RecordingBlobs("stmeetrec", "a2V5", "recordings")
    for bad in ("", "thumbs/", "../x", "/abs"):
        with pytest.raises(ValueError):
            blobs.delete_blobs([bad])


def test_listing_filters_deleted_in_sql_not_per_row(tmp_path):
    jobs = JobStore(str(tmp_path / "p.sqlite3"))
    for i in range(3):
        jobs.seed(f"b{i}", meta={"title": str(i)})
    jobs.soft_delete("b1", FOUNDER)
    seen = []
    real = jobs._conn

    def spy():
        c = real()
        c.set_trace_callback(seen.append)
        return c

    jobs._conn = spy
    assert [j["bot_id"] for j in jobs.listing()] == ["b2", "b0"]
    assert len(seen) == 1 and "deleted_at IS NULL" in seen[0]


# 10. The weekly upstream script's parsing.

SCRIPT = os.path.join(ROOT, "scripts", "attendee-upstream.sh")


def _bash(snippet, stdin=""):
    return subprocess.run(["bash", "-c", f"source {SCRIPT}; {snippet}"], input=stdin, capture_output=True, text=True, check=True).stdout


def test_the_upstream_script_picks_meet_paths_and_ignores_meeting():
    files = "\n".join([
        "bots/google_meet_bot_adapter/google_meet_ui_methods.py",
        "bots/web_bot_adapter/web_bot_adapter.py",
        "bots/web_bot_adapter/navigation_configs/google_meet.json",
        "bots/migrations/0060_googlemeetbotlogingroup_googlemeetbotlogin.py",
        "bots/tests/test_google_meet_bot.py",
        "docs/meet.md",
        "bots/meeting_url_utils.py",
        "bots/e2e_tests/meeting_stress_test.py",
        "bots/zoom_web_bot_adapter/zoom_web_ui_methods.py",
        "bots/teams_bot_adapter/teams_ui_methods.py",
    ])
    assert _bash("meet_files", files).split() == ["bots/google_meet_bot_adapter/google_meet_ui_methods.py", "bots/web_bot_adapter/web_bot_adapter.py", "bots/web_bot_adapter/navigation_configs/google_meet.json", "bots/migrations/0060_googlemeetbotlogingroup_googlemeetbotlogin.py", "bots/tests/test_google_meet_bot.py", "docs/meet.md"]


def test_the_upstream_issue_body_lists_commits_oldest_first_with_the_bump_steps():
    commits = [
        {"sha": "78dcb3f9c3fd35ea8d34c4b9d4d575f0201b88ae", "date": "2026-12-17T18:19:18Z", "message": "Handle blocking element for cc language in gmeet join\n\nlong text", "url": "https://github.com/attendee-labs/attendee/commit/78dcb3f", "files": ["bots/google_meet_bot_adapter/google_meet_ui_methods.py"]},
        {"sha": "ba5d038a7834388e376305d4b478f367ac43ede4", "date": "2026-12-02T17:38:29Z", "message": "do at least 2 cookie checks", "url": "https://github.com/attendee-labs/attendee/commit/ba5d038", "files": []},
    ]
    body = _bash("render_body e0f9339cce05c59228e0880ae7da38f3047f9106 main 270", "\n".join(json.dumps(c) for c in commits))
    assert body.startswith("Our pin is `e0f9339cce05` (the `ATTENDEE_COMMIT` file). Upstream `main` is 270 commit(s) ahead; **2** of them touch Google Meet code:")
    assert body.index("ba5d038") < body.index("78dcb3f") and "long text" not in body
    assert "[`78dcb3f`](https://github.com/attendee-labs/attendee/commit/78dcb3f) 2026-12-17 `Handle blocking element for cc language in gmeet join`" in body
    assert "`bots/google_meet_bot_adapter/google_meet_ui_methods.py`" in body
    for step in ("ATTENDEE_COMMIT", "git apply --check", "scripts/deploy.sh", "Run check now"):
        assert step in body


def test_the_workflow_runs_weekly_with_the_permissions_it_needs():
    wf = open(os.path.join(ROOT, ".github", "workflows", "attendee-upstream.yml")).read()
    assert 'cron: "30 3 * * 1"' in wf and "workflow_dispatch" in wf and "issues: write" in wf and "contents: read" in wf and "scripts/attendee-upstream.sh" in wf
    assert os.access(SCRIPT, os.X_OK)



# Review fixes: script failures, restore, purge order, interrupted runs, screenshots, canary events.

FAKE_GH = """#!/usr/bin/env bash
echo "$*" >> "$GH_LOG"
case "$*" in
  *"$FAIL_ON"*) exit 1 ;;
esac
case "$1 $2" in
  "api --paginate") exit 0 ;;
  "issue list") echo 7 ;;
esac
case "$*" in
  *"/commits?"*) exit 0 ;;
esac
exit 0
"""


def _run_script_with_fake_gh(tmp_path, fail_on):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    log = tmp_path / "gh.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GH_LOG": str(log), "FAIL_ON": fail_on, "GITHUB_REPOSITORY": "o/r"}
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True, text=True)
    return r, log.read_text() if log.exists() else ""


@pytest.mark.parametrize("fail_on", ["compare/", "commits?sha=", "issue list"])
def test_a_github_failure_exits_and_never_touches_the_issue(tmp_path, fail_on):
    r, calls = _run_script_with_fake_gh(tmp_path, fail_on)
    assert r.returncode != 0 and "leaving the issue alone" in r.stderr
    assert "issue close" not in calls and "issue create" not in calls and "issue edit" not in calls


def test_with_github_answering_and_nothing_pending_the_open_issue_is_closed(tmp_path):
    r, calls = _run_script_with_fake_gh(tmp_path, "never-matches")
    assert r.returncode == 0 and "issue close 7" in calls  # the fake answers every query with nothing, so the open issue #7 goes


def test_issue_body_keeps_upstream_text_harmless():
    c = {"sha": "a" * 40, "date": "2026-12-01T00:00:00Z", "message": "Fix `x` for @someone (#123)", "url": "https://github.com/attendee-labs/attendee/commit/a", "files": []}
    body = _bash("render_body " + "b" * 40 + " main 1", json.dumps(c))
    line = [l for l in body.splitlines() if l.startswith("- [")][0]
    assert line.endswith("`Fix 'x' for @\u200bsomeone (attendee-labs/attendee#123)`")
    assert "@someone" not in body and " #123" not in body


def test_restore_resumes_a_recording_that_was_mid_way(site):
    client, worker = site
    worker.jobs.mark("bot_07", "queued")
    _delete(client, "bot_07")
    worker.queued.clear()
    client.post("/r/bot_07/restore", headers=BOSS_HTML, follow_redirects=False)
    assert worker.queued == [("recording", "bot_07")]
    _delete(client, "bot_08")  # done when deleted: nothing to resume
    worker.queued.clear()
    client.post("/r/bot_08/restore", headers=BOSS_HTML, follow_redirects=False)
    assert worker.queued == []


def test_restore_of_an_upload_goes_back_to_the_upload_lane(tmp_path):
    from recorder_glue.app import Worker

    w = Worker.__new__(Worker)
    w.jobs = JobStore(str(tmp_path / "w.sqlite3"))
    w.canary_store = CanaryStore(str(tmp_path / "w.sqlite3"))
    lanes = []
    w.uploads = SimpleNamespace(enqueue=lambda b: lanes.append(("upload", b)))
    w._q = SimpleNamespace(put=lambda item: lanes.append(item))
    w.jobs.seed("up_x", source="upload")
    w.enqueue("recording", "up_x")
    assert lanes == [("upload", "up_x")]


def test_purge_asks_attendee_first_and_restore_is_refused_once_it_starts(tmp_path, monkeypatch):
    order = []
    monkeypatch.setattr(RecordingBlobs, "delete_blobs", lambda self, names: order.append("blobs") or names)
    jobs = JobStore(str(tmp_path / "p.sqlite3"))
    _seed(jobs, "bot_1")
    jobs.soft_delete("bot_1", FOUNDER)

    class Att:
        def delete_data(self, b):
            order.append("attendee")
            assert jobs.get(b)["purging_at"] and not jobs.restore(b)  # marked before anything is removed

    assert make_purger(tmp_path, jobs, attendee=Att()).purge("bot_1")
    assert order == ["attendee", "blobs"]


@pytest.mark.parametrize("status, body, bot_state, left", [
    (404, "", "", False),
    (400, '{"error": "Bot is in state data_deleted"}', "", False),
    (409, "{}", "data_deleted", False),
    (400, '{"error": "Bot must be ended"}', "joined_recording", True),
])
def test_attendee_refusals_still_purge_our_files(tmp_path, monkeypatch, caplog, status, body, bot_state, left):
    gone = Gone(monkeypatch)
    jobs = JobStore(str(tmp_path / "p.sqlite3"))
    _seed(jobs, "bot_1")
    jobs.soft_delete("bot_1", FOUNDER)

    class Att:
        def delete_data(self, b):
            raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://a"), response=httpx.Response(status, text=body))

        def get_bot(self, b):
            return {"state": bot_state}

    with caplog.at_level(logging.WARNING, logger="recorder_glue.deletion"):
        assert make_purger(tmp_path, jobs, attendee=Att()).purge("bot_1")
    st = jobs.get("bot_1")["state"]
    assert jobs.get("bot_1")["purged_at"] and "bot_1-rec_1.mp4" in gone.names
    assert ("attendee_data_left" in st) is left
    if left:
        assert "HTTP 400" in st["attendee_data_left"] and "Bot must be ended" in st["attendee_data_left"]
        assert any("would not delete" in r.getMessage() for r in caplog.records)


def test_the_restore_route_refuses_a_recording_whose_purge_started(site):
    client, worker = site
    _delete(client, "bot_09")
    worker.jobs.mark_purging("bot_09")
    r = client.post("/r/bot_09/restore", headers={**BOSS, "Accept": "application/json"})
    assert r.status_code == 409 and "can no longer be restored" in r.json()["detail"]
    page = client.get("/directories/deleted", headers=BOSS_HTML).text
    assert "Being removed for good" in page and 'action="https://meetings.hiredue.com/r/bot_09/restore"' not in page
    assert worker.jobs.get("bot_09")["deleted_at"]


def test_an_interrupted_run_is_marked_only_after_its_cleanup_works(tmp_path):
    runner, att, g, store = make_runner(tmp_path, states=["joining"], fail=("delete_data",))
    rid = store.start("schedule", runner.clock())
    store.update(rid, bot_id="bot_old", event_id="ev_old")
    runner.recover()
    assert store.get(rid)["result"] == "cleaning" and "ev_old" in g.deleted
    assert not canary.due(runner.clock(), "07:00", store.scheduled_since(canary.slot(runner.clock(), "07:00")))  # cleanup pending blocks the slot
    att.fail.clear()
    runner.recover()  # the next start tries again
    assert store.get(rid)["result"] == "interrupted" and att.deleted == ["bot_old"]


def test_interrupted_runs_count_toward_the_slot_tries():
    at, t0 = "07:00", ist(2026, 12, 21, 7)
    one = [{"result": "interrupted", "started_at": t0.isoformat()}]
    assert canary.due(t0 + timedelta(minutes=5), at, one)  # a restart: run again straight away
    three = one + [{"result": "skipped", "started_at": (t0 + timedelta(minutes=5)).isoformat()}, {"result": "interrupted", "started_at": (t0 + timedelta(hours=1, minutes=5)).isoformat()}]
    assert not canary.due(t0 + timedelta(hours=3), at, three)


def test_no_screenshot_when_another_bot_was_in_a_call(tmp_path):
    class Blobs:
        configured = True

        def list_recent(self, prefix, since):
            raise AssertionError("must not look for a screenshot")

    busy_at_start = [{"state": "joined_recording", "metadata": {}}]
    runner, att, g, store = make_runner(tmp_path, states=["fatal_error"], blobs=Blobs(), active=busy_at_start)
    assert runner.run()["screenshot"] == ""
    runner, att, g, store = make_runner(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, states=["fatal_error"], blobs=Blobs())
    att.active_bots = lambda: [] if att.polls == 0 else [{"state": "joining", "metadata": {}}]  # someone else's bot joined during the check
    assert runner.run()["screenshot"] == ""


def test_canary_events_are_recognised_by_id_or_exact_title_only():
    assert canary.is_canary_event({"id": "e1", "name": "Anything"}, frozenset({"e1"}))
    assert canary.is_canary_event({"id": "e2", "name": "  [no-rec] Recorder daily check "})
    assert not canary.is_canary_event({"id": "e3", "name": "Recorder daily check review with Asha"})
    assert not canary.is_canary_event({"id": "e4", "name": "[no-rec] Recorder daily check"}, no_rec_tag="[skip]")
    now = ist(2026, 12, 21, 12)
    t = now + timedelta(hours=1)
    real = {"id": "e3", "name": "Recorder daily check review", "start_time": t.isoformat(), "attendees": [{"email": "recorder@hiredue.com"}], "meeting_url": "https://meet.google.com/x", "bots": []}
    assert len(status_mod.check_upcoming([real], "recorder@hiredue.com", now)["rows"]) == 1
    hidden = {**real, "id": "e1", "name": "Renamed by someone"}
    assert status_mod.check_upcoming([hidden], "recorder@hiredue.com", now, canary_ids=frozenset({"e1"}))["rows"] == []


def test_the_check_makes_its_event_with_its_own_id_and_deletes_it_when_google_fails_midway(tmp_path):
    runner, att, g, store = make_runner(tmp_path, gfail=("create_event",))
    run = runner.run()
    eid = g.events[0]["event_id"]
    assert re.fullmatch(r"[0-9a-v]{32}", eid) and run["result"] == "fail" and eid in g.deleted and run["event_id"] == eid
    assert eid in store.event_ids()


def test_a_failed_result_write_is_retried_so_the_run_never_stays_running(tmp_path, monkeypatch):
    runner, att, g, store = make_runner(tmp_path)
    real = store.update
    calls = {"n": 0}

    def flaky(rid, **fields):
        if "finished_at" in fields and calls["n"] == 0:
            calls["n"] += 1
            raise RuntimeError("database is locked")
        return real(rid, **fields)

    monkeypatch.setattr(store, "update", flaky)
    assert runner.run()["result"] == "pass"


def test_last_recording_needs_someone_in_the_call_and_counts_deleted_recordings(tmp_path):
    now = ist(2026, 12, 21, 18)
    jobs = JobStore(str(tmp_path / "l.sqlite3"))
    jobs.seed("b_skip", meta={"title": "Empty", "start_time": ist(2026, 12, 21, 16).isoformat()}, attended=["Ghost"], skipped="nobody joined")
    jobs.seed("b_started", meta={"title": "Started only", "start_time": ist(2026, 12, 21, 15).isoformat()}, recording_started_ms=1)
    jobs.seed("b_del", meta={"title": "Deleted call", "start_time": ist(2026, 12, 21, 11).isoformat()}, attended=["Asha"])
    jobs.soft_delete("b_del", FOUNDER)
    got = status_mod.check_last_recording(jobs.listing(include_deleted=True), [], now)
    assert got["ok"] and got["detail"].startswith("Deleted call, 21 Dec 11:00 IST")

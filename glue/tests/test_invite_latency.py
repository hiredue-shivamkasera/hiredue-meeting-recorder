import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx

from recorder_glue import app as app_mod
from recorder_glue.attendee import AttendeeClient
from recorder_glue.calendar_watch import OVERLAP, CalendarWatch
from recorder_glue.config import Settings
from tests.test_app import as_user

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def wait_for(cond, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def NOOP():
    pass


class Changes:
    def __init__(self):
        self.items = []
        self.asked = []

    def __call__(self, since):
        self.asked.append(since)
        return list(self.items)


def test_first_look_only_sets_the_starting_point():
    # The glue runs a full sync at startup, so the backlog before it is not news.
    changes = Changes()
    changes.items = [{"id": "e1", "updated": "2026-12-20T09:00:00Z"}]
    assert CalendarWatch(changes).check(T0, NOOP) is False and changes.asked == []


def test_an_edit_since_the_last_look_counts_once():
    changes = Changes()
    w = CalendarWatch(changes)
    w.check(T0, NOOP)
    assert w.check(T0 + timedelta(minutes=1), NOOP) is False
    changes.items = [{"id": "e1", "updated": "2026-12-20T10:01:30Z"}]
    assert w.check(T0 + timedelta(minutes=2), NOOP) is True
    assert w.check(T0 + timedelta(minutes=3), NOOP) is False  # the overlap returns it again, but it was already reported
    changes.items = [{"id": "e1", "updated": "2026-12-20T10:03:10Z"}]
    assert w.check(T0 + timedelta(minutes=4), NOOP) is True  # a second edit of the same event is new


def test_each_look_reaches_back_past_the_previous_one():
    changes = Changes()
    w = CalendarWatch(changes)
    w.check(T0, NOOP)
    w.check(T0 + timedelta(minutes=1), NOOP)
    assert changes.asked == [T0 - OVERLAP]


def test_a_failed_look_is_covered_by_the_next():
    changes = Changes()
    w = CalendarWatch(changes)
    w.check(T0, NOOP)

    def boom(since):
        raise RuntimeError("Google 503")

    w._list_changes = boom
    try:
        w.check(T0 + timedelta(minutes=1), NOOP)
    except RuntimeError:
        pass
    w._list_changes = changes
    w.check(T0 + timedelta(minutes=2), NOOP)
    assert changes.asked == [T0 - OVERLAP]


def test_a_change_whose_resync_failed_is_reported_again():
    # A failed PATCH to Attendee must not swallow the edit: the next minute has to try again.
    changes = Changes()
    w = CalendarWatch(changes)
    w.check(T0, NOOP)
    changes.items = [{"id": "e1", "updated": "2026-12-20T10:00:30Z"}]

    def attendee_down():
        raise RuntimeError("Attendee 502")

    try:
        w.check(T0 + timedelta(minutes=1), attendee_down)
    except RuntimeError:
        pass
    called = []
    assert w.check(T0 + timedelta(minutes=2), lambda: called.append(1)) is True and called == [1]


def test_resync_request_is_an_empty_patch_of_the_calendar():
    # Attendee enqueues a sync on any PATCH of a calendar; a body with fields would overwrite them.
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"id": "cal_1"})

    client = AttendeeClient("http://attendee", "k")
    client._http = httpx.Client(base_url="http://attendee/api/v1", transport=httpx.MockTransport(handler))
    client.request_calendar_sync("cal_1")
    assert seen[0][0] == "PATCH" and seen[0][1] == "/api/v1/calendars/cal_1" and json.loads(seen[0][2]) == {}


class FakeAttendee:
    def __init__(self, events=()):
        self.syncs = 0
        self.resyncs = []
        self.events = list(events)
        self.created = []
        self.lock_held_on_create = []
        self.lock = None

    def calendar_events(self, calendar_id, updated_after=None):
        self.syncs += 1
        return list(self.events)

    def active_bots(self):
        return []

    def create_bot(self, req):
        self.lock_held_on_create.append(self.lock.locked() if self.lock else None)
        self.created.append(req)
        return {"id": f"bot_{len(self.created)}"}

    def request_calendar_sync(self, calendar_id):
        self.resyncs.append(calendar_id)


def make_worker(tmp_path, **env):
    os.environ.update({"DB_PATH": str(tmp_path / "w.sqlite3"), "WORK_DIR": str(tmp_path), "ATTENDEE_CALENDAR_ID": "cal_1", "GMAIL_INVITE_WATCH": "false", **env})
    w = app_mod.Worker(Settings.from_env())
    w.attendee = FakeAttendee()
    w._google = object()  # never refresh a real token in tests
    return w


def test_a_calendar_sync_does_not_wait_behind_a_recording(tmp_path, monkeypatch):
    # On 2026-12-14 a webhook-triggered sync sat two minutes behind a YouTube upload while a meeting was starting.
    release = threading.Event()
    started = threading.Event()

    class SlowPipeline:
        def __init__(self, *a):
            pass

        def run(self, bot_id):
            started.set()
            release.wait(5)

    monkeypatch.setattr(app_mod, "RecordingPipeline", SlowPipeline)
    w = make_worker(tmp_path)
    w._thread.start()
    w._sync_thread.start()
    w.enqueue("recording", "bot_1")
    assert started.wait(2)
    before = w.attendee.syncs
    w.enqueue("sync")
    try:
        assert wait_for(lambda: w.attendee.syncs > before)
    finally:
        release.set()


def test_a_calendar_change_makes_attendee_resync_within_one_watch_interval(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "WATCH_INTERVAL_SECONDS", 0.01)
    w = make_worker(tmp_path)

    class Changed:
        def check(self, now, on_change):
            on_change()
            return True

    w.calendar_watch = Changed()
    w._watch_thread.start()
    assert wait_for(lambda: w.attendee.resyncs)
    assert w.attendee.resyncs[0] == "cal_1"


def test_the_gmail_watcher_is_off_unless_switched_on(tmp_path):
    assert make_worker(tmp_path).gmail_invites is None
    assert make_worker(tmp_path, GMAIL_INVITE_WATCH="true").gmail_invites is not None


def test_the_watch_keeps_going_after_a_google_error(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "WATCH_INTERVAL_SECONDS", 0.01)
    w = make_worker(tmp_path)
    calls = []

    class Flaky:
        def check(self, now, on_change):
            calls.append(now)
            if len(calls) == 1:
                raise RuntimeError("token expired")
            on_change()
            return True

    w.calendar_watch = Flaky()
    w._watch_thread.start()
    assert wait_for(lambda: len(w.attendee.resyncs) >= 1)


def test_calendar_sync_holds_the_bot_lock_while_it_creates_a_bot(tmp_path):
    # The Gmail watcher and Record now check for a live bot under the same lock; a sync creating outside it could put two recorders in one call.
    now = datetime.now(timezone.utc)
    running = {"id": "evt_1", "name": "Standup", "meeting_url": "https://meet.google.com/abc-defg-hij", "start_time": (now - timedelta(minutes=5)).isoformat(), "end_time": (now + timedelta(minutes=55)).isoformat(), "is_deleted": False, "attendees": [{"email": "alex.member@hiredue.com"}, {"email": "recorder@hiredue.com"}], "bots": [], "raw": {}}
    w = make_worker(tmp_path)
    w.attendee = FakeAttendee(events=[running])
    w.attendee.lock = w.bot_lock
    w.sync()
    assert w.attendee.lock_held_on_create == [True]


def test_sync_reads_the_sent_home_events_only_under_the_timer_lock(tmp_path):
    # Leave timers add to this set from their own threads; iterating it unguarded can raise "set changed size during iteration".
    w = make_worker(tmp_path)

    class Guarded:
        def __iter__(self):
            assert w._timer_lock.locked(), "read without the timer lock"
            return iter(["evt_gone"])

    w._left_events = Guarded()
    w.sync()


def test_record_now_creates_its_bot_under_the_bot_lock(tmp_path):
    from fastapi.testclient import TestClient

    from recorder_glue.jobs import JobStore

    os.environ.update({"DB_PATH": str(tmp_path / "r.sqlite3"), "WORK_DIR": str(tmp_path)})
    attendee = FakeAttendee()

    class StubWorker:
        def __init__(self):
            self.jobs = JobStore(str(tmp_path / "r.sqlite3"))
            self.attendee = attendee
            self.bot_lock = threading.Lock()

    app_mod.app.state.settings = Settings.from_env()
    app_mod.app.state.worker = StubWorker()
    attendee.lock = app_mod.app.state.worker.bot_lock
    r = TestClient(app_mod.app).post("/record-now", data={"meeting_url": "https://meet.google.com/abc-defg-hij"}, headers=as_user("alex.member@hiredue.com"), follow_redirects=False)
    assert "err=" not in r.headers.get("location", ""), r.headers.get("location")
    assert attendee.lock_held_on_create == [True]


def test_the_gmail_watcher_reads_switched_off_meetings_from_the_calendar(tmp_path):
    now = datetime.now(timezone.utc)
    tagged = {"id": "evt_1", "platform_uuid": "g1", "name": "1:1 [no-rec]", "meeting_url": "https://meet.google.com/abc-defg-hij", "start_time": (now - timedelta(minutes=5)).isoformat(), "end_time": (now + timedelta(minutes=25)).isoformat()}
    w = make_worker(tmp_path, GMAIL_INVITE_WATCH="true")
    w.attendee = FakeAttendee(events=[tagged])
    assert w._switched_off_codes(now) == {"abc-defg-hij"}

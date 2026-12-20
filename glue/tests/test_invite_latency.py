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

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def wait_for(cond, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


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
    assert CalendarWatch(changes).changed(T0) is False and changes.asked == []


def test_an_edit_since_the_last_look_counts_once():
    changes = Changes()
    w = CalendarWatch(changes)
    w.changed(T0)
    assert w.changed(T0 + timedelta(minutes=1)) is False
    changes.items = [{"id": "e1", "updated": "2026-12-20T10:01:30Z"}]
    assert w.changed(T0 + timedelta(minutes=2)) is True
    assert w.changed(T0 + timedelta(minutes=3)) is False  # the overlap returns it again, but it was already reported
    changes.items = [{"id": "e1", "updated": "2026-12-20T10:03:10Z"}]
    assert w.changed(T0 + timedelta(minutes=4)) is True  # a second edit of the same event is new


def test_each_look_reaches_back_past_the_previous_one():
    changes = Changes()
    w = CalendarWatch(changes)
    w.changed(T0)
    w.changed(T0 + timedelta(minutes=1))
    assert changes.asked == [T0 - OVERLAP]


def test_a_failed_look_is_covered_by_the_next():
    changes = Changes()
    w = CalendarWatch(changes)
    w.changed(T0)

    def boom(since):
        raise RuntimeError("Google 503")

    w._list_changes = boom
    try:
        w.changed(T0 + timedelta(minutes=1))
    except RuntimeError:
        pass
    w._list_changes = changes
    w.changed(T0 + timedelta(minutes=2))
    assert changes.asked == [T0 - OVERLAP]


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
    def __init__(self):
        self.syncs = 0
        self.resyncs = []

    def calendar_events(self, calendar_id, updated_after=None):
        self.syncs += 1
        return []

    def active_bots(self):
        return []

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
        def changed(self, now):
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
        def changed(self, now):
            calls.append(now)
            if len(calls) == 1:
                raise RuntimeError("token expired")
            return True

    w.calendar_watch = Flaky()
    w._watch_thread.start()
    assert wait_for(lambda: len(w.attendee.resyncs) >= 1)

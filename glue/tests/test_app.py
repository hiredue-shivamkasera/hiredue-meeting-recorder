import base64
import os

from fastapi.testclient import TestClient

from recorder_glue import app as app_mod
from recorder_glue import signature

SECRET = base64.b64encode(b"s" * 32).decode()


class StubWorker:
    def __init__(self, db_path):
        from recorder_glue.jobs import JobStore

        self.jobs = JobStore(db_path)
        self.queued = []

    def enqueue(self, kind, ref=""):
        self.queued.append((kind, ref))

    def on_participant_event(self, bot_id, event_type):
        self.queued.append(("participant", f"{bot_id}:{event_type}"))
        return "leave scheduled in 300s"


def make_client(tmp_path):
    os.environ.update({"ATTENDEE_WEBHOOK_SECRET": SECRET, "DB_PATH": str(tmp_path / "j.sqlite3"), "WORK_DIR": str(tmp_path)})
    app = app_mod.app
    from recorder_glue.config import Settings

    app.state.settings = Settings.from_env()
    app.state.worker = StubWorker(str(tmp_path / "j.sqlite3"))
    return TestClient(app), app.state.worker


def post(client, payload, sig=None):
    headers = {"X-Webhook-Signature": sig if sig is not None else signature.sign(SECRET, payload)}
    return client.post("/attendee/webhook", json=payload, headers=headers)


def test_recording_ready_is_queued(tmp_path):
    client, worker = make_client(tmp_path)
    payload = {"idempotency_key": "i1", "bot_id": "bot_1", "trigger": "bot.state_change", "data": {"new_state": "ended", "old_state": "post_processing", "event_type": "post_processing_completed"}}
    r = post(client, payload)
    assert r.status_code == 200 and worker.queued == [("recording", "bot_1")]
    assert post(client, payload).json()["status"] == "duplicate"


def test_calendar_update_queues_sync(tmp_path):
    client, worker = make_client(tmp_path)
    r = post(client, {"idempotency_key": "i2", "calendar_id": "c", "trigger": "calendar.events_update", "data": {}})
    assert r.status_code == 200 and worker.queued == [("sync", "")]


def test_bad_signature_rejected(tmp_path):
    client, worker = make_client(tmp_path)
    r = post(client, {"idempotency_key": "i3", "bot_id": "b", "trigger": "bot.state_change", "data": {}}, sig="nope")
    assert r.status_code == 400 and worker.queued == []


def test_other_state_changes_ignored(tmp_path):
    client, worker = make_client(tmp_path)
    r = post(client, {"idempotency_key": "i4", "bot_id": "b", "trigger": "bot.state_change", "data": {"new_state": "joined_recording", "event_type": "bot_recording_started"}})
    assert r.json()["status"] == "ignored" and worker.queued == []


def test_participant_leave_is_routed_to_the_worker(tmp_path):
    client, worker = make_client(tmp_path)
    payload = {"idempotency_key": "i9", "bot_id": "bot_1", "trigger": "participant_events.join_leave", "data": {"event_type": "leave", "participant_uuid": "u1", "participant_name": "A"}}
    r = post(client, payload)
    assert r.status_code == 200 and r.json()["status"] == "leave scheduled in 300s"
    assert worker.queued == [("participant", "bot_1:leave")]


def test_worker_leaves_only_when_nobody_is_left(tmp_path):
    import time

    from recorder_glue.app import Worker
    from recorder_glue.config import Settings

    os.environ.update({"DB_PATH": str(tmp_path / "w.sqlite3"), "WORK_DIR": str(tmp_path), "ALONE_GRACE_SECONDS": "0", "BOT_NAME": "HireDue Recorder"})
    w = Worker(Settings.from_env())

    class FakeAttendee:
        def __init__(self):
            self.present = 0
            self.left = []

        def humans_present(self, bot_id, bot_name):
            return self.present

        def get_bot(self, bot_id):
            return {"state": "joined_recording"}

        def leave(self, bot_id):
            self.left.append(bot_id)
            return True

    w.attendee = FakeAttendee()
    w.attendee.present = 1
    assert w.on_participant_event("bot_1", "leave") == "others still present"
    w.attendee.present = 0
    assert w.on_participant_event("bot_1", "leave").startswith("leave scheduled")
    time.sleep(0.2)
    assert w.attendee.left == ["bot_1"]
    assert w.on_participant_event("bot_1", "join") == "join noted"


def test_dashboard_renders_for_the_signed_in_person(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    client, worker = make_client(tmp_path)
    soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    class FakeAttendee:
        def calendar_events(self, cal):
            yield {"id": "evt_1", "platform_uuid": "g1", "name": "Standup", "start_time": soon, "end_time": soon, "meeting_url": "https://meet.google.com/a", "attendees": [{"email": "recorder@hiredue.com"}], "bots": [{"state": "scheduled"}], "raw": {"organizer": {"email": "a@hiredue.com"}, "attendees": [{"email": "recorder@hiredue.com"}], "htmlLink": "https://cal/1"}}

        def active_bots(self):
            return [{"id": "bot_9", "state": "joined_recording", "metadata": {"title": "Live one"}, "meeting_url": "https://meet.google.com/z"}]

    worker.attendee = FakeAttendee()
    worker.jobs.seed("bot_1", meta={"title": "Old sync", "date": "2026-10-10"}, event={"people": [{"email": "a@hiredue.com", "name": "A"}]}, video_id="v1", video_confirmed="succeeded", doc={"link": "https://docs/d1"})
    worker.jobs.mark("bot_1", "done")
    monkeypatch.setattr(app_mod, "_health", lambda request: {"ready": True, "verdict": "READY", "warnings": [], "checked_at": "now", "checks": {}})
    r = client.get("/", headers={"Cf-Access-Authenticated-User-Email": "a@hiredue.com"})
    assert r.status_code == 200
    page = r.text
    assert "Standup" in page and "Will record" in page and "Live one" in page and "Ready</div>" in page
    assert "Old sync" in page and "https://docs/d1" in page  # the last-recording card; the recordings list itself lives on /meetings
    meetings = client.get("/meetings", headers={"Cf-Access-Authenticated-User-Email": "a@hiredue.com"}).text
    assert "Old sync" in meetings and "https://docs/d1" in meetings and "https://youtu.be/v1" in meetings
    other = client.get("/", headers={"Cf-Access-Authenticated-User-Email": "stranger@hiredue.com"}).text
    assert "Old sync" not in other and "Standup" not in other
    assert client.get("/").status_code == 401

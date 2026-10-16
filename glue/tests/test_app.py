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

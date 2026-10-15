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

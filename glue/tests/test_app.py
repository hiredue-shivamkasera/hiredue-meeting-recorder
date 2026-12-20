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

    def request_action(self, bot_id, action, by):
        from recorder_glue.pipeline import request_action

        entry, queued = request_action(self.jobs, bot_id, action, by)
        if queued:
            self.queued.append(("action", f"{bot_id}:{action}"))
        return entry

    def on_participant_event(self, bot_id, event_type):
        self.queued.append(("participant", f"{bot_id}:{event_type}"))
        return "leave scheduled in 300s"


def make_client(tmp_path):
    os.environ.update({"ATTENDEE_WEBHOOK_SECRET": SECRET, "DB_PATH": str(tmp_path / "j.sqlite3"), "WORK_DIR": str(tmp_path), "AZURE_STORAGE_ACCOUNT_NAME": "stmeetrec", "AZURE_STORAGE_ACCOUNT_KEY": "a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2U=", "ADMIN_EMAILS": "shivam.kasera@hiredue.com"})
    app = app_mod.app
    from recorder_glue.config import Settings

    app.state.settings = Settings.from_env()
    app.state.worker = StubWorker(str(tmp_path / "j.sqlite3"))
    from recorder_glue.folders import FolderStore

    app.state.folders = FolderStore(str(tmp_path / "j.sqlite3"))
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


def as_user(email):
    return {"Cf-Access-Authenticated-User-Email": email}


class RecordingAttendee:
    def __init__(self):
        self.calls = 0

    def recording(self, bot_id):
        self.calls += 1
        return {"url": f"https://stmeetrec.blob.core.windows.net/recordings/{bot_id}-rec_9.mp4?sig=x"}


def seeded(tmp_path):
    client, worker = make_client(tmp_path)
    worker.attendee = RecordingAttendee()
    worker.jobs.seed("bot_1", meta={"title": "Weekly sync", "date": "2026-12-18", "month": "2026-12", "start_time": "2026-12-18T04:30:00Z", "meeting_url": "https://meet.google.com/a"}, event={"people": [{"email": "a@hiredue.com", "name": "A"}, {"email": "guest@example.com", "name": "G"}]}, attended=["A"], notes_md="## Summary\n- hi", transcript_lines=["[00:00:01] A: hi"], blob_name="bot_1-rec_1.mp4", duration_s=1800, series_id="s1")
    worker.jobs.mark("bot_1", "done")
    return client, worker


RECORDING_ROUTES = [("get", "/r/bot_1/stream"), ("get", "/r/bot_1/download"), ("get", "/data/recordings/bot_1"), ("post", "/r/bot_1/actions/youtube"), ("post", "/data/recordings/bot_1/access"), ("delete", "/data/recordings/bot_1/access?email=a@hiredue.com"), ("post", "/data/recordings/bot_1/folder"), ("post", "/recordings/bot_1/email"), ("post", "/recordings/bot_1/retry")]


def test_every_recording_route_answers_404_to_someone_without_access(tmp_path):
    # 404, not 403: a stranger must not learn that a recording with this id exists.
    client, worker = seeded(tmp_path)
    for method, path in RECORDING_ROUTES:
        r = getattr(client, method)(path, headers=as_user("stranger@hiredue.com"), follow_redirects=False)
        assert r.status_code == 404, (method, path, r.status_code)
        r = getattr(client, method)(path.replace("bot_1", "bot_nope"), headers=as_user("shivam.kasera@hiredue.com"), follow_redirects=False)
        assert r.status_code == 404, (method, path, r.status_code)
    assert worker.queued == []


def test_stream_and_download_redirect_to_signed_blob_links(tmp_path):
    client, worker = seeded(tmp_path)
    r = client.get("/r/bot_1/stream", headers=as_user("a@hiredue.com"), follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("https://stmeetrec.blob.core.windows.net/recordings/bot_1-rec_1.mp4?") and "rscd" not in r.headers["location"]
    r = client.get("/r/bot_1/download", headers=as_user("shivam.kasera@hiredue.com"), follow_redirects=False)
    assert r.status_code == 302 and "2026-12-18%20Weekly%20sync.mp4" in r.headers["location"]


def test_old_recording_learns_its_blob_name_from_attendee_once(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.seed("bot_old", meta={"title": "Old", "date": "2026-10-01"}, event={"people": [{"email": "a@hiredue.com"}]}, attended=["A"])
    for _ in range(2):
        r = client.get("/r/bot_old/stream", headers=as_user("a@hiredue.com"), follow_redirects=False)
        assert r.status_code == 302 and "/recordings/bot_old-rec_9.mp4?" in r.headers["location"]
    assert worker.attendee.calls == 1 and worker.jobs.state("bot_old")["blob_name"] == "bot_old-rec_9.mp4"


def test_recording_json_has_what_the_watch_page_needs(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.seed("bot_2", meta={"title": "Weekly sync", "date": "2026-12-11"}, event={"people": [{"email": "a@hiredue.com"}]}, attended=["A"], series_id="s1")
    worker.jobs.seed("bot_3", meta={"title": "Weekly sync", "date": "2026-12-04"}, event={"people": [{"email": "c@hiredue.com"}]}, attended=["C"], series_id="s1")
    d = client.get("/data/recordings/bot_1", headers=as_user("a@hiredue.com")).json()
    assert d["meta"]["title"] == "Weekly sync" and d["notes_md"].startswith("## Summary") and d["transcript_lines"] == ["[00:00:01] A: hi"]
    assert d["links"]["stream"] == "/r/bot_1/stream" and d["links"]["download"] == "/r/bot_1/download" and d["links"]["youtube"] == "" and d["links"]["doc"] == ""
    assert d["duration_s"] == 1800 and d["access"]["can_manage"] and d["folder"] is None
    assert [r["bot_id"] for r in d["series"]] == ["bot_2"]  # bot_3 is in the series but a@ cannot see it
    assert {v["email"] for v in d["access"]["viewers"]} == {"shivam.kasera@hiredue.com", "a@hiredue.com"}


def test_actions_need_manage_rights_and_queue_once(tmp_path):
    client, worker = seeded(tmp_path)
    assert client.post("/data/recordings/bot_1/access", json={"email": "c@hiredue.com"}, headers=as_user("a@hiredue.com")).status_code == 200
    assert client.post("/r/bot_1/actions/youtube", headers=as_user("c@hiredue.com")).status_code == 403  # added viewers watch; they do not publish
    r = client.post("/r/bot_1/actions/youtube", headers=as_user("a@hiredue.com"))
    assert r.status_code == 200 and r.json()["status"] == "queued"
    client.post("/r/bot_1/actions/youtube", headers=as_user("a@hiredue.com"))
    assert worker.queued == [("action", "bot_1:youtube")]
    assert client.post("/r/bot_1/actions/launch", headers=as_user("a@hiredue.com")).status_code == 404


def test_access_panel_add_and_remove(tmp_path):
    client, worker = seeded(tmp_path)
    assert client.get("/data/recordings/bot_1", headers=as_user("c@hiredue.com")).status_code == 404
    client.post("/data/recordings/bot_1/access", json={"email": "c@hiredue.com"}, headers=as_user("a@hiredue.com"))
    assert client.get("/data/recordings/bot_1", headers=as_user("c@hiredue.com")).status_code == 200
    assert client.delete("/data/recordings/bot_1/access?email=a@hiredue.com", headers=as_user("shivam.kasera@hiredue.com")).status_code == 400
    assert client.delete("/data/recordings/bot_1/access?email=c@hiredue.com", headers=as_user("shivam.kasera@hiredue.com")).status_code == 200
    assert client.get("/data/recordings/bot_1", headers=as_user("c@hiredue.com")).status_code == 404


def test_folder_routes(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    sales = client.post("/data/folders", json={"name": "Sales"}, headers=me).json()
    sub = client.post("/data/folders", json={"name": "Acme", "parent_id": sales["id"]}, headers=me).json()
    assert client.patch(f"/data/folders/{sales['id']}", json={"parent_id": sub["id"]}, headers=me).status_code == 400
    assert client.patch(f"/data/folders/{sub['id']}", json={"name": "Acme Corp"}, headers=me).status_code == 200
    assert client.post("/data/recordings/bot_1/folder", json={"folder_id": sub["id"]}, headers=me).status_code == 200
    assert [r["bot_id"] for r in client.get(f"/data/folders/{sub['id']}/recordings", headers=me).json()] == ["bot_1"]
    assert client.get(f"/data/folders/{sub['id']}/recordings", headers=as_user("c@hiredue.com")).json() == []
    tree = client.get("/data/folders", headers=me).json()["tree"]
    assert tree[0]["name"] == "Sales" and tree[0]["children"][0]["name"] == "Acme Corp" and tree[0]["children"][0]["count"] == 1
    assert client.delete(f"/data/folders/{sub['id']}", headers=me).status_code == 400
    assert client.get("/data/recordings/bot_1", headers=me).json()["folder"]["name"] == "Acme Corp"
    assert client.delete("/data/folders/999", headers=me).status_code == 404


def test_operator_routes_need_identity_and_jobs_and_reprocess_need_a_founder(tmp_path):
    # /jobs lists every recording with its Drive link; it must not be open to the whole company, let alone to anyone reaching the port.
    client, worker = seeded(tmp_path)
    for method, path in (("get", "/jobs"), ("post", "/reprocess/bot_1"), ("post", "/sync")):
        assert getattr(client, method)(path).status_code == 401
    assert client.get("/jobs", headers=as_user("a@hiredue.com")).status_code == 403
    assert client.post("/reprocess/bot_1", headers=as_user("a@hiredue.com")).status_code == 403
    assert client.get("/jobs", headers=as_user("shivam.kasera@hiredue.com")).status_code == 200
    assert client.post("/reprocess/bot_1", headers=as_user("shivam.kasera@hiredue.com")).status_code == 200
    assert client.post("/sync", headers=as_user("a@hiredue.com")).status_code == 200


def test_cross_site_posts_are_refused(tmp_path):
    # Cloudflare Access cookies ride along on a cross-site form post, so without this any page could queue uploads or add viewers as the signed-in person.
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    assert client.post("/r/bot_1/actions/youtube", headers={**me, "Origin": "https://evil.example"}).status_code == 403
    assert client.post("/data/folders", json={"name": "x"}, headers={**me, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/record-now", headers={**me, "Origin": "https://evil.example"}, follow_redirects=False).status_code == 403
    assert worker.queued == []
    assert client.post("/data/folders", json={"name": "x"}, headers={**me, "Origin": "https://meetings.hiredue.com"}).status_code == 201
    assert client.post("/data/folders", json={"name": "y"}, headers={**me, "Sec-Fetch-Site": "same-origin"}).status_code == 201


def test_webhook_is_not_subject_to_the_origin_check(tmp_path):
    client, worker = make_client(tmp_path)
    payload = {"idempotency_key": "o1", "calendar_id": "c", "trigger": "calendar.events_update", "data": {}}
    r = client.post("/attendee/webhook", json=payload, headers={"X-Webhook-Signature": signature.sign(SECRET, payload), "Origin": "https://attendee.example"})
    assert r.status_code == 200


def test_signed_redirects_are_not_cached(tmp_path):
    client, worker = seeded(tmp_path)
    for path in ("/r/bot_1/stream", "/r/bot_1/download"):
        assert client.get(path, headers=as_user("a@hiredue.com"), follow_redirects=False).headers["cache-control"] == "no-store"


def test_blob_name_not_cached_when_attendee_url_is_elsewhere(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.seed("bot_old", meta={"title": "Old", "date": "2026-10-01"}, event={"people": [{"email": "a@hiredue.com"}]}, attended=["A"])
    worker.attendee.recording = lambda bot_id: {"url": "https://x.blob.core.windows.net/other/a.mp4?sig=1"}
    assert client.get("/r/bot_old/stream", headers=as_user("a@hiredue.com"), follow_redirects=False).status_code == 404
    assert "blob_name" not in worker.jobs.state("bot_old")
    worker.attendee.recording = lambda bot_id: {"url": None}
    client.get("/r/bot_old/stream", headers=as_user("a@hiredue.com"), follow_redirects=False)
    assert worker.jobs.state("bot_old")["blob_name"] is None


def test_panel_viewers_can_email_notes_only_inside_hiredue(tmp_path):
    # Someone added just to watch must not be able to send the notes to an outside address; founders and invitees still can.
    client, worker = seeded(tmp_path)
    sent = []

    class G:
        def send_rich_email(self, sender, name, to, subject, html, text, images):
            sent.append(to)

    worker.google = G()
    client.post("/data/recordings/bot_1/access", json={"email": "c@hiredue.com"}, headers=as_user("a@hiredue.com"))
    r = client.post("/recordings/bot_1/email", data={"to": "leak@gmail.com"}, headers=as_user("c@hiredue.com"), follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"] and sent == []
    client.post("/recordings/bot_1/email", data={"to": "d@hiredue.com"}, headers=as_user("c@hiredue.com"), follow_redirects=False)
    assert sent == [["c@hiredue.com", "a@hiredue.com", "guest@example.com", "d@hiredue.com"]]
    client.post("/recordings/bot_1/email", data={"to": "partner@vc.example"}, headers=as_user("a@hiredue.com"), follow_redirects=False)
    assert sent[-1][-1] == "partner@vc.example"

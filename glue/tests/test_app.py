import base64
import os

from fastapi.testclient import TestClient

from recorder_glue import app as app_mod
from recorder_glue import signature

SECRET = base64.b64encode(b"s" * 32).decode()
SESSION_SECRET = "test-session-secret"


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
    os.environ.update({"ATTENDEE_WEBHOOK_SECRET": SECRET, "DB_PATH": str(tmp_path / "j.sqlite3"), "WORK_DIR": str(tmp_path), "AZURE_STORAGE_ACCOUNT_NAME": "stmeetrec", "AZURE_STORAGE_ACCOUNT_KEY": "a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2U=", "ADMIN_EMAILS": "shivam.kasera@hiredue.com", "SESSION_SECRET": SESSION_SECRET})
    app = app_mod.app
    from recorder_glue.config import Settings

    app.state.settings = Settings.from_env()
    app.state.worker = StubWorker(str(tmp_path / "j.sqlite3"))
    from recorder_glue.folders import FolderStore

    app.state.folders = FolderStore(str(tmp_path / "j.sqlite3"))
    app.state.verifier = None
    app.state.groups = None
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


def test_home_is_meetings_and_shows_upcoming_and_recorded(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    client, worker = make_client(tmp_path)
    soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    class FakeAttendee:
        def calendar_events(self, cal):
            yield {"id": "evt_1", "platform_uuid": "g1", "name": "Standup", "start_time": soon, "end_time": soon, "meeting_url": "https://meet.google.com/a", "attendees": [{"email": "recorder@hiredue.com"}], "bots": [{"state": "scheduled"}], "raw": {"organizer": {"email": "a@hiredue.com"}, "attendees": [{"email": "recorder@hiredue.com"}], "htmlLink": "https://cal/1"}}

        def active_bots(self):
            return []

    worker.attendee = FakeAttendee()
    worker.jobs.seed("bot_1", meta={"title": "Old sync", "date": "2026-10-10"}, event={"people": [{"email": "a@hiredue.com", "name": "A"}]}, video_id="v1", video_confirmed="succeeded", doc={"link": "https://docs/d1"})
    worker.jobs.mark("bot_1", "done")
    me = as_user("a@hiredue.com")
    r = client.get("/", headers=me, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://meetings.hiredue.com/meetings"
    meetings = client.get("/meetings", headers=me).text
    assert "Standup" in meetings and "Will record" in meetings and 'name="back" value="/meetings?tab=upcoming"' in meetings
    assert "Old sync" in meetings and "https://docs/d1" in meetings and "https://youtu.be/v1" in meetings and "Uploaded to YouTube" in meetings
    assert 'href="#send-recorder"' in meetings and 'action="https://meetings.hiredue.com/record-now"' in meetings
    other = client.get("/meetings", headers=as_user("stranger@hiredue.com")).text
    assert "Old sync" not in other and "Standup" not in other
    assert client.get("/").status_code == 401


def as_user(email, groups=()):
    """Request headers for a signed-in person: the session cookie the sign-in page would have set after the admin panel's token was checked."""
    import time

    from recorder_glue import signin

    person = signin.Person(email=email.lower(), groups=frozenset(groups), issued_at=int(time.time()))
    return {"Cookie": f"{signin.COOKIE}={signin.session_value(SESSION_SECRET, person)}"}


def get_followed(client, path, headers):
    """GET that follows redirects by hand: httpx drops a hand-set Cookie header on a redirect, and as_user's session lives in one."""
    from urllib.parse import urlsplit

    r = client.get(path, headers=headers, follow_redirects=False)
    while r.status_code in (301, 302, 303, 307, 308):
        u = urlsplit(r.headers["location"])
        r = client.get(u.path + (f"?{u.query}" if u.query else ""), headers=headers, follow_redirects=False)
    return r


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


HTML = {"Accept": "text/html"}


def test_watch_page_shows_player_actions_notes_and_transcript_to_a_viewer(tmp_path):
    client, worker = seeded(tmp_path)
    page = client.get("/r/bot_1", headers=as_user("a@hiredue.com"))
    assert page.status_code == 200
    html = page.text
    assert 'src="https://meetings.hiredue.com/r/bot_1/stream"' in html and 'preload="metadata"' in html
    assert "Upload to YouTube" in html and "Create Google Doc" in html and "Upload to Google Drive for sharing" in html and "Email notes" in html
    assert "Share outside HireDue" not in html and "Open on YouTube" not in html
    assert "<h2>Summary</h2>" in html and 'data-seek="1"' in html and "Copy transcript" in html and "Copy notes" in html
    assert 'id="access"' in html and "From the invite" in html and "Add by email" in html


def test_watch_page_is_404_for_a_stranger_and_read_only_for_an_added_viewer(tmp_path):
    # 404 like every other recording route, so the page does not confirm the id exists.
    client, worker = seeded(tmp_path)
    assert client.get("/r/bot_1", headers=as_user("stranger@hiredue.com")).status_code == 404
    client.post("/data/recordings/bot_1/access", json={"email": "c@hiredue.com"}, headers=as_user("a@hiredue.com"))
    html = client.get("/r/bot_1", headers=as_user("c@hiredue.com")).text
    assert "Weekly sync" in html and "Upload to YouTube" not in html and "Add by email" not in html and "/r/bot_1/download" in html


def test_watch_page_shows_running_and_failed_actions(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.set_action("bot_1", "youtube", status="running", error=None, by="a@hiredue.com", at="now")
    worker.jobs.set_action("bot_1", "doc", status="failed", error="HttpError 403: template not shared", by="a@hiredue.com", at="now")
    html = client.get("/r/bot_1", headers=as_user("a@hiredue.com")).text
    assert "Uploading to YouTube" in html and 'data-busy="1"' in html
    assert "Google Doc failed." in html and "template not shared" in html and "Retry creating the Doc" in html


def test_watch_page_without_a_video_file_says_so(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.save_state("bot_1", blob_name=None)
    html = client.get("/r/bot_1", headers=as_user("a@hiredue.com")).text
    assert "Video not available — transcript only" in html and "<video" not in html and "Copy notes" in html and "/r/bot_1/download" not in html


def test_library_lists_only_what_the_viewer_can_open_and_filters_by_folder(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.seed("bot_9", meta={"title": "Board prep", "date": "2026-12-01"}, event={"people": [{"email": "z@hiredue.com"}]}, attended=["Z"])
    me = as_user("a@hiredue.com")
    html = get_followed(client, "/recordings", me).text
    assert 'href="https://meetings.hiredue.com/r/bot_1"' in html and "Board prep" not in html and "30 min" in html
    folder = client.post("/data/folders", json={"name": "Sales"}, headers=me).json()
    client.post("/data/recordings/bot_1/folder", json={"folder_id": folder["id"]}, headers=me)
    assert "Weekly sync" in get_followed(client, f"/recordings?folder={folder['id']}", me).text
    assert "Weekly sync" not in get_followed(client, "/recordings?folder=unfiled", me).text
    assert "Weekly sync" not in get_followed(client, "/recordings?q=board", me).text
    assert get_followed(client, "/recordings?folder=999", me).status_code == 404
    assert "Weekly sync" not in get_followed(client, "/recordings", as_user("stranger@hiredue.com")).text


def test_calendar_week_shows_recorded_calls_as_links_to_the_watch_page(tmp_path):
    client, worker = seeded(tmp_path)
    html = client.get("/calendar?d=2026-12-18", headers=as_user("a@hiredue.com")).text
    assert "14 Dec – 20 Dec 2026" in html and 'href="https://meetings.hiredue.com/r/bot_1"' in html and "Weekly sync" in html
    assert "Weekly sync" in client.get("/calendar?view=month&d=2026-12-01", headers=as_user("a@hiredue.com")).text
    assert "Weekly sync" not in client.get("/calendar?d=2026-12-18", headers=as_user("stranger@hiredue.com")).text


def test_plain_html_forms_get_redirects_with_a_message(tmp_path):
    # Every folder and access control is a plain form, so the site works with JavaScript off.
    client, worker = seeded(tmp_path)
    me = {**as_user("a@hiredue.com"), **HTML}
    r = client.post("/data/folders", data={"name": "Hiring"}, headers=me, follow_redirects=False)
    assert r.status_code == 303 and "/directories/" in r.headers["location"]
    fid = r.headers["location"].split("/directories/")[1].split("?")[0]
    r = client.post(f"/data/folders/{fid}", data={"name": "Hiring 2027", "back": f"/directories/{fid}"}, headers=me, follow_redirects=False)
    assert r.status_code == 303 and "ok=" in r.headers["location"]
    r = client.post("/data/recordings/bot_1/folder", data={"folder_id": fid, "back": "//evil.example/x"}, headers=me, follow_redirects=False)
    assert r.headers["location"].startswith("https://meetings.hiredue.com/r/bot_1?ok=")  # an off-site back value falls back to the recording
    r = client.post(f"/data/folders/{fid}/delete", data={"back": "/directories"}, headers=me, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"]  # not empty: the recording is filed there
    r = client.post("/data/recordings/bot_1/access", data={"email": "not-an-email", "back": "/r/bot_1#access"}, headers=me, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"] and r.headers["location"].endswith("#access")
    client.post("/data/recordings/bot_1/access", data={"email": "c@hiredue.com"}, headers=me)
    r = client.post("/data/recordings/bot_1/access/remove", data={"email": "c@hiredue.com"}, headers=me, follow_redirects=False)
    assert r.status_code == 303 and client.get("/r/bot_1", headers=as_user("c@hiredue.com")).status_code == 404


def test_upcoming_lists_fold_a_series_into_one_row(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    client, worker = make_client(tmp_path)
    base = datetime.now(timezone.utc) + timedelta(hours=2)

    class FakeAttendee:
        def calendar_events(self, cal):
            for i in range(3):
                t = (base + timedelta(days=i)).isoformat()
                yield {"id": f"evt_{i}", "platform_uuid": f"g{i}", "name": "Daily standup", "start_time": t, "end_time": t, "meeting_url": "https://meet.google.com/a", "attendees": [{"email": "recorder@hiredue.com"}, {"email": "a@hiredue.com"}], "bots": [], "raw": {"recurringEventId": "s1", "organizer": {"email": "a@hiredue.com"}, "attendees": [{"email": "a@hiredue.com"}]}}

        def active_bots(self):
            return []

    worker.attendee = FakeAttendee()
    monkeypatch.setattr(app_mod, "_health", lambda request: {"ready": True, "verdict": "READY", "warnings": [], "checked_at": "now", "checks": {}})
    for path in ("/meetings",):
        html = client.get(path, headers=as_user("a@hiredue.com")).text
        # Desktop table and phone list each print the series once; unfolded it would be six or more.
        assert html.count(">Daily standup<") <= 3 and html.count("+2 more") == 2 and ">Daily</span>" in html.replace("</svg>", ""), path


def test_watch_page_seeks_to_video_time_and_backfills_old_recordings(tmp_path):
    client, worker = seeded(tmp_path)
    client.get("/r/bot_1", headers=as_user("a@hiredue.com"))
    assert ("video_shift", "bot_1") in worker.queued  # an old recording learns its shift in the background
    worker.jobs.save_state("bot_1", video_shift_s=42.0)
    html = client.get("/r/bot_1", headers=as_user("a@hiredue.com")).text
    assert 'data-seek="43"' in html and ">0:43<" in html


def test_pages_carry_a_csp_and_no_inline_script(tmp_path):
    # The CSP only protects if the pages themselves need nothing inline; the JSON data blocks are not executed, so they are allowed.
    import re

    client, worker = seeded(tmp_path)
    for path in ("/r/bot_1", "/recordings", "/calendar"):
        r = get_followed(client, path, as_user("a@hiredue.com"))
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "object-src 'none'" in csp and "base-uri 'self'" in csp and "frame-ancestors https://admin.hiredue.com" in csp
        assert not re.search(r"<script(?![^>]*(src=|application/json))", r.text), path
        assert not re.search(r"\son[a-z]+=\"", r.text), path


def test_job_listing_leaves_out_transcripts_but_keeps_has_notes(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.seed("bot_2", meta={"title": "No notes yet"})
    rows = {r["bot_id"]: r["state"] for r in worker.jobs.listing()}
    assert "transcript_lines" not in rows["bot_1"] and rows["bot_1"]["notes_md"] and rows["bot_1"]["meta"]["title"] == "Weekly sync"
    assert not rows["bot_2"]["notes_md"]


def test_library_orders_by_when_the_meeting_happened(tmp_path):
    # Starting an action rewrites the job row; an old call must not jump to the top because someone uploaded it today.
    client, worker = seeded(tmp_path)
    worker.jobs.seed("bot_new", meta={"title": "Newest call", "date": "2026-12-19", "start_time": "2026-12-19T05:00:00Z"}, event={"people": [{"email": "a@hiredue.com"}]}, attended=["A"])
    worker.jobs.seed("bot_old", meta={"title": "Oldest call", "date": "2026-11-01", "start_time": "2026-11-01T05:00:00Z"}, event={"people": [{"email": "a@hiredue.com"}]}, attended=["A"])
    html = get_followed(client, "/recordings", as_user("a@hiredue.com")).text
    assert html.index("Newest call") < html.index("Weekly sync") < html.index("Oldest call")


def test_calendar_survives_dates_at_the_edge_of_time(tmp_path):
    client, worker = seeded(tmp_path)
    for q in ("d=9999-12-31", "d=9999-12-31&view=month", "d=0001-01-01&view=month", "d=nonsense"):
        assert client.get(f"/calendar?{q}", headers=as_user("a@hiredue.com")).status_code == 200, q


def test_calendar_with_scheduled_meetings_asks_attendee_once_a_minute(tmp_path):
    client, worker = seeded(tmp_path)
    calls = []

    def events(cal, since=None):
        calls.append(1)
        return [{"id": "e1", "name": "Planning", "start_time": "2026-12-16T05:00:00Z", "end_time": "2026-12-16T06:00:00Z", "attendees": [{"email": "recorder@hiredue.com"}, {"email": "a@hiredue.com"}], "raw": {"organizer": {"email": "a@hiredue.com"}}}]

    worker.attendee.calendar_events = events
    for d in ("2026-12-16", "2026-12-23"):
        html = client.get(f"/calendar?all=1&d={d}", headers=as_user("a@hiredue.com")).text
    assert len(calls) == 1 and "Planning" not in html  # the second week does not show the first week's meeting
    assert "Planning" in client.get("/calendar?all=1&d=2026-12-16", headers=as_user("a@hiredue.com")).text


def test_a_refused_form_post_always_lands_on_a_page(tmp_path):
    client, worker = seeded(tmp_path)
    r = client.post("/data/folders/999", data={"name": "x"}, headers={**as_user("a@hiredue.com"), **HTML}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/directories?err=")


def test_folder_dialog_says_when_it_holds_recordings_you_cannot_see(tmp_path):
    # Otherwise the folder looks empty, Delete is offered, and the server refuses it with no visible reason.
    client, worker = seeded(tmp_path)
    folder = client.post("/data/folders", json={"name": "Sales"}, headers=as_user("a@hiredue.com")).json()
    client.post("/data/recordings/bot_1/folder", json={"folder_id": folder["id"]}, headers=as_user("a@hiredue.com"))
    html = get_followed(client, "/recordings", as_user("c@hiredue.com")).text
    assert "It holds recordings you can&#39;t see" in html or "It holds recordings you can't see" in html
    assert "1 recording you can" not in html  # someone without access learns that the folder is not empty, not how much it holds

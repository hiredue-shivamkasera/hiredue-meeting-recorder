import os
import tempfile

import pytest

from recorder_glue.config import Settings
from recorder_glue.jobs import JobStore
from recorder_glue.pipeline import RecordingPipeline, build_doc_html, event_people, human_attendees, notes_sections, plain_bullets


def settings(tmp):
    return Settings(
        attendee_base_url="http://a", attendee_api_key="k", attendee_webhook_secret="", attendee_calendar_id="cal_1",
        recorder_email="recorder@hiredue.com", bot_name="B", no_rec_tag="[no-rec]", transcription_model="m",
        google_client_id="", google_client_secret="", google_refresh_token="", youtube_playlist_id="PL1",
        drive_root_folder_id="root", litellm_base_url="http://l", litellm_api_key="", notes_model="n",
        email_from="recorder@hiredue.com", db_path=os.path.join(tmp, "j.sqlite3"), work_dir=os.path.join(tmp, "work"),
    )


class FakeAttendee:
    def __init__(self):
        self.deleted = []

    def get_bot(self, bot_id):
        return {"id": bot_id, "meeting_url": "https://meet.google.com/x", "metadata": {"title": "Standup", "start_time": "2026-10-20T03:30:00Z", "event_id": "evt_1"}}

    def recording(self, bot_id):
        return {"url": "https://blob/x.mp4"}

    def transcript(self, bot_id):
        return [{"speaker_name": "Shivam", "timestamp_ms": 0, "duration_ms": 1, "transcription": {"transcript": "hello"}}]

    def calendar_events(self, calendar_id, updated_after=None):
        yield {"id": "evt_1", "attendees": [{"email": "recorder@hiredue.com"}], "raw": {"organizer": {"email": "shivam.kasera@hiredue.com"}, "htmlLink": "https://calendar/evt_1", "description": "Weekly sync", "attendees": [{"email": "recorder@hiredue.com", "self": True}, {"email": "guest@example.com", "displayName": "Guest"}, {"email": "no@hiredue.com", "responseStatus": "declined"}]}}

    def delete_data(self, bot_id):
        self.deleted.append(bot_id)

    def participant_names(self, bot_id):
        return ["Shivam Kasera", "Sneha", "B"]  # B is the bot name in these tests


class FakeGoogle:
    def __init__(self, fail_upload_once=False):
        self.uploads = []
        self.playlist = []
        self.docs = []
        self.emails = []
        self.shares = []
        self.checklists = []
        self.tabs = []
        self.fail_upload_once = fail_upload_once

    def video_status(self, video_id):
        return {"upload": "processed", "rejection": "", "failure": "", "processing": "succeeded"}

    def upload_video(self, path, title, description, privacy="private"):
        if self.fail_upload_once:
            self.fail_upload_once = False
            raise RuntimeError("youtube down")
        self.uploads.append((os.path.basename(path), title, privacy))
        return "vid123"

    def share_with_user(self, file_id, email, role):
        self.shares.append((file_id, email, role))
        return True

    def share_with_group(self, file_id, group, role):
        return True

    def make_checklist(self, doc_id, heading="Action Items"):
        self.checklists.append((doc_id, heading))

    def add_transcript_tab(self, doc_id, transcript_lines, first_tab_title="Notes", tab_title="Transcript"):
        self.tabs.append((doc_id, tab_title, list(transcript_lines)))
        return "tab2"

    def add_to_playlist(self, playlist_id, video_id):
        self.playlist.append((playlist_id, video_id))

    def ensure_folder(self, name, parent_id):
        return f"folder:{parent_id}/{name}"

    def create_doc_from_html(self, title, html, folder_id):
        self.docs.append((title, folder_id, html))
        return {"id": "doc1", "link": "https://docs.google.com/document/d/doc1"}

    def share_with_domain(self, file_id, domain, role="reader"):
        pass

    def send_email(self, sender, to, subject, html):
        self.emails.append((sender, to, subject))


def fake_download(url, bot_id):
    fd, path = tempfile.mkstemp(suffix=".mp4")
    os.write(fd, b"mp4")
    os.close(fd)
    return path


def test_pipeline_runs_every_step_once(tmp_path):
    s = settings(str(tmp_path))
    att, g = FakeAttendee(), FakeGoogle()
    p = RecordingPipeline(s, att, g, JobStore(s.db_path), notes=lambda t, d, lines: "## Summary\n- hello\n## Decisions\n- (none)\n## Action items\n- (none)\n## Open questions\n- (none)", download=fake_download)
    st = p.run("bot_1")
    assert st["video_id"] == "vid123" and g.playlist == [("PL1", "vid123")] and g.uploads[0][2] == "unlisted"
    assert g.docs[0][0] == "2026-10-20 Standup" and g.docs[0][1] == "folder:root/2026-10"
    assert "<h1>Standup</h1>" in g.docs[0][2] and "[00:00:00] Shivam: hello" not in g.docs[0][2]
    assert g.tabs == [("doc1", "Transcript", ["[00:00:00] Shivam: hello"])]
    assert "Weekly sync" in g.docs[0][2] and "https://calendar/evt_1" in g.docs[0][2] and "20 Oct 2026, Tue" in g.docs[0][2]
    assert "Shivam Kasera, Sneha</td>" in g.docs[0][2]
    assert g.shares == [("doc1", "shivam.kasera@hiredue.com", "writer"), ("doc1", "guest@example.com", "reader")]
    assert g.checklists == [("doc1", "Action Items")]
    assert g.emails == [("recorder@hiredue.com", ["shivam.kasera@hiredue.com", "guest@example.com"], "Notes: Standup")]
    assert att.deleted == []  # recordings are kept unless DELETE_ATTENDEE_DATA=true
    assert JobStore(s.db_path).get("bot_1")["status"] == "done"


def test_pipeline_resumes_after_failure_without_duplicate_upload(tmp_path):
    s = settings(str(tmp_path))
    att, g = FakeAttendee(), FakeGoogle(fail_upload_once=True)
    jobs = JobStore(s.db_path)
    p = RecordingPipeline(s, att, g, jobs, notes=lambda t, d, l: "## Summary\n- x", download=fake_download)
    with pytest.raises(RuntimeError):
        p.run("bot_2")
    assert jobs.get("bot_2")["status"] == "failed" and "youtube down" in jobs.get("bot_2")["last_error"]
    p.run("bot_2")
    assert len(g.uploads) == 1 and len(g.docs) == 1 and len(g.emails) == 1
    assert jobs.get("bot_2")["status"] == "done" and jobs.get("bot_2")["attempts"] == 2


def test_rerun_of_done_job_does_nothing_twice(tmp_path):
    s = settings(str(tmp_path))
    att, g = FakeAttendee(), FakeGoogle()
    jobs = JobStore(s.db_path)
    p = RecordingPipeline(s, att, g, jobs, notes=lambda t, d, l: "## Summary\n- x", download=fake_download)
    p.run("bot_3")
    p.run("bot_3")
    assert len(g.uploads) == 1 and len(g.docs) == 1 and len(g.emails) == 1 and len(g.shares) == 2 and att.deleted == []


def test_human_attendees_drops_bot_and_rooms():
    att = [{"email": "A@hiredue.com"}, {"email": "recorder@hiredue.com"}, {"email": "room@resource.calendar.google.com"}, {"email": "a@hiredue.com"}]
    assert human_attendees(att, "recorder@hiredue.com") == ["a@hiredue.com"]


def test_doc_html_escapes_title_and_keeps_transcript_out():
    html = build_doc_html("T <x>", "2026-10-20", "## Summary\n- ok", "https://youtu.be/v", ["[00:00:00] A: <script>"], "bot")
    assert "<script>" not in html and "<h1>T &lt;x&gt;</h1>" in html and "Transcript tab" in html


def test_webhook_dedupe(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    assert not jobs.seen_before("k1")
    assert jobs.seen_before("k1")
    assert not jobs.seen_before("")


def test_human_attendees_puts_organizer_first_without_duplicates():
    att = [{"email": "recorder@hiredue.com"}, {"email": "a@hiredue.com"}, {"email": "shivam.kasera@hiredue.com"}]
    assert human_attendees(att, "recorder@hiredue.com", "shivam.kasera@hiredue.com") == ["shivam.kasera@hiredue.com", "a@hiredue.com"]


def test_plain_bullets_strips_checkboxes():
    assert plain_bullets("## Summary\n- [ ] one\n  - [x] two\n- three") == "## Summary\n- one\n  - two\n- three"


def test_video_removed_by_youtube_fails_before_attendee_delete(tmp_path):
    s = settings(str(tmp_path))
    att, g = FakeAttendee(), FakeGoogle()
    g.video_status = lambda video_id: None
    p = RecordingPipeline(s, att, g, JobStore(s.db_path), notes=lambda t, d, lines: "## Summary\n- hello", download=fake_download)
    p.confirm_poll_seconds = 0
    with pytest.raises(RuntimeError):
        p.run("bot_1")
    assert JobStore(s.db_path).get("bot_1")["status"] == "failed"
    assert att.deleted == []


def test_event_people_skips_declined_recorder_and_rooms_and_keeps_organizer_first():
    ev = {"raw": {"organizer": {"email": "Shivam.Kasera@hiredue.com"}, "htmlLink": "https://cal/x", "description": " agenda ", "attendees": [
        {"email": "recorder@hiredue.com"}, {"email": "room@resource.calendar.google.com"}, {"email": "a@hiredue.com", "responseStatus": "declined"},
        {"email": "b@hiredue.com", "displayName": "B"}, {"email": "shivam.kasera@hiredue.com", "organizer": True}]}}
    out = event_people(ev, "recorder@hiredue.com")
    assert [p["email"] for p in out["people"]] == ["shivam.kasera@hiredue.com", "b@hiredue.com"]
    assert out["people"][0]["name"] == "Shivam Kasera" and out["people"][1]["name"] == "B" and out["calendar_link"] == "https://cal/x" and out["agenda"] == "agenda"


def test_notes_sections_split_and_strip_checkboxes():
    sec = notes_sections("## Summary\n- [ ] one\n## Decisions\n- (none)\n## Action items\n- [x] Shivam: ship it, Friday\n## Open questions\n- why")
    assert sec == {"summary": "- one", "decisions": "- (none)", "action items": "- Shivam: ship it, Friday", "open questions": "- why"}


def test_doc_html_follows_template_order():
    h = build_doc_html("Sync", "2026-10-16", "## Summary\n- s\n## Decisions\n- d\n## Action items\n- a\n## Open questions\n- q", "https://youtu.be/v", ["[00:00:00] A: hi"], "bot", [{"email": "x@hiredue.com", "name": "X"}], "https://cal/1", "Plan the week")
    order = [h.index(k) for k in ("<h1>Sync</h1>", "16 Oct 2026, Fri", ">X<", "https://cal/1", "<h2>Agenda</h2>", "Plan the week", "<h2>Notes</h2>", "<h3>Decisions</h3>", "<h3>Open questions</h3>", "<h2>Action Items</h2>")]
    assert order == sorted(order)

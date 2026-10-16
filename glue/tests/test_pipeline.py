import os
import tempfile

import pytest

from recorder_glue.config import Settings
from recorder_glue.jobs import JobStore
from recorder_glue.pipeline import RecordingPipeline, bullet_lines, date_label, event_people, first_names, human_attendees, notes_as_text, notes_email, notes_sections, plain_bullets


def settings(tmp, send_email=False):
    return Settings(
        attendee_base_url="http://a", attendee_api_key="k", attendee_webhook_secret="", attendee_calendar_id="cal_1",
        recorder_email="recorder@hiredue.com", bot_name="B", no_rec_tag="[no-rec]", transcription_model="m",
        google_client_id="", google_client_secret="", google_refresh_token="", youtube_playlist_id="PL1",
        drive_root_folder_id="root", litellm_base_url="http://l", litellm_api_key="", notes_model="n",
        email_from="recorder@hiredue.com", db_path=os.path.join(tmp, "j.sqlite3"), work_dir=os.path.join(tmp, "work"),
        doc_template_id="tpl1", send_email=send_email,
    )


class FakeAttendee:
    def __init__(self, names=("Shivam Kasera", "Sneha", "B")):
        self.deleted = []
        self.names = list(names)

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
        return self.names  # B is the bot name in these tests


class FakeGoogle:
    def __init__(self, fail_upload_once=False):
        self.uploads = []
        self.playlist = []
        self.docs = []
        self.emails = []
        self.shares = []
        self.filled = []
        self.links = []
        self.descriptions = []
        self.fail_upload_once = fail_upload_once

    def video_status(self, video_id):
        return {"upload": "processed", "rejection": "", "failure": "", "processing": "succeeded"}

    def upload_video(self, path, title, description, privacy="private"):
        if self.fail_upload_once:
            self.fail_upload_once = False
            raise RuntimeError("youtube down")
        self.uploads.append((os.path.basename(path), title, privacy))
        return "vid123"

    def set_video_description(self, video_id, description):
        self.descriptions.append((video_id, description))

    def share_with_user(self, file_id, email, role):
        self.shares.append((file_id, email, role))
        return True

    def share_with_group(self, file_id, group, role):
        return True


    def add_to_playlist(self, playlist_id, video_id):
        self.playlist.append((playlist_id, video_id))

    def ensure_folder(self, name, parent_id):
        return f"folder:{parent_id}/{name}"

    def copy_doc(self, template_id, name, folder_id):
        self.docs.append((name, folder_id, template_id))
        return {"id": "doc1", "link": "https://docs.google.com/document/d/doc1"}

    def fill_placeholders(self, doc_id, values):
        self.filled.append((doc_id, values))

    def link_text(self, doc_id, text, url):
        self.links.append((doc_id, text, url))

    def share_with_domain(self, file_id, domain, role="reader"):
        pass

    def send_email(self, sender, to, subject, html, plain=False):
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
    assert g.docs == [("2026-10-20 Standup", "folder:root/2026-10", "tpl1")]
    values = g.filled[0][1]
    assert values["DATE"] == "20th Oct 2026, Tue" and values["TITLE"] == "Standup" and values["ATTENDEES"] == "Shivam Kasera, Sneha"
    assert values["AGENDA"] == "Weekly sync" and values["CALENDAR"] == "https://calendar/evt_1" and values["NOTES"] == "hello" and values["MEET"] == "https://meet.google.com/x"
    assert values["TRANSCRIPT"] == "[00:00:00] Shivam: hello"
    assert values["RECORDING"].startswith("HireDue staff: open it on the meetings dashboard")  # guest@example.com is on the invite, so no video link in the Doc
    assert g.links == [("doc1", "https://calendar/evt_1", "https://calendar/evt_1"), ("doc1", "https://youtu.be/vid123", "https://youtu.be/vid123"), ("doc1", "https://meet.google.com/x", "https://meet.google.com/x")]
    assert g.shares == [("doc1", "shivam.kasera@hiredue.com", "writer"), ("doc1", "guest@example.com", "reader")]
    assert g.descriptions[0][0] == "vid123" and g.descriptions[0][1].split("\n")[1] == "https://docs.google.com/document/d/doc1/edit" and "Recorded by the HireDue meeting recorder on 2026-10-20." in g.descriptions[0][1]
    assert g.emails == []  # SEND_EMAIL is off by default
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
    assert len(g.uploads) == 1 and len(g.docs) == 1 and len(g.emails) == 0
    assert jobs.get("bot_2")["status"] == "done" and jobs.get("bot_2")["attempts"] == 2


def test_rerun_of_done_job_does_nothing_twice(tmp_path):
    s = settings(str(tmp_path))
    att, g = FakeAttendee(), FakeGoogle()
    jobs = JobStore(s.db_path)
    p = RecordingPipeline(s, att, g, jobs, notes=lambda t, d, l: "## Summary\n- x", download=fake_download)
    p.run("bot_3")
    p.run("bot_3")
    assert len(g.uploads) == 1 and len(g.docs) == 1 and len(g.emails) == 0 and len(g.shares) == 2 and att.deleted == []


def test_human_attendees_drops_bot_and_rooms():
    att = [{"email": "A@hiredue.com"}, {"email": "recorder@hiredue.com"}, {"email": "room@resource.calendar.google.com"}, {"email": "a@hiredue.com"}]
    assert human_attendees(att, "recorder@hiredue.com") == ["a@hiredue.com"]


def test_email_only_when_enabled(tmp_path):
    s = settings(str(tmp_path), send_email=True)
    att, g = FakeAttendee(), FakeGoogle()
    RecordingPipeline(s, att, g, JobStore(s.db_path), notes=lambda t, d, l: "## Summary\n- x", download=fake_download).run("bot_9")
    assert g.emails == [("recorder@hiredue.com", ["shivam.kasera@hiredue.com", "guest@example.com"], "Notes: Standup")]


def test_bullet_lines_and_date_label():
    assert bullet_lines("- one\n  - two\n- (none)") == "one\ntwo"
    assert bullet_lines("- (none)") == "(none)" and bullet_lines("") == "(none)"
    assert date_label("2026-10-01") == "1st Oct 2026, Thu" and date_label("2026-10-12") == "12th Oct 2026, Mon" and date_label("2026-10-23") == "23rd Oct 2026, Fri"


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


def test_nobody_joined_means_no_upload_and_no_doc(tmp_path):
    s = settings(str(tmp_path))
    att, g = FakeAttendee(names=["B"]), FakeGoogle()
    st = RecordingPipeline(s, att, g, JobStore(s.db_path), notes=lambda t, d, l: "## Summary\n- x", download=fake_download).run("bot_7")
    assert st["skipped"] == "nobody joined" and g.uploads == [] and g.docs == [] and g.shares == []
    assert JobStore(s.db_path).get("bot_7")["status"] == "done"


def test_notes_as_text_reads_as_an_email():
    body = notes_as_text("Sync", "2026-10-16", [{"email": "a@hiredue.com", "name": "A"}], "## Summary\n- one\n## Decisions\n- (none)\n## Action items\n- A: ship, Fri\n## Open questions\n- why", "https://docs/d", "https://youtu.be/v", "https://meet.google.com/x")
    assert body.startswith("Sync\n16th Oct 2026, Fri\nAttendees: A\n\nNOTES\n- one\n\nDECISIONS\n- (none)\n\nOPEN QUESTIONS\n- why\n\nACTION ITEMS\n- A: ship, Fri\n\nMeet: https://meet.google.com/x\nFull notes and transcript: https://docs/d\nRecording: https://youtu.be/v")
    assert "<" not in body


def test_notes_email_is_structured_without_recording_or_doc_links():
    people = [{"email": "shivam.kasera@hiredue.com", "name": "Shivam Kasera"}, {"email": "sanglap.kundu@hiredue.com", "name": "Sanglap Kundu"}]
    html_body, text = notes_email("GTM sync", "2026-10-16", people, "## Summary\n- 93% of revenue is recruiters\n## Decisions\n- (none)\n## Action items\n- Shivam: reach out to creators, Fri\n## Open questions\n- (none)", "https://meet.google.com/x")
    assert "Hi Shivam and Sanglap," in html_body and "cid:hiredue-logo" in html_body and "GTM sync" in html_body and "16th Oct 2026, Fri" in html_body
    assert "93% of revenue" in html_body and "reach out to creators" in html_body and "Decisions" not in html_body and "Open questions" not in html_body
    assert "youtu" not in html_body and "docs.google" not in html_body and "HireDue Meeting Recorder" in html_body
    assert text.startswith("Hi Shivam and Sanglap,") and "ACTION ITEMS\n- Shivam: reach out to creators, Fri" in text
    assert first_names([]) == "team" and first_names([{"email": "a.b@hiredue.com"}]) == "A" and first_names([{"email": f"p{i}@x.com", "name": f"P{i}"} for i in range(5)]) == "team"


def test_notes_email_reads_doc_sections_as_edited():
    doc = {"agenda": ["Intro"], "notes": ["Edited by Sanglap after the call"], "decisions": ["Ship Friday"], "open questions": [], "action items": ["Trisha: send deck, Mon"], "transcript": []}
    html_body, text = notes_email("Sync", "2026-10-16", [{"email": "a@hiredue.com", "name": "A B"}], doc, "")
    assert "Edited by Sanglap after the call" in html_body and "Ship Friday" in html_body and "Trisha: send deck, Mon" in html_body and "Open questions" not in html_body and "Intro" not in html_body
    assert "DECISIONS\n- Ship Friday" in text

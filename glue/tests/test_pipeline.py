import os

import pytest

from recorder_glue.config import Settings
from recorder_glue.jobs import JobStore
from recorder_glue.pipeline import RecordingPipeline, request_action, bullet_lines, date_label, event_people, first_names, human_attendees, notes_as_text, notes_email, notes_sections, plain_bullets


def settings(tmp):
    return Settings(
        attendee_base_url="http://a", attendee_api_key="k", attendee_webhook_secret="", attendee_calendar_id="cal_1",
        recorder_email="recorder@hiredue.com", bot_name="B", no_rec_tag="[no-rec]", transcription_model="m",
        google_client_id="", google_client_secret="", google_refresh_token="", youtube_playlist_id="PL1",
        drive_root_folder_id="root", litellm_base_url="http://l", litellm_api_key="", notes_model="n",
        email_from="recorder@hiredue.com", db_path=os.path.join(tmp, "j.sqlite3"), work_dir=os.path.join(tmp, "work"),
        doc_template_id="tpl1",
    )


class FakeAttendee:
    def __init__(self, names=("Shivam Kasera", "Sneha", "B")):
        self.deleted = []
        self.names = list(names)
        self.recording_calls = 0

    def get_bot(self, bot_id):
        return {"id": bot_id, "meeting_url": "https://meet.google.com/x", "metadata": {"title": "Standup", "start_time": "2026-10-20T03:30:00Z", "event_id": "evt_1"}, "events": [{"type": "joined_meeting", "created_at": "2026-10-20T03:31:00Z"}, {"type": "left_meeting", "created_at": "2026-10-20T04:01:00Z"}]}

    def recording(self, bot_id):
        self.recording_calls += 1
        return {"url": f"https://stmeetrec.blob.core.windows.net/recordings/{bot_id}-rec_1.mp4?sig=x", "start_timestamp_ms": 1}

    def transcript(self, bot_id):
        return [{"speaker_name": "Shivam", "timestamp_ms": 0, "duration_ms": 1, "transcription": {"transcript": "hello"}}]

    def calendar_events(self, calendar_id, updated_after=None):
        yield {"id": "evt_1", "attendees": [{"email": "recorder@hiredue.com"}], "raw": {"recurringEventId": "series_abc", "organizer": {"email": "shivam.kasera@hiredue.com"}, "htmlLink": "https://calendar/evt_1", "description": "Weekly sync", "attendees": [{"email": "recorder@hiredue.com", "self": True}, {"email": "guest@example.com", "displayName": "Guest"}, {"email": "no@hiredue.com", "responseStatus": "declined"}]}}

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
        self.drive_uploads = []
        self.public = []
        self.fail_upload_once = fail_upload_once

    def video_status(self, video_id):
        return {"upload": "processed", "rejection": "", "failure": "", "processing": "succeeded"}

    def upload_video(self, path, title, description, privacy="private"):
        if self.fail_upload_once:
            self.fail_upload_once = False
            raise RuntimeError("youtube down")
        self.uploads.append((os.path.basename(path), title, privacy, description))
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

    def upload_file(self, path, name, folder_id, mimetype="video/mp4"):
        self.drive_uploads.append((name, folder_id, mimetype))
        return {"id": "file1", "link": "https://drive.google.com/file/d/file1/view"}

    def share_with_anyone(self, file_id, role="reader"):
        self.public.append((file_id, role))

    def send_email(self, sender, to, subject, html, plain=False):
        self.emails.append((sender, to, subject))


class CountingDownload:
    def __init__(self):
        self.calls = 0

    def __call__(self, url, path):
        self.calls += 1
        with open(path, "wb") as f:
            f.write(b"mp4")


NOTES = "## Summary\n- hello\n## Decisions\n- (none)\n## Action items\n- (none)\n## Open questions\n- (none)"


def make(tmp_path, att=None, g=None, download=None):
    s = settings(str(tmp_path))
    jobs = JobStore(s.db_path)
    att, g = att or FakeAttendee(), g or FakeGoogle()
    p = RecordingPipeline(s, att, g, jobs, notes=lambda t, d, lines: NOTES, download=download or CountingDownload())
    p.confirm_poll_seconds = 0
    return p, att, g, jobs


def test_automatic_run_produces_notes_and_nothing_outside_the_site(tmp_path):
    # Requirement 2 and 13: YouTube and the Google Doc only happen when someone presses the button, so the automatic run must not touch either.
    p, att, g, jobs = make(tmp_path)
    st = p.run("bot_1")
    assert g.uploads == [] and g.docs == [] and g.shares == [] and g.playlist == [] and g.emails == [] and att.deleted == []
    assert st["notes_md"] == NOTES and st["transcript_lines"] == ["[00:00:00] Shivam: hello"]
    assert st["blob_name"] == "bot_1-rec_1.mp4" and st["duration_s"] == 1800
    assert st["series_id"] == "series_abc" and st["organizer"] == "shivam.kasera@hiredue.com"
    assert st["meta"]["start_time"] == "2026-10-20T03:30:00Z" and st["attended"] == ["Shivam Kasera", "Sneha"]
    assert jobs.get("bot_1")["status"] == "done"


def test_rerun_of_done_job_does_not_call_attendee_again(tmp_path):
    p, att, g, jobs = make(tmp_path)
    p.run("bot_3")
    p.run("bot_3")
    assert att.recording_calls == 1


def test_nobody_joined_means_no_recording_work(tmp_path):
    p, att, g, jobs = make(tmp_path, att=FakeAttendee(names=["B"]))
    st = p.run("bot_7")
    assert st["skipped"] == "nobody joined" and "notes_md" not in st and att.recording_calls == 0
    assert jobs.get("bot_7")["status"] == "done"
    with pytest.raises(ValueError):
        request_action(jobs, "bot_7", "youtube", "a@hiredue.com")


def test_youtube_action_uploads_once_and_confirms(tmp_path):
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    entry, queued = request_action(jobs, "bot_1", "youtube", "a@hiredue.com")
    assert queued and entry["status"] == "queued" and entry["by"] == "a@hiredue.com"
    assert request_action(jobs, "bot_1", "youtube", "b@hiredue.com")[1] is False  # a second click while queued must not upload twice
    st = p.run_action("bot_1", "youtube")
    assert g.uploads[0][:3] == ("bot_1.mp4", "2026-10-20 Standup", "unlisted") and g.playlist == [("PL1", "vid123")]
    assert "https://admin.hiredue.com/meeting-recorder/r/bot_1" in g.uploads[0][3]  # no Doc yet, so the description points at the watch page, inside the admin panel where people sign in
    assert st["video_id"] == "vid123" and st["video_confirmed"] == "succeeded" and st["actions"]["youtube"]["status"] == "done"
    p.run_action("bot_1", "youtube")
    assert len(g.uploads) == 1 and len(g.playlist) == 1


def test_youtube_action_resumes_after_failure_without_duplicate_upload(tmp_path):
    p, att, g, jobs = make(tmp_path, g=FakeGoogle(fail_upload_once=True))
    p.run("bot_2")
    with pytest.raises(RuntimeError):
        p.run_action("bot_2", "youtube")
    a = jobs.state("bot_2")["actions"]["youtube"]
    assert a["status"] == "failed" and "youtube down" in a["error"]
    assert jobs.get("bot_2")["status"] == "done"  # the notes are still ready; a failed upload is the action's failure, not the recording's
    p.run_action("bot_2", "youtube")
    assert len(g.uploads) == 1 and jobs.state("bot_2")["actions"]["youtube"]["status"] == "done"


def test_doc_action_fills_template_shares_and_then_describes_existing_video(tmp_path):
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    p.run_action("bot_1", "youtube")
    st = p.run_action("bot_1", "doc")
    assert g.docs == [("2026-10-20 Standup", "folder:root/2026-10", "tpl1")]
    values = g.filled[0][1]
    assert values["DATE"] == "20th Oct 2026, Tue" and values["TITLE"] == "Standup" and values["ATTENDEES"] == "Shivam Kasera, Sneha"
    assert values["AGENDA"] == "Weekly sync" and values["NOTES"] == "hello" and values["TRANSCRIPT"] == "[00:00:00] Shivam: hello"
    assert values["RECORDING"].startswith("HireDue staff: open it on the meetings dashboard")  # guest@example.com is on the invite, so no video link in the Doc
    assert g.shares == [("doc1", "shivam.kasera@hiredue.com", "writer"), ("doc1", "guest@example.com", "reader")]
    assert g.descriptions[0][0] == "vid123" and g.descriptions[0][1].split("\n")[1] == "https://docs.google.com/document/d/doc1/edit"
    assert st["doc"]["link"] == "https://docs.google.com/document/d/doc1" and st["actions"]["doc"]["status"] == "done"
    p.run_action("bot_1", "doc")
    assert len(g.docs) == 1 and len(g.shares) == 2 and len(g.descriptions) == 1


def test_youtube_after_doc_puts_the_doc_link_in_the_upload(tmp_path):
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    p.run_action("bot_1", "doc")
    p.run_action("bot_1", "youtube")
    assert "https://docs.google.com/document/d/doc1/edit" in g.uploads[0][3] and g.descriptions == []


def test_drive_share_uploads_once_into_the_month_folder_and_opens_the_link(tmp_path):
    dl = CountingDownload()
    p, att, g, jobs = make(tmp_path, download=dl)
    p.run("bot_1")
    st = p.run_action("bot_1", "drive_share")
    assert g.drive_uploads == [("2026-10-20 Standup.mp4", "folder:root/2026-10", "video/mp4")] and g.public == [("file1", "reader")]
    assert st["drive_file"] == {"id": "file1", "link": "https://drive.google.com/file/d/file1/view", "public": True}
    p.run_action("bot_1", "youtube")
    assert dl.calls == 1  # the YouTube upload reuses the MP4 already on disk instead of pulling 3 GB again
    p.run_action("bot_1", "drive_share")
    assert len(g.drive_uploads) == 1 and len(g.public) == 1


def test_old_recording_with_video_and_doc_needs_no_new_work(tmp_path):
    # Recordings from before v2 already carry video_id, video_confirmed, doc and shared; pressing a button on one must not upload or copy again.
    p, att, g, jobs = make(tmp_path)
    jobs.seed("bot_old", meta={"title": "Old", "date": "2026-10-01", "month": "2026-10", "event_id": "", "meeting_url": ""}, event={"people": []}, attended=["A"], transcript_lines=[], notes_md=NOTES, video_id="v_old", video_confirmed="succeeded", video_described=True, doc={"id": "d_old", "link": "https://docs/d_old"}, shared=[])
    jobs.mark("bot_old", "done")
    p.run_action("bot_old", "youtube")
    p.run_action("bot_old", "doc")
    assert g.uploads == [] and g.docs == [] and g.playlist == [] and g.descriptions == []


def test_doc_action_waits_for_notes(tmp_path):
    p, att, g, jobs = make(tmp_path)
    jobs.seed("bot_x", meta={"title": "T", "date": "2026-10-01", "month": "2026-10"})
    with pytest.raises(ValueError):
        request_action(jobs, "bot_x", "doc", "a@hiredue.com")
    with pytest.raises(ValueError):
        request_action(jobs, "bot_x", "upload_everywhere", "a@hiredue.com")


def test_human_attendees_drops_bot_and_rooms():
    att = [{"email": "A@hiredue.com"}, {"email": "recorder@hiredue.com"}, {"email": "room@resource.calendar.google.com"}, {"email": "a@hiredue.com"}]
    assert human_attendees(att, "recorder@hiredue.com") == ["a@hiredue.com"]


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


def test_video_removed_by_youtube_fails_the_action(tmp_path):
    p, att, g, jobs = make(tmp_path)
    g.video_status = lambda video_id: None
    p.run("bot_1")
    with pytest.raises(RuntimeError):
        p.run_action("bot_1", "youtube")
    assert jobs.state("bot_1")["actions"]["youtube"]["status"] == "failed"


def test_youtube_action_does_not_re_add_an_old_video_to_the_playlist(tmp_path):
    # Videos uploaded before v2 were added to the playlist with the upload but may never have been confirmed; adding them again duplicates the playlist entry.
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    jobs.save_state("bot_1", video_id="v_old")
    p.run_action("bot_1", "youtube")
    assert g.uploads == [] and g.playlist == []


def test_youtube_upload_interrupted_before_playlist_is_added_on_resume(tmp_path):
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    g.add_to_playlist = lambda pl, vid: (_ for _ in ()).throw(RuntimeError("playlist down"))
    with pytest.raises(RuntimeError):
        p.run_action("bot_1", "youtube")
    g.add_to_playlist = lambda pl, vid: g.playlist.append((pl, vid))
    p.run_action("bot_1", "youtube")
    assert len(g.uploads) == 1 and g.playlist == [("PL1", "vid123")]


def test_request_action_is_atomic_across_threads(tmp_path):
    # Two clicks landing at once must queue one upload, not two.
    import threading
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    results = []
    threads = [threading.Thread(target=lambda: results.append(request_action(jobs, "bot_1", "youtube", "a@hiredue.com")[1])) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1


def test_blob_name_is_left_unset_when_attendee_points_outside_our_container(tmp_path):
    # A URL into another container is a misconfiguration, not a missing file; caching None would hide the video for good once it is fixed.
    att = FakeAttendee()
    att.recording = lambda bot_id: {"url": "https://other.blob.core.windows.net/elsewhere/x.mp4?sig=1"}
    p, att, g, jobs = make(tmp_path, att=att)
    st = p.run("bot_1")
    assert "blob_name" not in st and st["notes_md"]


def test_blob_name_is_cached_as_none_when_attendee_has_no_file(tmp_path):
    att = FakeAttendee()
    att.recording = lambda bot_id: {"url": None}
    p, att, g, jobs = make(tmp_path, att=att)
    assert p.run("bot_1")["blob_name"] is None


class EpochAttendee(FakeAttendee):
    """Attendee as it really answers: epoch times on utterances, the recording's own start in start_timestamp_ms."""

    def __init__(self):
        super().__init__()
        self.transcript_calls = 0

    def recording(self, bot_id):
        self.recording_calls += 1
        return {"url": f"https://stmeetrec.blob.core.windows.net/recordings/{bot_id}-rec_1.mp4?sig=x", "start_timestamp_ms": 1792164590856}

    def transcript(self, bot_id):
        self.transcript_calls += 1
        return [{"speaker_name": "Shivam", "timestamp_ms": 1792164590856 + 42_000, "duration_ms": 1, "transcription": {"transcript": "chalo shuru karein"}}]


def test_new_recording_stores_where_the_transcript_starts_in_the_video(tmp_path):
    # Without this, clicking 00:00:00 in the transcript plays the silent first 42 seconds instead of the first sentence.
    p, att, g, jobs = make(tmp_path, att=EpochAttendee())
    st = p.run("bot_1")
    assert st["transcript_lines"] == ["[00:00:00] Shivam: chalo shuru karein"] and st["recording_started_ms"] == 1792164590856 and st["video_shift_s"] == 42.0
    assert att.recording_calls == 1


def test_old_recording_gets_its_video_shift_once(tmp_path):
    p, att, g, jobs = make(tmp_path, att=EpochAttendee())
    jobs.seed("bot_old", meta={"title": "Old"}, transcript_lines=["[00:00:00] Shivam: hi"])
    assert p.backfill_video_shift("bot_old")["video_shift_s"] == 42.0
    p.backfill_video_shift("bot_old")
    assert att.transcript_calls == 1


def old_job(jobs, bot_id, **meta):
    """A recording processed before v2: meta without start_time, no duration, no recording start, no video shift."""
    jobs.seed(bot_id, meta={"title": "Old", "date": "2026-10-16", "month": "2026-10", "event_id": "evt_1", **meta}, event={"people": []}, attended=["A"], transcript_lines=["[00:00:00] Shivam: hi"], notes_md=NOTES, video_id="v1")
    jobs.mark(bot_id, "done")


def test_backfill_gives_an_old_recording_its_start_and_length_once(tmp_path):
    # Without a start time the calendar puts old calls at the hour processing finished, and without a length the library shows a dash for all of them.
    p, att, g, jobs = make(tmp_path, att=EpochAttendee())
    old_job(jobs, "bot_old")
    st = p.backfill_times("bot_old")
    assert st["meta"]["start_time"] == "2026-10-20T03:30:00Z" and st["meta"]["title"] == "Old"  # a calendar bot keeps the meeting's scheduled start
    assert st["duration_s"] == 1800 and st["recording_started_ms"] == 1792164590856 and st["video_shift_s"] == 42.0 and st["times_backfilled"]
    bots = []
    att.get_bot = lambda bot_id: bots.append(bot_id) or {}
    calls = (att.recording_calls, att.transcript_calls)
    p.backfill_times("bot_old")
    assert (att.recording_calls, att.transcript_calls) == calls and bots == []


def test_backfill_puts_an_ad_hoc_recording_at_the_moment_recording_began(tmp_path):
    # Record now and Meet email invites have no calendar event; metadata.start_time is when someone pressed the button, which can be minutes before the bot was let in.
    p, att, g, jobs = make(tmp_path, att=EpochAttendee())
    old_job(jobs, "bot_adhoc", event_id="", requested_by="a@hiredue.com")
    assert p.backfill_times("bot_adhoc")["meta"]["start_time"] == "2026-10-16T15:29:50.856000+00:00"


def test_new_ad_hoc_recording_starts_when_recording_began(tmp_path):
    att = EpochAttendee()
    att.get_bot = lambda bot_id: {"id": bot_id, "meeting_url": "https://meet.google.com/x", "metadata": {"title": "Ad-hoc", "start_time": "2026-10-16T15:20:00+00:00", "requested_by": "a@hiredue.com"}, "events": []}
    p, att, g, jobs = make(tmp_path, att=att)
    assert p.run("bot_new")["meta"]["start_time"] == "2026-10-16T15:29:50.856000+00:00"


def test_backfill_survives_a_recording_attendee_no_longer_has(tmp_path):
    # Attendee answers 404 for a bot whose data was deleted; the start and length can still come from the bot itself.
    import httpx

    att = FakeAttendee()

    def gone(bot_id):
        raise httpx.HTTPStatusError("404", request=httpx.Request("GET", "http://a"), response=httpx.Response(404))

    att.recording = gone
    p, att, g, jobs = make(tmp_path, att=att)
    old_job(jobs, "bot_gone")
    st = p.backfill_times("bot_gone")
    assert st["meta"]["start_time"] == "2026-10-20T03:30:00Z" and st["duration_s"] == 1800 and st["recording_started_ms"] is None and st["times_backfilled"]


def test_backfill_run_touches_only_done_recordings_that_need_it_and_waits_between_bots(tmp_path):
    from recorder_glue.pipeline import backfill_all_times

    p, att, g, jobs = make(tmp_path, att=EpochAttendee())
    old_job(jobs, "bot_a")
    old_job(jobs, "bot_b")
    jobs.seed("bot_new", meta={"title": "New", "start_time": "2026-12-01T04:00:00Z"}, attended=["A"], duration_s=60, recording_started_ms=1, video_shift_s=0.0)
    jobs.mark("bot_new", "done")
    jobs.seed("bot_skipped", meta={"title": "Empty"}, attended=[], skipped="nobody joined")
    jobs.mark("bot_skipped", "done")
    jobs.seed("bot_running", meta={"title": "Running"}, attended=["A"])  # still being processed: its own steps will fill these
    jobs.mark("bot_running", "running")
    original = p.backfill_times
    seen = []

    def flaky(bot_id):
        seen.append(bot_id)
        if bot_id == "bot_a":
            raise RuntimeError("Attendee down")
        return original(bot_id)

    p.backfill_times = flaky
    sleeps = []
    assert backfill_all_times(jobs, p, sleep=sleeps.append, pause_s=1.0) == 1
    assert sorted(seen) == ["bot_a", "bot_b"] and sleeps == [1.0, 1.0]
    assert "times_backfilled" not in jobs.state("bot_a")  # a failed bot is left for the next start, not marked done


def test_the_run_marks_an_empty_mp4_when_it_first_stores_the_blob_name(tmp_path):
    class Blobs:
        configured = True

        def size(self, name):
            return 0

    p, att, g, jobs = make(tmp_path)
    p.blobs = Blobs()
    st = p.run("bot_1")
    assert st["video_missing"] and st["video_checked_at"]

from datetime import datetime, timedelta, timezone

from recorder_glue.calendar_sync import Rule, build_bot_request, reconcile

NOW = datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc)
RULE = Rule("recorder@hiredue.com", "[no-rec]")


def event(**over):
    base = {
        "id": "evt_1",
        "name": "Weekly standup",
        "meeting_url": "https://meet.google.com/abc-defg-hij",
        "start_time": (NOW + timedelta(hours=1)).isoformat(),
        "is_deleted": False,
        "attendees": [{"email": "shivam.kasera@hiredue.com"}, {"email": "Recorder@hiredue.com"}],
        "bots": [],
        "raw": {},
    }
    base.update(over)
    return base


def test_records_when_recorder_invited_with_meet_link():
    assert RULE.wants_bot(event(), NOW)


def test_skips_when_recorder_not_invited():
    assert not RULE.wants_bot(event(attendees=[{"email": "shivam.kasera@hiredue.com"}]), NOW)


def test_skips_no_rec_tag_case_insensitively():
    assert not RULE.wants_bot(event(name="1:1 [NO-REC]"), NOW)


def test_skips_without_meet_link():
    assert not RULE.wants_bot(event(meeting_url="https://zoom.us/j/1"), NOW)
    assert not RULE.wants_bot(event(meeting_url=None), NOW)


def test_skips_deleted_and_past_events():
    assert not RULE.wants_bot(event(is_deleted=True), NOW)
    assert not RULE.wants_bot(event(start_time=(NOW - timedelta(minutes=5)).isoformat()), NOW)


def test_records_when_recorder_is_organizer():
    assert RULE.wants_bot(event(attendees=[], raw={"organizer": {"email": "recorder@hiredue.com"}}), NOW)


def test_bot_request_shape():
    req = build_bot_request(event(), bot_name="HireDue Recorder", transcription_model="gpt-4o-mini-transcribe")
    assert "meeting_url" not in req  # Attendee returns 400 if it is sent alongside calendar_event_id
    assert req["calendar_event_id"] == "evt_1"
    assert req["deduplication_key"] == "event:evt_1"
    assert req["recording_settings"] == {"format": "mp4", "view": "speaker_view"}
    assert req["transcription_settings"] == {"openai": {"model": "gpt-4o-mini-transcribe"}}
    assert req["google_meet_settings"]["use_login"] is True
    assert req["metadata"]["title"] == "Weekly standup"


class FakeAttendee:
    def __init__(self):
        self.created = []
        self.deleted = []

    def create_bot(self, payload):
        self.created.append(payload)
        return {"id": f"bot_{len(self.created)}"}

    def delete_bot(self, bot_id):
        self.deleted.append(bot_id)


def test_reconcile_creates_bot_once_and_cancels_when_opted_out():
    client = FakeAttendee()
    counts = reconcile(client, RULE, [event()], bot_name="B", transcription_model="m", now=NOW)
    assert counts["created"] == 1 and len(client.created) == 1

    scheduled = event(bots=[{"id": "bot_1", "state": "scheduled"}])
    counts = reconcile(client, RULE, [scheduled], bot_name="B", transcription_model="m", now=NOW)
    assert counts["unchanged"] == 1 and len(client.created) == 1

    opted_out = event(name="Weekly standup [no-rec]", bots=[{"id": "bot_1", "state": "scheduled"}])
    counts = reconcile(client, RULE, [opted_out], bot_name="B", transcription_model="m", now=NOW)
    assert counts["cancelled"] == 1 and client.deleted == ["bot_1"]


def test_reconcile_never_cancels_a_bot_already_in_the_call():
    client = FakeAttendee()
    live = event(name="x [no-rec]", bots=[{"id": "bot_9", "state": "joined_recording"}])
    reconcile(client, RULE, [live], bot_name="B", transcription_model="m", now=NOW)
    assert client.deleted == []

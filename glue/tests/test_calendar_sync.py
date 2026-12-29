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
    assert RULE.wants_bot(event(attendees=[{"email": "shivam.kasera@hiredue.com"}], raw={"organizer": {"email": "recorder@hiredue.com"}}), NOW)


def test_outsider_inviting_the_recorder_gets_no_bot():
    # Requirement 1: only HireDue people may use the recorder; an outside guest who adds recorder@ to their own meeting must not get a recording.
    outsider = event(attendees=[{"email": "founder@startup.io"}, {"email": "recorder@hiredue.com"}], raw={"organizer": {"email": "founder@startup.io"}})
    assert not RULE.wants_bot(outsider, NOW)
    assert RULE.skip_reason(outsider, NOW) == "no HireDue person on the invite"


def test_recorder_and_rooms_do_not_count_as_hiredue_people():
    # recorder@ is on every invite it acts on and rooms carry the domain's calendar address, so either would let an outsider's meeting through.
    ev = event(attendees=[{"email": "recorder@hiredue.com"}, {"email": "hiredue.com_room1@resource.calendar.google.com"}, {"email": "guest@gmail.com"}], raw={"organizer": {"email": "guest@gmail.com"}})
    assert RULE.skip_reason(ev, NOW) == "no HireDue person on the invite"


def test_hiredue_organizer_alone_is_enough():
    ev = event(attendees=[{"email": "recorder@hiredue.com"}, {"email": "guest@gmail.com"}], raw={"organizer": {"email": "Sanglap.Kundu@HireDue.com"}})
    assert RULE.skip_reason(ev, NOW) is None and RULE.wants_bot(ev, NOW)


def test_skip_reason_names_each_rule():
    assert RULE.skip_reason(event(meeting_url=None), NOW) == "no Google Meet link"
    assert RULE.skip_reason(event(name="x [no-rec]"), NOW) == "no-rec tag in the title"
    assert RULE.skip_reason(event(attendees=[{"email": "shivam.kasera@hiredue.com"}]), NOW) == "recorder not invited"
    assert RULE.skip_reason(event(), NOW, {"evt_1": False}) == "switched off"


def test_bot_request_shape():
    # NOW pins the clock: without it the fixture's start time (October 2026) is in the past and the request switches to meeting_url, which is a different test.
    req = build_bot_request(event(), bot_name="HireDue Recorder", transcription_model="mistral.voxtral-small-24b-2507", now=NOW)
    assert "meeting_url" not in req  # Attendee returns 400 if it is sent alongside calendar_event_id
    assert req["calendar_event_id"] == "evt_1"
    assert req["deduplication_key"] == "event:evt_1"
    assert req["recording_settings"] == {"format": "mp4", "view": "speaker_view"}
    assert req["transcription_settings"] == {"openai": {"model": "mistral.voxtral-small-24b-2507"}}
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


def test_started_meeting_is_handed_over_by_meeting_url():
    from datetime import timedelta
    started = event(start_time=(NOW - timedelta(seconds=3)).isoformat())
    req = build_bot_request(started, bot_name="B", transcription_model="m", now=NOW)
    assert req["meeting_url"] == started["meeting_url"]
    assert "calendar_event_id" not in req  # Attendee would reject a join_at three seconds in the past
    assert req["deduplication_key"] == "event:evt_1" and req["metadata"]["event_id"] == "evt_1"


def test_reconcile_does_not_resend_a_bot_already_in_a_started_meeting():
    client = FakeAttendee()
    counts = reconcile(client, RULE, [event()], bot_name="B", transcription_model="m", now=NOW, live_event_ids={"evt_1"})
    assert counts["unchanged"] == 1 and client.created == []


def test_reconcile_does_not_send_another_bot_after_the_meeting_was_recorded():
    client = FakeAttendee()
    counts = reconcile(client, RULE, [event()], bot_name="B", transcription_model="m", now=NOW, finished_event_ids={"evt_1"})
    assert counts["unchanged"] == 1 and client.created == []


def test_a_hiredue_invitee_who_declined_does_not_count():
    # A declined invitee is not taking part, so they cannot be the HireDue person who vouches for an outsider's meeting.
    ev = event(attendees=[{"email": "recorder@hiredue.com"}, {"email": "a@hiredue.com", "responseStatus": "declined"}], raw={"organizer": {"email": "guest@gmail.com"}})
    assert RULE.skip_reason(ev, NOW) == "no HireDue person on the invite"


def test_the_rule_and_default_viewers_read_the_invite_the_same_way():
    # The recording rule and who may watch both come from invite_people; if they drifted, a recording could exist that no HireDue invitee can open.
    from recorder_glue.calendar_sync import has_domain_person, invite_people
    from recorder_glue.pipeline import event_people
    ev = event(attendees=[{"email": "recorder@hiredue.com"}, {"email": "a@hiredue.com", "responseStatus": "declined"}, {"email": "b@hiredue.com"}], raw={"organizer": {"email": "guest@gmail.com"}})
    assert [p["email"] for p in event_people(ev, "recorder@hiredue.com")["people"]] == [e for e, _ in invite_people(ev, "recorder@hiredue.com")] == ["guest@gmail.com", "b@hiredue.com"]
    assert has_domain_person(ev, "recorder@hiredue.com", "hiredue.com")

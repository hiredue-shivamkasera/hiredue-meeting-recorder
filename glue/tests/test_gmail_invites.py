import base64
from datetime import datetime, timedelta, timezone

import pytest

from recorder_glue.gmail_invites import GmailInviteWatcher, NotAnInvite, events_already_in_a_call, parse_invite
from recorder_glue.jobs import JobStore

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
INVITER = "alex.member@hiredue.com"
GMAIL_AUTH = "mx.google.com; dkim=pass header.i=@google.com header.s=20230601 header.b=abc; spf=pass (google.com: domain of meetings-noreply@google.com designates 209.85.220.73 as permitted sender) smtp.mailfrom=meetings-noreply@google.com; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=google.com"


def b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def gmail_msg(mid="m1", *, sender="Alex Member (via Google Meet) <meetings-noreply@google.com>", reply_to=INVITER, subject="Alex Member is inviting you to a video call", html='<a href="https://meet.google.com/abc-defg-hij?authuser=0&amp;hs=1">Join call</a>', text=None, auth=GMAIL_AUTH, calendar=False, received=NOW - timedelta(seconds=30)):
    headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}, {"name": "To", "value": "recorder@hiredue.com"}]
    if reply_to:
        headers.append({"name": "Reply-To", "value": reply_to})
    if auth:
        headers.append({"name": "Authentication-Results", "value": auth})
    parts = [{"mimeType": "text/html", "body": {"data": b64(html)}}]
    if text:
        parts.insert(0, {"mimeType": "text/plain", "body": {"data": b64(text)}})
    if calendar:
        parts.append({"mimeType": "text/calendar", "body": {"data": b64("BEGIN:VCALENDAR\nEND:VCALENDAR")}})
    return {"id": mid, "internalDate": str(int(received.timestamp() * 1000)), "payload": {"mimeType": "multipart/mixed", "headers": headers, "parts": [{"mimeType": "multipart/alternative", "parts": parts}]}}


class FakeGoogle:
    def __init__(self, *msgs):
        self.msgs = {m["id"]: m for m in msgs}

    def gmail_message_ids(self, query):
        return list(self.msgs)

    def gmail_message(self, mid):
        return self.msgs[mid]


class FakeAttendee:
    def __init__(self, live=(), refuse=False):
        self.live = list(live)
        self.created = []
        self.refuse = refuse

    def active_bots(self):
        return self.live

    def create_bot(self, req):
        if self.refuse:
            raise RuntimeError("Attendee refused the bot (500)")
        self.created.append(req)
        return {"id": f"bot_{len(self.created)}"}


def watcher(tmp_path, google, attendee):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    return GmailInviteWatcher(google=lambda: google, attendee=attendee, jobs=jobs, email_domain="hiredue.com", bot_name="HireDue Recorder", transcription_model="gpt-4o-mini-transcribe"), jobs


def test_a_hiredue_persons_meet_invite_sends_the_recorder_into_that_call(tmp_path):
    attendee = FakeAttendee()
    w, jobs = watcher(tmp_path, FakeGoogle(gmail_msg()), attendee)
    assert w.poll(NOW) == 1
    req = attendee.created[0]
    assert req["meeting_url"] == "https://meet.google.com/abc-defg-hij" and "calendar_event_id" not in req
    people = jobs.state("bot_1")["event"]["people"]
    assert [p["email"] for p in people] == [INVITER]  # the inviter gets the notes and access, like the dashboard's Record now


def test_an_outsiders_invite_sends_nothing(tmp_path):
    # Requirement 1: only a HireDue person may bring the recorder into a call.
    attendee = FakeAttendee()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg(reply_to="someone@example.org")), attendee)
    assert w.poll(NOW) == 0 and attendee.created == []


def test_a_lookalike_domain_is_not_hiredue(tmp_path):
    attendee = FakeAttendee()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg(reply_to="ceo@nothiredue.com")), attendee)
    assert w.poll(NOW) == 0


def test_the_same_email_sends_one_bot_across_polls(tmp_path):
    attendee = FakeAttendee()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg()), attendee)
    w.poll(NOW)
    attendee.live = []  # even if the first bot already left, a processed message is never acted on again
    assert w.poll(NOW + timedelta(minutes=1)) == 0 and len(attendee.created) == 1


def test_no_second_bot_when_one_is_already_in_that_call(tmp_path):
    attendee = FakeAttendee(live=[{"id": "bot_x", "state": "joined_recording", "meeting_url": "https://meet.google.com/ABC-DEFG-HIJ"}])
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg()), attendee)
    assert w.poll(NOW) == 0


def test_two_emails_for_one_call_send_one_bot(tmp_path):
    attendee = FakeAttendee()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg("m1"), gmail_msg("m2", reply_to="sam.member@hiredue.com")), attendee)
    assert w.poll(NOW) == 1


def test_an_old_invite_is_ignored(tmp_path):
    # Switching the watcher on must not send bots into yesterday's calls.
    attendee = FakeAttendee()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg(received=NOW - timedelta(hours=2))), attendee)
    assert w.poll(NOW) == 0


def test_a_refused_bot_is_retried_on_the_next_poll(tmp_path):
    attendee = FakeAttendee(refuse=True)
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg()), attendee)
    assert w.poll(NOW) == 0
    attendee.refuse = False
    assert w.poll(NOW + timedelta(minutes=1)) == 1


def test_calendar_invitations_are_left_to_calendar_sync():
    # A calendar invite for next week carries a Meet link too; acting on it would send a bot now.
    with pytest.raises(NotAnInvite, match="calendar"):
        parse_invite(gmail_msg(sender="Google Calendar <calendar-notification@google.com>", calendar=True))


def test_a_forged_google_sender_is_rejected():
    with pytest.raises(NotAnInvite, match="dmarc"):
        parse_invite(gmail_msg(auth="mx.google.com; dkim=none; spf=softfail; dmarc=fail (p=REJECT) header.from=google.com"))


def test_mail_not_from_google_is_rejected_even_with_a_hiredue_reply_to():
    with pytest.raises(NotAnInvite, match="google.com"):
        parse_invite(gmail_msg(sender="Meet <noreply@meet-google.co>"))


def test_without_reply_to_the_inviter_is_unknown_and_nothing_is_sent():
    # The body can carry the event title, which anyone can write, so it is never read as the inviter.
    with pytest.raises(NotAnInvite, match="Reply-To"):
        parse_invite(gmail_msg(reply_to=None, html=f"Invited by {INVITER} https://meet.google.com/abc-defg-hij"))


def test_the_link_is_found_in_plain_text_or_the_subject_when_the_html_has_none():
    assert parse_invite(gmail_msg(html="<p>Join</p>", text="Join: meet.google.com/x https://meet.google.com/xyz-abcd-efg")).meeting_url == "https://meet.google.com/xyz-abcd-efg"
    assert parse_invite(gmail_msg(html="<p>Join</p>", subject="Join https://meet.google.com/xyz-abcd-efg now")).meeting_url == "https://meet.google.com/xyz-abcd-efg"


def test_a_message_without_a_meet_link_is_not_an_invite():
    with pytest.raises(NotAnInvite, match="link"):
        parse_invite(gmail_msg(html="<p>Your recording is ready</p>", subject="Recording ready"))


def test_calendar_sync_skips_an_event_whose_call_already_has_a_bot():
    events = [{"id": "evt_now", "meeting_url": "https://meet.google.com/abc-defg-hij"}, {"id": "evt_other", "meeting_url": "https://meet.google.com/zzz-zzzz-zzz"}]
    assert events_already_in_a_call(events, [{"state": "joining", "meeting_url": "https://meet.google.com/abc-defg-hij"}]) == {"evt_now"}


def test_a_scheduled_bot_for_a_later_occurrence_does_not_block_todays():
    # Every occurrence of a recurring meeting shares one Meet link.
    events = [{"id": "evt_today", "meeting_url": "https://meet.google.com/abc-defg-hij"}]
    assert events_already_in_a_call(events, [{"state": "scheduled", "meeting_url": "https://meet.google.com/abc-defg-hij"}]) == set()

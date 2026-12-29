import base64
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from recorder_glue.gmail_invites import GmailInviteWatcher, NotAnInvite, events_already_in_a_call, parse_invite, switched_off_codes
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
        return list(self.live)

    def create_bot(self, req):
        if self.refuse:
            raise RuntimeError("Attendee refused the bot (500)")
        self.created.append(req)
        self.live.append({"id": f"bot_{len(self.created)}", "state": "ready", "meeting_url": req.get("meeting_url", "")})
        return {"id": f"bot_{len(self.created)}"}


def watcher(tmp_path, google, attendee, off=frozenset(), lock=None):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    return GmailInviteWatcher(google=lambda: google, attendee=attendee, jobs=jobs, email_domain="hiredue.com", bot_name="HireDue Recorder", transcription_model="mistral.voxtral-small-24b-2507", switched_off=lambda now: set(off), bot_lock=lock or threading.Lock()), jobs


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
    with pytest.raises(NotAnInvite, match="not from Meet"):
        parse_invite(gmail_msg(sender="Meet <noreply@meet-google.co>"))


def test_other_google_mail_with_a_meet_link_is_not_an_invite():
    # A Drive share or Chat digest from a HireDue person can carry a Meet link; neither should start a recording.
    with pytest.raises(NotAnInvite, match="not from Meet"):
        parse_invite(gmail_msg(sender="Alex Member (via Google Drive) <drive-shares-dm-noreply@google.com>", subject="Alex Member shared an item with you"))


def test_meets_own_non_invite_mail_is_not_an_invite():
    with pytest.raises(NotAnInvite, match="subject"):
        parse_invite(gmail_msg(subject="Recording of Weekly standup is ready"))


def test_a_second_authentication_results_cannot_vouch_for_the_sender():
    # Only the first header is Gmail's own; anything below it arrived with the message.
    first = "mx.google.com; dkim=none; spf=softfail smtp.mailfrom=meetings-noreply@google.com; dmarc=fail (p=REJECT) header.from=google.com"
    msg = gmail_msg(auth=first)
    msg["payload"]["headers"].append({"name": "Authentication-Results", "value": GMAIL_AUTH})
    with pytest.raises(NotAnInvite, match="dmarc"):
        parse_invite(msg)


def test_authentication_results_from_another_server_are_not_gmails():
    with pytest.raises(NotAnInvite, match="dmarc"):
        parse_invite(gmail_msg(auth="relay.example.org; dmarc=pass header.from=google.com"))


def test_dmarc_must_pass_for_google_com_itself():
    with pytest.raises(NotAnInvite, match="dmarc"):
        parse_invite(gmail_msg(auth="mx.google.com; dkim=pass header.i=@evil.example; dmarc=pass (p=NONE) header.from=evil.example"))


def test_a_scheduled_bot_for_a_later_occurrence_does_not_block_an_invite(tmp_path):
    # Next week's bot for a recurring meeting carries today's link; the invite must still be honoured.
    attendee = FakeAttendee(live=[{"id": "bot_next_week", "state": "scheduled", "meeting_url": "https://meet.google.com/abc-defg-hij"}])
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg()), attendee)
    assert w.poll(NOW) == 1


def test_an_invite_into_a_meeting_switched_off_sends_nothing(tmp_path):
    attendee = FakeAttendee()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg()), attendee, off={"abc-defg-hij"})
    assert w.poll(NOW) == 0 and attendee.created == []


def test_switched_off_covers_the_dashboard_switch_and_the_no_rec_tag_for_meetings_happening_now():
    running = {"start_time": (NOW - timedelta(minutes=20)).isoformat(), "end_time": (NOW + timedelta(minutes=40)).isoformat()}
    events = [
        {"id": "evt_a", "platform_uuid": "g_a", "name": "Standup", "meeting_url": "https://meet.google.com/aaa-aaaa-aaa", **running},
        {"id": "evt_b", "platform_uuid": "g_b", "name": "1:1 [no-rec]", "meeting_url": "https://meet.google.com/bbb-bbbb-bbb", **running},
        {"id": "evt_c", "platform_uuid": "g_c", "name": "Review", "meeting_url": "https://meet.google.com/ccc-cccc-ccc", **running},
        {"id": "evt_d", "platform_uuid": "g_d", "name": "Later [no-rec]", "meeting_url": "https://meet.google.com/ddd-dddd-ddd", "start_time": (NOW + timedelta(days=7)).isoformat(), "end_time": (NOW + timedelta(days=7, hours=1)).isoformat()},
    ]
    assert switched_off_codes(events, {"g_a": False, "g_c": True}, "[no-rec]", NOW) == {"aaa-aaaa-aaa", "bbb-bbbb-bbb"}


def test_a_sync_and_an_invite_for_one_call_send_one_bot(tmp_path):
    # Calendar sync and the Gmail watcher run on different threads; both reading "no bot here" before either creates one is the race the lock closes.
    class SlowAttendee(FakeAttendee):
        def create_bot(self, req):
            time.sleep(0.2)
            return super().create_bot(req)

    attendee = SlowAttendee()
    lock = threading.Lock()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg()), attendee, lock=lock)

    def other_path():
        with lock:
            if "abc-defg-hij" not in {b["meeting_url"][-12:] for b in attendee.active_bots()}:
                attendee.create_bot({"meeting_url": "https://meet.google.com/abc-defg-hij"})

    t = threading.Thread(target=other_path)
    t.start()
    time.sleep(0.05)
    w.poll(NOW)
    t.join()
    assert len(attendee.created) == 1


def test_without_reply_to_the_inviter_is_unknown_and_nothing_is_sent():
    # The body can carry the event title, which anyone can write, so it is never read as the inviter.
    with pytest.raises(NotAnInvite, match="Reply-To"):
        parse_invite(gmail_msg(reply_to=None, html=f"Invited by {INVITER} https://meet.google.com/abc-defg-hij"))


def test_the_link_is_found_in_plain_text_or_the_subject_when_the_html_has_none():
    assert parse_invite(gmail_msg(html="<p>Join</p>", text="Join: meet.google.com/x https://meet.google.com/xyz-abcd-efg")).meeting_url == "https://meet.google.com/xyz-abcd-efg"
    assert parse_invite(gmail_msg(html="<p>Join</p>", subject="Invitation: join https://meet.google.com/xyz-abcd-efg now")).meeting_url == "https://meet.google.com/xyz-abcd-efg"


def test_a_message_without_a_meet_link_is_not_an_invite():
    with pytest.raises(NotAnInvite, match="link"):
        parse_invite(gmail_msg(html="<p>Join from the Meet app</p>", subject="Alex Member is inviting you to a video call"))


RUNNING = {"start_time": (NOW - timedelta(minutes=5)).isoformat(), "end_time": (NOW + timedelta(minutes=55)).isoformat()}


def test_calendar_sync_skips_an_event_whose_call_already_has_a_bot():
    events = [{"id": "evt_now", "meeting_url": "https://meet.google.com/abc-defg-hij", **RUNNING}, {"id": "evt_other", "meeting_url": "https://meet.google.com/zzz-zzzz-zzz", **RUNNING}]
    assert events_already_in_a_call(events, [{"state": "joining", "meeting_url": "https://meet.google.com/abc-defg-hij"}], NOW) == {"evt_now"}


def test_a_scheduled_bot_for_a_later_occurrence_does_not_block_todays():
    # Every occurrence of a recurring meeting shares one Meet link.
    events = [{"id": "evt_today", "meeting_url": "https://meet.google.com/abc-defg-hij", **RUNNING}]
    assert events_already_in_a_call(events, [{"state": "scheduled", "meeting_url": "https://meet.google.com/abc-defg-hij"}], NOW) == set()


def test_a_bot_in_todays_call_does_not_mark_next_weeks_occurrence_live():
    # Incremental sync never revisits an unchanged event, so marking next week's occurrence now would leave it without a bot.
    next_week = {"id": "evt_next", "meeting_url": "https://meet.google.com/abc-defg-hij", "start_time": (NOW + timedelta(days=7)).isoformat(), "end_time": (NOW + timedelta(days=7, hours=1)).isoformat()}
    assert events_already_in_a_call([next_week], [{"state": "joined_recording", "meeting_url": "https://meet.google.com/abc-defg-hij"}], NOW) == set()


class ScopeError(Exception):
    """Shaped like googleapiclient's HttpError for a token without gmail.readonly."""

    def __init__(self):
        super().__init__('<HttpError 403 "Request had insufficient authentication scopes." reason ACCESS_TOKEN_SCOPE_INSUFFICIENT>')
        self.resp = type("Resp", (), {"status": 403})()
        self.content = b'{"error": {"code": 403, "errors": [{"reason": "insufficientPermissions"}], "status": "PERMISSION_DENIED"}}'


class NoScopeGoogle(FakeGoogle):
    def __init__(self, *msgs):
        super().__init__(*msgs)
        self.calls = 0
        self.broken = True

    def gmail_message_ids(self, query):
        self.calls += 1
        if self.broken:
            raise ScopeError()
        return super().gmail_message_ids(query)


def test_a_token_without_gmail_readonly_pauses_the_watcher_for_an_hour_and_logs_once(tmp_path, caplog):
    from recorder_glue import status

    google = NoScopeGoogle(gmail_msg())
    w, _ = watcher(tmp_path, google, FakeAttendee())
    with caplog.at_level("WARNING", logger="recorder_glue.gmail_invites"):
        assert w.poll(NOW) == 0  # no exception: the watch loop keeps running
        assert w.poll(NOW + timedelta(minutes=1)) == 0
        assert google.calls == 1  # backed off instead of asking every minute
        assert w.poll(NOW + timedelta(minutes=61)) == 0 and google.calls == 2
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1
    check = status.check_gmail_watch(w)
    assert not check["ok"] and "gmail.readonly" in check["detail"]
    assert "google_oauth_bootstrap.py" in status.summarize({"gmail_invites": check}, NOW)["checks"]["gmail_invites"]["fix"]
    google.broken = False
    assert w.poll(NOW + timedelta(minutes=122)) == 0 and w.scope_error is None  # the message is two hours old by now
    assert status.check_gmail_watch(w)["ok"]


def test_other_gmail_errors_still_raise_so_the_loop_logs_them(tmp_path):
    class Boom(FakeGoogle):
        def gmail_message_ids(self, query):
            raise RuntimeError("socket closed")

    w, _ = watcher(tmp_path, Boom(), FakeAttendee())
    with pytest.raises(RuntimeError):
        w.poll(NOW)


def test_health_says_when_the_watcher_is_off():
    from recorder_glue import status

    assert status.check_gmail_watch(None) == {"ok": True, "detail": "switched off (GMAIL_INVITE_WATCH=false)"}


def test_watcher_is_on_by_default_and_founders_are_the_admins(monkeypatch):
    from recorder_glue.config import Settings

    monkeypatch.delenv("GMAIL_INVITE_WATCH", raising=False)
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    s = Settings.from_env()
    assert s.gmail_invite_watch
    assert s.admin_emails == ("shivam.kasera@hiredue.com", "rishabh.bagaria@hiredue.com", "sanglap.kundu@hiredue.com")


def test_dry_run_lists_what_it_would_do_without_sending_anything():
    from recorder_glue.gmail_invites import dry_run

    class Google(FakeGoogle):
        def gmail_message_ids(self, query, max_results=50):
            assert "newer_than:30d" in query
            return list(self.msgs)

    google = Google(gmail_msg("fresh"), gmail_msg("old", received=NOW - timedelta(days=3)), gmail_msg("outsider", reply_to="x@example.com"), gmail_msg("drive", subject="Shared with you"))
    rows = {r["message_id"]: r["verdict"] for r in dry_run(google, 30, "hiredue.com", NOW)}
    assert rows["fresh"].startswith("send a bot to https://meet.google.com/abc-defg-hij")
    assert rows["old"].startswith("too old to act on now; on arrival it would send a bot")
    assert rows["outsider"] == "skip: x@example.com is not a hiredue.com address"
    assert rows["drive"].startswith("ignore: subject is not an invitation")


def test_dry_run_cli_insists_on_the_flag():
    from recorder_glue.gmail_invites import main

    with pytest.raises(SystemExit):
        main(["--days", "3"])


DEC_2026_SUBJECT = "Happening now: sam.member@hiredue.com is inviting you to a video call"
DEC_2026_FROM = '"sam.member@hiredue.com (via Google Meet)" <meetings-noreply@google.com>'


def test_inviter_from_subject_and_sender_name_when_there_is_no_reply_to():
    invite = parse_invite(gmail_msg(sender=DEC_2026_FROM, reply_to=None, subject=DEC_2026_SUBJECT))
    assert invite.inviter == "sam.member@hiredue.com"
    assert invite.meeting_url == "https://meet.google.com/abc-defg-hij"


def test_no_reply_to_and_subject_and_sender_disagree_is_refused():
    with pytest.raises(NotAnInvite, match="inviter is unknown"):
        parse_invite(gmail_msg(sender='"ceo@hiredue.com (via Google Meet)" <meetings-noreply@google.com>', reply_to=None, subject=DEC_2026_SUBJECT))


def test_no_reply_to_and_a_display_name_instead_of_an_address_is_refused():
    with pytest.raises(NotAnInvite, match="inviter is unknown"):
        parse_invite(gmail_msg(sender="Alex Member (via Google Meet) <meetings-noreply@google.com>", reply_to=None, subject="Happening now: Alex Member is inviting you to a video call"))


def test_reply_to_still_wins_when_present():
    invite = parse_invite(gmail_msg(sender=DEC_2026_FROM, subject=DEC_2026_SUBJECT, reply_to="alex.member@hiredue.com"))
    assert invite.inviter == "alex.member@hiredue.com"


def test_outside_inviter_from_subject_is_still_skipped(tmp_path):
    attendee = FakeAttendee()
    w, _ = watcher(tmp_path, FakeGoogle(gmail_msg(sender='"x@example.org (via Google Meet)" <meetings-noreply@google.com>', reply_to=None, subject="Happening now: x@example.org is inviting you to a video call")), attendee)
    w.poll(NOW)
    assert attendee.created == []

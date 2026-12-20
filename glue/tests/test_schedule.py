from datetime import datetime, timezone

import pytest

from recorder_glue import dashboard

from test_app import as_user, seeded

JSON = {"Accept": "application/json"}
FORM = {"Accept": "text/html", "Content-Type": "application/x-www-form-urlencoded"}


class FakeGoogle:
    def __init__(self, fail=False):
        self.created = []
        self.fail = fail

    def create_event(self, **spec):
        if self.fail:
            raise RuntimeError("calendar.events scope missing")
        self.created.append(spec)
        return {"id": "evt_new", "link": "https://calendar.google.com/event?eid=x", "meet": "https://meet.google.com/abc-defg-hij"}


def client_with_google(tmp_path, fail=False):
    client, worker = seeded(tmp_path)
    worker.google = FakeGoogle(fail)
    return client, worker


def test_calendar_dialog_fields_build_the_event_in_india_time():
    spec = dashboard.schedule_request({"title": "Design review", "start": "2027-01-05T15:00", "duration": "45", "guests": "a@hiredue.com; guest@example.com", "record": True}, "me@hiredue.com", "recorder@hiredue.com")
    assert spec["start_iso"] == "2027-01-05T15:00:00+05:30" and spec["end_iso"] == "2027-01-05T15:45:00+05:30"
    assert spec["attendees"] == ["me@hiredue.com", "a@hiredue.com", "guest@example.com"] and spec["record"] is True
    assert dashboard.schedule_request({"title": "x", "start": "2027-01-05T15:00", "guests": ["b@hiredue.com"]}, "me@hiredue.com", "r@hiredue.com")["attendees"] == ["me@hiredue.com", "b@hiredue.com"]
    pasted = dashboard.schedule_request({"title": "x", "start": "2027-01-05T15:00", "guests": "Asha Rao <Asha.Rao@hiredue.com>, \"Guest\" <g@example.co.in>; junk"}, "me@hiredue.com", "r@hiredue.com")
    assert pasted["attendees"] == ["me@hiredue.com", "asha.rao@hiredue.com", "g@example.co.in"]


@pytest.mark.parametrize("form, message", [
    ({"title": "x", "start": "2027-01-05T15:00", "guests": "not-an-email"}, "No email address in 'not-an-email'"),
    ({"title": "x", "start": "2027-01-05T15:00", "duration": "half an hour"}, "Duration must be a whole number of minutes"),
    ({"title": "x", "start": "2027-01-05T15:00", "duration": "600"}, "Duration must be between 5 minutes and 8 hours"),
    ({"title": "x", "start": "tomorrow"}, "Pick a date and a start time"),
    ({"title": "x", "start": "2026-12-01T10:00"}, "That start time has already passed"),
])
def test_bad_input_gets_a_sentence(form, message):
    with pytest.raises(ValueError, match=message):
        dashboard.schedule_request(form, "me@hiredue.com", "recorder@hiredue.com", now=datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc))


def test_json_schedule_returns_the_event(tmp_path):
    client, worker = client_with_google(tmp_path)
    r = client.post("/schedule", json={"title": "Design review", "start": "2099-01-05T15:00", "duration": 30, "guests": "a@hiredue.com", "record": False}, headers={**as_user("a@hiredue.com"), **JSON})
    assert r.status_code == 201
    assert r.json() == {"event_id": "evt_new", "start": "2099-01-05T15:00:00+05:30", "end": "2099-01-05T15:30:00+05:30", "html_link": "https://calendar.google.com/event?eid=x", "meet_link": "https://meet.google.com/abc-defg-hij", "record": False, "attendees": ["a@hiredue.com"]}
    assert worker.jobs.overrides() == {"evt_new": False} and ("sync", "") in worker.queued


def test_json_schedule_refusals_are_4xx_or_502_with_a_reason(tmp_path):
    client, worker = client_with_google(tmp_path)
    r = client.post("/schedule", json={"title": "", "start": "2099-01-05T15:00"}, headers={**as_user("a@hiredue.com"), **JSON})
    assert r.status_code == 400 and r.json() == {"detail": "Give the meeting a title"}
    client, worker = client_with_google(tmp_path, fail=True)
    r = client.post("/schedule", json={"title": "x", "start": "2099-01-05T15:00"}, headers={**as_user("a@hiredue.com"), **JSON})
    assert r.status_code == 502 and "calendar.events scope missing" in r.json()["detail"]
    assert client.post("/schedule", json={"title": "x"}, headers=JSON).status_code == 401


def test_a_plain_form_post_redirects_with_a_message(tmp_path):
    client, worker = client_with_google(tmp_path)
    r = client.post("/schedule", data={"title": "Sync", "date": "2099-01-05", "time": "10:30", "minutes": "30", "attendees": "b@hiredue.com", "record": "on"}, headers={**as_user("a@hiredue.com"), **FORM}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/calendar?ok=Invite+sent")
    r = client.post("/schedule", data={"title": "", "back": "/calendar?d=2099-01-05"}, headers={**as_user("a@hiredue.com"), **FORM}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/calendar?d=2099-01-05&err=")


def test_a_form_post_goes_back_to_the_page_in_back_only_when_it_is_on_this_site(tmp_path):
    client, worker = client_with_google(tmp_path)
    form = {"title": "Pricing review", "date": "2099-01-05", "time": "11:30", "minutes": "120", "record": "on", "back": "/calendar?view=week&all=1&fresh=1"}
    r = client.post("/schedule", data=form, headers={**as_user("a@hiredue.com"), **FORM}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/calendar?view=week&all=1&fresh=1&ok=")
    r = client.post("/schedule", data={**form, "back": "https://evil.example/"}, headers={**as_user("a@hiredue.com"), **FORM}, follow_redirects=False)
    assert r.headers["location"].startswith("https://meetings.hiredue.com/calendar?ok=")

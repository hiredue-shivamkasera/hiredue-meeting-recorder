from datetime import datetime, timedelta, timezone

import pytest

from recorder_glue import dashboard
from recorder_glue.access import can_see
from recorder_glue.calendar_sync import Rule, event_key
from recorder_glue.pipeline import doc_values

ADMINS = ("shivam.kasera@hiredue.com",)
NOW = datetime(2026, 10, 16, 6, 0, tzinfo=timezone.utc)


def job(bot_id, title, people, video="vid", doc="https://docs/x", status="done", skipped=None):
    st = {"meta": {"title": title, "date": "2026-10-16", "meeting_url": "https://meet.google.com/a"}, "event": {"people": [{"email": p, "name": p} for p in people]}, "video_id": video, "video_confirmed": "succeeded" if status == "done" else None, "doc": {"link": doc}, "attended": [], "notes_md": "## Summary\n- x"}
    if skipped:
        st["skipped"] = skipped
    return {"bot_id": bot_id, "status": status, "state": st, "created_at": "2026-10-16T06:00:00"}


def test_people_see_only_their_meetings_and_admins_see_all():
    jobs = [job("b1", "Standup", ["a@hiredue.com", "b@hiredue.com"]), job("b2", "Board", ["c@hiredue.com"]), job("b3", "Empty", ["a@hiredue.com"], skipped="nobody joined")]
    assert [m["title"] for m in dashboard.recorded_meetings(jobs, "a@hiredue.com", ADMINS)] == ["Standup"]
    assert [m["title"] for m in dashboard.recorded_meetings(jobs, "shivam.kasera@hiredue.com", ADMINS)] == ["Standup", "Board"]
    assert dashboard.recorded_meetings(jobs, "nobody@hiredue.com", ADMINS) == []
    m = dashboard.recorded_meetings(jobs, "a@hiredue.com", ADMINS)[0]
    assert m["video"] == "https://youtu.be/vid" and m["doc"] == "https://docs/x"  # recordings from before v2 keep their YouTube and Doc links


def test_people_added_on_the_access_panel_see_the_recording():
    jobs = [job("b2", "Board", ["c@hiredue.com"])]
    assert dashboard.recorded_meetings(jobs, "d@hiredue.com", ADMINS) == []
    assert [m["title"] for m in dashboard.recorded_meetings(jobs, "d@hiredue.com", ADMINS, grants={"b2": {"d@hiredue.com"}})] == ["Board"]


def test_outside_guest_on_the_invite_does_not_see_the_recording():
    jobs = [job("b1", "Call", ["a@hiredue.com", "guest@example.com"])]
    assert dashboard.recorded_meetings(jobs, "guest@example.com", ADMINS) == []


def test_upcoming_explains_an_outsider_invite():
    ev = event("Pitch", NOW + timedelta(hours=1), ["founder@startup.io"], key="g7")
    row = dashboard.upcoming_meetings([ev], "shivam.kasera@hiredue.com", ADMINS, "recorder@hiredue.com", {}, NOW)[0]
    assert row["why"] == "no HireDue person on the invite" and not row["will_record"] and not row["can_toggle"]


def event(name, start, people, bots=(), recorder=True, url="https://meet.google.com/a", key="g1"):
    att = [{"email": p} for p in people] + ([{"email": "recorder@hiredue.com"}] if recorder else [])
    return {"id": "evt_" + key, "platform_uuid": key, "name": name, "start_time": start.isoformat(), "end_time": (start + timedelta(minutes=30)).isoformat(), "meeting_url": url, "attendees": att, "bots": [{"state": s} for s in bots], "raw": {"organizer": {"email": people[0]}, "attendees": att, "htmlLink": "https://cal/" + key}}


def test_upcoming_filters_and_explains():
    soon = NOW + timedelta(hours=2)
    events = [
        event("Standup", soon, ["a@hiredue.com"], bots=["scheduled"], key="g1"),
        event("Board", soon, ["c@hiredue.com"], key="g2"),
        event("No link", soon, ["a@hiredue.com"], url="", key="g3"),
        event("Off", soon, ["a@hiredue.com"], key="g4"),
        event("Far", NOW + timedelta(days=20), ["a@hiredue.com"], key="g5"),
    ]
    rows = dashboard.upcoming_meetings(events, "a@hiredue.com", ADMINS, "recorder@hiredue.com", {"g4": False}, NOW)
    by = {r["title"]: r for r in rows}
    assert set(by) == {"Standup", "No link", "Off"}
    assert by["Standup"]["will_record"] and by["Standup"]["why"] == "bot scheduled" and by["Standup"]["can_toggle"]
    assert not by["No link"]["will_record"] and by["No link"]["why"] == "no Google Meet link" and not by["No link"]["can_toggle"]
    assert not by["Off"]["will_record"] and by["Off"]["why"] == "switched off" and by["Off"]["record_switch"] is False
    assert len(dashboard.upcoming_meetings(events, "shivam.kasera@hiredue.com", ADMINS, "recorder@hiredue.com", {}, NOW)) == 4


def test_rule_honours_overrides_and_running_meetings():
    rule = Rule("recorder@hiredue.com", "[no-rec]")
    running = event("Running", NOW - timedelta(minutes=10), ["a@hiredue.com"], key="g9")
    assert rule.wants_bot(running, NOW)  # started 10 minutes ago, ends in 20: join now
    over = event("Over", NOW - timedelta(hours=2), ["a@hiredue.com"], key="g10")
    assert not rule.wants_bot(over, NOW)
    future = event("Future", NOW + timedelta(hours=1), ["a@hiredue.com"], key="g11")
    assert rule.wants_bot(future, NOW) and not rule.wants_bot(future, NOW, {"g11": False}) and rule.wants_bot(future, NOW, {"g11": True})
    assert event_key(future) == "g11"


def test_record_now_builds_an_immediate_bot_shared_with_the_requester():
    req, seed = dashboard.record_now_request("join here https://meet.google.com/abc-defg-hij?authuser=0", "sneha@hiredue.com", "HireDue Recorder", "m")
    assert req["meeting_url"] == "https://meet.google.com/abc-defg-hij" and "join_at" not in req and "calendar_event_id" not in req
    assert req["google_meet_settings"]["use_login"] and req["metadata"]["requested_by"] == "sneha@hiredue.com"
    assert seed["event"]["people"] == [{"email": "sneha@hiredue.com", "name": "Sneha"}]
    with pytest.raises(ValueError):
        dashboard.record_now_request("https://zoom.us/j/1", "x@hiredue.com", "B", "m")


def test_schedule_request_validates_and_adds_the_requester():
    spec = dashboard.schedule_request({"title": "Sync", "date": "2026-10-20", "time": "10:30", "minutes": "45", "attendees": "a@hiredue.com, guest@example.com recorder@hiredue.com", "record": "on"}, "me@hiredue.com", "recorder@hiredue.com")
    assert spec["attendees"] == ["me@hiredue.com", "a@hiredue.com", "guest@example.com"]
    assert spec["start_iso"].startswith("2026-10-20T10:30:00+05:30") and spec["end_iso"].startswith("2026-10-20T11:15:00+05:30") and spec["record"]
    assert not dashboard.schedule_request({"title": "x", "date": "2026-10-20", "time": "10:30"}, "me@hiredue.com", "recorder@hiredue.com")["record"]
    with pytest.raises(ValueError):
        dashboard.schedule_request({"title": "", "date": "2026-10-20", "time": "10:30"}, "me@hiredue.com", "recorder@hiredue.com")


def test_doc_hides_video_link_when_guests_are_invited():
    internal = [{"email": "a@hiredue.com", "name": "A"}]
    mixed = internal + [{"email": "g@example.com", "name": "G"}]
    assert doc_values("T", "2026-10-16", "", [], internal, {}, None, "https://youtu.be/v", "hiredue.com", "https://m/glue")["RECORDING"] == "https://youtu.be/v"
    assert "https://m/glue" in doc_values("T", "2026-10-16", "", [], mixed, {}, None, "https://youtu.be/v", "hiredue.com", "https://m/glue")["RECORDING"]


def test_can_see():
    assert can_see("a@hiredue.com", ["A@hiredue.com"], ADMINS) and can_see("shivam.kasera@hiredue.com", [], ADMINS) and not can_see("b@hiredue.com", ["a@hiredue.com"], ADMINS)


def test_last_recording_says_how_long_ago_and_whether_it_worked():
    jobs = [job("b1", "Standup", ["a@hiredue.com"]), job("b2", "Board", ["a@hiredue.com"], status="failed")]
    jobs[0]["updated_at"] = (NOW - timedelta(hours=2)).isoformat(); jobs[0]["state"]["shared"] = []
    jobs[1]["updated_at"] = (NOW - timedelta(minutes=5)).isoformat(); jobs[1]["last_error"] = "RuntimeError: YouTube refused"
    last = dashboard.last_recording(jobs, "a@hiredue.com", ADMINS, NOW)
    assert last["title"] == "Standup" and last["ago"] == "2 h ago" and last["verdict"] == "delivered: notes, YouTube, Doc" and not last["lit"]
    jobs.reverse()
    last = dashboard.last_recording(jobs, "a@hiredue.com", ADMINS, NOW)
    assert last["title"] == "Board" and last["ago"] == "5 min ago" and last["verdict"].startswith("FAILED") and last["lit"]
    assert dashboard.relative((NOW - timedelta(days=3)).isoformat(), NOW) == "3 d ago" and dashboard.relative(NOW.isoformat(), NOW) == "just now"


def test_meetings_list_and_filters():
    rec = [{"bot_id": "b1", "title": "Standup", "date": "2026-10-15", "people": "A, B", "attended": "A, B", "status": "done", "doc": "", "video": "", "error": "", "meeting_url": "", "date_label": "15 Oct 2026"},
           {"bot_id": "b2", "title": "Board", "date": "2026-08-01", "people": "C", "attended": "", "status": "failed", "doc": "", "video": "", "error": "x", "meeting_url": "", "date_label": "1 Aug 2026"}]
    up = [{"key": "g1", "title": "Design review", "when": "Mon 19 Oct, 10:00", "start_sort": "2026-10-19T10:00:00+05:30", "people": "A, D", "will_record": True, "why": "bot scheduled"}]
    rows = dashboard.all_meetings(rec, up)
    assert [r["title"] for r in rows] == ["Design review", "Standup", "Board"] and rows[0]["kind"] == "upcoming" and rows[2]["status_key"] == "failed"
    assert [r["title"] for r in dashboard.filter_meetings(rows, q="stand", now=NOW)] == ["Standup"]
    assert [r["title"] for r in dashboard.filter_meetings(rows, status="failed", now=NOW)] == ["Board"]
    assert [r["title"] for r in dashboard.filter_meetings(rows, person="d", now=NOW)] == ["Design review"]
    assert [r["title"] for r in dashboard.filter_meetings(rows, days="7", now=NOW)] == ["Design review", "Standup"]
    assert len(dashboard.filter_meetings(rows, days="all", now=NOW)) == 3


def series_event(name, start, series, key, people=("a@hiredue.com",)):
    ev = event(name, start, list(people), key=key)
    ev["raw"]["recurringEventId"] = series
    return ev


def test_upcoming_series_collapse_to_one_row_with_the_next_occurrence():
    # Requirement 10: a daily standup otherwise fills the whole upcoming list with copies of itself.
    events = [series_event("Standup", NOW + timedelta(days=d, hours=1), "s1", f"s1_{d}") for d in range(5)] + [event("Pitch", NOW + timedelta(days=1, hours=3), ["a@hiredue.com"], key="p1")]
    rows = dashboard.upcoming_meetings(events, "a@hiredue.com", ADMINS, "recorder@hiredue.com", {}, NOW)
    grouped = dashboard.group_series(rows)
    assert [(r["title"], r["more"]) for r in grouped] == [("Standup", 4), ("Pitch", 0)]
    assert grouped[0]["key"] == "s1_0" and grouped[0]["cadence"] == "daily" and [o["key"] for o in grouped[0]["occurrences"]] == ["s1_1", "s1_2", "s1_3", "s1_4"]


def test_series_cadence_reads_weekly_from_the_gap():
    events = [series_event("1:1", NOW + timedelta(days=7 * w, hours=1), "s2", f"w{w}") for w in range(3)]
    rows = dashboard.upcoming_meetings(events, "a@hiredue.com", ADMINS, "recorder@hiredue.com", {}, NOW, days=30)
    assert dashboard.group_series(rows)[0]["cadence"] == "weekly"


def rec_job(bot_id, title, start_iso, attended=("A",), people=("a@hiredue.com",), event_id="", skipped=None, duration=1800):
    st = {"meta": {"title": title, "date": start_iso[:10], "start_time": start_iso, "event_id": event_id}, "event": {"people": [{"email": p} for p in people]}, "attended": list(attended), "duration_s": duration}
    if skipped:
        st["skipped"] = skipped
    return {"bot_id": bot_id, "status": "done", "state": st, "created_at": start_iso}


def test_calendar_shows_only_attended_recordings_by_default():
    # Requirement 3: an empty bot visit or a meeting someone else attended would clutter the calendar with blocks nobody can open.
    jobs = [rec_job("b1", "Sync", "2026-10-14T04:30:00+00:00"), rec_job("b2", "Empty", "2026-10-14T06:00:00+00:00", attended=(), skipped="nobody joined"), rec_job("b3", "Board", "2026-10-15T04:30:00+00:00", people=("c@hiredue.com",)), rec_job("b4", "Old", "2026-09-01T04:30:00+00:00")]
    items = dashboard.calendar_items(jobs, [], "a@hiredue.com", ADMINS, "recorder@hiredue.com", datetime(2026, 10, 12).date(), datetime(2026, 10, 19).date(), NOW)
    assert [(i["kind"], i["title"], i["start"], i["end"], i["url"]) for i in items] == [("recorded", "Sync", "2026-10-14T10:00:00+05:30", "2026-10-14T10:30:00+05:30", "/r/b1")]


def test_calendar_can_add_scheduled_and_missed_events():
    jobs = [rec_job("b1", "Sync", "2026-10-15T04:30:00+00:00", event_id="evt_g1")]
    events = [event("Sync", datetime(2026, 10, 15, 4, 30, tzinfo=timezone.utc), ["a@hiredue.com"], key="g1"), event("Missed", NOW - timedelta(hours=3), ["a@hiredue.com"], key="g2"), event("Later", NOW + timedelta(days=1), ["a@hiredue.com"], key="g3")]
    items = dashboard.calendar_items(jobs, events, "a@hiredue.com", ADMINS, "recorder@hiredue.com", datetime(2026, 10, 12).date(), datetime(2026, 10, 19).date(), NOW, include_scheduled=True)
    assert [(i["kind"], i["title"]) for i in items] == [("recorded", "Sync"), ("missed", "Missed"), ("scheduled", "Later")]  # the recorded event is not repeated as a calendar block


def test_has_video_file_agrees_between_list_and_detail():
    # Old recordings have no blob_name yet; both views must treat them as "maybe has a file" or the list and the watch page disagree about the play button.
    for st_extra, expected in (({}, True), ({"blob_name": None}, False), ({"blob_name": "x.mp4"}, True)):
        j = job("b1", "T", ["a@hiredue.com"])
        j["state"].update(st_extra)
        row = dashboard.recorded_meetings([j], "a@hiredue.com", ADMINS)[0]
        detail = dashboard.recording_detail(j, can_manage=True, viewers=[], folder=None, series=[])
        assert row["has_video_file"] == detail["has_video_file"] == expected

from datetime import datetime, timedelta, timezone

from recorder_glue import status


def test_containers_check_names_what_is_down():
    up = [{"name": f"x-{n}-1", "state": "running", "status": "Up 2 hours"} for n in status.EXPECTED_CONTAINERS]
    assert status.check_containers(up)["ok"]
    down = [dict(c, state="exited", status="Exited (1) 3 minutes ago") if "worker" in c["name"] else c for c in up]
    r = status.check_containers(down)
    assert not r["ok"] and "attendee-worker: Exited (1)" in r["detail"]


def test_upcoming_flags_a_meeting_without_a_bot():
    now = datetime(2026, 10, 16, 6, 0, tzinfo=timezone.utc)
    soon = (now + timedelta(hours=2)).isoformat()
    events = [
        {"name": "Standup", "start_time": soon, "meeting_url": "https://meet.google.com/a", "attendees": [{"email": "recorder@hiredue.com"}], "bots": [{"state": "scheduled"}]},
        {"name": "Board", "start_time": soon, "meeting_url": "https://meet.google.com/b", "attendees": [{"email": "recorder@hiredue.com"}], "bots": []},
        {"name": "Not ours", "start_time": soon, "meeting_url": "https://meet.google.com/c", "attendees": [{"email": "x@hiredue.com"}], "bots": []},
        {"name": "Next week", "start_time": (now + timedelta(days=3)).isoformat(), "meeting_url": "https://meet.google.com/d", "attendees": [{"email": "recorder@hiredue.com"}], "bots": []},
        {"name": "Earlier", "start_time": (now - timedelta(minutes=30)).isoformat(), "meeting_url": "https://meet.google.com/e", "attendees": [{"email": "recorder@hiredue.com"}], "bots": [{"state": "ended"}]},
    ]
    r = status.check_upcoming(events, "recorder@hiredue.com", now)
    assert not r["ok"] and len(r["rows"]) == 3 and any("Board: NO BOT" in row for row in r["rows"]) and any("Standup: bot scheduled" in row for row in r["rows"]) and any("Earlier: finished" in row for row in r["rows"])


def test_summary_and_html():
    now = datetime(2026, 10, 16, 6, 0, tzinfo=timezone.utc)
    checks = status.run_checks({"attendee_api": lambda: status.ok("HTTP 200"), "google": lambda: 1 / 0, "recent_jobs": lambda: status.fail("1 failed", rows=["failed: X"])})
    s = status.summarize(checks, now)
    assert not s["ready"] and s["verdict"] == "NOT READY: Google: Drive folder, Doc template, YouTube channel" and s["warnings"] == ["recent_jobs"]
    assert s["failed"] == [status.LABELS["google"]] and checks["google"]["fix"].startswith("Mint the account token")
    assert "ZeroDivisionError" in checks["google"]["detail"]
    page = status.render_html(s)
    assert "NOT READY: Google" in page and "failed: X" in page
    good = status.summarize({"attendee_api": status.ok("HTTP 200")}, now)
    assert good["ready"] and "READY" in status.render_html(good)


def test_models_check():
    assert status.check_models(["gpt-4o-mini-transcribe", "deepseek-v4-flash"], "gpt-4o-mini-transcribe", "deepseek-v4-flash")["ok"]
    assert "deepseek-v4-flash" in status.check_models(["gpt-4o-mini-transcribe"], "gpt-4o-mini-transcribe", "deepseek-v4-flash")["detail"]

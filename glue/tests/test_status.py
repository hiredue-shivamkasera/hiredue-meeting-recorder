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
    assert not s["ready"] and s["verdict"] == "NOT READY: Google (Drive, Docs, YouTube)" and s["warnings"] == ["recent_jobs"]
    assert s["failed"] == ["Google (Drive, Docs, YouTube)"] and checks["google"]["fix"].startswith("Mint the account token")
    assert "ZeroDivisionError" in checks["google"]["detail"]
    page = status.render_html(s)
    assert "NOT READY: Google" in page and "failed: X" in page
    good = status.summarize({"attendee_api": status.ok("HTTP 200")}, now)
    assert good["ready"] and "READY" in status.render_html(good)


def test_models_check():
    asked, clock = [], [0.0]
    check = lambda ask: status.check_models(ask, "vox", "arn:aws:bedrock:x:1:application-inference-profile/abc", clock=lambda: clock[0])  # noqa: E731
    assert check(asked.append) == {"ok": True, "detail": "vox and abc answer"} and len(asked) == 2
    clock[0] = 60.0
    assert check(asked.append)["ok"] and len(asked) == 2  # the page checks every minute; the models are asked every ten

    def refuse(model):
        raise RuntimeError("AccessDeniedException")

    clock[0] = 700.0
    assert not check(refuse)["ok"] and "AccessDenied" in check(refuse)["detail"]
    assert check(asked.append)["ok"] and len(asked) == 4  # a failure is not remembered


def _pp_bot(bot_id, last_event_at, state="post_processing", title="LinkedIn Operations Connect", metadata=None):
    return {"id": bot_id, "state": state, "join_at": "2026-12-21T16:30:00Z", "metadata": metadata or {"title": title}, "events": [{"type": "joined_meeting", "created_at": "2026-12-21T16:29:47Z"}, {"type": "meeting_ended", "created_at": last_event_at}]}


def test_stuck_post_processing_flags_a_bot_an_hour_past_its_last_event():
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    bots = [_pp_bot("bot_old", "2026-12-21T18:00:07Z"), _pp_bot("bot_fresh", "2026-12-22T07:30:00Z"), _pp_bot("bot_live", "2026-12-21T18:00:07Z", state="joined_recording")]
    r = status.check_stuck_post_processing(bots, now)
    assert not r["ok"] and len(r["rows"]) == 1 and "bot_old" in r["rows"][0] and "LinkedIn Operations Connect" in r["rows"][0] and "14.0 h" in r["rows"][0]


def test_stuck_post_processing_ignores_daily_check_bots_and_bots_without_events():
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    canary = _pp_bot("bot_canary", "2026-12-21T18:00:07Z", metadata={"title": "Daily Meet check", "canary": "true"})
    no_events = {"id": "bot_x", "state": "post_processing", "join_at": "2026-12-21T16:30:00Z", "metadata": {}, "events": []}
    assert status.check_stuck_post_processing([canary, no_events], now)["ok"]
    assert status.check_stuck_post_processing([], now)["detail"] == "no bot stuck in post-processing"


def test_stuck_post_processing_makes_health_not_ready_with_a_fix():
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    checks = status.run_checks({"attendee_api": lambda: status.ok("HTTP 200"), "stuck_post_processing": lambda: status.check_stuck_post_processing([_pp_bot("bot_old", "2026-12-21T18:00:07Z")], now)})
    s = status.summarize(checks, now)
    assert not s["ready"] and s["verdict"] == "NOT READY: bots stuck after the call"
    assert "POST_PROCESSING_COMPLETED" in checks["stuck_post_processing"]["fix"] and "Do NOT restart attendee-worker" in checks["stuck_post_processing"]["fix"]

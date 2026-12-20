"""v4: no dashboard, Send recorder in the page headers, cards that arrive as you scroll, inline actions on list rows, the watch page's action labels, caches with explicit invalidation and Server-Timing."""
import re
import threading

import pytest

from recorder_glue import app as app_mod
from tests.test_app import RecordingAttendee, as_user, make_client

ME = as_user("a@hiredue.com")
JSON = {"Accept": "application/json"}


class Attendee(RecordingAttendee):
    def __init__(self):
        super().__init__()
        self.event_calls = 0
        self.created = []

    def calendar_events(self, cal, since=None):
        self.event_calls += 1
        return []

    def active_bots(self):
        return []

    def create_bot(self, req):
        if "zzz" in req["meeting_url"]:
            raise RuntimeError("Attendee is down")
        self.created.append(req)
        return {"id": f"bot_new{len(self.created)}"}


@pytest.fixture
def site(tmp_path):
    client, worker = make_client(tmp_path)
    worker.attendee = Attendee()
    worker.bot_lock = threading.Lock()
    people = {"event": {"people": [{"email": "a@hiredue.com", "name": "Asha Rao"}]}}
    for i in range(30):
        worker.jobs.seed(f"bot_{i:02d}", meta={"title": f"Sync number {i:02d}" if i != 7 else "Acme pilot kickoff", "date": f"2026-11-{i + 1:02d}", "start_time": f"2026-11-{i + 1:02d}T04:30:00Z"}, attended=["Asha Rao"], notes_md="## Summary\n- hi", blob_name=f"bot_{i:02d}.mp4", duration_s=600, **people)
        worker.jobs.mark(f"bot_{i:02d}", "done")
    return client, worker


def articles(html):
    return re.findall(r'<article class="rec" data-row data-bot="([^"]+)"', html)


def test_root_redirects_to_meetings_and_the_dashboard_is_gone(site):
    client, _ = site
    r = client.get("/", headers=ME, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].endswith("/meetings")
    html = client.get("/meetings", headers=ME).text
    assert "Dashboard" not in html


def test_send_recorder_sits_in_the_header_of_meetings_calendar_and_directories(site):
    client, _ = site
    for path in ("/meetings", "/calendar", "/directories"):
        html = client.get(path, headers=ME).text
        assert html.count('href="#send-recorder"') == 1 and 'id="send-recorder"' in html and "data-send-recorder" in html, path


def test_send_recorder_answers_json_to_fetch_and_redirects_a_plain_form(site):
    client, worker = site
    r = client.post("/record-now", json={"meeting_url": "join https://meet.google.com/abc-defg-hij now"}, headers={**ME, **JSON})
    assert r.status_code == 201 and r.json()["bot_id"] == "bot_new1" and r.json()["meeting_url"] == "https://meet.google.com/abc-defg-hij" and "admit it" in r.json()["message"]
    assert worker.jobs.get("bot_new1")["state"]["event"]["people"][0]["email"] == "a@hiredue.com"
    r = client.post("/record-now", json={"meeting_url": "https://zoom.us/j/1"}, headers={**ME, **JSON})
    assert r.status_code == 400 and "not a Google Meet link" in r.json()["detail"]
    r = client.post("/record-now", json={"meeting_url": "https://meet.google.com/zzz-zzzz-zzz"}, headers={**ME, **JSON})
    assert r.status_code == 502 and "Attendee is down" in r.json()["detail"]
    r = client.post("/record-now", data={"meeting_url": "https://meet.google.com/abc-defg-hij", "back": "/calendar"}, headers={**ME, "Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/calendar?ok=Recorder+sent")


def test_meetings_renders_the_first_page_of_cards_and_points_at_the_rest(site):
    client, _ = site
    html = client.get("/meetings", headers=ME).text
    assert len(articles(html)) == app_mod.PAGE_SIZE and articles(html)[0] == "bot_29"
    more = re.search(r'data-more="([^"]+)"', html).group(1).replace("&amp;", "&")
    assert more == "https://meetings.hiredue.com/data/cards?folder=all&q=&offset=24"
    rest = client.get(more.replace("https://meetings.hiredue.com", ""), headers=ME).text
    assert articles(rest) == [f"bot_{i:02d}" for i in range(5, -1, -1)] and "data-more=" not in rest
    assert len(articles(client.get("/meetings?show=all", headers=ME).text)) == 30
    assert 'data-more-fallback' in html  # without JavaScript, Show all loads the rest


def test_thumbnails_reserve_their_space_and_load_lazily(site):
    client, worker = site
    worker.jobs.save_state("bot_29", thumb="thumbs/bot_29.jpg", thumb_v=9)
    html = client.get("/meetings", headers=ME).text
    img = re.search(r'<img src="[^"]*bot_29/thumb\.jpg\?v=9"[^>]*>', html).group(0)
    assert 'loading="lazy"' in img and 'decoding="async"' in img and 'width="640"' in img and 'height="360"' in img


def test_server_side_search_covers_cards_not_yet_on_the_page(site):
    client, _ = site
    html = client.get("/data/cards?folder=all&q=acme&offset=0", headers=ME).text
    assert articles(html) == ["bot_07"] and 'data-matching="1"' in html
    assert articles(client.get("/data/cards?folder=all&q=nothing-like-this", headers=ME).text) == []
    assert client.get("/data/cards?folder=abc", headers=ME).status_code == 400
    assert articles(client.get("/data/cards?folder=all", headers=as_user("stranger@hiredue.com")).text) == []


def test_one_card_can_be_redrawn_on_its_own(site):
    client, _ = site
    assert articles(client.get("/data/cards?bot=bot_03", headers=ME).text) == ["bot_03"]
    assert client.get("/data/cards?bot=bot_03", headers=as_user("stranger@hiredue.com")).status_code == 404


def test_list_rows_carry_download_youtube_and_drive_for_people_who_may_run_them(site):
    client, worker = site
    worker.jobs.add_viewer("bot_29", "viewer@hiredue.com", "a@hiredue.com")
    worker.jobs.save_state("bot_28", video_id="v28", video_confirmed="succeeded", drive_file={"link": "https://drive/x", "public": True}, actions={"youtube": {"status": "done"}, "drive_share": {"status": "done"}})
    worker.jobs.set_action("bot_27", "youtube", status="running")
    worker.jobs.mark("bot_26", "failed", error="boom")
    html = client.get("/data/cards?bot=bot_29", headers=ME).text
    assert 'action="https://meetings.hiredue.com/r/bot_29/actions/youtube" data-row-action' in html and 'action="https://meetings.hiredue.com/r/bot_29/actions/drive_share" data-row-action' in html
    assert 'href="https://meetings.hiredue.com/r/bot_29/download"' in html and 'aria-label="Upload Sync number 29 to Google Drive for sharing"' in html
    viewer = client.get("/data/cards?bot=bot_29", headers=as_user("viewer@hiredue.com")).text
    assert "data-row-action>" not in viewer and "/r/bot_29/download" in viewer  # people added on the Access panel watch and download only
    done = client.get("/data/cards?bot=bot_28", headers=ME).text
    assert 'href="https://youtu.be/v28"' in done and "Uploaded to YouTube" in done and 'data-copy-text="https://drive/x"' in done and "data-row-action>" not in done
    assert "Uploading" in client.get("/data/cards?bot=bot_27", headers=ME).text
    failed = client.get("/data/cards?bot=bot_26", headers=ME).text
    assert 'action="https://meetings.hiredue.com/recordings/bot_26/retry"' in failed and "Retry processing" in failed


def test_watch_page_labels_say_upload_and_uploaded(site):
    client, worker = site
    html = client.get("/r/bot_01", headers=ME).text
    assert "Upload to YouTube" in html and "Upload to Google Drive for sharing" in html and "Open on YouTube" not in html
    worker.jobs.save_state("bot_01", video_id="v1", video_confirmed="succeeded", drive_file={"link": "https://drive/1", "public": True})
    html = client.get("/r/bot_01", headers=ME).text
    assert re.search(r'href="https://youtu.be/v1"[^>]*>.*?Uploaded to YouTube', html, re.S) and "Copy Drive link" in html and 'href="https://drive/1"' in html
    worker.jobs.save_state("bot_02", actions={"youtube": {"status": "failed", "error": "quotaExceeded"}})
    html = client.get("/r/bot_02", headers=ME).text
    assert "quotaExceeded" in html and "use <span class=\"font-medium\">Upload to Google Drive for sharing</span> instead" in html


def test_a_job_write_refreshes_the_cached_listing(site):
    client, worker = site
    assert "Renamed call" not in client.get("/meetings", headers=ME).text
    worker.jobs.save_state("bot_29", meta={"title": "Renamed call", "date": "2026-11-30", "start_time": "2026-11-30T04:30:00Z"})
    assert "Renamed call" in client.get("/meetings", headers=ME).text


def test_memo_is_reused_until_the_next_write(site):
    _, worker = site
    calls = []
    worker.jobs.memo("k", lambda: calls.append(1) or len(calls))
    assert worker.jobs.memo("k", lambda: calls.append(1) or len(calls)) == 1
    worker.jobs.mark("bot_01", "done")
    assert worker.jobs.memo("k", lambda: calls.append(1) or len(calls)) == 2


def test_calendar_events_are_cached_and_dropped_when_the_calendar_changes(site):
    client, worker = site
    client.get("/meetings", headers=ME)
    client.get("/calendar?all=1", headers=ME)
    assert worker.attendee.event_calls == 1
    client.post("/events/evt_1/record", data={"record": "no", "back": "/meetings?tab=upcoming"}, headers=ME, follow_redirects=False)
    client.get("/meetings", headers=ME)
    assert worker.attendee.event_calls == 2
    client.post("/sync", headers=ME)
    client.get("/meetings", headers=ME)
    assert worker.attendee.event_calls == 3


def test_record_switch_returns_to_the_upcoming_tab(site):
    client, _ = site
    r = client.post("/events/evt_1/record", data={"record": "no", "back": "/meetings?tab=upcoming"}, headers={**ME, "Accept": "text/html"}, follow_redirects=False)
    assert r.headers["location"].startswith("https://meetings.hiredue.com/meetings?tab=upcoming&ok=Recording+switched+off")


def test_pages_report_server_timing(site):
    client, _ = site
    for path in ("/meetings", "/directories", "/calendar", "/r/bot_01"):
        timing = client.get(path, headers=ME).headers["server-timing"]
        assert re.search(r"app;dur=\d+\.\d", timing) and "render;dur=" in timing, path
    assert "listing;dur=" in client.get("/meetings", headers=ME).headers["server-timing"]


GUEST = as_user("guest@example.com")


def test_only_hiredue_people_and_founders_may_send_the_recorder_or_create_meetings(site):
    client, worker = site
    r = client.post("/record-now", json={"meeting_url": "https://meet.google.com/abc-defg-hij"}, headers={**GUEST, **JSON})
    assert r.status_code == 403 and worker.attendee.created == []
    r = client.post("/record-now", data={"meeting_url": "https://meet.google.com/abc-defg-hij"}, headers={**GUEST, "Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and "err=Only+HireDue" in r.headers["location"]
    r = client.post("/schedule", json={"title": "x", "start": "2099-01-05T10:00"}, headers={**GUEST, **JSON})
    assert r.status_code == 403
    for path in ("/meetings", "/calendar", "/directories"):
        html = client.get(path, headers=GUEST).text
        assert 'href="#send-recorder"' not in html and 'id="send-recorder"' not in html and "New meeting</a>" not in html and 'id="new-meeting"' not in html, path
    assert 'id="new-meeting"' in client.get("/calendar", headers=ME).text


def test_retry_is_for_people_who_may_manage_the_recording(site):
    client, worker = site
    worker.jobs.mark("bot_05", "failed", error="boom")
    worker.jobs.add_viewer("bot_05", "viewer@hiredue.com", "a@hiredue.com")
    viewer = as_user("viewer@hiredue.com")
    assert "/recordings/bot_05/retry" not in client.get("/data/cards?bot=bot_05", headers=viewer).text
    assert "/recordings/bot_05/retry" not in client.get("/r/bot_05", headers=viewer).text
    assert client.post("/recordings/bot_05/retry", headers=viewer).status_code == 403
    html = client.get("/data/cards?bot=bot_05", headers=ME).text
    assert html.count('data-row-action="retry"') == 2  # list row and card menu, both through the script's disabling submit
    r = client.post("/recordings/bot_05/retry", headers={**ME, **JSON})
    assert r.status_code == 200 and r.json()["status"] == "queued" and ("recording", "bot_05") in worker.queued


def test_sidebar_health_dot_comes_from_the_background_result(site):
    client, worker = site
    assert "health-dot-mini" not in client.get("/meetings", headers=ME).text  # no result yet, no dot, and no live checks on the page
    worker.health_cache = {"ready": False, "verdict": "NOT READY", "warnings": [], "checked_at": "now", "checks": {}, "failed": ["google"]}
    html = client.get("/meetings", headers=ME).text
    assert "health-dot-mini" in html and "bg-red-500" in html


def test_a_fetch_that_began_before_an_invalidation_is_not_cached(site):
    _, worker = site
    epoch = app_mod.events_epoch(worker)
    app_mod._invalidate_events(worker)
    assert app_mod.store_events(worker, epoch, [{"id": "stale"}]) is False and worker.events_cache is None
    assert app_mod.store_events(worker, app_mod.events_epoch(worker), [{"id": "fresh"}]) is True


def test_sync_reuses_its_own_fetch_for_the_events_cache(tmp_path):
    from recorder_glue.app import Worker

    class Fake:
        def __init__(self):
            self.full = 0

        def calendar_events(self, cal, since=None):
            if since is None:
                self.full += 1
                return [{"id": "a", "name": "A", "start_time": "2099-01-01T10:00:00Z"}, {"id": "b", "name": "B", "start_time": "2099-01-02T10:00:00Z"}]
            return [{"id": "b", "name": "B moved", "start_time": "2099-01-03T10:00:00Z"}]

    w = Worker.__new__(Worker)
    w.attendee, w.s, w.events_cache = Fake(), type("S", (), {"attendee_calendar_id": "c"})(), None
    w.refresh_events(list(w.attendee.calendar_events("c")), full=True, epoch=app_mod.events_epoch(w))
    assert w.attendee.full == 1 and [e["id"] for e in w.events_cache[1]] == ["a", "b"]
    w.refresh_events(w.attendee.calendar_events("c", since="x"), full=False, epoch=app_mod.events_epoch(w))
    assert w.attendee.full == 1 and [e["name"] for e in w.events_cache[1]] == ["A", "B moved"]


def test_generation_bumps_are_not_lost_across_threads(site):
    _, worker = site
    start = worker.jobs._gen
    threads = [threading.Thread(target=lambda: [worker.jobs._bump() for _ in range(2000)]) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert worker.jobs._gen == start + 16000

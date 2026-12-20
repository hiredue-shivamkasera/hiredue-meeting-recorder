"""Pages added or reshaped in v3: Meetings as a grid with an Upcoming tab, Directories, the watch page's folder breadcrumbs, recordings without a video, the filmstrip and New meeting on the calendar."""
import re

import pytest

from recorder_glue import app as app_mod
from recorder_glue import views
from recorder_glue.folders import FolderStore
from tests.test_app import RecordingAttendee, as_user, make_client

ME = as_user("a@hiredue.com")
STRANGER = as_user("stranger@hiredue.com")


class ManyFolders(FolderStore):
    """FolderStore with v3's memberships(), so pages can be tested with a recording in several folders before the store itself supports it."""

    def __init__(self, path):
        super().__init__(path)
        self.extra: dict[str, set[int]] = {}

    def memberships(self):
        out = {b: {f} for b, f in self.assignments().items()}
        for b, ids in self.extra.items():
            out.setdefault(b, set()).update(ids)
        return out


class CalendarAttendee(RecordingAttendee):
    def calendar_events(self, cal, since=None):
        return []

    def active_bots(self):
        return []


@pytest.fixture
def site(tmp_path, monkeypatch):
    client, worker = make_client(tmp_path)
    worker.attendee = CalendarAttendee()
    fs = ManyFolders(str(tmp_path / "j.sqlite3"))
    app_mod.app.state.folders = fs
    monkeypatch.setattr(app_mod, "_health", lambda request: {"ready": True, "verdict": "READY", "warnings": [], "checked_at": "now", "checks": {}})
    people = {"event": {"people": [{"email": "a@hiredue.com", "name": "Asha Rao"}, {"email": "b@hiredue.com", "name": "Bilal Khan"}, {"email": "c@hiredue.com", "name": "Chitra Iyer"}]}}
    worker.jobs.seed("bot_1", meta={"title": "Weekly sync", "date": "2026-12-18", "start_time": "2026-12-18T04:30:00Z", "meeting_url": "https://meet.google.com/a"}, attended=["Asha Rao", "Bilal Khan", "Chitra Iyer"], notes_md="## Summary\n- hi", transcript_lines=["[00:00:01] Asha Rao: hi"], blob_name="bot_1.mp4", duration_s=1830, thumb="thumbs/bot_1.jpg", **people)
    worker.jobs.mark("bot_1", "done")
    worker.jobs.seed("bot_2", meta={"title": "Lost video call", "date": "2026-11-02", "start_time": "2026-11-02T04:30:00Z"}, attended=["Asha Rao"], notes_md="## Summary\n- ok", transcript_lines=["[00:00:01] Asha Rao: ok"], blob_name="bot_2.mp4", video_missing=True, duration_s=600, **people)
    worker.jobs.mark("bot_2", "done")
    worker.jobs.seed("bot_9", meta={"title": "Board prep", "date": "2026-12-01"}, event={"people": [{"email": "z@hiredue.com"}]}, attended=["Z"])
    worker.jobs.mark("bot_9", "done")
    return client, worker, fs


def test_old_recordings_links_move_permanently_to_directories(site):
    client, _, _ = site
    r = client.get("/recordings", headers=ME, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "https://meetings.hiredue.com/directories"
    r = client.get("/recordings?folder=7&q=acme&ok=Saved", headers=ME, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "https://meetings.hiredue.com/directories/7?q=acme&ok=Saved"
    r = client.get("/recordings?folder=unfiled", headers=ME, follow_redirects=False)
    assert r.headers["location"] == "https://meetings.hiredue.com/directories/unfiled"
    assert client.get("/directories?folder=unfiled", headers=ME, follow_redirects=False).headers["location"].endswith("/directories/unfiled")


def test_navigation_says_directories_in_the_agreed_order(site):
    client, _, _ = site
    html = client.get("/directories", headers=ME).text
    nav = re.search(r'<nav class="flex flex-1 flex-col gap-1 p-2" aria-label="Main">(.*?)</nav>', html, re.S).group(1)
    labels = re.findall(r'<span class="side-label">([^<]+)</span>', nav)
    assert labels == ["Dashboard", "Meetings", "Directories", "Calendar", "Health"] and "Recordings</span>" not in nav


def test_meetings_opens_on_a_grid_of_recordings_the_viewer_can_open(site):
    client, _, _ = site
    html = client.get("/meetings", headers=ME).text
    assert 'aria-selected="true" data-tab="recorded"' in html and 'id="panel-upcoming" role="tabpanel" aria-labelledby="tab-upcoming" hidden' in html
    assert 'src="https://meetings.hiredue.com/r/bot_1/thumb.jpg"' in html and ">30:30<" in html and "Weekly sync" in html
    assert "Board prep" not in html  # not on that invite
    assert html.index("Weekly sync") < html.index("Lost video call")  # newest first
    assert "Asha, Bilal" in html and "+1" in html
    assert "Weekly sync" not in client.get("/meetings", headers=STRANGER).text


def test_meetings_tab_view_and_search_come_from_the_url(site):
    client, _, _ = site
    up = client.get("/meetings?tab=upcoming", headers=ME).text
    assert 'aria-selected="true" data-tab="upcoming"' in up and 'id="panel-recorded" role="tabpanel" aria-labelledby="tab-recorded" hidden' in up
    assert 'data-lib data-view="list"' in client.get("/meetings?view=list", headers=ME).text
    assert "data-view=" not in re.search(r'<div class="lib"[^>]*>', client.get("/meetings", headers=ME).text).group(0)  # no explicit choice: the browser's remembered one applies
    found = client.get("/meetings?q=lost", headers=ME).text
    assert "Lost video call" in found and "Weekly sync" not in found


def test_a_recording_without_video_says_transcript_only_on_its_card_and_page(site):
    client, _, _ = site
    card = re.search(r'<article class="rec"[^>]*data-bot="bot_2".*?</article>', client.get("/meetings", headers=ME).text, re.S).group(0)
    assert "Transcript only" in card and "Video not available" in card and "/r/bot_2/thumb.jpg" not in card and "Download MP4" not in card
    assert 'href="https://meetings.hiredue.com/r/bot_2"' in card  # it still opens
    page = client.get("/r/bot_2", headers=ME).text
    assert "Video not available — transcript only" in page and "<video" not in page and "/r/bot_2/download" not in page
    assert "Upload to YouTube" not in page and "Copy notes" in page and 'id="panel-transcript"' in page


def test_removed_from_youtube_shows_on_the_watch_page_only(site):
    client, worker, _ = site
    worker.jobs.save_state("bot_1", video_id="yt1", video_confirmed="succeeded", youtube_removed={"at": "2026-12-19", "reason": "rejected"}, actions={"youtube": {"status": "done"}})
    page = client.get("/r/bot_1", headers=ME).text
    assert "Removed from YouTube" in page and "Upload to YouTube again" in page and "https://youtu.be/yt1" not in page
    assert "Removed from YouTube" not in client.get("/meetings", headers=ME).text


def test_watch_page_shows_one_breadcrumb_per_folder(site):
    client, _, fs = site
    clients = fs.create("Clients", None, "a@hiredue.com")
    acme = fs.create("Acme", clients["id"], "a@hiredue.com")
    hiring = fs.create("Hiring", None, "a@hiredue.com")
    fs.assign("bot_1", acme["id"])
    fs.extra["bot_1"] = {hiring["id"]}
    page = client.get("/r/bot_1", headers=ME).text
    crumbs = re.findall(r'<nav aria-label="In folder ([^"]+)">', page)
    assert crumbs == ["Clients / Acme", "Hiring"]
    for f in (clients, acme, hiring):
        assert f'href="https://meetings.hiredue.com/directories/{f["id"]}"' in page
    assert page.count('aria-pressed="true"') == 2  # the picker starts with both folders ticked
    assert "Not in a folder yet" in client.get("/r/bot_2", headers=ME).text


def test_directories_show_a_recording_in_every_folder_it_is_in(site):
    client, _, fs = site
    sales = fs.create("Sales", None, "a@hiredue.com")
    acme = fs.create("Acme", sales["id"], "a@hiredue.com")
    beta = fs.create("Beta", sales["id"], "a@hiredue.com")
    fs.assign("bot_1", acme["id"])
    fs.extra["bot_1"] = {beta["id"]}
    for f in (acme, beta):
        assert "Weekly sync" in client.get(f"/directories/{f['id']}", headers=ME).text
    top = client.get(f"/directories/{sales['id']}", headers=ME).text
    assert "No recordings in Sales itself" in top and 'data-bot="bot_1"' not in top
    assert ">1 recording<" in top  # each subfolder tile
    root = client.get("/directories", headers=ME).text
    assert re.search(rf'href="https://meetings.hiredue.com/directories/{sales["id"]}" data-tree-link>.*?<span class="count">1</span>', root, re.S)  # counted once for Sales, though it sits in two of its subfolders
    unfiled = client.get("/directories/unfiled", headers=ME).text
    assert "Lost video call" in unfiled and "Weekly sync" not in unfiled


def test_directories_hide_what_the_viewer_cannot_open(site):
    client, worker, fs = site
    sales = fs.create("Sales", None, "a@hiredue.com")
    fs.assign("bot_9", sales["id"])
    mine = client.get(f"/directories/{sales['id']}", headers=ME).text
    assert "Board prep" not in mine and "It also holds recordings you can" in mine and "It holds recordings you can" in mine
    assert "1 recording" not in mine  # a non-founder learns that something is there, not how much
    assert "Board prep" in client.get(f"/directories/{sales['id']}", headers=as_user("shivam.kasera@hiredue.com")).text
    assert client.get("/directories/999", headers=ME).status_code == 404
    assert client.get("/directories/abc", headers=ME).status_code == 404
    assert "Weekly sync" not in client.get("/directories", headers=STRANGER).text


def test_filmstrip_draws_frames_from_one_sprite(site):
    client, worker, _ = site
    worker.jobs.save_state("bot_1", strip={"interval_s": 20, "cols": 10, "rows": 10, "count": 92, "tile_w": 160, "tile_h": 90})
    page = client.get("/r/bot_1", headers=ME).text
    assert "--strip: url('https://meetings.hiredue.com/r/bot_1/strip.jpg')" in page
    assert page.count('data-frame="') == 92 and 'data-seek="20" data-frame="1" style="background-position: -128px -0px"' in page
    assert 'data-frame="10" style="background-position: -0px -72px"' in page
    worker.jobs.save_state("bot_2", strip={"interval_s": 20, "cols": 10, "rows": 1, "count": 5, "tile_w": 160, "tile_h": 90})
    assert "data-strip" not in client.get("/r/bot_2", headers=ME).text  # no video, nothing to seek


def test_calendar_offers_new_meeting_that_posts_to_schedule(site):
    client, _, _ = site
    html = client.get("/calendar?d=2026-12-18", headers=ME).text
    assert 'id="new-meeting"' in html and 'action="https://meetings.hiredue.com/schedule"' in html and "data-new-meeting-form" in html
    assert 'data-slot-day="2026-12-14"' in html and "data-week-body" in html
    for m in (15, 30, 45, 60, 90, 120, 180):
        assert f'<option value="{m}"' in html
    assert '<input type="hidden" name="back" value="/calendar?view=week&amp;all=1&amp;fresh=1">' in html
    assert 'name="record" checked' in html
    assert 'data-slot-date="2026-12-01"' in client.get("/calendar?view=month&d=2026-12-01", headers=ME).text


def test_schedule_sends_the_calendar_dialog_back_to_its_week(site, monkeypatch):
    client, worker, _ = site
    made = []

    class FakeGoogle:
        def create_event(self, **spec):
            made.append(spec)
            return {"id": "evt_new"}

    monkeypatch.setattr(type(worker), "google", property(lambda self: FakeGoogle()), raising=False)
    form = {"title": "Pricing review", "date": "2026-12-21", "time": "11:30", "minutes": "120", "attendees": "", "record": "on", "back": "/calendar?view=week&all=1&fresh=1"}
    r = client.post("/schedule", data=form, headers={**ME, "Origin": "https://meetings.hiredue.com"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/calendar?view=week&all=1&fresh=1&ok=")
    assert made and made[0]["summary"] == "Pricing review"
    r = client.post("/schedule", data={**form, "back": "https://evil.example/"}, headers={**ME, "Origin": "https://meetings.hiredue.com"}, follow_redirects=False)
    assert r.headers["location"].startswith("https://meetings.hiredue.com/?ok=")


def test_new_pages_have_no_inline_script(site):
    client, _, _ = site
    for path in ("/meetings", "/meetings?tab=upcoming", "/directories", "/directories/unfiled", "/r/bot_2"):
        html = client.get(path, headers=ME).text
        assert not re.search(r"<script(?![^>]*(src=|application/json))", html), path
        assert not re.search(r"\son[a-z]+=\"", html), path


def test_view_helpers_for_folders_and_media():
    opts = views.folder_options([{"id": 1, "name": "Sales", "parent_id": None, "count": 0, "children": [{"id": 2, "name": "Acme", "parent_id": 1, "count": 1, "children": []}, {"id": 3, "name": "Beta", "parent_id": 1, "count": 1, "children": []}]}])
    assert views.folder_paths(opts, {3, 2, 99}) == [[{"id": 1, "name": "Sales"}, {"id": 2, "name": "Acme"}], [{"id": 1, "name": "Sales"}, {"id": 3, "name": "Beta"}]]
    counts = views.deep_counts(opts, {"r1": {2, 3}, "r2": {2}, "hidden": {2}}, {"r1", "r2"})
    assert counts == {1: 2, 2: 2, 3: 1}
    nav = views.folder_nav(opts, counts, 3)
    assert nav[0]["open"] and [k["name"] for k in nav[0]["kids"]] == ["Acme", "Beta"] and nav[0]["kids"][1]["current"]
    assert views.media({"blob_name": "x.mp4", "thumb": "t.jpg"}, "b")["thumb_url"] == "/r/b/thumb.jpg"
    assert not views.media({"blob_name": "x.mp4", "video_missing": True}, "b")["has_video"] and not views.media({"blob_name": None}, "b")["has_video"]
    assert views.media({}, "b")["has_video"]  # recordings from before v2 may well have a file
    rows = [{"bot_id": "a", "series_id": ""}, {"bot_id": "b", "series_id": ""}, {"bot_id": "me", "series_id": ""}]
    assert [r["reason"] for r in views.up_next("me", "", {5, 6}, rows, {"b": {6}}, limit=2)] == ["folder", "recent"]


def test_filmstrip_stops_at_the_end_of_the_video():
    s = views.filmstrip({"interval_s": 30, "cols": 5, "count": 10, "tile_w": 160, "tile_h": 90}, "/r/b/strip.jpg", duration_s=95)
    assert [f["t"] for f in s["frames"]] == [0, 30, 60, 90] and s["w"] == 128 and s["h"] == 72 and s["sheet_w"] == 640 and s["sheet_h"] == 144
    assert views.filmstrip(None, "x") is None and views.filmstrip({"interval_s": 0, "cols": 1, "count": 1}, "x") is None

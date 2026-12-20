from recorder_glue import library

from test_app import as_user, seeded


def row(bot, title, start, people=("A",), **extra):
    return {"bot_id": bot, "title": title, "start_time": start, "created_at": "", "date": start[:10], "date_label": start[:10], "people_names": list(people), "people": "", "attended": ", ".join(people), "has_video_file": True, "series_id": "", **extra}


ROWS = [row("b1", "Board prep", "2026-12-01T10:00:00Z", ("Rishabh",)), row("b2", "acme call", "2026-12-10T10:00:00Z", ("Sanglap", "Guest")), row("b3", "Weekly", "2026-11-01T10:00:00Z")]


def test_sorts_newest_oldest_and_by_title():
    assert [i["bot_id"] for i in library.library_items(ROWS, {})] == ["b2", "b1", "b3"]
    assert [i["bot_id"] for i in library.library_items(ROWS, {}, sort="oldest")] == ["b3", "b1", "b2"]
    assert [i["bot_id"] for i in library.library_items(ROWS, {}, sort="title")] == ["b2", "b1", "b3"]  # acme, Board, Weekly: case does not matter


def test_filters_by_folder_unfiled_and_search():
    m = {"b1": {7}, "b2": {7, 9}}
    assert [i["bot_id"] for i in library.library_items(ROWS, m, folder=9)] == ["b2"]
    assert [i["bot_id"] for i in library.library_items(ROWS, m, folder=7)] == ["b2", "b1"]
    assert [i["bot_id"] for i in library.library_items(ROWS, m, folder="unfiled")] == ["b3"]
    assert [i["bot_id"] for i in library.library_items(ROWS, m, q="SANGLAP")] == ["b2"]
    assert [i["bot_id"] for i in library.library_items(ROWS, m, q="2026-11")] == ["b3"]
    assert library.library_items(ROWS, m, folder=9)[0]["folder_ids"] == [7, 9]


def test_data_library_returns_only_what_the_viewer_can_open(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.seed("bot_9", meta={"title": "Board prep", "date": "2026-12-01", "start_time": "2026-12-01T10:00:00Z"}, event={"people": [{"email": "z@hiredue.com"}]}, attended=["Z"])
    worker.jobs.save_state("bot_1", thumb="thumbs/bot_1.jpg", thumb_v=5, video_id="v1", video_confirmed="succeeded", youtube_removed={"at": "x", "reason": "gone", "video_id": "v1"})
    me = as_user("a@hiredue.com")
    body = client.get("/data/library", headers=me).json()
    assert body["count"] == 1
    item = body["items"][0]
    assert item == {"bot_id": "bot_1", "url": "/r/bot_1", "title": "Weekly sync", "start_time": "2026-12-18T04:30:00Z", "date": "2026-12-18", "date_label": "Fri 18 Dec 2026", "duration_s": 1800, "people": ["A"], "folder_ids": [], "thumb_url": "/r/bot_1/thumb.jpg?v=5", "has_video": True, "youtube_removed": True, "series_id": "s1", "status": "done", "has_notes": True}
    assert {i["bot_id"] for i in client.get("/data/library", headers=as_user("shivam.kasera@hiredue.com")).json()["items"]} == {"bot_1", "bot_9"}
    assert client.get("/data/library", headers=as_user("stranger@hiredue.com")).json() == {"items": [], "count": 0}


def test_data_library_folder_argument(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    f = client.post("/data/folders", json={"name": "Sales"}, headers=me).json()
    client.post("/data/recordings/bot_1/folders", json={"folder_id": f["id"]}, headers=me)
    assert [i["bot_id"] for i in client.get(f"/data/library?folder={f['id']}", headers=me).json()["items"]] == ["bot_1"]
    assert client.get("/data/library?folder=unfiled", headers=me).json()["count"] == 0
    assert client.get("/data/library?folder=999", headers=me).status_code == 404
    assert client.get("/data/library?folder=abc", headers=me).status_code == 400
    assert client.get("/data/library?sort=bogus&q=weekly", headers=me).json()["count"] == 1


def test_the_page_helper_and_the_json_route_agree(tmp_path):
    from starlette.requests import Request

    from recorder_glue import app as app_mod

    client, worker = seeded(tmp_path)
    scope = {"type": "http", "app": app_mod.app, "headers": [(b"cf-access-authenticated-user-email", b"a@hiredue.com")], "query_string": b"", "method": "GET", "path": "/"}
    assert app_mod.library_for(Request(scope), "a@hiredue.com") == client.get("/data/library", headers=as_user("a@hiredue.com")).json()["items"]
    assert app_mod.visible_ids(Request(scope), "a@hiredue.com") == {"bot_1"}

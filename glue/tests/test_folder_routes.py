"""The multi-folder JSON routes the v3 watch page and Directories use."""
from test_app import as_user, get_followed, seeded

HTML = {"Accept": "text/html", "Content-Type": "application/x-www-form-urlencoded"}


def folders(client, who, *names_and_parents):
    made = {}
    for name, parent in names_and_parents:
        made[name] = client.post("/data/folders", json={"name": name, "parent_id": made[parent]["id"] if parent else None}, headers=who).json()
    return made


def test_add_list_and_remove_folders_on_a_recording(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    f = folders(client, me, ("Clients", None), ("Acme", "Clients"), ("Hiring", None))
    assert client.get("/data/recordings/bot_1/folders", headers=me).json() == {"folders": []}
    assert client.post("/data/recordings/bot_1/folders", json={"folder_id": f["Hiring"]["id"]}, headers=me).status_code == 200
    r = client.post("/data/recordings/bot_1/folders", json={"folder_id": f["Acme"]["id"]}, headers=me).json()
    assert [x["name"] for x in r["folders"]] == ["Acme", "Hiring"]
    assert [p["name"] for p in r["folders"][0]["path"]] == ["Clients", "Acme"]
    detail = client.get("/data/recordings/bot_1", headers=me).json()
    assert [x["id"] for x in detail["folders"]] == [f["Acme"]["id"], f["Hiring"]["id"]] and detail["folder"]["name"] == "Acme"
    assert client.delete(f"/data/recordings/bot_1/folders/{f['Acme']['id']}", headers=me).json()["folders"][0]["name"] == "Hiring"
    assert client.delete(f"/data/recordings/bot_1/folders/{f['Acme']['id']}", headers=me).status_code == 200  # already out: nothing to do, not an error


def test_folder_membership_routes_refuse_bad_input(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    assert client.post("/data/recordings/bot_1/folders", json={"folder_id": 999}, headers=me).status_code == 404
    assert client.post("/data/recordings/bot_1/folders", json={"folder_id": "abc"}, headers=me).status_code == 400
    assert client.post("/data/recordings/bot_1/folders", json={}, headers=me).status_code == 400


def test_folder_membership_routes_are_404_to_someone_who_cannot_open_the_recording(tmp_path):
    client, worker = seeded(tmp_path)
    f = folders(client, as_user("a@hiredue.com"), ("Sales", None))
    stranger = as_user("stranger@hiredue.com")
    assert client.get("/data/recordings/bot_1/folders", headers=stranger).status_code == 404
    assert client.post("/data/recordings/bot_1/folders", json={"folder_id": f["Sales"]["id"]}, headers=stranger).status_code == 404
    assert client.delete(f"/data/recordings/bot_1/folders/{f['Sales']['id']}", headers=stranger).status_code == 404
    assert client.post(f"/data/recordings/bot_1/folders/{f['Sales']['id']}/remove", headers=stranger).status_code == 404


def test_plain_forms_add_and_remove_and_land_back_on_the_watch_page(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    f = folders(client, me, ("Sales", None))
    r = client.post("/data/recordings/bot_1/folders", data={"folder_id": str(f["Sales"]["id"])}, headers={**me, **HTML}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://meetings.hiredue.com/r/bot_1?ok=")
    r = client.post(f"/data/recordings/bot_1/folders/{f['Sales']['id']}/remove", data={}, headers={**me, **HTML}, follow_redirects=False)
    assert r.status_code == 303 and client.get("/data/recordings/bot_1/folders", headers=me).json() == {"folders": []}


def test_the_v2_move_route_adds_and_null_unfiles(tmp_path):
    # Replacing would silently drop folders someone filed the recording in from the v3 page.
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    f = folders(client, me, ("A", None), ("B", None), ("C", None))
    for name in ("A", "B"):
        client.post("/data/recordings/bot_1/folders", json={"folder_id": f[name]["id"]}, headers=me)
    r = client.post("/data/recordings/bot_1/folder", json={"folder_id": f["C"]["id"]}, headers=me).json()
    assert [x["name"] for x in r["folders"]] == ["A", "B", "C"]
    assert client.post("/data/recordings/bot_1/folder", json={"folder_id": None}, headers=me).json()["folders"] == []


def test_people_added_on_the_access_panel_cannot_file_the_recording(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    f = folders(client, me, ("A", None))
    client.post("/data/recordings/bot_1/access", json={"email": "c@hiredue.com"}, headers=me)
    watcher = as_user("c@hiredue.com")
    assert client.get("/data/recordings/bot_1/folders", headers=watcher).status_code == 200
    assert client.post("/data/recordings/bot_1/folders", json={"folder_id": f["A"]["id"]}, headers=watcher).status_code == 403
    assert client.post("/data/recordings/bot_1/folder", json={"folder_id": f["A"]["id"]}, headers=watcher).status_code == 403
    client.post("/data/recordings/bot_1/folders", json={"folder_id": f["A"]["id"]}, headers=me)
    assert client.delete(f"/data/recordings/bot_1/folders/{f['A']['id']}", headers=watcher).status_code == 403
    assert client.post(f"/data/recordings/bot_1/folders/{f['A']['id']}/remove", headers=watcher).status_code == 403


def test_one_recording_in_two_folders_shows_in_both(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    f = folders(client, me, ("A", None), ("B", None))
    for name in ("A", "B"):
        client.post("/data/recordings/bot_1/folders", json={"folder_id": f[name]["id"]}, headers=me)
    for name in ("A", "B"):
        assert [r["bot_id"] for r in client.get(f"/data/folders/{f[name]['id']}/recordings", headers=me).json()] == ["bot_1"]
    assert {n["name"]: n["count"] for n in client.get("/data/folders", headers=me).json()["tree"]} == {"A": 1, "B": 1}
    assert "Weekly sync" in get_followed(client, f"/recordings?folder={f['B']['id']}", me).text
    assert client.delete(f"/data/folders/{f['A']['id']}", headers=me).status_code == 400

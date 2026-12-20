import pytest

from recorder_glue.folders import FolderError, FolderStore


@pytest.fixture
def fs(tmp_path):
    return FolderStore(str(tmp_path / "j.sqlite3"))


def test_create_nest_and_list_as_a_tree(fs):
    sales = fs.create("Sales", None, by="a@hiredue.com")
    acme = fs.create("Acme", sales["id"], by="a@hiredue.com")
    fs.create("Hiring", None, by="a@hiredue.com")
    tree = fs.tree()
    assert [f["name"] for f in tree] == ["Hiring", "Sales"]
    assert tree[1]["children"][0]["id"] == acme["id"] and tree[1]["children"][0]["parent_id"] == sales["id"]


def test_moving_a_folder_inside_its_own_subtree_is_refused(fs):
    # A cycle would make the tree walk loop forever and hide the folders from the sidebar.
    a = fs.create("A", None, by="x")
    b = fs.create("B", a["id"], by="x")
    c = fs.create("C", b["id"], by="x")
    with pytest.raises(FolderError):
        fs.move(a["id"], c["id"])
    with pytest.raises(FolderError):
        fs.move(a["id"], a["id"])
    fs.move(c["id"], None)
    assert {f["name"] for f in fs.tree()} == {"A", "C"}


def test_rename_rejects_empty_names(fs):
    a = fs.create("A", None, by="x")
    fs.rename(a["id"], "  Board  ")
    assert fs.get(a["id"])["name"] == "Board"
    with pytest.raises(FolderError):
        fs.rename(a["id"], "   ")


def test_delete_only_when_empty(fs):
    # Deleting a folder with recordings in it would silently unfile them; deleting one with subfolders would orphan them.
    a = fs.create("A", None, by="x")
    b = fs.create("B", a["id"], by="x")
    fs.assign("bot_1", b["id"])
    with pytest.raises(FolderError):
        fs.delete(a["id"])
    with pytest.raises(FolderError):
        fs.delete(b["id"])
    fs.assign("bot_1", None)
    fs.delete(b["id"])
    fs.delete(a["id"])
    assert fs.tree() == []


def test_assign_replaces_every_folder_with_one(fs):
    # v2's "Move to folder" route still calls assign; it must keep meaning "only here" so the old UI does not leave copies behind.
    a, b, c = fs.create("A", None, by="x"), fs.create("B", None, by="x"), fs.create("C", None, by="x")
    fs.add("bot_1", a["id"])
    fs.add("bot_1", b["id"])
    fs.assign("bot_1", c["id"])
    assert [f["id"] for f in fs.folders_of("bot_1")] == [c["id"]]
    fs.assign("bot_1", None)
    assert fs.folders_of("bot_1") == [] and fs.folder_of("bot_1") is None


def test_a_recording_can_sit_in_several_folders(fs):
    clients = fs.create("Clients", None, by="x")
    acme = fs.create("Acme", clients["id"], by="x")
    hiring = fs.create("Hiring", None, by="x")
    fs.add("bot_1", hiring["id"], by="a@hiredue.com")
    fs.add("bot_1", acme["id"], by="a@hiredue.com")
    fs.add("bot_1", acme["id"], by="b@hiredue.com")  # twice is still once
    got = fs.folders_of("bot_1")
    assert [f["name"] for f in got] == ["Acme", "Hiring"]  # sorted by path: Clients / Acme before Hiring
    assert got[0]["path"] == [{"id": clients["id"], "name": "Clients"}, {"id": acme["id"], "name": "Acme"}]
    assert got[1]["path"] == [{"id": hiring["id"], "name": "Hiring"}]
    assert fs.memberships() == {"bot_1": {acme["id"], hiring["id"]}}
    assert fs.recordings_in(acme["id"], {"bot_1"}) == ["bot_1"] and fs.recordings_in(hiring["id"], {"bot_1"}) == ["bot_1"]
    counts = {f["name"]: f["count"] for f in fs.tree({"bot_1"})}
    assert counts == {"Clients": 0, "Hiring": 1}


def test_removing_from_one_folder_keeps_the_others(fs):
    a, b = fs.create("A", None, by="x"), fs.create("B", None, by="x")
    fs.add("bot_1", a["id"])
    fs.add("bot_1", b["id"])
    assert fs.remove("bot_1", a["id"]) and not fs.remove("bot_1", a["id"])
    assert [f["id"] for f in fs.folders_of("bot_1")] == [b["id"]]
    fs.delete(a["id"])
    with pytest.raises(FolderError):
        fs.delete(b["id"])


def test_v2_folders_are_copied_once_and_the_old_table_is_kept(tmp_path):
    import sqlite3

    db = str(tmp_path / "old.sqlite3")
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE folders (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, parent_id INTEGER REFERENCES folders(id), created_by TEXT, created_at TEXT NOT NULL)")
        c.execute("CREATE TABLE recording_folder (bot_id TEXT PRIMARY KEY, folder_id INTEGER NOT NULL REFERENCES folders(id))")
        c.execute("INSERT INTO folders VALUES (1, 'Sales', NULL, 'x', '2026-12-01')")
        c.execute("INSERT INTO recording_folder VALUES ('bot_1', 1), ('bot_2', 1), ('bot_ghost', 42)")
    fs = FolderStore(db)
    assert fs.memberships() == {"bot_1": {1}, "bot_2": {1}}  # a row pointing at a folder that no longer exists is dropped
    fs.remove("bot_2", 1)
    assert FolderStore(db).memberships() == {"bot_1": {1}}  # a restart must not bring bot_2 back from the old table
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM recording_folder").fetchone()[0] == 3


def test_folder_lists_only_recordings_the_viewer_can_see(fs):
    a = fs.create("A", None, by="x")
    fs.add("bot_1", a["id"])
    fs.add("bot_2", a["id"])
    assert fs.recordings_in(a["id"], {"bot_2"}) == ["bot_2"]
    assert fs.tree({"bot_2"})[0]["count"] == 1 and fs.tree({"bot_2"})[0]["total"] == 2  # total says the folder is not empty even when bot_1 is hidden


def test_unknown_folder_raises_keyerror(fs):
    with pytest.raises(KeyError):
        fs.rename(999, "x")
    with pytest.raises(KeyError):
        fs.assign("bot_1", 999)
    with pytest.raises(KeyError):
        fs.add("bot_1", 999)
    with pytest.raises(KeyError):
        fs.create("x", 999, by="x")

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


def test_a_recording_lives_in_at_most_one_folder(fs):
    a = fs.create("A", None, by="x")
    b = fs.create("B", None, by="x")
    fs.assign("bot_1", a["id"])
    fs.assign("bot_1", b["id"])
    assert fs.folder_of("bot_1")["id"] == b["id"]
    assert fs.recordings_in(a["id"], {"bot_1"}) == [] and fs.recordings_in(b["id"], {"bot_1"}) == ["bot_1"]


def test_assignments_map_each_filed_recording_to_its_one_folder(fs):
    a, b = fs.create("A", None, by="x"), fs.create("B", None, by="x")
    fs.assign("bot_1", a["id"])
    fs.assign("bot_1", b["id"])
    fs.assign("bot_2", a["id"])
    fs.assign("bot_2", None)
    assert fs.assignments() == {"bot_1": b["id"]}


def test_folder_lists_only_recordings_the_viewer_can_see(fs):
    a = fs.create("A", None, by="x")
    fs.assign("bot_1", a["id"])
    fs.assign("bot_2", a["id"])
    assert fs.recordings_in(a["id"], {"bot_2"}) == ["bot_2"]
    assert fs.tree({"bot_2"})[0]["count"] == 1 and fs.tree({"bot_2"})[0]["total"] == 2  # total says the folder is not empty even when bot_1 is hidden


def test_unknown_folder_raises_keyerror(fs):
    with pytest.raises(KeyError):
        fs.rename(999, "x")
    with pytest.raises(KeyError):
        fs.assign("bot_1", 999)
    with pytest.raises(KeyError):
        fs.create("x", 999, by="x")

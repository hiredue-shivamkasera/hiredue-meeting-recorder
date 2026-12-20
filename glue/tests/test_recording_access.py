import pytest

from recorder_glue.access import RecordingAccess, can_view_recording, default_viewers
from recorder_glue.jobs import JobStore

ADMINS = ("shivam.kasera@hiredue.com",)
STATE = {"event": {"people": [{"email": "a@hiredue.com"}, {"email": "guest@example.com"}, {"email": "b@hiredue.com"}]}}


@pytest.fixture
def acc(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    jobs.seed("bot_1", **STATE)
    return RecordingAccess(jobs, ADMINS, "hiredue.com")


def test_default_viewers_are_founders_and_hiredue_people_on_the_invite():
    # Outside guests are on the invite but cannot sign in to the site, and the Cloudflare gate is not the only line: they never get a default grant.
    assert default_viewers(STATE, ADMINS, "hiredue.com") == ["shivam.kasera@hiredue.com", "a@hiredue.com", "b@hiredue.com"]


def test_someone_not_on_the_invite_sees_nothing_until_added(acc):
    assert not acc.can_view("c@hiredue.com", "bot_1")
    acc.add("bot_1", "C@HireDue.com", by="a@hiredue.com")
    assert acc.can_view("c@hiredue.com", "bot_1")
    assert not acc.can_manage("c@hiredue.com", "bot_1")  # added people watch; they do not hand out access further
    acc.remove("bot_1", "c@hiredue.com")
    assert not acc.can_view("c@hiredue.com", "bot_1")


def test_founders_and_invitees_may_manage(acc):
    assert acc.can_manage("shivam.kasera@hiredue.com", "bot_1") and acc.can_manage("a@hiredue.com", "bot_1")


def test_default_viewers_cannot_be_removed(acc):
    # Removing an invitee from the panel would not stop the next page load from granting them again, so the store refuses rather than pretend it worked.
    with pytest.raises(ValueError):
        acc.remove("bot_1", "a@hiredue.com")


def test_unknown_recording_is_invisible_even_to_founders(acc):
    assert not acc.can_view("shivam.kasera@hiredue.com", "bot_missing")


def test_panel_marks_where_each_viewer_came_from(acc):
    acc.add("bot_1", "c@hiredue.com", by="a@hiredue.com")
    rows = {r["email"]: r for r in acc.panel("bot_1")}
    assert rows["shivam.kasera@hiredue.com"]["source"] == "founder" and not rows["shivam.kasera@hiredue.com"]["removable"]
    assert rows["a@hiredue.com"]["source"] == "invite" and rows["c@hiredue.com"]["source"] == "added" and rows["c@hiredue.com"]["removable"] and rows["c@hiredue.com"]["added_by"] == "a@hiredue.com"
    assert "guest@example.com" not in rows


def test_adding_rejects_something_that_is_not_an_email(acc):
    with pytest.raises(ValueError):
        acc.add("bot_1", "not an email", by="a@hiredue.com")


def test_pure_check_uses_explicit_grants():
    assert can_view_recording("c@hiredue.com", STATE, {"c@hiredue.com"}, ADMINS, "hiredue.com")
    assert not can_view_recording("guest@example.com", STATE, set(), ADMINS, "hiredue.com")


def test_access_panel_only_takes_hiredue_addresses(acc):
    # The site sits behind a HireDue-only sign-in, so an outside address on the panel could never open the recording and would only mislead whoever added it.
    with pytest.raises(ValueError, match="hiredue.com"):
        acc.add("bot_1", "friend@gmail.com", by="a@hiredue.com")

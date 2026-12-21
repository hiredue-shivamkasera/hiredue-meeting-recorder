"""v10: the pages inside the admin panel (admin.hiredue.com/meeting-recorder frames them), and the Access panel's 'Everyone at HireDue' switch."""
import re

from recorder_glue import app as app_mod
from recorder_glue.access import everyone_grant
from recorder_glue.config import Settings
from tests.test_app import as_user, seeded

HTML = {"Accept": "text/html"}
STRANGER = "stranger@hiredue.com"  # HireDue, not on bot_1's invite, not a founder
INVITEE = "a@hiredue.com"  # on bot_1's invite


def everyone(client, on, who=INVITEE, json=True):
    if json:
        return client.post("/data/recordings/bot_1/access/everyone", json={"on": on}, headers={**as_user(who), "Accept": "application/json"})
    return client.post("/data/recordings/bot_1/access/everyone", data={"on": "1" if on else "0", "back": "/r/bot_1#access"}, headers={**as_user(who), **HTML}, follow_redirects=False)


# Everyone at HireDue.

def test_everyone_switch_opens_a_recording_to_every_hiredue_account_and_closes_it_again(tmp_path):
    client, worker = seeded(tmp_path)
    assert client.get("/r/bot_1", headers={**as_user(STRANGER), **HTML}).status_code == 404
    r = everyone(client, True)
    assert r.status_code == 200 and r.json()["everyone"] is True
    assert everyone_grant("hiredue.com") not in {v["email"] for v in r.json()["viewers"]}  # the grant is a switch, not a person in the list
    assert client.get("/r/bot_1", headers={**as_user(STRANGER), **HTML}).status_code == 200
    assert "bot_1" in client.get("/directories", headers={**as_user(STRANGER), **HTML}).text  # lists honour it too, not only the watch page
    assert client.get("/r/bot_1/stream", headers=as_user(STRANGER), follow_redirects=False).status_code == 302
    assert client.get("/r/bot_1", headers={**as_user("someone@example.com"), **HTML}).status_code == 404  # only HireDue accounts
    r = everyone(client, False)
    assert r.json()["everyone"] is False
    assert client.get("/r/bot_1", headers={**as_user(STRANGER), **HTML}).status_code == 404


def test_people_added_by_name_keep_access_when_the_switch_goes_off(tmp_path):
    client, worker = seeded(tmp_path)
    client.post("/data/recordings/bot_1/access", json={"email": STRANGER}, headers={**as_user(INVITEE), "Accept": "application/json"})
    everyone(client, True)
    everyone(client, False)
    assert client.get("/r/bot_1", headers={**as_user(STRANGER), **HTML}).status_code == 200


def test_only_people_who_manage_the_recording_can_flip_the_switch(tmp_path):
    client, worker = seeded(tmp_path)
    assert everyone(client, True, who=STRANGER).status_code == 404  # cannot even see it
    client.post("/data/recordings/bot_1/access", json={"email": "v@hiredue.com"}, headers={**as_user(INVITEE), "Accept": "application/json"})
    assert everyone(client, True, who="v@hiredue.com").status_code == 403  # added viewers watch, they do not share
    assert everyone(client, True, who="shivam.kasera@hiredue.com").status_code == 200  # founders can


def test_the_grant_cannot_be_typed_into_add_by_email(tmp_path):
    client, worker = seeded(tmp_path)
    r = client.post("/data/recordings/bot_1/access", json={"email": "*@hiredue.com"}, headers={**as_user(INVITEE), "Accept": "application/json"})
    assert r.status_code == 400 and "switch" in r.json()["detail"]


def test_the_switch_works_as_a_plain_form_and_the_page_shows_its_state(tmp_path):
    client, worker = seeded(tmp_path)
    html = client.get("/r/bot_1", headers={**as_user(INVITEE), **HTML}).text
    assert "Everyone at HireDue" in html and 'aria-checked="false"' in html
    r = everyone(client, True, json=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#access")
    html = client.get("/r/bot_1", headers={**as_user(INVITEE), **HTML}).text
    assert re.search(r'action="[^"]*/access/everyone".*?aria-checked="true"', html, re.S)
    assert '<span class="act-count">All</span>' in html
    assert "Turned on by a" in html
    # Someone who only watches sees the state but gets no switch.
    html = client.get("/r/bot_1", headers={**as_user(STRANGER), **HTML}).text
    assert "Everyone at HireDue" in html and "/access/everyone" not in html


# The admin panel's frame.

def test_only_the_admin_panel_may_frame_the_pages(tmp_path):
    client, worker = seeded(tmp_path)
    for path in ("/r/bot_1", "/directories", "/vocabulary"):
        csp = client.get(path, headers={**as_user(INVITEE), **HTML}).headers["content-security-policy"]
        assert "frame-ancestors https://admin.hiredue.com" in csp, path
        assert "frame-ancestors 'none'" not in csp and "*" not in csp.split("frame-ancestors")[1].split(";")[0]


def test_framing_can_be_switched_off_or_pointed_elsewhere():
    s = Settings.from_env()
    assert "frame-ancestors 'none'" in app_mod.csp_for(s.__class__(**{**s.__dict__, "embed_origins": ()}))
    assert "frame-ancestors https://a.example https://b.example" in app_mod.csp_for(s.__class__(**{**s.__dict__, "embed_origins": ("https://a.example", "https://b.example")}))


def test_embed_origins_reads_a_comma_list(monkeypatch):
    monkeypatch.setenv("EMBED_ORIGINS", "https://admin.hiredue.com/, http://localhost:5180")
    assert Settings.from_env().embed_origins == ("https://admin.hiredue.com", "http://localhost:5180")
    monkeypatch.setenv("EMBED_ORIGINS", "")
    assert Settings.from_env().embed_origins == ()


def test_pages_name_the_parent_they_may_talk_to(tmp_path):
    client, worker = seeded(tmp_path)
    html = client.get("/directories", headers={**as_user(INVITEE), **HTML}).text
    assert 'data-embed-origins="https://admin.hiredue.com"' in html

"""Inside the admin panel: the page tells the panel its health for the sidebar dot, the sign-in step stays out of sight unless it is slow, and the panel can move the frame without a new sign-in step."""
from pathlib import Path

from tests.test_app import as_user, get_followed, make_client

STATIC = Path(__file__).resolve().parents[1] / "recorder_glue" / "static"
FRAMED = {"Sec-Fetch-Dest": "iframe", "Accept": "text/html"}


def test_pages_with_a_health_summary_mark_it_on_the_html_element(tmp_path):
    c, worker = make_client(tmp_path)
    worker.health_cache = {"ready": True, "verdict": "Ready to record"}
    r = get_followed(c, "/directories", {**as_user("shivam.kasera@hiredue.com"), **FRAMED})
    assert r.status_code == 200
    assert 'data-health="ok" data-health-verdict="Ready to record"' in r.text
    worker.health_cache = {"ready": False, "verdict": "Attendee is down"}
    assert 'data-health="down"' in get_followed(c, "/directories", {**as_user("shivam.kasera@hiredue.com"), **FRAMED}).text


def test_the_sign_in_step_starts_hidden(tmp_path):
    c, _ = make_client(tmp_path)
    r = c.get("/auth/embed?next=/meetings", headers=FRAMED)
    assert r.status_code == 200
    assert 'class="empty invisible" id="auth-box"' in r.text
    js = (STATIC / "auth.js").read_text()
    assert "setTimeout(reveal, 600)" in js and "reveal();" in js


def test_the_panel_can_move_the_frame_only_to_a_plain_path_from_an_allowed_parent():
    js = (STATIC / "app.js").read_text()
    block = js[js.index('"meeting-recorder:navigate"') - 400 : js.index("location.assign(path)")]
    assert "e.source !== window.parent" in block and "origins.indexOf(e.origin) === -1" in block
    assert 'path.charAt(1) === "/"' in block and 'path.indexOf("/auth") === 0' in block

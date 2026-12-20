"""v6: the Vocabulary list (transcription prompt, notes prompt, transcript fixes, Regenerate notes), the watch page's one-line actions and scrolling notes, one-line list rows with folder chips, the full-height calendar and pastel folder colours."""
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from recorder_glue import app as app_mod
from recorder_glue import dashboard
from recorder_glue import glossary as gl
from recorder_glue import notes as notes_mod
from recorder_glue import views
from recorder_glue.calendar_sync import Rule, build_bot_request, glossary_tag, reconcile
from recorder_glue.folders import FolderError, FolderStore
from recorder_glue.jobs import JobStore
from tests.test_app import as_user
from tests.test_pages_v4 import ME, site  # noqa: F401  (site is a fixture)
from tests.test_pipeline import make as make_pipeline

HTML = {**ME, "Accept": "text/html"}
JSON = {**ME, "Accept": "application/json"}
LIST = "HireDue\nSanglap Kundu\n# a comment\nhire due, hyredue -> HireDue\ninsta hire → Instahyre\nlinked in apply => LinkedIn Apply\n"


# The list itself.

def test_parse_reads_terms_fixes_and_comments():
    g = gl.parse(LIST)
    assert g.terms == ("HireDue", "Sanglap Kundu", "Instahyre", "LinkedIn Apply")
    assert g.fixes == (("hire due", "HireDue"), ("hyredue", "HireDue"), ("insta hire", "Instahyre"), ("linked in apply", "LinkedIn Apply"))
    assert gl.parse("").version == "" and gl.parse(LIST).version and gl.parse(LIST).version != gl.parse("HireDue").version


def test_a_fix_that_only_changes_capitals_is_kept_and_a_no_op_is_dropped():
    g = gl.parse("hiredue -> HireDue\nHireDue -> HireDue\n -> Nothing\nx ->")
    assert g.fixes == (("hiredue", "HireDue"),) and g.terms == ("HireDue", "Nothing")
    assert gl.fix_text("HIREDUE and hiredue", g) == "HireDue and HireDue"


def test_validate_normalises_line_endings_and_refuses_a_list_too_long():
    assert gl.validate("a  \r\nb\r\n\n") == "a\nb"
    with pytest.raises(ValueError):
        gl.validate("x" * (gl.MAX_CHARS + 1))
    with pytest.raises(ValueError):
        gl.validate("x\n" * (gl.MAX_LINES + 1))


def test_the_transcription_prompt_has_a_lead_and_stops_inside_the_limit():
    g = gl.parse("\n".join(f"Term{i:03d}" for i in range(200)))
    p = gl.transcription_prompt(g)
    assert p.startswith(gl.PROMPT_LEAD) and p.endswith(".") and len(p) <= gl.PROMPT_CHARS
    assert "Term000, Term001" in p and "Term199" not in p
    assert gl.transcription_prompt(gl.parse("")) == ""
    assert gl.transcription_prompt(gl.parse("x" * 900)) == ""  # one term that never fits sends no prompt at all
    short = gl.transcription_prompt(gl.parse("HireDue\nInstahyre"), limit=len(gl.PROMPT_LEAD) + 9)
    assert short == gl.PROMPT_LEAD + "HireDue."


# Fixes on stored transcripts: whole words, any case, multi-word, longest first, one pass.

def test_fixes_replace_whole_words_only():
    g = gl.parse("due -> Due\njd -> JD")
    assert gl.fix_text("overdue due due-date jd's jdx", g) == "overdue Due Due-date JD's jdx"


def test_fixes_match_any_case_and_any_run_of_spaces_inside_a_phrase():
    g = gl.parse(LIST)
    assert gl.fix_text("We use HIRE  DUE and Linked In Apply via insta hire.", g) == "We use HireDue and LinkedIn Apply via Instahyre."


def test_overlapping_fixes_take_the_longest_and_never_chain():
    g = gl.parse("hire due -> HireDue\nhire due app -> HireDue app\na -> b\nb -> c")
    assert gl.fix_text("the hire due app and hire due", g) == "the HireDue app and HireDue"
    assert gl.fix_text("a b", g) == "b c"  # a becomes b, the old b becomes c, the new b is not changed again


def test_fix_lines_leave_the_time_and_speaker_alone():
    g = gl.parse("shivam -> Shivam K\n00 -> zero")
    out = gl.fix_lines(["[00:00:04] shivam: ask shivam about 00", "a line with no stamp shivam"], g)
    assert out == ["[00:00:04] shivam: ask Shivam K about zero", "a line with no stamp Shivam K"]


def test_the_notes_prompt_carries_the_list_and_respects_its_limit():
    g = gl.parse(LIST)
    msgs = notes_mod.build_messages("Sync", "2026-12-21", ["[00:00:01] A: hi"], glossary=g)
    user = msgs[1]["content"]
    assert "Glossary of HireDue's own words" in user and "- Sanglap Kundu" in user and "- hyredue -> HireDue" in user
    assert user.index("Glossary") < user.index("Transcript (speaker")
    assert "Glossary" not in notes_mod.build_messages("Sync", "d", ["x"])[1]["content"]
    big = gl.parse("\n".join(f"Word{i}" for i in range(2000)))
    assert len(gl.notes_block(big)) <= gl.NOTES_CHARS


# Transcription: the prompt rides on every bot the glue creates.

EVENT = {"id": "evt_1", "name": "Standup", "meeting_url": "https://meet.google.com/abc-defg-hij", "start_time": "2026-12-22T05:00:00+00:00", "attendees": [{"email": "a@hiredue.com"}, {"email": "recorder@hiredue.com"}], "bots": [], "raw": {}}
NOW = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)


def test_bot_requests_carry_the_prompt_and_its_tag():
    req = build_bot_request(EVENT, bot_name="B", transcription_model="gpt-4o-mini-transcribe", now=NOW, transcription_prompt="HireDue team meeting. Names and terms: HireDue.")
    assert req["transcription_settings"] == {"openai": {"model": "gpt-4o-mini-transcribe", "prompt": "HireDue team meeting. Names and terms: HireDue."}}
    assert req["metadata"]["glossary"] == glossary_tag("HireDue team meeting. Names and terms: HireDue.")
    plain = build_bot_request(EVENT, bot_name="B", transcription_model="m", now=NOW)
    assert plain["transcription_settings"] == {"openai": {"model": "m"}} and "glossary" not in plain["metadata"]
    adhoc, _ = dashboard.record_now_request("https://meet.google.com/abc-defg-hij", "a@hiredue.com", "B", "m", "P.")
    assert adhoc["transcription_settings"]["openai"] == {"model": "m", "prompt": "P."}


class Client:
    def __init__(self):
        self.created, self.deleted = [], []

    def create_bot(self, req):
        self.created.append(req)
        return {"id": f"new{len(self.created)}"}

    def delete_bot(self, bot_id):
        self.deleted.append(bot_id)


RULE = Rule("recorder@hiredue.com", "[no-rec]")


def test_reconcile_remakes_a_scheduled_bot_made_with_another_list():
    c = Client()
    stale = {**EVENT, "bots": [{"id": "old", "state": "scheduled", "metadata": {"event_id": "evt_1"}}]}
    counts = reconcile(c, RULE, [stale], bot_name="B", transcription_model="m", now=NOW, transcription_prompt="P.")
    assert counts["remade"] == 1 and c.deleted == ["old"] and c.created[0]["transcription_settings"]["openai"]["prompt"] == "P."
    fresh = {**EVENT, "bots": [{"id": "new1", "state": "scheduled", "metadata": {"glossary": glossary_tag("P.")}}]}
    assert reconcile(c, RULE, [fresh], bot_name="B", transcription_model="m", now=NOW, transcription_prompt="P.")["remade"] == 0


def test_reconcile_leaves_bots_alone_with_no_list_close_to_the_start_or_past_scheduled():
    c = Client()
    old = {**EVENT, "bots": [{"id": "old", "state": "scheduled", "metadata": {}}]}
    assert reconcile(c, RULE, [old], bot_name="B", transcription_model="m", now=NOW)["remade"] == 0  # no list, a bot from before v6: nothing to change
    soon = {**old, "start_time": (NOW + timedelta(minutes=5)).isoformat()}
    staged = {**EVENT, "bots": [{"id": "old", "state": "staged", "metadata": {}}]}
    assert reconcile(c, RULE, [soon, staged], bot_name="B", transcription_model="m", now=NOW, transcription_prompt="P.")["remade"] == 0
    assert c.deleted == [] and c.created == []


def test_saving_the_list_changes_what_the_next_sync_and_send_recorder_use(site):
    client, worker = site
    worker.jobs.save_glossary("HireDue", "a@hiredue.com")
    r = client.post("/record-now", json={"meeting_url": "https://meet.google.com/abc-defg-hij"}, headers=JSON)
    assert r.status_code == 201 and worker.attendee.created[-1]["transcription_settings"]["openai"]["prompt"] == gl.PROMPT_LEAD + "HireDue."


# The Vocabulary page.

def test_everyone_can_read_the_vocabulary_but_only_hiredue_people_edit_it(site):
    client, worker = site
    worker.jobs.save_glossary("HireDue\nhire due -> HireDue", "a@hiredue.com")
    html = client.get("/vocabulary", headers=HTML).text
    assert '<textarea' in html and "hire due -&gt; HireDue" in html and gl.PROMPT_LEAD in html
    outsider = {**as_user("guest@example.com"), "Accept": "text/html"}
    html = client.get("/vocabulary", headers=outsider).text
    assert "<textarea" not in html and "Only HireDue people can change this list." in html
    r = client.post("/vocabulary", data={"text": "Hacked"}, headers=outsider, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"] and worker.jobs.glossary()["text"].startswith("HireDue")
    assert client.post("/vocabulary", json={"text": "Hacked"}, headers={**as_user("guest@example.com"), "Accept": "application/json"}).status_code == 403


def test_staff_save_the_list_and_a_sync_is_asked_for(site):
    client, worker = site
    r = client.post("/vocabulary", data={"text": "HireDue\r\nhyredue -> HireDue"}, headers=HTML, follow_redirects=False)
    assert r.status_code == 303 and "ok=Saved" in r.headers["location"]
    stored = worker.jobs.glossary()
    assert stored["text"] == "HireDue\nhyredue -> HireDue" and stored["updated_by"] == "a@hiredue.com" and ("sync", "") in worker.queued
    r = client.post("/vocabulary", json={"text": "x" * (gl.MAX_CHARS + 1)}, headers=JSON)
    assert r.status_code == 400 and worker.jobs.glossary()["text"] == "HireDue\nhyredue -> HireDue"


def test_the_sidebar_links_the_vocabulary_page(site):
    client, _ = site
    html = client.get("/meetings", headers=HTML).text
    assert html.count('href="https://meetings.hiredue.com/vocabulary"') == 2  # sidebar footer and phone header
    assert len(app_mod.app.url_path_for("vocabulary")) and "Vocabulary" not in re.search(r'<nav class="flex flex-1 flex-col gap-1 p-2" aria-label="Main">.*?</nav>', html, re.S).group(0)


# Notes and transcripts made with the list.

TRANSCRIPT = ["[00:00:01] Shivam: welcome to hire due", "[00:00:05] Sneha: hyredue rocks"]


def test_new_notes_fix_the_transcript_keep_the_original_and_get_the_list(tmp_path, monkeypatch):
    p, att, g, jobs = make_pipeline(tmp_path)
    att.transcript = lambda bot_id: [{"speaker_name": "Shivam", "timestamp_ms": 0, "transcription": {"transcript": "welcome to hire due"}}]
    jobs.save_glossary("hire due, hyredue -> HireDue", "a@hiredue.com")
    seen = {}
    monkeypatch.setattr(notes_mod, "generate", lambda *a, glossary=None: seen.setdefault("g", glossary) and "## Summary\n- About HireDue")
    p.notes = type(p)(p.s, att, g, jobs).notes  # the default generator, which reads the list
    st = p.run("bot_1")
    assert st["transcript_lines"] == ["[00:00:00] Shivam: welcome to HireDue"] and st["transcript_raw"] == ["[00:00:00] Shivam: welcome to hire due"]
    assert seen["g"].fixes[0] == ("hire due", "HireDue") and st["glossary_version"] == seen["g"].version and st["blurb"] == "About HireDue."
    assert "transcript_raw" not in jobs.listing()[0]["state"]  # list pages never parse the second copy


def test_a_transcript_with_nothing_to_fix_is_stored_once(tmp_path):
    p, _, _, jobs = make_pipeline(tmp_path)
    jobs.save_glossary("Nothing -> Here", "a@hiredue.com")
    assert "transcript_raw" not in p.run("bot_1")


# Regenerate notes.

def _seed(worker, bot="bot_03", doc=False):
    worker.jobs.save_state(bot, transcript_lines=list(TRANSCRIPT), notes_md="## Summary\n- old", blurb="old.", **({"doc": {"id": "d1", "link": "https://docs.google.com/document/d/d1"}} if doc else {}))


def test_regenerate_notes_is_queued_once_and_may_run_again_when_done(site):
    client, worker = site
    _seed(worker)
    r = client.post("/r/bot_03/actions/notes", headers=JSON)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert client.post("/r/bot_03/actions/notes", headers=JSON).json()["status"] == "queued"
    assert worker.queued.count(("action", "bot_03:notes")) == 1
    worker.jobs.set_action("bot_03", "notes", status="done")
    client.post("/r/bot_03/actions/notes", headers=JSON)
    assert worker.queued.count(("action", "bot_03:notes")) == 2
    assert client.get("/data/recordings/bot_03/actions", headers=JSON).json()["actions"]["notes"]["status"] == "queued"


def test_only_people_who_manage_the_recording_can_regenerate(site):
    client, worker = site
    _seed(worker)
    worker.jobs.add_viewer("bot_03", "viewer@hiredue.com", "a@hiredue.com")
    assert client.post("/r/bot_03/actions/notes", headers={**as_user("viewer@hiredue.com"), "Accept": "application/json"}).status_code == 403
    assert client.post("/r/bot_03/actions/notes", headers={**as_user("stranger@hiredue.com"), "Accept": "application/json"}).status_code == 404
    worker.jobs.save_state("bot_04", transcript_lines=[])
    assert client.post("/r/bot_04/actions/notes", headers=JSON).status_code == 409


def test_regenerating_refixes_from_the_original_rewrites_notes_and_uploads_nothing(tmp_path):
    p, att, g, jobs = make_pipeline(tmp_path)
    p.run("bot_1")
    jobs.save_state("bot_1", transcript_lines=list(TRANSCRIPT), doc={"id": "d1", "link": "x"})
    jobs.save_glossary("hire due -> HireDue", "a@hiredue.com")
    p.notes = lambda t, d, lines: "## Summary\n- " + lines[0].split(": ", 1)[1]
    st = p.run_action("bot_1", "notes")
    assert st["transcript_lines"][0].endswith("welcome to HireDue") and st["transcript_raw"] == TRANSCRIPT and st["blurb"] == "welcome to HireDue."
    jobs.save_glossary("hire due -> Hire Due Inc", "a@hiredue.com")
    st = p.run_action("bot_1", "notes")
    assert st["transcript_lines"][0].endswith("welcome to Hire Due Inc") and st["transcript_raw"] == TRANSCRIPT  # starts from Attendee's words, not the last fix
    jobs.save_glossary("", "a@hiredue.com")
    assert p.run_action("bot_1", "notes")["transcript_lines"] == TRANSCRIPT  # removing the fix undoes it
    assert g.uploads == [] and g.docs == [] and g.filled == [] and g.drive_uploads == [] and st["doc"] == {"id": "d1", "link": "x"}
    assert st["actions"]["notes"]["status"] == "done"


def test_the_watch_page_offers_regenerate_and_says_the_doc_keeps_its_text(site):
    client, worker = site
    _seed(worker, doc=True)
    html = client.get("/r/bot_03", headers=HTML).text
    assert 'action="https://meetings.hiredue.com/r/bot_03/actions/notes"' in html and "the Google Doc keeps its text" in html
    worker.jobs.set_action("bot_03", "doc", status="done", at="2026-12-20T00:00:00+00:00")
    worker.jobs.save_state("bot_03", notes_regenerated_at="2026-12-21T00:00:00+00:00")
    assert "the Doc still has the earlier notes" in client.get("/r/bot_03", headers=HTML).text
    viewer = {**as_user("viewer@hiredue.com"), "Accept": "text/html"}
    worker.jobs.add_viewer("bot_03", "viewer@hiredue.com", "a@hiredue.com")
    assert "/actions/notes" not in client.get("/r/bot_03", headers=viewer).text


# Watch page layout.

def test_the_four_ways_out_share_one_line_and_the_rest_sit_below(site):
    client, worker = site
    _seed(worker)
    html = client.get("/r/bot_03", headers=HTML).text
    row = re.search(r'<div class="act-row">(.*?)</div>\s*<div class="act-sub">(.*?)</div>', html, re.S)
    main, sub = row.group(1), row.group(2)
    for words in ("Download", "Upload to YouTube", "Upload to Drive", "Create Google Doc"):
        assert f">{words}</span>" in main, words
    for words in ("Email notes", "Folders", "Access"):
        assert words in sub and words not in re.sub(r'aria-label="[^"]*"|title="[^"]*"', "", main), words
    assert 'aria-label="Upload to YouTube"' in main  # icon-only on a narrow bar still says what it does
    css = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    assert ".act-row{" in css and "flex-wrap:nowrap" in css.split(".act-row{", 1)[1].split("}", 1)[0]


def test_notes_scroll_in_their_own_box_like_the_transcript(site):
    client, worker = site
    _seed(worker)
    html = client.get("/r/bot_03", headers=HTML).text
    assert '<div class="scroll-box -mx-2 px-2"><article class="prose-notes">' in html
    css = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    box = css.split(".scroll-box{", 1)[1].split("}", 1)[0]
    transcript = css.split(".transcript{", 1)[1].split("}", 1)[0]
    assert "max-height:36rem" in box and "max-height:36rem" in transcript and "overflow-y:auto" in box


# List rows.

def test_list_rows_put_folder_chips_and_a_one_line_summary_together(site):
    client, worker = site
    fs = app_mod.app.state.folders
    f = fs.create("Onboarding", None, "a@hiredue.com")
    fs.add("bot_29", f["id"])
    worker.jobs.save_state("bot_29", blurb="Walked through onboarding.")
    html = client.get("/meetings?view=list", headers=HTML).text
    card = re.search(r'<article class="rec" data-row data-bot="bot_29".*?</article>', html, re.S).group(0)
    desc = re.search(r'<div class="rec-desc">(.*?)</div>', card, re.S).group(1)
    assert "Onboarding</span></a>" in desc and '<p class="rec-blurb">Walked through onboarding.</p>' in desc
    assert "data-chips" in desc and "rec-foot" in card and "Onboarding" not in card.split("rec-foot", 1)[1].split("rec-menu", 1)[0]
    css = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    blurb = re.search(r"\.rec-blurb\{([^}]*)\}", css).group(1)
    assert "text-overflow:ellipsis" in blurb and "white-space:nowrap" in blurb and "font-size:.75rem" in blurb
    assert "line-clamp" not in blurb


# Calendar.

def test_the_week_fills_the_window_with_a_sticky_day_header_inside_the_scroller(site):
    client, _ = site
    html = client.get("/calendar", headers=HTML).text
    assert re.search(r'<body class="min-h-full cal-fill">', html)
    scroller = html.split("data-week-scroll", 1)[1]
    assert scroller.index('class="week-head"') < scroller.index("data-week-body")
    assert "cal-fill" not in client.get("/calendar?view=month", headers=HTML).text.split("<body", 1)[1][:60]
    css = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    assert re.search(r"\.week-head\{[^}]*position:sticky", css) and "overscroll-behavior:contain" in css and ".cal-fill .content{height:100dvh}" in css


# Folder colours.

def test_the_colour_column_is_added_once_to_an_existing_database(tmp_path):
    db = str(tmp_path / "old.sqlite3")
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE folders (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, parent_id INTEGER REFERENCES folders(id), created_by TEXT, created_at TEXT NOT NULL)")
    c.execute("INSERT INTO folders (name, created_at) VALUES ('Old', 'x')")
    c.commit()
    c.close()
    FolderStore(db)
    fs = FolderStore(db)  # a second start changes nothing
    cols = [r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(folders)")]
    assert cols.count("color") == 1 and fs.get(1)["color"] is None and fs.get(1)["name"] == "Old"


def test_folder_colours_come_from_the_fixed_set(tmp_path):
    fs = FolderStore(str(tmp_path / "f.sqlite3"))
    f = fs.create("Onboarding", None, "a")
    fs.set_color(f["id"], "Yellow")
    assert fs.get(f["id"])["color"] == "yellow"
    with pytest.raises(FolderError):
        fs.set_color(f["id"], "neon")
    fs.set_color(f["id"], "")
    assert fs.get(f["id"])["color"] is None


def test_a_recording_takes_its_picked_folder_colour_or_the_first_in_tree_order(tmp_path):
    fs = FolderStore(str(tmp_path / "f.sqlite3"))
    b = fs.create("B team", None, "a")
    a = fs.create("A team", None, "a")
    plain = fs.create("Aaa plain", None, "a")
    fs.set_color(a["id"], "sky")
    fs.set_color(b["id"], "rose")
    for f in (a, b, plain):
        fs.add("bot", f["id"])
    colors = views.FolderColors(views.folder_options(fs.tree()), fs.color_picks())
    assert colors.of("bot", {a["id"], b["id"], plain["id"]}) == ("sky", a["id"])  # A team comes first by name; the plain folder has no colour
    with pytest.raises(FolderError):
        fs.pick_color("bot", plain["id"])
    with pytest.raises(FolderError):
        fs.pick_color("other", b["id"])  # not in that folder
    fs.pick_color("bot", b["id"], "a")
    colors = views.FolderColors(views.folder_options(fs.tree()), fs.color_picks())
    assert colors.of("bot", {a["id"], b["id"]}) == ("rose", b["id"])
    fs.remove("bot", b["id"])
    assert fs.color_picks() == {}  # leaving the folder drops the pick
    assert views.FolderColors(views.folder_options(fs.tree())).of("x", set()) == ("", None)


def test_only_hiredue_people_colour_folders_and_managers_pick_a_recordings_colour(site):
    client, worker = site
    fs = app_mod.app.state.folders
    f = fs.create("Onboarding", None, "a@hiredue.com")
    assert client.post(f"/data/folders/{f['id']}", json={"color": "mint"}, headers={**as_user("guest@example.com"), "Accept": "application/json"}).status_code == 403
    assert client.post(f"/data/folders/{f['id']}", json={"color": "neon"}, headers=JSON).status_code == 400
    r = client.post(f"/data/folders/{f['id']}", data={"color": "mint", "back": f"/directories/{f['id']}"}, headers=HTML, follow_redirects=False)
    assert r.status_code == 303 and fs.get(f["id"])["color"] == "mint"
    fs.add("bot_05", f["id"])
    worker.jobs.add_viewer("bot_05", "viewer@hiredue.com", "a@hiredue.com")
    assert client.post("/data/recordings/bot_05/color", json={"folder_id": f["id"]}, headers={**as_user("viewer@hiredue.com"), "Accept": "application/json"}).status_code == 403
    r = client.post("/data/recordings/bot_05/color", json={"folder_id": f["id"]}, headers=JSON)
    assert r.status_code == 200 and r.json() == {"color_folder": f["id"]}
    assert client.post("/data/recordings/bot_05/color", json={"folder_id": None}, headers=JSON).json() == {"color_folder": None}


def test_colours_show_on_chips_card_dots_tree_and_the_edit_dialog(site):
    client, worker = site
    fs = app_mod.app.state.folders
    f = fs.create("Onboarding", None, "a@hiredue.com")
    fs.set_color(f["id"], "yellow")
    fs.add("bot_29", f["id"])
    html = client.get("/meetings?view=list", headers=HTML).text
    card = re.search(r'<article class="rec" data-row data-bot="bot_29".*?</article>', html, re.S).group(0)
    assert 'class="chip chip-link fc fc-yellow"' in card and '<span class="cdot fc-yellow" data-color-dot></span>' in card and f'data-color-folder="{f["id"]}"' in card
    other = re.search(r'<article class="rec" data-row data-bot="bot_28".*?</article>', html, re.S).group(0)
    assert "data-color-dot" not in other and "data-color-folder" not in other
    d = client.get("/directories", headers=HTML).text
    assert 'class="cdot fc-yellow ml-0.5"' in d and 'name="color" value="lavender"' in d and 'aria-pressed="true" title="Yellow"' in d
    picker = client.get("/r/bot_29", headers=HTML).text
    assert "data-fp-color-form" in picker and '<span class="cdot fc-yellow"></span>' in picker
    css = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    for c in ("yellow", "peach", "rose", "lavender", "sky", "mint", "sage", "sand"):
        assert f".fc-{c}{{" in css and f".dark .fc-{c}{{" in css, c


def _contrast(a, b):
    import colorsys

    def lum(h, s, l):
        r, g, bb = colorsys.hls_to_rgb(h / 360, l / 100, s / 100)
        f = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4  # noqa: E731
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(bb)
    la, lb = lum(*a), lum(*b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def test_every_folder_colour_keeps_its_words_readable_in_both_themes():
    css = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    hsl = lambda v: tuple(float(x.rstrip("%")) for x in v.split())  # noqa: E731
    for c in ("yellow", "peach", "rose", "lavender", "sky", "mint", "sage", "sand"):
        for scheme in ("", ".dark "):
            body = re.search(re.escape(scheme) + r"\.fc-" + c + r"\{([^}]*)\}", css).group(1)
            tile, ink = hsl(re.search(r"--fc:([^;]+)", body).group(1)), hsl(re.search(r"--fc-ink:([^;]+)", body).group(1))
            assert _contrast(tile, ink) >= 4.5, (c, scheme)


def test_calendar_blocks_take_the_recording_colour_and_scheduled_ones_their_series(site):
    client, worker = site
    today = datetime.now(dashboard.IST)
    start = today.replace(hour=10, minute=0, second=0, microsecond=0)
    worker.jobs.seed("cal_rec", meta={"title": "Onboarding call", "date": start.date().isoformat(), "start_time": start.astimezone(timezone.utc).isoformat(), "event_id": "e0"}, attended=["Asha Rao"], series_id="s_onb", event={"people": [{"email": "a@hiredue.com", "name": "Asha"}]})
    worker.jobs.mark("cal_rec", "done")
    nxt = start + timedelta(hours=3)
    worker.attendee.calendar_events = lambda cal, since=None: [{"id": "e1", "name": "Onboarding call", "start_time": nxt.isoformat(), "end_time": (nxt + timedelta(minutes=30)).isoformat(), "meeting_url": "https://meet.google.com/abc-defg-hij", "attendees": [{"email": "a@hiredue.com"}, {"email": "recorder@hiredue.com"}], "bots": [], "raw": {"recurringEventId": "s_onb", "organizer": {"email": "a@hiredue.com"}}}]
    fs = app_mod.app.state.folders
    f = fs.create("Onboarding", None, "a@hiredue.com")
    fs.set_color(f["id"], "yellow")
    fs.add("cal_rec", f["id"])
    html = client.get(f"/calendar?all=1&fresh=1&d={start.date().isoformat()}", headers=HTML).text
    assert re.search(r'class="ev ev-recorded ev-abs[^"]* fc fc-yellow" href="https://meetings.hiredue.com/r/cal_rec"', html)
    assert re.search(r'class="ev ev-scheduled ev-abs[^"]* fc fc-yellow"', html)
    assert 'class="bar bar-recorded fc fc-yellow"' in html  # the phone agenda too
    upcoming = client.get("/meetings?tab=upcoming", headers=HTML).text
    assert 'class="cdot fc-yellow"' in upcoming


def test_listings_read_colours_in_one_query_whatever_the_number_of_cards(site, monkeypatch):
    client, _ = site
    fs = app_mod.app.state.folders
    calls = {"picks": 0, "folders_of": 0}
    real_picks, real_of = fs.color_picks, fs.folders_of
    monkeypatch.setattr(fs, "color_picks", lambda: calls.__setitem__("picks", calls["picks"] + 1) or real_picks())
    monkeypatch.setattr(fs, "folders_of", lambda b: calls.__setitem__("folders_of", calls["folders_of"] + 1) or real_of(b))
    client.get("/meetings?show=all", headers=HTML)
    assert calls == {"picks": 1, "folders_of": 0}
    client.get("/calendar?all=1", headers=HTML)
    assert calls["picks"] == 2


# Nothing from v5 regressed: timing, gzip, whole-card links, the picker.

def test_v5_behaviour_still_holds(site):
    client, _ = site
    r = client.get("/meetings", headers={**HTML, "Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip" and "cards;dur=" in r.headers["server-timing"] and "app;dur=" in r.headers["server-timing"]
    assert "Speculation-Rules" in r.headers and r.headers["cache-control"] == "private, no-cache"
    html = r.text
    assert html.count('<h3 class="rec-title"><a href=') == app_mod.PAGE_SIZE and 'id="folder-picker"' in html and "data-more=" in html
    assert "colors;dur=" in client.get("/calendar", headers=HTML).headers["server-timing"]

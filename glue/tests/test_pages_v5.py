"""v5: summary blurbs on list rows, upload buttons that say what they do, whole cards that open the recording, dark mode, and the latency work (no font host, back/forward cache, hover prefetch, gzip)."""
import re
import sqlite3

from recorder_glue import app as app_mod
from recorder_glue import notes as notes_mod
from recorder_glue.jobs import JobStore
from tests.test_pages_v4 import ME, site  # noqa: F401  (site is a fixture)
from tests.test_pipeline import make as make_pipeline

HTML = {**ME, "Accept": "text/html"}
LONG = "## Summary\n- " + " ".join(["Onboarding"] + ["drop-off"] * 40) + "\n\n## Decisions\n- Ship it"


# Blurb: the Summary section as one line of plain text, at most BLURB_CHARS long.

def test_blurb_is_empty_without_a_summary_section():
    assert notes_mod.blurb("") == ""
    assert notes_mod.blurb("## Decisions\n- Ship it") == ""
    assert notes_mod.blurb("## Summary\n- (none)\n\n## Decisions\n- x") == ""


def test_a_short_summary_is_kept_whole_with_bullets_turned_into_sentences():
    assert notes_mod.blurb("## Summary\n- Agreed on pricing\n- Ship Tuesday!\n\n## Decisions\n- Not this") == "Agreed on pricing. Ship Tuesday!"


def test_markdown_marks_links_and_checkboxes_are_dropped_but_snake_case_survives():
    md = "## Summary\n* **Priya** built a *local-first* queue in `SQLite`; see [the doc](https://x.example/d).\n- [ ] Check failure_modes and __rate limits__\n1. Third point"
    assert notes_mod.blurb(md) == "Priya built a local-first queue in SQLite; see the doc. Check failure_modes and rate limits. Third point."


def test_a_long_summary_is_cut_at_a_word_and_ends_in_an_ellipsis():
    out = notes_mod.blurb(LONG)
    assert len(out) <= notes_mod.BLURB_CHARS and out.endswith("…") and not out.endswith(" …")
    assert out[:-1].split(" ")[-1] == "drop-off"  # whole words only
    one_word = notes_mod.blurb("## Summary\n- " + "x" * 400)
    assert len(one_word) == notes_mod.BLURB_CHARS and one_word.endswith("…")


def test_a_summary_exactly_at_the_limit_is_not_cut():
    text = ("abcdefghi " * 16)[:-1] + "."
    assert len(text) == notes_mod.BLURB_CHARS
    assert notes_mod.blurb("## Summary\n- " + text) == text
    over = notes_mod.blurb("## Summary\n- " + text[:-1] + "j.")
    assert over.endswith("…") and len(over) <= notes_mod.BLURB_CHARS


def test_single_underscore_and_asterisk_emphasis_is_dropped():
    assert notes_mod.blurb("## Summary\n- _Priya_ owns the *queue* and keeps my_var and 2*3*4 as written") == "Priya owns the queue and keeps my_var and 2*3*4 as written."


def test_html_entities_are_decoded_before_the_length_is_counted():
    assert notes_mod.blurb("## Summary\n- Q&amp;A with R&amp;D &lt;3 &quot;fast&quot;") == 'Q&A with R&D <3 "fast".'
    text = "## Summary\n- " + "a&amp;b " * 30
    out = notes_mod.blurb(text)
    assert out == ("a&b " * 30).strip() + "."  # 240 characters as written, 120 once decoded: kept whole


def test_markdown_table_rows_are_left_out():
    md = "## Summary\n| Metric | Value |\n|---|---|\n| Drop-off | 41% |\n:---: | --- |\n- Upload moves after the first match"
    assert notes_mod.blurb(md) == "Upload moves after the first match."


def test_the_cut_never_splits_a_letter_from_its_marks():
    word = "\u0915\u093f"  # Devanagari ki: a consonant and its vowel sign
    md = "## Summary\n- " + word * 200  # one long "word", so the cut is a hard one
    out = notes_mod.blurb(md)
    assert out.endswith("…") and len(out) <= notes_mod.BLURB_CHARS
    body = out[:-1]
    assert body.endswith("\u093f") and len(body) % 2 == 0  # whole syllables only
    emoji = notes_mod.blurb("## Summary\n- " + "\U0001f44d\U0001f3fd" * 200)
    assert not emoji[:-1].endswith("\U0001f44d")


# The blurb is stored next to the notes so list pages never load notes_md.

def test_the_pipeline_stores_the_blurb_when_it_writes_the_notes(tmp_path):
    p, _, _, jobs = make_pipeline(tmp_path)
    st = p.run("bot_1")
    assert st["blurb"] == "hello." and jobs.listing()[0]["state"]["blurb"] == "hello."


def test_backfill_fills_old_rows_once_and_leaves_updated_at_alone(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    jobs.seed("old", meta={"title": "Old"}, notes_md="## Summary\n- Talked about **hiring**.")
    jobs.seed("kept", meta={"title": "Kept"}, notes_md="## Summary\n- New text", blurb="Written by the pipeline.")
    jobs.seed("none", meta={"title": "No summary"}, notes_md="## Decisions\n- x")
    jobs.seed("bare", meta={"title": "No notes yet"})
    c = sqlite3.connect(tmp_path / "j.sqlite3")
    c.execute("UPDATE jobs SET updated_at = '2026-01-01T00:00:00+00:00'")
    c.commit()
    gen = jobs._gen
    assert jobs.backfill_blurbs(notes_mod.blurb) == 2
    assert jobs._gen > gen  # cached listings are dropped, so pages show the new blurbs at once
    assert jobs.state("old")["blurb"] == "Talked about hiring." and jobs.state("none")["blurb"] == ""
    assert jobs.state("kept")["blurb"] == "Written by the pipeline." and "blurb" not in jobs.state("bare")
    assert jobs.state("old")["notes_md"] == "## Summary\n- Talked about **hiring**." and jobs.state("old")["meta"] == {"title": "Old"}
    assert {r[0] for r in c.execute("SELECT DISTINCT updated_at FROM jobs")} == {"2026-01-01T00:00:00+00:00"}
    assert jobs.backfill_blurbs(notes_mod.blurb) == 0


# List rows: blurb, honest labels, one link per card.

def test_list_rows_show_the_blurb_and_rows_without_notes_show_none(site):
    client, worker = site
    worker.jobs.save_state("bot_29", blurb="Agreed to move resume upload after the first match.")
    worker.jobs.save_state("bot_28", notes_md="", blurb="")
    html = client.get("/meetings?view=list", headers=HTML).text
    assert '<p class="rec-blurb">Agreed to move resume upload after the first match.</p>' in html
    card28 = client.get("/data/cards?bot=bot_28", headers=ME).text
    assert "rec-blurb" not in card28


def test_list_buttons_say_what_they_do(site):
    client, worker = site
    idle = client.get("/data/cards?bot=bot_29", headers=ME).text
    assert ">Upload to YouTube</span>" in idle and ">Upload to Drive</span>" in idle and 'title="Upload to Google Drive for sharing: a link anyone can open"' in idle
    assert 'aria-label="Upload to YouTube: Sync number 29"' in idle and ">YouTube</span>" not in idle and ">Drive</span>" not in idle
    worker.jobs.set_action("bot_29", "youtube", status="running")
    worker.jobs.set_action("bot_29", "drive_share", status="queued")
    running = client.get("/data/cards?bot=bot_29", headers=ME).text
    assert ">Uploading to YouTube…</span>" in running and ">Uploading to Drive…</span>" in running
    worker.jobs.set_action("bot_29", "youtube", status="failed")
    worker.jobs.set_action("bot_29", "drive_share", status="failed")
    failed = client.get("/data/cards?bot=bot_29", headers=ME).text
    assert ">Retry YouTube upload</span>" in failed and ">Retry Drive upload</span>" in failed
    worker.jobs.save_state("bot_29", video_id="v29", video_confirmed="succeeded", drive_file={"link": "https://drive/29", "public": True}, actions={"youtube": {"status": "done"}, "drive_share": {"status": "done"}})
    done = client.get("/data/cards?bot=bot_29", headers=ME).text
    assert re.search(r'href="https://youtu.be/v29" target="_blank"[^>]*aria-label="Open Sync number 29 on YouTube \(new tab\)">.*?>Open on YouTube</span>', done, re.S)
    assert ">Copy Drive link</span>" in done and "Open on YouTube" in done and "Open on Drive" in done  # the ⋮ menu uses the same words


def test_the_title_is_the_cards_only_link_to_the_recording(site):
    client, _ = site
    card = client.get("/data/cards?bot=bot_29", headers=ME).text
    article = card[card.index("<article"): card.index("</article>")]
    assert article.count('href="https://meetings.hiredue.com/r/bot_29"') == 2  # the title, and Open in the ⋮ menu
    assert '<h3 class="rec-title"><a href="https://meetings.hiredue.com/r/bot_29">' in article
    assert '<span class="rec-link" aria-hidden="true">' in article and 'tabindex="-1"' not in article
    css = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.css")).read()
    assert '.rec-title a:after{content:"";position:absolute;inset:0' in css and ".rec-foot :is(a,button){position:relative;z-index:1}" in css and ".rec-menu[open]{z-index:30}" in css
    assert ".rec-foot button:disabled{pointer-events:auto;cursor:not-allowed}" in css  # a disabled Uploading button swallows the click instead of opening the recording
    assert ".rec-col-people,.rec-meta [title],.rec-tags .tag{position:relative;z-index:1}" in css or ".rec-tags .tag,.rec-meta [title],.rec-col-people{position:relative;z-index:1}" in css


# Dark mode.

def test_every_page_carries_the_theme_toggle_and_boot_sets_the_theme_before_paint(site):
    client, _ = site
    for path in ("/meetings", "/directories", "/calendar", "/r/bot_01"):
        html = client.get(path, headers=HTML).text
        assert html.count("data-theme-toggle") == 2, path  # sidebar footer and the phone header
        assert html.index("/assets/boot.js") < html.index("</head>") and "defer" not in html[html.index("/assets/boot.js") - 60: html.index("/assets/boot.js") + 40]
    boot = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "boot.js")).read()
    assert 'localStorage.getItem("theme")' in boot and "prefers-color-scheme: dark" in boot and 'classList.add("dark")' in boot


def test_the_stylesheet_has_a_dark_palette_and_no_hard_coded_light_colours_in_templates():
    static = app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static")
    css = open(app_mod.os.path.join(static, "app.css")).read()
    assert ".dark{color-scheme:dark;" in css and ":root{color-scheme:light;" in css
    templates = app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "templates")
    for name in app_mod.os.listdir(templates):
        text = open(app_mod.os.path.join(templates, name)).read()
        assert not re.search(r"\b(bg-(zinc-(50|100|200)|white|red-50|emerald-50|amber-50)|text-(red|emerald|amber)-\d00|border-(red|amber|zinc)-\d00)\b", text), name


# Latency: headers.

def test_html_may_use_the_back_forward_cache_but_is_never_stored_by_a_proxy(site):
    client, _ = site
    for path in ("/meetings", "/directories", "/calendar"):
        assert client.get(path, headers=HTML).headers["cache-control"] == "private, no-cache", path
    assert client.get("/r/bot_01", headers=HTML).headers["cache-control"] == "no-store"  # transcript and notes: never from the browser's cache
    js = open(app_mod.os.path.join(app_mod.os.path.dirname(app_mod.__file__), "static", "app.js")).read()
    assert 'addEventListener("pageshow"' in js and "e.persisted" in js and "watchRunningRows(document)" in js
    assert client.get("/r/bot_01/download", headers=ME, follow_redirects=False).headers["cache-control"] == "no-store"


def test_the_csp_and_pages_no_longer_reach_google_fonts(site):
    client, _ = site
    html = client.get("/meetings", headers=HTML)
    assert "fonts.g" not in html.headers["content-security-policy"] and "fonts.g" not in html.text and "preconnect" not in html.text


def test_html_points_at_the_prefetch_rules_and_other_responses_do_not(site):
    client, worker = site
    r = client.get("/meetings", headers=HTML)
    header = r.headers["speculation-rules"]
    assert header == f'"https://meetings.hiredue.com/speculation-rules.json?v={app_mod.SPECULATION_VERSION}"'
    assert "speculation-rules" not in client.get("/data/recordings/bot_01/actions", headers=ME).headers
    assert "speculation-rules" not in client.get("/assets/app.css").headers
    rules = client.get(f"/speculation-rules.json?v={app_mod.SPECULATION_VERSION}")
    assert rules.headers["content-type"] == "application/speculationrules+json" and "immutable" in rules.headers["cache-control"]
    rule = rules.json()["prefetch"][0]
    assert rule["eagerness"] == "moderate" and rule["source"] == "document"
    skipped = {w["not"].get("href_matches") for w in rule["where"]["and"] if "not" in w}
    assert {"/r/*/download", "/r/*/stream", "/data/*", "/api/*", "/admin/*", "/assets/*", "/status", "/cdn-cgi/*", "/accounts/*", "/bot_sso/*", "/external_webhooks/*", "/projects/*", "/schema/*", "/version/*", "/health/*", "/glue/*"} <= skipped
    assert "/r/*" not in skipped  # the watch page is the most useful prefetch
    page = client.get("/meetings", headers=HTML).text
    assert re.search(r'href="[^"]*show=all[^"]*" data-more-fallback data-no-prefetch', page)
    assert any("[target=_blank]" in (w["not"].get("selector_matches") or "") for w in rule["where"]["and"] if "not" in w)


def test_prefetch_rules_follow_a_site_that_lives_under_a_path(site, monkeypatch):
    client, _ = site
    import dataclasses

    monkeypatch.setattr(client.app.state, "settings", dataclasses.replace(client.app.state.settings, public_base_url="https://admin.hiredue.com/meetings"))
    rules = client.get("/speculation-rules.json").json()["prefetch"][0]["where"]["and"]
    assert rules[0] == {"href_matches": "/meetings/*"} and {"not": {"href_matches": "/meetings/r/*/download"}} in rules


def test_a_prefetch_of_the_watch_page_starts_no_background_work(site):
    client, worker = site
    worker.jobs.save_state("bot_02", transcript_lines=["[00:00:01] Asha: hi"])
    worker.queued = []
    client.get("/r/bot_02", headers={**HTML, "Sec-Purpose": "prefetch"})
    assert ("video_shift", "bot_02") not in worker.queued
    client.get("/r/bot_02", headers=HTML)
    assert ("video_shift", "bot_02") in worker.queued


def test_text_is_gzipped_and_images_are_not(site, monkeypatch):
    client, worker = site
    r = client.get("/meetings", headers={**HTML, "Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and "accept-encoding" in r.headers["vary"].lower()
    assert "app;dur=" in r.headers["server-timing"] and r.headers["speculation-rules"]
    raw = client.get("/meetings", headers={**HTML, "Accept-Encoding": "identity"})
    assert "content-encoding" not in raw.headers and len(raw.content) > 20_000
    assert client.get("/data/library", headers={**ME, "Accept-Encoding": "gzip"}).headers["content-encoding"] == "gzip"
    assert client.get("/assets/app.css", headers={"Accept-Encoding": "gzip"}).headers["content-encoding"] == "gzip"
    worker.jobs.save_state("bot_01", thumb="thumbs/bot_01.jpg", thumb_v=3)
    monkeypatch.setattr(app_mod, "_blobs", lambda request: type("B", (), {"read": staticmethod(lambda name: b"\xff\xd8" + b"jpeg" * 500)})())
    monkeypatch.setattr(app_mod, "IMAGES", type(app_mod.IMAGES)())
    img = client.get("/r/bot_01/thumb.jpg?v=3", headers={**ME, "Accept-Encoding": "gzip"})
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg" and "content-encoding" not in img.headers
    assert "blob;dur=" in img.headers["server-timing"] and img.headers["etag"] == '"thumb-3"' 
    again = client.get("/r/bot_01/thumb.jpg?v=3", headers={**ME, "Accept-Encoding": "gzip", "If-None-Match": img.headers["etag"]})
    assert again.status_code == 304 and again.headers["etag"] == '"thumb-3"'
    small = client.get("/", headers={**ME, "Accept-Encoding": "gzip"}, follow_redirects=False)
    assert small.status_code == 302 and "content-encoding" not in small.headers

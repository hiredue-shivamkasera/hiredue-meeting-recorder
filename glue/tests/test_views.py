from datetime import date, datetime, timedelta, timezone

from recorder_glue import views

IST = timezone(timedelta(hours=5, minutes=30))


def test_transcript_rows_give_seconds_and_name_the_speaker_once_per_turn():
    rows = views.transcript_rows(["[00:00:05] Shivam: Chalo shuru karte hain", "[00:00:09] Shivam: pehle hiring", "[01:02:03] Sanglap: haan", "garbled line"])
    assert [r["t"] for r in rows] == [5, 9, 3723, None]
    assert [r["first"] for r in rows] == [True, False, True, False]
    assert rows[2]["stamp"] == "1:02:03" and rows[0]["stamp"] == "0:05"
    assert rows[3]["text"] == "garbled line"  # kept, not dropped: losing a transcript line silently is worse than an unstamped row


def test_transcript_rows_shift_to_video_time():
    # 42 seconds of silence before the first words: 0:00 in the transcript is 0:42 in the video.
    rows = views.transcript_rows(["[00:00:00] Shivam: hi", "[00:01:30] Asha: haan"], shift=42.0)
    assert [(r["t"], r["stamp"]) for r in rows] == [(42, "0:42"), (132, "2:12")]


def test_notes_html_escapes_markup_the_model_wrote():
    out = str(views.notes_html("## Summary\n- <script>alert(1)</script> shipped\n- [ ] Shivam: call Acme"))
    assert "<h2>Summary</h2>" in out and "<script>" not in out and "&lt;script&gt;" in out
    assert "[ ]" not in out  # checkboxes become plain bullets, as in the Doc


def test_notes_html_drops_links_and_images_that_would_run_script():
    # The notes come from a model reading what people said; a meeting where someone says a javascript: link must not produce one.
    out = str(views.notes_html("- [click](javascript:alert(1)) and [b](JAVASCRIPT:x) and ![x](data:text/html;base64,PHN2Zz4=) and [c]( vbscript:y)"))
    assert "javascript" not in out.lower() and "data:" not in out and "vbscript" not in out and "<img" not in out
    out = str(views.notes_html("- [doc](https://docs.google.com/d/1) and [mail](mailto:a@hiredue.com)"))
    assert 'href="https://docs.google.com/d/1"' in out and 'href="mailto:a@hiredue.com"' in out and 'rel="noopener noreferrer"' in out


def test_duration_labels():
    assert views.duration_label(None) == "" and views.duration_label(2520) == "42 min" and views.duration_label(3900) == "1 h 05 min"
    assert views.clock_label(2530) == "42:10" and views.clock_label(3900) == "1:05:00"


def row(bot, series=""):
    return {"bot_id": bot, "series_id": series}


def test_up_next_puts_series_then_folder_then_recent_without_repeats():
    rows = [row("a"), row("b", "s1"), row("c"), row("d", "s1"), row("e"), row("me", "s1")]
    out = views.up_next("me", "s1", {7, 9}, rows, {"c": {3, 9}, "d": {7}}, limit=4)
    assert [(r["bot_id"], r["reason"]) for r in out] == [("b", "series"), ("d", "series"), ("c", "folder"), ("a", "recent")]  # c shares folder 9 with this recording


def test_folder_options_carry_paths_and_everything_below_each_folder():
    tree = [{"id": 1, "name": "Sales", "parent_id": None, "count": 0, "children": [{"id": 2, "name": "Acme", "parent_id": 1, "count": 3, "children": [{"id": 3, "name": "Calls", "parent_id": 2, "count": 1, "children": []}]}]}, {"id": 4, "name": "Hiring", "parent_id": None, "count": 0, "children": []}]
    opts = views.folder_options(tree)
    assert [o["path"] for o in opts] == ["Sales", "Sales / Acme", "Sales / Acme / Calls", "Hiring"]
    assert opts[0]["below"] == {1, 2, 3} and opts[3]["below"] == {4}
    assert [o["deep"] for o in opts] == [4, 4, 1, 0]  # Sales shows what is inside Acme and Calls too
    assert [f["name"] for f in views.folder_trail(opts, 3)] == ["Sales", "Acme", "Calls"]


def block(start, minutes, title="x"):
    return {"title": title, "start": start.isoformat(), "end": (start + timedelta(minutes=minutes)).isoformat(), "kind": "recorded"}


def test_week_grid_places_blocks_and_splits_overlaps_into_lanes():
    mon = date(2026, 12, 14)
    t = datetime(2026, 12, 15, 10, 0, tzinfo=IST)
    items = [block(t, 60, "a"), block(t + timedelta(minutes=30), 60, "b"), block(t + timedelta(hours=3), 30, "c")]
    g = views.week_grid(items, mon, now=datetime(2026, 12, 15, 11, 30, tzinfo=IST), hour_px=48)
    tue = g["days"][1]
    assert [d["dow"] for d in g["days"]][0] == "Mon" and tue["today"]
    a, b, c = tue["blocks"]
    assert a["top"] == 2 * 48 and a["height"] == 46 and (a["lane"], a["lanes"]) == (0, 2) and (b["lane"], b["lanes"]) == (1, 2)
    assert (c["lane"], c["lanes"]) == (0, 1)  # a later block does not inherit the earlier cluster's width
    assert g["now_top"] == int(3.5 * 48) and g["now_col"] == 1


def test_week_grid_reaches_the_current_hour_late_at_night():
    g = views.week_grid([], date(2026, 12, 14), now=datetime(2026, 12, 20, 22, 40, tzinfo=IST), hour_px=48)
    assert g["hours"][-1] == 22 and g["now_top"] == (22 - 8) * 48 + 32 and g["now_col"] == 6


def test_week_grid_grows_to_fit_an_early_meeting():
    g = views.week_grid([block(datetime(2026, 12, 14, 6, 30, tzinfo=IST), 30)], date(2026, 12, 14), now=datetime(2026, 1, 1, tzinfo=IST))
    assert g["hours"][0] == 6 and g["now_top"] is None


def test_month_grid_covers_whole_weeks_and_counts_overflow():
    d = datetime(2026, 12, 3, 9, 0, tzinfo=IST)
    weeks = views.month_grid([block(d + timedelta(hours=i), 30) for i in range(5)], date(2026, 12, 1), today=date(2026, 12, 20))
    assert weeks[0][0]["date"] == date(2026, 11, 30) and all(len(w) == 7 for w in weeks) and weeks[-1][-1]["date"] == date(2027, 1, 3)
    cell = next(c for w in weeks for c in w if c["date"] == date(2026, 12, 3))
    assert len(cell["blocks"]) == 3 and cell["more"] == 2

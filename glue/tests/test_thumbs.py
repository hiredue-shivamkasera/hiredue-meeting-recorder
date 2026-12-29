import pytest

from recorder_glue import thumbs
from recorder_glue.jobs import JobStore
from recorder_glue.thumbs import Thumbnailer, head_count_segments, peak_moment, strip_command, strip_plan, thumb_command

BOT = "HireDue Recorder"
T0 = 1_766_000_000_000  # recording start, epoch ms


def ev(name, kind, at_s, uuid=None):
    return {"participant_name": name, "participant_uuid": uuid or name, "participant_is_host": False, "event_type": kind, "timestamp_ms": T0 + int(at_s * 1000)}


def test_peak_is_the_middle_of_the_longest_stretch_with_the_most_people():
    events = [ev(BOT, "join", 0), ev("A", "join", 10), ev("B", "join", 100), ev("C", "join", 200), ev("C", "leave", 300), ev("C", "join", 1000), ev("A", "leave", 1600)]
    # Three people from 200-300 s (100 s) and from 1000-1600 s (600 s): the longer stretch wins, midpoint 1300 s.
    assert peak_moment(events, BOT, T0, 1800) == pytest.approx(1300)


def test_the_bots_own_join_does_not_count_as_a_person():
    events = [ev(BOT, "join", 0), ev("A", "join", 600), ev("A", "leave", 700)]
    assert peak_moment(events, BOT, T0, 1800) == pytest.approx(650)


def test_someone_who_leaves_and_rejoins_is_counted_again_only_while_present():
    events = [ev("A", "join", 0), ev("B", "join", 0), ev("B", "leave", 100), ev("B", "join", 1000), ev("B", "leave", 1100)]
    segs = head_count_segments(events, BOT, (T0, T0 + 1_800_000))
    assert [(round((a - T0) / 1000), round((b - T0) / 1000), n) for a, b, n in segs] == [(0, 100, 2), (100, 1000, 1), (1000, 1100, 2), (1100, 1800, 1)]
    assert peak_moment(events, BOT, T0, 1800) == pytest.approx(50)  # two equal 100 s stretches: the first wins


def test_two_devices_of_one_person_count_once():
    events = [ev("A", "join", 0, uuid="a-laptop"), ev("A", "join", 50, uuid="a-phone"), ev("B", "join", 400), ev("A", "leave", 500, uuid="a-laptop"), ev("B", "leave", 900)]
    segs = head_count_segments(events, BOT, (T0, T0 + 1_000_000))
    assert [n for _, _, n in segs] == [1, 1, 2, 2, 1]  # A on two devices is one person; leaving the laptop keeps A in on the phone
    assert peak_moment(events, BOT, T0, 1000) == pytest.approx(650)


def test_no_events_falls_back_to_a_quarter_of_the_way_in():
    assert peak_moment([], BOT, T0, 2000) == 500
    assert peak_moment([ev(BOT, "join", 0)], BOT, T0, 2000) == 500  # only the bot
    assert peak_moment([ev("A", "join", 10)], BOT, None, 2000) == 500  # no recording start and no bot join to stand in for it


def test_the_frame_stays_off_the_first_and_last_seconds():
    assert peak_moment([ev("A", "join", 0), ev("A", "leave", 2)], BOT, T0, 1000) == 5
    assert peak_moment([ev("A", "join", 998)], BOT, T0, 1000) == 995


def test_ist_skewed_timestamps_are_read_the_way_that_fits_the_recording():
    skew = 19_800_000
    events = [{**e, "timestamp_ms": e["timestamp_ms"] - skew} for e in (ev("A", "join", 100), ev("B", "join", 200), ev("B", "leave", 400))]
    assert peak_moment(events, BOT, T0, 1800) == pytest.approx(300)


def test_without_a_recording_start_the_bots_join_stands_in():
    events = [ev(BOT, "join", 0), ev("A", "join", 100), ev("B", "join", 300), ev("B", "leave", 500)]
    assert peak_moment(events, BOT, None, 1800) == pytest.approx(400)


def test_strip_plan_caps_frames_and_lays_out_a_grid():
    assert strip_plan(3600) == {"interval_s": 30, "cols": 10, "rows": 12, "count": 119, "tile_w": 160, "tile_h": 90}
    assert strip_plan(3700) == {"interval_s": 31, "cols": 10, "rows": 12, "count": 119, "tile_w": 160, "tile_h": 90}
    assert strip_plan(100) == {"interval_s": 2, "cols": 10, "rows": 5, "count": 49, "tile_w": 160, "tile_h": 90}
    assert strip_plan(7) == {"interval_s": 2, "cols": 3, "rows": 1, "count": 3, "tile_w": 160, "tile_h": 90}


def test_ffmpeg_commands_seek_before_input_and_decode_keyframes_only():
    t = thumb_command("https://x/y.mp4?sig", 61.5, "/tmp/t.jpg")
    assert t[:3] == ["nice", "-n", "10"] and t.index("-ss") < t.index("-i") and "61.50" in t
    s = strip_command("https://x/y.mp4?sig", strip_plan(3600), "/tmp/s.jpg")
    assert s.index("-skip_frame") < s.index("-i") and s[s.index("-skip_frame") + 1] == "nokey"
    assert "fps=1/30," in s[s.index("-vf") + 1] and s[s.index("-vf") + 1].endswith("tile=10x12")


class FakeBlobs:
    configured = True

    def __init__(self, sizes):
        self.sizes = sizes
        self.uploaded = {}

    def size(self, name):
        return self.sizes.get(name)

    def playback_url(self, name):
        return f"https://acct.s3.ap-south-1.amazonaws.com/{name}?sig"

    def upload(self, name, path, content_type):
        with open(path, "rb") as f:
            self.uploaded[name] = (f.read(), content_type)


class FakeAttendee:
    def participant_events(self, bot_id):
        return [ev(BOT, "join", 0), ev("A", "join", 10), ev("B", "join", 600), ev("B", "leave", 800)]

    def recording(self, bot_id):
        return {"url": f"https://acct.s3.ap-south-1.amazonaws.com/{bot_id}.mp4?sig"}


class FakeFfmpeg:
    def __init__(self, fail_on=()):
        self.cmds = []
        self.fail_on = fail_on

    def __call__(self, cmd, **kw):
        self.cmds.append(cmd)
        tool = "ffprobe" if cmd[0] == "ffprobe" else ("strip" if "-skip_frame" in cmd else "thumb")
        if tool in self.fail_on:
            return type("P", (), {"returncode": 1, "stdout": "", "stderr": "boom"})()
        if tool == "ffprobe":
            return type("P", (), {"returncode": 0, "stdout": "1800.0\n", "stderr": ""})()
        with open(cmd[-1], "wb") as f:
            f.write(b"\xff\xd8jpeg")
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()


def done_job(jobs, bot_id, start, **state):
    jobs.seed(bot_id, meta={"title": bot_id, "start_time": start}, attended=["A"], recording_started_ms=T0, **state)
    jobs.mark(bot_id, "done")


class PopenShim:
    """subprocess.Popen over a run-style fake: the command finishes at once."""

    def __init__(self, run, cmd):
        p = run(cmd)
        self.returncode, self._err = p.returncode, p.stderr

    def communicate(self, timeout=None):
        return "", self._err

    def kill(self):
        pass


def thumbnailer(tmp_path, jobs, blobs, run, busy=lambda: False, popen=None):
    return Thumbnailer(jobs=jobs, blobs=blobs, attendee=FakeAttendee(), bot_name=BOT, bucket="acct", work_dir=str(tmp_path), busy=busy, run=run, popen=popen or (lambda cmd, **kw: PopenShim(run, cmd)), sleep=lambda s: None)


def test_thumbnail_and_filmstrip_are_made_newest_first_and_stored(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_old", "2026-11-01T10:00:00Z", blob_name="bot_old.mp4")
    done_job(jobs, "bot_new", "2026-12-01T10:00:00Z", blob_name="bot_new.mp4")
    blobs, ff = FakeBlobs({"bot_old.mp4": 10, "bot_new.mp4": 10}), FakeFfmpeg()
    t = thumbnailer(tmp_path, jobs, blobs, ff)
    assert t.candidates() == ["bot_new", "bot_old"]
    assert t.run_once() == 2
    st = jobs.state("bot_new")
    assert st["thumb"] == "thumbs/bot_new.jpg" and st["thumb_at_s"] == pytest.approx(700) and st["strip"]["count"] == 119 and st["strip"]["blob"] == "thumbs/bot_new-strip.jpg"
    assert blobs.uploaded["thumbs/bot_new.jpg"][1] == "image/jpeg" and "thumbs/bot_old-strip.jpg" in blobs.uploaded
    assert t.candidates() == [] and list((tmp_path / "thumbs").iterdir()) == []  # local JPEGs cleaned up


def test_missing_or_empty_mp4_is_marked_video_missing(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_zero", "2026-11-02T10:00:00Z", blob_name="bot_zero.mp4")
    done_job(jobs, "bot_gone", "2026-11-03T10:00:00Z", blob_name="bot_gone.mp4")
    done_job(jobs, "bot_nofile", "2026-11-04T10:00:00Z", blob_name=None)
    ff = FakeFfmpeg()
    thumbnailer(tmp_path, jobs, FakeBlobs({"bot_zero.mp4": 0}), ff).run_once()
    assert all(jobs.state(b)["video_missing"] for b in ("bot_zero", "bot_gone", "bot_nofile"))
    assert ff.cmds == []


def test_one_bad_recording_is_tried_three_times_and_never_stops_the_rest(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_bad", "2026-12-02T10:00:00Z", blob_name="bot_bad.mp4")
    done_job(jobs, "bot_ok", "2026-12-01T10:00:00Z", blob_name="bot_ok.mp4")

    class Ff(FakeFfmpeg):
        def __call__(self, cmd, **kw):
            if any("bot_bad" in c for c in cmd) and cmd[0] != "ffprobe":
                return type("P", (), {"returncode": 1, "stdout": "", "stderr": "moov atom not found"})()
            return super().__call__(cmd, **kw)

    t = thumbnailer(tmp_path, jobs, FakeBlobs({"bot_bad.mp4": 9, "bot_ok.mp4": 9}), Ff())
    assert t.run_once() == 4
    bad = jobs.state("bot_bad")
    assert bad["thumb_attempts"] == 3 and "moov atom not found" in bad["thumb_error"] and "thumb" not in bad
    assert jobs.state("bot_ok")["thumb"] == "thumbs/bot_ok.jpg"
    assert t.candidates() == []


def test_a_failed_filmstrip_keeps_the_thumbnail(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_1", "2026-12-01T10:00:00Z", blob_name="bot_1.mp4")
    thumbnailer(tmp_path, jobs, FakeBlobs({"bot_1.mp4": 9}), FakeFfmpeg(fail_on=("strip",))).run_once()
    st = jobs.state("bot_1")
    assert st["thumb"] and st["strip"] is None and "boom" in st["strip_error"]


def test_waits_while_a_bot_is_in_a_call(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_1", "2026-12-01T10:00:00Z", blob_name="bot_1.mp4")
    answers = iter([True, True, False])
    slept = []
    t = thumbnailer(tmp_path, jobs, FakeBlobs({"bot_1.mp4": 9}), FakeFfmpeg(), busy=lambda: next(answers))
    t.sleep = slept.append
    t.run_once()
    assert slept[:2] == [thumbs.BUSY_WAIT_S, thumbs.BUSY_WAIT_S] and jobs.state("bot_1")["thumb"]


def test_skipped_and_unfinished_recordings_get_no_thumbnail(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_skip", "2026-12-01T10:00:00Z", skipped="nobody joined")
    jobs.seed("bot_running", meta={"title": "x"}, attended=["A"])
    assert thumbnailer(tmp_path, jobs, FakeBlobs({}), FakeFfmpeg()).candidates() == []


def test_old_recording_without_blob_name_asks_attendee_once(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_v1", "2026-10-01T10:00:00Z")
    thumbnailer(tmp_path, jobs, FakeBlobs({"bot_v1.mp4": 9}), FakeFfmpeg()).run_once()
    assert jobs.state("bot_v1")["blob_name"] == "bot_v1.mp4" and jobs.state("bot_v1")["thumb"]


def test_a_filmstrip_running_when_a_bot_joins_is_killed_and_requeued_without_using_a_try(tmp_path):
    import subprocess

    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_1", "2026-12-01T10:00:00Z", blob_name="bot_1.mp4")
    killed = []

    class Hanging:
        returncode = -9

        def __init__(self, cmd, **kw):
            pass

        def communicate(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("ffmpeg", timeout)
            return "", ""

        def kill(self):
            killed.append(True)

    calls = iter([False, True])  # idle when the work starts, a call begins while the filmstrip runs
    t = thumbnailer(tmp_path, jobs, FakeBlobs({"bot_1.mp4": 9}), FakeFfmpeg(), busy=lambda: next(calls), popen=Hanging)
    assert t.attempt("bot_1") is False and killed == [True]
    st = jobs.state("bot_1")
    assert "thumb" not in st and not st.get("thumb_attempts") and t.candidates() == ["bot_1"]


def test_signed_links_never_reach_the_log_or_the_state(tmp_path, caplog):
    url = "https://acct.s3.ap-south-1.amazonaws.com/bot_1.mp4?X-Amz-Credential=ASIA&X-Amz-Security-Token=SECRETSIG&X-Amz-Signature=SECRETSIG"
    assert "SECRETSIG" not in thumbs.scrub(f"{url}: Invalid data found") and "bot_1.mp4?[redacted]" in thumbs.scrub(url)
    assert thumbs.scrub("X-Amz-Signature=SECRETSIG&x=1 first=2") == "X-Amz-Signature=[redacted]&x=1 first=2"
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_1", "2026-12-01T10:00:00Z", blob_name="bot_1.mp4")

    class Ff(FakeFfmpeg):
        def __call__(self, cmd, **kw):
            if cmd[0] != "ffprobe":
                return type("P", (), {"returncode": 1, "stdout": "", "stderr": f"{cmd[cmd.index('-i') + 1]}: moov atom not found"})()
            return super().__call__(cmd, **kw)

    class Blobs(FakeBlobs):
        def playback_url(self, name):
            return url

    with caplog.at_level("INFO"):
        thumbnailer(tmp_path, jobs, Blobs({"bot_1.mp4": 9}), Ff()).attempt("bot_1")
    assert "moov atom" in jobs.state("bot_1")["thumb_error"] and "SECRETSIG" not in jobs.state("bot_1")["thumb_error"]
    assert "SECRETSIG" not in caplog.text


def test_the_check_pass_marks_failed_and_unattended_bots_with_an_empty_mp4(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    jobs.seed("bot_failed", meta={"title": "ad-hoc"}, blob_name="bot_failed.mp4")
    jobs.mark("bot_failed", "failed", error="boom")
    jobs.seed("bot_ok", meta={"title": "fine"}, attended=["A"], blob_name="bot_ok.mp4")
    jobs.mark("bot_ok", "done")
    jobs.seed("bot_v1", meta={"title": "old"})  # no blob_name yet: Attendee is asked
    jobs.mark("bot_v1", "failed")
    jobs.seed("bot_live", meta={"title": "now"})  # still being processed: left alone
    t = thumbnailer(tmp_path, jobs, FakeBlobs({"bot_failed.mp4": 0, "bot_ok.mp4": 9}), FakeFfmpeg())
    assert t.check_videos() == 2
    assert jobs.state("bot_failed")["video_missing"] and jobs.state("bot_v1")["video_missing"]
    assert not jobs.state("bot_ok").get("video_missing") and jobs.state("bot_ok")["video_checked_at"]
    assert "video_checked_at" not in jobs.state("bot_live")
    assert t.check_videos() == 0  # each recording is looked at once


def test_background_writes_do_not_reorder_recent_jobs(tmp_path):
    from recorder_glue.youtube_check import check_youtube

    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    done_job(jobs, "bot_1", "2026-12-01T10:00:00Z", blob_name="bot_1.mp4", video_id="v1")
    before = jobs.get("bot_1")["updated_at"]
    thumbnailer(tmp_path, jobs, FakeBlobs({"bot_1.mp4": 9}), FakeFfmpeg()).run_once()
    check_youtube(jobs, lambda ids: {v: None for v in ids})
    st = jobs.get("bot_1")
    assert st["state"]["thumb"] and st["state"]["youtube_removed"] and st["updated_at"] == before

from datetime import datetime, timezone

from recorder_glue import dashboard
from recorder_glue.jobs import JobStore
from recorder_glue.pipeline import request_action
from recorder_glue.youtube_check import check_youtube, removal_reason

from test_app import as_user, seeded
from test_pipeline import make

NOW = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)
FINE = {"upload": "processed", "rejection": "", "failure": "", "privacy": "unlisted"}


def test_removal_reason_reads_youtubes_status():
    assert removal_reason(None) == "YouTube no longer lists the video"
    assert removal_reason({"upload": "rejected", "rejection": "termsOfUse"}) == "YouTube marked the upload rejected (termsOfUse)"
    assert removal_reason({"upload": "deleted"}) == "YouTube marked the upload deleted"
    assert removal_reason(FINE) is None and removal_reason({"upload": "uploaded"}) is None  # still processing is not removed


def test_check_asks_in_batches_of_50_and_flags_only_removed_videos(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    for i in range(120):
        jobs.seed(f"bot_{i}", video_id=f"v{i}", video_confirmed="succeeded", actions={"youtube": {"status": "done"}})
    jobs.seed("bot_none", meta={"title": "no video"})
    calls = []

    def videos_status(ids):
        calls.append(len(ids))
        return {v: (None if v == "v7" else {**FINE, "upload": "rejected", "rejection": "copyright"} if v == "v99" else FINE) for v in ids}

    assert check_youtube(jobs, videos_status, NOW) == {"checked": 120, "removed": 2, "restored": 0}
    assert sorted(calls) == [20, 50, 50]
    st = jobs.state("bot_7")
    assert st["youtube_removed"] == {"at": NOW.isoformat(), "reason": "YouTube no longer lists the video", "video_id": "v7"}
    assert st["actions"]["youtube"]["status"] == ""  # the Upload to YouTube button is offered again
    assert "copyright" in jobs.state("bot_99")["youtube_removed"]["reason"] and not jobs.state("bot_8").get("youtube_removed")
    assert check_youtube(jobs, videos_status, NOW)["removed"] == 0  # already flagged: no second write


def test_a_video_that_comes_back_is_unflagged(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    jobs.seed("bot_1", video_id="v1", video_confirmed="succeeded", youtube_removed={"at": "x", "reason": "gone", "video_id": "v1"})
    assert check_youtube(jobs, lambda ids: {v: FINE for v in ids}, NOW)["restored"] == 1
    assert not jobs.state("bot_1")["youtube_removed"]


def test_a_removed_video_is_never_linked(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.save_state("bot_1", video_id="v1", video_confirmed="succeeded", youtube_removed={"at": "x", "reason": "YouTube no longer lists the video", "video_id": "v1"})
    me = as_user("a@hiredue.com")
    d = client.get("/data/recordings/bot_1", headers=me).json()
    assert d["youtube_url"] is None and d["youtube_removed"] is True and d["links"]["youtube"] == "" and d["youtube_removed_reason"]
    row = dashboard.recorded_meetings([worker.jobs.get("bot_1")], "a@hiredue.com", ("shivam.kasera@hiredue.com",))[0]
    assert row["video"] == "" and row["youtube_removed"]
    worker.jobs.save_state("bot_1", youtube_removed=None)
    assert client.get("/data/recordings/bot_1", headers=me).json()["youtube_url"] == "https://youtu.be/v1"


def test_uploading_again_after_removal_makes_a_new_video_and_clears_the_flag(tmp_path):
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    request_action(jobs, "bot_1", "youtube", "a@hiredue.com")
    p.run_action("bot_1", "youtube")
    check_youtube(jobs, lambda ids: {v: None for v in ids}, NOW)
    entry, queued = request_action(jobs, "bot_1", "youtube", "a@hiredue.com")
    assert queued
    g_ids = iter(["vid_new"])
    g.upload_video = lambda path, title, description, privacy="private": next(g_ids)
    st = p.run_action("bot_1", "youtube")
    assert st["video_id"] == "vid_new" and st["video_confirmed"] == "succeeded" and not st["youtube_removed"] and st["removed_video_ids"] == ["vid123"]
    assert g.playlist[-1] == ("PL1", "vid_new")


def test_no_upload_or_drive_copy_without_a_video_file(tmp_path):
    p, att, g, jobs = make(tmp_path)
    p.run("bot_1")
    jobs.save_state("bot_1", video_missing=True)
    for action in ("youtube", "drive_share"):
        try:
            request_action(jobs, "bot_1", action, "a@hiredue.com")
            raise AssertionError("queued")
        except ValueError as e:
            assert "no video file" in str(e)
    assert request_action(jobs, "bot_1", "doc", "a@hiredue.com")[1]

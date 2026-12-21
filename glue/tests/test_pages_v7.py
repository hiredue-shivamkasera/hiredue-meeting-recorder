"""v7: Upload video (browser straight to Blob, then transcribed and written up like a recording) and the Health page's resource usage (CPU, memory, disk, Blob storage)."""
import json
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest

from recorder_glue import app as app_mod
from recorder_glue import thumbs as thumbs_mod
from recorder_glue import uploads as up
from recorder_glue import usage
from recorder_glue.attendee import AttendeeClient, NotAnAttendeeBot
from recorder_glue.blob import RecordingBlobs
from recorder_glue.config import Settings
from recorder_glue.jobs import JobStore
from tests.test_app import as_user
from tests.test_pages_v4 import ME, site  # noqa: F401  (site is a fixture)
from tests.test_pipeline import make as make_pipeline

HTML = {**ME, "Accept": "text/html"}
JSON = {**ME, "Accept": "application/json"}
GUEST = as_user("guest@example.com")
KEY = "a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2U="
GOOD = {"filename": "Acme call.mp4", "size": 52_428_800, "content_type": "video/mp4", "title": "", "start": "2026-12-18T15:30", "people": "rahul@acme.in, b@hiredue.com", "folder_ids": []}


# The write link: one blob, write and create only, a few hours.

def test_the_upload_link_writes_one_blob_and_nothing_else():
    blobs = RecordingBlobs("stmeetrec", KEY, "recordings")
    now = datetime(2026, 12, 21, 6, 0, tzinfo=timezone.utc)
    url = blobs.upload_url("uploads/abc/Acme-call.mp4", now=now)
    parts = urlsplit(url)
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert parts.scheme == "https" and parts.hostname == "stmeetrec.blob.core.windows.net"
    assert unquote(parts.path) == "/recordings/uploads/abc/Acme-call.mp4"
    assert q["sr"] == "b"  # this blob, not the container
    assert sorted(q["sp"]) == ["c", "w"]  # no read, delete, list or add
    assert q["spr"] == "https"
    expiry = datetime.fromisoformat(q["se"].replace("Z", "+00:00"))
    assert timedelta(hours=2) <= expiry - now <= timedelta(hours=3)
    with pytest.raises(ValueError):
        blobs.upload_url("bot_1-rec_1.mp4")  # never a link that could overwrite a recording
    with pytest.raises(ValueError):
        blobs.delete_upload("bot_1-rec_1.mp4")


# Who may upload.

def test_only_hiredue_people_and_founders_see_and_use_upload(site, monkeypatch):
    client, worker = site
    for path in ("/meetings", "/directories"):
        html = client.get(path, headers=HTML).text
        assert 'href="#upload-video"' in html and 'id="upload-video"' in html and "data-upload" in html, path
        assert html.index('href="#upload-video"') < html.index('href="#send-recorder"'), path  # beside Send recorder in the header
        guest = client.get(path, headers={**GUEST, "Accept": "text/html"}).text
        assert "upload-video" not in guest, path
    assert client.post("/data/uploads", json=GOOD, headers={**GUEST, **{"Accept": "application/json"}}).status_code == 403
    r = client.post("/data/uploads", json=GOOD, headers=JSON)
    assert r.status_code == 201
    uid = r.json()["id"]
    assert client.post(f"/data/uploads/{uid}/complete", headers={**GUEST, "Accept": "application/json"}).status_code == 403
    assert client.post(f"/data/uploads/{uid}/complete", headers={**as_user("other@hiredue.com"), "Accept": "application/json"}).status_code == 404  # someone else's upload


# Validation.

@pytest.mark.parametrize("change, words", [
    ({"filename": "notes.pdf", "content_type": "application/pdf"}, "not a file the recorder takes"),
    ({"filename": "call.mp4", "content_type": "video/quicktime"}, "does not match"),
    ({"filename": "call.mov", "content_type": "audio/mpeg"}, "does not match"),
    ({"size": 0}, "empty"),
    ({"size": 9 * 1024**3}, "limit is 8 GB"),
    ({"size": "lots"}, "size is missing"),
    ({"people": "not an address"}, "No email address"),
    ({"start": "yesterday"}, "Pick a date"),
    ({"start": "2099-01-01T10:00"}, "future"),
    ({"title": "x" * 201}, "under 200"),
])
def test_uploads_are_checked_on_the_server(site, change, words):
    client, _ = site
    r = client.post("/data/uploads", json={**GOOD, **change}, headers=JSON)
    assert r.status_code == 400 and words in r.json()["detail"], r.json()


def test_accepted_types_and_defaults():
    now = datetime(2026, 12, 21, 6, 0, tzinfo=timezone.utc)
    for name, ctype in (("a.mov", "video/quicktime"), ("a.webm", "video/webm"), ("a.mkv", ""), ("a.MKV", "video/x-matroska"), ("a.m4a", "audio/x-m4a"), ("a.mp3", "audio/mpeg"), ("a.wav", "audio/wav")):
        assert up.check_request({"filename": name, "size": 10, "content_type": ctype}, now)["filename"] == name
    req = up.check_request({"filename": "Sales call.mp4", "size": 10, "content_type": "video/mp4", "people": "Asha <A@HireDue.com>; a@hiredue.com"}, now)
    assert req["title"] == "Sales call" and req["start_time"] == now.isoformat() and req["people"] == ["a@hiredue.com"]
    assert up.check_request({**req, "content_type": "video/mp4", "start": "2026-12-18T15:30"}, now)["start_time"] == "2026-12-18T10:00:00+00:00"  # 15:30 IST
    assert up.safe_name("Réunion: équipe / Q4?.MOV") == "Reunion-equipe-Q4.mov"


def test_an_unknown_folder_is_refused_before_anything_is_signed(site):
    client, _ = site
    assert client.post("/data/uploads", json={**GOOD, "folder_ids": [999]}, headers=JSON).status_code == 404


# Complete: the blob is checked and becomes a recording.

class Storage:
    """RecordingBlobs' storage calls, faked: sizes by blob name, copies made by finalize_upload, deletes."""

    def __init__(self, monkeypatch, size=None):
        self.sizes, self.copies, self.deleted = {}, [], []
        self.default = size
        store = self
        monkeypatch.setattr(RecordingBlobs, "size", lambda self, name: store.sizes.get(name, store.default if name.startswith("uploads/") else None))

        def finalize(self, src, dst, expect):
            store.copies.append((src, dst))
            store.sizes[dst] = store.sizes.pop(src, store.default)
            return store.sizes[dst]

        monkeypatch.setattr(RecordingBlobs, "finalize_upload", finalize)
        monkeypatch.setattr(RecordingBlobs, "delete_upload", lambda self, name: store.deleted.append(name) or True)


def start(client, **change):
    r = client.post("/data/uploads", json={**GOOD, **change}, headers=JSON)
    assert r.status_code == 201, r.text
    return r.json()


def test_complete_makes_a_recording_from_the_blob(site, monkeypatch):
    client, worker = site
    folder = client.post("/data/folders", json={"name": "Sales"}, headers=JSON).json()
    started = start(client, folder_ids=[folder["id"]])
    assert started["block_bytes"] == 8 * 1024 * 1024 and started["expires_in_s"] == 3 * 3600
    storage = Storage(monkeypatch)
    sizes = storage.sizes
    r = client.post(f"/data/uploads/{started['id']}/complete", headers=JSON)
    assert r.status_code == 409 and worker.queued == []  # nothing in storage yet
    record = app_mod.UploadStore(worker.jobs._path).get(started["id"])
    sizes[record["blob_name"]] = GOOD["size"] - 1
    assert client.post(f"/data/uploads/{started['id']}/complete", headers=JSON).status_code == 409  # a short file is not a recording
    sizes[record["blob_name"]] = GOOD["size"]
    r = client.post(f"/data/uploads/{started['id']}/complete", headers=JSON)
    assert r.status_code == 201
    bot_id = r.json()["bot_id"]
    assert bot_id.startswith("up_") and r.json()["url"] == f"/r/{bot_id}"
    assert worker.queued == [("recording", bot_id)]
    st = worker.jobs.state(bot_id)
    assert st["source"] == "upload" and st["uploaded_by"] == "a@hiredue.com" and st["blob_name"] == f"uploaded/{bot_id}.mp4"
    assert storage.copies == [(record["blob_name"], f"uploaded/{bot_id}.mp4")]  # every later reader uses the copy the write link cannot reach
    assert app_mod.UploadStore(worker.jobs._path).get(started["id"])["bot_id"] == bot_id
    assert st["meta"]["title"] == "Acme call" and st["meta"]["date"] == "2026-12-18" and st["meta"]["start_time"] == "2026-12-18T10:00:00+00:00"
    assert [p["email"] for p in st["event"]["people"]] == ["a@hiredue.com", "rahul@acme.in", "b@hiredue.com"]
    assert st["upload"]["size"] == GOOD["size"] and st["upload"]["audio_only"] is False and "video_missing" not in st
    assert app_mod.FolderStore(worker.jobs._path).folders_of(bot_id)[0]["name"] == "Sales"
    again = client.post(f"/data/uploads/{started['id']}/complete", headers=JSON)
    assert again.status_code == 201 and again.json()["bot_id"] == bot_id and len(worker.queued) == 1  # pressing twice makes one recording
    # Access as invitees: HireDue people named on the upload can open it; outsiders cannot.
    assert client.get(f"/r/{bot_id}", headers={**as_user("b@hiredue.com"), "Accept": "text/html"}).status_code == 200
    assert client.get(f"/r/{bot_id}", headers={**as_user("c@hiredue.com"), "Accept": "text/html"}).status_code == 404


def test_an_audio_upload_is_transcript_only(site, monkeypatch):
    client, worker = site
    s = start(client, filename="voice memo.m4a", content_type="audio/x-m4a")
    Storage(monkeypatch, GOOD["size"])
    bot_id = client.post(f"/data/uploads/{s['id']}/complete", headers=JSON).json()["bot_id"]
    st = worker.jobs.state(bot_id)
    assert st["video_missing"] is True and st["upload"]["audio_only"] and st["upload"]["serve_type"] == "audio/mp4"


def test_cancel_marks_the_upload_and_deletes_what_arrived(site, monkeypatch):
    client, worker = site
    s = start(client)
    deleted = []
    monkeypatch.setattr(RecordingBlobs, "delete_upload", lambda self, name: deleted.append(name) or True)
    assert client.post(f"/data/uploads/{s['id']}/cancel", headers=JSON).json() == {"status": "cancelled"}
    assert deleted and deleted[0].startswith(f"uploads/{s['id']}/")
    assert client.post(f"/data/uploads/{s['id']}/complete", headers=JSON).status_code == 409


def test_abandoned_uploads_are_swept_after_a_day(tmp_path):
    store = up.UploadStore(str(tmp_path / "j.sqlite3"))
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    req = up.check_request({"filename": "a.mp4", "size": 1, "content_type": "video/mp4"}, now)
    old = store.create(req, "a@hiredue.com", now=now - timedelta(hours=25))
    fresh = store.create(req, "a@hiredue.com", now=now - timedelta(hours=1))
    done = store.create(req, "a@hiredue.com", now=now - timedelta(hours=30))
    store.set_status(done["id"], "complete", "up_x")

    class Blobs:
        deleted = []

        def delete_upload(self, name):
            self.deleted.append(name)
            return True

    assert up.sweep(store, Blobs(), now) == 1
    assert Blobs.deleted == [old["blob_name"]] and store.get(old["id"])["status"] == "abandoned"
    assert store.get(fresh["id"])["status"] == "pending" and store.get(done["id"])["status"] == "complete"


# Transcription: chunks, offsets, stitching.

def test_chunk_offsets_come_from_measured_lengths_and_stitch_in_order():
    durations = [600.4, 599.7, 31.0]
    assert up.offsets(durations) == pytest.approx([0.0, 600.4, 1200.1])
    parts = [[(0.0, "Speaker", "Namaste, let's start."), (65.2, "Speaker", "Numbers first.")], [(1.5, "Speaker A", "Second chunk.")], [(30.0, "Speaker", "Bye.")]]
    assert up.stitch(parts, durations) == ["[00:00:00] Speaker: Namaste, let's start.", "[00:01:05] Speaker: Numbers first.", "[00:10:01] Speaker A: Second chunk.", "[00:20:30] Speaker: Bye."]


def test_segments_use_timed_answers_and_spread_a_text_only_answer_over_the_chunk():
    timed = up.segments({"segments": [{"start": 3.2, "end": 5, "text": "  Hello  there "}, {"start": 9, "text": ""}, {"start": 12, "speaker": "B", "text": "Hi"}]}, 600)
    assert timed == [(3.2, "Speaker", "Hello there"), (12.0, "Speaker B", "Hi")]
    text = "One. " + "Two " * 70 + "end. Three? Haan, theek hai। Four!"
    spread = up.segments({"text": text}, 600)
    assert spread[0][0] == 0.0 and all(a[0] < b[0] for a, b in zip(spread, spread[1:])) and spread[-1][0] < 600
    assert [t[:6] for _, _, t in spread] == ["One.", "Two Tw", "Three?"]  # short sentences share a line up to LINE_CHARS; a long one stands alone
    assert " ".join(t for _, _, t in spread) == " ".join(text.split())
    assert up.segments({"text": ""}, 600) == []


def test_lines_match_the_watch_page_format():
    from recorder_glue import glossary, views

    lines = up.stitch([[(4.0, "Speaker", "ask hire due")]], [600.0])
    assert glossary.fix_lines(lines, glossary.parse("hire due -> HireDue")) == ["[00:00:04] Speaker: ask HireDue"]
    row = views.transcript_rows(lines, 0)[0]
    assert (row["t"], row["speaker"], row["text"]) == (4, "Speaker", "ask hire due")


def test_the_transcription_call_asks_for_times_and_falls_back_to_text(tmp_path):
    path = tmp_path / "chunk_0000.mp3"
    path.write_bytes(b"ID3")
    sent = []

    def post(url, **kw):
        sent.append((url, dict(kw["data"])))
        if kw["data"]["response_format"] == "verbose_json":
            return httpx.Response(400, json={"error": "unsupported"})
        return httpx.Response(200, json={"text": "hello"})

    assert up.transcribe_file("http://ai/v1", "k", "whisper-1", str(path), "HireDue team meeting.", post=post, sleep=lambda s: None) == {"text": "hello"}
    assert sent[0][0] == "http://ai/v1/audio/transcriptions" and sent[0][1]["prompt"] == "HireDue team meeting." and sent[0][1]["timestamp_granularities[]"] == "segment"
    assert sent[1][1]["response_format"] == "json"
    assert up.response_format("gpt-4o-mini-transcribe") == "json" and up.response_format("gpt-4o-transcribe-diarize") == "diarized_json"
    tries = []
    with pytest.raises(RuntimeError, match="3 tries"):
        up.transcribe_file("http://ai/v1", "k", "m", str(path), "", post=lambda url, **kw: tries.append(1) or httpx.Response(503, text="busy"), sleep=lambda s: None)
    assert len(tries) == 3


def test_audio_is_cut_mono_16k_low_bitrate_at_nice_10():
    cmd = up.extract_command("https://x/blob?sig=s", "/w/t")
    assert cmd[:3] == ["nice", "-n", "10"] and cmd[cmd.index("-threads") + 1] == "1"
    assert cmd[cmd.index("-ac") + 1] == "1" and cmd[cmd.index("-ar") + 1] == "16000" and cmd[cmd.index("-b:a") + 1] == "32k"
    assert cmd[cmd.index("-segment_time") + 1] == "600" and cmd[-1] == "/w/t/chunk_%04d.mp3"
    assert up.read_probe('{"streams":[{"codec_type":"video"},{"codec_type":"audio"}],"format":{"duration":"1234.5"}}') == {"duration_s": 1234.5, "video": True, "audio": True}
    assert up.read_probe('{"streams":[{"codec_type":"audio"}],"format":{}}') == {"duration_s": 0.0, "video": False, "audio": True}


# The processing lane, with ffmpeg and the transcription API faked.

class FakeMedia:
    """subprocess.run and Popen for ffprobe and the chunking ffmpeg: Popen writes n chunk files into the output folder."""

    def __init__(self, chunks=(600.3, 240.0), video=True):
        self.chunks = chunks
        self.video = video
        self.cmds = []

    def run(self, cmd, **kw):
        self.cmds.append(cmd)
        if "json" in cmd:
            streams = [{"codec_type": "audio"}] + ([{"codec_type": "video"}] if self.video else [])
            out = json.dumps({"streams": streams, "format": {"duration": str(sum(self.chunks))}})
        else:
            out = f"{self.chunks[int(re.search(r'chunk_(\d+)', cmd[-1]).group(1))]}\n"
        return type("P", (), {"returncode": 0, "stdout": out, "stderr": ""})()

    def popen(self, cmd, **kw):
        self.cmds.append(cmd)
        out = os.path.dirname(cmd[-1])
        for i in range(len(self.chunks)):
            with open(os.path.join(out, f"chunk_{i:04d}.mp3"), "wb") as f:
                f.write(b"ID3" + b"\0" * 100)
        return type("P", (), {"returncode": 0, "communicate": lambda self, timeout=None: ("", "")})()


class FakeBlobs:
    configured = True

    def playback_url(self, name, now=None, content_type="video/mp4"):
        return f"https://stmeetrec.blob.core.windows.net/recordings/{name}?sig=secret&se=x"

    def size(self, name):
        return 100


def seed_upload(jobs, bot_id="up_test1", filename="Acme call.mp4"):
    up_row = {"id": "u1", "filename": filename, "content_type": "video/mp4", "title": "Acme call", "start_time": "2026-12-18T10:00:00+00:00", "people": [], "blob_name": f"uploads/u1/{up.safe_name(filename)}"}
    jobs.seed(bot_id, **up.job_state({**up_row, "created_by": "a@hiredue.com"}, 100, lambda e: e.split("@")[0].title(), up.final_blob(bot_id, filename)))
    return bot_id


def processor(tmp_path, media, transcribe, busy=lambda: False):
    p, att, g, jobs = make_pipeline(tmp_path)
    p.blobs = FakeBlobs()
    done = []
    proc = up.UploadProcessor(jobs=jobs, blobs=p.blobs, settings=p.s, pipeline=lambda: p, busy=busy, on_done=lambda: done.append(1), run=media.run, popen=media.popen, transcribe=transcribe, sleep=lambda s: None)
    return proc, jobs, att, done


def test_an_upload_is_probed_cut_transcribed_stitched_and_written_up(tmp_path):
    media = FakeMedia()
    calls = []

    def transcribe(path, prompt):
        calls.append(os.path.basename(path))
        return {"text": f"Words from {os.path.basename(path)}."}

    proc, jobs, att, done = processor(tmp_path, media, transcribe)
    bot = seed_upload(jobs)
    assert proc.process(bot) is True
    job = jobs.get(bot)
    st = job["state"]
    assert job["status"] == "done" and done == [1]
    assert calls == ["chunk_0000.mp3", "chunk_0001.mp3"]
    assert st["transcript_lines"] == ["[00:00:00] Speaker: Words from chunk_0000.mp3.", "[00:10:00] Speaker: Words from chunk_0001.mp3."]
    assert st["duration_s"] == 840 and st["media"] == {"video": True, "audio": True} and not st.get("video_missing")
    assert st["notes_md"].startswith("## Summary") and st["blurb"] and "upload_parts" not in st
    assert att.recording_calls == 0  # Attendee was never asked
    assert not os.listdir(os.path.join(str(tmp_path), "work", "uploads"))  # the chunks are gone


def test_a_failed_chunk_fails_the_job_with_its_error_and_retry_resumes(tmp_path):
    media = FakeMedia(chunks=(600.0, 600.0, 10.0))
    calls = []

    def transcribe(path, prompt):
        calls.append(os.path.basename(path))
        if os.path.basename(path) == "chunk_0001.mp3" and calls.count("chunk_0001.mp3") == 1:
            raise RuntimeError("transcription answered 500 for https://x?sig=secret")
        return {"segments": [{"start": 1.0, "text": os.path.basename(path)}]}

    proc, jobs, _, _ = processor(tmp_path, media, transcribe)
    bot = seed_upload(jobs)
    assert proc.process(bot) is False
    job = jobs.get(bot)
    assert job["status"] == "failed" and "transcription answered 500" in job["last_error"] and "secret" not in job["last_error"]
    assert list(job["state"]["upload_parts"]) == ["0"]
    assert proc.process(bot) is True
    assert calls == ["chunk_0000.mp3", "chunk_0001.mp3", "chunk_0001.mp3", "chunk_0002.mp3"]  # chunk 0 was not sent twice
    assert jobs.state(bot)["transcript_lines"] == ["[00:00:01] Speaker: chunk_0000.mp3", "[00:10:01] Speaker: chunk_0001.mp3", "[00:20:01] Speaker: chunk_0002.mp3"]


def test_an_audio_upload_skips_the_video_and_a_bot_in_a_call_pauses_the_cut(tmp_path):
    media = FakeMedia(chunks=(30.0,), video=False)
    proc, jobs, _, _ = processor(tmp_path, media, lambda path, prompt: {"text": "Hi."})
    bot = seed_upload(jobs, "up_audio", "memo.m4a")
    assert proc.process(bot) and jobs.state(bot)["video_missing"] is True
    states = iter([False, True])  # idle when it starts, then a bot joins while ffmpeg runs
    slow = FakeMedia()

    class Slow:
        returncode = None

        def communicate(self, timeout=None):
            import subprocess
            raise subprocess.TimeoutExpired("ffmpeg", timeout)

        def kill(self):
            self.communicate = lambda timeout=None: ("", "")

    slow.popen = lambda cmd, **kw: Slow()
    os.makedirs(tmp_path / "b", exist_ok=True)
    proc2, jobs2, _, _ = processor(tmp_path / "b", slow, lambda p, q: {"text": "x"}, busy=lambda: next(states, True))
    bot2 = seed_upload(jobs2, "up_busy")
    assert proc2.process(bot2) is False and jobs2.get(bot2)["status"] == "queued"  # back in the queue, no error, no try used up


def test_nothing_with_an_up_id_reaches_attendee(tmp_path, monkeypatch):
    from recorder_glue import pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod.shutil, "disk_usage", lambda p: type("U", (), {"free": 100 * 1024**3})())
    seen = []
    client = AttendeeClient("http://attendee", "k")
    client._http = httpx.Client(base_url="http://attendee/api/v1", transport=httpx.MockTransport(lambda req: seen.append(req.url.path) or httpx.Response(200, json={})))
    for call in (lambda: client.get_bot("up_x"), lambda: client.recording("up_x"), lambda: client.transcript("up_x"), lambda: client.participant_events("up_x"), lambda: client.participant_names("up_x"), lambda: client.humans_present("up_x", "B"), lambda: client.leave("up_x"), lambda: client.delete_bot("up_x"), lambda: client.delete_data("up_x")):
        with pytest.raises(NotAnAttendeeBot):
            call()
    assert seen == []
    client.get_bot("bot_ok")
    assert seen == ["/api/v1/bots/bot_ok"]
    # The pipeline refuses it, the backfills skip it, and the YouTube and Drive download reads our own blob.
    p, att, _, jobs = make_pipeline(tmp_path)
    with pytest.raises(ValueError):
        p.run("up_x")
    bot = seed_upload(jobs, "up_y")
    assert p.backfill_times(bot)["source"] == "upload" and p.backfill_video_shift(bot)["source"] == "upload"
    p.blobs = FakeBlobs()
    got = []
    p.download = lambda url, path: got.append(url) or open(path, "wb").write(b"mp4")
    p._mp4(bot)
    assert got[0].startswith("https://stmeetrec.blob.core.windows.net/recordings/uploaded/up_y.mp4") and att.recording_calls == 0


def test_the_worker_routes_uploads_to_their_own_lane(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "j.sqlite3"))
    monkeypatch.setenv("WORK_DIR", str(tmp_path))
    w = app_mod.Worker(Settings.from_env())
    w.enqueue("recording", "up_abc")
    w.enqueue("video_shift", "up_abc")
    w.enqueue("recording", "bot_1")
    assert w.uploads.q.get_nowait() == "up_abc" and w.uploads.q.empty()
    assert w._q.get_nowait() == ("recording", "bot_1") and w._q.empty()


def test_retry_of_a_failed_upload_goes_back_through_the_queue(site, monkeypatch):
    client, worker = site
    s = start(client)
    Storage(monkeypatch, GOOD["size"])
    bot = client.post(f"/data/uploads/{s['id']}/complete", headers=JSON).json()["bot_id"]
    worker.jobs.mark(bot, "failed", error="RuntimeError: transcription answered 500")
    worker.queued.clear()
    assert client.post(f"/recordings/{bot}/retry", headers=JSON).json()["status"] == "queued"
    assert worker.queued == [("recording", bot)]


def test_a_webhook_naming_an_upload_is_ignored(tmp_path):
    from tests.test_app import make_client, post

    client, worker = make_client(tmp_path)
    r = post(client, {"idempotency_key": "w1", "bot_id": "up_x", "trigger": "bot.state_change", "data": {"event_type": "post_processing_completed"}})
    assert r.json()["status"] == "ignored" and worker.queued == []


def test_an_upload_thumbnail_is_a_tenth_of_the_way_in_without_asking_attendee(tmp_path):
    jobs = JobStore(str(tmp_path / "j.sqlite3"))
    bot = seed_upload(jobs)
    jobs.mark(bot, "done")
    assert thumbs_mod.needs_thumbnail(jobs.get(bot))

    class Att:
        def participant_events(self, bot_id):
            raise AssertionError("asked Attendee about an upload")

    class Blobs(FakeBlobs):
        def upload(self, name, path, ctype):
            pass

    def run(cmd, **kw):
        if cmd[0] == "ffprobe":
            return type("P", (), {"returncode": 0, "stdout": "1000.0\n", "stderr": ""})()
        open(cmd[-1], "wb").write(b"jpg")
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    from tests.test_thumbs import PopenShim

    t = thumbs_mod.Thumbnailer(jobs=jobs, blobs=Blobs(), attendee=Att(), bot_name="B", container="recordings", work_dir=str(tmp_path), busy=lambda: False, run=run, popen=lambda cmd, **kw: PopenShim(run, cmd), sleep=lambda s: None)
    st = t.process(bot)
    assert st["thumb"] == f"thumbs/{bot}.jpg" and st["thumb_at_s"] == 100.0


# What an upload looks like on the site.

def test_an_upload_has_a_tag_on_its_card_and_says_who_uploaded_it(site, monkeypatch):
    client, worker = site
    s = start(client)
    Storage(monkeypatch, GOOD["size"])
    bot = client.post(f"/data/uploads/{s['id']}/complete", headers=JSON).json()["bot_id"]
    worker.jobs.save_state(bot, transcript_lines=["[00:00:01] Speaker: hello"], notes_md="## Summary\n- Pilot scope agreed.", duration_s=840)
    worker.jobs.mark(bot, "done")
    cards = client.get(f"/data/cards?bot={bot}", headers=HTML).text
    assert ">Uploaded</span>" in cards and "Uploaded by A" in cards
    watch = client.get(f"/r/{bot}", headers=HTML).text
    assert "Uploaded by A" in watch and "Speaker" in watch and worker.queued == [("recording", bot)]  # the page did not ask for a video-shift backfill
    r = client.get(f"/r/{bot}/download", headers=ME, follow_redirects=False)
    loc = unquote(r.headers["location"])
    assert r.status_code == 302 and f"/recordings/uploaded/{bot}.mp4" in loc and "2026-12-18 Acme call.mp4" in loc
    # Every on-demand action may run on it, as on a bot's recording.
    for action in ("youtube", "doc", "drive_share", "notes"):
        assert client.post(f"/r/{bot}/actions/{action}", headers=JSON).status_code == 200, action
    cal = client.get("/calendar?d=2026-12-18", headers=HTML).text
    assert f"/r/{bot}" in cal


def test_a_mov_upload_is_served_as_quicktime_under_its_own_extension(site, monkeypatch):
    client, worker = site
    s = start(client, filename="screen.mov", content_type="video/quicktime")
    Storage(monkeypatch, GOOD["size"])
    bot = client.post(f"/data/uploads/{s['id']}/complete", headers=JSON).json()["bot_id"]
    loc = unquote(client.get(f"/r/{bot}/download", headers=ME, follow_redirects=False).headers["location"])
    assert "rsct=video/quicktime" in loc and ".mov" in loc
    assert "rsct=video/quicktime" in unquote(client.get(f"/r/{bot}/stream", headers=ME, follow_redirects=False).headers["location"])


# CSP.

def test_connect_src_allows_only_our_storage_account(site):
    client, _ = site
    csp = client.get("/meetings", headers=HTML).headers["content-security-policy"]
    connect = next(d for d in csp.split("; ") if d.startswith("connect-src"))
    assert connect == "connect-src 'self' https://stmeetrec.blob.core.windows.net"
    assert "*" not in connect
    s = Settings.from_env()
    assert "connect-src 'self';" in app_mod.csp_for(s.__class__(**{**s.__dict__, "azure_storage_account_name": ""}))


# Resource usage.

STAT_1 = "cpu  100 5 50 800 20 0 5 0 0 0\ncpu0 50 2 25 400 10 0 3 0 0 0\ncpu1 50 3 25 400 10 0 2 0 0 0\nintr 1 2 3\nctxt 99\n"
STAT_2 = "cpu  160 5 80 860 20 0 15 0 0 0\ncpu0 80 2 40 430 10 0 8 0 0 0\ncpu1 80 3 40 430 10 0 7 0 0 0\n"
MEMINFO = "MemTotal:       16303428 kB\nMemFree:         1023004 kB\nMemAvailable:    9876544 kB\nBuffers:          204800 kB\nCached:          6000000 kB\nSwapTotal:             0 kB\n"
MOUNTINFO = "22 1 8:1 / / rw,relatime - ext4 /dev/root rw\n410 380 8:1 /var/lib/docker/volumes/meeting_glue/_data /data rw,relatime master:1 - ext4 /dev/sda1 rw,discard\n"


def test_proc_files_parse():
    assert usage.parse_stat(STAT_1) == {"total": 980, "idle": 820, "cores": 2}
    assert usage.parse_stat("intr 1\n") is None and usage.parse_stat("") is None
    m = usage.parse_meminfo(MEMINFO)
    assert m == {"total": 16303428 * 1024, "available": 9876544 * 1024, "used": (16303428 - 9876544) * 1024}
    old_kernel = usage.parse_meminfo("MemTotal: 1000 kB\nMemFree: 100 kB\nBuffers: 50 kB\nCached: 250 kB\n")
    assert old_kernel["available"] == 400 * 1024 and old_kernel["used"] == 600 * 1024
    assert usage.parse_meminfo("nonsense") is None
    assert usage.parse_loadavg("0.52 0.40 0.31 2/811 12345\n") == (0.52, 0.40, 0.31) and usage.parse_loadavg("") is None
    assert usage.mount_of("/data", MOUNTINFO) == {"mount": "/data", "fstype": "ext4", "source": "/dev/sda1"}
    assert usage.mount_of("/data/work", MOUNTINFO)["mount"] == "/data" and usage.mount_of("/etc", MOUNTINFO)["mount"] == "/"
    assert not usage.lxcfs_meminfo(MOUNTINFO) and usage.lxcfs_meminfo(MOUNTINFO + "600 22 0:50 /proc/meminfo /proc/meminfo rw - fuse.lxcfs lxcfs rw\n")


def test_cpu_percent_is_the_busy_share_of_the_delta():
    a, b = usage.parse_stat(STAT_1), usage.parse_stat(STAT_2)
    # total 980 -> 1140 (+160), idle 820 -> 880 (+60): busy 100 of 160
    assert usage.cpu_percent(a, b) == 62.5
    assert usage.cpu_percent(None, b) is None and usage.cpu_percent(b, b) is None and usage.cpu_percent(b, a) is None
    assert usage.level("cpu", 86) == "warn" and usage.level("cpu", 96) == "bad" and usage.level("disk", 81) == "warn" and usage.level("disk", 91) == "bad" and usage.level("memory", 50) == "ok" and usage.level("memory", None) == ""


def proc_dir(tmp_path, stat=STAT_1):
    d = tmp_path / "proc"
    (d / "self").mkdir(parents=True, exist_ok=True)
    (d / "stat").write_text(stat)
    (d / "meminfo").write_text(MEMINFO)
    (d / "loadavg").write_text("0.52 0.40 0.31 2/811 12345\n")
    (d / "self" / "mountinfo").write_text(MOUNTINFO)
    return d


def test_the_sampler_keeps_an_hour_and_degrades_when_a_value_is_missing(tmp_path):
    clock = iter(range(0, 100000, 30))
    s = usage.UsageSampler(proc=str(proc_dir(tmp_path)), data_path=str(tmp_path), clock=lambda: next(clock))
    first = s.sample()
    assert first["cpu"] is None and first["cores"] == 2 and first["memory_pct"] == round(100 * (16303428 - 9876544) / 16303428, 1) and first["disk"]["total"] > 0
    (tmp_path / "proc" / "stat").write_text(STAT_2)
    assert s.sample()["cpu"] == 62.5
    for i in range(1, 201):
        (tmp_path / "proc" / "stat").write_text(f"cpu  {160 + i * 40} 5 80 {860 + i * 60} 20 0 15 0 0 0\ncpu0 1\ncpu1 1\n")
        assert s.sample()["cpu"] == 40.0
    assert len(s.history) == 120  # an hour at 30 s
    snap = s.snapshot()
    assert snap["measured"] and snap["cpu_line"] and snap["memory_line"] and snap["history_minutes"] == 60 and snap["blob"] is None
    gone = usage.UsageSampler(proc=str(tmp_path / "nothing"), data_path=str(tmp_path / "nowhere"), clock=lambda: 1.0)
    empty = gone.sample()
    assert empty["cpu"] is None and empty["memory"] is None and empty["load"] is None and empty["disk"] is None and empty["disk_mount"] is None
    snap = gone.snapshot()
    assert snap["memory_level"] == "" and snap["disk_level"] == "" and snap["cpu_line"] == ""
    assert usage.disk_check(snap)["ok"] and "not measured" in usage.disk_check(None)["detail"]


def test_blob_totals_are_listed_in_the_background_and_failures_are_kept_quiet(tmp_path):
    class Blobs:
        configured = True
        calls = 0

        def usage(self):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("listing timed out")
            return {"bytes": 5 * 1024**3, "blobs": 12, "recordings": 10, "recording_bytes": 5 * 1024**3 - 1024, "thumb_bytes": 1024}

    s = usage.UsageSampler(proc=str(proc_dir(tmp_path)), data_path=str(tmp_path), blobs=Blobs(), clock=lambda: 1766300000.0)
    s.blob_pass()
    snap = s.snapshot()
    assert snap["blob"]["recordings"] == 10 and snap["blob_as_of"] and not snap["blob_error"]
    s.blob_pass()
    snap = s.snapshot()
    assert snap["blob"]["recordings"] == 10 and "timed out" in snap["blob_error"]  # the last good listing stays


def test_the_disk_check_turns_amber_above_80_percent():
    snap = {"disk_pct": 85.2, "disk": {"used": 85, "free": 15, "total": 100}, "disk_path": "/data"}
    c = usage.disk_check(snap)
    assert not c["ok"] and c["detail"].startswith("85% used")
    assert usage.disk_check({**snap, "disk_pct": 40.0})["ok"]
    from recorder_glue import status as status_mod

    assert "disk_usage" not in status_mod.CRITICAL and status_mod.LABELS["disk_usage"]
    summary = status_mod.summarize({"disk_usage": dict(c)}, datetime.now(timezone.utc))
    assert summary["ready"] and summary["warnings"] == ["disk_usage"]


def test_the_health_page_shows_the_cached_readings_without_reading_anything(site, monkeypatch, tmp_path):
    client, worker = site
    monkeypatch.setattr(app_mod, "_health", lambda request: {"ready": True, "verdict": "READY", "warnings": [], "checked_at": "now", "checks": {}})
    html = client.get("/status", headers=HTML).text
    assert "Resources" in html and "Not measured yet" in html  # a worker without a sampler

    class Cached:
        def snapshot(self):
            return {"measured": True, "cpu": 91.0, "cpu_sustained": 88.4, "cpu_level": "warn", "cores": 4, "load": (3.1, 2.9, 2.0), "memory": {"total": 16 * 1024**3, "used": 15.5 * 1024**3, "available": 0.5 * 1024**3}, "memory_pct": 96.9, "memory_level": "bad", "memory_lxcfs": False, "disk": {"total": 64 * 1024**3, "used": 20 * 1024**3, "free": 44 * 1024**3}, "disk_pct": 31.3, "disk_level": "ok", "disk_path": "/data", "disk_mount": {"mount": "/data", "fstype": "ext4", "source": "/dev/sda1"}, "cpu_line": "0.0,20.0 160.0,4.0", "memory_line": "0.0,2.0 160.0,1.0", "history_minutes": 60, "blob": {"bytes": 300 * 1024**3, "recordings": 412, "recording_bytes": 299 * 1024**3, "thumb_bytes": 1024**3}, "blob_error": "", "blob_as_of": "11:45"}

        def sample(self):
            raise AssertionError("the page read /proc")

    worker.usage = Cached()
    html = client.get("/status", headers=HTML).text
    assert "91%" in html and "4 cores" in html and "load 3.10, 2.90, 2.00" in html and "5-min average 88%" in html
    assert "15.5 GB" in html and "of 16.0 GB" in html and "512 MB available" in html
    assert "ext4 on /dev/sda1" in html and "the VM disk that holds /data" in html
    assert "300 GB" in html and "412 recordings" in html and "as of 11:45" in html
    assert 'class="usage-value text-warn-foreground"' in html and 'class="usage-value text-danger-foreground"' in html and ">High<" in html and ">Critical<" in html
    assert html.count("<polyline") == 2 and "meter-ok" in html


# Review fixes.

def test_cancel_is_refused_while_the_upload_is_being_finished(site, monkeypatch):
    client, worker = site
    s = start(client)
    storage = Storage(monkeypatch, GOOD["size"])
    store = app_mod.UploadStore(worker.jobs._path)
    assert store.claim(s["id"])  # a /complete is in flight
    r = client.post(f"/data/uploads/{s['id']}/cancel", headers=JSON)
    assert r.status_code == 409 and r.json()["status"] == "completing" and storage.deleted == []
    store.release(s["id"])
    # A cancel that lands between the copy and the final write leaves no recording behind.
    real_finish = app_mod.UploadStore.finish
    monkeypatch.setattr(app_mod.UploadStore, "finish", lambda self, uid, bot: (store.set_status(uid, "cancelled"), real_finish(self, uid, bot))[1])
    r = client.post(f"/data/uploads/{s['id']}/complete", headers=JSON)
    assert r.status_code == 409 and worker.queued == [] and not [j for j in worker.jobs.listing() if j["bot_id"].startswith("up_")]


def test_the_uploader_is_who_started_the_upload_not_who_finished_it(site, monkeypatch):
    client, worker = site
    s = start(client)  # a@hiredue.com
    Storage(monkeypatch, GOOD["size"])
    founder = {**as_user("shivam.kasera@hiredue.com"), "Accept": "application/json"}
    bot = client.post(f"/data/uploads/{s['id']}/complete", headers=founder).json()["bot_id"]
    st = worker.jobs.state(bot)
    assert st["uploaded_by"] == "a@hiredue.com" and st["organizer"] == "a@hiredue.com" and st["meta"]["requested_by"] == "a@hiredue.com"
    assert st["event"]["people"][0]["email"] == "a@hiredue.com" and "shivam.kasera@hiredue.com" not in [p["email"] for p in st["event"]["people"]]


def test_the_sweep_never_touches_a_row_with_a_recording(tmp_path):
    store = up.UploadStore(str(tmp_path / "j.sqlite3"))
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    req = up.check_request({"filename": "a.mp4", "size": 1, "content_type": "video/mp4"}, now)
    row = store.create(req, "a@hiredue.com", now=now - timedelta(hours=30))
    store.claim(row["id"])
    assert store.finish(row["id"], "up_x") and not store.finish(row["id"], "up_y")
    store.set_status(row["id"], "completing")  # even if a row were stuck mid-way, its bot_id protects it

    class Blobs:
        def delete_upload(self, name):
            raise AssertionError("deleted a recording's blob")

    assert up.sweep(store, Blobs(), now) == 0


def test_an_empty_mime_type_is_fine_for_any_listed_extension():
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    for name in ("call.mov", "memo.m4a", "a.mp4", "a.webm", "a.mp3", "a.wav"):
        assert up.check_request({"filename": name, "size": 10, "content_type": ""}, now)["content_type"] == ""
    with pytest.raises(ValueError):
        up.check_request({"filename": "notes.pdf", "size": 10, "content_type": ""}, now)
    st = up.job_state({"id": "u", "filename": "call.mov", "content_type": "", "title": "t", "start_time": now.isoformat(), "people": [], "created_by": "a@hiredue.com"}, 10, str, "uploaded/up_a.mov")
    assert st["upload"]["content_type"] == "video/quicktime" and st["upload"]["serve_type"] == "video/quicktime"


def test_a_final_sliver_of_audio_is_not_sent(tmp_path):
    media = FakeMedia(chunks=(600.0, 0.3))
    sent = []
    proc, jobs, _, _ = processor(tmp_path, media, lambda path, prompt: sent.append(os.path.basename(path)) or {"text": "Hi."})
    bot = seed_upload(jobs)
    assert proc.process(bot)
    assert sent == ["chunk_0000.mp3"] and jobs.state(bot)["transcript_lines"] == ["[00:00:00] Speaker: Hi."]


def test_finalize_copies_inside_the_account_checks_the_size_and_deletes_the_original(monkeypatch):
    blobs = RecordingBlobs("stmeetrec", KEY, "recordings")
    calls = []

    class Client:
        def __init__(self, name, status=("pending", "success"), size=100):
            self.name, self.status, self.size = name, list(status), size

        def start_copy_from_url(self, url):
            calls.append(("copy", self.name, urlsplit(url).path))
            return {"copy_status": self.status.pop(0), "copy_id": "c1"}

        def get_blob_properties(self):
            st = self.status.pop(0) if self.status else "success"
            return type("P", (), {"size": self.size, "copy": type("C", (), {"status": st})()})()

        def abort_copy(self, cid):
            calls.append(("abort", self.name))

        def delete_blob(self):
            calls.append(("delete", self.name))

    clients = {"uploaded/up_a.mp4": Client("uploaded/up_a.mp4"), "uploads/u/a.mp4": Client("uploads/u/a.mp4")}
    monkeypatch.setattr(RecordingBlobs, "_client", lambda self, name: clients[name])
    assert blobs.finalize_upload("uploads/u/a.mp4", "uploaded/up_a.mp4", 100, sleep=lambda s: None) == 100
    assert calls == [("copy", "uploaded/up_a.mp4", "/recordings/uploads/u/a.mp4"), ("delete", "uploads/u/a.mp4")]
    calls.clear()
    clients["uploaded/up_a.mp4"] = Client("uploaded/up_a.mp4", status=["pending"] * 10)
    with pytest.raises(RuntimeError, match="longer than 3s"):
        blobs.finalize_upload("uploads/u/a.mp4", "uploaded/up_a.mp4", 100, timeout_s=3, sleep=lambda s: None)
    assert ("abort", "uploaded/up_a.mp4") in calls and ("delete", "uploaded/up_a.mp4") in calls and ("delete", "uploads/u/a.mp4") not in calls
    calls.clear()
    clients["uploaded/up_a.mp4"] = Client("uploaded/up_a.mp4", status=["success"], size=99)
    with pytest.raises(RuntimeError, match="99 bytes"):
        blobs.finalize_upload("uploads/u/a.mp4", "uploaded/up_a.mp4", 100, sleep=lambda s: None)
    assert ("delete", "uploads/u/a.mp4") not in calls
    with pytest.raises(ValueError):
        blobs.finalize_upload("bot_1-rec.mp4", "uploaded/x.mp4", 1)
    with pytest.raises(ValueError):
        blobs.upload_url("uploaded/up_a.mp4")  # the final copy never gets a write link


def test_a_failed_copy_leaves_the_upload_pending_and_makes_no_recording(site, monkeypatch):
    client, worker = site
    s = start(client)
    Storage(monkeypatch, GOOD["size"])
    monkeypatch.setattr(RecordingBlobs, "finalize_upload", lambda self, *a: (_ for _ in ()).throw(RuntimeError("copying the upload took longer than 120s")))
    r = client.post(f"/data/uploads/{s['id']}/complete", headers=JSON)
    assert r.status_code == 502 and "longer than 120s" in r.json()["detail"] and worker.queued == []
    assert app_mod.UploadStore(worker.jobs._path).get(s["id"])["status"] == "pending"


def test_youtube_and_drive_delete_an_uploads_local_copy_and_check_the_disk_first(tmp_path, monkeypatch):
    from recorder_glue import pipeline as pipeline_mod

    free = {"bytes": 100 * 1024**3}
    monkeypatch.setattr(pipeline_mod.shutil, "disk_usage", lambda p: type("U", (), {"free": free["bytes"]})())
    p, att, g, jobs = make_pipeline(tmp_path)
    p.blobs = FakeBlobs()
    bot = seed_upload(jobs, "up_mov", "screen.mov")
    jobs.save_state(bot, notes_md="## Summary\n- x", transcript_lines=["[00:00:01] Speaker: x"])
    jobs.mark(bot, "done")
    seen = []
    p.download = lambda url, path: seen.append(path) or open(path, "wb").write(b"mov")
    p.run_action(bot, "drive_share")
    assert seen[0].endswith("/up_mov.mov.part") and g.drive_uploads[0][0].endswith(".mov") and g.drive_uploads[0][2] == "video/quicktime"
    assert not [n for n in os.listdir(p.s.work_dir) if n.startswith("up_mov")]  # gone as soon as the action ended
    jobs.save_state(bot, upload={**jobs.state(bot)["upload"], "size": 4 * 1024**3})
    free["bytes"] = 8 * 1024**3  # 4 GB file + 5 GB margin does not fit
    with pytest.raises(RuntimeError, match="Not enough disk"):
        p.run_action(bot, "youtube")
    assert jobs.state(bot)["actions"]["youtube"]["status"] == "failed" and len(seen) == 1
    # A bot's ordinary MP4 stays for the next action; one over 1 GB does not.
    monkeypatch.setattr(pipeline_mod, "BIG_LOCAL_BYTES", 2)
    os.makedirs(tmp_path / "two")
    p2, _, g2, jobs2 = make_pipeline(tmp_path / "two")
    p2.run("bot_1")
    p2.run_action("bot_1", "drive_share")
    assert not os.path.exists(os.path.join(p2.s.work_dir, "bot_1.mp4"))


def test_the_container_count_leaves_out_uploads_still_arriving(monkeypatch):
    from azure.storage.blob import ContainerClient

    names = [("bot_1-rec.mp4", 100), ("uploaded/up_a.mov", 50), ("thumbs/bot_1.jpg", 5), ("uploads/u9/b.mp4", 70)]
    monkeypatch.setattr(ContainerClient, "list_blobs", lambda self: [type("B", (), {"name": n, "size": z})() for n, z in names])
    u = RecordingBlobs("stmeetrec", KEY, "recordings").usage()
    assert u["recordings"] == 2 and u["recording_bytes"] == 150 and u["thumb_bytes"] == 5 and u["in_progress"] == 1 and u["in_progress_bytes"] == 70 and u["bytes"] == 225


def test_the_health_page_survives_zero_totals(site, monkeypatch, tmp_path):
    client, worker = site
    monkeypatch.setattr(app_mod, "_health", lambda request: {"ready": True, "verdict": "READY", "warnings": [], "checked_at": "now", "checks": {}})
    d = proc_dir(tmp_path)
    (d / "meminfo").write_text("MemTotal: 0 kB\nMemAvailable: 0 kB\n")
    s = usage.UsageSampler(proc=str(d), data_path=str(tmp_path))
    monkeypatch.setattr(usage.os, "statvfs", lambda p: type("V", (), {"f_blocks": 0, "f_bfree": 0, "f_bavail": 0, "f_frsize": 4096})())
    snap = s.sample()
    assert snap["memory_pct"] is None and snap["disk_pct"] is None
    worker.usage = s
    s.blob = {"bytes": 10, "recordings": 1, "recording_bytes": 10, "thumb_bytes": 0, "in_progress": 2, "in_progress_bytes": 3 * 1024**3, "at": 1766300000.0}
    html = client.get("/status", headers=HTML).text
    assert "Resources" in html and "2 uploads still arriving (3.0 GB)" in html
    assert usage.disk_check(s.snapshot())["ok"]

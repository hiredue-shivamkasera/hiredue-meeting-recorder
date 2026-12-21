"""Recordings uploaded from the website instead of made by an Attendee bot.

The file never passes through the glue: Cloudflare caps a request body at 100 MB, and a call recording is often several GB. POST /data/uploads checks the request and signs a write-only link for one blob under uploads/ in the recordings container (blob.RecordingBlobs.upload_url); the browser sends the file there in 8 MB blocks (Put Block, then Put Block List) and calls /data/uploads/<id>/complete. That checks the blob and creates a job like a recording's, with state source='upload' and an id starting up_ (attendee.UPLOAD_ID_PREFIX), which the Attendee client refuses.

UploadProcessor then does on its own thread what Attendee and the pipeline do for a bot: ffprobe for the length and whether there is a picture, ffmpeg (nice 10, one thread, paused while any bot is in a call, like thumbs.py) for a mono 16 kHz 32 kbps MP3 cut into 10-minute chunks, the AI host's /audio/transcriptions per chunk with the Vocabulary prompt, the chunks stitched into the '[hh:mm:ss] Speaker: text' lines the watch page reads, then the pipeline's notes. The thumbnailer makes the frame and filmstrip afterwards. An audio file is a transcript-only recording (video_missing).

Upload records that never complete are deleted after ABANDON_AFTER with their blob (sweep), so a closed tab does not leave gigabytes behind.
"""
from __future__ import annotations

import json
import logging
import math
import os
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from . import glossary as glossary_mod
from .attendee import UPLOAD_ID_PREFIX, is_upload_id
from .blob import FINAL_PREFIX, UPLOAD_PREFIX
from .thumbs import NICE, Interrupted, _run, _run_interruptible, scrub, serve_type
from .transcript import _hms

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
MAX_BYTES = 8 * 1024**3  # 8 GB: a three-hour screen recording at a high bitrate fits; anything bigger is better trimmed first
BLOCK_BYTES = 8 * 1024 * 1024  # the browser's Put Block size; 8 GB is 1,024 blocks, well under Azure's 50,000
ABANDON_AFTER = timedelta(hours=24)
SWEEP_EVERY_S = 3600
MAX_TITLE = 200
MAX_PEOPLE = 50

# Extension -> content types a browser may report for it. A browser that cannot name the type sends "" (Chrome on Windows does for .mov and .m4a), which is accepted for any extension on this list.
VIDEO_TYPES = {".mp4": ("video/mp4",), ".m4v": ("video/mp4", "video/x-m4v"), ".mov": ("video/quicktime",), ".webm": ("video/webm",), ".mkv": ("video/x-matroska", "video/matroska", "application/x-matroska")}
AUDIO_TYPES = {".m4a": ("audio/mp4", "audio/x-m4a", "audio/m4a", "audio/aac"), ".mp3": ("audio/mpeg", "audio/mp3"), ".wav": ("audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave")}
ACCEPT = ",".join([*VIDEO_TYPES, *AUDIO_TYPES, "video/mp4", "video/quicktime", "video/webm", "video/x-matroska", "audio/mp4", "audio/mpeg", "audio/wav"])
# What the stream and download links say the file is, by extension; a .mov served as video/mp4 still plays in Chrome, but the right type lets Safari and players pick the right decoder.
SERVE_TYPE = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".mkv": "video/x-matroska", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

# Audio for transcription: one channel at 16 kHz is what speech models resample to anyway, and 32 kbps MP3 is 2.4 MB per 10 minutes, a tenth of OpenAI's 25 MB file limit. MP3, not Opus, because every OpenAI-compatible host takes it.
CHUNK_S = 600
AUDIO_ARGS = ["-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k"]
API_FILE_LIMIT = 25 * 1024 * 1024
TRANSCRIBE_TIMEOUT_S = 600
TRANSCRIBE_TRIES = 3
SPEAKER = "Speaker"
MIN_LAST_CHUNK_S = 0.5  # the segment muxer can leave a sliver at the end; the API refuses audio that short
LINE_CHARS = 240  # a text-only answer is cut into lines about this long, roughly one spoken turn
BUSY_WAIT_S = 60


is_upload = is_upload_id


def new_bot_id() -> str:
    return UPLOAD_ID_PREFIX + secrets.token_urlsafe(9).replace("-", "x").replace("_", "z")


def extension(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower()


def is_audio(filename: str) -> bool:
    return extension(filename) in AUDIO_TYPES


def safe_name(filename: str) -> str:
    """The file's name as a blob name: ASCII letters, digits, dot, dash and underscore, at most 80 characters, extension kept."""
    stem, ext = os.path.splitext(unicodedata.normalize("NFKD", filename or "").encode("ascii", "ignore").decode("ascii"))
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.") or "recording"
    return stem[: 80 - len(ext)] + re.sub(r"[^A-Za-z0-9.]", "", ext.lower())


def _start_iso(value: Any, now: datetime) -> str:
    """'YYYY-MM-DDTHH:MM' as the dialog's datetime-local field sends it (India time) to UTC ISO; empty means now."""
    text = str(value or "").strip().replace(" ", "T")
    if not text:
        return now.astimezone(timezone.utc).isoformat()
    try:
        dt = datetime.strptime(text[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=IST)
    except ValueError as e:
        raise ValueError("Pick a date and a time for the recording, or leave it empty for now.") from e
    if dt > now + timedelta(days=1):
        raise ValueError("That date is in the future. Give the day the recording was made.")
    return dt.astimezone(timezone.utc).isoformat()


def check_request(body: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Validates POST /data/uploads: filename, size (bytes), content_type, and optionally title, start, people and folder_ids. Returns the cleaned values; raises ValueError with a sentence for the dialog."""
    filename = str(body.get("filename") or "").strip()
    if not filename:
        raise ValueError("Choose a file to upload.")
    ext = extension(filename)
    allowed = VIDEO_TYPES.get(ext) or AUDIO_TYPES.get(ext)
    if not allowed:
        raise ValueError(f"{filename} is not a file the recorder takes. Upload a video (.mp4, .mov, .webm, .mkv) or audio (.m4a, .mp3, .wav).")
    ctype = str(body.get("content_type") or "").strip().lower()
    if ctype and ctype not in allowed:
        raise ValueError(f"{filename} says it is {ctype or 'an unknown type'}, which does not match a {ext} file.")
    try:
        size = int(body.get("size"))
    except (TypeError, ValueError) as e:
        raise ValueError("The file's size is missing.") from e
    if size <= 0:
        raise ValueError(f"{filename} is empty.")
    if size > MAX_BYTES:
        raise ValueError(f"{filename} is {size / 1024**3:.1f} GB; the limit is {MAX_BYTES // 1024**3} GB.")
    title = " ".join(str(body.get("title") or "").split()) or os.path.splitext(filename)[0]
    if len(title) > MAX_TITLE:
        raise ValueError(f"The title is {len(title)} characters; keep it under {MAX_TITLE}.")
    raw = body.get("people")
    text = " ".join(str(p) for p in raw) if isinstance(raw, list) else str(raw or "")
    people: list[str] = []
    for e in EMAIL_RE.findall(text):
        e = e.lower()
        if e not in people:
            people.append(e)
    if text.strip() and not people:
        raise ValueError(f"No email address in '{text.strip()[:80]}'.")
    if len(people) > MAX_PEOPLE:
        raise ValueError(f"That is {len(people)} people; add at most {MAX_PEOPLE}.")
    ids = body.get("folder_ids") or []
    if isinstance(ids, (str, int)):
        ids = [x for x in str(ids).split(",") if x.strip()]
    try:
        folder_ids = sorted({int(x) for x in ids})
    except (TypeError, ValueError) as e:
        raise ValueError("Folder ids are numbers.") from e
    return {"filename": filename, "size": size, "content_type": ctype, "title": title, "start_time": _start_iso(body.get("start"), now), "people": people, "folder_ids": folder_ids}


class UploadStore:
    """One row per upload the browser started: what it said it would send, where it goes, and what became of it (pending, complete, cancelled, abandoned). Lives in the jobs database."""

    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS uploads (id TEXT PRIMARY KEY, blob_name TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL, content_type TEXT, title TEXT NOT NULL, start_time TEXT NOT NULL, people TEXT NOT NULL, folder_ids TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL, bot_id TEXT)")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self._path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c

    def create(self, req: dict[str, Any], by: str, now: datetime | None = None) -> dict[str, Any]:
        uid = secrets.token_hex(8)
        row = {"id": uid, "blob_name": f"{UPLOAD_PREFIX}{uid}/{safe_name(req['filename'])}", "filename": req["filename"], "size": req["size"], "content_type": req["content_type"], "title": req["title"], "start_time": req["start_time"], "people": json.dumps(req["people"]), "folder_ids": json.dumps(req["folder_ids"]), "created_by": by, "created_at": (now or datetime.now(timezone.utc)).isoformat(), "status": "pending", "bot_id": None}
        with self._lock, self._conn() as c:
            c.execute(f"INSERT INTO uploads ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
        return self.get(uid)  # type: ignore[return-value]

    def get(self, uid: str) -> dict[str, Any] | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM uploads WHERE id = ?", (uid,)).fetchone()
        return dict(r) | {"people": json.loads(r["people"]), "folder_ids": json.loads(r["folder_ids"])} if r else None

    def set_status(self, uid: str, status: str, bot_id: str | None = None) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE uploads SET status = ?, bot_id = coalesce(?, bot_id) WHERE id = ?", (status, bot_id, uid))

    def claim(self, uid: str) -> bool:
        """pending -> completing, atomically, so two complete calls for one upload make one recording."""
        with self._lock, self._conn() as c:
            return c.execute("UPDATE uploads SET status = 'completing' WHERE id = ? AND status = 'pending'", (uid,)).rowcount == 1

    def finish(self, uid: str, bot_id: str) -> bool:
        """completing -> complete with the recording's id, only if nothing (a cancel) changed it meanwhile. Done before the job is seeded, so the sweep never sees a row with a recording as abandoned."""
        with self._lock, self._conn() as c:
            return c.execute("UPDATE uploads SET status = 'complete', bot_id = ? WHERE id = ? AND status = 'completing'", (bot_id, uid)).rowcount == 1

    def release(self, uid: str) -> None:
        """completing -> pending after a failed check, so Finish can be tried again."""
        with self._lock, self._conn() as c:
            c.execute("UPDATE uploads SET status = 'pending' WHERE id = ? AND status = 'completing'", (uid,))

    def cancel(self, uid: str) -> bool:
        """pending -> cancelled. A row that is completing or complete is not cancelled: its file is being, or has been, made into a recording."""
        with self._lock, self._conn() as c:
            return c.execute("UPDATE uploads SET status = 'cancelled' WHERE id = ? AND status = 'pending'", (uid,)).rowcount == 1

    def abandon(self, uid: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE uploads SET status = 'abandoned' WHERE id = ? AND bot_id IS NULL AND status <> 'complete'", (uid,))

    def stale(self, before: datetime) -> list[dict[str, Any]]:
        """Uploads that never finished (pending, cancelled, or stuck completing) started before `before`. A row with a bot_id belongs to a recording and is never stale."""
        with self._conn() as c:
            rows = c.execute("SELECT id FROM uploads WHERE status IN ('pending', 'cancelled', 'completing') AND bot_id IS NULL AND created_at < ?", (before.isoformat(),)).fetchall()
        return [self.get(r["id"]) for r in rows]  # type: ignore[misc]


def sweep(store: UploadStore, blobs: Any, now: datetime | None = None) -> int:
    """Deletes the blob of every upload left unfinished for ABANDON_AFTER and marks it abandoned. Azure drops uncommitted blocks by itself after 7 days; a committed blob nobody completed would stay for ever. Returns how many it cleared."""
    now = now or datetime.now(timezone.utc)
    done = 0
    for u in store.stale(now - ABANDON_AFTER):
        try:
            blobs.delete_upload(u["blob_name"])
        except Exception as e:  # noqa: BLE001
            log.warning("upload %s: could not delete abandoned blob: %s", u["id"], e)
            continue
        store.abandon(u["id"])
        done += 1
    return done


def final_blob(bot_id: str, filename: str) -> str:
    """Where /complete copies the file: uploaded/<bot id><ext>, a name no write link was ever signed for."""
    return f"{FINAL_PREFIX}{bot_id}{re.sub(r'[^a-z0-9.]', '', extension(filename))}"


def job_state(up: dict[str, Any], size: int, pretty: Callable[[str], str], blob_name: str) -> dict[str, Any]:
    """The job state an upload starts with: the same keys the pipeline writes for a bot, so every page and action reads it the same way. The uploader is whoever started the upload (created_by), not whoever finished it; they and the people named get access as invitees do (event.people). blob_name is the final copy (final_blob)."""
    user = up["created_by"]
    start = datetime.fromisoformat(up["start_time"]).astimezone(IST)
    people = [{"email": e, "name": pretty(e)} for e in [user, *up["people"]]]
    seen: set[str] = set()
    people = [p for p in people if not (p["email"] in seen or seen.add(p["email"]))]  # type: ignore[func-returns-value]
    ext = extension(up["filename"])
    return {
        "source": "upload",
        "uploaded_by": user,
        "upload": {"id": up["id"], "filename": up["filename"], "size": size, "content_type": up["content_type"] or SERVE_TYPE.get(ext, ""), "ext": ext, "serve_type": SERVE_TYPE.get(ext, "video/mp4"), "audio_only": ext in AUDIO_TYPES},
        "meta": {"title": up["title"], "date": start.strftime("%Y-%m-%d"), "month": start.strftime("%Y-%m"), "event_id": "", "meeting_url": "", "start_time": up["start_time"], "requested_by": user},
        "event": {"people": people, "calendar_link": "", "agenda": f"Uploaded by {pretty(user)} from {up['filename']}."},
        "series_id": "",
        "organizer": user,
        "attended": [],
        "blob_name": blob_name,
        "video_shift_s": 0.0,  # the transcript is timed from the file itself, so transcript time is video time
        "times_backfilled": True,
        **({"video_missing": True, "video_checked_at": datetime.now(timezone.utc).isoformat()} if ext in AUDIO_TYPES else {}),
    }


# Transcription.


def probe_command(url: str) -> list[str]:
    return ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", url]


def read_probe(out: str) -> dict[str, Any]:
    """{duration_s, video, audio} from ffprobe's JSON. A cover picture in an audio file counts as video, so only a real video stream should be trusted when audio_only says otherwise."""
    data = json.loads(out or "{}")
    kinds = {s.get("codec_type") for s in data.get("streams") or []}
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    return {"duration_s": duration, "video": "video" in kinds, "audio": "audio" in kinds}


def extract_command(url: str, out_dir: str) -> list[str]:
    """The first audio track as 10-minute MP3 chunks in one pass (the segment muxer). Chunk lengths land on packet boundaries, so the stitch uses each chunk's measured length, not CHUNK_S."""
    return [*NICE, "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1", "-i", url, "-map", "0:a:0", "-vn", "-sn", "-dn", *AUDIO_ARGS, "-f", "segment", "-segment_time", str(CHUNK_S), "-reset_timestamps", "1", os.path.join(out_dir, "chunk_%04d.mp3")]


def chunk_duration_command(path: str) -> list[str]:
    return ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path]


def response_format(model: str) -> str:
    """whisper-1 gives timed segments (verbose_json); gpt-4o-transcribe-diarize gives segments with speakers; the other gpt-4o transcription models only give text (json)."""
    m = model.lower()
    if "diarize" in m:
        return "diarized_json"
    return "verbose_json" if m.startswith("whisper") else "json"


def transcribe_file(base_url: str, api_key: str, model: str, path: str, prompt: str, post: Callable[..., Any] = httpx.post, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """One chunk through POST /audio/transcriptions. Timeouts, 429 and 5xx are tried TRANSCRIBE_TRIES times; a 400 to a timed format is asked again as plain json, since not every model behind the AI host takes verbose_json."""
    fmt = response_format(model)
    last: Exception | None = None
    for attempt in range(TRANSCRIBE_TRIES):
        data = {"model": model, "response_format": fmt}
        if prompt and fmt != "diarized_json":
            data["prompt"] = prompt
        if fmt == "verbose_json":
            data["timestamp_granularities[]"] = "segment"
        if fmt == "diarized_json":
            data["chunking_strategy"] = "auto"
        try:
            with open(path, "rb") as f:
                r = post(f"{base_url}/audio/transcriptions", headers={"Authorization": f"Bearer {api_key}"}, data=data, files={"file": (os.path.basename(path), f, "audio/mpeg")}, timeout=TRANSCRIBE_TIMEOUT_S)
        except httpx.HTTPError as e:
            last = e
        else:
            if r.status_code == 400 and fmt != "json":
                fmt = "json"
                continue
            if r.status_code < 400:
                return r.json()
            last = RuntimeError(f"transcription answered {r.status_code}: {r.text[:300]}")
            if r.status_code < 500 and r.status_code != 429:
                raise last
        sleep(5 * 4**attempt)
    raise RuntimeError(f"transcription failed after {TRANSCRIBE_TRIES} tries: {last}")


def _speaker(seg: dict[str, Any]) -> str:
    s = str(seg.get("speaker") or "").strip()
    if not s:
        return SPEAKER
    return f"{SPEAKER} {s}" if len(s) <= 2 else s  # diarized_json labels speakers A, B, C


def _sentences(text: str) -> list[str]:
    """Text cut into lines of about LINE_CHARS at sentence ends (., ?, ! and the Devanagari full stop)."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?।])\s+", " ".join(text.split())) if p.strip()]
    lines: list[str] = []
    for p in parts:
        if lines and len(lines[-1]) + 1 + len(p) <= LINE_CHARS:
            lines[-1] += " " + p
        else:
            lines.append(p)
    return lines


def segments(response: dict[str, Any], duration_s: float) -> list[tuple[float, str, str]]:
    """(seconds into the chunk, speaker, text) from a transcription answer. Timed segments are used as they are. A text-only answer has no times, so each line gets the time its first character would have if the words were spread evenly over the chunk: right to within a minute or so on a 10-minute chunk."""
    segs = response.get("segments")
    if isinstance(segs, list) and segs:
        out = []
        for s in segs:
            text = " ".join(str(s.get("text") or "").split())
            if text:
                out.append((max(0.0, float(s.get("start") or 0)), _speaker(s), text))
        return out
    lines = _sentences(str(response.get("text") or ""))
    total = sum(len(x) for x in lines) or 1
    out, seen = [], 0
    for line in lines:
        out.append((duration_s * seen / total, SPEAKER, line))
        seen += len(line)
    return out


def offsets(durations: list[float]) -> list[float]:
    """Where each chunk starts in the whole file: the sum of the measured lengths before it."""
    out, at = [], 0.0
    for d in durations:
        out.append(at)
        at += d
    return out


def stitch(parts: list[list[tuple[float, str, str]]], durations: list[float]) -> list[str]:
    """Every chunk's segments as '[hh:mm:ss] Speaker: text' lines with the chunk's offset added, in order."""
    lines = []
    for start, segs in zip(offsets(durations), parts):
        for t, who, text in segs:
            lines.append(f"[{_hms(int(round((start + t) * 1000)))}] {who}: {text}")
    return lines


class UploadProcessor:
    """Turns a completed upload into a recording, one at a time, on its own thread. Its queue is separate from the bots' recording queue, so a two-hour upload never holds back the notes of a call that just ended."""

    def __init__(self, *, jobs: Any, blobs: Any, settings: Any, pipeline: Callable[[], Any], busy: Callable[[], bool], store: UploadStore | None = None, on_done: Callable[[], None] = lambda: None, run: Callable[..., Any] = subprocess.run, popen: Callable[..., Any] = subprocess.Popen, transcribe: Callable[..., dict[str, Any]] | None = None, sleep: Callable[[float], None] = time.sleep):
        self.jobs = jobs
        self.blobs = blobs
        self.s = settings
        self.pipeline = pipeline
        self.busy = busy
        self.store = store
        self.on_done = on_done
        self.run = run
        self.popen = popen
        self.transcribe = transcribe or (lambda path, prompt: transcribe_file(settings.litellm_base_url, settings.litellm_api_key, settings.transcription_model, path, prompt))
        self.sleep = sleep
        self.q: queue.Queue[str] = queue.Queue()
        self.work_dir = os.path.join(settings.work_dir, "uploads")

    def enqueue(self, bot_id: str) -> None:
        self.q.put(bot_id)

    def _wait_until_idle(self) -> None:
        while True:
            try:
                if not self.busy():
                    return
            except Exception as e:  # noqa: BLE001
                log.warning("uploads: cannot tell whether a bot is in a call (%s); waiting", e)
            self.sleep(BUSY_WAIT_S)

    def process(self, bot_id: str) -> bool:
        """Runs the steps for one upload and records done, failed (with the error) or, when a bot joined a call mid-way, queued again. True when it finished. A deleted upload is left alone."""
        if self.jobs.is_deleted(bot_id):
            log.info("upload %s was deleted; not processing it", bot_id)
            return False
        self.jobs.mark(bot_id, "running", bump_attempts=True)
        try:
            self._steps(bot_id)
        except Interrupted:
            log.info("upload %s: paused because a bot joined a call; it goes again later", bot_id)
            self.jobs.mark(bot_id, "queued")
            return False
        except Exception as e:  # noqa: BLE001
            log.exception("upload %s failed", bot_id)
            self.jobs.mark(bot_id, "failed", error=scrub(f"{type(e).__name__}: {e}")[:2000])
            return False
        self.jobs.mark(bot_id, "done")
        self.on_done()
        return True

    def _url(self, st: dict[str, Any]) -> str:
        return self.blobs.playback_url(st["blob_name"], **serve_type(st))

    def _steps(self, bot_id: str) -> dict[str, Any]:
        st = self.jobs.state(bot_id)
        if st.get("source") != "upload" or not st.get("blob_name"):
            raise RuntimeError(f"{bot_id} is not an uploaded recording")
        if "media" not in st:
            info = read_probe(_run(self.run, probe_command(self._url(st))))
            updates: dict[str, Any] = {"media": {"video": info["video"], "audio": info["audio"]}, "duration_s": int(info["duration_s"]) or None, "video_checked_at": datetime.now(timezone.utc).isoformat()}
            if not info["video"] or (st.get("upload") or {}).get("audio_only"):
                updates["video_missing"] = True  # an audio file is a transcript-only recording: no player, no YouTube or Drive copy
            st = self.jobs.save_state(bot_id, touch=False, **updates)
        if not st["media"].get("audio"):
            raise RuntimeError("the file has no sound track, so there is nothing to transcribe")
        if "transcript_lines" not in st:
            st = self._transcribe(bot_id, st)
        if "notes_md" not in st:
            st = self.pipeline()._write_notes(bot_id, st)
        return st

    def _transcribe(self, bot_id: str, st: dict[str, Any]) -> dict[str, Any]:
        self._wait_until_idle()
        os.makedirs(self.work_dir, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix=re.sub(r"[^A-Za-z0-9_-]", "", bot_id) + "-", dir=self.work_dir)
        try:
            _run_interruptible(self.popen, extract_command(self._url(st), tmp), self.busy)
            chunks = sorted(os.path.join(tmp, n) for n in os.listdir(tmp) if n.endswith(".mp3"))
            if len(chunks) > 1:
                tail = float(_run(self.run, chunk_duration_command(chunks[-1])).strip() or 0)
                if tail < MIN_LAST_CHUNK_S:
                    chunks.pop()
            if not chunks:
                raise RuntimeError("ffmpeg produced no audio")
            prompt = glossary_mod.transcription_prompt(glossary_mod.load(self.jobs))
            done: dict[str, Any] = dict(st.get("upload_parts") or {})  # chunks already transcribed by an earlier try; the cut is the same every time
            durations, parts = [], []
            for i, path in enumerate(chunks):
                if os.path.getsize(path) > API_FILE_LIMIT:
                    raise RuntimeError(f"audio chunk {i} is {os.path.getsize(path) // 1024**2} MB, over the 25 MB the API takes")
                d = float(_run(self.run, chunk_duration_command(path)).strip() or 0) or CHUNK_S
                durations.append(d)
                key = str(i)
                if key not in done:
                    done[key] = [list(x) for x in segments(self.transcribe(path, prompt), d)]
                    self.jobs.save_state(bot_id, touch=False, upload_parts=done)
                parts.append([tuple(x) for x in done[key]])
            lines = stitch(parts, durations)
            st = self.jobs.save_state(bot_id, touch=False, transcript_lines=lines, duration_s=st.get("duration_s") or math.ceil(sum(durations)))
            return self.jobs.drop_state(bot_id, "upload_parts", touch=False)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def loop(self) -> None:
        """Works through the queue; between uploads, once an hour, clears abandoned ones."""
        last_sweep = 0.0
        while True:
            if self.store is not None and time.monotonic() - last_sweep >= SWEEP_EVERY_S:
                last_sweep = time.monotonic()
                try:
                    if (n := sweep(self.store, self.blobs)):
                        log.info("uploads: cleared %d abandoned upload(s)", n)
                except Exception:
                    log.exception("upload sweep failed")
            try:
                bot_id = self.q.get(timeout=SWEEP_EVERY_S)
            except queue.Empty:
                continue
            try:
                self._wait_until_idle()
                if not self.process(bot_id):
                    job = self.jobs.get(bot_id)
                    if job and job["status"] == "queued" and not job.get("deleted_at"):
                        self.q.put(bot_id)  # interrupted by a call: back of the queue, and _wait_until_idle holds it until the call ends
            except Exception:
                log.exception("upload %s stopped", bot_id)
            finally:
                self.q.task_done()

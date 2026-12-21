"""A thumbnail and a filmstrip for every recording, made by ffmpeg reading the MP4 straight from Blob storage.

The thumbnail is one frame from the moment the most people were in the call: Attendee's participant join/leave events give the head count over time, the longest stretch at the highest count wins, and its midpoint is the frame. The filmstrip is one sprite sheet of up to 120 small frames spread over the whole recording, for a scrollable timeline and seek-bar previews. Both go to Blob under thumbs/ and the job state records where (thumb, thumb_at_s, strip).

Thumbnailer runs on its own thread, one recording at a time, ffmpeg at nice 10, and waits while any bot is in a call so it never competes with a live recording for CPU. A recording whose MP4 is missing or empty is marked video_missing instead. One bad recording never stops the thread: its error lands in thumb_error and it gets at most MAX_ATTEMPTS tries.
"""
from __future__ import annotations

import logging
import math
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from .attendee import is_upload_id
from .pipeline import recording_blob
from .transcript import IST_MS

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
EDGE_S = 5.0  # keep the frame off the very first and last seconds, which are often black or the bot's own join screen
FALLBACK_FRACTION = 0.25
UPLOAD_FRACTION = 0.10  # an upload has no join/leave events to find the busiest moment from; a tenth of the way in is past most intros and title cards
THUMB_WIDTH = 640
STRIP_MAX_FRAMES = 120
STRIP_COLS = 10
TILE_W, TILE_H = 160, 90
STRIP_QUALITY = 8  # ffmpeg's JPEG -q:v, 2 (best) to 31; measured on a 90 s test clip: q5 122 KB, q8 96 KB, q11 83 KB
STRIP_MIN_INTERVAL_S = 2
FFMPEG_TIMEOUT_S = 30 * 60
BUSY_WAIT_S = 60
BUSY_POLL_S = 30  # how often a running filmstrip checks whether a bot joined a call
IDLE_WAIT_S = 15 * 60
PAUSE_S = 5


def _clamp(t: float, duration_s: float) -> float:
    if duration_s <= 2 * EDGE_S:
        return max(0.0, min(t, duration_s / 2))
    return max(EDGE_S, min(t, duration_s - EDGE_S))


def _fallback(duration_s: float | None) -> float:
    return _clamp(duration_s * FALLBACK_FRACTION, duration_s) if duration_s else EDGE_S


def upload_moment(duration_s: float | None) -> float:
    """Seconds into an uploaded video for its thumbnail: UPLOAD_FRACTION of the way in, kept EDGE_S off both ends."""
    return _clamp(duration_s * UPLOAD_FRACTION, duration_s) if duration_s else EDGE_S


def head_count_segments(events: list[dict[str, Any]], bot_name: str, window: tuple[int, int] | None = None) -> list[tuple[int, int, int]]:
    """(start_ms, end_ms, people) for each stretch between join/leave events, the bot itself left out. People are counted by name, so one person on a laptop and a phone counts once and stays counted until both devices leave. window clips the stretches to the recording (start_ms, end_ms); the last stretch runs to the window's end."""
    humans = sorted((e for e in events if (e.get("participant_name") or "") != bot_name and e.get("event_type") in ("join", "leave") and e.get("timestamp_ms") is not None), key=lambda e: e["timestamp_ms"])
    present: dict[str, str] = {}
    segments: list[tuple[int, int, int]] = []
    i = 0
    while i < len(humans):
        ts = humans[i]["timestamp_ms"]
        while i < len(humans) and humans[i]["timestamp_ms"] == ts:  # several people admitted at once change the count once
            e = humans[i]
            device = e.get("participant_uuid") or e.get("participant_name") or ""
            if e["event_type"] == "join":
                present[device] = (e.get("participant_name") or device).strip().casefold()
            else:
                present.pop(device, None)
            i += 1
        end = humans[i]["timestamp_ms"] if i < len(humans) else (window[1] if window else ts)
        segments.append((ts, end, len(set(present.values()))))
    if window:
        lo, hi = window
        segments = [(max(a, lo), min(b, hi), n) for a, b, n in segments if min(b, hi) > max(a, lo)]
    return segments


def _choose_reading(events: list[dict[str, Any]], start_ms: int, duration_s: float | None) -> int:
    """0, or IST_MS when the timestamps read as IST wall-clock taken for UTC put more events inside the recording (the skew transcript.video_shift_seconds found on Meet captions)."""
    if not duration_s:
        return 0
    end = start_ms + duration_s * 1000

    def inside(shift: int) -> int:
        return sum(1 for e in events if start_ms <= (e.get("timestamp_ms") or 0) + shift <= end)

    return IST_MS if inside(IST_MS) > inside(0) else 0


def peak_moment(events: list[dict[str, Any]], bot_name: str, recording_started_ms: int | None, duration_s: float | None) -> float:
    """Seconds into the video for the thumbnail: the middle of the longest stretch with the most people in the call, clamped EDGE_S away from both ends. Falls back to a quarter of the way in when the events cannot place it (none, nobody but the bot, or no idea when the recording began)."""
    start = recording_started_ms
    if not start:
        own = [e["timestamp_ms"] for e in events if (e.get("participant_name") or "") == bot_name and e.get("event_type") == "join" and e.get("timestamp_ms")]
        start = min(own) if own else None  # the bot starts recording moments after it is admitted
    if not start or not events:
        return _fallback(duration_s)
    shift = _choose_reading(events, start, duration_s)
    shifted = [{**e, "timestamp_ms": e["timestamp_ms"] + shift} for e in events if e.get("timestamp_ms") is not None]
    window = (start, int(start + duration_s * 1000)) if duration_s else None
    segments = head_count_segments(shifted, bot_name, window)
    peak = max((n for _, _, n in segments), default=0)
    if peak == 0:
        return _fallback(duration_s)
    best: tuple[int, int] | None = None
    run: tuple[int, int] | None = None
    for a, b, n in segments + [(0, 0, -1)]:
        if n == peak and run and run[1] == a:
            run = (run[0], b)
            continue
        if run and (best is None or run[1] - run[0] > best[1] - best[0]):
            best = run
        run = (a, b) if n == peak else None
    assert best is not None
    t = ((best[0] + best[1]) / 2 - start) / 1000
    return _clamp(t, duration_s) if duration_s else max(0.0, t)


def strip_plan(duration_s: float) -> dict[str, int]:
    """The filmstrip's layout: one frame every interval_s seconds, at most STRIP_MAX_FRAMES, in a grid STRIP_COLS wide of TILE_W x TILE_H tiles. Frame k shows second k * interval_s and sits at column k % cols, row k // cols."""
    interval = max(STRIP_MIN_INTERVAL_S, math.ceil(duration_s / STRIP_MAX_FRAMES))
    # One short of duration / interval: fps never emits the frame at the very end, and a tile it did not fill comes out black.
    count = max(1, min(STRIP_MAX_FRAMES, math.ceil(duration_s / interval) - 1))
    cols = min(STRIP_COLS, count)
    return {"interval_s": interval, "cols": cols, "rows": math.ceil(count / cols), "count": count, "tile_w": TILE_W, "tile_h": TILE_H}


NICE = ["nice", "-n", "10"]


def probe_command(url: str) -> list[str]:
    return ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", url]


def thumb_command(url: str, at_s: float, out: str) -> list[str]:
    """-ss before -i seeks in the input, so ffmpeg reads only the bytes around that moment instead of decoding up to it."""
    return [*NICE, "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1", "-ss", f"{at_s:.2f}", "-i", url, "-frames:v", "1", "-vf", f"scale={THUMB_WIDTH}:-2", "-q:v", "4", out]


def strip_command(url: str, plan: dict[str, int], out: str) -> list[str]:
    """Decodes keyframes only (-skip_frame nokey), which is what makes a whole-recording pass affordable; fps picks one frame per interval and tile lays them out in one JPEG. STRIP_QUALITY 8 (was 5) makes the sheet about a fifth smaller; a seek-bar preview is a 160 px glance, not a frame to study."""
    w, h = plan["tile_w"], plan["tile_h"]
    vf = f"fps=1/{plan['interval_s']},scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,tile={plan['cols']}x{plan['rows']}"
    return [*NICE, "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1", "-skip_frame", "nokey", "-i", url, "-an", "-sn", "-dn", "-vf", vf, "-frames:v", "1", "-q:v", str(STRIP_QUALITY), out]


def serve_type(st: dict[str, Any]) -> dict[str, str]:
    """{content_type: ...} for an uploaded file that is not an MP4 (a .mov or .webm), so its signed link says what it is; {} for everything else, which keeps video/mp4."""
    t = (st.get("upload") or {}).get("serve_type")
    return {"content_type": t} if t and t != "video/mp4" else {}


def thumb_blob(bot_id: str) -> str:
    return f"thumbs/{bot_id}.jpg"


def strip_blob(bot_id: str) -> str:
    return f"thumbs/{bot_id}-strip.jpg"


Runner = Callable[..., Any]

_SAS_RE = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_SIG_RE = re.compile(r"\b(sig|se|st|sp|sv|sr|skoid|sktid)=[^&\s'\"]+")


def scrub(text: str) -> str:
    """ffmpeg names its input in error messages; the input is a signed Blob link, so the query string (the signature) is cut before the text is logged or stored."""
    return _SIG_RE.sub(r"\1=[redacted]", _SAS_RE.sub(r"\1?[redacted]", text or ""))


class Interrupted(Exception):
    """A bot joined a call while ffmpeg was running, so it was stopped; the recording goes back in the queue without using up a try."""


def _tool(cmd: list[str]) -> str:
    return "ffprobe" if cmd[0] == "ffprobe" else "ffmpeg"


def _run(run: Runner, cmd: list[str]) -> str:
    """Runs one ffmpeg/ffprobe command and returns its stdout; raises RuntimeError with the tail of stderr (signature removed) when it fails."""
    p = run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_S)
    if p.returncode != 0:
        raise RuntimeError(f"{_tool(cmd)} exited {p.returncode}: {scrub((p.stderr or '').strip()[-300:])}")
    return p.stdout or ""


def _run_interruptible(popen: Runner, cmd: list[str], busy: Callable[[], bool], poll_s: float = BUSY_POLL_S) -> None:
    """Runs a long ffmpeg command, checking busy() every poll_s seconds; kills it and raises Interrupted as soon as a bot is in a call, RuntimeError on failure or after FFMPEG_TIMEOUT_S."""
    p = popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    waited = 0.0
    while True:
        try:
            _, err = p.communicate(timeout=poll_s)
            break
        except subprocess.TimeoutExpired:
            waited += poll_s
            try:
                stop = busy()
            except Exception:  # noqa: BLE001
                stop = True  # cannot tell: assume a call, the safe side for the live recording
            if stop or waited >= FFMPEG_TIMEOUT_S:
                p.kill()
                p.communicate()
                if stop:
                    raise Interrupted("a bot joined a call") from None
                raise RuntimeError(f"ffmpeg ran longer than {FFMPEG_TIMEOUT_S}s") from None
    if p.returncode != 0:
        raise RuntimeError(f"{_tool(cmd)} exited {p.returncode}: {scrub((err or '').strip()[-300:])}")


def needs_thumbnail(job: dict[str, Any]) -> bool:
    """A finished recording someone attended (or an upload, which has no attendance) that has no thumbnail yet, is not known to lack a video, and has tries left."""
    st = job.get("state") or {}
    return job.get("status") == "done" and not st.get("skipped") and (bool(st.get("attended")) or st.get("source") == "upload") and not st.get("thumb") and not st.get("video_missing") and int(st.get("thumb_attempts") or 0) < MAX_ATTEMPTS


def needs_video_check(job: dict[str, Any]) -> bool:
    """Any recording, finished or failed, attended or not, whose MP4 has not been looked at yet: a failed bot can still leave an empty blob behind that the player would point at."""
    st = job.get("state") or {}
    return job.get("status") not in ("queued", "running") and not st.get("video_missing") and not st.get("video_checked_at") and int(st.get("video_check_attempts") or 0) < MAX_ATTEMPTS


def _when(job: dict[str, Any]) -> str:
    return ((job.get("state") or {}).get("meta") or {}).get("start_time") or job.get("created_at") or ""


class Thumbnailer:
    def __init__(self, *, jobs: Any, blobs: Any, attendee: Any, bot_name: str, container: str, work_dir: str, busy: Callable[[], bool], run: Runner = subprocess.run, popen: Runner = subprocess.Popen, sleep: Callable[[float], None] = time.sleep):
        """busy says whether any bot is in a call right now; blobs is a RecordingBlobs."""
        self.jobs = jobs
        self.blobs = blobs
        self.attendee = attendee
        self.bot_name = bot_name
        self.container = container
        self.work_dir = os.path.join(work_dir, "thumbs")
        self.busy = busy
        self.run = run
        self.popen = popen
        self.sleep = sleep
        self._wake = threading.Event()

    def wake(self) -> None:
        """Called when the pipeline finishes a recording, so its thumbnail does not wait for the next idle check."""
        self._wake.set()

    def candidates(self) -> list[str]:
        """Bot ids needing a thumbnail, newest meeting first, so a call that just ended jumps ahead of the backfill."""
        jobs = [j for j in self.jobs.listing(5000) if needs_thumbnail(j)]
        return [j["bot_id"] for j in sorted(jobs, key=_when, reverse=True)]

    def _blob_name(self, bot_id: str, st: dict[str, Any]) -> str | None:
        if "blob_name" in st:
            return st["blob_name"]
        if is_upload_id(bot_id):
            raise RuntimeError("uploaded recording has no blob name")
        known, name = recording_blob(self.attendee.recording(bot_id), self.container)
        if not known:
            raise RuntimeError(f"Attendee's recording URL is outside container {self.container}")
        self.jobs.save_state(bot_id, touch=False, blob_name=name)
        return name

    def check_video(self, bot_id: str) -> bool:
        """Looks at the recording's blob and stores video_missing (absent or 0 bytes) or video_checked_at. Returns True when there is a playable file."""
        name = self._blob_name(bot_id, self.jobs.state(bot_id))
        size = self.blobs.size(name) if name else None
        now = datetime.now(timezone.utc).isoformat()
        if not size:
            log.warning("bot %s: no playable MP4 (%s), marking video_missing", bot_id, "no file" if not name else "blob absent" if size is None else "0 bytes")
            self.jobs.save_state(bot_id, touch=False, video_missing=True, video_checked_at=now)
            return False
        self.jobs.save_state(bot_id, touch=False, video_checked_at=now)
        return True

    def check_videos(self) -> int:
        """check_video for every recording not yet looked at, whatever its status. Cheap (one HEAD request each), so it does not wait for calls to end. Returns how many it marked missing."""
        missing = 0
        for job in self.jobs.listing(5000):
            if not needs_video_check(job):
                continue
            try:
                missing += not self.check_video(job["bot_id"])
            except Exception as e:  # noqa: BLE001
                tries = int(self.jobs.state(job["bot_id"]).get("video_check_attempts") or 0) + 1
                log.warning("bot %s: could not check the MP4 (%d/%d): %s", job["bot_id"], tries, MAX_ATTEMPTS, scrub(str(e)))
                self.jobs.save_state(job["bot_id"], touch=False, video_check_attempts=tries)
        return missing

    def process(self, bot_id: str) -> dict[str, Any]:
        """Makes and uploads the thumbnail and filmstrip for one recording, or marks it video_missing. Raises on failure; attempt() records it."""
        if not self.check_video(bot_id):
            return self.jobs.state(bot_id)
        st = self.jobs.state(bot_id)
        url = self.blobs.playback_url(st["blob_name"], **serve_type(st))
        try:
            duration = float(_run(self.run, probe_command(url)).strip())
        except (RuntimeError, ValueError):
            duration = float(st.get("duration_s") or 0)
        if duration <= 0:
            raise RuntimeError("cannot tell how long the recording is")
        at = upload_moment(duration) if is_upload_id(bot_id) else peak_moment(self.attendee.participant_events(bot_id), self.bot_name, st.get("recording_started_ms"), duration)
        os.makedirs(self.work_dir, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_-]", "", bot_id)
        thumb_path, strip_path = os.path.join(self.work_dir, f"{safe}.jpg"), os.path.join(self.work_dir, f"{safe}-strip.jpg")
        try:
            _run(self.run, thumb_command(url, at, thumb_path))
            self.blobs.upload(thumb_blob(bot_id), thumb_path, "image/jpeg")
            updates: dict[str, Any] = {"thumb": thumb_blob(bot_id), "thumb_at_s": round(at, 2), "thumb_v": int(time.time()), "thumb_error": None}
            plan = strip_plan(duration)
            try:
                _run_interruptible(self.popen, strip_command(url, plan, strip_path), self.busy)
                self.blobs.upload(strip_blob(bot_id), strip_path, "image/jpeg")
                updates["strip"] = {**plan, "blob": strip_blob(bot_id)}
            except Interrupted:
                raise
            except Exception as e:  # noqa: BLE001
                # A thumbnail without a filmstrip is still worth keeping; the watch page just has no timeline previews.
                log.warning("bot %s: filmstrip failed: %s", bot_id, scrub(str(e)))
                updates |= {"strip": None, "strip_error": scrub(f"{type(e).__name__}: {e}")[:500]}
            return self.jobs.save_state(bot_id, touch=False, **updates)
        finally:
            for p in (thumb_path, strip_path):
                if os.path.exists(p):
                    os.remove(p)

    def attempt(self, bot_id: str) -> bool:
        """process() with its failure stored as thumb_error and counted towards MAX_ATTEMPTS, never raised."""
        try:
            self.process(bot_id)
            return True
        except Interrupted:
            log.info("bot %s: thumbnail work stopped because a bot joined a call; it goes again later", bot_id)
            return False
        except Exception as e:  # noqa: BLE001
            tries = int(self.jobs.state(bot_id).get("thumb_attempts") or 0) + 1
            msg = scrub(f"{type(e).__name__}: {e}")
            log.warning("bot %s: thumbnail attempt %d/%d failed: %s", bot_id, tries, MAX_ATTEMPTS, msg)
            self.jobs.save_state(bot_id, touch=False, thumb_attempts=tries, thumb_error=msg[:500])
            return False

    def _wait_until_idle(self) -> None:
        while True:
            try:
                if not self.busy():
                    return
            except Exception as e:  # noqa: BLE001
                log.warning("thumbnails: cannot tell whether a bot is in a call (%s); waiting", e)
            self.sleep(BUSY_WAIT_S)

    def run_once(self, limit: int | None = None) -> int:
        """Works through candidates newest first, rechecking after each one so a new recording goes next. Returns how many it tried."""
        tried = 0
        while limit is None or tried < limit:
            todo = self.candidates()
            if not todo:
                break
            self._wait_until_idle()
            self.attempt(todo[0])
            tried += 1
            self.sleep(PAUSE_S)
        return tried

    def loop(self) -> None:
        if not self.blobs.configured:
            log.warning("thumbnails off: AZURE_STORAGE_ACCOUNT_NAME and AZURE_STORAGE_ACCOUNT_KEY are not set")
            return
        while True:
            try:
                if (gone := self.check_videos()):
                    log.info("video check: %d recording(s) have no playable MP4", gone)
            except Exception:
                log.exception("video check pass stopped")
            try:
                n = self.run_once()
                if n:
                    log.info("thumbnails: %d recording(s) done this pass", n)
            except Exception:
                log.exception("thumbnail pass stopped")
            self._wake.wait(IDLE_WAIT_S)
            self._wake.clear()

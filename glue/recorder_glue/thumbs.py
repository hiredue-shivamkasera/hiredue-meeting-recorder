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

from .pipeline import recording_blob
from .transcript import IST_MS

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
EDGE_S = 5.0  # keep the frame off the very first and last seconds, which are often black or the bot's own join screen
FALLBACK_FRACTION = 0.25
THUMB_WIDTH = 640
STRIP_MAX_FRAMES = 120
STRIP_COLS = 10
TILE_W, TILE_H = 160, 90
STRIP_MIN_INTERVAL_S = 2
FFMPEG_TIMEOUT_S = 30 * 60
BUSY_WAIT_S = 60
IDLE_WAIT_S = 15 * 60
PAUSE_S = 5


def _clamp(t: float, duration_s: float) -> float:
    if duration_s <= 2 * EDGE_S:
        return max(0.0, min(t, duration_s / 2))
    return max(EDGE_S, min(t, duration_s - EDGE_S))


def _fallback(duration_s: float | None) -> float:
    return _clamp(duration_s * FALLBACK_FRACTION, duration_s) if duration_s else EDGE_S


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
    return [*NICE, "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2", "-ss", f"{at_s:.2f}", "-i", url, "-frames:v", "1", "-vf", f"scale={THUMB_WIDTH}:-2", "-q:v", "4", out]


def strip_command(url: str, plan: dict[str, int], out: str) -> list[str]:
    """Decodes keyframes only (-skip_frame nokey), which is what makes a whole-recording pass affordable; fps picks one frame per interval and tile lays them out in one JPEG."""
    w, h = plan["tile_w"], plan["tile_h"]
    vf = f"fps=1/{plan['interval_s']},scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,tile={plan['cols']}x{plan['rows']}"
    return [*NICE, "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2", "-skip_frame", "nokey", "-i", url, "-an", "-sn", "-dn", "-vf", vf, "-frames:v", "1", "-q:v", "5", out]


def thumb_blob(bot_id: str) -> str:
    return f"thumbs/{bot_id}.jpg"


def strip_blob(bot_id: str) -> str:
    return f"thumbs/{bot_id}-strip.jpg"


Runner = Callable[..., Any]


def _run(run: Runner, cmd: list[str]) -> str:
    """Runs one ffmpeg/ffprobe command and returns its stdout; raises RuntimeError with the tail of stderr when it fails."""
    p = run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_S)
    if p.returncode != 0:
        raise RuntimeError(f"{'ffprobe' if cmd[0] == 'ffprobe' else 'ffmpeg'} exited {p.returncode}: {(p.stderr or '').strip()[-300:]}")
    return p.stdout or ""


def needs_thumbnail(job: dict[str, Any]) -> bool:
    """A finished recording someone attended that has no thumbnail yet, is not known to lack a video, and has tries left."""
    st = job.get("state") or {}
    return job.get("status") == "done" and not st.get("skipped") and bool(st.get("attended")) and not st.get("thumb") and not st.get("video_missing") and int(st.get("thumb_attempts") or 0) < MAX_ATTEMPTS


def _when(job: dict[str, Any]) -> str:
    return ((job.get("state") or {}).get("meta") or {}).get("start_time") or job.get("created_at") or ""


class Thumbnailer:
    def __init__(self, *, jobs: Any, blobs: Any, attendee: Any, bot_name: str, container: str, work_dir: str, busy: Callable[[], bool], run: Runner = subprocess.run, sleep: Callable[[float], None] = time.sleep):
        """busy says whether any bot is in a call right now; blobs is a RecordingBlobs."""
        self.jobs = jobs
        self.blobs = blobs
        self.attendee = attendee
        self.bot_name = bot_name
        self.container = container
        self.work_dir = os.path.join(work_dir, "thumbs")
        self.busy = busy
        self.run = run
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
        known, name = recording_blob(self.attendee.recording(bot_id), self.container)
        if not known:
            raise RuntimeError(f"Attendee's recording URL is outside container {self.container}")
        self.jobs.save_state(bot_id, blob_name=name)
        return name

    def process(self, bot_id: str) -> dict[str, Any]:
        """Makes and uploads the thumbnail and filmstrip for one recording, or marks it video_missing. Raises on failure; attempt() records it."""
        st = self.jobs.state(bot_id)
        name = self._blob_name(bot_id, st)
        size = self.blobs.size(name) if name else None
        if not size:
            log.warning("bot %s: no playable MP4 (%s), marking video_missing", bot_id, "blob absent" if size is None else "0 bytes")
            return self.jobs.save_state(bot_id, video_missing=True, video_checked_at=datetime.now(timezone.utc).isoformat())
        url = self.blobs.playback_url(name)
        try:
            duration = float(_run(self.run, probe_command(url)).strip())
        except (RuntimeError, ValueError):
            duration = float(st.get("duration_s") or 0)
        if duration <= 0:
            raise RuntimeError("cannot tell how long the recording is")
        at = peak_moment(self.attendee.participant_events(bot_id), self.bot_name, st.get("recording_started_ms"), duration)
        os.makedirs(self.work_dir, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_-]", "", bot_id)
        thumb_path, strip_path = os.path.join(self.work_dir, f"{safe}.jpg"), os.path.join(self.work_dir, f"{safe}-strip.jpg")
        try:
            _run(self.run, thumb_command(url, at, thumb_path))
            self.blobs.upload(thumb_blob(bot_id), thumb_path, "image/jpeg")
            updates: dict[str, Any] = {"thumb": thumb_blob(bot_id), "thumb_at_s": round(at, 2), "thumb_v": int(time.time()), "thumb_error": None}
            plan = strip_plan(duration)
            try:
                _run(self.run, strip_command(url, plan, strip_path))
                self.blobs.upload(strip_blob(bot_id), strip_path, "image/jpeg")
                updates["strip"] = {**plan, "blob": strip_blob(bot_id)}
            except Exception as e:  # noqa: BLE001
                # A thumbnail without a filmstrip is still worth keeping; the watch page just has no timeline previews.
                log.warning("bot %s: filmstrip failed: %s", bot_id, e)
                updates |= {"strip": None, "strip_error": f"{type(e).__name__}: {e}"[:500]}
            return self.jobs.save_state(bot_id, **updates)
        finally:
            for p in (thumb_path, strip_path):
                if os.path.exists(p):
                    os.remove(p)

    def attempt(self, bot_id: str) -> bool:
        """process() with its failure stored as thumb_error and counted towards MAX_ATTEMPTS, never raised."""
        try:
            self.process(bot_id)
            return True
        except Exception as e:  # noqa: BLE001
            tries = int(self.jobs.state(bot_id).get("thumb_attempts") or 0) + 1
            log.warning("bot %s: thumbnail attempt %d/%d failed: %s", bot_id, tries, MAX_ATTEMPTS, e)
            self.jobs.save_state(bot_id, thumb_attempts=tries, thumb_error=f"{type(e).__name__}: {e}"[:500])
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
                n = self.run_once()
                if n:
                    log.info("thumbnails: %d recording(s) done this pass", n)
            except Exception:
                log.exception("thumbnail pass stopped")
            self._wake.wait(IDLE_WAIT_S)
            self._wake.clear()

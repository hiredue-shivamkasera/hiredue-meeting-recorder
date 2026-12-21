"""The daily Meet check (canary). Once a day the glue makes a Meet call of its own on recorder@'s calendar, sends a bot into it and waits for the bot to reach joined_recording, then cleans everything up.

Why: in October and November 2026 Google Meet renamed "Turn on captions" to "Captions and translation". Attendee's pinned version only knew the old label, so for 30 days every bot joined, never reached recording and failed, and nobody noticed. A lone bot in a fresh call does reach joined_recording on a working version, so "joined and recording within WAIT_S" is the signal.

A canary bot never becomes a recording: its id goes into canary_bots before anything else can see it, its metadata carries canary=true, and the webhook, the pipeline, Health and the calendar views all skip it. Results live in canary_runs for KEEP_DAYS.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
TITLE = "Recorder daily check"
CALL_MINUTES = 15
POLL_S = 15
WAIT_S = 600  # ten minutes to reach recording; a working bot takes under a minute
END_WAIT_S = 180  # after leave, how long to wait for the bot to end before asking Attendee to delete its data
BUSY_BOTS = 3  # skip the check while this many real bots are in calls: the VM's CPU belongs to them
RETRY_AFTER = timedelta(hours=1)
MAX_TRIES = 3  # the first attempt plus two retries an hour apart
STALE_AFTER = timedelta(hours=30)  # Health turns red when no check has passed for this long
KEEP_DAYS = 60
STARTUP_DELAY_S = 120
TICK_S = 60
PASS_STATES = ("joined_recording", "joined_recording_paused")
RECORDING_EVENT = "recording_permission_granted"
IN_CALL_STATES = ("joining", "waiting_room", "joined_not_recording", "joined_recording", "joined_recording_paused", "leaving")
DONE_STATES = ("ended", "fatal_error", "data_deleted")
# Attendee's BotDebugScreenshot files at our pin: bot_controller.py saves them as debug_screenshot_<object_id>.png, object_id being shot_ plus 16 random letters and digits, through the bot_debug_screenshots storage, whose container falls back to AZURE_RECORDING_STORAGE_CONTAINER_NAME (recordings; we do not set the screenshot one) at its root. The name does not carry the bot id; the link to the bot lives only in Attendee's database, which its API does not expose.
SCREENSHOT_PREFIX = "debug_screenshot_shot_"
MANUAL_EVERY = timedelta(minutes=10)  # Run check now: at most one manual check this often
EMAIL_SUBJECT = "Meeting recorder: daily Meet check failed"


def is_canary_bot(bot: dict[str, Any] | None) -> bool:
    return str(((bot or {}).get("metadata") or {}).get("canary", "")).lower() in ("true", "1")


def event_title(no_rec_tag: str = "[no-rec]") -> str:
    return f"{no_rec_tag} {TITLE}"


def is_canary_event(event: dict[str, Any] | None, ids: frozenset[str] | set[str] = frozenset(), no_rec_tag: str = "[no-rec]") -> bool:
    """The calendar event a check made: its id is one canary_runs recorded, or, as a fallback for an event whose run row is gone, its whole title (whitespace stripped) is exactly '<no-rec tag> Recorder daily check'. A meeting that merely mentions the phrase is not one."""
    ev = event or {}
    if ev.get("id") and ev["id"] in ids:
        return True
    return (ev.get("name") or ev.get("summary") or "").strip() == event_title(no_rec_tag)


def parse_at(value: str) -> tuple[int, int]:
    """'07:00' -> (7, 0); anything unreadable falls back to 07:00."""
    try:
        h, m = (int(x) for x in (value or "").strip().split(":", 1))
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except ValueError:
        pass
    return 7, 0


def slot(now: datetime, at: str) -> datetime:
    """The latest scheduled time (at, India time) at or before now, in UTC."""
    h, m = parse_at(at)
    local = now.astimezone(IST)
    s = local.replace(hour=h, minute=m, second=0, microsecond=0)
    if s > local:
        s -= timedelta(days=1)
    return s.astimezone(timezone.utc)


def next_slot(now: datetime, at: str) -> datetime:
    return slot(now, at) + timedelta(days=1)


def due(now: datetime, at: str, attempts: list[dict[str, Any]]) -> bool:
    """Whether a scheduled check should start now. attempts are the scheduled runs started since the current slot. None yet: run now, so a slot missed while the glue was down runs once after the restart, not once per missed day. A pass or a failure settles the slot. A run skipped because bots were busy is tried again RETRY_AFTER later; a run cut short by a restart (interrupted, once its cleanup worked) is tried again at once; both count toward MAX_TRIES for the slot. A run whose cleanup is still pending (cleaning) blocks the slot until recover() finishes it."""
    if any(a["result"] in ("pass", "fail", "running", "cleaning") for a in attempts):
        return False
    tries = [a for a in attempts if a["result"] in ("skipped", "interrupted")]
    if not tries:
        return True
    if len(tries) >= MAX_TRIES:
        return False
    last = max(tries, key=lambda a: a["started_at"])
    return last["result"] == "interrupted" or now >= _dt(last["started_at"]) + RETRY_AFTER


def _dt(iso: str | None) -> datetime:
    return datetime.fromisoformat((iso or "").replace("Z", "+00:00"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CanaryStore:
    """canary_runs: one row per check. canary_bots: every bot id a check ever made, kept for good (a few bytes a day) so a late webhook for one is always recognised."""

    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS canary_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, trigger TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, result TEXT NOT NULL, state TEXT, sub_state TEXT, seconds_to_recording REAL, error TEXT, bot_id TEXT, meet_url TEXT, event_id TEXT, screenshot TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS canary_bots (bot_id TEXT PRIMARY KEY, created_at TEXT NOT NULL)")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self._path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c

    def start(self, trigger: str, now: datetime | None = None, result: str = "running") -> int:
        with self._lock, self._conn() as c:
            return int(c.execute("INSERT INTO canary_runs (trigger, started_at, result) VALUES (?, ?, ?)", (trigger, (now or datetime.now(timezone.utc)).isoformat(), result)).lastrowid)

    def update(self, run_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock, self._conn() as c:
            c.execute(f"UPDATE canary_runs SET {cols} WHERE id = ?", (*fields.values(), run_id))

    def get(self, run_id: int) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM canary_runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def recent(self, n: int = 14) -> list[dict[str, Any]]:
        """The last n runs, newest first."""
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM canary_runs ORDER BY started_at DESC, id DESC LIMIT ?", (n,))]

    def scheduled_since(self, since: datetime) -> list[dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM canary_runs WHERE trigger = 'schedule' AND started_at >= ? ORDER BY started_at", (since.isoformat(),))]

    def last_pass(self) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM canary_runs WHERE result = 'pass' ORDER BY started_at DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def unfinished(self) -> list[dict[str, Any]]:
        """Runs a restart cut short ('running') or whose cleanup has not worked yet ('cleaning')."""
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM canary_runs WHERE result IN ('running', 'cleaning')")]

    def event_ids(self) -> frozenset[str]:
        """Every calendar event a check made, for the views that must hide it."""
        with self._conn() as c:
            return frozenset(r[0] for r in c.execute("SELECT event_id FROM canary_runs WHERE coalesce(event_id, '') <> ''"))

    def last_manual(self) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM canary_runs WHERE trigger LIKE 'manual:%' ORDER BY started_at DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def add_bot(self, bot_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT OR IGNORE INTO canary_bots VALUES (?, ?)", (bot_id, _now_iso()))

    def is_canary(self, bot_id: str | None) -> bool:
        if not bot_id:
            return False
        with self._conn() as c:
            return c.execute("SELECT 1 FROM canary_bots WHERE bot_id = ?", (bot_id,)).fetchone() is not None

    def prune(self, now: datetime) -> list[dict[str, Any]]:
        """Deletes runs older than KEEP_DAYS and returns them, so the caller can remove their saved screenshots."""
        cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
        with self._lock, self._conn() as c:
            old = [dict(r) for r in c.execute("SELECT * FROM canary_runs WHERE started_at < ?", (cutoff,))]
            c.execute("DELETE FROM canary_runs WHERE started_at < ?", (cutoff,))
        return old


def describe_seconds(s: float | None) -> str:
    if s is None:
        return ""
    s = int(round(s))
    return f"{s} s" if s < 120 else f"{s // 60} min {s % 60} s"


def _when(iso: str | None, now: datetime) -> str:
    """'07:01' today, else 'Mon 21 Dec 07:01', India time."""
    if not iso:
        return "never"
    t = _dt(iso).astimezone(IST)
    return t.strftime("%H:%M") if t.date() == now.astimezone(IST).date() else f"{t.strftime('%a')} {t.day} {t.strftime('%b %H:%M')}"


def _reason(run: dict[str, Any]) -> str:
    sub, err = run.get("sub_state") or "", run.get("error") or ""
    parts = [p for p in (run.get("state") and f"state {run['state']}", sub, "" if err and err in sub else err) if p]
    return "; ".join(parts) or "no reason recorded"


def check(store: CanaryStore | None, now: datetime, *, enabled: bool = True, at: str = "07:00") -> dict[str, Any]:
    """The Health row. Critical (ok False) when the last finished check failed or no check has passed for STALE_AFTER. 'warn' marks a not-ok row as a warning instead: switched off, or no check has run yet. 'dots' are the last 14 runs, oldest first; 'shot_run' names the failed run whose debug screenshot founders can open."""
    if store is None:
        return {"ok": False, "warn": True, "detail": "not set up on this server", "dots": []}
    runs = store.recent(14)
    dots = [{"tone": {"pass": "pass", "fail": "fail"}.get(r["result"], "none"), "label": f"{_when(r['started_at'], now)}: " + {"pass": f"passed, recording in {describe_seconds(r['seconds_to_recording'])}", "fail": f"failed ({_reason(r)})", "skipped": f"skipped ({r.get('error') or 'bots busy'})", "running": "running now", "interrupted": "cut short by a restart", "cleaning": "cut short by a restart; cleanup pending"}.get(r["result"], r["result"])} for r in reversed(runs)]
    finished = [r for r in runs if r["result"] in ("pass", "fail")]
    last_pass = store.last_pass()
    out: dict[str, Any] = {"dots": dots, "running": any(r["result"] == "running" for r in runs)}
    if not enabled:
        return {**out, "ok": False, "warn": True, "detail": "switched off (CANARY_ENABLED=false), so nothing notices if Google Meet changes break the bot"}
    if not runs:
        return {**out, "ok": False, "warn": True, "detail": f"no check has run yet; it runs every day at {at} IST and shortly after the glue starts"}
    last = finished[0] if finished else None
    if last and last["result"] == "fail":
        return {**out, "ok": False, "shot_run": last["id"] if last.get("screenshot") else None, "detail": f"failed {_when(last['started_at'], now)}: {_reason(last)}. Last pass: {_when(last_pass['started_at'] if last_pass else None, now)}."}
    if not last_pass or now - _dt(last_pass["started_at"]) > STALE_AFTER:
        latest = runs[0]
        return {**out, "ok": False, "detail": f"no check has passed in {int(STALE_AFTER.total_seconds() // 3600)} hours (last pass: {_when(last_pass['started_at'] if last_pass else None, now)}); latest run {_when(latest['started_at'], now)} {latest['result']}" + (f": {latest['error']}" if latest.get("error") else "")}
    return {**out, "ok": True, "detail": f"passed {_when(last_pass['started_at'], now)}, joined and recording in {describe_seconds(last_pass['seconds_to_recording'])}"}


def failure_email(run: dict[str, Any], last_pass: dict[str, Any] | None, attendee_commit: str, base_url: str, now: datetime) -> str:
    """Plain text for the founders when a check fails: what happened and what to do."""
    lines = [
        "The meeting recorder's daily check sent a bot into a fresh Google Meet call and the bot did not start recording.",
        "",
        f"When: {_when(run['started_at'], now)} IST ({run.get('trigger', '')})",
        f"State reached: {run.get('state') or 'unknown'}" + (f" ({run['sub_state']})" if run.get("sub_state") else ""),
        f"Error: {run.get('error') or 'none recorded'}",
        f"Last pass: {_when(last_pass['started_at'], now) if last_pass else 'never'}",
        f"Attendee pin: {attendee_commit or 'see ATTENDEE_COMMIT in the repo'}",
        "",
        "Until this is fixed, real meetings are probably not being recorded either.",
        "",
        "What to do:",
        "1. Open Health on the site and look at the Daily Meet check row; founders can open the bot's last screenshot from there.",
        "2. Check Attendee upstream (github.com/attendee-labs/attendee) for a Google Meet fix since our pin: commits touching bots/google_meet_bot_adapter or bots/web_bot_adapter. The weekly 'Attendee upstream' issue lists them.",
        "3. Bump ATTENDEE_COMMIT to a commit with the fix, check that every file in patches/ still applies (scripts/deploy.sh stops if one does not), deploy outside meeting hours.",
        "4. Press Run check now on Health and wait for it to pass.",
        "",
        f"Health: {base_url}/status",
    ]
    return "\n".join(lines)


class CanaryRunner:
    """Runs one check end to end and keeps the daily schedule. google needs create_event(..., send_updates='none') and delete_event; attendee is an AttendeeClient; blobs a RecordingBlobs (only for the screenshot). Every wait goes through sleep and clock, so tests run it instantly."""

    def __init__(self, *, store: CanaryStore, attendee: Any, google: Callable[[], Any], blobs: Any, settings: Any, attendee_commit: str = "", clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), sleep: Callable[[float], None] = time.sleep):
        self.store = store
        self.attendee = attendee
        self.google = google
        self.blobs = blobs
        self.s = settings
        self.attendee_commit = attendee_commit
        self.clock = clock
        self.sleep = sleep
        self._busy = threading.Lock()

    @property
    def at(self) -> str:
        return getattr(self.s, "canary_at", "07:00")

    def busy_bots(self) -> int:
        return sum(1 for b in self.attendee.active_bots() if b.get("state") in IN_CALL_STATES and not is_canary_bot(b))

    def run(self, trigger: str = "schedule") -> dict[str, Any]:
        """One check. Returns the finished run row; {'result': 'already running'} when another check holds the lock."""
        if not self._busy.acquire(blocking=False):
            return {"result": "already running"}
        try:
            return self._run(trigger)
        finally:
            self._busy.release()

    def _run(self, trigger: str) -> dict[str, Any]:
        started = self.clock()
        try:
            busy = self.busy_bots()
        except Exception as e:  # noqa: BLE001
            busy = 0
            log.warning("recorder canary: could not count bots in calls (%s); running anyway", e)
        if busy >= BUSY_BOTS:
            rid = self.store.start(trigger, started, result="skipped")
            self.store.update(rid, finished_at=self.clock().isoformat(), error=f"{busy} bots were in calls")
            log.info("recorder canary skipped: %d bots in calls", busy)
            return self.store.get(rid) or {}
        rid = self.store.start(trigger, started)
        outcome: dict[str, Any] = {"result": "fail", "state": "", "sub_state": "", "error": ""}
        event_id = bot_id = ""
        try:
            event_id = uuid.uuid4().hex  # our own event id (base32hex), stored first, so a create that fails after Google made the event, or a restart, can still find and delete it
            self.store.update(rid, event_id=event_id)
            meet_url = self._make_call(started, event_id)
            self.store.update(rid, meet_url=meet_url)
            bot = self.attendee.create_bot(self._bot_request(meet_url))
            bot_id = bot["id"]
            self.store.add_bot(bot_id)  # before anything else can see it: the webhook and the pipeline check this table
            self.store.update(rid, bot_id=bot_id)
            outcome = self._watch(bot_id, started)
        except Exception as e:  # noqa: BLE001
            log.exception("recorder canary: the check itself broke")
            outcome = {**outcome, "result": "fail", "error": f"{type(e).__name__}: {e}"[:500]}
        finally:
            shot = ""
            if outcome.get("result") == "fail" and bot_id:
                shot = self._save_screenshot(bot_id, started, others_at_start=busy)
            self._cleanup(bot_id, event_id)
            fields = dict(finished_at=self.clock().isoformat(), result=outcome["result"], state=outcome.get("state") or "", sub_state=outcome.get("sub_state") or "", error=(outcome.get("error") or "")[:500], seconds_to_recording=outcome.get("seconds"), screenshot=shot)
            for attempt in (1, 2):  # a run must not stay 'running' because one write failed: that would block the slot and Run check now
                try:
                    self.store.update(rid, **fields)
                    break
                except Exception:  # noqa: BLE001
                    log.exception("recorder canary: could not record the result (attempt %d)", attempt)
        run = self.store.get(rid) or {}
        if run.get("result") == "pass":
            log.info("recorder canary passed: joined and recording in %s (bot %s)", describe_seconds(run.get("seconds_to_recording")), bot_id)
        else:
            log.error("recorder canary failed: state=%s sub_state=%s error=%s bot=%s", run.get("state") or "", run.get("sub_state") or "", run.get("error") or "", bot_id)
            self._email(run)
        try:
            for old in self.store.prune(self.clock()):
                if old.get("screenshot") and self.blobs is not None:
                    self.blobs.delete_blobs([old["screenshot"]])
        except Exception:  # noqa: BLE001
            log.exception("recorder canary: pruning old runs failed")
        return run

    def _make_call(self, start: datetime, event_id: str) -> str:
        """A 15-minute event with our own id on recorder@'s primary calendar with a fresh Meet link, nobody invited, nobody notified; returns the Meet link. The no-rec tag keeps calendar sync from sending a bot of its own. If the create fails (Google may have made the event before the error), the event is deleted by that id."""
        try:
            ev = self.google().create_event(summary=event_title(self.s.no_rec_tag), start_iso=start.astimezone(IST).isoformat(), end_iso=(start + timedelta(minutes=CALL_MINUTES)).astimezone(IST).isoformat(), attendees=[], description="Made by the meeting recorder's daily check. It deletes this event when the check ends.", send_updates="none", event_id=event_id)
        except Exception:
            self._ok("delete a half-made calendar event", lambda: self.google().delete_event(event_id))
            raise
        if not ev.get("meet"):
            raise RuntimeError("Google Calendar returned no Meet link for the check's event")
        return ev["meet"]

    def _bot_request(self, meet_url: str) -> dict[str, Any]:
        """Like Send recorder's request (dashboard.record_now_request): the normal bot name, signed in as recorder@, so it is the same path real meetings take. canary=true in the metadata keeps it out of everything."""
        return {
            "meeting_url": meet_url,
            "bot_name": self.s.bot_name,
            "deduplication_key": f"canary:{meet_url}",
            "metadata": {"canary": "true", "title": TITLE},  # Attendee accepts only string metadata values
            "recording_settings": {"format": "mp4", "view": "speaker_view"},
            "google_meet_settings": {"use_login": True, "login_mode": "always"},
            "automatic_leave_settings": {"only_participant_in_meeting_timeout_seconds": WAIT_S + 300, "waiting_room_timeout_seconds": WAIT_S, "silence_timeout_seconds": 1800, "silence_activate_after_seconds": 1800},
        }

    def _watch(self, bot_id: str, started: datetime) -> dict[str, Any]:
        """Polls the bot every POLL_S for up to WAIT_S. Pass: it reached joined_recording (or Attendee recorded the recording-permission event). Fail: fatal_error, ended without recording, or still not recording at the deadline."""
        waited = 0.0
        last: dict[str, Any] = {}
        poll_error = ""
        while True:
            try:
                last = self.attendee.get_bot(bot_id) or {}
                poll_error = ""
            except Exception as e:  # noqa: BLE001
                poll_error = f"{type(e).__name__}: {e}"[:300]
                log.warning("recorder canary: could not read bot %s: %s", bot_id, poll_error)
            state = last.get("state") or ""
            events = last.get("events") or []
            if state in PASS_STATES or any(e.get("type") == RECORDING_EVENT for e in events):
                return {"result": "pass", "state": state, "sub_state": "", "error": "", "seconds": self._seconds_to_recording(events, started)}
            if state in DONE_STATES:
                return {"result": "fail", "state": state, "sub_state": _last_event(events), "error": _fatal_reason(events) or f"the bot ended ({state}) without recording"}
            if waited >= WAIT_S:
                return {"result": "fail", "state": state or "unknown", "sub_state": _last_event(events), "error": poll_error or f"not recording after {WAIT_S // 60} minutes"}
            self.sleep(POLL_S)
            waited += POLL_S

    def _seconds_to_recording(self, events: list[dict[str, Any]], started: datetime) -> float:
        for kind in (RECORDING_EVENT, "joined_meeting"):
            for e in events:
                if e.get("type") == kind:
                    try:
                        return max(0.0, (_dt(e.get("created_at")) - started).total_seconds())
                    except ValueError:
                        break
        return max(0.0, (self.clock() - started).total_seconds())

    def _save_screenshot(self, bot_id: str, started: datetime, others_at_start: int = 0) -> str:
        """Copies the newest debug screenshot Attendee wrote since the check started to canary/<bot>.png, before delete_data removes Attendee's own copy. Attendee's file names do not name the bot, so the match is by time; it is skipped when any other bot was in a call at the start or at the failure, since its screenshot could be the one picked. '' when skipped, when there is none, or when storage fails."""
        if self.blobs is None or not getattr(self.blobs, "configured", False):
            return ""
        try:
            others = others_at_start or self.busy_bots()
        except Exception:  # noqa: BLE001
            others = 1  # cannot tell: do not risk showing another meeting's screen
        if others:
            log.info("recorder canary: not keeping a screenshot, another bot was in a call during the check")
            return ""
        try:
            shots = [b for b in self.blobs.list_recent(SCREENSHOT_PREFIX, started - timedelta(minutes=1)) if b["name"].endswith(".png")]
            if not shots:
                return ""
            newest = max(shots, key=lambda b: b["created"])
            dst = f"canary/{bot_id}.png"
            data = self.blobs.read(newest["name"])
            if not data:
                return ""
            self.blobs.put_bytes(dst, data, "image/png")
            return dst
        except Exception as e:  # noqa: BLE001
            log.warning("recorder canary: could not keep the debug screenshot: %s", e)
            return ""

    def _try(self, what: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            log.warning("recorder canary cleanup: could not %s: %s", what, e)
            return None

    def _ok(self, what: str, fn: Callable[[], Any]) -> bool:
        """Runs one cleanup step; True when it worked or the thing is already gone (HTTP 404/410)."""
        try:
            fn()
            return True
        except Exception as e:  # noqa: BLE001
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (404, 410):
                return True
            log.warning("recorder canary cleanup: could not %s: %s", what, e)
            return False

    def _cleanup(self, bot_id: str, event_id: str) -> bool:
        """Whatever happened: the bot leaves, its data is deleted once it has ended, and the calendar event goes. Each step is tried on its own and failures are logged. True when the bot's data and the event are both gone."""
        done = True
        if bot_id:
            state = ((self._try("read the bot", lambda: self.attendee.get_bot(bot_id))) or {}).get("state", "")
            if state not in DONE_STATES:
                self._try("make the bot leave", lambda: self.attendee.leave(bot_id))
                waited = 0.0
                while waited < END_WAIT_S:
                    self.sleep(POLL_S)
                    waited += POLL_S
                    state = ((self._try("read the bot", lambda: self.attendee.get_bot(bot_id))) or {}).get("state", state)
                    if state in DONE_STATES:
                        break
                if state not in DONE_STATES:
                    log.warning("recorder canary cleanup: bot %s still %s after %ss; deleting its data anyway", bot_id, state, END_WAIT_S)
            done = self._ok("delete the bot's data", lambda: self.attendee.delete_data(bot_id)) and done
        if event_id:
            done = self._ok("delete the calendar event", lambda: self.google().delete_event(event_id)) and done
        return done

    def _email(self, run: dict[str, Any]) -> None:
        to = list(getattr(self.s, "admin_emails", ()) or ())
        if not to:
            return
        try:
            body = failure_email(run, self.store.last_pass(), self.attendee_commit, getattr(self.s, "admin_url", "") + "/meeting-recorder", self.clock())
            self.google().send_email(self.s.email_from, to, EMAIL_SUBJECT, body, plain=True)
        except Exception:  # noqa: BLE001
            log.exception("recorder canary: the failure email could not be sent")

    def recover(self) -> None:
        """At start-up: a run a restart cut short becomes 'cleaning' while its bot and event are cleaned up, and 'interrupted' only once that worked; a failed cleanup is tried again at the next start. An interrupted run counts toward the slot's tries (due())."""
        for r in self.store.unfinished():
            self.store.update(r["id"], result="cleaning", error="the glue restarted during the check; cleaning up")
            if self._cleanup(r.get("bot_id") or "", r.get("event_id") or ""):
                self.store.update(r["id"], result="interrupted", finished_at=self.clock().isoformat(), error="the glue restarted during the check")
            else:
                log.warning("recorder canary: cleanup of interrupted run %s failed; trying again at the next start", r["id"])

    def manual_refusal(self) -> str:
        """Why Run check now cannot start a check now; '' when it can."""
        if self._busy.locked() or any(r["result"] == "running" for r in self.store.recent(3)):
            return "A check is already running. This page shows the result when it ends."
        last = self.store.last_manual()
        if last and self.clock() - _dt(last["started_at"]) < MANUAL_EVERY:
            return f"A check was started by hand at {_when(last['started_at'], self.clock())}; one manual check per {int(MANUAL_EVERY.total_seconds() // 60)} minutes."
        return ""

    def tick(self) -> dict[str, Any] | None:
        """Starts the scheduled check when one is due (see due()); returns its run, or None."""
        now = self.clock()
        if due(now, self.at, self.store.scheduled_since(slot(now, self.at))):
            return self.run("schedule")
        return None

    def loop(self) -> None:
        self.sleep(STARTUP_DELAY_S)
        try:
            self.recover()
        except Exception:  # noqa: BLE001
            log.exception("recorder canary: recovering an interrupted run failed")
        while True:
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("recorder canary: the scheduler failed")
            self.sleep(TICK_S)


def _last_event(events: list[dict[str, Any]]) -> str:
    if not events:
        return ""
    e = events[-1]
    return (e.get("type") or "") + (f": {e['sub_type']}" if e.get("sub_type") else "")


def _fatal_reason(events: list[dict[str, Any]]) -> str:
    """The sub_type of the last fatal_error or could_not_join_meeting event, such as ui_element_not_found or waiting_room_timeout_exceeded."""
    for e in reversed(events):
        if e.get("type") in ("fatal_error", "could_not_join_meeting"):
            return e.get("sub_type") or e.get("type")
    return ""

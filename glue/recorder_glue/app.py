"""HTTP surface: Attendee webhooks in, operator endpoints for reruns and job lists. Work runs on a single background thread with persistent state, so Attendee always gets a fast 200."""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import signature
from .attendee import AttendeeClient
from .calendar_sync import Rule, reconcile
from .config import Settings
from .google_clients import GoogleClients
from .jobs import JobStore
from .pipeline import RecordingPipeline
from . import status as status_mod

class _JsonFormatter(logging.Formatter):
    """One JSON object per line so Loki's json parser can filter on level and logger."""

    def format(self, record: logging.LogRecord) -> str:
        line = {"ts": self.formatTime(record), "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line)


_handler = logging.StreamHandler()
_handler.setFormatter(_JsonFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_handler])
log = logging.getLogger("recorder_glue")


class Worker:
    def __init__(self, settings: Settings):
        self.s = settings
        self.jobs = JobStore(settings.db_path)
        self.attendee = AttendeeClient(settings.attendee_base_url, settings.attendee_api_key)
        self.rule = Rule(settings.recorder_email, settings.no_rec_tag)
        self._google: GoogleClients | None = None
        self._q: queue.Queue[tuple[str, str]] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="glue-worker", daemon=True)
        self._last_sync: datetime | None = None
        self._leave_timers: dict[str, threading.Timer] = {}
        self._timer_lock = threading.Lock()

    @property
    def google(self) -> GoogleClients:
        if self._google is None:
            self._google = GoogleClients(self.s.google_client_id, self.s.google_client_secret, self.s.google_refresh_token, self.s.google_youtube_refresh_token)
        return self._google

    def start(self) -> None:
        for bot_id in self.jobs.pending():
            self._q.put(("recording", bot_id))
        self._q.put(("sync", ""))
        self._thread.start()

    def on_participant_event(self, bot_id: str, event_type: str) -> str:
        """Join cancels a pending leave; leave with nobody left starts the grace timer. Attendee's own alone-timer stays as the fallback if the glue restarts."""
        with self._timer_lock:
            t = self._leave_timers.pop(bot_id, None)
            if t:
                t.cancel()
            if event_type != "leave":
                return "join noted"
            if self.attendee.humans_present(bot_id, self.s.bot_name) > 0:
                return "others still present"
            timer = threading.Timer(self.s.alone_grace_seconds, self._leave_if_still_alone, args=(bot_id,))
            timer.daemon = True
            self._leave_timers[bot_id] = timer
            timer.start()
            return f"leave scheduled in {self.s.alone_grace_seconds}s"

    def _leave_if_still_alone(self, bot_id: str) -> None:
        with self._timer_lock:
            self._leave_timers.pop(bot_id, None)
        try:
            if self.attendee.humans_present(bot_id, self.s.bot_name) > 0:
                log.info("bot %s: someone came back, staying", bot_id)
                return
            state = (self.attendee.get_bot(bot_id) or {}).get("state", "")
            if not state.startswith("joined"):
                return
            log.info("bot %s: alone for %ss, leaving", bot_id, self.s.alone_grace_seconds)
            self.attendee.leave(bot_id)
        except Exception:
            log.exception("bot %s: leave check failed", bot_id)

    def enqueue(self, kind: str, ref: str = "") -> None:
        if kind == "recording":
            self.jobs.upsert(ref)
        self._q.put((kind, ref))

    def _loop(self) -> None:
        while True:
            kind, ref = self._q.get()
            try:
                if kind == "sync":
                    self.sync()
                elif kind == "recording":
                    RecordingPipeline(self.s, self.attendee, self.google, self.jobs).run(ref)
            except Exception:
                log.exception("job %s %s failed", kind, ref)
            finally:
                self._q.task_done()

    def sync(self) -> dict[str, int]:
        if not self.s.attendee_calendar_id:
            log.warning("ATTENDEE_CALENDAR_ID not set, skipping sync")
            return {}
        since = (self._last_sync - timedelta(minutes=10)) if self._last_sync else None
        events = list(self.attendee.calendar_events(self.s.attendee_calendar_id, since))
        counts = reconcile(self.attendee, self.rule, events, bot_name=self.s.bot_name, transcription_model=self.s.transcription_model, initial_wait_seconds=self.s.initial_wait_seconds)
        self._last_sync = datetime.now(timezone.utc)
        log.info("calendar sync: %s", json.dumps(counts))
        return counts


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    app.state.settings = settings
    app.state.worker = Worker(settings)
    app.state.worker.start()
    yield


app = FastAPI(title="recorder-glue", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/attendee/webhook")
async def attendee_webhook(request: Request) -> dict[str, Any]:
    payload = await request.json()
    secret = request.app.state.settings.attendee_webhook_secret
    if secret and not signature.verify(secret, payload, request.headers.get("X-Webhook-Signature")):
        raise HTTPException(status_code=400, detail="bad signature")
    worker: Worker = request.app.state.worker
    if worker.jobs.seen_before(payload.get("idempotency_key", "")):
        return {"status": "duplicate"}
    trigger = payload.get("trigger")
    data = payload.get("data") or {}
    if trigger == "calendar.events_update":
        worker.enqueue("sync")
        return {"status": "sync queued"}
    if trigger == "bot.state_change" and data.get("event_type") == "post_processing_completed":
        worker.enqueue("recording", payload["bot_id"])
        return {"status": "recording queued", "bot_id": payload["bot_id"]}
    if trigger == "participant_events.join_leave" and payload.get("bot_id"):
        return {"status": worker.on_participant_event(payload["bot_id"], data.get("event_type", ""))}
    if trigger == "bot.state_change" and data.get("new_state") == "fatal_error":
        log.error("bot %s fatal_error: %s", payload.get("bot_id"), json.dumps(data))
    return {"status": "ignored"}


@app.post("/reprocess/{bot_id}")
def reprocess(bot_id: str, request: Request) -> dict[str, str]:
    worker: Worker = request.app.state.worker
    worker.jobs.upsert(bot_id)
    worker.jobs.reset_for_retry(bot_id)
    worker.enqueue("recording", bot_id)
    return {"status": "queued", "bot_id": bot_id}


@app.post("/sync")
def sync_now(request: Request) -> dict[str, str]:
    request.app.state.worker.enqueue("sync")
    return {"status": "queued"}


@app.get("/status")
def status(request: Request):
    """Live pre-meeting check. HTML for a browser, JSON for everything else."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    now = datetime.now(timezone.utc)

    def models() -> list[str]:
        r = httpx.get(f"{s.litellm_base_url}/models", headers={"Authorization": f"Bearer {s.litellm_api_key}"}, timeout=15)
        r.raise_for_status()
        return [m.get("id", "") for m in r.json().get("data", [])]

    def recording_now() -> dict[str, Any]:
        bots = worker.attendee.active_bots()
        live = [f"{(b.get('metadata') or {}).get('title', b.get('id'))}: {b.get('state')}" for b in bots]
        return status_mod.ok(f"{len(live)} bot(s) active", rows=live)

    deps: dict[str, status_mod.CheckFn] = {
        "attendee_api": lambda: status_mod.ok(worker.attendee.ping()),
        "attendee_containers": lambda: status_mod.check_containers(status_mod.docker_containers(s.docker_socket)),
        "calendar": lambda: status_mod.check_calendar(worker.attendee.calendar(s.attendee_calendar_id)),
        "upcoming": lambda: status_mod.check_upcoming(list(worker.attendee.calendar_events(s.attendee_calendar_id)), s.recorder_email, now),
        "google": lambda: status_mod.ok(worker.google.probe(s.drive_root_folder_id, s.doc_template_id)),
        "ai_models": lambda: status_mod.check_models(models(), s.transcription_model, s.notes_model),
        "disk": lambda: status_mod.check_disk(s.work_dir if os.path.exists(s.work_dir) else "/"),
        "recent_jobs": lambda: status_mod.check_recent_jobs(worker.jobs.recent(5)),
        "recording_now": recording_now,
    }
    summary = status_mod.summarize(status_mod.run_checks(deps), now)
    if "text/html" in request.headers.get("accept", ""):
        return HTMLResponse(status_mod.render_html(summary))
    return summary


@app.get("/jobs")
def jobs(request: Request) -> list[dict[str, Any]]:
    rows = request.app.state.worker.jobs.recent()
    for r in rows:
        r["state"].pop("transcript_lines", None)
        r["state"].pop("notes_md", None)
    return rows

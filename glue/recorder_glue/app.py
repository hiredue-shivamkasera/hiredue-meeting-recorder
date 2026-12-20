"""HTTP surface: Attendee webhooks in, operator endpoints for reruns and job lists. Work runs on a single background thread with persistent state, so Attendee always gets a fast 200."""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from urllib.parse import quote, urlsplit
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import signature
from .attendee import AttendeeClient
from .calendar_sync import Rule, reconcile
from .calendar_watch import WATCH_INTERVAL_SECONDS, CalendarWatch
from .config import Settings
from .gmail_invites import GmailInviteWatcher, events_already_in_a_call, switched_off_codes
from .google_clients import GoogleClients
from .jobs import JobStore
from . import pipeline as pipeline_mod
from .pipeline import RecordingPipeline
from . import status as status_mod
from . import access, dashboard
from .access import RecordingAccess
from .blob import RecordingBlobs, download_filename
from .folders import FolderError, FolderStore
from .calendar_sync import build_bot_request  # noqa: F401  (re-exported for tests)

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
        self.rule = Rule(settings.recorder_email, settings.no_rec_tag, settings.email_domain)
        self._google: GoogleClients | None = None
        self._q: queue.Queue[tuple[str, str]] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="glue-worker", daemon=True)
        # Calendar syncs get their own thread: on the recording queue a webhook-triggered sync once waited two minutes behind a YouTube upload while a meeting was starting.
        self._sync_wanted = threading.Event()
        self._sync_thread = threading.Thread(target=self._sync_loop, name="glue-sync", daemon=True)
        self._watch_thread = threading.Thread(target=self._watch_loop, name="glue-watch", daemon=True)
        # Held by calendar sync, the Gmail watcher and Record now from reading Attendee's live bots until their own bot exists, so two threads cannot both find a call empty and each send a recorder.
        self.bot_lock = threading.Lock()
        self.calendar_watch = CalendarWatch(lambda since: self.google.calendar_changes(since))
        self.gmail_invites = GmailInviteWatcher(google=lambda: self.google, attendee=self.attendee, jobs=self.jobs, email_domain=settings.email_domain, bot_name=settings.bot_name, transcription_model=settings.transcription_model, switched_off=self._switched_off_codes, bot_lock=self.bot_lock) if settings.gmail_invite_watch else None
        # On-demand actions run off the recording thread, and YouTube has a thread of its own: a 3 GB upload plus up to 20 minutes waiting for processing must hold back neither the next meeting's notes nor someone's "Create Google Doc".
        self._action_qs: dict[str, queue.Queue[tuple[str, str]]] = {"youtube": queue.Queue(), "doc": queue.Queue()}
        self._action_threads = [threading.Thread(target=self._action_loop, args=(q,), name=f"glue-actions-{lane}", daemon=True) for lane, q in self._action_qs.items()]
        self._last_sync: datetime | None = None
        self._leave_timers: dict[str, threading.Timer] = {}
        self._left_events: set[str] = set()  # events whose bot the glue sent home; lost on restart, by then the job row covers it
        self._timer_lock = threading.Lock()

    @property
    def google(self) -> GoogleClients:
        if self._google is None:
            self._google = GoogleClients(self.s.google_client_id, self.s.google_client_secret, self.s.google_refresh_token, self.s.google_youtube_refresh_token)
        return self._google

    def start(self) -> None:
        for bot_id in self.jobs.pending():
            self._q.put(("recording", bot_id))
        for bot_id, action in self.jobs.pending_actions():
            self._action_queue(action).put((bot_id, action))
        self._sync_wanted.set()
        self._thread.start()
        self._sync_thread.start()
        self._watch_thread.start()
        for t in self._action_threads:
            t.start()

    def _action_queue(self, action: str) -> queue.Queue[tuple[str, str]]:
        """youtube has its own lane; doc and drive_share share the other."""
        return self._action_qs["youtube" if action == "youtube" else "doc"]

    def pipeline(self) -> RecordingPipeline:
        return RecordingPipeline(self.s, self.attendee, self.google, self.jobs)

    def request_action(self, bot_id: str, action: str, by: str) -> dict[str, Any]:
        """Queues an on-demand action unless it is already queued, running or done; returns its state entry. Raises ValueError when the recording is not ready for it."""
        entry, queued = pipeline_mod.request_action(self.jobs, bot_id, action, by)
        if queued:
            log.info("action %s on %s requested by %s", action, bot_id, by)
            self._action_queue(action).put((bot_id, action))
        return entry

    def _action_loop(self, q: queue.Queue[tuple[str, str]]) -> None:
        while True:
            bot_id, action = q.get()
            try:
                self.pipeline().run_action(bot_id, action)
            except Exception:
                log.exception("action %s on %s failed", action, bot_id)
            finally:
                q.task_done()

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
            eid = ((self.attendee.get_bot(bot_id) or {}).get("metadata") or {}).get("event_id")
            if eid:
                with self._timer_lock:
                    self._left_events.add(eid)
        except Exception:
            log.exception("bot %s: leave check failed", bot_id)

    def enqueue(self, kind: str, ref: str = "") -> None:
        if kind == "sync":
            self._sync_wanted.set()  # requests that pile up while a sync runs collapse into one more
            return
        if kind == "recording":
            self.jobs.upsert(ref)
        self._q.put((kind, ref))

    def _loop(self) -> None:
        while True:
            kind, ref = self._q.get()
            try:
                if kind == "recording":
                    self.pipeline().run(ref)
            except Exception:
                log.exception("job %s %s failed", kind, ref)
            finally:
                self._q.task_done()

    def _sync_loop(self) -> None:
        while True:
            self._sync_wanted.wait()
            self._sync_wanted.clear()
            try:
                self.sync()
            except Exception:
                log.exception("calendar sync failed")

    def _watch_loop(self) -> None:
        """Once a minute: if recorder@'s calendar changed, have Attendee resync now (its webhook then wakes the sync thread), and read Meet invite emails when that watcher is on."""
        while True:
            time.sleep(WATCH_INTERVAL_SECONDS)
            try:
                if self.s.attendee_calendar_id and self.calendar_watch.check(datetime.now(timezone.utc), lambda: self.attendee.request_calendar_sync(self.s.attendee_calendar_id)):
                    log.info("calendar changed, Attendee resync requested")
            except Exception:
                log.exception("calendar watch failed")
            if self.gmail_invites:
                try:
                    self.gmail_invites.poll()
                except Exception:
                    log.exception("gmail invite watch failed")

    def _switched_off_codes(self, now: datetime) -> set[str]:
        return switched_off_codes(list(self.attendee.calendar_events(self.s.attendee_calendar_id)), self.jobs.overrides(), self.s.no_rec_tag, now)

    def sync(self) -> dict[str, int]:
        if not self.s.attendee_calendar_id:
            log.warning("ATTENDEE_CALENDAR_ID not set, skipping sync")
            return {}
        since = (self._last_sync - timedelta(minutes=10)) if self._last_sync else None
        events = list(self.attendee.calendar_events(self.s.attendee_calendar_id, since))
        with self._timer_lock:
            left = set(self._left_events)
        finished_event_ids = self.jobs.recorded_event_ids() | left
        overrides = self.jobs.overrides()
        with self.bot_lock:
            bots = self.attendee.active_bots()
            live_event_ids = ({(b.get("metadata") or {}).get("event_id") for b in bots} - {None, ""}) | events_already_in_a_call(events, bots, datetime.now(timezone.utc))
            counts = reconcile(self.attendee, self.rule, events, bot_name=self.s.bot_name, transcription_model=self.s.transcription_model, initial_wait_seconds=self.s.initial_wait_seconds, overrides=overrides, live_event_ids=live_event_ids, finished_event_ids=finished_event_ids)
        self._last_sync = datetime.now(timezone.utc)
        log.info("calendar sync: %s", json.dumps(counts))
        return counts


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    app.state.settings = settings
    app.state.worker = Worker(settings)
    app.state.folders = FolderStore(settings.db_path)
    app.state.worker.start()
    yield


app = FastAPI(title="recorder-glue", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="assets")  # /static belongs to Attendee behind the same hostname


def _static_version() -> str:
    """Short hash of the compiled stylesheet, appended to its URL so browsers fetch a new file after every deploy instead of reusing a cached one."""
    import hashlib

    try:
        with open(os.path.join(os.path.dirname(__file__), "static", "app.css"), "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:10]
    except OSError:
        return "0"


STATIC_VERSION = _static_version()


STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}


def cross_site(method: str, origin: str | None, fetch_site: str | None, own_origin: str) -> bool:
    """True when a state-changing request came from another site. Browsers send Origin on cross-site POSTs and Sec-Fetch-Site on all modern requests; a request with neither (curl, Attendee, tests) did not come from a browser page and is let through."""
    if method not in STATE_CHANGING:
        return False
    if origin:
        return origin.rstrip("/") != own_origin
    if fetch_site:
        return fetch_site not in ("same-origin", "none")
    return False


@app.middleware("http")
async def refuse_cross_site_writes(request: Request, call_next):
    """Cloudflare Access's cookie rides along on a form another site submits, so without this any page a HireDue person opens could queue uploads or add viewers as them. The Attendee webhook is server-to-server and signed, so it is exempt."""
    if request.url.path != "/attendee/webhook":
        own = urlsplit(request.app.state.settings.public_base_url)
        if cross_site(request.method, request.headers.get("origin"), request.headers.get("sec-fetch-site"), f"{own.scheme}://{own.netloc}"):
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def asset_cache_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/assets/"):
        # Versioned URLs can be cached for a year; anything else must revalidate every time.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.query_params.get("v") else "no-cache"
    elif "text/html" in response.headers.get("content-type", ""):
        response.headers["Cache-Control"] = "no-store"
    return response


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
    _founder(request)
    worker: Worker = request.app.state.worker
    worker.jobs.upsert(bot_id)
    worker.jobs.reset_for_retry(bot_id)
    worker.enqueue("recording", bot_id)
    return {"status": "queued", "bot_id": bot_id}


@app.post("/sync")
def sync_now(request: Request) -> dict[str, str]:
    _user(request)
    request.app.state.worker.enqueue("sync")
    return {"status": "queued"}


templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))


def _user(request: Request) -> str:
    s: Settings = request.app.state.settings
    return access.user_email(request, s.access_aud, s.access_team_domain)


def _founder(request: Request) -> str:
    user = _user(request)
    if user not in request.app.state.settings.admin_emails:
        raise HTTPException(status_code=403, detail="founders only")
    return user


def _health(request: Request) -> dict[str, Any]:
    """Every dependency, checked live. Used by /status and for the pill on the dashboard."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    now = datetime.now(timezone.utc)

    def models() -> list[str]:
        r = httpx.get(f"{s.litellm_base_url}/models", headers={"Authorization": f"Bearer {s.litellm_api_key}"}, timeout=15)
        r.raise_for_status()
        return [m.get("id", "") for m in r.json().get("data", [])]

    def recording_now() -> dict[str, Any]:
        live = [f"{(b.get('metadata') or {}).get('title', b.get('id'))}: {(b.get('state') or '').replace('_', ' ')}" for b in worker.attendee.active_bots() if b.get("state") in dashboard.IN_CALL_STATES]
        return status_mod.ok(f"{len(live)} bot(s) in a call", rows=live)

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
    return status_mod.summarize(status_mod.run_checks(deps), now)


def _render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
    s: Settings = request.app.state.settings
    return templates.TemplateResponse(request, name, {"base": s.public_base_url, "static_base": s.public_base_url + "/assets", "static_v": STATIC_VERSION, "flash": request.query_params.get("ok", ""), "flash_bad": False, **ctx} | ({"flash": request.query_params.get("err", ""), "flash_bad": True} if request.query_params.get("err") else {}))


@app.get("/status")
def status(request: Request):
    """Live pre-meeting check. HTML for a browser, JSON for everything else."""
    summary = _health(request)
    if "text/html" in request.headers.get("accept", ""):
        return _render(request, "status.html", page="status", user=_user(request), health=summary, critical=status_mod.CRITICAL, labels=status_mod.LABELS, clock=datetime.now(timezone.utc).astimezone(dashboard.IST).strftime("%H:%M IST"))
    return summary


@app.get("/meetings")
def meetings(request: Request):
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    now = datetime.now(timezone.utc)
    qp = request.query_params
    filters = {"q": qp.get("q", ""), "status": qp.get("status", "all") if qp.get("status", "all") in dashboard.STATUS_FILTERS else "all", "days": qp.get("days", "all") if qp.get("days", "all") in dashboard.RANGE_FILTERS else "all", "person": qp.get("person", "")}
    events = list(worker.attendee.calendar_events(s.attendee_calendar_id))
    upcoming = dashboard.upcoming_meetings(events, user, s.admin_emails, s.recorder_email, worker.jobs.overrides(), now, days=90, email_domain=s.email_domain)
    recorded = dashboard.recorded_meetings(worker.jobs.recent(2000), user, s.admin_emails, s.email_domain, worker.jobs.all_viewers())
    rows = dashboard.filter_meetings(dashboard.all_meetings(recorded, upcoming), now=now, **filters)
    people = sorted({n.strip() for r in recorded + upcoming for n in (r.get("attended") or r.get("people") or "").split(",") if n.strip() and n.strip() != "—"})
    return _render(request, "meetings.html", page="meetings", user=user, health=_health(request), rows=rows, filters=filters, people=people, total=len(recorded) + len(upcoming), statuses=dashboard.STATUS_FILTERS, ranges=list(dashboard.RANGE_FILTERS), clock=now.astimezone(dashboard.IST).strftime("%H:%M IST"))


@app.get("/")
def home(request: Request):
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    now = datetime.now(timezone.utc)
    events = list(worker.attendee.calendar_events(s.attendee_calendar_id))
    health = _health(request)
    jobs = worker.jobs.recent(500)
    upcoming = dashboard.upcoming_meetings(events, user, s.admin_emails, s.recorder_email, worker.jobs.overrides(), now, email_domain=s.email_domain)
    return _render(
        request, "dashboard.html", page="dashboard", user=user, health=health,
        now_list=dashboard.happening_now(worker.attendee.active_bots()),
        upcoming=upcoming,
        next_up=next((m for m in upcoming if m["start_sort"] > now.astimezone(dashboard.IST).isoformat()), None),  # always the next scheduled one; a call in progress shows on the board's NOW row
        last=dashboard.last_recording(jobs, user, s.admin_emails, now, s.email_domain, worker.jobs.all_viewers()),
        today=now.astimezone(dashboard.IST).strftime("%Y-%m-%d"),
        clock=now.astimezone(dashboard.IST).strftime("%H:%M IST"),
    )


def _back(request: Request, ok: str = "", err: str = "") -> RedirectResponse:
    s: Settings = request.app.state.settings
    from urllib.parse import urlencode

    q = urlencode({"ok": ok} if ok else {"err": err})
    return RedirectResponse(f"{s.public_base_url}/?{q}", status_code=303)


@app.post("/record-now")
async def record_now(request: Request):
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    form = await request.form()
    try:
        req, seed = dashboard.record_now_request(str(form.get("meeting_url", "")), user, s.bot_name, s.transcription_model)

        def create() -> dict[str, Any]:
            with worker.bot_lock:
                return worker.attendee.create_bot(req)

        bot = await run_in_threadpool(create)  # the lock can be held for a whole calendar sync; waiting on it must not stall the event loop
        worker.jobs.seed(bot["id"], **seed)
        log.info("ad-hoc bot %s for %s requested by %s", bot["id"], req["meeting_url"], user)
        return _back(request, ok=f"Recorder sent to {req['meeting_url']}. It joins within a minute; admit it if it knocks.")
    except Exception as e:  # noqa: BLE001
        return _back(request, err=f"Could not send the recorder: {e}")


@app.post("/schedule")
async def schedule(request: Request):
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    form = {k: str(v) for k, v in (await request.form()).items()}
    try:
        spec = dashboard.schedule_request(form, user, s.recorder_email)
        record = spec.pop("record")
        ev = worker.google.create_event(**spec)
        if not record:
            worker.jobs.set_override(ev["id"], False, set_by=user)
        worker.enqueue("sync")
        return _back(request, ok=f"Invite sent for '{spec['summary']}' to {', '.join(spec['attendees'])}. {'It will be recorded.' if record else 'It will not be recorded.'}")
    except Exception as e:  # noqa: BLE001
        return _back(request, err=f"Could not create the meeting: {e}")


@app.post("/recordings/{bot_id}/email")
async def email_notes(bot_id: str, request: Request):
    """Sends the notes as plain text to the people on the invite plus whoever pressed the button; records who got it."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    _viewable(request, user, bot_id)
    form = await request.form()
    st = worker.jobs.state(bot_id)
    manager = _access(request).can_manage(user, bot_id)
    if not st.get("notes_md"):
        return _back(request, err="That recording has no notes yet.")
    people = (st.get("event") or {}).get("people", [])
    extra = [a.strip().lower() for a in str(form.get("to", "")).replace(";", ",").split(",") if "@" in a]
    invited = {p["email"] for p in people}
    outside = [a for a in extra if a not in invited and not a.endswith("@" + s.email_domain)]
    if outside and not manager:
        # People added on the Access panel may watch and pass the notes around HireDue; sending them outside is for founders and the people on the invite.
        return _back(request, err=f"Only people on the invite can email the notes outside HireDue ({', '.join(outside)}).")
    to = []
    for e in [user, *(p["email"] for p in people), *extra]:
        if e and e not in to:
            to.append(e)
    meta = st.get("meta") or {}
    title = meta.get("title", "Meeting")
    # The Doc is the source of truth: people edit it after the meeting. Fall back to the stored notes only if the Doc cannot be read.
    sections: dict[str, list[str]] | str = st["notes_md"]
    doc_id = (st.get("doc") or {}).get("id")
    if doc_id:
        try:
            sections = worker.google.doc_sections(doc_id)
        except Exception as e:  # noqa: BLE001
            log.warning("could not read Doc %s for the email, using stored notes: %s", doc_id, e)
    html_body, text_body = pipeline_mod.notes_email(title, meta.get("date", ""), people, sections, meeting_url=meta.get("meeting_url", ""))
    logo = os.path.join(os.path.dirname(__file__), "assets", "hiredue-logo.png")
    try:
        worker.google.send_rich_email(s.email_from, "HireDue Meeting Recorder", to, f"Meeting Notes - {title}", html_body, text_body, {"hiredue-logo": logo})
    except Exception as e:  # noqa: BLE001
        return _back(request, err=f"Could not send: {e}")
    worker.jobs.save_state(bot_id, emailed_text={"to": to, "at": datetime.now(timezone.utc).isoformat(), "by": user})
    return _back(request, ok=f"Notes emailed to {', '.join(to)}.")


@app.post("/recordings/{bot_id}/retry")
def retry_recording(bot_id: str, request: Request):
    """The Retry control on a failed arrivals row: rerun the pipeline from the step that failed."""
    worker: Worker = request.app.state.worker
    user = _user(request)
    _viewable(request, user, bot_id)
    worker.jobs.upsert(bot_id)
    worker.jobs.reset_for_retry(bot_id)
    worker.enqueue("recording", bot_id)
    log.info("retry of %s requested by %s", bot_id, user)
    return _back(request, ok="Retrying from the failed step. Reload in a minute.")


# Recording pages and their data. Caddy sends /api/* to Attendee, so the glue's JSON lives under /data/. Every route answers 404 when the person may not open the recording, whether or not it exists.


def _access(request: Request) -> RecordingAccess:
    s: Settings = request.app.state.settings
    return RecordingAccess(request.app.state.worker.jobs, s.admin_emails, s.email_domain)


def _folders(request: Request) -> FolderStore:
    return request.app.state.folders


def _blobs(request: Request) -> RecordingBlobs:
    s: Settings = request.app.state.settings
    return RecordingBlobs(s.azure_storage_account_name, s.azure_storage_account_key, s.azure_recording_container)


def _viewable(request: Request, user: str, bot_id: str) -> dict[str, Any]:
    if not _access(request).can_view(user, bot_id):
        raise HTTPException(status_code=404, detail="no such recording")
    return request.app.state.worker.jobs.get(bot_id)


def _manageable(request: Request, user: str, bot_id: str) -> dict[str, Any]:
    job = _viewable(request, user, bot_id)
    if not _access(request).can_manage(user, bot_id):
        raise HTTPException(status_code=403, detail="only founders and people on the invite can do this")
    return job


def _visible(request: Request, user: str) -> list[dict[str, Any]]:
    """recorded_meetings rows for every recording the person can open."""
    s: Settings = request.app.state.settings
    jobs = request.app.state.worker.jobs
    return dashboard.recorded_meetings(jobs.recent(5000), user, s.admin_emails, s.email_domain, jobs.all_viewers())


async def _payload(request: Request) -> dict[str, Any]:
    """JSON body from fetch() or form fields from a plain HTML form; the UI may use either."""
    if "application/json" in request.headers.get("content-type", ""):
        try:
            body = await request.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}
    return {k: str(v) for k, v in (await request.form()).items()}


def blob_name(request: Request, bot_id: str) -> str | None:
    """The MP4's blob name, from job state, or asked of Attendee once and cached for recordings processed before v2. None when Attendee has no file."""
    worker: Worker = request.app.state.worker
    st = worker.jobs.state(bot_id)
    if "blob_name" not in st:
        try:
            rec = worker.attendee.recording(bot_id)
        except Exception as e:  # noqa: BLE001
            log.warning("bot %s: could not ask Attendee for the recording: %s", bot_id, e)
            return None  # not cached: Attendee being down is not the same as the file being gone
        known, name = pipeline_mod.recording_blob(rec, request.app.state.settings.azure_recording_container)
        if not known:
            log.warning("bot %s: Attendee's recording URL is outside container %s", bot_id, request.app.state.settings.azure_recording_container)
            return None
        st = worker.jobs.save_state(bot_id, blob_name=name)
    return st["blob_name"]


def _signed_redirect(url: str) -> RedirectResponse:
    # The SAS link expires; a cached redirect would send the browser to a dead link later.
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@app.get("/r/{bot_id}/stream")
def stream_recording(bot_id: str, request: Request):
    _viewable(request, _user(request), bot_id)
    name = blob_name(request, bot_id)
    if not name:
        raise HTTPException(status_code=404, detail="this recording has no video file")
    return _signed_redirect(_blobs(request).playback_url(name))


@app.get("/r/{bot_id}/download")
def download_recording(bot_id: str, request: Request):
    job = _viewable(request, _user(request), bot_id)
    name = blob_name(request, bot_id)
    if not name:
        raise HTTPException(status_code=404, detail="this recording has no video file")
    meta = job["state"].get("meta") or {}
    return _signed_redirect(_blobs(request).download_url(name, download_filename(meta.get("date", ""), meta.get("title", ""))))


@app.post("/r/{bot_id}/actions/{action}")
def start_action(bot_id: str, action: str, request: Request):
    """Queues youtube, doc or drive_share. JSON for fetch(); a browser form post is sent back to the watch page with a message."""
    s: Settings = request.app.state.settings
    user = _user(request)
    _manageable(request, user, bot_id)
    if action not in pipeline_mod.ACTIONS:
        raise HTTPException(status_code=404, detail=f"no action {action}")
    html = "text/html" in request.headers.get("accept", "")
    try:
        entry = request.app.state.worker.request_action(bot_id, action, user)
    except ValueError as e:
        if html:
            return RedirectResponse(f"{s.public_base_url}/r/{bot_id}?err={quote(str(e))}", status_code=303)
        raise HTTPException(status_code=409, detail=str(e)) from e
    if html:
        return RedirectResponse(f"{s.public_base_url}/r/{bot_id}?ok={quote('Started. This page updates when it finishes.')}", status_code=303)
    return {"action": action, **entry}


@app.get("/data/recordings/{bot_id}")
def recording_data(bot_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    job = _viewable(request, user, bot_id)
    acc = _access(request)
    series_id = job["state"].get("series_id")
    series = [r for r in _visible(request, user) if series_id and r["series_id"] == series_id and r["bot_id"] != bot_id]
    return dashboard.recording_detail(job, can_manage=acc.can_manage(user, bot_id), viewers=acc.panel(bot_id), folder=_folders(request).folder_of(bot_id), series=series)


@app.post("/data/recordings/{bot_id}/access")
async def add_viewer(bot_id: str, request: Request):
    user = _user(request)
    _manageable(request, user, bot_id)
    body = await _payload(request)
    try:
        _access(request).add(bot_id, str(body.get("email", "")), by=user)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"viewers": _access(request).panel(bot_id)}


@app.delete("/data/recordings/{bot_id}/access")
async def remove_viewer(bot_id: str, request: Request):
    user = _user(request)
    _manageable(request, user, bot_id)
    email = request.query_params.get("email") or str((await _payload(request)).get("email", ""))
    try:
        _access(request).remove(bot_id, email)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"viewers": _access(request).panel(bot_id)}


@app.post("/data/recordings/{bot_id}/folder")
async def file_recording(bot_id: str, request: Request):
    """Body {"folder_id": n} files the recording there; {"folder_id": null} or an empty value takes it out of every folder."""
    _viewable(request, _user(request), bot_id)
    raw = (await _payload(request)).get("folder_id")
    try:
        _folders(request).assign(bot_id, int(raw) if raw not in (None, "") else None)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="no such folder") from e
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="folder_id must be a number or null") from e
    return {"folder": _folders(request).folder_of(bot_id)}


def _folder_call(fn, *args):
    """Runs a FolderStore call and turns its refusals into HTTP answers: KeyError is 404, FolderError is 400 with the reason."""
    try:
        return fn(*args)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="no such folder") from e
    except FolderError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _int_or_none(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="folder ids are numbers") from e


@app.get("/data/folders")
def list_folders(request: Request) -> dict[str, Any]:
    user = _user(request)
    return {"tree": _folders(request).tree({r["bot_id"] for r in _visible(request, user)})}


@app.post("/data/folders")
async def create_folder(request: Request):
    user = _user(request)
    body = await _payload(request)
    return JSONResponse(_folder_call(_folders(request).create, str(body.get("name", "")), _int_or_none(body.get("parent_id")), user), status_code=201)


@app.patch("/data/folders/{folder_id}")
async def update_folder(folder_id: int, request: Request):
    """Body may carry name (rename) and/or parent_id (move; null means top level)."""
    _user(request)
    body = await _payload(request)
    fs = _folders(request)
    if "name" in body:
        _folder_call(fs.rename, folder_id, str(body["name"]))
    if "parent_id" in body:
        _folder_call(fs.move, folder_id, _int_or_none(body["parent_id"]))
    return _folder_call(fs.get, folder_id)


@app.delete("/data/folders/{folder_id}")
def delete_folder(folder_id: int, request: Request):
    _user(request)
    _folder_call(_folders(request).delete, folder_id)
    return {"deleted": folder_id}


@app.get("/data/folders/{folder_id}/recordings")
def folder_recordings(folder_id: int, request: Request) -> list[dict[str, Any]]:
    rows = _visible(request, _user(request))
    inside = set(_folder_call(_folders(request).recordings_in, folder_id, {r["bot_id"] for r in rows}))
    return [r for r in rows if r["bot_id"] in inside]


@app.post("/events/{event_key}/record")
async def toggle_record(event_key: str, request: Request):
    worker: Worker = request.app.state.worker
    user = _user(request)
    form = await request.form()
    record = str(form.get("record", "yes")).lower() in ("yes", "on", "true", "1")
    worker.jobs.set_override(event_key, record, set_by=user)
    worker.enqueue("sync")
    return _back(request, ok="Recording switched " + ("on" if record else "off") + " for that meeting.")


@app.get("/jobs")
def jobs(request: Request) -> list[dict[str, Any]]:
    """Every job with its full state, Drive links included: founders only."""
    _founder(request)
    rows = request.app.state.worker.jobs.recent()
    for r in rows:
        r["state"].pop("transcript_lines", None)
        r["state"].pop("notes_md", None)
    return rows

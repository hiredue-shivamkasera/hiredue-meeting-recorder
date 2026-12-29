"""HTTP surface: Attendee webhooks in, operator endpoints for reruns and job lists. Work runs on a single background thread with persistent state, so Attendee always gets a fast 200."""
from __future__ import annotations

import json
import logging
import math
import os
import queue
import re
import threading
import time
from urllib.parse import quote, urlsplit
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import bedrock, signature
from .attendee import AttendeeClient
from .calendar_sync import Rule, reconcile
from .calendar_sync import active_bots as calendar_active_bots
from .calendar_watch import WATCH_INTERVAL_SECONDS, CalendarWatch
from .config import Settings
from .gmail_invites import GmailInviteWatcher, events_already_in_a_call, switched_off_codes
from .google_clients import GoogleClients
from .jobs import JobStore
from . import pipeline as pipeline_mod
from .pipeline import RecordingPipeline
from . import status as status_mod
from . import access, dashboard, signin, views, youtube_check
from . import glossary as glossary_mod
from . import notes as notes_mod
from . import library as library_mod  # app.library is the /recordings page handler
from .access import RecordingAccess
from .blob import RecordingBlobs, UploadIncomplete, download_filename
from .folders import COLORS as FOLDER_COLORS, FolderError, FolderStore
from .groups import GroupDirectory
from .imagecache import ImageCache
from .thumbs import Thumbnailer, serve_type
from . import uploads as uploads_mod
from . import usage as usage_mod
from .uploads import UploadProcessor, UploadStore, is_upload
from .usage import UsageSampler
from . import canary as canary_mod
from .canary import CanaryRunner, CanaryStore
from . import deletion as deletion_mod
from .deletion import Purger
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
logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs every Attendee and Google API call at INFO, which buries the glue's own lines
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
        self._action_qs: dict[str, queue.Queue[tuple[str, str]]] = {"youtube": queue.Queue(), "doc": queue.Queue(), "notes": queue.Queue()}
        self._action_threads = [threading.Thread(target=self._action_loop, args=(q,), name=f"glue-actions-{lane}", daemon=True) for lane, q in self._action_qs.items()]
        self._last_sync: datetime | None = None
        self._full_sync = False
        self.events_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._leave_timers: dict[str, threading.Timer] = {}
        self._left_events: set[str] = set()  # events whose bot the glue sent home; lost on restart, by then the job row covers it
        self._timer_lock = threading.Lock()
        self.blobs = RecordingBlobs(settings.recording_bucket, settings.aws_region)
        self.thumbs = Thumbnailer(jobs=self.jobs, blobs=self.blobs, attendee=self.attendee, bot_name=settings.bot_name, bucket=settings.recording_bucket, work_dir=settings.work_dir, busy=self.bot_in_a_call)
        # Uploaded recordings (uploads.py): their own record table and their own lane, paused like thumbnails while a bot is in a call.
        self.upload_store = UploadStore(settings.db_path)
        self.uploads = UploadProcessor(jobs=self.jobs, blobs=self.blobs, settings=settings, pipeline=self.pipeline, busy=self.bot_in_a_call, store=self.upload_store, on_done=self.thumbs.wake)
        # CPU, memory and disk for the Health page, sampled in the background (usage.py). /data is the glue's volume; outside Docker (tests, a laptop) the work directory's filesystem stands in.
        self.usage = UsageSampler(data_path=os.path.dirname(settings.db_path) or "/", blobs=self.blobs)
        # v8: the daily Meet check (canary.py) and the purge of recordings deleted 30 days ago (deletion.py).
        self.canary_store = CanaryStore(settings.db_path)
        self.canary = CanaryRunner(store=self.canary_store, attendee=self.attendee, google=lambda: self.google, blobs=self.blobs, settings=settings, attendee_commit=settings.attendee_commit)
        self.purger = Purger(jobs=self.jobs, folders=lambda: FolderStore(settings.db_path), blobs=self.blobs, attendee=self.attendee, work_dir=settings.work_dir)

    def bot_in_a_call(self) -> bool:
        """True while any bot is joining, waiting, recording or leaving a call: background work that eats CPU (thumbnails) waits for it to end."""
        return any(b.get("state") in dashboard.IN_CALL_STATES for b in self.attendee.active_bots())

    @property
    def google(self) -> GoogleClients:
        if self._google is None:
            self._google = GoogleClients(self.s.google_client_id, self.s.google_client_secret, self.s.google_refresh_token, self.s.google_youtube_refresh_token)
        return self._google

    def start(self) -> None:
        try:
            log.info("blurbs backfilled for %d recordings", self.jobs.backfill_blurbs(notes_mod.blurb))
        except Exception:
            log.exception("blurb backfill failed; list rows show no summary for older recordings until it runs")
        for bot_id in self.jobs.pending():
            if is_upload(bot_id):
                self.uploads.enqueue(bot_id)
            else:
                self._q.put(("recording", bot_id))
        for bot_id, action in self.jobs.pending_actions():
            self._action_queue(action).put((bot_id, action))
        self._sync_wanted.set()
        self._thread.start()
        self._sync_thread.start()
        self._watch_thread.start()
        for t in self._action_threads:
            t.start()
        # Its own thread so startup is not held up by a minute of Attendee calls for recordings made before v2.
        threading.Thread(target=self._backfill_times, name="glue-backfill", daemon=True).start()
        threading.Thread(target=self.thumbs.loop, name="glue-thumbs", daemon=True).start()
        threading.Thread(target=self._youtube_check_loop, name="glue-youtube-check", daemon=True).start()
        threading.Thread(target=self.uploads.loop, name="glue-uploads", daemon=True).start()
        threading.Thread(target=self.usage.loop, name="glue-usage", daemon=True).start()
        threading.Thread(target=self.purger.loop, name="glue-purge", daemon=True).start()
        if self.s.canary_enabled:
            threading.Thread(target=self.canary.loop, name="glue-canary", daemon=True).start()
        else:
            log.warning("recorder canary switched off (CANARY_ENABLED=false)")

    def _youtube_check_loop(self) -> None:
        """At start-up and then daily: flag recordings whose YouTube copy YouTube removed (youtube_check.py)."""
        while True:
            try:
                log.info("youtube check: %s", json.dumps(youtube_check.check_youtube(self.jobs, lambda ids: self.google.videos_status(ids))))
            except Exception:
                log.exception("youtube check failed")
            time.sleep(youtube_check.CHECK_EVERY_S)

    def _backfill_times(self) -> None:
        try:
            pipeline_mod.backfill_all_times(self.jobs, self.pipeline())
        except Exception:
            log.exception("time backfill stopped")

    def _action_queue(self, action: str) -> queue.Queue[tuple[str, str]]:
        """youtube has its own lane, and so does notes (Regenerate notes is a minute of model time and must not wait behind a Drive upload of a 3 GB MP4); doc and drive_share share the third."""
        return self._action_qs[action if action in ("youtube", "notes") else "doc"]

    def pipeline(self) -> RecordingPipeline:
        p = RecordingPipeline(self.s, self.attendee, self.google, self.jobs)
        p.blobs = self.blobs  # lets the run check the MP4's size when it first stores the blob name
        p.is_canary = self.canary_store.is_canary
        return p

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
        if kind in ("sync", "sync_full"):
            if kind == "sync_full":
                self._full_sync = True  # the next sync asks Attendee for every event, not only those changed since the last one
            self._sync_wanted.set()  # requests that pile up while a sync runs collapse into one more
            return
        if kind == "recording":
            if self.canary_store.is_canary(ref):
                log.info("bot %s is a daily-check bot; not queued as a recording", ref)
                return
            self.jobs.upsert(ref)
            if is_upload(ref):
                self.uploads.enqueue(ref)  # Retry and reprocess of an upload: its own lane, never the Attendee pipeline
                return
        if kind == "video_shift" and is_upload(ref):
            return  # an upload's transcript is timed from the file; there is nothing to ask Attendee
        self._q.put((kind, ref))

    def _loop(self) -> None:
        while True:
            kind, ref = self._q.get()
            try:
                if kind == "recording":
                    self.pipeline().run(ref)
                    self.thumbs.wake()
                elif kind == "video_shift":
                    self.pipeline().backfill_video_shift(ref)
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

    def _since(self) -> datetime | None:
        """updated_after for the next calendar fetch: None (every event) on the first sync after start, after a Vocabulary save (sync_full: every scheduled bot may need remaking) and while any meeting waits for a recorder whose create failed (needs_bot), else ten minutes before the last sync."""
        full = self._full_sync or not self._last_sync or bool(self.jobs.needs_bot())
        self._full_sync = False  # cleared before the fetch, so a save during this sync asks for one more full sync
        return None if full else self._last_sync - timedelta(minutes=10)

    def _live_event_ids(self, events: list[dict[str, Any]]) -> set[str]:
        bots = self.attendee.active_bots()
        return ({(b.get("metadata") or {}).get("event_id") for b in bots} - {None, ""}) | events_already_in_a_call(events, bots, datetime.now(timezone.utc))

    def sync(self) -> dict[str, int]:
        if not self.s.attendee_calendar_id:
            log.warning("ATTENDEE_CALENDAR_ID not set, skipping sync")
            return {}
        since = self._since()
        epoch = events_epoch(self)
        events = list(self.attendee.calendar_events(self.s.attendee_calendar_id, since))
        with self._timer_lock:
            left = set(self._left_events)
        finished_event_ids = self.jobs.recorded_event_ids() | left
        overrides = self.jobs.overrides()
        with self.bot_lock:
            live_event_ids = self._live_event_ids(events)
        report: dict[str, Any] = {}
        # bot_lock is taken per bot inside reconcile (guard), so Record now and the Gmail watcher wait for one create, not a whole pass of remakes. A meeting that has already started is checked again under the lock before a bot is sent in.
        counts = reconcile(self.attendee, self.rule, events, bot_name=self.s.bot_name, transcription_model=self.s.transcription_model, initial_wait_seconds=self.s.initial_wait_seconds, overrides=overrides, live_event_ids=live_event_ids, finished_event_ids=finished_event_ids, transcription_prompt=glossary_mod.transcription_prompt(glossary_mod.load(self.jobs)), guard=lambda: self.bot_lock, still_free=lambda ev: ev["id"] not in self._live_event_ids([ev]), report=report)
        self._settle_needs_bot(events, report, overrides, finished_event_ids | live_event_ids, full=since is None)
        self._last_sync = datetime.now(timezone.utc)
        log.info("calendar sync: %s", json.dumps(counts))
        self.refresh_events(events, full=since is None, epoch=epoch)
        return counts

    def _settle_needs_bot(self, events: list[dict[str, Any]], report: dict[str, Any], overrides: dict[str, bool], done_ids: set[str], *, full: bool) -> None:
        """Records meetings this sync left without the bot they want (needs_bot, shown on Health) and clears those that got one, no longer want one (over, switched off, no-rec, deleted) or already have one. A meeting missing from a full fetch no longer exists."""
        for eid, (title, reason) in (report.get("failed") or {}).items():
            self.jobs.mark_needs_bot(eid, title, reason)
        pending = set(self.jobs.needs_bot()) - set(report.get("failed") or {})
        if not pending:
            return
        by_id = {e.get("id"): e for e in events}
        now = datetime.now(timezone.utc)
        settled = set()
        for eid in pending:
            ev = by_id.get(eid)
            if ev is None:
                if full:
                    settled.add(eid)
                continue
            if eid in (report.get("created_ids") or set()) or eid in done_ids or calendar_active_bots(ev) or not self.rule.wants_bot(ev, now, overrides):
                settled.add(eid)
        self.jobs.clear_needs_bot(settled)

    def refresh_events(self, fetched: list[dict[str, Any]], *, full: bool, epoch: int) -> None:
        """Refills the events cache from what sync() just fetched, so the next Meetings or Calendar view does not wait on Attendee. A full fetch replaces the cache; an incremental one (events changed since the last sync) is merged into it by id; with nothing to merge into, the full list is asked for once. Nothing is stored if the cache was invalidated after the fetch began (store_events)."""
        try:
            if full:
                store_events(self, epoch, fetched)
                return
            cached = self.events_cache
            if cached is None:
                epoch = events_epoch(self)
                store_events(self, epoch, list(self.attendee.calendar_events(self.s.attendee_calendar_id)))
                return
            merged = {e.get("id"): e for e in cached[1]}
            merged.update({e.get("id"): e for e in fetched})
            store_events(self, epoch, sorted(merged.values(), key=lambda e: e.get("start_time") or ""))
        except Exception:
            log.exception("could not refresh the calendar events cache")


# The calendar events cache lives on the worker as (monotonic time, events). events_epoch counts invalidations, so a fetch that began before one (a sync, or a page's cache miss) cannot write back a list that predates the change.
_EVENTS_LOCK = threading.Lock()


def events_epoch(worker: Any) -> int:
    return getattr(worker, "events_epoch", 0)


def store_events(worker: Any, epoch: int, events: list[dict[str, Any]]) -> bool:
    """Caches events unless the cache was invalidated since epoch was read; True when stored."""
    with _EVENTS_LOCK:
        if events_epoch(worker) != epoch:
            return False
        worker.events_cache = (time.monotonic(), events)
        return True


def _invalidate_events(worker: Any) -> None:
    """Drops the cached calendar events, for anything that just changed the calendar or a bot."""
    with _EVENTS_LOCK:
        worker.events_epoch = events_epoch(worker) + 1
        worker.events_cache = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    app.state.settings = settings
    app.state.worker = Worker(settings)
    app.state.folders = FolderStore(settings.db_path)
    app.state.verifier = None
    app.state.groups = GroupDirectory.from_key_file(settings.google_groups_sa_key_file)
    if not settings.session_secret or not settings.admin_cognito_client_id:
        log.error("sign-in is switched off until SESSION_SECRET and ADMIN_COGNITO_CLIENT_ID are both set; every page will refuse")
    app.state.worker.start()
    threading.Thread(target=health_loop, args=(settings, app.state.worker), name="glue-health", daemon=True).start()
    yield


app = FastAPI(title="recorder-glue", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="assets")  # /static belongs to Attendee behind the same hostname


def _static_version() -> str:
    """Short hash of the compiled stylesheet and the page script, appended to their URLs so browsers fetch new files after every deploy instead of reusing cached ones."""
    import hashlib

    h = hashlib.sha1()
    for name in ("app.css", "app.js", "boot.js", "auth.js"):
        try:
            with open(os.path.join(os.path.dirname(__file__), "static", name), "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(b"missing " + name.encode())
    return h.hexdigest()[:10]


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
async def require_session(request: Request, call_next):
    """Deny by default: every route needs a signed-in session except PUBLIC_PATHS and PUBLIC_PREFIXES. A page opened on its own (not in the admin panel's frame) goes to the same page inside admin.hiredue.com, the one place people sign in."""
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
        return await call_next(request)
    s: Settings = request.app.state.settings
    is_page = request.method in ("GET", "HEAD") and PAGE_PATH.fullmatch(path) is not None
    here = path + (f"?{request.url.query}" if request.url.query else "")
    if is_page and request.headers.get("sec-fetch-dest") == "document":
        return RedirectResponse(admin_page_url(s, here), status_code=302)
    person = signin.read_session(s.session_secret, request.cookies.get(signin.COOKIE))
    if person is None and (m := UPLOAD_PATH.fullmatch(path)):
        person = signin.read_upload_token(s.session_secret, m.group(1), request.headers.get("x-upload-token"))
    if person is not None:
        request.state.person = person
        return await call_next(request)
    mode = request.headers.get("sec-fetch-mode")
    if mode == "navigate" or (mode is None and is_page and "text/html" in request.headers.get("accept", "")):
        # A form post has no page of its own to come back to; the page it was sent from does.
        back = here if request.method in ("GET", "HEAD") else _same_site_path(request.headers.get("referer"), s.public_base_url)
        response: Response = RedirectResponse(f"{s.public_base_url}/auth/embed?next={quote(back, safe='')}", status_code=302 if request.method in ("GET", "HEAD") else 303)
    else:
        response = JSONResponse({"detail": "Not signed in. Open the meeting recorder from admin.hiredue.com."}, status_code=401)
    # The sign-in page skips the token exchange while this cookie looks recent; a session that failed here must not be skipped again, or the two would bounce forever.
    response.delete_cookie(signin.COMPANION, path="/", secure=True, samesite="lax")
    return response


# Reached without a session: the sign-in handshake itself, the files it and every page load, Attendee's signed webhook (it sends no cookie) and the liveness check. Prefetch rules name URL patterns only.
PUBLIC_PATHS = frozenset({"/health", "/attendee/webhook", "/speculation-rules.json"})
PUBLIC_PREFIXES = ("/auth/", "/assets/")
# The calls an upload makes after it started, which may come hours later, when the session is over: its own token (signin.upload_token) stands in for one.
UPLOAD_PATH = re.compile(r"/data/uploads/([0-9a-f]+)/(?:parts|complete|cancel)")
# The HTML pages a person opens: these, and only these, are sent to admin.hiredue.com when opened outside the frame. Downloads, video, images and /data/ are left alone.
PAGE_PATH = __import__("re").compile(r"/(?:meetings|calendar|directories(?:/[^/]+)?|status|vocabulary|recordings|r/[^/]+)?")


def admin_page_url(s: Settings, path: str) -> str:
    """Where a person sees this site's path: inside the admin panel's Meeting recorder section."""
    return f"{s.admin_url}/meeting-recorder{path}"


def _same_site_path(url: str | None, own_base: str) -> str:
    """The path and query of a URL on this site, or /meetings for anything else."""
    if url:
        parts, own = urlsplit(url), urlsplit(own_base)
        if parts.netloc == own.netloc:
            return signin.safe_next(parts.path + (f"?{parts.query}" if parts.query else ""))
    return "/meetings"


@app.middleware("http")
async def refuse_cross_site_writes(request: Request, call_next):
    """The session cookie rides along on a form another hiredue.com site submits (SameSite=Lax treats every hiredue.com host as the same site), so without this a page there could queue uploads or add viewers as the person. The Attendee webhook is server-to-server and signed, and sign-out is harmless and is sent by admin.hiredue.com, so both are exempt."""
    if request.url.path not in ("/attendee/webhook", "/auth/logout"):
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
        # no-cache, not no-store: every normal load still asks the server, but Back and Forward can restore the page from the browser's back/forward cache instantly (no-store keeps pages out of it). private keeps Cloudflare and any proxy from storing a person's page.
        # The watch page is no-store on purpose: it holds the transcript and notes, so Back after a Cloudflare sign-out or a revoked share must not show it from the browser's cache.
        # The sign-in page is the same for everyone with the same next, so the admin panel's frame can reuse it for ten minutes.
        response.headers["Cache-Control"] = "no-store" if WATCH_PAGE.fullmatch(request.url.path) else "public, max-age=600" if request.url.path == "/auth/embed" else "private, no-cache"
        response.headers["Content-Security-Policy"] = csp_for(request.app.state.settings)
        response.headers["Speculation-Rules"] = f'"{request.app.state.settings.public_base_url}{SPECULATION_PATH}?v={SPECULATION_VERSION}"'
    return response


@app.middleware("http")
async def server_timing(request: Request, call_next):
    """Server-Timing on every response: 'app' is the whole time in the glue, plus whatever parts the handler timed with timed() (listing, calendar, render). Browsers show it in the network panel, so slowness can be split into server and network from anywhere."""
    t0 = time.perf_counter()
    response = await call_next(request)
    parts = [f"{name};dur={ms:.1f}" for name, ms in request.scope.get("state", {}).get("timings", [])]
    response.headers["Server-Timing"] = ", ".join([*parts, f"app;dur={(time.perf_counter() - t0) * 1000:.1f}"])
    return response


# Outermost, so it compresses what every other middleware has finished: HTML, JSON, CSS and JS. Over the India to East US link a 150 KB Meetings page is about 9 KB gzipped, which also saves TCP round trips at the start of a connection. Starlette already skips JPEG, video and responses that are partial or already encoded; tiny bodies (redirects) stay as they are.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)


SPECULATION_PATH = "/speculation-rules.json"
WATCH_PAGE = __import__("re").compile(r"/r/[^/]+")


def speculation_rules(prefix: str) -> dict[str, Any]:
    """The prefetch rules every page points at (Speculation-Rules header): when the pointer rests on a link to another page of this site for about 200 ms, Chrome fetches that page so the click shows it at once. prefix is the site's path under its host ('' at the root). Left out: anything that is not a page (data, assets, every prefix Caddy sends to Attendee, the old /glue alias), the video redirects (/r/*/download and /r/*/stream mint signed Blob links), Health (/status runs live checks against Attendee, Google and the AI host on every load), /jobs and /health, Cloudflare's /cdn-cgi, the sign-in pages (/auth/*), links opening a tab or a download, and same-page #links."""
    skip = ["/r/*/download", "/r/*/stream", "/data/*", "/api/*", "/admin/*", "/accounts/*", "/bot_sso/*", "/external_webhooks/*", "/projects/*", "/schema/*", "/version/*", "/health", "/health/*", "/static/*", "/glue/*", "/assets/*", "/status", "/status/*", "/jobs", "/cdn-cgi/*", "/auth/*"]
    where = [{"href_matches": prefix + "/*"}, *({"not": {"href_matches": prefix + p}} for p in skip), {"not": {"selector_matches": "[target=_blank], [download], [href^='#'], [data-no-prefetch]"}}]
    return {"prefetch": [{"source": "document", "where": {"and": where}, "eagerness": "moderate"}]}


def _speculation_body(prefix: str) -> bytes:
    return json.dumps(speculation_rules(prefix), separators=(",", ":")).encode()


SPECULATION_VERSION = __import__("hashlib").sha1(_speculation_body("")).hexdigest()[:10]  # moves when the rules change, so the year-long cache below never serves old rules


@app.get(SPECULATION_PATH)
def speculation_rules_file(request: Request) -> Response:
    """No sign-in check: the rules name URL patterns only, the same for everyone."""
    prefix = urlsplit(request.app.state.settings.public_base_url).path.rstrip("/")
    return Response(_speculation_body(prefix), media_type="application/speculationrules+json", headers={"Cache-Control": "public, max-age=31536000, immutable" if request.query_params.get("v") == SPECULATION_VERSION else "no-cache"})


@contextmanager
def timed(request: Request, name: str):
    """Adds one Server-Timing entry for the block it wraps."""
    t0 = time.perf_counter()
    try:
        yield
    finally:
        request.scope.setdefault("state", {}).setdefault("timings", []).append((name, (time.perf_counter() - t0) * 1000))


def csp_for(settings: Settings) -> str:
    """CSP plus the recordings bucket's own host: in media-src, because the video redirects there, and in connect-src, so the Upload video dialog can send parts straight to it. Only that one bucket, never *.amazonaws.com: a script that slipped in could otherwise post data to anybody's bucket."""
    host = RecordingBlobs(settings.recording_bucket, settings.aws_region).host
    csp = CSP.replace("frame-ancestors 'none'", " ".join(["frame-ancestors", *settings.embed_origins]) if settings.embed_origins else "frame-ancestors 'none'")
    return csp.replace("connect-src 'self'", f"connect-src 'self' {host}").replace("media-src 'self'", f"media-src 'self' {host}") if host else csp


# Pages run only our own scripts (assets/boot.js and assets/app.js); the notes come from a model, so an injected <script> or javascript: link must not execute even if escaping ever slips. style-src keeps 'unsafe-inline' for the style="" positions on calendar blocks and folder indents. The video redirects to the recordings bucket, which csp_for adds; thumbnails come from the glue itself. Text is set in system fonts, so nothing loads from a font host.
CSP = "; ".join((
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "media-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",  # csp_for swaps in EMBED_ORIGINS (the admin panel), the only sites allowed to frame these pages
))


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _verifier(request: Request) -> signin.TokenVerifier:
    """Built on first use from the settings, so a test can put its own (with a local key set) on app.state.verifier."""
    if getattr(request.app.state, "verifier", None) is None:
        s: Settings = request.app.state.settings
        request.app.state.verifier = signin.TokenVerifier(s.admin_cognito_region, s.admin_cognito_pool_id, s.admin_cognito_client_id, s.email_domain)
    return request.app.state.verifier


def _own_origin(s: Settings) -> str:
    own = urlsplit(s.public_base_url)
    return f"{own.scheme}://{own.netloc}"


@app.get("/auth/embed")
def auth_embed(request: Request):
    """The sign-in handshake the admin panel loads in its frame: asks the panel for its Google sign-in token, swaps it for a session (POST /auth/session) and moves on to next. Opened on its own, it sends the person to the same page inside admin.hiredue.com (auth.js)."""
    s: Settings = request.app.state.settings
    nxt = signin.safe_next(request.query_params.get("next"))
    return templates.TemplateResponse(request, "auth.html", {"static_base": s.public_base_url + "/assets", "static_v": STATIC_VERSION, "next": nxt, "admin_url": s.admin_url, "embed_origins": " ".join(s.embed_origins)})


@app.post("/auth/session")
async def auth_session(request: Request):
    """Swaps the admin panel's Cognito ID token for this site's session cookie. Only the sign-in page on this site may call it, so another site cannot plant its own session here."""
    s: Settings = request.app.state.settings
    if (request.headers.get("origin") or "").rstrip("/") != _own_origin(s):
        return JSONResponse({"reason": "Sign-in must come from the meeting recorder's own page."}, status_code=403)
    try:
        body = await request.json()
    except ValueError:
        body = None
    token = body.get("token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        return JSONResponse({"reason": "No sign-in token was sent."}, status_code=401)
    try:
        person = await run_in_threadpool(_verifier(request).verify, token)
        value = signin.session_value(s.session_secret, person)
    except signin.SignInRefused as e:
        return JSONResponse({"reason": e.reason}, status_code=e.status)
    log.info("signed in %s through the admin panel (%d groups)", person.email, len(person.groups))
    response = Response(status_code=204)
    # Lives as long as the session inside it: the admin token's expiry plus a few minutes, never more than SESSION_TTL_S.
    max_age = max(0, person.until - int(time.time()))
    response.set_cookie(signin.COOKIE, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax")
    response.set_cookie(signin.COMPANION, signin.companion_value(person), max_age=max_age, path="/", secure=True, httponly=False, samesite="lax")
    return response


@app.post("/auth/logout")
def auth_logout(request: Request) -> Response:
    """Called by admin.hiredue.com when someone signs out there; clears both cookies and needs no session. Only the recorder itself and the sites allowed to frame it may sign people out, so no other site can log someone out as a nuisance."""
    s: Settings = request.app.state.settings
    origin = (request.headers.get("origin") or "").rstrip("/")
    if origin != _own_origin(s) and origin not in s.embed_origins:
        return JSONResponse({"reason": "Sign-out must come from the meeting recorder or the admin panel."}, status_code=403)
    response = Response(status_code=204)
    response.delete_cookie(signin.COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    response.delete_cookie(signin.COMPANION, path="/", secure=True, samesite="lax")
    return response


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
        _invalidate_events(worker)
        worker.enqueue("sync")
        return {"status": "sync queued"}
    if is_upload(payload.get("bot_id")):
        return {"status": "ignored"}  # Attendee never issues up_ ids; a webhook naming one must not touch an uploaded recording
    if _is_canary(worker, payload):
        return {"status": "ignored: daily check bot"}  # the daily Meet check's bot never becomes a recording; its own loop watches it
    if trigger == "bot.state_change" and data.get("event_type") == "post_processing_completed":
        worker.enqueue("recording", payload["bot_id"])
        return {"status": "recording queued", "bot_id": payload["bot_id"]}
    if trigger == "participant_events.join_leave" and payload.get("bot_id"):
        return {"status": worker.on_participant_event(payload["bot_id"], data.get("event_type", ""))}
    if trigger == "bot.state_change" and data.get("new_state") == "fatal_error":
        log.error("bot %s fatal_error: %s", payload.get("bot_id"), json.dumps(data))
    return {"status": "ignored"}


def _is_canary(worker: Any, payload: dict[str, Any]) -> bool:
    """A webhook about a daily-check bot: canary=true in the bot's metadata (Attendee sends it as bot_metadata), or an id the check recorded."""
    if canary_mod.is_canary_bot({"metadata": payload.get("bot_metadata")}):
        return True
    store = getattr(worker, "canary_store", None)
    return bool(store is not None and store.is_canary(payload.get("bot_id")))


@app.post("/reprocess/{bot_id}")
def reprocess(bot_id: str, request: Request) -> dict[str, str]:
    _founder(request)
    worker: Worker = request.app.state.worker
    if worker.jobs.is_deleted(bot_id):
        raise HTTPException(status_code=409, detail="that recording is deleted; restore it first")
    worker.jobs.upsert(bot_id)
    worker.jobs.reset_for_retry(bot_id)
    worker.enqueue("recording", bot_id)
    return {"status": "queued", "bot_id": bot_id}


@app.post("/sync")
def sync_now(request: Request) -> dict[str, str]:
    _user(request)
    _invalidate_events(request.app.state.worker)
    request.app.state.worker.enqueue("sync")
    return {"status": "queued"}


templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))


def _person(request: Request) -> signin.Person:
    """The signed-in person require_session found; every route but the public ones has one."""
    person = getattr(request.state, "person", None)
    if person is None:
        raise HTTPException(status_code=401, detail="Not signed in. Open the meeting recorder from admin.hiredue.com.")
    return person


def _user(request: Request) -> str:
    return _person(request).email


def _groups(request: Request) -> frozenset[str]:
    """The person's Google groups at sign-in, for recordings shared with a group. No person means no groups, which can only ever grant less; who the person is still comes from _user."""
    person = getattr(request.state, "person", None)
    return person.groups if person is not None else frozenset()


def _founder(request: Request) -> str:
    user = _user(request)
    if user not in request.app.state.settings.admin_emails:
        raise HTTPException(status_code=403, detail="founders only")
    return user


def _staff(s: Settings, user: str) -> bool:
    """HireDue people and founders: the only ones who may send the recorder or create meetings on recorder@'s calendar."""
    return bool(user) and (user.endswith("@" + s.email_domain) or user in s.admin_emails)


def _health(request: Request) -> dict[str, Any]:
    """Every dependency, checked live, for /status."""
    return compute_health(request.app.state.settings, request.app.state.worker)


HEALTH_EVERY_S = 60


def health_loop(settings: Settings, worker: Any) -> None:
    """Runs the health checks every HEALTH_EVERY_S on its own thread and keeps the result on the worker, so the sidebar's health dot costs a page nothing (pages show no dot until the first run finishes)."""
    while True:
        try:
            worker.health_cache = compute_health(settings, worker)
        except Exception:
            log.exception("background health check failed")
        time.sleep(HEALTH_EVERY_S)


def _cached_health(request: Request) -> dict[str, Any] | None:
    return getattr(request.app.state.worker, "health_cache", None)


def compute_health(s: Settings, worker: Any) -> dict[str, Any]:
    now = datetime.now(timezone.utc)

    def recording_now() -> dict[str, Any]:
        live = [f"{(b.get('metadata') or {}).get('title', b.get('id'))}: {(b.get('state') or '').replace('_', ' ')}" for b in worker.attendee.active_bots() if b.get("state") in dashboard.IN_CALL_STATES and not canary_mod.is_canary_bot(b)]
        return status_mod.ok(f"{len(live)} bot(s) in a call", rows=live)

    deps: dict[str, status_mod.CheckFn] = {
        "attendee_api": lambda: status_mod.ok(worker.attendee.ping()),
        "attendee_containers": lambda: status_mod.check_containers(status_mod.docker_containers(s.docker_socket)),
        "calendar": lambda: status_mod.check_calendar(worker.attendee.calendar(s.attendee_calendar_id)),
        "upcoming": lambda: status_mod.check_upcoming(list(worker.attendee.calendar_events(s.attendee_calendar_id)), s.recorder_email, now, canary_ids=_canary_ids(worker), no_rec_tag=s.no_rec_tag),
        "google": lambda: status_mod.ok(worker.google.probe(s.drive_root_folder_id, s.doc_template_id)),
        "ai_models": lambda: status_mod.check_models(lambda model: bedrock.converse(bedrock.client(s.aws_region), model, [{"text": "ping"}], 1), s.transcription_model, s.notes_model),
        "disk": lambda: status_mod.check_disk(s.work_dir if os.path.exists(s.work_dir) else "/"),
        "recent_jobs": lambda: status_mod.check_recent_jobs(worker.jobs.recent(5)),
        "recording_now": recording_now,
        "gmail_invites": lambda: status_mod.check_gmail_watch(getattr(worker, "gmail_invites", None)),
        "needs_bot": lambda: status_mod.check_needs_bot(worker.jobs.needs_bot()),
        "disk_usage": lambda: usage_mod.disk_check(_usage_snapshot(worker)),
        "canary": lambda: canary_mod.check(getattr(worker, "canary_store", None), now, enabled=s.canary_enabled, at=s.canary_at),
        "stuck_post_processing": lambda: status_mod.check_stuck_post_processing(worker.attendee.active_bots(), now),
        "last_recording": lambda: status_mod.check_last_recording(worker.jobs.memo("listing_all", lambda: worker.jobs.listing(5000, include_deleted=True)), (getattr(worker, "events_cache", None) or (0, []))[1], now, canary_ids=_canary_ids(worker), no_rec_tag=s.no_rec_tag),
    }
    return status_mod.summarize(status_mod.run_checks(deps), now)


def _canary_ids(worker: Any) -> frozenset[str]:
    """Calendar event ids the daily check made (canary_runs), so every view can hide them; empty for a worker without the check (tests, previews)."""
    store = getattr(worker, "canary_store", None)
    return store.event_ids() if store is not None else frozenset()


def _usage_snapshot(worker: Any) -> dict[str, Any] | None:
    """The background sampler's last readings (usage.py); None for a worker without one (tests, previews)."""
    sampler = getattr(worker, "usage", None)
    return sampler.snapshot() if sampler is not None else None


def _render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
    s: Settings = request.app.state.settings
    with timed(request, "render"):
        return templates.TemplateResponse(request, name, {"base": s.public_base_url, "static_base": s.public_base_url + "/assets", "static_v": STATIC_VERSION, "flash": request.query_params.get("ok", ""), "flash_bad": False, "staff": _staff(s, str(ctx.get("user") or "")), "founder": str(ctx.get("user") or "") in s.admin_emails, "upload_accept": uploads_mod.ACCEPT, "embed_origins": " ".join(s.embed_origins), "admin_url": s.admin_url, **ctx} | ({"flash": request.query_params.get("err", ""), "flash_bad": True} if request.query_params.get("err") else {}))


@app.get("/status")
def status(request: Request):
    """Live pre-meeting check. HTML for a browser, JSON for everything else."""
    summary = _health(request)
    if "text/html" in request.headers.get("accept", ""):
        return _render(request, "status.html", page="status", user=_user(request), health=summary, critical=status_mod.CRITICAL, labels=status_mod.LABELS, clock=datetime.now(timezone.utc).astimezone(dashboard.IST).strftime("%H:%M IST"), usage=_usage_snapshot(request.app.state.worker), human_bytes=usage_mod.human_bytes)
    return summary


@app.get("/vocabulary")
def vocabulary(request: Request):
    """The Vocabulary page: HireDue's own words, which transcription and notes should spell right (glossary.py). HireDue people and founders read and edit it; someone given access to a single recording gets a 403, since the list names clients and colleagues."""
    s: Settings = request.app.state.settings
    user = _user(request)
    if not _staff(s, user):
        raise HTTPException(status_code=403, detail="The vocabulary is for HireDue people.")
    stored = request.app.state.worker.jobs.glossary()
    g = glossary_mod.parse(stored["text"])
    prompt = glossary_mod.transcription_prompt(g)
    in_prompt = len(glossary_mod.prompt_terms(g.terms))
    return _render(request, "vocabulary.html", page="vocabulary", user=user, health=_cached_health(request), stored=stored, g=g, prompt=prompt, in_prompt=in_prompt, prompt_limit=glossary_mod.PROMPT_CHARS, max_chars=glossary_mod.MAX_CHARS, can_edit=_staff(s, user))


@app.post("/vocabulary")
async def save_vocabulary(request: Request):
    """Saves the word list. A form post goes back to the page with a message; fetch() gets {"text", "terms", "fixes"} or 400/403 {detail}. Saving asks for a full calendar sync (every event, not only recently changed ones), which remakes every scheduled recorder with the new transcription prompt."""
    s: Settings = request.app.state.settings
    worker = request.app.state.worker
    user = _user(request)
    body = await _payload(request)
    form = _from_form(request)
    if not _staff(s, user):
        return _back(request, err="Only HireDue people can change the vocabulary.", path="/vocabulary") if form else JSONResponse({"detail": "Only HireDue people can change the vocabulary."}, status_code=403)
    try:
        raw = body.get("text", "")
        if not isinstance(raw, str):
            raise ValueError("text must be a string: the list, one entry per line.")
        text = glossary_mod.validate(raw)
    except ValueError as e:
        return _back(request, err=str(e), path="/vocabulary") if form else JSONResponse({"detail": str(e)}, status_code=400)
    worker.jobs.save_glossary(text, user)
    worker.enqueue("sync_full")
    g = glossary_mod.parse(text)
    log.info("vocabulary saved by %s: %d terms, %d fixes", user, len(g.terms), len(g.fixes))
    if form:
        return _back(request, ok=f"Saved {len(g.terms)} term{'' if len(g.terms) == 1 else 's'}. New recordings use them; for an older one, open it and press Regenerate notes.", path="/vocabulary")
    return {"text": text, "terms": list(g.terms), "fixes": [list(f) for f in g.fixes]}


VIEWS = ("grid", "list")


def _view_choice(request: Request) -> str:
    """'grid' or 'list' when the URL asks for one; '' lets the page use the person's last choice (kept in the browser) or the grid."""
    v = request.query_params.get("view", "")
    return v if v in VIEWS else ""


PAGE_SIZE = 24  # cards rendered with the page; the rest arrive as the person scrolls (/data/cards)


@app.get("/meetings")
def meetings(request: Request):
    """Two tabs: Recorded (a grid of thumbnails, or a list) and Upcoming (the next 90 days, a repeating meeting folded into one row). ?tab=upcoming, ?view=grid|list, ?q= searches the recorded ones."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    now = datetime.now(timezone.utc)
    qp = request.query_params
    tab = "upcoming" if qp.get("tab") == "upcoming" else "recorded"
    q = qp.get("q", "").strip()
    rows = _visible(request, user)
    with timed(request, "cards"):
        options = _folder_options(request, rows)
        memberships = _folders(request).memberships()
        colors = views.FolderColors(options, _folders(request).color_picks())
        cards, matching = _cards(request, rows, memberships, options, q=q, limit=_page_limit(request), colors=colors, founder=user in s.admin_emails)
    events = calendar_events_cached(request)
    with timed(request, "upcoming"):
        upcoming = dashboard.upcoming_meetings(events, user, s.admin_emails, s.recorder_email, worker.jobs.overrides(), now, days=90, email_domain=s.email_domain, canary_ids=_canary_ids(worker), no_rec_tag=s.no_rec_tag)
        tints = views.series_colors([(r["bot_id"], r["series_id"]) for r in rows], colors.by_bot(memberships)) if colors.color else {}
        for m in upcoming:
            m["color"] = tints.get(m["series_id"], "")
    return _render(
        request, "meetings.html", page="meetings", user=user, health=_cached_health(request), tab=tab, view=_view_choice(request), q=q,
        cards=cards, matching=matching, more=_more_url(request, "all", q, len(cards), matching), total=len(rows), upcoming=upcoming, groups=dashboard.group_series(upcoming), folders=options, clock=_clock(now),
    )


@app.get("/")
def home(request: Request):
    """The dashboard is gone: Meetings is the home page now, with Send recorder in its header and the record switches on its Upcoming tab."""
    _user(request)
    return RedirectResponse(f"{request.app.state.settings.public_base_url}/meetings", status_code=302)


def _back(request: Request, ok: str = "", err: str = "", path: str = "/meetings") -> RedirectResponse:
    """303 to a page on this site with the message in ?ok= or ?err=; a #fragment in path is kept after the query so a dialog can reopen."""
    s: Settings = request.app.state.settings
    from urllib.parse import urlencode

    path, _, fragment = path.partition("#")
    q = urlencode({"ok": ok} if ok else {"err": err})
    return RedirectResponse(f"{s.public_base_url}{path}{'&' if '?' in path else '?'}{q}" + (f"#{fragment}" if fragment else ""), status_code=303)


def _safe_path(value: Any, default: str) -> str:
    """A path on this site from a form's 'back' field. Anything else, such as https://evil or //evil, becomes default so the field cannot send people off the site."""
    v = str(value or "")
    return v if v.startswith("/") and not v.startswith("//") and "\\" not in v else default


def _from_form(request: Request) -> bool:
    """A browser form post without JavaScript. It wants a redirect with a message; fetch() calls get JSON."""
    return "text/html" in request.headers.get("accept", "") and "application/json" not in request.headers.get("content-type", "")


@app.post("/record-now")
async def record_now(request: Request):
    """Sends the recorder into a running Meet call (the Send recorder dialog). Accept: application/json gets 201 {bot_id, meeting_url, message} or 400/502 {detail}; a plain form post goes back to 'back' with a message."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    body = await _payload(request)
    wants_json = "application/json" in request.headers.get("accept", "")
    back = _safe_path(body.get("back"), "/meetings")
    if not _staff(s, user):
        return JSONResponse({"detail": "Only HireDue people can send the recorder."}, status_code=403) if wants_json else _back(request, err="Only HireDue people can send the recorder.", path=back)
    try:
        req, seed = dashboard.record_now_request(str(body.get("meeting_url", "")), user, s.bot_name, s.transcription_model, glossary_mod.transcription_prompt(glossary_mod.load(worker.jobs)))
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400) if wants_json else _back(request, err=f"Could not send the recorder: {e}", path=back)

    def create() -> dict[str, Any]:
        with worker.bot_lock:
            return worker.attendee.create_bot(req)

    try:
        bot = await run_in_threadpool(create)  # the lock can be held for a whole calendar sync; waiting on it must not stall the event loop
    except Exception as e:  # noqa: BLE001
        log.warning("ad-hoc bot for %s by %s failed: %s", req["meeting_url"], user, e)
        return JSONResponse({"detail": f"Attendee did not start the recorder: {e}"}, status_code=502) if wants_json else _back(request, err=f"Could not send the recorder: {e}", path=back)
    worker.jobs.seed(bot["id"], **seed)
    _invalidate_events(worker)
    log.info("ad-hoc bot %s for %s requested by %s", bot["id"], req["meeting_url"], user)
    message = f"Recorder sent to {req['meeting_url']}. It joins within a minute; admit it if Meet asks."
    if wants_json:
        return JSONResponse({"bot_id": bot["id"], "meeting_url": req["meeting_url"], "message": message}, status_code=201)
    return _back(request, ok=message, path=back)


@app.post("/schedule")
async def schedule(request: Request):
    """Creates a Google Calendar event with a Meet link on recorder@'s calendar and invites the guests (dashboard.schedule_request lists the fields). A request with Accept: application/json, such as the calendar's New meeting dialog, gets 201 {event_id, start, end, html_link, meet_link, record, attendees} or 400/403/502 {detail}; a plain form post is sent back to the page in 'back' (default /calendar) with a message. Only HireDue people and founders may create meetings."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    body = await _payload(request)
    wants_json = "application/json" in request.headers.get("accept", "")
    back = _safe_path(body.get("back"), "/calendar")
    if not _staff(s, user):
        return JSONResponse({"detail": "Only HireDue people can create meetings here."}, status_code=403) if wants_json else _back(request, err="Only HireDue people can create meetings here.", path=back)
    try:
        spec = dashboard.schedule_request(body, user, s.recorder_email, now=datetime.now(timezone.utc) if wants_json else None)
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400) if wants_json else _back(request, err=f"Could not create the meeting: {e}", path=back)
    record = spec.pop("record")
    try:
        ev = await run_in_threadpool(worker.google.create_event, **spec)
    except Exception as e:  # noqa: BLE001
        log.warning("schedule by %s failed: %s", user, e)
        return JSONResponse({"detail": f"Google Calendar did not create the meeting: {e}"}, status_code=502) if wants_json else _back(request, err=f"Could not create the meeting: {e}", path=back)
    if not record:
        worker.jobs.set_override(ev["id"], False, set_by=user)
    _invalidate_events(worker)
    worker.enqueue("sync")
    log.info("meeting %s scheduled by %s for %s", ev["id"], user, spec["start_iso"])
    if wants_json:
        return JSONResponse({"event_id": ev["id"], "start": spec["start_iso"], "end": spec["end_iso"], "html_link": ev.get("link", ""), "meet_link": ev.get("meet", ""), "record": record, "attendees": spec["attendees"]}, status_code=201)
    return _back(request, ok=f"Invite sent for '{spec['summary']}' to {', '.join(spec['attendees'])}. {'It will be recorded.' if record else 'It will not be recorded.'}", path=back)


@app.post("/recordings/{bot_id}/email")
async def email_notes(bot_id: str, request: Request):
    """Sends the notes as plain text to the people on the invite plus whoever pressed the button; records who got it."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    form = await request.form()
    back = _safe_path(form.get("back"), "/meetings")
    try:
        _not_deleted(_viewable(request, user, bot_id))
    except HTTPException as e:
        if e.status_code == 409 and _from_form(request):
            return _back(request, err=str(e.detail), path=back)
        raise
    st = worker.jobs.state(bot_id)
    manager = _access(request).can_manage(user, bot_id, _groups(request))
    if not st.get("notes_md"):
        return _back(request, err="That recording has no notes yet.", path=back)
    people = (st.get("event") or {}).get("people", [])
    extra = [a.strip().lower() for a in str(form.get("to", "")).replace(";", ",").split(",") if "@" in a]
    invited = {p["email"] for p in people}
    outside = [a for a in extra if a not in invited and not a.endswith("@" + s.email_domain)]
    if outside and not manager:
        # People added on the Access panel may watch and pass the notes around HireDue; sending them outside is for founders and the people on the invite.
        return _back(request, err=f"Only people on the invite can email the notes outside HireDue ({', '.join(outside)}).", path=back)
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
        return _back(request, err=f"Could not send: {e}", path=back)
    worker.jobs.save_state(bot_id, emailed_text={"to": to, "at": datetime.now(timezone.utc).isoformat(), "by": user})
    return _back(request, ok=f"Notes emailed to {', '.join(to)}.", path=back)


@app.post("/recordings/{bot_id}/retry")
async def retry_recording(bot_id: str, request: Request):
    """Retry on a failed recording (card menu, list row, watch page): rerun the pipeline from the step that failed. Founders and invitees only, like the other actions. fetch() gets {"status": "queued"}; a form post goes back with a message."""
    worker: Worker = request.app.state.worker
    user = _user(request)
    _manageable(request, user, bot_id)
    back = _safe_path((await request.form()).get("back"), "/meetings")
    worker.jobs.upsert(bot_id)
    worker.jobs.reset_for_retry(bot_id)
    worker.enqueue("recording", bot_id)
    log.info("retry of %s requested by %s", bot_id, user)
    if "application/json" in request.headers.get("accept", ""):
        return {"status": "queued", "bot_id": bot_id}
    return _back(request, ok="Retrying from the failed step. Reload in a minute.", path=back)


# Upload video (uploads.py): the browser sends the file straight to the recordings bucket with write-only links, one per 8 MB part, then asks for it to be processed like a recording.


def _upload_store(request: Request) -> UploadStore:
    worker = request.app.state.worker
    store = getattr(worker, "upload_store", None)
    if store is None:
        store = worker.upload_store = UploadStore(request.app.state.settings.db_path)
    return store


def _own_upload(request: Request, user: str, upload_id: str) -> dict[str, Any]:
    """The upload record, for the person who started it (or a founder); 404 for anyone else, whether or not it exists."""
    up = _upload_store(request).get(upload_id)
    if not up or (up["created_by"] != user and user not in request.app.state.settings.admin_emails):
        raise HTTPException(status_code=404, detail="no such upload")
    return up


def _staff_only(request: Request, user: str) -> None:
    if not _staff(request.app.state.settings, user):
        raise HTTPException(status_code=403, detail="Only HireDue people can upload recordings.")


@app.post("/data/uploads")
async def start_upload(request: Request):
    """Body {filename, size, content_type, title?, start? (YYYY-MM-DDTHH:MM, India time), people?, folder_ids?}. 201 {id, block_bytes, token}: the page cuts the file into block_bytes parts and asks /data/uploads/<id>/parts for links to send them to. token goes back in the X-Upload-Token header, because a big file outlasts the sign-in session. 400 with a sentence when the file or a field is refused, 403 for anyone but HireDue people and founders."""
    user = _user(request)
    _staff_only(request, user)
    body = await _payload(request)
    try:
        req = uploads_mod.check_request(body, datetime.now(timezone.utc))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    for fid in req["folder_ids"]:
        _folder_call(_folders(request).get, fid)
    blobs = _blobs(request)
    if not blobs.configured:
        raise HTTPException(status_code=503, detail="Storage is not configured on this server, so nothing can be uploaded.")
    name = uploads_mod.final_blob(uploads_mod.new_bot_id(), req["filename"])
    try:
        upload_ref = await run_in_threadpool(blobs.begin_upload, name, req["content_type"] or uploads_mod.SERVE_TYPE[uploads_mod.extension(req["filename"])])
    except Exception as e:  # noqa: BLE001
        log.warning("could not open an upload for %s: %s", name, e)
        raise HTTPException(status_code=502, detail="Storage did not answer. Try again in a moment.") from e
    up = _upload_store(request).create(req, user, name, upload_ref)
    log.info("upload %s started by %s: %s, %d bytes", up["id"], user, up["filename"], up["size"])
    token = signin.upload_token(request.app.state.settings.session_secret, up["id"], user, int(time.time() + uploads_mod.ABANDON_AFTER.total_seconds()))
    return JSONResponse({"id": up["id"], "block_bytes": uploads_mod.BLOCK_BYTES, "token": token}, status_code=201)


@app.post("/data/uploads/{upload_id}/parts")
async def upload_part_links(upload_id: str, request: Request):
    """Body {from}: the first part wanted, counted from 1. 200 {from, urls}: write links for that part and the ones after it, LINKS_PER_CALL at most. The page asks again when it runs out or when a link stops working. 409 once the upload is no longer pending."""
    user = _user(request)
    _staff_only(request, user)
    body = await _payload(request)
    up = _own_upload(request, user, upload_id)
    if up["status"] != "pending" or not up["upload_ref"]:
        raise HTTPException(status_code=409, detail=f"This upload is {up['status']}; start it again.")
    count = math.ceil(up["size"] / uploads_mod.BLOCK_BYTES)
    try:
        first = int(body.get("from", 1))
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="from is a part number.") from e
    if not 1 <= first <= count:
        raise HTTPException(status_code=400, detail=f"This file has parts 1 to {count}.")
    blobs = _blobs(request)
    wanted = range(first, min(count, first + uploads_mod.LINKS_PER_CALL - 1) + 1)
    return {"from": first, "urls": await run_in_threadpool(lambda: [blobs.part_url(up["blob_name"], up["upload_ref"], n) for n in wanted])}


@app.post("/data/uploads/{upload_id}/complete")
def complete_upload(upload_id: str, request: Request):
    """Called by the browser after the last part. Joins the parts into uploaded/<bot id><ext> if they add up to the size the browser declared, which also ends every write link it was given, marks the upload complete with the recording's id, then creates the job (id up_..., state source='upload', uploader = whoever started the upload), files it in the chosen folders and queues it. 201 {bot_id, url, message}; calling it again returns the same recording. 409 when the file is not complete in storage or the upload was cancelled, 502 when storage fails."""
    worker = request.app.state.worker
    user = _user(request)
    _staff_only(request, user)
    up = _own_upload(request, user, upload_id)
    store = _upload_store(request)
    done = lambda u: JSONResponse({"bot_id": u["bot_id"], "url": f"/r/{u['bot_id']}", "message": f"Uploaded. {u['title']} is being transcribed; notes follow in a few minutes."}, status_code=201)  # noqa: E731
    if up["status"] == "complete":
        return done(up)
    if not store.claim(upload_id):
        up = store.get(upload_id) or up
        if up["status"] == "complete":
            return done(up)
        raise HTTPException(status_code=409, detail=f"This upload is {up['status']}; start it again.")
    bot_id, final = uploads_mod.bot_id_of(up), up["blob_name"]
    try:
        size = _blobs(request).finalize_upload(final, up["upload_ref"] or "", up["size"])
    except UploadIncomplete as e:
        store.release(upload_id)
        raise HTTPException(status_code=409, detail=f"The file has not fully arrived in storage ({e}). Upload it again.") from e
    except Exception as e:  # noqa: BLE001
        store.release(upload_id)
        log.warning("upload %s: could not finish %s: %s", upload_id, final, e)
        raise HTTPException(status_code=502, detail=f"Storage could not finish the file ({e}). Press Finish again in a moment.") from e
    if not store.finish(upload_id, bot_id):
        raise HTTPException(status_code=409, detail="This upload was cancelled while it was being finished.")
    worker.jobs.seed(bot_id, **uploads_mod.job_state(up, size, pipeline_mod.pretty_name, final))
    for fid in up["folder_ids"]:
        try:
            _folders(request).add(bot_id, fid, up["created_by"])
        except (KeyError, FolderError):
            pass  # the folder was deleted while the file uploaded; the recording lands in Unfiled
    worker.enqueue("recording", bot_id)
    log.info("upload %s complete: recording %s at %s, %d bytes, started by %s", upload_id, bot_id, final, size, up["created_by"])
    return done(store.get(upload_id))


@app.post("/data/uploads/{upload_id}/cancel")
def cancel_upload(upload_id: str, request: Request):
    """Cancel in the dialog: marks a pending upload cancelled and drops the parts that reached storage. 409 with the status when the upload is already being finished or finished: that file is a recording now."""
    user = _user(request)
    _staff_only(request, user)
    up = _own_upload(request, user, upload_id)
    store = _upload_store(request)
    if up["status"] == "cancelled":
        return {"status": "cancelled"}
    if not store.cancel(upload_id):
        status = (store.get(upload_id) or up)["status"]
        return JSONResponse({"detail": f"This upload is {status} and cannot be cancelled.", "status": status}, status_code=409)
    try:
        _blobs(request).delete_upload(up["blob_name"], up["upload_ref"] or "")
    except Exception as e:  # noqa: BLE001
        log.warning("upload %s: could not drop the cancelled parts (the hourly sweep will): %s", upload_id, e)
    return {"status": "cancelled"}


# Recording pages and their data. Caddy sends /api/* to Attendee, so the glue's JSON lives under /data/. Every route answers 404 when the person may not open the recording, whether or not it exists.


def _access(request: Request) -> RecordingAccess:
    s: Settings = request.app.state.settings
    return RecordingAccess(request.app.state.worker.jobs, s.admin_emails, s.email_domain)


def _group_directory(request: Request) -> GroupDirectory | None:
    return getattr(request.app.state, "groups", None)


def _panel(request: Request, bot_id: str) -> list[dict[str, Any]]:
    """The Access panel's rows, with each shared group's name from the Directory list (its address when the list cannot be loaded)."""
    directory = _group_directory(request)
    return _access(request).panel(bot_id, directory.names() if directory is not None else {})


@app.get("/data/groups")
def list_groups(request: Request):
    """The organisation's Google groups for the Access dialog's 'Share with a group' picker: [{email, name}], read live from Google and cached for ten minutes. 503 when they could not be loaded, so the picker can say so instead of showing an empty list."""
    _user(request)
    directory = _group_directory(request)
    found = directory.list() if directory is not None else None
    if found is None:
        return JSONResponse({"detail": "Google groups could not be loaded right now."}, status_code=503)
    return found


def _folders(request: Request) -> FolderStore:
    return request.app.state.folders


def _blobs(request: Request) -> RecordingBlobs:
    s: Settings = request.app.state.settings
    return RecordingBlobs(s.recording_bucket, s.aws_region)


def _viewable(request: Request, user: str, bot_id: str) -> dict[str, Any]:
    if not _access(request).can_view(user, bot_id, _groups(request)):
        raise HTTPException(status_code=404, detail="no such recording")
    return request.app.state.worker.jobs.get(bot_id)


def _manageable(request: Request, user: str, bot_id: str) -> dict[str, Any]:
    """Every route that changes a recording or copies it somewhere goes through here: 404 for someone who cannot open it, 403 for a viewer who may not manage it, 409 when it is deleted (a founder must restore it first)."""
    job = _viewable(request, user, bot_id)
    if not _access(request).can_manage(user, bot_id, _groups(request)):
        raise HTTPException(status_code=403, detail="only founders and people on the invite can do this")
    _not_deleted(job)
    return job


def _not_deleted(job: dict[str, Any] | None) -> None:
    if job and job.get("deleted_at"):
        raise HTTPException(status_code=409, detail="This recording is deleted. Restore it from Recently deleted first.")


def _visible(request: Request, user: str) -> list[dict[str, Any]]:
    """recorded_meetings rows for every recording the person can open. Every page, count and folder that lists recordings goes through here, so the access rule lives in one place. Kept per person until the next job write (JobStore.memo): parsing every job's state was most of a page's server time."""
    s: Settings = request.app.state.settings
    jobs = request.app.state.worker.jobs

    def compute() -> list[dict[str, Any]]:
        rows = dashboard.recorded_meetings(jobs.memo("listing", lambda: jobs.listing(5000)), user, s.admin_emails, s.email_domain, jobs.memo("grants", jobs.all_viewers), groups)
        # Newest meeting first by when it happened, not by when its job row last changed: pressing Upload to YouTube on an old call must not move it to the top.
        return sorted(rows, key=lambda r: dashboard._ist(r["start_time"] or r["created_at"]) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    groups = _groups(request)
    with timed(request, "listing"):
        return jobs.memo(f"visible:{user}:{','.join(sorted(groups))}", compute)


def _folder_options(request: Request, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every folder, flattened for pickers, with counts of what this viewer can open."""
    return views.folder_options(_folders(request).tree({r["bot_id"] for r in rows}))


def _cards(request: Request, rows: list[dict[str, Any]], memberships: dict[str, set[int]], options: list[dict[str, Any]], folder: str | int = library_mod.FOLDER_ALL, q: str = "", offset: int = 0, limit: int | None = None, only: str = "", colors: views.FolderColors | None = None, founder: bool = False) -> tuple[list[dict[str, Any]], int]:
    """The cards for Meetings and Directories, and how many match in all. founder adds Delete recording… to each card's menu. rows is everything the viewer can open (_visible); library_mod picks, searches and orders them the way /data/library does, and views.card adds what the grid and list draw for the slice [offset, offset + limit). Each repeating series is sized over all of rows. colors (views.FolderColors) is built here when the caller has none."""
    colors = colors or views.FolderColors(options, _folders(request).color_picks())
    by_id = {r["bot_id"]: r for r in rows}
    year = str(datetime.now(dashboard.IST).year)
    series_size: dict[str, int] = {}
    for r in rows:
        if r["series_id"]:
            series_size[r["series_id"]] = series_size.get(r["series_id"], 0) + 1
    items = library_mod.library_items(rows, memberships, folder=folder, q=q)
    if only:
        items = [i for i in items if i["bot_id"] == only]
    picked = items[offset:] if limit is None else items[offset:offset + limit]
    out = []
    for item in picked:
        r = by_id[item["bot_id"]]
        out.append({**views.card(r, item["folder_ids"], options, year, series_size.get(r["series_id"], 0) if r["series_id"] else 0, colors), "can_delete": founder})
    return out, len(items)


def _page_limit(request: Request) -> int | None:
    """PAGE_SIZE, or None (every card) for ?show=all, the no-JavaScript 'Show all' link."""
    return None if request.query_params.get("show") == "all" else PAGE_SIZE


def _more_url(request: Request, folder: str, q: str, shown: int, matching: int) -> str:
    """Where the page's script fetches the next cards from; '' when every match is already on the page."""
    if shown >= matching:
        return ""
    from urllib.parse import urlencode

    return f"/data/cards?{urlencode({'folder': folder, 'q': q, 'offset': shown})}"


def visible_ids(request: Request, user: str) -> set[str]:
    """Bot ids of every recording the person can open: the one visibility rule behind every list, count and folder."""
    return {r["bot_id"] for r in _visible(request, user)}


def library_for(request: Request, user: str, folder: str = "all", q: str = "", sort: str = "newest") -> list[dict[str, Any]]:
    """The recordings the person can open, shaped by library_mod.library_item: what /data/library returns and what the Meetings and Directories pages should render, so both share one code path. folder is 'all', 'unfiled' or a folder id; an unknown folder raises a 404, a malformed one a 400."""
    target: str | int = folder or library_mod.FOLDER_ALL
    if target not in (library_mod.FOLDER_ALL, library_mod.FOLDER_UNFILED):
        try:
            target = int(target)
        except (TypeError, ValueError) as e:
            raise HTTPException(status_code=400, detail="folder is a folder id, 'unfiled' or 'all'") from e
        _folder_call(_folders(request).get, target)
    return library_mod.library_items(_visible(request, user), _folders(request).memberships(), folder=target, q=q, sort=sort if sort in library_mod.SORTS else "newest")


@app.get("/data/cards")
def cards_fragment(request: Request):
    """Server-rendered cards for the infinite scroll and the search on Meetings and Directories: ?folder=<all|unfiled|id>&q=&offset=n gives the next PAGE_SIZE cards plus a [data-more] marker pointing at the page after them; ?bot=<id> gives that one card, redrawn after a list-row action finishes."""
    user = _user(request)
    qp = request.query_params
    rows = _visible(request, user)
    options = _folder_options(request, rows)
    memberships = _folders(request).memberships()
    bot = qp.get("bot", "")
    if bot:
        cards, _ = _cards(request, rows, memberships, options, only=bot, founder=user in request.app.state.settings.admin_emails)
        if not cards:
            raise HTTPException(status_code=404, detail="no such recording")
        return _render(request, "_card_page.html", cards=cards, more="")
    folder: str | int = qp.get("folder", "all") or library_mod.FOLDER_ALL
    if folder not in (library_mod.FOLDER_ALL, library_mod.FOLDER_UNFILED):
        try:
            folder = int(folder)
        except ValueError as e:
            raise HTTPException(status_code=400, detail="folder is a folder id, 'unfiled' or 'all'") from e
    try:
        offset = max(0, int(qp.get("offset", "0")))
    except ValueError as e:
        raise HTTPException(status_code=400, detail="offset is a number") from e
    q = qp.get("q", "").strip()
    with timed(request, "cards"):
        cards, matching = _cards(request, rows, memberships, options, folder=folder, q=q, offset=offset, limit=PAGE_SIZE, founder=user in request.app.state.settings.admin_emails)
    return _render(request, "_card_page.html", cards=cards, more=_more_url(request, str(folder), q, offset + len(cards), matching), matching=matching)


@app.get("/data/library")
def library_data(request: Request) -> dict[str, Any]:
    """?folder=<id|unfiled|all>&q=&sort=<newest|oldest|title>. Every recording the person can open, filtered and sorted, as {"items": [...], "count": n}."""
    qp = request.query_params
    items = library_for(request, _user(request), qp.get("folder", "all"), qp.get("q", ""), qp.get("sort", "newest"))
    return {"items": items, "count": len(items)}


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
        known, name = pipeline_mod.recording_blob(rec, request.app.state.settings.recording_bucket)
        if not known:
            log.warning("bot %s: Attendee's recording URL is outside bucket %s", bot_id, request.app.state.settings.recording_bucket)
            return None
        st = worker.jobs.save_state(bot_id, blob_name=name)
    return st["blob_name"]


def _signed_redirect(url: str) -> RedirectResponse:
    # The signed link expires; a cached redirect would send the browser to a dead link later.
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@app.get("/r/{bot_id}/stream")
def stream_recording(bot_id: str, request: Request):
    job = _viewable(request, _user(request), bot_id)
    if job["state"].get("video_missing"):
        raise HTTPException(status_code=404, detail="this recording has no video file")
    name = blob_name(request, bot_id)
    if not name:
        raise HTTPException(status_code=404, detail="this recording has no video file")
    return _signed_redirect(_blobs(request).playback_url(name, **serve_type(job["state"])))


IMAGES = ImageCache()


def _image(request: Request, bot_id: str, which: str) -> Response:
    """Thumbnail or sprite bytes from the glue itself. The URL carries ?v=thumb_v, which changes whenever the thumbnailer remakes them, so a matching request is cached by the browser for a year; the bytes come from an in-process LRU (imagecache.py), so only the first view after a restart goes to S3. The access check reads three fields, not the state."""
    s: Settings = request.app.state.settings
    user = _user(request)
    jobs = request.app.state.worker.jobs
    info = jobs.image_info(bot_id)
    if info is None or info["purged_at"] or (info["deleted_at"] and user not in s.admin_emails) or not access.can_view_recording(user, {"event": {"people": info["people"]}}, {v["email"] for v in jobs.viewers(bot_id)}, s.admin_emails, s.email_domain, _groups(request)):
        raise HTTPException(status_code=404, detail="no such recording")
    name = info["thumb"] if which == "thumb" else info["strip"]
    if not name:
        raise HTTPException(status_code=404, detail=f"no {which} for this recording yet")
    version = int(info["thumb_v"] or 0)
    etag = f'"{which}-{version}"'
    current = request.query_params.get("v") == str(version)
    headers = {"ETag": etag, "Cache-Control": "private, max-age=31536000, immutable" if current else "private, no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    with timed(request, "blob"):
        data = IMAGES.get((name, version), lambda: _blobs(request).read(name))
    if data is None:
        raise HTTPException(status_code=404, detail=f"no {which} for this recording yet")
    return Response(data, media_type="image/jpeg", headers=headers)


@app.get("/r/{bot_id}/thumb.jpg")
def recording_thumb(bot_id: str, request: Request):
    """The frame from the moment the most people were in the call; 404 until the thumbnailer has made it."""
    return _image(request, bot_id, "thumb")


@app.get("/r/{bot_id}/strip.jpg")
def recording_strip(bot_id: str, request: Request):
    """The filmstrip sprite sheet; its layout is 'strip' in /data/recordings/{id}."""
    return _image(request, bot_id, "strip")


@app.get("/r/{bot_id}/download")
def download_recording(bot_id: str, request: Request):
    job = _viewable(request, _user(request), bot_id)
    name = None if job["state"].get("video_missing") else blob_name(request, bot_id)
    if not name:
        raise HTTPException(status_code=404, detail="this recording has no video file")
    meta = job["state"].get("meta") or {}
    up = job["state"].get("upload") or {}
    return _signed_redirect(_blobs(request).download_url(name, download_filename(meta.get("date", ""), meta.get("title", ""), up.get("ext") or ".mp4"), **serve_type(job["state"])))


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
    return dashboard.recording_detail(job, can_manage=acc.can_manage(user, bot_id, _groups(request)), viewers=_panel(request, bot_id), everyone=acc.everyone(bot_id), folders=_folders(request).folders_of(bot_id), series=series)


async def _form_or_json(request: Request, default_back: str, ok: str, work) -> Any:
    """Runs work(body) for both callers of a /data/ route: fetch() gets its JSON result or an HTTP error; a plain form post gets a redirect back with ok or with the refusal's reason."""
    body = await _payload(request)
    if not _from_form(request):
        return work(body)
    back = _safe_path(body.get("back"), default_back)
    try:
        work(body)
    except HTTPException as e:
        # A form post always lands back on a page; a missing folder sends people to the library rather than to that folder's own 404.
        return _back(request, err=str(e.detail), path="/directories" if e.status_code == 404 else back)
    return _back(request, ok=ok, path=back)


@app.get("/data/recordings/{bot_id}/actions")
def recording_actions(bot_id: str, request: Request) -> dict[str, Any]:
    """Just the on-demand actions' states, for the watch page to poll every few seconds without shipping the transcript each time."""
    job = _viewable(request, _user(request), bot_id)
    return {"actions": {name: (job["state"].get("actions") or {}).get(name) or {"status": ""} for name in pipeline_mod.ACTIONS}}


@app.post("/data/recordings/{bot_id}/access")
async def add_viewer(bot_id: str, request: Request):
    user = _user(request)
    _manageable(request, user, bot_id)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        """Body {"email": person} or {"group": group address} (the 'Share with a group' picker)."""
        try:
            if body.get("group"):
                _access(request).add_group(bot_id, str(body["group"]), by=user)
            else:
                _access(request).add(bot_id, str(body.get("email", "")), by=user)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"viewers": _panel(request, bot_id)}

    return await _form_or_json(request, f"/r/{bot_id}#access", "Access updated.", work)


@app.post("/data/recordings/{bot_id}/access/everyone")
async def set_everyone(bot_id: str, request: Request):
    """The Access panel's 'Everyone at HireDue' switch: body {"on": true|false} (a form sends on=1 or nothing). Founders and HireDue invitees may flip it, the same people who may add viewers."""
    user = _user(request)
    _manageable(request, user, bot_id)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        on = body.get("on")
        _access(request).set_everyone(bot_id, on is True or str(on).lower() in ("1", "true", "on"), by=user)
        return {"everyone": _access(request).everyone(bot_id) is not None, "viewers": _panel(request, bot_id)}

    return await _form_or_json(request, f"/r/{bot_id}#access", "Access updated.", work)


@app.delete("/data/recordings/{bot_id}/access")
@app.post("/data/recordings/{bot_id}/access/remove")  # the same, for an HTML form, which cannot send DELETE
async def remove_viewer(bot_id: str, request: Request):
    user = _user(request)
    _manageable(request, user, bot_id)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        group = request.query_params.get("group") or str(body.get("group", ""))
        try:
            if group:
                _access(request).remove_group(bot_id, group)
            else:
                _access(request).remove(bot_id, request.query_params.get("email") or str(body.get("email", "")))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"viewers": _panel(request, bot_id)}

    return await _form_or_json(request, f"/r/{bot_id}#access", "Access removed.", work)


@app.post("/data/recordings/{bot_id}/folder")
async def file_recording(bot_id: str, request: Request):
    """v2's Move to folder, kept for old pages: body {"folder_id": n} adds folder n to the ones the recording is already in; {"folder_id": null} or an empty value takes it out of every folder. New callers use /data/recordings/{id}/folders."""
    user = _user(request)
    _manageable(request, user, bot_id)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        raw = body.get("folder_id")
        try:
            if raw in (None, ""):
                _folders(request).assign(bot_id, None, by=user)
            else:
                _folders(request).add(bot_id, int(raw), user)
        except KeyError as e:
            raise HTTPException(status_code=404, detail="no such folder") from e
        except (TypeError, ValueError) as e:
            raise HTTPException(status_code=400, detail="folder_id must be a number or null") from e
        return {"folder": _folders(request).folder_of(bot_id), "folders": _folders(request).folders_of(bot_id)}

    return await _form_or_json(request, f"/r/{bot_id}", "Moved.", work)


@app.get("/data/recordings/{bot_id}/folders")
def recording_folders(bot_id: str, request: Request) -> dict[str, Any]:
    """Every folder the recording is in, each {id, name, path: [{id, name}, ... from the top level down to itself]}."""
    _viewable(request, _user(request), bot_id)
    return {"folders": _folders(request).folders_of(bot_id)}


@app.post("/data/recordings/{bot_id}/folders")
async def add_to_folder(bot_id: str, request: Request):
    """Body {"folder_id": n} (JSON or form) puts the recording in folder n as well as wherever it already is. Founders and invitees only: people added on the Access panel watch, they do not file."""
    user = _user(request)
    _manageable(request, user, bot_id)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        folder_id = _int_or_none(body.get("folder_id"))
        if folder_id is None:
            raise HTTPException(status_code=400, detail="folder_id is required")
        _folder_call(_folders(request).add, bot_id, folder_id, user)
        return {"folders": _folders(request).folders_of(bot_id)}

    return await _form_or_json(request, f"/r/{bot_id}", "Added to folder.", work)


@app.delete("/data/recordings/{bot_id}/folders/{folder_id}")
@app.post("/data/recordings/{bot_id}/folders/{folder_id}/remove")  # the same, for an HTML form, which cannot send DELETE
async def remove_from_folder(bot_id: str, folder_id: int, request: Request):
    """Takes the recording out of one folder and leaves the others. Removing it from a folder it is not in is not an error. Founders and invitees only."""
    _manageable(request, _user(request), bot_id)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        _folders(request).remove(bot_id, folder_id)
        return {"folders": _folders(request).folders_of(bot_id)}

    return await _form_or_json(request, f"/r/{bot_id}", "Removed from folder.", work)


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
    return {"tree": _folders(request).tree(visible_ids(request, user))}


@app.post("/data/folders")
async def create_folder(request: Request):
    user = _user(request)
    made: dict[str, Any] = {}

    def work(body: dict[str, Any]) -> JSONResponse:
        made.update(_folder_call(_folders(request).create, str(body.get("name", "")), _int_or_none(body.get("parent_id")), user))
        return JSONResponse(made, status_code=201)

    answer = await _form_or_json(request, "/directories", "Folder created.", work)
    # A form post lands in the new folder, so the next thing the person sees is where they will file recordings.
    if made and _from_form(request) and isinstance(answer, RedirectResponse):
        return _back(request, ok=f"Created {made['name']}.", path=f"/directories/{made['id']}")
    return answer


@app.patch("/data/folders/{folder_id}")
@app.post("/data/folders/{folder_id}")  # the same, for an HTML form, which cannot send PATCH
async def update_folder(folder_id: int, request: Request):
    """Body may carry name (rename), parent_id (move; null or empty means top level) and/or color (one of folders.COLORS, or empty for none; HireDue people and founders only)."""
    user = _user(request)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        fs = _folders(request)
        # Every field is checked before any is written, so a bad parent cannot leave a half-saved rename or colour behind.
        _folder_call(fs.get, folder_id)
        if "color" in body:
            if not _staff(request.app.state.settings, user):
                raise HTTPException(status_code=403, detail="Only HireDue people can colour folders.")
            color = _folder_call(fs.check_color, str(body["color"] or ""))
        if "name" in body:
            name = _folder_call(fs.check_name, str(body["name"]))
        if "parent_id" in body:
            parent = _int_or_none(body["parent_id"])
            _folder_call(fs.check_move, folder_id, parent)
        if "color" in body:
            _folder_call(fs.set_color, folder_id, color)
        if "name" in body:
            _folder_call(fs.rename, folder_id, name)
        if "parent_id" in body:
            _folder_call(fs.move, folder_id, parent)
        return _folder_call(fs.get, folder_id)

    return await _form_or_json(request, f"/directories/{folder_id}", "Folder saved.", work)


@app.post("/data/recordings/{bot_id}/color")
async def pick_recording_color(bot_id: str, request: Request):
    """Body {"folder_id": n} makes the recording take its colour from folder n (it must be in it, and n must have a colour); an empty folder_id goes back to the default, its first coloured folder in tree order. Founders and invitees only, like filing."""
    user = _user(request)
    _manageable(request, user, bot_id)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        _folder_call(_folders(request).pick_color, bot_id, _int_or_none(body.get("folder_id")), user)
        return {"color_folder": _folders(request).color_picks().get(bot_id)}

    return await _form_or_json(request, f"/r/{bot_id}", "Colour saved.", work)


@app.delete("/data/folders/{folder_id}")
@app.post("/data/folders/{folder_id}/delete")  # the same, for an HTML form, which cannot send DELETE
async def delete_folder(folder_id: int, request: Request):
    _user(request)

    def work(body: dict[str, Any]) -> dict[str, Any]:
        _folder_call(_folders(request).delete, folder_id)
        return {"deleted": folder_id}

    return await _form_or_json(request, "/directories", "Folder deleted.", work)


@app.get("/data/folders/{folder_id}/recordings")
def folder_recordings(folder_id: int, request: Request) -> list[dict[str, Any]]:
    rows = _visible(request, _user(request))
    inside = set(_folder_call(_folders(request).recordings_in, folder_id, {r["bot_id"] for r in rows}))
    return [r for r in rows if r["bot_id"] in inside]


# Pages built on the routes above: the library, the watch page and the calendar.


def _clock(now: datetime) -> str:
    return now.astimezone(dashboard.IST).strftime("%H:%M IST")


@app.get("/recordings")
def recordings_moved(request: Request):
    """The library is now Directories; old links and bookmarks keep working, query and message included."""
    from urllib.parse import urlencode

    s: Settings = request.app.state.settings
    params = [(k, v) for k, v in request.query_params.multi_items() if k != "folder"]
    folder = request.query_params.get("folder", "")
    path = "/directories" + (f"/{quote(folder, safe='')}" if folder else "")
    return RedirectResponse(f"{s.public_base_url}{path}" + (f"?{urlencode(params)}" if params else ""), status_code=301)


@app.get("/directories")
@app.get("/directories/{key}")
def directories(request: Request, key: str = ""):
    """Folder tree on the left; on the right the open folder's subfolders, then its recordings as cards. key is a folder id or 'unfiled'; none means every recording. ?q= searches title, people and date; ?view=grid|list."""
    user = _user(request)
    founder = user in request.app.state.settings.admin_emails
    if key == DELETED_KEY and not founder:
        raise HTTPException(status_code=404, detail="no such folder")
    q = request.query_params.get("q", "").strip()
    if not key and request.query_params.get("folder"):
        return recordings_moved(request)  # the phone's folder picker submits ?folder= when JavaScript is off
    rows = _visible(request, user)
    visible = {r["bot_id"] for r in rows}
    options = _folder_options(request, rows)
    key_for_more = "all"
    memberships = _folders(request).memberships()
    filed = {b for b, ids in memberships.items() if ids}
    counts = views.deep_counts(options, memberships, visible)
    current, subfolders = None, []
    folder: str | int = library_mod.FOLDER_ALL
    deleted: list[dict[str, Any]] = []
    if key == "unfiled":
        folder = library_mod.FOLDER_UNFILED
        key_for_more = "unfiled"
    elif key == DELETED_KEY:
        deleted = dashboard.deleted_rows(request.app.state.worker.jobs.deleted())
    elif key:
        current = next((o for o in options if str(o["id"]) == key), None)
        if current is None:
            raise HTTPException(status_code=404, detail="no such folder")
        folder = current["id"]
        key_for_more = str(folder)
        subfolders = [{**o, "deep": counts.get(o["id"], 0)} for o in options if o["parent_id"] == current["id"]]
    else:
        subfolders = [{**o, "deep": counts.get(o["id"], 0)} for o in options if o["parent_id"] is None]
    cards, matching = ([], 0) if key == DELETED_KEY else _cards(request, rows, memberships, options, folder=folder, q=q, limit=_page_limit(request), founder=founder)
    return _render(
        request, "directories.html", page="directories", user=user, founder=founder, health=_cached_health(request), key=key, q=q, view=_view_choice(request), folder_colors=FOLDER_COLORS, deleted=deleted, deleted_count=request.app.state.worker.jobs.memo("deleted_count", lambda: len(request.app.state.worker.jobs.deleted())) if founder else 0,
        cards=cards, matching=matching, more=_more_url(request, key_for_more, q, len(cards), matching), cards_src=f"/data/cards?folder={key_for_more}", folders=options, nav=views.folder_nav(options, counts, current["id"] if current else None),
        current=current, subfolders=subfolders, trail=views.folder_trail(options, current["id"]) if current else [],
        total=len(rows), unfiled=sum(1 for r in rows if r["bot_id"] not in filed), clock=_clock(datetime.now(timezone.utc)),
    )


DELETED_KEY = "deleted"  # /directories/deleted: Recently deleted, founders only


# Deleting recordings (deletion.py): founders only. Delete hides it now; Restore brings it back within 30 days; Delete now (purge) removes it for good. Every route answers 403 to anyone who is not a founder, whether or not the recording exists.


def _deleter(request: Request) -> str:
    user = _user(request)
    if not access.can_delete(user, request.app.state.settings.admin_emails):
        raise HTTPException(status_code=403, detail="Only founders can delete or restore recordings.")
    return user


def _purger(request: Request) -> Purger:
    worker = request.app.state.worker
    p = getattr(worker, "purger", None)
    if p is None:
        p = worker.purger = Purger(jobs=worker.jobs, folders=lambda: _folders(request), blobs=_blobs(request), attendee=worker.attendee, work_dir=request.app.state.settings.work_dir)
    return p


def _answer(request: Request, back: str, ok: str, data: dict[str, Any], err: str = "", status: int = 200):
    """A form post goes back with a message; fetch() gets JSON (or the error with its status)."""
    if _from_form(request):
        return _back(request, ok=ok, path=back) if not err else _back(request, err=err, path=back)
    if err:
        raise HTTPException(status_code=status, detail=err)
    return data


@app.post("/r/{bot_id}/delete")
async def delete_recording(bot_id: str, request: Request):
    """Soft delete: hidden at once from everyone but founders, queued YouTube, Drive and Doc work cancelled, restorable for 30 days, then purged. Copies already on YouTube, in Drive or in a Google Doc stay."""
    user = _deleter(request)
    worker = request.app.state.worker
    body = await _payload(request)
    back = _safe_path(body.get("back"), "/meetings")
    job = worker.jobs.get(bot_id)
    if not job or job.get("purged_at"):
        raise HTTPException(status_code=404, detail="no such recording")
    title = (job["state"].get("meta") or {}).get("title") or bot_id
    if not job.get("deleted_at"):
        worker.jobs.soft_delete(bot_id, user)
        log.info("recording %s (%s) deleted by %s", bot_id, title, user)
    gone = deletion_mod.purge_on((worker.jobs.get(bot_id) or {}).get("deleted_at"))
    when = f"{gone.astimezone(dashboard.IST).day} {gone.astimezone(dashboard.IST).strftime('%b')}" if gone else "in 30 days"
    if back.startswith(f"/r/{bot_id}"):
        back = "/meetings"
    return _answer(request, back, f"Deleted “{title}”. Founders can restore it from Directories › Recently deleted until {when}.", {"status": "deleted", "bot_id": bot_id, "purge_on": gone.isoformat() if gone else None})


@app.post("/r/{bot_id}/restore")
async def restore_recording(bot_id: str, request: Request):
    user = _deleter(request)
    worker = request.app.state.worker
    body = await _payload(request)
    back = _safe_path(body.get("back"), f"/r/{bot_id}")
    job = worker.jobs.get(bot_id)
    if not job or job.get("purged_at"):
        return _answer(request, "/directories/deleted", "", {}, err="That recording was already removed for good.", status=404)
    title = (job["state"].get("meta") or {}).get("title") or bot_id
    if job.get("purging_at"):
        return _answer(request, "/directories/deleted", "", {}, err=f"“{title}” is being removed for good, so it can no longer be restored.", status=409)
    if job.get("deleted_at"):
        if not worker.jobs.restore(bot_id):
            return _answer(request, "/directories/deleted", "", {}, err=f"“{title}” is being removed for good, so it can no longer be restored.", status=409)
        log.info("recording %s restored by %s", bot_id, user)
        if job.get("status") in ("queued", "running"):
            worker.enqueue("recording", bot_id)  # it was waiting or mid-way when it was deleted, and the worker dropped it; enqueue routes an up_ id to the upload lane
    return _answer(request, back, f"Restored “{title}”.", {"status": "restored", "bot_id": bot_id})


@app.post("/r/{bot_id}/purge")
def purge_recording(bot_id: str, request: Request):
    """Delete now: removes a deleted recording for good, as the daily purge would after 30 days. Only a recording already in Recently deleted can be purged."""
    user = _deleter(request)
    worker = request.app.state.worker
    job = worker.jobs.get(bot_id)
    back = "/directories/deleted"
    if not job or job.get("purged_at"):
        return _answer(request, back, "", {}, err="That recording was already removed for good.", status=404)
    if not job.get("deleted_at"):
        return _answer(request, f"/r/{bot_id}", "", {}, err="Delete the recording first; Delete now is for recordings in Recently deleted.", status=409)
    title = (job["state"].get("meta") or {}).get("title") or bot_id
    try:
        _purger(request).purge(bot_id)
    except Exception as e:  # noqa: BLE001
        log.exception("purge of %s requested by %s failed", bot_id, user)
        return _answer(request, back, "", {}, err=f"Could not finish removing “{title}”: {e}. Its removal has started, so it can no longer be restored; press Delete now again later, or the daily pass finishes it.", status=502)
    log.info("recording %s purged now by %s", bot_id, user)
    return _answer(request, back, f"Removed “{title}” for good.", {"status": "purged", "bot_id": bot_id})


# The daily Meet check (canary.py): founders can start one from Health and open a failed run's screenshot.


@app.post("/status/canary/run")
def run_canary(request: Request):
    """Founders only. 409 while a check runs, and when one was started by hand in the last 10 minutes (canary.MANUAL_EVERY): each check sends a bot into a real Meet call."""
    user = _founder(request)
    worker = request.app.state.worker
    runner = getattr(worker, "canary", None)
    if runner is None:
        raise HTTPException(status_code=503, detail="the daily check is not set up on this server")
    refusal = runner.manual_refusal()
    if refusal:
        return _back(request, err=refusal, path="/status") if _from_form(request) else JSONResponse({"detail": refusal}, status_code=409)
    threading.Thread(target=runner.run, args=(f"manual:{user}",), name="glue-canary-manual", daemon=True).start()
    log.info("recorder canary started by %s", user)
    message = "Check started. A bot joins a fresh Meet call; the result shows here within about 12 minutes."
    if _from_form(request):
        return _back(request, ok=message, path="/status")
    return JSONResponse({"status": "started", "message": message}, status_code=202)


@app.get("/status/canary/{run_id}/screenshot")
def canary_screenshot(run_id: int, request: Request):
    _founder(request)
    store = getattr(request.app.state.worker, "canary_store", None)
    run = store.get(run_id) if store is not None else None
    if not run or not run.get("screenshot"):
        raise HTTPException(status_code=404, detail="no screenshot for that check")
    return _signed_redirect(_blobs(request).image_url(run["screenshot"]))


def _prefetch(request: Request) -> bool:
    """A speculative fetch (Chrome's hover prefetch sends Sec-Purpose: prefetch): the person may never open the page, so it must not start work."""
    return request.headers.get("sec-purpose", "").startswith("prefetch")


@app.get("/r/{bot_id}")
def watch(bot_id: str, request: Request):
    """The watch page: player (its seek bar previews frames from the sprite sheet), the folders it is in, actions, notes and transcript, and what to watch next."""
    user = _user(request)
    job = _viewable(request, user, bot_id)
    acc = _access(request)
    rows = _visible(request, user)
    series_id = job["state"].get("series_id") or ""
    fs = _folders(request)
    options = _folder_options(request, rows)
    in_folders = fs.folders_of(bot_id)
    mine = {f["id"] for f in in_folders}
    detail = dashboard.recording_detail(job, can_manage=acc.can_manage(user, bot_id, _groups(request)), viewers=_panel(request, bot_id), everyone=acc.everyone(bot_id), folders=in_folders, series=[r for r in rows if series_id and r["series_id"] == series_id and r["bot_id"] != bot_id])
    look = {"has_video": detail["has_video_file"], "youtube_removed": detail["youtube_removed"]}
    started = dashboard._ist(detail["meta"]["start_time"])
    shift = job["state"].get("video_shift_s")
    if "video_shift_s" not in job["state"] and detail["transcript_lines"] and not _prefetch(request):
        request.app.state.worker.enqueue("video_shift", bot_id)  # recordings from before v2; the next view has true video times
    nxt = [{**r, "has_video": r["has_video_file"], "duration": views.duration_label(r.get("duration_s")), "clock": views.clock_label(r.get("duration_s"))} for r in views.up_next(bot_id, series_id, mine, rows, fs.memberships())]
    return _render(
        request, "watch.html", page="directories", user=user, health=_cached_health(request), r=detail, look=look,
        strip=detail["strip"] if look["has_video"] else None,
        transcript=views.transcript_rows(detail["transcript_lines"], shift or 0), shift_known=shift is not None, notes=views.notes_html(detail["notes_md"]), duration=views.duration_label(detail["duration_s"]), duration_clock=views.clock_label(detail["duration_s"]),
        start_label=started.strftime("%H:%M") if started else "",
        up_next=nxt, folders=options, in_folders=mine, color_folder=views.FolderColors(options, fs.color_picks()).of(bot_id, mine)[1], crumbs=sorted((f["path"] for f in in_folders), key=lambda t: [c["name"].casefold() for c in t]),
        busy=any(a.get("status") in ("queued", "running") for a in detail["actions"].values()),
    )


CALENDAR_FIRST, CALENDAR_LAST = date(2020, 1, 1), date(2100, 12, 31)
EVENTS_TTL_S = 60  # backstop only: syncs refill the cache and anything that changes the calendar empties it (_invalidate_events)


def calendar_events_cached(request: Request) -> list[dict[str, Any]]:
    """Attendee's events for recorder@'s calendar, shared by Meetings (Upcoming) and Calendar. Asking Attendee takes a network round trip per view, so the list is kept for EVENTS_TTL_S, refilled after every calendar sync, and dropped by /sync, /schedule, Send recorder, a record switch and Attendee's calendar webhook."""
    s: Settings = request.app.state.settings
    worker = request.app.state.worker
    cached = getattr(worker, "events_cache", None)  # on the worker, so a new worker (a restart, or a test) starts empty
    if cached and time.monotonic() - cached[0] < EVENTS_TTL_S and request.query_params.get("fresh") != "1":  # fresh=1 comes back from New meeting, which just added an event
        return cached[1]
    epoch = events_epoch(worker)
    with timed(request, "calendar"):
        events = list(worker.attendee.calendar_events(s.attendee_calendar_id))
    store_events(worker, epoch, events)
    return events


def _in_range(event: dict[str, Any], start: date, end: date) -> bool:
    t = dashboard._ist(event.get("start_time"))
    return t is not None and start <= t.date() < end


@app.get("/calendar")
def calendar_page(request: Request):
    """Week (default) or month of meetings the recorder attended, in IST. ?all=1 adds scheduled and missed meetings; ?d=YYYY-MM-DD picks the week or month."""
    s: Settings = request.app.state.settings
    worker: Worker = request.app.state.worker
    user = _user(request)
    qp = request.query_params
    now = datetime.now(timezone.utc)
    today = now.astimezone(dashboard.IST).date()
    view = "month" if qp.get("view") == "month" else "week"
    show_all = qp.get("all") == "1"
    try:
        anchor = datetime.strptime(qp.get("d", ""), "%Y-%m-%d").date()
    except ValueError:
        anchor = today
    if not CALENDAR_FIRST <= anchor <= CALENDAR_LAST:
        anchor = today  # the week after 9999-12-31 does not exist, and nobody needs year 1
    if view == "week":
        start = anchor - timedelta(days=anchor.weekday())
        end, prev, nxt = start + timedelta(days=7), start - timedelta(days=7), start + timedelta(days=7)
        label = f"{start.day} {start.strftime('%b')} – {(end - timedelta(days=1)).day} {(end - timedelta(days=1)).strftime('%b %Y')}"
    else:
        first = anchor.replace(day=1)
        start = first - timedelta(days=first.weekday())
        nxt = (first + timedelta(days=32)).replace(day=1)
        end = nxt + timedelta(days=(7 - nxt.weekday()) % 7)
        prev = (first - timedelta(days=1)).replace(day=1)
        label = first.strftime("%B %Y")
    events = [e for e in calendar_events_cached(request) if _in_range(e, start, end)] if show_all else []
    with timed(request, "listing"):
        listing = worker.jobs.memo("listing", lambda: worker.jobs.listing(5000))
        grants = worker.jobs.memo("grants", worker.jobs.all_viewers)
        hidden = worker.jobs.memo("deleted_events", worker.jobs.deleted_event_ids) if show_all else frozenset()
    items = dashboard.calendar_items(listing, events, user, s.admin_emails, s.recorder_email, start, end, now, include_scheduled=show_all, email_domain=s.email_domain, grants=grants, hidden_events=hidden, canary_ids=_canary_ids(worker) if show_all else frozenset(), no_rec_tag=s.no_rec_tag, groups=_groups(request))
    with timed(request, "colors"):
        _paint(request, items, user)
    agenda: list[dict[str, Any]] = []
    for it in items:
        day = datetime.fromisoformat(it["start"]).date()
        if not agenda or agenda[-1]["date"] != day:
            agenda.append({"date": day, "label": f"{day.strftime('%a')} {day.day} {day.strftime('%b')}", "today": day == today, "blocks": []})
        agenda[-1]["blocks"].append({**it, "time": datetime.fromisoformat(it["start"]).strftime("%H:%M"), "end_time": datetime.fromisoformat(it["end"]).strftime("%H:%M")})
    return _render(
        request, "calendar.html", page="calendar", user=user, health=_cached_health(request), view=view, show_all=show_all, label=label,
        anchor=anchor.isoformat(), prev=prev.isoformat(), next=nxt.isoformat(), today=today.isoformat(), is_current=start <= today < end,
        week=views.week_grid(items, start, now.astimezone(dashboard.IST)) if view == "week" else None,
        month=views.month_grid(items, anchor, today) if view == "month" else None,
        agenda=agenda, counts={k: sum(1 for i in items if i["kind"] == k) for k in ("recorded", "scheduled", "missed")},
        clock=_clock(now), new_date=(today if start <= today < end else start if view == "week" else anchor.replace(day=1)).isoformat(),
    )


def _paint(request: Request, items: list[dict[str, Any]], user: str) -> None:
    """Sets each calendar block's 'color': a recording's own folder colour (views.FolderColors), and for a scheduled meeting the colour of its series' newest coloured recording among those the viewer can open (_visible, as on Meetings), so a series colour never comes from a recording the viewer cannot see. Missed blocks keep their warning look. Three small queries for the whole page."""
    fs = _folders(request)
    colors = views.FolderColors(views.folder_options(fs.tree()), fs.color_picks())
    if not colors.color:
        return
    by_bot = colors.by_bot(fs.memberships())
    by_series = views.series_colors([(r["bot_id"], r["series_id"]) for r in _visible(request, user)], by_bot)
    for it in items:
        it["color"] = by_bot.get(it["bot_id"], "") if it["kind"] == "recorded" else by_series.get(it.get("series_id") or "", "") if it["kind"] == "scheduled" else ""


@app.post("/events/{event_key}/record")
async def toggle_record(event_key: str, request: Request):
    worker: Worker = request.app.state.worker
    user = _user(request)
    form = await request.form()
    record = str(form.get("record", "yes")).lower() in ("yes", "on", "true", "1")
    worker.jobs.set_override(event_key, record, set_by=user)
    _invalidate_events(worker)
    worker.enqueue("sync")
    return _back(request, ok="Recording switched " + ("on" if record else "off") + " for that meeting.", path=_safe_path(form.get("back"), "/meetings?tab=upcoming"))


@app.get("/jobs")
def jobs(request: Request) -> list[dict[str, Any]]:
    """Every job with its full state, Drive links included: founders only."""
    _founder(request)
    rows = request.app.state.worker.jobs.recent()
    for r in rows:
        r["state"].pop("transcript_lines", None)
        r["state"].pop("notes_md", None)
        r["state"].pop("transcript_raw", None)
    return rows

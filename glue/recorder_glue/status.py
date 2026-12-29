"""One page that answers "will the recorder work for the next meeting?" by exercising every dependency for real: Attendee's API and containers, the calendar connection, Google (Drive, Docs template, YouTube channel), the transcription and notes models, disk space, and the bots scheduled for the next 24 hours. Served at /status, behind Cloudflare Access."""
from __future__ import annotations

import concurrent.futures
import html
import shutil
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from .canary import is_canary_bot, is_canary_event

CheckFn = Callable[[], dict[str, Any]]
IST = timezone(timedelta(hours=5, minutes=30))
CRITICAL = ("attendee_api", "attendee_containers", "calendar", "google", "ai_models", "disk", "canary", "stuck_post_processing")
EXPECTED_CONTAINERS = ("attendee-app", "attendee-worker", "attendee-scheduler", "transcriber", "postgres", "redis", "caddy")


def ok(detail: str, **extra: Any) -> dict[str, Any]:
    return {"ok": True, "detail": detail, **extra}


def fail(detail: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "detail": detail, **extra}


def docker_containers(socket_path: str) -> list[dict[str, str]]:
    """Name, state and uptime of every container on the VM, read over the Docker socket."""
    with httpx.Client(transport=httpx.HTTPTransport(uds=socket_path), base_url="http://docker", timeout=10) as c:
        rows = c.get("/containers/json", params={"all": "true"}).json()
    return [{"name": (r.get("Names") or ["?"])[0].lstrip("/"), "state": r.get("State", ""), "status": r.get("Status", "")} for r in rows]


def check_containers(containers: list[dict[str, str]]) -> dict[str, Any]:
    missing = []
    for want in EXPECTED_CONTAINERS:
        match = [c for c in containers if want in c["name"]]
        if not match or match[0]["state"] != "running":
            missing.append(f"{want}: {match[0]['status'] if match else 'not found'}")
    if missing:
        return fail("not running: " + "; ".join(missing))
    worker = next(c for c in containers if "attendee-worker" in c["name"])
    return ok(f"all {len(EXPECTED_CONTAINERS)} containers running, worker {worker['status'].lower()}")


def _ist(iso: str | None) -> str:
    try:
        return datetime.fromisoformat((iso or "").replace("Z", "+00:00")).astimezone(IST).strftime("%d %b %Y %H:%M IST")
    except ValueError:
        return "never"


def check_calendar(cal: dict[str, Any]) -> dict[str, Any]:
    state = cal.get("state")
    synced = _ist(cal.get("last_successful_sync_at"))
    if state != "connected":
        return fail(f"state {state}, failure: {cal.get('connection_failure_data')}")
    return ok(f"connected, last sync {synced}")


def check_upcoming(events: list[dict[str, Any]], recorder_email: str, now: datetime, canary_ids: frozenset[str] = frozenset(), no_rec_tag: str = "[no-rec]") -> dict[str, Any]:
    """Every meeting in the next 24 hours that the recorder was invited to, and whether a bot is lined up for it."""
    rows = []
    problems = 0
    for ev in events:
        try:
            start = datetime.fromisoformat(ev.get("start_time", "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if not (now - timedelta(hours=1) <= start <= now + timedelta(hours=24)) or ev.get("is_deleted") or is_canary_event(ev, canary_ids, no_rec_tag):
            continue
        invited = any((a.get("email") or "").lower() == recorder_email for a in ev.get("attendees") or [])
        bots = [b.get("state") for b in ev.get("bots") or []]
        live = [s for s in bots if s in ("scheduled", "staged", "joining", "joined_not_recording", "joined_recording", "waiting_room")]
        if not invited:
            continue
        if live:
            status = "bot " + live[0]
        elif start <= now:
            status = "finished" if bots else "no bot was sent"
        elif not ev.get("meeting_url"):
            status = "no bot (no Meet link)"
        else:
            status = "NO BOT"
            problems += 1
        rows.append(f"{start.astimezone(IST).strftime('%d %b %H:%M')} {ev.get('name') or '(untitled)'}: {status}")
    if not rows:
        return ok("no meetings with the recorder invited in the next 24 hours", rows=[])
    return (fail if problems else ok)(f"{len(rows)} meeting(s); {problems} without a bot", rows=rows)


MODELS_ASKED_EVERY_S = 600  # the page checks every minute; a real question to each model that often would only add cost
_models_ok: dict[tuple[str, ...], float] = {}


def check_models(ask: Callable[[str], Any], *models: str, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Puts a one-token question to each model, the only test that proves the instance role may use it. A good answer is remembered for MODELS_ASKED_EVERY_S; a failure is asked again every time."""
    names = " and ".join(m.rsplit("/", 1)[-1] for m in models)
    asked = _models_ok.get(models)
    if asked is None or clock() - asked >= MODELS_ASKED_EVERY_S:
        for m in models:
            try:
                ask(m)
            except Exception as e:  # noqa: BLE001
                _models_ok.pop(models, None)
                return fail(f"Bedrock refused {m.rsplit('/', 1)[-1]}: {str(e)[:200]}")
        _models_ok[models] = clock()
    return ok(f"{names} answer")


def check_disk(path: str, min_free_gb: float = 5.0) -> dict[str, Any]:
    u = shutil.disk_usage(path)
    free_gb = u.free / 1e9
    return (ok if free_gb >= min_free_gb else fail)(f"{free_gb:.1f} GB free of {u.total / 1e9:.0f} GB")


def check_recent_jobs(jobs: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    failed = 0
    for j in jobs[:5]:
        title = (j.get("state") or {}).get("meta", {}).get("title", j.get("bot_id"))
        rows.append(f"{j.get('status')}: {title}" + (f" ({j.get('last_error')[:80]})" if j.get("last_error") else ""))
        failed += j.get("status") == "failed"
    return (fail if failed else ok)(f"{failed} failed among the last {len(rows)}", rows=rows)


def check_gmail_watch(watcher: Any) -> dict[str, Any]:
    """The Meet "Add people" email watcher: off, waiting for its first read, reading, or paused because the token lacks gmail.readonly."""
    if watcher is None:
        return ok("switched off (GMAIL_INVITE_WATCH=false)")
    if getattr(watcher, "scope_error", None):
        return fail(f"paused: {watcher.scope_error}; invites sent from Meet's Add people are not acted on")
    last = getattr(watcher, "last_read_at", None)
    return ok(f"reading recorder@'s inbox every minute, last read {last.astimezone(IST).strftime('%H:%M IST')}" if last else "on, first read within a minute of start-up")


def check_last_recording(jobs: list[dict[str, Any]], events: list[dict[str, Any]] | None, now: datetime, canary_ids: frozenset[str] = frozenset(), no_rec_tag: str = "[no-rec]") -> dict[str, Any]:
    """The newest bot (not an upload, not a daily check) that recorded a meeting someone joined, from the job listing already cached for the pages; pass deleted recordings too (JobStore.listing(include_deleted=True)), since a recording someone deleted still shows the bot worked. A warning when none recorded in the last 24 hours although the calendar (the cached events, no new call) had a meeting with a bot in that window that ended at least 30 minutes ago. A meeting counts when someone was seen in the call and it was not skipped."""
    best, best_t = None, None
    for j in jobs:
        st = j.get("state") or {}
        if st.get("source") == "upload" or str(j.get("bot_id", "")).startswith("up_"):
            continue
        if not st.get("attended") or st.get("skipped"):
            continue
        meta = st.get("meta") or {}
        try:
            t = datetime.fromisoformat((meta.get("start_time") or j.get("created_at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if t > now:
            continue
        if best_t is None or t > best_t:
            best, best_t = j, t
    expected = []
    for ev in events or []:
        try:
            start = datetime.fromisoformat((ev.get("start_time") or "").replace("Z", "+00:00"))
            end = datetime.fromisoformat((ev.get("end_time") or "").replace("Z", "+00:00")) if ev.get("end_time") else start + timedelta(minutes=30)
        except ValueError:
            continue
        if ev.get("is_deleted") or not ev.get("bots") or is_canary_event(ev, canary_ids, no_rec_tag):
            continue
        if now - timedelta(hours=24) <= start and end <= now - timedelta(minutes=30):
            expected.append(ev)
    recent = best_t is not None and now - best_t <= timedelta(hours=24)
    if best is None:
        detail = "no bot has recorded a meeting yet"
    else:
        title = ((best.get("state") or {}).get("meta") or {}).get("title") or best["bot_id"]
        ago = now - best_t
        hours = int(ago.total_seconds() // 3600)
        detail = f"{title}, {best_t.astimezone(IST).strftime('%d %b %H:%M IST')} ({'under an hour' if hours < 1 else f'{hours} h' if hours < 48 else f'{hours // 24} days'} ago)"
    if not recent and expected:
        return fail(f"{detail}; but {len(expected)} meeting(s) with a bot in the last 24 hours produced no recording", rows=[f"{datetime.fromisoformat(e['start_time'].replace('Z', '+00:00')).astimezone(IST).strftime('%d %b %H:%M')} {e.get('name') or '(untitled)'}: {', '.join(b.get('state') or '?' for b in e.get('bots') or [])}" for e in expected[:5]])
    return ok(detail)


def check_needs_bot(pending: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Meetings whose recorder could not be created (JobStore.needs_bot); every calendar sync retries them, so this clears itself once Attendee accepts the bot."""
    if not pending:
        return ok("every meeting that wants a recorder has one")
    return fail(f"{len(pending)} meeting(s) waiting for a recorder; every calendar sync retries them", rows=[f"{v['title'] or eid}: {v['reason']}" for eid, v in pending.items()])


STUCK_AFTER = timedelta(hours=1)


def _parse(iso: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else None
    except ValueError:
        return None


def check_stuck_post_processing(bots: list[dict[str, Any]], now: datetime, stuck_after: timedelta = STUCK_AFTER) -> dict[str, Any]:
    """Bots (not the daily check) still in Attendee's post_processing more than an hour after their last event: the bot process died before it reported post_processing_completed, so the recording never reaches the site (21 Dec 2026: Attendee's cleanup watchdog killed a bot waiting on a slow transcript). The age runs from the newest event Attendee lists for the bot (the bot list carries events); a bot without events is skipped, since its join time would flag every long meeting the moment it ends."""
    rows = []
    for b in bots:
        if b.get("state") != "post_processing" or is_canary_bot(b):
            continue
        times = [t for t in (_parse(e.get("created_at")) for e in b.get("events") or []) if t]
        since = max(times) if times else None
        if since is None or now - since < stuck_after:
            continue
        hours = (now - since).total_seconds() / 3600
        rows.append(f"{(b.get('metadata') or {}).get('title') or b.get('id')} ({b.get('id')}): post-processing for {hours:.1f} h since {_ist(since.isoformat())}")
    if not rows:
        return ok("no bot stuck in post-processing")
    return fail(f"{len(rows)} bot(s) stuck in post-processing for over {stuck_after.total_seconds() / 3600:.0f} h; their recordings will not reach the site by themselves", rows=rows)


def run_checks(deps: dict[str, CheckFn], timeout: float = 25.0) -> dict[str, dict[str, Any]]:
    """Runs every check in parallel; a check that raises or hangs becomes a failure with the reason."""
    out: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(deps) or 1) as pool:
        futures = {name: pool.submit(fn) for name, fn in deps.items()}
        for name, fut in futures.items():
            try:
                out[name] = fut.result(timeout=timeout)
            except concurrent.futures.TimeoutError:
                out[name] = fail(f"no answer within {timeout:.0f}s")
            except Exception as e:  # noqa: BLE001
                out[name] = fail(f"{type(e).__name__}: {str(e)[:200]}")
    return out


LABELS = {
    "attendee_api": "Attendee API (bot platform)",
    "attendee_containers": "Attendee containers on the VM",
    "calendar": "recorder@ calendar connection",
    "upcoming": "Meetings in the next 24 hours",
    "google": "Google: Drive folder, Doc template, YouTube channel",
    "ai_models": "Transcription and notes models",
    "disk": "VM disk",
    "recent_jobs": "Recent recordings",
    "recording_now": "Recording right now",
    "gmail_invites": "Meet email invites (Add people)",
    "needs_bot": "Recorders waiting to be re-sent",
    "disk_usage": "VM disk use",
    "canary": "Daily Meet check",
    "last_recording": "Last bot that recorded",
    "stuck_post_processing": "Bots stuck after the call",
}


# One-phrase names for the verdict line, where the full label's own colon would read as a second label.
SHORT_LABELS = {"canary": "daily Meet check", "attendee_api": "Attendee API", "attendee_containers": "Attendee containers", "calendar": "calendar connection", "google": "Google (Drive, Docs, YouTube)", "ai_models": "AI models", "disk": "VM disk", "stuck_post_processing": "bots stuck after the call"}

RECOVERY = {
    "attendee_api": "On the VM: `docker compose logs attendee-app` and `docker compose up -d attendee-app`.",
    "attendee_containers": "On the VM: `cd /opt/meeting-recorder/hiredue-meeting-recorder && docker compose up -d`, then reload this page.",
    "calendar": "Reconnect recorder@'s calendar: run `scripts/connect_calendar.py` from hiredue-dev, then redeploy the glue.",
    "needs_bot": "Usually clears at the next calendar sync. If it stays, check the Attendee API row and `docker compose logs attendee-app`, then switch the meeting off and on again on the Upcoming tab to force a fresh sync.",
    "google": "Mint the account token again: `scripts/google_oauth_bootstrap.py` signed in as recorder@, then `scripts/render-env.sh` and redeploy the glue.",
    "ai_models": "Check that the EC2 instance role may call bedrock:InvokeModel on NOTES_MODEL and TRANSCRIPTION_MODEL (.env.glue), and that both ids exist in AWS_REGION.",
    "disk": "On the VM: `docker image prune` and delete MP4s older than three days from the glue's work directory.",
    "upcoming": "Open the invite: add recorder@hiredue.com, make sure it has a Google Meet link, and switch recording on in the Meetings page.",
    "recent_jobs": "Open Meetings, find the failed row and press Retry; it reruns from the failed step.",
    "recording_now": "Informational.",
    "disk_usage": "Above 80% the VM is filling up; above 90% recordings and uploads may fail. On the VM: `docker image prune`, `docker builder prune`, and delete MP4s older than three days from the glue's work directory.",
    "canary": "A bot sent into a fresh Meet call did not start recording, so real meetings are probably failing too. Check Attendee upstream (github.com/attendee-labs/attendee, bots/google_meet_bot_adapter) for a Google Meet fix, bump ATTENDEE_COMMIT, make sure patches/ still apply, deploy outside meeting hours, then press Run check now.",
    "last_recording": "Open the Attendee bots for those meetings (state and events) and compare with the Daily Meet check row; if bots join but never record, Google Meet may have changed again.",
    "stuck_post_processing": "Do NOT restart attendee-worker while a re-run of that bot is alive (its shutdown used to upload an empty file over the recording; patch 0005 now refuses both). Check the bot's transcript is complete (GET /api/v1/bots/<id>/transcript), then finish it in the worker: `docker compose exec -T attendee-worker python manage.py shell -c \"from bots.models import Bot, BotEventManager, BotEventTypes; BotEventManager.create_event(bot=Bot.objects.get(object_id='<id>'), event_type=BotEventTypes.POST_PROCESSING_COMPLETED)\"`. Attendee then sends post_processing_completed and the site builds the recording.",
    "gmail_invites": "Re-run scripts/google_oauth_bootstrap.py and sign in as recorder@ (it asks for gmail.readonly), then `scripts/render-env.sh` and redeploy the glue.",
}


def is_critical(name: str, check: dict[str, Any]) -> bool:
    """A failed check counts against "ready" when its name is in CRITICAL and it did not mark itself a warning ('warn': the daily check before its first run, or switched off)."""
    return name in CRITICAL and not check.get("warn")


def summarize(checks: dict[str, dict[str, Any]], now: datetime) -> dict[str, Any]:
    critical_failed = [n for n in CRITICAL if n in checks and not checks[n]["ok"] and is_critical(n, checks[n])]
    warnings = [n for n, c in checks.items() if not c["ok"] and not is_critical(n, c)]
    for name, c in checks.items():
        if not c["ok"]:
            c["fix"] = RECOVERY.get(name, "")
    failed_labels = ", ".join(SHORT_LABELS.get(n, LABELS.get(n, n)) for n in critical_failed)
    return {"ready": not critical_failed, "verdict": "READY" if not critical_failed else "NOT READY: " + failed_labels, "failed": [SHORT_LABELS.get(n, LABELS.get(n, n)) for n in critical_failed], "warnings": warnings, "checked_at": now.astimezone(IST).strftime("%d %b %Y %H:%M:%S IST"), "checks": checks}




def render_html(summary: dict[str, Any]) -> str:
    colour = "#1a7f37" if summary["ready"] else "#b42318"
    rows = []
    for name, c in summary["checks"].items():
        mark = "✔" if c["ok"] else ("⚠" if name not in CRITICAL else "✘")
        tone = "#1a7f37" if c["ok"] else ("#9a6700" if name not in CRITICAL else "#b42318")
        sub = "".join(f"<div class='sub'>{html.escape(r)}</div>" for r in c.get("rows") or [])
        rows.append(f"<tr><td style='color:{tone};font-size:20px'>{mark}</td><td><b>{html.escape(LABELS.get(name, name))}</b><div>{html.escape(c['detail'])}</div>{sub}</td></tr>")
    return f"""<!doctype html><html><head><meta charset='utf-8'><meta http-equiv='refresh' content='60'><title>Meeting recorder status</title>
<style>body{{font-family:Arial,sans-serif;max-width:860px;margin:32px auto;padding:0 16px;color:#111}}h1{{font-size:22px}} .verdict{{font-size:28px;font-weight:bold;color:{colour}}} table{{border-collapse:collapse;width:100%}} td{{padding:10px 8px;border-top:1px solid #ddd;vertical-align:top}} .sub{{color:#555;font-size:14px;margin-top:2px}} .meta{{color:#666;font-size:13px}}</style></head>
<body><h1>Meeting recorder</h1><div class='verdict'>{html.escape(summary['verdict'])}</div><div class='meta'>Checked {html.escape(summary['checked_at'])}. Every line is a live check, not a cached value. Page refreshes every minute.</div>
<table>{''.join(rows)}</table>
<p class='meta'>A meeting is recorded when recorder@hiredue.com is on the invite, the invite has a Google Meet link, and the title does not contain [no-rec]. The bot joins at the start time and waits for the first person, but Google Meet drops a lone participant after about 12 minutes, so the first person should join within 10 minutes of the start.</p></body></html>"""

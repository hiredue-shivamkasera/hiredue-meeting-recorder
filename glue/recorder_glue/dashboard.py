"""What the dashboard shows and does. Reads: the glue's job store (finished recordings), Attendee's calendar events (upcoming) and active bots. Writes: per-meeting record switches, ad-hoc bots, calendar events on recorder@'s calendar. Every list is filtered to what the signed-in person was invited to, unless they are an admin."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .access import can_manage_recording, can_see, can_view_recording
from .calendar_sync import NO_HIREDUE_PERSON, event_key, has_domain_person
from .pipeline import event_people, pretty_name

IST = timezone(timedelta(hours=5, minutes=30))
LIVE_STATES = ("scheduled", "staged", "joining", "waiting_room", "joined_not_recording", "joined_recording", "joined_recording_paused")
IN_CALL_STATES = ("joining", "waiting_room", "joined_not_recording", "joined_recording", "joined_recording_paused", "leaving")


def _ist(iso: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((iso or "").replace("Z", "+00:00")).astimezone(IST)
    except ValueError:
        return None


def _short_date(ymd: str) -> str:
    """2026-10-16 -> Fri 16 Oct 2026, the same shape the upcoming rows use."""
    try:
        d = datetime.strptime(ymd, "%Y-%m-%d")
        return f"{d.strftime('%a')} {d.day} {d.strftime('%b %Y')}"
    except ValueError:
        return ymd


def has_video_file(st: dict[str, Any]) -> bool:
    """False only when the glue knows there is no playable MP4: Attendee had no file, or the thumbnailer found the blob missing or empty (video_missing). Recordings from before v2 have no blob_name yet and may well have one; the stream route finds out on first play."""
    if st.get("video_missing"):
        return False
    return bool(st.get("blob_name")) or "blob_name" not in st


def youtube_url(st: dict[str, Any]) -> str:
    """The YouTube link, only once YouTube reported the upload processed (before that it plays an error) and never after YouTube took it down (youtube_removed)."""
    return f"https://youtu.be/{st['video_id']}" if st.get("video_id") and st.get("video_confirmed") and not st.get("youtube_removed") else ""


def thumb_url(bot_id: str, st: dict[str, Any]) -> str | None:
    """The thumbnail route, with the time it was made as ?v= so a remade thumbnail is not served from the browser's cache. None until one exists."""
    return f"/r/{bot_id}/thumb.jpg?v={st.get('thumb_v') or 0}" if st.get("thumb") else None


STRIP_KEYS = ("interval_s", "cols", "rows", "count", "tile_w", "tile_h")


def strip_info(bot_id: str, st: dict[str, Any]) -> dict[str, Any] | None:
    """The filmstrip's layout for the watch page's timeline (thumbs.strip_plan) plus its URL; None until one exists."""
    strip = st.get("strip")
    if not strip:
        return None
    return {**{k: strip[k] for k in STRIP_KEYS}, "url": f"/r/{bot_id}/strip.jpg?v={st.get('thumb_v') or 0}"}


def recorded_meetings(jobs: list[dict[str, Any]], user: str, admins: tuple[str, ...], email_domain: str = "hiredue.com", grants: dict[str, set[str]] | None = None) -> list[dict[str, Any]]:
    """Finished and in-flight recordings the user may see (founders, HireDue invitees, people added on the Access panel), newest first. grants is JobStore.all_viewers()."""
    out = []
    for j in jobs:
        st = j.get("state") or {}
        meta = st.get("meta") or {}
        people = [p["email"] for p in (st.get("event") or {}).get("people", [])]
        if not can_view_recording(user, st, (grants or {}).get(j["bot_id"], set()), admins, email_domain):
            continue
        if st.get("skipped"):
            continue
        out.append({
            "bot_id": j["bot_id"],
            "title": meta.get("title") or j["bot_id"],
            "date": meta.get("date") or (j.get("created_at") or "")[:10],
            "date_label": _short_date(meta.get("date") or (j.get("created_at") or "")[:10]),
            "people": ", ".join(pretty_name(e) for e in people) or "—",
            "attended": ", ".join(st.get("attended") or []),
            # Who was in the call when Meet said so, else who was invited: the names a card shows.
            "people_names": list(st.get("attended") or []) or [(p.get("name") or pretty_name(p["email"])) for p in (st.get("event") or {}).get("people", [])],
            "doc": (st.get("doc") or {}).get("link", ""),
            "video": youtube_url(st),
            "youtube_removed": bool(st.get("youtube_removed")),
            "status": j.get("status", ""),
            "error": (j.get("last_error") or "")[:160],
            "meeting_url": meta.get("meeting_url", ""),
            "emailed": st.get("emailed_text"),
            "has_notes": bool(st.get("notes_md")),
            "duration_s": st.get("duration_s"),
            "series_id": st.get("series_id") or "",
            "has_video_file": has_video_file(st),
            "thumb_url": thumb_url(j["bot_id"], st),
            "can_manage": can_manage_recording(user, st, admins, email_domain),
            "start_time": meta.get("start_time") or "",
            "created_at": j.get("created_at") or "",
            "drive": (st.get("drive_file") or {}).get("link", "") if (st.get("drive_file") or {}).get("public") else "",
        })
    return out


def recording_detail(job: dict[str, Any], *, can_manage: bool, viewers: list[dict[str, Any]], folders: list[dict[str, Any]], series: list[dict[str, Any]]) -> dict[str, Any]:
    """Everything the watch page shows for one recording. folders is FolderStore.folders_of (each with its path from the top level, for one breadcrumb per folder); 'folder' keeps the first of them for pages that show one. series is recorded_meetings rows (already filtered to what the viewer can see) from the same recurring meeting, this one excluded."""
    st = job.get("state") or {}
    meta = st.get("meta") or {}
    bot_id = job["bot_id"]
    return {
        "bot_id": bot_id,
        "status": job.get("status", ""),
        "error": job.get("last_error") or "",
        "meta": {"title": meta.get("title") or bot_id, "date": meta.get("date", ""), "date_label": _short_date(meta.get("date", "")), "start_time": meta.get("start_time", ""), "meeting_url": meta.get("meeting_url", "")},
        "duration_s": st.get("duration_s"),
        "attended": st.get("attended") or [],
        "people": (st.get("event") or {}).get("people", []),
        "organizer": st.get("organizer", ""),
        "series_id": st.get("series_id") or "",
        "skipped": st.get("skipped") or "",
        "notes_md": st.get("notes_md") or "",
        "transcript_lines": st.get("transcript_lines") or [],
        "links": {
            "stream": f"/r/{bot_id}/stream",
            "download": f"/r/{bot_id}/download",
            "youtube": youtube_url(st),
            "doc": (st.get("doc") or {}).get("link", ""),
            "drive": (st.get("drive_file") or {}).get("link", "") if (st.get("drive_file") or {}).get("public") else "",
            "meet": meta.get("meeting_url", ""),
            "calendar": (st.get("event") or {}).get("calendar_link", ""),
        },
        "has_video_file": has_video_file(st),
        "video_missing": bool(st.get("video_missing")),
        "youtube_url": youtube_url(st) or None,
        "youtube_removed": bool(st.get("youtube_removed")),
        "youtube_removed_reason": (st.get("youtube_removed") or {}).get("reason", ""),
        "thumb_url": thumb_url(bot_id, st),
        "strip": strip_info(bot_id, st),
        "actions": {name: (st.get("actions") or {}).get(name) or {"status": ""} for name in ("youtube", "doc", "drive_share")},
        "access": {"can_manage": can_manage, "viewers": viewers},
        "folder": {"id": folders[0]["id"], "name": folders[0]["name"]} if folders else None,
        "folders": folders,
        "series": series,
        "emailed": st.get("emailed_text"),
    }


def upcoming_meetings(events: list[dict[str, Any]], user: str, admins: tuple[str, ...], recorder_email: str, overrides: dict[str, bool], now: datetime, days: int = 7, email_domain: str = "hiredue.com") -> list[dict[str, Any]]:
    """Calendar events with the recorder invited, from one hour ago to `days` ahead, with the bot's state and the record switch."""
    out = []
    for ev in events:
        start = _ist(ev.get("start_time"))
        if start is None or ev.get("is_deleted"):
            continue
        if not (now.astimezone(IST) - timedelta(hours=1) <= start <= now.astimezone(IST) + timedelta(days=days)):
            continue
        people = event_people(ev, recorder_email)["people"]
        if not can_see(user, [p["email"] for p in people], admins):
            continue
        invited = any((a.get("email") or "").lower() == recorder_email for a in ev.get("attendees") or []) or (((ev.get("raw") or {}).get("organizer") or {}).get("email", "").lower() == recorder_email)
        states = [b.get("state") for b in ev.get("bots") or []]
        live = [s for s in states if s in LIVE_STATES]
        key = event_key(ev)
        record = overrides.get(key, True)
        hiredue = has_domain_person(ev, recorder_email, email_domain)
        if not invited:
            why = "recorder not invited"
        elif not hiredue:
            why = NO_HIREDUE_PERSON
        elif not ev.get("meeting_url"):
            why = "no Google Meet link"
        elif not record:
            why = "switched off"
        elif live:
            why = "bot " + live[0].replace("_", " ")
        elif start <= now.astimezone(IST):
            why = "finished" if states else "no bot was sent"
        else:
            why = "waiting for sync"
        out.append({
            "key": key,
            "title": ev.get("name") or "(untitled)",
            "when": start.strftime("%a %d %b, %H:%M"),
            "start_sort": start.isoformat(),
            "people": ", ".join(p["name"] for p in people) or "—",
            "meeting_url": ev.get("meeting_url") or "",
            "calendar_link": (ev.get("raw") or {}).get("htmlLink", ""),
            "will_record": bool(invited and hiredue and ev.get("meeting_url") and record),
            "record_switch": record,
            "can_toggle": bool(invited and hiredue and ev.get("meeting_url")) and start > now.astimezone(IST),
            "series_id": (ev.get("raw") or {}).get("recurringEventId") or "",
            "event_id": ev.get("id") or "",
            "why": why,
        })
    return sorted(out, key=lambda m: m["start_sort"])


def _cadence(starts: list[datetime]) -> str:
    """Names the repeat from the gap between the first two occurrences, because Google puts the RRULE only on the series, not on the occurrences Attendee syncs."""
    if len(starts) < 2:
        return "repeats"
    days = round((starts[1] - starts[0]).total_seconds() / 86400)
    return {1: "daily", 7: "weekly", 14: "every 2 weeks"}.get(days, "monthly" if 28 <= days <= 31 else "repeats")


def group_series(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Upcoming rows (sorted by start) with each recurring series folded into its next occurrence. That row gains 'more' (later occurrences in the list), 'occurrences' (those rows) and 'cadence'; one-off meetings get more=0."""
    out: list[dict[str, Any]] = []
    heads: dict[str, dict[str, Any]] = {}
    for r in rows:
        sid = r.get("series_id") or ""
        if sid and sid in heads:
            heads[sid]["occurrences"].append(r)
            heads[sid]["more"] += 1
            continue
        head = {**r, "more": 0, "occurrences": [], "cadence": ""}
        if sid:
            heads[sid] = head
        out.append(head)
    for head in heads.values():
        head["cadence"] = _cadence([datetime.fromisoformat(x["start_sort"]) for x in [head, *head["occurrences"]]])
    return out


def calendar_items(jobs: list[dict[str, Any]], events: list[dict[str, Any]], user: str, admins: tuple[str, ...], recorder_email: str, start: date, end: date, now: datetime, include_scheduled: bool = False, email_domain: str = "hiredue.com", grants: dict[str, set[str]] | None = None) -> list[dict[str, Any]]:
    """Blocks for the calendar page between start (inclusive) and end (exclusive), IST dates, sorted by start. By default only calls the recorder actually recorded with someone present. include_scheduled adds calendar events with the recorder invited: 'scheduled' if not over yet, 'missed' if over with no recording."""
    items: list[dict[str, Any]] = []
    recorded_events: set[str] = set()
    for j in jobs:
        st = j.get("state") or {}
        meta = st.get("meta") or {}
        if not st.get("attended") or st.get("skipped"):
            continue
        if not can_view_recording(user, st, (grants or {}).get(j["bot_id"], set()), admins, email_domain):
            continue
        if meta.get("event_id"):
            recorded_events.add(meta["event_id"])
        # Jobs from before v2 have no start_time; the job row's created_at is when processing began, right after the call ended.
        t0 = _ist(meta.get("start_time") or j.get("created_at"))
        if t0 is None or not (start <= t0.date() < end):
            continue
        items.append({"kind": "recorded", "title": meta.get("title") or j["bot_id"], "start": t0.isoformat(), "end": (t0 + timedelta(seconds=st.get("duration_s") or 1800)).isoformat(), "duration_known": bool(st.get("duration_s")), "bot_id": j["bot_id"], "url": f"/r/{j['bot_id']}", "series_id": st.get("series_id") or "", "why": ""})
    if include_scheduled:
        for ev in events:
            t0, t1 = _ist(ev.get("start_time")), _ist(ev.get("end_time"))
            if t0 is None or ev.get("is_deleted") or ev.get("id") in recorded_events or not (start <= t0.date() < end):
                continue
            people = event_people(ev, recorder_email)["people"]
            if not can_see(user, [p["email"] for p in people], admins):
                continue
            invited = any((a.get("email") or "").lower() == recorder_email for a in ev.get("attendees") or []) or (((ev.get("raw") or {}).get("organizer") or {}).get("email", "").lower() == recorder_email)
            if not invited:
                continue
            t1 = t1 or t0 + timedelta(minutes=30)
            over = t1 <= now.astimezone(IST)
            items.append({"kind": "missed" if over else "scheduled", "title": ev.get("name") or "(untitled)", "start": t0.isoformat(), "end": t1.isoformat(), "duration_known": True, "bot_id": "", "url": "", "event_id": ev.get("id") or "", "meeting_url": ev.get("meeting_url") or "", "series_id": (ev.get("raw") or {}).get("recurringEventId") or "", "why": "no recording" if over else ""})
    return sorted(items, key=lambda i: i["start"])


def relative(iso: str | None, now: datetime) -> str:
    """'35 min ago', '2 h ago', '3 d ago'."""
    try:
        t = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return ""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    s = max(0, int((now - t).total_seconds()))
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def last_recording(jobs: list[dict[str, Any]], user: str, admins: tuple[str, ...], now: datetime, email_domain: str = "hiredue.com", grants: dict[str, set[str]] | None = None) -> dict[str, Any] | None:
    """The most recent recording the user may see, with a one-line verdict on what exists for it. Notes are automatic; video, Doc and Drive link only exist once someone asked for them."""
    for m in recorded_meetings(jobs, user, admins, email_domain, grants):
        row = next(j for j in jobs if j["bot_id"] == m["bot_id"])
        st = row.get("state") or {}
        if m["status"] == "done":
            parts = [p for p, ok in (("notes", st.get("notes_md")), ("YouTube", youtube_url(st)), ("Doc", st.get("doc")), ("Drive link", st.get("drive_file"))) if ok]
            verdict, lit = "delivered: " + ", ".join(parts) if parts else "delivered", False
        elif m["status"] == "failed":
            verdict, lit = "FAILED: " + (m["error"] or "see Health"), True
        else:
            verdict, lit = m["status"].replace("_", " "), False
        return {**m, "ago": relative(row.get("updated_at"), now), "verdict": verdict, "lit": lit}
    return None


STATUS_FILTERS = ("all", "upcoming", "delivered", "failed", "in_progress", "skipped")
RANGE_FILTERS = {"7": 7, "30": 30, "90": 90, "all": None}


def all_meetings(recorded: list[dict[str, Any]], upcoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One list for the Meetings page: upcoming first (soonest first), then recordings newest first. Each row carries `kind` and a `status_key` the filters understand."""
    rows = []
    for m in upcoming:
        rows.append({**m, "kind": "upcoming", "status_key": "upcoming", "date": m["start_sort"][:10], "date_label": m["when"], "sort": "1" + m["start_sort"]})
    for m in recorded:
        key = {"done": "delivered", "failed": "failed"}.get(m["status"], "in_progress")
        rows.append({**m, "kind": "recorded", "status_key": key, "sort": "0" + (m.get("date") or "")})
    rows.sort(key=lambda r: r["sort"], reverse=True)
    # upcoming block (sort starts with "1") lands first, soonest first inside it
    up = sorted([r for r in rows if r["kind"] == "upcoming"], key=lambda r: r["sort"])
    rec = [r for r in rows if r["kind"] == "recorded"]
    return up + rec


def filter_meetings(rows: list[dict[str, Any]], q: str = "", status: str = "all", days: str = "all", person: str = "", now: datetime | None = None) -> list[dict[str, Any]]:
    """q matches title, people and date; status is one of STATUS_FILTERS; days limits to the last N days (recorded) and next N days (upcoming); person matches a name or email fragment."""
    now = now or datetime.now(timezone.utc)
    q = (q or "").strip().lower()
    person = (person or "").strip().lower()
    limit = RANGE_FILTERS.get(days, None)
    out = []
    for r in rows:
        hay = " ".join(str(r.get(k, "")) for k in ("title", "people", "attended", "date", "date_label")).lower()
        if q and q not in hay:
            continue
        if status != "all" and r["status_key"] != status:
            continue
        if person and person not in " ".join(str(r.get(k, "")) for k in ("people", "attended")).lower():
            continue
        if limit is not None:
            try:
                d = datetime.strptime(r["date"], "%Y-%m-%d").replace(tzinfo=IST)
            except ValueError:
                d = now
            if abs((d.date() - now.astimezone(IST).date()).days) > limit:
                continue
        out.append(r)
    return out


def happening_now(bots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"title": (b.get("metadata") or {}).get("title") or b.get("id"), "state": (b.get("state") or "").replace("_", " "), "meeting_url": b.get("meeting_url", "")} for b in bots if b.get("state") in IN_CALL_STATES]


MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")


def record_now_request(meeting_url: str, user: str, bot_name: str, transcription_model: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The bot request for an ad-hoc recording and the state the job starts with, so the Doc is shared with whoever pressed the button."""
    m = MEET_RE.search(meeting_url or "")
    if not m:
        raise ValueError("That is not a Google Meet link (expected https://meet.google.com/xxx-xxxx-xxx)")
    url = m.group(0)
    stamp = datetime.now(timezone.utc)
    title = f"Ad-hoc recording {stamp.astimezone(IST).strftime('%d %b %H:%M')}"
    req = {
        "meeting_url": url,
        "bot_name": bot_name,
        "deduplication_key": f"adhoc:{url}:{stamp.strftime('%Y%m%d%H%M')}",
        "metadata": {"title": title, "start_time": stamp.isoformat(), "requested_by": user},
        "recording_settings": {"format": "mp4", "view": "speaker_view"},
        "transcription_settings": {"openai": {"model": transcription_model}},
        "google_meet_settings": {"use_login": True, "login_mode": "always"},
        "automatic_leave_settings": {"only_participant_in_meeting_timeout_seconds": 600, "waiting_room_timeout_seconds": 600, "silence_timeout_seconds": 1800, "silence_activate_after_seconds": 1800},
    }
    seed = {"event": {"people": [{"email": user, "name": pretty_name(user)}], "calendar_link": "", "agenda": f"Ad-hoc recording started from the dashboard by {pretty_name(user)}."}}
    return req, seed


GUEST_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def schedule_request(form: dict[str, Any], user: str, recorder_email: str, now: datetime | None = None) -> dict[str, Any]:
    """Validates the schedule form (dashboard) or the calendar's New meeting dialog. Takes title; either start ('YYYY-MM-DDTHH:MM', India time, as a datetime-local input sends it) or date + time; duration or minutes (default 30); guests or attendees (comma, space or semicolon separated, or a JSON list); description; record. Returns kwargs for GoogleClients.create_event plus the record flag. Raises ValueError with a sentence for the person when something is wrong; with now given, a start more than five minutes ago is refused."""
    title = str(form.get("title") or "").strip()
    if not title:
        raise ValueError("Give the meeting a title")
    when = str(form.get("start") or "").strip().replace(" ", "T") or f"{form.get('date', '')}T{form.get('time', '')}"
    try:
        start = datetime.strptime(when[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=IST)
    except ValueError as e:
        raise ValueError("Pick a date and a start time") from e
    if now is not None and start < now - timedelta(minutes=5):
        raise ValueError("That start time has already passed")
    try:
        minutes = int(form.get("duration") or form.get("minutes") or 30)
    except (TypeError, ValueError) as e:
        raise ValueError("Duration must be a whole number of minutes") from e
    if not 5 <= minutes <= 480:
        raise ValueError("Duration must be between 5 minutes and 8 hours")
    guests = form.get("guests") if form.get("guests") not in (None, "") else form.get("attendees")
    text = " ".join(str(g) for g in guests) if isinstance(guests, list) else str(guests or "")
    # Every address in the text, so "Asha <asha@x.com>, b@y.com" works as well as a bare list.
    found = GUEST_EMAIL_RE.findall(text)
    if text.strip() and not found:
        raise ValueError(f"No email address in '{text.strip()[:80]}'")
    attendees = []
    for a in [user, *found]:
        a = a.strip().lower()
        if a and a != recorder_email and a not in attendees:
            attendees.append(a)
    rec = form.get("record")
    record = rec if isinstance(rec, bool) else str(rec or "").lower() in ("on", "true", "yes", "1")
    return {"summary": title, "start_iso": start.isoformat(), "end_iso": (start + timedelta(minutes=minutes)).isoformat(), "attendees": attendees, "description": str(form.get("description") or "").strip(), "record": record}

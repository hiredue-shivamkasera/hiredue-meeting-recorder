"""What happens to a recording after its bot leaves the call.

The automatic run (RecordingPipeline.run) only builds what the website shows: meeting details, who was invited and who joined, the recurring series, where the MP4 sits in Blob storage, the transcript and the notes. A job is 'done' when its notes are ready.

Everything that copies the recording out of the website is an on-demand action someone starts from the watch page (RecordingPipeline.run_action): 'youtube' uploads the video, 'doc' makes the Google Doc from the template and shares it with the invitees, 'drive_share' puts the MP4 in Drive behind an anyone-with-the-link URL, 'notes' rewrites the notes and the transcript fixes with the current Vocabulary list. Each step of each action writes its output to the job state and is skipped on rerun, so a crash mid-upload resumes instead of producing two videos, and recordings from before this split (which already carry video_id and doc) need no new work.
"""
from __future__ import annotations

import html
import logging
import os
import re
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

import httpx

from . import glossary as glossary_mod
from . import notes as notes_mod
from .attendee import AttendeeClient, is_upload_id
from .blob import blob_name_from_url, call_seconds
from .calendar_sync import invite_people
from .config import Settings
from .jobs import JobStore
from .transcript import format_lines, video_shift_seconds

log = logging.getLogger(__name__)


class Google(Protocol):
    def upload_video(self, path: str, title: str, description: str) -> str: ...
    def add_to_playlist(self, playlist_id: str, video_id: str) -> None: ...
    def ensure_folder(self, name: str, parent_id: str | None) -> str: ...
    def create_doc_from_html(self, title: str, html: str, folder_id: str) -> dict[str, str]: ...
    def share_with_domain(self, file_id: str, domain: str, role: str = "reader") -> None: ...
    def upload_file(self, path: str, name: str, folder_id: str, mimetype: str = "video/mp4") -> dict[str, str]: ...
    def share_with_anyone(self, file_id: str, role: str = "reader") -> None: ...


class NotesGenerator(Protocol):
    def __call__(self, title: str, date: str, transcript_lines: list[str]) -> str: ...


def _ist_date(iso: str | None) -> tuple[str, str]:
    """Returns (YYYY-MM-DD, YYYY-MM) in India time for naming. Falls back to now."""
    try:
        dt = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        dt = datetime.now(timezone.utc)
    from datetime import timedelta

    ist = dt.astimezone(timezone(timedelta(hours=5, minutes=30)))
    return ist.strftime("%Y-%m-%d"), ist.strftime("%Y-%m")


def human_attendees(event_attendees: list[Any], recorder_email: str, organizer: str | None = None) -> list[str]:
    """Google does not list the organizer among the attendees Attendee passes on, so the organizer comes in separately and goes first."""
    out = []
    for a in [organizer, *(event_attendees or [])]:
        email = (a.get("email") if isinstance(a, dict) else a) or ""
        email = email.lower()
        if not email or email == recorder_email or email.endswith("calendar.google.com") or email.endswith("resource.calendar.google.com"):
            continue
        if email not in out:
            out.append(email)
    return out


def event_people(event: dict[str, Any], recorder_email: str) -> dict[str, Any]:
    """Who gets the Doc and who may watch by default: calendar_sync.invite_people, with a display name for each. Also the links and agenda the Doc shows."""
    raw = event.get("raw") or {}
    people = [{"email": email, "name": name or pretty_name(email)} for email, name in invite_people(event, recorder_email)]
    return {"people": people, "calendar_link": raw.get("htmlLink", ""), "agenda": (raw.get("description") or "").strip()}


def pretty_name(email: str) -> str:
    """shivam.kasera@hiredue.com -> Shivam Kasera, for invitees Google gives no display name for."""
    return " ".join(part.capitalize() for part in re.split(r"[._-]+", email.split("@")[0]) if part)


def date_label(date: str) -> str:
    """2026-10-16 -> 16th Oct 2026, Fri, the way the team writes it."""
    try:
        d = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return date
    n = d.day
    suffix = "th" if 11 <= n <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix} {d.strftime('%b %Y, %a')}"


def notes_sections(notes_md: str) -> dict[str, str]:
    """Splits the model's Markdown on its '## ' headings; keys are lowercased heading text."""
    out: dict[str, str] = {}
    key = ""
    for line in plain_bullets(notes_md).splitlines():
        if line.startswith("## "):
            key = line[3:].strip().lower()
            out.setdefault(key, "")
            continue
        if key:
            out[key] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def plain_bullets(notes_md: str) -> str:
    """Models like to emit task-list checkboxes; Docs renders them as literal '[ ]', so strip them."""
    return re.sub(r"^(\s*[-*])\s*\[[ xX]\]\s*", r"\1 ", notes_md, flags=re.M)


def plain_video_description(date: str, watch_url: str) -> str:
    """The YouTube description while no Doc exists. The watch page needs a HireDue sign-in, so the link is useless to anyone else who gets the unlisted video."""
    return f"Recorded by the HireDue meeting recorder on {date}.\nNotes and transcript (HireDue sign-in): {watch_url}"


def video_description(title: str, doc_id: str, date: str) -> str:
    """The YouTube description. The Doc link sits alone on its line as the plain /edit URL: YouTube shortens any long URL on screen, so the line above carries the meaning and the link only has to be clickable."""
    return f"Notes and transcript: {title}\nhttps://docs.google.com/document/d/{doc_id}/edit\n\nRecorded by the HireDue meeting recorder on {date}."


def bullet_lines(section_md: str) -> str:
    """Markdown bullets -> one item per line, for a placeholder that sits in a bulleted paragraph. '(none)' when empty."""
    items = [re.sub(r"^\s*[-*]\s*", "", line).strip() for line in section_md.splitlines() if line.strip()]
    items = [i for i in items if i and i != "(none)"]
    return "\n".join(items) if items else "(none)"


def doc_values(title: str, date: str, notes_md: str, transcript_lines: list[str], people: list[dict[str, str]], event: dict[str, Any], attended: list[str] | None, youtube_url: str = "", email_domain: str = "hiredue.com", dashboard_url: str = "", meeting_url: str = "", interaction: str = "Google Meet, recorded") -> dict[str, str]:
    """What goes into each {{PLACEHOLDER}} of the template. The video link is written only when every invitee is a colleague; outside guests can read the Doc, so a meeting with guests points staff at the dashboard instead."""
    internal_only = all(p["email"].endswith("@" + email_domain) for p in people) if people else True
    sec = notes_sections(notes_md)
    attendees = ", ".join(attended or [p.get("name") or p["email"] for p in people]) or "(see calendar invite)"
    agenda = event.get("agenda") or ""
    return {
        "DATE": date_label(date),
        "TITLE": title,
        "ATTENDEES": attendees,
        "INTERACTION": interaction,
        "MEET": meeting_url or "(none)",
        "CALENDAR": event.get("calendar_link") or "(none)",
        "RECORDING": (youtube_url or dashboard_url or "(none)") if internal_only else f"HireDue staff: open it on the meetings dashboard, {dashboard_url}",
        "AGENDA": bullet_lines(agenda) if agenda else "(no agenda in the invite)",
        "NOTES": bullet_lines(sec.get("summary", "")),
        "DECISIONS": bullet_lines(sec.get("decisions", "")),
        "QUESTIONS": bullet_lines(sec.get("open questions", "")),
        "ACTIONS": bullet_lines(sec.get("action items", "")),
        "TRANSCRIPT": "\n".join(transcript_lines) if transcript_lines else "No transcript was produced.",
    }


def notes_as_text(title: str, date: str, people: list[dict[str, str]], notes_md: str, doc_link: str = "", youtube_url: str = "", meeting_url: str = "") -> str:
    """The notes as a plain-text email body: header lines, then each section as a heading with '- ' bullets, then the links."""
    sec = notes_sections(notes_md)
    lines = [title, date_label(date), "Attendees: " + (", ".join(p.get("name") or p["email"] for p in people) or "(see invite)"), ""]
    for heading, key in (("Notes", "summary"), ("Decisions", "decisions"), ("Open questions", "open questions"), ("Action items", "action items")):
        body = bullet_lines(sec.get(key, ""))
        lines += [heading.upper(), *(f"- {item}" for item in body.splitlines()), ""]
    if meeting_url:
        lines.append(f"Meet: {meeting_url}")
    if doc_link:
        lines.append(f"Full notes and transcript: {doc_link}")
    if youtube_url:
        lines.append(f"Recording: {youtube_url}")
    lines += ["", "Sent from the HireDue meeting recorder."]
    return "\n".join(lines)


def first_names(people: list[dict[str, str]], limit: int = 4) -> str:
    """'Shivam' / 'Shivam and Sanglap' / 'Shivam, Sanglap and Trisha' / 'team' when there are many or none."""
    names = [((p.get("name") or pretty_name(p["email"])).split(" ")[0]) for p in people]
    names = [n for n in names if n]
    if not names or len(names) > limit:
        return "team"
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


EMAIL_SECTIONS = (("Notes", ("notes", "summary")), ("Decisions", ("decisions",)), ("Action items", ("action items",)), ("Open questions", ("open questions",)))


def sections_from_md(notes_md: str) -> dict[str, list[str]]:
    """Stored notes as the same shape doc_sections returns, for when the Doc cannot be read."""
    sec = notes_sections(notes_md)
    out = {}
    for key, body in sec.items():
        lines = bullet_lines(body)
        out[key] = [] if lines == "(none)" else lines.splitlines()
    return out


def notes_email(title: str, date: str, people: list[dict[str, str]], sections_in: dict[str, list[str]] | str, meeting_url: str = "", logo_cid: str = "hiredue-logo") -> tuple[str, str]:
    """(html, text) for the notes email. sections_in is what doc_sections() read from the Doc, or a notes Markdown string as the fallback. Inline styles only (mail clients), the HireDue wordmark referenced by Content-ID. No recording link and no Doc link by design."""
    sec = sections_from_md(sections_in) if isinstance(sections_in, str) else {k.lower(): v for k, v in sections_in.items()}
    hello = first_names(people)
    attendees = ", ".join(p.get("name") or pretty_name(p["email"]) for p in people) or "see the invite"

    def items(keys: tuple[str, ...]) -> list[str]:
        for k in keys:
            if sec.get(k):
                return [x for x in sec[k] if x.strip() and x.strip() != "(none)"]
        return []

    sections = [(heading, items(keys)) for heading, keys in EMAIL_SECTIONS]
    e = html.escape
    blocks = []
    for heading, rows in sections:
        if not rows:
            continue
        lis = "".join(f'<li style="margin:0 0 6px 0;line-height:1.5">{e(r)}</li>' for r in rows)
        blocks.append(f'<h3 style="margin:22px 0 8px 0;font-size:13px;letter-spacing:.04em;text-transform:uppercase;color:#71717a">{e(heading)}</h3><ul style="margin:0;padding-left:20px;color:#18181b;font-size:15px">{lis}</ul>')
    if not blocks:
        blocks.append('<p style="margin:16px 0 0 0;color:#52525b">Nothing substantive was said in this meeting.</p>')
    meet = f'<tr><td style="padding:4px 0;color:#71717a;width:110px">Meet link</td><td style="padding:4px 0"><a href="{e(meeting_url)}" style="color:#2563eb">{e(meeting_url)}</a></td></tr>' if meeting_url else ""
    html_body = f"""<!doctype html><html><body style="margin:0;padding:0;background:#f4f4f5;font-family:Inter,-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#18181b">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f4f4f5;padding:24px 12px"><tr><td align="center">
<table role="presentation" width="600" cellspacing="0" cellpadding="0" style="max-width:600px;width:100%;background:#ffffff;border:1px solid #e4e4e7;border-radius:8px">
<tr><td style="padding:24px 32px 8px 32px"><img src="cid:{logo_cid}" alt="HireDue" width="120" style="display:block;width:120px;height:auto"></td></tr>
<tr><td style="padding:8px 32px 0 32px"><p style="margin:0;font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#71717a">Meeting notes</p><h1 style="margin:6px 0 0 0;font-size:22px;line-height:1.3;font-weight:600">{e(title)}</h1></td></tr>
<tr><td style="padding:16px 32px 0 32px"><table role="presentation" cellspacing="0" cellpadding="0" style="font-size:14px;color:#18181b"><tr><td style="padding:4px 0;color:#71717a;width:110px">Date</td><td style="padding:4px 0">{e(date_label(date))}</td></tr><tr><td style="padding:4px 0;color:#71717a;width:110px;vertical-align:top">Attendees</td><td style="padding:4px 0">{e(attendees)}</td></tr>{meet}</table></td></tr>
<tr><td style="padding:20px 32px 0 32px;font-size:15px;line-height:1.5"><p style="margin:0">Hi {e(hello)},</p><p style="margin:10px 0 0 0;color:#3f3f46">Here are the notes from <strong>{e(title)}</strong>.</p>{''.join(blocks)}</td></tr>
<tr><td style="padding:28px 32px 24px 32px;font-size:14px;line-height:1.5;color:#3f3f46"><p style="margin:0">Regards,<br><strong style="color:#18181b">HireDue Meeting Recorder</strong></p></td></tr>
<tr><td style="padding:14px 32px;border-top:1px solid #e4e4e7;font-size:12px;color:#a1a1aa">Sent by the HireDue meeting recorder to the people on the invite. Reply to this email if something looks wrong.</td></tr>
</table></td></tr></table></body></html>"""
    text_lines = [f"Hi {hello},", "", f"Here are the notes from {title}.", "", f"Date: {date_label(date)}", f"Attendees: {attendees}"] + ([f"Meet link: {meeting_url}"] if meeting_url else []) + [""]
    for heading, rows in sections:
        if rows:
            text_lines += [heading.upper(), *(f"- {r}" for r in rows), ""]
    text_lines += ["Regards,", "HireDue Meeting Recorder"]
    return html_body, "\n".join(text_lines)


ACTIONS = ("youtube", "doc", "drive_share", "notes")
AGAIN = ("notes",)  # actions that may run again after they finished: Regenerate notes, after the Vocabulary list changes


def action_blocker(state: dict[str, Any], action: str) -> str | None:
    """Why an action cannot start yet, in words for the person who pressed the button; None when it can."""
    if action not in ACTIONS:
        return f"unknown action '{action}'"
    if not state.get("meta"):
        return "this recording has not been processed yet"
    if state.get("skipped"):
        return "nobody joined this call, so there is nothing to share"
    if action == "doc" and not state.get("notes_md"):
        return "the notes are not ready yet"
    if action == "notes" and not state.get("transcript_lines"):
        return "there is no transcript to write notes from"
    if action in ("youtube", "drive_share") and state.get("video_missing"):
        return "this recording has no video file, only the transcript and notes"
    return None


def request_action(jobs: JobStore, bot_id: str, action: str, by: str) -> tuple[dict[str, Any], bool]:
    """Marks an action queued and returns (its entry, True), or returns (the current entry, False) when it is already queued, running or done. Raises ValueError with action_blocker's reason when it cannot start."""
    return jobs.queue_action(bot_id, action, by, lambda state: action_blocker(state, action), again=action in AGAIN)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _CanaryBot(Exception):
    """The bot's metadata says the daily check made it (canary.py)."""


class RecordingPipeline:
    def __init__(self, settings: Settings, attendee: AttendeeClient, google: Google, jobs: JobStore, notes: NotesGenerator | None = None, download: Any = None, blobs: Any = None):
        """blobs (a RecordingBlobs) lets the run check the MP4's size when it first learns the blob name; without it the thumbnailer's check pass finds an empty file later."""
        self.s = settings
        self.attendee = attendee
        self.google = google
        self.jobs = jobs
        # The default generator puts the list _write_notes read into the prompt, so the transcript fixes and the prompt always come from the same version of it.
        self._notes_glossary: glossary_mod.Glossary | None = None
        self.notes = notes or (lambda title, date, lines: notes_mod.generate(settings.litellm_base_url, settings.litellm_api_key, settings.notes_model, title, date, lines, glossary=self._notes_glossary if self._notes_glossary is not None else self.glossary()))
        self.download = download or _download
        self.blobs = blobs
        self.confirm_poll_seconds = 30
        self.confirm_max_seconds = 20 * 60
        self.is_canary: Callable[[str], bool] = lambda bot_id: False  # the worker points this at CanaryStore.is_canary

    def run(self, bot_id: str) -> dict[str, Any]:
        if is_upload_id(bot_id):
            raise ValueError(f"{bot_id} is an uploaded recording; uploads.UploadProcessor processes it")
        if self.is_canary(bot_id):
            log.info("bot %s is a daily-check bot; not a recording", bot_id)
            return {}
        if self.jobs.is_deleted(bot_id):
            log.info("bot %s: the recording was deleted; not processing it", bot_id)
            return self.jobs.state(bot_id)
        self._purge_old_mp4s()
        self.jobs.upsert(bot_id)
        self.jobs.mark(bot_id, "running", bump_attempts=True)
        try:
            state = self._run_steps(bot_id)
            self.jobs.mark(bot_id, "done")
            return state
        except _CanaryBot:
            self.jobs.forget(bot_id)  # Attendee says it was a daily-check bot: it must leave no row behind
            log.info("bot %s is a daily-check bot (metadata); dropped", bot_id)
            return {}
        except Exception as e:
            log.exception("pipeline failed for bot %s", bot_id)
            self.jobs.mark(bot_id, "failed", error=f"{type(e).__name__}: {e}"[:2000])
            raise

    def _run_steps(self, bot_id: str) -> dict[str, Any]:
        st = self.jobs.state(bot_id)

        if "meta" not in st:
            bot = self.attendee.get_bot(bot_id)
            meta = bot.get("metadata") or {}
            if str(meta.get("canary", "")).lower() in ("true", "1"):
                raise _CanaryBot(bot_id)
            title = meta.get("title") or "Meeting"
            date, month = _ist_date(meta.get("start_time"))
            st = self.jobs.save_state(bot_id, meta={"title": title, "date": date, "month": month, "event_id": meta.get("event_id", ""), "meeting_url": bot.get("meeting_url", ""), "start_time": meta.get("start_time", ""), "requested_by": meta.get("requested_by", "")})

        if "event" not in st or "series_id" not in st:
            raw_event = self._calendar_event(st["meta"].get("event_id"))
            raw = (raw_event or {}).get("raw") or {}
            updates: dict[str, Any] = {
                # Google gives every occurrence of a repeating meeting the same recurringEventId; one-off meetings have none.
                "series_id": raw.get("recurringEventId") or "",
                "organizer": ((raw.get("organizer") or {}).get("email") or st["meta"].get("requested_by") or "").lower(),
            }
            if "event" not in st:
                updates["event"] = event_people(raw_event, self.s.recorder_email) if raw_event else {"people": [], "calendar_link": "", "agenda": ""}
            st = self.jobs.save_state(bot_id, **updates)

        if "attended" not in st:
            # Who Meet actually showed in the call. Access still follows the invite, because Meet gives names, not emails.
            st = self.jobs.save_state(bot_id, attended=[n for n in self.attendee.participant_names(bot_id) if n != self.s.bot_name])
        if not st["attended"]:
            # The bot sat alone until its leave timer fired: nothing worth transcribing or showing.
            log.info("bot %s: nobody joined, skipping", bot_id)
            return self.jobs.save_state(bot_id, skipped="nobody joined")

        if "blob_name" not in st and "duration_s" not in st:
            rec = self.attendee.recording(bot_id)
            known, blob_name = recording_blob(rec, self.s.azure_recording_container)
            started_ms = (rec or {}).get("start_timestamp_ms")
            updates: dict[str, Any] = {"duration_s": call_seconds(self.attendee.get_bot(bot_id).get("events") or []), "recording_started_ms": started_ms}
            if not st["meta"].get("event_id") and started_ms:
                updates["meta"] = _with_start(st["meta"], _ms_iso(started_ms))
            if known:
                updates["blob_name"] = blob_name
                updates |= self._video_check(bot_id, blob_name)
            else:
                log.warning("bot %s: Attendee's recording URL is not in container %s; leaving blob_name unset so the website asks again", bot_id, self.s.azure_recording_container)
            st = self.jobs.save_state(bot_id, **updates)

        if "transcript_lines" not in st:
            utterances = self.attendee.transcript(bot_id)
            st = self.jobs.save_state(bot_id, transcript_lines=format_lines(utterances), video_shift_s=video_shift_seconds(utterances, st.get("recording_started_ms")))

        if "notes_md" not in st:
            st = self._write_notes(bot_id, st)
        return st

    def glossary(self) -> glossary_mod.Glossary:
        """The Vocabulary list as it stands now; read at each use, so an edit applies to the next notes without a restart."""
        return glossary_mod.load(self.jobs)

    def _fix_transcript(self, bot_id: str, st: dict[str, Any], g: glossary_mod.Glossary, touch: bool = True) -> dict[str, Any]:
        """Applies the list's wrong -> right fixes to the stored transcript. The first time a fix changes anything, the transcript as Attendee gave it is kept in transcript_raw, and every later run starts from that copy, so removing a fix from the list undoes it."""
        raw = st.get("transcript_raw") or st.get("transcript_lines") or []
        fixed = glossary_mod.fix_lines(raw, g)
        if fixed == st.get("transcript_lines"):
            return st
        updates: dict[str, Any] = {"transcript_lines": fixed}
        if "transcript_raw" not in st:
            updates["transcript_raw"] = raw
        return self.jobs.save_state(bot_id, touch=touch, **updates)

    def _write_notes(self, bot_id: str, st: dict[str, Any], **extra: Any) -> dict[str, Any]:
        """Reads the Vocabulary list once, fixes the transcript with it, then writes notes from that transcript with the same list in the prompt. extra is stored with the notes in the same write. Only that last write moves updated_at."""
        g = self.glossary()
        st = self._fix_transcript(bot_id, st, g, touch=False)
        self._notes_glossary = g
        try:
            notes_md = self.notes(st["meta"]["title"], st["meta"]["date"], st["transcript_lines"])
        finally:
            self._notes_glossary = None
        # blurb: the summary as plain text, kept beside the notes so list pages can show it without loading notes_md (JobStore.listing strips it)
        return self.jobs.save_state(bot_id, notes_md=notes_md, blurb=notes_mod.blurb(notes_md), notes_version=notes_mod.NOTES_VERSION, glossary_version=g.version, **extra)

    def _regenerate_notes(self, bot_id: str) -> None:
        """Regenerate notes: the fixes and the notes again with the current list. Nothing leaves the site: no upload, and an existing Google Doc keeps the text it was made with."""
        self._write_notes(bot_id, self.jobs.state(bot_id), notes_regenerated_at=_now())

    def _video_check(self, bot_id: str, blob_name: str | None) -> dict[str, Any]:
        """video_missing when there is no file or the blob is absent or empty, else video_checked_at. Empty when storage cannot be asked; the thumbnailer's pass tries again."""
        now = _now()
        if blob_name is None:
            return {"video_missing": True, "video_checked_at": now}
        if not (self.blobs and self.blobs.configured):
            return {}
        try:
            size = self.blobs.size(blob_name)
        except Exception as e:  # noqa: BLE001
            log.warning("bot %s: could not check the MP4's size: %s", bot_id, e)
            return {}
        if not size:
            log.warning("bot %s: MP4 %s is %s, marking video_missing", bot_id, blob_name, "absent" if size is None else "empty")
            return {"video_missing": True, "video_checked_at": now}
        return {"video_checked_at": now}

    def backfill_times(self, bot_id: str) -> dict[str, Any]:
        """For recordings processed before v2: fills meta.start_time, duration_s, recording_started_ms and video_shift_s from Attendee once, then marks times_backfilled so the next start does not ask again. Values Attendee cannot give are stored as None. Any Attendee error except a 404 on the recording raises and stores nothing."""
        st = self.jobs.state(bot_id)
        if st.get("times_backfilled") or is_upload_id(bot_id):
            return st
        bot = self.attendee.get_bot(bot_id)
        started_ms = st.get("recording_started_ms")
        if not started_ms:
            try:
                started_ms = (self.attendee.recording(bot_id) or {}).get("start_timestamp_ms")
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404:
                    raise
                started_ms = None  # Attendee deleted the recording; the bot's own times still place the call
        updates: dict[str, Any] = {"recording_started_ms": started_ms, "times_backfilled": True}
        meta = st.get("meta") or {}
        if not meta.get("start_time"):
            start = recorded_start(meta, bot, started_ms)
            if start:
                updates["meta"] = _with_start(meta, start)
        if st.get("duration_s") is None:
            updates["duration_s"] = call_seconds(bot.get("events") or [])
        if "video_shift_s" not in st and st.get("transcript_lines"):
            updates["video_shift_s"] = video_shift_seconds(self.attendee.transcript(bot_id), started_ms)
        return self.jobs.save_state(bot_id, **updates)

    def backfill_video_shift(self, bot_id: str) -> dict[str, Any]:
        """For recordings transcribed before video_shift_s existed: asks Attendee for the recording start and the utterances once and stores the shift (None when it cannot be told). An Attendee error raises and stores nothing, so the next page view tries again."""
        st = self.jobs.state(bot_id)
        if "video_shift_s" in st or is_upload_id(bot_id):
            return st
        start = st.get("recording_started_ms") or (self.attendee.recording(bot_id) or {}).get("start_timestamp_ms")
        return self.jobs.save_state(bot_id, recording_started_ms=start, video_shift_s=video_shift_seconds(self.attendee.transcript(bot_id), start))

    def run_action(self, bot_id: str, action: str) -> dict[str, Any]:
        """Runs one on-demand action to the end, recording running/done/failed with the error in state['actions'][action]. Re-raises so the worker logs the failure."""
        if self.jobs.is_deleted(bot_id):
            self.jobs.set_action(bot_id, action, status="", error=None, touch=False)
            log.info("action %s on %s skipped: the recording was deleted", action, bot_id)
            return self.jobs.state(bot_id)
        reason = action_blocker(self.jobs.state(bot_id), action)
        touch = action not in AGAIN  # Regenerate notes moves updated_at once, when the new notes are written, not on every status change
        if reason:
            self.jobs.set_action(bot_id, action, status="failed", error=reason, at=_now(), touch=touch)
            raise ValueError(reason)
        self.jobs.set_action(bot_id, action, status="running", error=None, at=_now(), touch=touch)
        try:
            if action != "notes":
                self._purge_old_mp4s()
            {"youtube": self._youtube, "doc": self._doc, "drive_share": self._drive_share, "notes": self._regenerate_notes}[action](bot_id)
            self.jobs.set_action(bot_id, action, status="done", error=None, at=_now(), touch=touch)
            return self.jobs.state(bot_id)
        except Exception as e:
            log.exception("action %s failed for bot %s", action, bot_id)
            self.jobs.set_action(bot_id, action, status="failed", error=f"{type(e).__name__}: {e}"[:2000], at=_now(), touch=touch)
            raise

    def _names(self, st: dict[str, Any]) -> tuple[str, str, str, str]:
        meta = st["meta"]
        return meta["title"], meta["date"], meta["month"], f"{meta['date']} {meta['title']}"

    def watch_url(self, bot_id: str) -> str:
        """The link people get in the Doc and the video description: the watch page inside admin.hiredue.com, where they sign in."""
        return f"{self.s.admin_url}/meeting-recorder/r/{bot_id}"

    def _youtube(self, bot_id: str) -> None:
        st = self.jobs.state(bot_id)
        title, date, month, doc_title = self._names(st)
        removed = st.get("youtube_removed") or {}
        if removed and st.get("video_id") and removed.get("video_id", st["video_id"]) == st["video_id"]:
            # YouTube took the old copy down (youtube_check.py): upload afresh, keeping the dead id for the record.
            self.jobs.save_state(bot_id, removed_video_ids=[*(st.get("removed_video_ids") or []), st["video_id"]])
            st = self.jobs.drop_state(bot_id, "video_id", "video_confirmed", "video_playlisted", "video_described")
        if "video_id" not in st:
            doc = st.get("doc")
            description = video_description(doc_title, doc["id"], date) if doc else plain_video_description(date, self.watch_url(bot_id))
            with self._local_video(bot_id) as path:
                video_id = self.google.upload_video(path, doc_title, description, privacy=self.s.youtube_privacy)
            # Saved before the playlist call, with video_playlisted False, so a crash between the two neither uploads again nor skips the playlist.
            st = self.jobs.save_state(bot_id, video_id=video_id, video_described=bool(doc), video_playlisted=False)
        if st.get("video_playlisted") is False:
            # Only False means "uploaded here, playlist pending". Videos from before v2 have no key at all and were added to the playlist with the upload.
            self.google.add_to_playlist(self.s.youtube_playlist_id, st["video_id"])
            st = self.jobs.save_state(bot_id, video_playlisted=True)
        self._describe_video(bot_id, st)
        st = self.jobs.state(bot_id)
        if "video_confirmed" not in st:
            st = self.jobs.save_state(bot_id, video_confirmed=self._confirm_video(st["video_id"]))
        if st.get("youtube_removed"):
            self.jobs.save_state(bot_id, youtube_removed=None)

    def _doc(self, bot_id: str) -> None:
        st = self.jobs.state(bot_id)
        title, date, month, doc_title = self._names(st)
        people = st["event"]["people"]
        youtube_url = f"https://youtu.be/{st['video_id']}" if st.get("video_id") and not st.get("youtube_removed") else ""
        if "doc" not in st:
            if not self.s.doc_template_id:
                raise RuntimeError("DOC_TEMPLATE_ID is not set; run scripts/make_doc_template.py")
            folder = self.google.ensure_folder(month, self.s.drive_root_folder_id or None)
            doc = self.google.copy_doc(self.s.doc_template_id, doc_title, folder)
            values = doc_values(title, date, st["notes_md"], st.get("transcript_lines") or [], people, st["event"], st.get("attended"), youtube_url, self.s.email_domain, self.watch_url(bot_id), st["meta"].get("meeting_url", ""), interaction="Uploaded recording" if st.get("source") == "upload" else "Google Meet, recorded")
            self.google.fill_placeholders(doc["id"], values)
            for url in (st["event"].get("calendar_link"), youtube_url, st["meta"].get("meeting_url", ""), self.watch_url(bot_id)):
                if url:
                    self.google.link_text(doc["id"], url, url)
            st = self.jobs.save_state(bot_id, doc=doc)
        if "shared" not in st:
            # Colleagues who were invited can edit; outside guests can read. The founders group holds the whole folder tree, so it is not repeated per file.
            shared = []
            for p in people:
                role = "writer" if p["email"].endswith("@" + self.s.email_domain) else "reader"
                if self.google.share_with_user(st["doc"]["id"], p["email"], role):
                    shared.append({"email": p["email"], "role": role})
            st = self.jobs.save_state(bot_id, shared=shared)
        self._describe_video(bot_id, st)

    def _describe_video(self, bot_id: str, st: dict[str, Any]) -> None:
        """Puts the Doc link in the YouTube description once both exist, whichever action finished second."""
        if st.get("video_id") and st.get("doc") and not st.get("video_described") and not st.get("youtube_removed"):
            _, date, _, doc_title = self._names(st)
            self.google.set_video_description(st["video_id"], video_description(doc_title, st["doc"]["id"], date))
            self.jobs.save_state(bot_id, video_described=True)

    def _drive_share(self, bot_id: str) -> None:
        st = self.jobs.state(bot_id)
        _, _, month, doc_title = self._names(st)
        if "drive_file" not in st:
            folder = self.google.ensure_folder(month, self.s.drive_root_folder_id or None)
            up = st.get("upload") or {}
            with self._local_video(bot_id) as path:
                f = self.google.upload_file(path, f"{doc_title}{up.get('ext') or '.mp4'}", folder, up.get("serve_type") or "video/mp4")
            st = self.jobs.save_state(bot_id, drive_file={"id": f["id"], "link": f["link"], "public": False})
        if not st["drive_file"].get("public"):
            self.google.share_with_anyone(st["drive_file"]["id"], "reader")
            self.jobs.save_state(bot_id, drive_file={**st["drive_file"], "public": True})

    def _local_path(self, bot_id: str) -> str:
        """<work_dir>/<bot id><ext>: .mp4 for a bot's recording, the file's own extension (.mov, .webm, .mkv) for an upload, so YouTube and Drive get what it really is."""
        ext = ((self.jobs.state(bot_id).get("upload") or {}).get("ext") or ".mp4") if is_upload_id(bot_id) else ".mp4"
        return os.path.join(self.s.work_dir, f"{re.sub(r'[^A-Za-z0-9_-]', '', bot_id)}{ext if ext in LOCAL_EXTS else '.mp4'}")

    @contextmanager
    def _local_video(self, bot_id: str):
        """The video on local disk for one YouTube or Drive upload. When the last action using it finishes, an upload's copy or any file over BIG_LOCAL_BYTES is deleted straight away: those can be several GB, and Blob storage keeps the original. A bot's ordinary MP4 stays for keep_mp4_days so the next action reuses it."""
        path = self._local_path(bot_id)
        with _users_lock:
            _users[path] = _users.get(path, 0) + 1
        try:
            yield self._mp4(bot_id)
        finally:
            with _users_lock:
                _users[path] -= 1
                last = _users[path] == 0
                if last:
                    del _users[path]
                try:
                    if last and os.path.exists(path) and (is_upload_id(bot_id) or os.path.getsize(path) > BIG_LOCAL_BYTES):
                        os.remove(path)
                        log.info("bot %s: removed the local copy %s after the upload", bot_id, path)
                except OSError as e:
                    log.warning("bot %s: could not remove %s: %s", bot_id, path, e)

    def _expected_size(self, bot_id: str) -> int | None:
        """Bytes the download will take: an upload's recorded size, else the blob's size when storage can be asked; None when nobody can say."""
        st = self.jobs.state(bot_id)
        if (st.get("upload") or {}).get("size"):
            return int(st["upload"]["size"])
        if st.get("blob_name") and self.blobs and self.blobs.configured:
            try:
                return self.blobs.size(st["blob_name"])
            except Exception as e:  # noqa: BLE001
                log.warning("bot %s: could not read the video's size: %s", bot_id, e)
        return None

    def _check_room(self, bot_id: str) -> None:
        """Refuses a download that would leave less than DISK_MARGIN_BYTES free on the VM disk, where Attendee also writes live recordings."""
        size = self._expected_size(bot_id)
        if not size:
            return
        free = shutil.disk_usage(self.s.work_dir).free
        if free < size + DISK_MARGIN_BYTES:
            raise RuntimeError(f"Not enough disk on the VM to copy this video: it is {size / 1024**3:.1f} GB and the VM keeps {DISK_MARGIN_BYTES // 1024**3} GB spare, but only {free / 1024**3:.1f} GB is free. Free some space (see Health) and try again.")

    def _mp4(self, bot_id: str) -> str:
        """The recording on local disk, downloaded once and reused by a second action running at the same time (and, for a bot's small MP4, for keep_mp4_days). Written under a .part name first so a crash mid-download never leaves a truncated file that looks complete. Checks the disk has room first."""
        os.makedirs(self.s.work_dir, exist_ok=True)
        path = self._local_path(bot_id)
        with _download_lock(path):
            # YouTube and Drive actions run on different threads; the lock makes the second one wait for the first download instead of writing the same .part file.
            if os.path.exists(path) and os.path.getsize(path) > 0:
                return path
            self._check_room(bot_id)
            url = self._recording_url(bot_id)
            if not url:
                raise RuntimeError(f"Attendee has no recording file for bot {bot_id}")
            self.download(url, path + ".part")
            os.replace(path + ".part", path)
            return path

    def _recording_url(self, bot_id: str) -> str | None:
        """Where to download the video from: Attendee's signed link for a bot's recording, our own read link for an upload (Attendee never saw it)."""
        if not is_upload_id(bot_id):
            return self.attendee.recording(bot_id).get("url")
        st = self.jobs.state(bot_id)
        if not (self.blobs and self.blobs.configured and st.get("blob_name")):
            raise RuntimeError(f"uploaded recording {bot_id} has no file in storage the glue can read")
        t = (st.get("upload") or {}).get("serve_type")
        return self.blobs.playback_url(st["blob_name"], **({"content_type": t} if t and t != "video/mp4" else {}))

    def _confirm_video(self, video_id: str) -> str:
        """Blocks until YouTube reports the video processed. Raises when YouTube rejected, failed or removed it, so the local MP4 survives and the action shows as failed."""
        waited = 0
        while True:
            status = self.google.video_status(video_id)
            if status is None:
                raise RuntimeError(f"YouTube no longer lists video {video_id}; the MP4 is still in {self.s.work_dir}")
            if status["upload"] in ("rejected", "failed") or status["processing"] == "failed":
                raise RuntimeError(f"YouTube refused video {video_id}: {status}")
            if status["processing"] == "succeeded" or status["upload"] == "processed":
                return status["processing"] or status["upload"]
            if waited >= self.confirm_max_seconds:
                raise RuntimeError(f"YouTube still processing video {video_id} after {waited}s: {status}")
            time.sleep(self.confirm_poll_seconds)
            waited += self.confirm_poll_seconds

    def _purge_old_mp4s(self) -> None:
        cutoff = time.time() - self.s.keep_mp4_days * 86400
        try:
            for name in os.listdir(self.s.work_dir):
                path = os.path.join(self.s.work_dir, name)
                if name.removesuffix(".part").endswith(LOCAL_EXTS) and os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                    os.remove(path)
        except OSError:
            pass

    def _calendar_event(self, event_id: str | None) -> dict[str, Any] | None:
        if event_id:
            for ev in self.attendee.calendar_events(self.s.attendee_calendar_id):
                if ev.get("id") == event_id:
                    return ev
        return None


LOCAL_EXTS = (".mp4", ".m4v", ".mov", ".webm", ".mkv")
BIG_LOCAL_BYTES = 1024**3  # over 1 GB a local copy is deleted as soon as the action that needed it ends
DISK_MARGIN_BYTES = 5 * 1024**3
_users_lock = threading.Lock()
_users: dict[str, int] = {}  # local video path -> actions using it now, so YouTube finishing does not delete the file under a running Drive upload

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def _download_lock(path: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(path, threading.Lock())


def _ms_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def _with_start(meta: dict[str, Any], start_iso: str) -> dict[str, Any]:
    """meta with a new start_time, and date and month recomputed from it so the page header and the calendar agree."""
    date, month = _ist_date(start_iso)
    return {**meta, "start_time": start_iso, "date": date, "month": month}


def recorded_start(meta: dict[str, Any], bot: dict[str, Any], recording_started_ms: int | None) -> str:
    """When the call began, as ISO. A calendar bot keeps the meeting's scheduled start, which is how people find it. A bot with no calendar event (Record now, a Meet email invite) uses the moment recording began: its metadata.start_time is when someone pressed the button. "" when nothing says."""
    bot_meta = bot.get("metadata") or {}
    if not meta.get("event_id") and recording_started_ms:
        return _ms_iso(recording_started_ms)
    return bot_meta.get("start_time") or bot.get("join_at") or (_ms_iso(recording_started_ms) if recording_started_ms else "")


def needs_times(job: dict[str, Any]) -> bool:
    """A finished recording someone attended that is missing a start time, a length, the recording start or the video shift, and has not been backfilled yet."""
    st = job.get("state") or {}
    if job.get("status") != "done" or st.get("skipped") or not st.get("attended") or st.get("times_backfilled") or is_upload_id(job.get("bot_id")):
        return False
    return not (st.get("meta") or {}).get("start_time") or st.get("duration_s") is None or "recording_started_ms" not in st or ("video_shift_s" not in st and bool(st.get("transcript_lines")))


# One Attendee bot per second: the backfill shares Attendee with live bots, and 52 old recordings finish in under two minutes at this pace.
BACKFILL_PAUSE_S = 1.0


def backfill_all_times(jobs: JobStore, pipeline: "RecordingPipeline", sleep: Callable[[float], None] = time.sleep, pause_s: float = BACKFILL_PAUSE_S) -> int:
    """Runs backfill_times on every recording needs_times picks, pausing before each. A bot that fails is logged and left unmarked for the next start. Returns how many were filled."""
    done = 0
    for job in jobs.recent(5000):
        if not needs_times(job):
            continue
        sleep(pause_s)
        try:
            pipeline.backfill_times(job["bot_id"])
            done += 1
        except Exception:
            log.exception("bot %s: could not backfill start time and length", job["bot_id"])
    log.info("backfilled start time and length for %d recordings", done)
    return done


def recording_blob(rec: dict[str, Any], container: str) -> tuple[bool, str | None]:
    """(known, blob_name) from Attendee's recording object. A recording with no URL is known to have no file: (True, None). A URL outside our container is a misconfiguration, not a missing file: (False, None), so nothing gets cached."""
    url = (rec or {}).get("url")
    if not url:
        return True, None
    name = blob_name_from_url(url, container)
    return (name is not None), name


def _download(url: str, path: str) -> None:
    with httpx.stream("GET", url, timeout=600, follow_redirects=True) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_bytes(8 * 1024 * 1024):
                f.write(chunk)

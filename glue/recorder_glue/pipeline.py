"""After a bot finishes: download MP4, upload to YouTube, fetch transcript, write notes, create the Doc, email attendees, delete Attendee's copy.

Each step writes its output to the job state and is skipped on rerun, so a crash mid-upload does not produce two videos.
"""
from __future__ import annotations

import html
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx
import markdown

from . import notes as notes_mod
from .attendee import AttendeeClient
from .config import Settings
from .jobs import JobStore
from .transcript import format_lines

log = logging.getLogger(__name__)


class Google(Protocol):
    def upload_video(self, path: str, title: str, description: str) -> str: ...
    def add_to_playlist(self, playlist_id: str, video_id: str) -> None: ...
    def ensure_folder(self, name: str, parent_id: str | None) -> str: ...
    def create_doc_from_html(self, title: str, html: str, folder_id: str) -> dict[str, str]: ...
    def share_with_domain(self, file_id: str, domain: str, role: str = "reader") -> None: ...
    def send_email(self, sender: str, to: list[str], subject: str, html: str) -> None: ...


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


def plain_bullets(notes_md: str) -> str:
    """Models like to emit task-list checkboxes; Docs renders them as literal '[ ]', so strip them."""
    return re.sub(r"^(\s*[-*])\s*\[[ xX]\]\s*", r"\1 ", notes_md, flags=re.M)


def build_doc_html(title: str, date: str, notes_md: str, youtube_url: str, transcript_lines: list[str], bot_id: str) -> str:
    notes_html = markdown.markdown(plain_bullets(notes_md))
    transcript_html = "<br>".join(html.escape(line) for line in transcript_lines) or "<i>No transcript was produced.</i>"
    return (
        f"<html><body><h1>{html.escape(title)}</h1><p>{html.escape(date)}</p>"
        f"{notes_html}"
        f"<h2>Links</h2><p>Recording: <a href='{html.escape(youtube_url)}'>{html.escape(youtube_url)}</a><br>Attendee bot id: {html.escape(bot_id)}</p>"
        f"<h2>Transcript</h2><p>{transcript_html}</p></body></html>"
    )


def build_email_html(title: str, summary_md: str, doc_link: str, youtube_url: str) -> str:
    return (
        f"<p>Notes for <b>{html.escape(title)}</b> are ready.</p>"
        f"{markdown.markdown(plain_bullets(summary_md)) if summary_md else ''}"
        f"<p>Full notes and transcript: <a href='{html.escape(doc_link)}'>{html.escape(doc_link)}</a><br>"
        f"Recording: <a href='{html.escape(youtube_url)}'>{html.escape(youtube_url)}</a></p>"
        f"<p style='color:#777'>Sent by the HireDue meeting recorder. Reply to this email if something looks wrong.</p>"
    )


class RecordingPipeline:
    def __init__(self, settings: Settings, attendee: AttendeeClient, google: Google, jobs: JobStore, notes: NotesGenerator | None = None, download: Any = None):
        self.s = settings
        self.attendee = attendee
        self.google = google
        self.jobs = jobs
        self.notes = notes or (lambda title, date, lines: notes_mod.generate(settings.litellm_base_url, settings.litellm_api_key, settings.notes_model, title, date, lines))
        self.download = download or self._download
        self.confirm_poll_seconds = 30
        self.confirm_max_seconds = 20 * 60

    def run(self, bot_id: str) -> dict[str, Any]:
        self._purge_old_mp4s()
        self.jobs.upsert(bot_id)
        self.jobs.mark(bot_id, "running", bump_attempts=True)
        try:
            state = self._run_steps(bot_id)
            self.jobs.mark(bot_id, "done")
            return state
        except Exception as e:
            log.exception("pipeline failed for bot %s", bot_id)
            self.jobs.mark(bot_id, "failed", error=f"{type(e).__name__}: {e}"[:2000])
            raise

    def _run_steps(self, bot_id: str) -> dict[str, Any]:
        st = self.jobs.state(bot_id)

        if "meta" not in st:
            bot = self.attendee.get_bot(bot_id)
            meta = bot.get("metadata") or {}
            title = meta.get("title") or "Meeting"
            date, month = _ist_date(meta.get("start_time"))
            st = self.jobs.save_state(bot_id, meta={"title": title, "date": date, "month": month, "event_id": meta.get("event_id", ""), "meeting_url": bot.get("meeting_url", "")})
        title, date, month = st["meta"]["title"], st["meta"]["date"], st["meta"]["month"]
        doc_title = f"{date} {title}"

        if "video_id" not in st:
            rec = self.attendee.recording(bot_id)
            path = self.download(rec["url"], bot_id)
            # The MP4 stays in work_dir for keep_mp4_days so a video YouTube rejects or removes after the fact can be re-uploaded.
            video_id = self.google.upload_video(path, doc_title, f"Recorded by the HireDue meeting recorder on {date}. Notes are in Google Drive under Meeting Recordings/{month}.")
            self.google.add_to_playlist(self.s.youtube_playlist_id, video_id)
            st = self.jobs.save_state(bot_id, video_id=video_id)
        youtube_url = f"https://youtu.be/{st['video_id']}"

        if "transcript_lines" not in st:
            st = self.jobs.save_state(bot_id, transcript_lines=format_lines(self.attendee.transcript(bot_id)))
        lines = st["transcript_lines"]

        if "notes_md" not in st:
            st = self.jobs.save_state(bot_id, notes_md=self.notes(title, date, lines), notes_version=notes_mod.NOTES_VERSION)

        if "doc" not in st:
            folder = self.google.ensure_folder(month, self.s.drive_root_folder_id or None)
            doc = self.google.create_doc_from_html(doc_title, build_doc_html(title, date, st["notes_md"], youtube_url, lines, bot_id), folder)
            st = self.jobs.save_state(bot_id, doc=doc)

        if "emailed" not in st:
            recipients = self._recipients(bot_id, st)
            self.google.send_email(self.s.email_from, recipients, f"Notes: {title}", build_email_html(title, notes_mod.summary_section(st["notes_md"]), st["doc"]["link"], youtube_url))
            st = self.jobs.save_state(bot_id, emailed=recipients)

        if "video_confirmed" not in st:
            st = self.jobs.save_state(bot_id, video_confirmed=self._confirm_video(st["video_id"]))

        if "attendee_deleted" not in st:
            self.attendee.delete_data(bot_id)
            st = self.jobs.save_state(bot_id, attendee_deleted=True)
        return st

    def _confirm_video(self, video_id: str) -> str:
        """Blocks until YouTube reports the video processed. Raises when YouTube rejected, failed or removed it, so Attendee's copy and the local MP4 survive and the alert fires."""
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
                if name.endswith(".mp4") and os.path.getmtime(path) < cutoff:
                    os.remove(path)
        except OSError:
            pass

    def _recipients(self, bot_id: str, st: dict[str, Any]) -> list[str]:
        event_id = st["meta"].get("event_id")
        if not event_id:
            return []
        for ev in self.attendee.calendar_events(self.s.attendee_calendar_id):
            if ev.get("id") == event_id:
                organizer = ((ev.get("raw") or {}).get("organizer") or {}).get("email")
                return human_attendees(ev.get("attendees") or [], self.s.recorder_email, organizer)
        return []

    def _download(self, url: str, bot_id: str) -> str:
        os.makedirs(self.s.work_dir, exist_ok=True)
        path = os.path.join(self.s.work_dir, f"{re.sub(r'[^A-Za-z0-9_-]', '', bot_id)}.mp4")
        with httpx.stream("GET", url, timeout=600, follow_redirects=True) as r:
            r.raise_for_status()
            with open(path, "wb") as f:
                for chunk in r.iter_bytes(8 * 1024 * 1024):
                    f.write(chunk)
        return path

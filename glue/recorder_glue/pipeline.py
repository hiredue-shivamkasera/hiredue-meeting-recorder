"""After a bot finishes: download MP4, upload to YouTube, fetch transcript, write notes, copy the template Doc and fill it, share it with the people who were invited, optionally email them, and optionally delete Attendee's copy.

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


def event_people(event: dict[str, Any], recorder_email: str) -> dict[str, Any]:
    """Who gets the Doc and the email: the organizer plus every invitee who did not decline, minus the recorder and meeting rooms. Also the links and agenda the Doc shows."""
    raw = event.get("raw") or {}
    organizer = ((raw.get("organizer") or {}).get("email") or "").lower()
    people: list[dict[str, str]] = []
    seen: set[str] = set()
    for a in [{"email": organizer}, *(raw.get("attendees") or event.get("attendees") or [])]:
        email = ((a.get("email") if isinstance(a, dict) else a) or "").lower()
        if not email or email == recorder_email or email.endswith("calendar.google.com") or email in seen:
            continue
        if isinstance(a, dict) and a.get("responseStatus") == "declined":
            continue
        seen.add(email)
        people.append({"email": email, "name": (a.get("displayName") if isinstance(a, dict) else None) or pretty_name(email)})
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


def video_description(title: str, doc_id: str, date: str) -> str:
    """The YouTube description. The Doc link sits alone on its line as the plain /edit URL: YouTube shortens any long URL on screen, so the line above carries the meaning and the link only has to be clickable."""
    return f"Notes and transcript: {title}\nhttps://docs.google.com/document/d/{doc_id}/edit\n\nRecorded by the HireDue meeting recorder on {date}."


def bullet_lines(section_md: str) -> str:
    """Markdown bullets -> one item per line, for a placeholder that sits in a bulleted paragraph. '(none)' when empty."""
    items = [re.sub(r"^\s*[-*]\s*", "", line).strip() for line in section_md.splitlines() if line.strip()]
    items = [i for i in items if i and i != "(none)"]
    return "\n".join(items) if items else "(none)"


def doc_values(title: str, date: str, notes_md: str, transcript_lines: list[str], people: list[dict[str, str]], event: dict[str, Any], attended: list[str] | None, youtube_url: str = "", email_domain: str = "hiredue.com", dashboard_url: str = "", meeting_url: str = "") -> dict[str, str]:
    """What goes into each {{PLACEHOLDER}} of the template. The video link is written only when every invitee is a colleague; outside guests can read the Doc, so a meeting with guests points staff at the dashboard instead."""
    internal_only = all(p["email"].endswith("@" + email_domain) for p in people) if people else True
    sec = notes_sections(notes_md)
    attendees = ", ".join(attended or [p.get("name") or p["email"] for p in people]) or "(see calendar invite)"
    agenda = event.get("agenda") or ""
    return {
        "DATE": date_label(date),
        "TITLE": title,
        "ATTENDEES": attendees,
        "INTERACTION": "Google Meet, recorded",
        "MEET": meeting_url or "(none)",
        "CALENDAR": event.get("calendar_link") or "(none)",
        "RECORDING": (youtube_url or "(none)") if internal_only else f"HireDue staff: open it on the meetings dashboard, {dashboard_url}",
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

        if "event" not in st:
            st = self.jobs.save_state(bot_id, event=self._event(st["meta"].get("event_id")))
        people = st["event"]["people"]

        if "attended" not in st:
            # Who Meet actually showed in the call. Sharing still follows the invite, because Meet gives names, not emails.
            st = self.jobs.save_state(bot_id, attended=[n for n in self.attendee.participant_names(bot_id) if n != self.s.bot_name])
        if not st["attended"]:
            # The bot sat alone until its leave timer fired: nobody to record, nothing worth uploading or writing up.
            log.info("bot %s: nobody joined, skipping upload and Doc", bot_id)
            return self.jobs.save_state(bot_id, skipped="nobody joined")

        if "video_id" not in st:
            rec = self.attendee.recording(bot_id)
            path = self.download(rec["url"], bot_id)
            # The MP4 stays in work_dir for keep_mp4_days so a video YouTube rejects or removes after the fact can be re-uploaded.
            video_id = self.google.upload_video(path, doc_title, f"Recorded by the HireDue meeting recorder on {date}. Notes are in Google Drive under Meeting Recordings/{month}.", privacy=self.s.youtube_privacy)
            self.google.add_to_playlist(self.s.youtube_playlist_id, video_id)
            st = self.jobs.save_state(bot_id, video_id=video_id)
        youtube_url = f"https://youtu.be/{st['video_id']}"

        if "transcript_lines" not in st:
            st = self.jobs.save_state(bot_id, transcript_lines=format_lines(self.attendee.transcript(bot_id)))
        lines = st["transcript_lines"]

        if "notes_md" not in st:
            st = self.jobs.save_state(bot_id, notes_md=self.notes(title, date, lines), notes_version=notes_mod.NOTES_VERSION)

        if "doc" not in st:
            if not self.s.doc_template_id:
                raise RuntimeError("DOC_TEMPLATE_ID is not set; run scripts/make_doc_template.py")
            folder = self.google.ensure_folder(month, self.s.drive_root_folder_id or None)
            doc = self.google.copy_doc(self.s.doc_template_id, doc_title, folder)
            values = doc_values(title, date, st["notes_md"], lines, people, st["event"], st["attended"], youtube_url, self.s.email_domain, self.s.public_base_url, st["meta"].get("meeting_url", ""))
            self.google.fill_placeholders(doc["id"], values)
            for url in (st["event"].get("calendar_link"), youtube_url, st["meta"].get("meeting_url", "")):
                if url:
                    self.google.link_text(doc["id"], url, url)
            st = self.jobs.save_state(bot_id, doc=doc)

        if "video_described" not in st:
            # The Doc link goes into the YouTube description, so the notes are one click from the video as well as the other way round.
            self.google.set_video_description(st["video_id"], video_description(doc_title, st["doc"]["id"], date))
            st = self.jobs.save_state(bot_id, video_described=True)

        if "shared" not in st:
            # Colleagues who were invited can edit; outside guests can read. The founders group holds the whole folder tree, so it is not repeated per file.
            shared = []
            for p in people:
                role = "writer" if p["email"].endswith("@" + self.s.email_domain) else "reader"
                if self.google.share_with_user(st["doc"]["id"], p["email"], role):
                    shared.append({"email": p["email"], "role": role})
            st = self.jobs.save_state(bot_id, shared=shared)

        if self.s.send_email and "emailed" not in st:
            recipients = [p["email"] for p in people]
            self.google.send_email(self.s.email_from, recipients, f"Notes: {title}", build_email_html(title, notes_mod.summary_section(st["notes_md"]), st["doc"]["link"], youtube_url))
            st = self.jobs.save_state(bot_id, emailed=recipients)

        if "video_confirmed" not in st:
            st = self.jobs.save_state(bot_id, video_confirmed=self._confirm_video(st["video_id"]))

        if self.s.delete_attendee_data and "attendee_deleted" not in st:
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

    def _event(self, event_id: str | None) -> dict[str, Any]:
        if event_id:
            for ev in self.attendee.calendar_events(self.s.attendee_calendar_id):
                if ev.get("id") == event_id:
                    return event_people(ev, self.s.recorder_email)
        return {"people": [], "calendar_link": "", "agenda": ""}

    def _download(self, url: str, bot_id: str) -> str:
        os.makedirs(self.s.work_dir, exist_ok=True)
        path = os.path.join(self.s.work_dir, f"{re.sub(r'[^A-Za-z0-9_-]', '', bot_id)}.mp4")
        with httpx.stream("GET", url, timeout=600, follow_redirects=True) as r:
            r.raise_for_status()
            with open(path, "wb") as f:
                for chunk in r.iter_bytes(8 * 1024 * 1024):
                    f.write(chunk)
        return path

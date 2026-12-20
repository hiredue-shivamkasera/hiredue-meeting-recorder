"""Sends the recorder into a Google Meet call when someone in the call invites recorder@ by email from Meet's "Add people", which creates no calendar event for Attendee to see. Only a HireDue person's invite counts (requirement 1). Calendar invitations are left to calendar_sync, which knows the event's time and guests.

Google does not document the format of Meet's invite email, so the parser trusts only what Google itself vouches for: the message is from a google.com address and passed DMARC (Gmail's Authentication-Results), the Meet link is anywhere in the subject or body, and the inviter is the Reply-To address Google sets on mail it sends for a user. Anything the meeting title or description could carry is never read as the inviter. Every Google message it skips is logged with the reason, so the first real invite shows what to adjust.
"""
from __future__ import annotations

import base64
import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any, Callable

from . import dashboard

log = logging.getLogger(__name__)

MEET_LINK_RE = re.compile(r"https?://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})", re.I)

# Gmail search for candidates; the parser below makes the real decision. Spam and trash are excluded by Gmail's list call itself.
QUERY = 'from:google.com "meet.google.com" newer_than:1d'

# An invite older than this is about a call that has most likely ended, and on the day the watcher is first switched on it keeps it from sending bots into last night's meetings.
FRESH_FOR = timedelta(minutes=15)


class NotAnInvite(Exception):
    """The message is not a Meet invite the glue may act on; the text says why."""


@dataclass(frozen=True)
class Invite:
    message_id: str
    meeting_url: str
    inviter: str
    received_at: datetime


def meet_code(url: str) -> str:
    """abc-defg-hij for any spelling of a Meet link, so two links to one call compare equal."""
    m = MEET_LINK_RE.search(url or "")
    return m.group(1).lower() if m else ""


# A bot just created by meeting_url is "ready" for a moment before it is "joining".
_IN_CALL = {"ready", *dashboard.IN_CALL_STATES}


def events_already_in_a_call(events: list[dict[str, Any]], bots: list[dict[str, Any]]) -> set[str]:
    """Ids of calendar events whose Meet call already has a bot joining or in it, such as one sent by an invite email, so calendar sync does not send a second recorder into the same call. Scheduled bots do not count: every occurrence of a recurring meeting shares one link."""
    codes = {meet_code(b.get("meeting_url") or "") for b in bots if b.get("state") in _IN_CALL} - {""}
    return {e["id"] for e in events if meet_code(e.get("meeting_url") or "") in codes}


def _headers(msg: dict[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for h in (msg.get("payload") or {}).get("headers") or []:
        out.setdefault((h.get("name") or "").lower(), []).append(h.get("value") or "")
    return out


def _parts(part: dict[str, Any]) -> list[dict[str, Any]]:
    return [part, *(p for child in part.get("parts") or [] for p in _parts(child))]


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def parse_invite(msg: dict[str, Any]) -> Invite:
    """The Meet link and the inviter of a Gmail API message (format=full). Raises NotAnInvite with the reason for anything else."""
    headers = _headers(msg)
    sender = parseaddr((headers.get("from") or [""])[0])[1].lower()
    if not sender.endswith("@google.com"):
        raise NotAnInvite(f"not from google.com ({sender or 'no From'})")
    auth = " ".join(headers.get("authentication-results") or []).lower()
    if "dmarc=pass" not in auth:
        raise NotAnInvite("Gmail did not record dmarc=pass, so the google.com sender is unproven")
    parts = _parts(msg.get("payload") or {})
    if any((p.get("mimeType") or "").lower() in ("text/calendar", "application/ics") for p in parts):
        raise NotAnInvite("calendar invitation; calendar sync handles it")
    texts = [(headers.get("subject") or [""])[0]]
    texts += [html.unescape(_decode(p["body"]["data"])) for p in parts if (p.get("mimeType") or "").lower() in ("text/plain", "text/html") and (p.get("body") or {}).get("data")]
    code = next((meet_code(t) for t in texts if meet_code(t)), "")
    if not code:
        raise NotAnInvite("no meet.google.com link")
    inviter = parseaddr((headers.get("reply-to") or [""])[0])[1].lower()
    if "@" not in inviter:
        raise NotAnInvite("no Reply-To, so the inviter is unknown")
    received = datetime.fromtimestamp(int(msg.get("internalDate") or 0) / 1000, timezone.utc)
    return Invite(msg.get("id") or "", f"https://meet.google.com/{code}", inviter, received)


class GmailInviteWatcher:
    """One poll of recorder@'s inbox per call to poll(). A message is marked processed once it has been acted on or ruled out; a bot that Attendee refuses leaves it unmarked, so the next minute tries again."""

    def __init__(self, *, google: Callable[[], Any], attendee: Any, jobs: Any, email_domain: str, bot_name: str, transcription_model: str):
        self._google = google
        self._attendee = attendee
        self._jobs = jobs
        self._domain = email_domain.lower()
        self._bot_name = bot_name
        self._model = transcription_model

    def poll(self, now: datetime | None = None) -> int:
        """Returns how many bots it sent."""
        now = now or datetime.now(timezone.utc)
        google = self._google()
        sent = 0
        live: set[str] | None = None
        for mid in google.gmail_message_ids(QUERY):
            key = f"gmail:{mid}"
            if self._jobs.seen_before(key):
                continue
            try:
                invite = parse_invite(google.gmail_message(mid))
            except NotAnInvite as e:
                log.info("gmail %s skipped: %s", mid, e)
                continue
            except Exception:
                self._jobs.forget_seen(key)
                raise
            if now - invite.received_at > FRESH_FOR:
                log.info("gmail %s skipped: invite from %s is %s old", mid, invite.inviter, now - invite.received_at)
                continue
            if not invite.inviter.endswith("@" + self._domain):
                log.info("gmail %s skipped: %s is not a %s address", mid, invite.inviter, self._domain)
                continue
            if live is None:
                live = {meet_code(b.get("meeting_url") or "") for b in self._attendee.active_bots()} - {""}
            if meet_code(invite.meeting_url) in live:
                log.info("gmail %s skipped: a bot is already in %s", mid, invite.meeting_url)
                continue
            req, seed = dashboard.record_now_request(invite.meeting_url, invite.inviter, self._bot_name, self._model)
            seed["event"]["agenda"] = f"Recorder invited from Google Meet by {dashboard.pretty_name(invite.inviter)}."
            try:
                bot = self._attendee.create_bot(req)
            except Exception:
                self._jobs.forget_seen(key)
                log.exception("gmail %s: could not send a bot to %s, will retry", mid, invite.meeting_url)
                continue
            self._jobs.seed(bot["id"], **seed)
            live.add(meet_code(invite.meeting_url))
            log.info("bot %s sent to %s, invited by email by %s", bot["id"], invite.meeting_url, invite.inviter)
            sent += 1
        return sent

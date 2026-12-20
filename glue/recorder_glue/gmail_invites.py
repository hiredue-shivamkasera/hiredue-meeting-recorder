"""Sends the recorder into a Google Meet call when someone in the call invites recorder@ by email from Meet's "Add people", which creates no calendar event for Attendee to see. Only a HireDue person's invite counts (requirement 1). Calendar invitations are left to calendar_sync, which knows the event's time and guests.

Google does not document the format of Meet's invite email, so the parser trusts only what Google itself vouches for: the message comes from Meet's noreply sender with an invitation subject, Gmail's own Authentication-Results says it passed DMARC as google.com, the Meet link is anywhere in the subject or body, and the inviter is the Reply-To address Google sets on mail it sends for a user. Anything the meeting title or description could carry is never read as the inviter. Every Google message it skips is logged with the reason, so the first real invite shows what to adjust.
"""
from __future__ import annotations

import base64
import html
import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any, Callable

from . import dashboard
from .calendar_sync import event_key

log = logging.getLogger(__name__)

MEET_LINK_RE = re.compile(r"https?://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})", re.I)

# Meet's own mail (recordings, notes, invites) comes from these; Drive shares, Chat and Calendar use other google.com senders and must never start a recording. Pin this to the exact sender once the first real invite has been seen.
MEET_SENDERS = frozenset({"meetings-noreply@google.com", "meet-noreply@google.com"})

# Separates an invite from Meet's other mail, such as "Recording of ..." and "Notes from ...". Covers "inviting you", "invited you" and "Invitation".
INVITE_SUBJECT_RE = re.compile(r"invit", re.I)

# Gmail search for candidates; the parser below makes the real decision. Spam and trash are excluded by Gmail's list call itself.
QUERY = "from:(" + " OR ".join(sorted(MEET_SENDERS)) + ') "meet.google.com" newer_than:1d'

# A meeting counts as happening now from this long before its start to this long after its end: people join early and overrun.
NOW_SLACK = timedelta(minutes=10)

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


def in_call_codes(bots: list[dict[str, Any]]) -> set[str]:
    """Meet codes of calls a bot is joining or in. Scheduled bots do not count: every occurrence of a recurring meeting shares one link, so next week's bot says nothing about today's call."""
    return {meet_code(b.get("meeting_url") or "") for b in bots if b.get("state") in _IN_CALL} - {""}


def _happening(event: dict[str, Any], now: datetime) -> bool:
    try:
        start = datetime.fromisoformat((event.get("start_time") or "").replace("Z", "+00:00"))
        end = datetime.fromisoformat((event.get("end_time") or event.get("start_time") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    return start - NOW_SLACK <= now <= end + NOW_SLACK


def events_already_in_a_call(events: list[dict[str, Any]], bots: list[dict[str, Any]], now: datetime) -> set[str]:
    """Ids of calendar events happening now whose Meet call already has a bot in it, such as one sent by an invite email, so calendar sync does not send a second recorder into the same call. Later occurrences of the same link are left alone: incremental sync would never look at them again."""
    codes = in_call_codes(bots)
    return {e["id"] for e in events if meet_code(e.get("meeting_url") or "") in codes and _happening(e, now)}


def switched_off_codes(events: list[dict[str, Any]], overrides: dict[str, bool], no_rec_tag: str, now: datetime) -> set[str]:
    """Meet codes of meetings happening now that someone switched off on the dashboard or tagged no-rec; an emailed invite into such a call must not override that."""
    tag = no_rec_tag.lower()
    return {meet_code(e.get("meeting_url") or "") for e in events if _happening(e, now) and (overrides.get(event_key(e)) is False or tag in (e.get("name") or "").lower())} - {""}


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
    if sender not in MEET_SENDERS:
        raise NotAnInvite(f"not from Meet ({sender or 'no From'})")
    subject = (headers.get("subject") or [""])[0]
    if not INVITE_SUBJECT_RE.search(subject):
        raise NotAnInvite(f"subject is not an invitation ({subject[:80]!r})")
    # Gmail puts its own verdict first; any later Authentication-Results came with the message and can say anything.
    auth = ((headers.get("authentication-results") or [""])[0]).lower()
    if not (auth.startswith("mx.google.com;") and "dmarc=pass" in auth and "header.from=google.com" in auth):
        raise NotAnInvite("Gmail's own Authentication-Results lacks dmarc=pass for google.com, so the sender is unproven")
    parts = _parts(msg.get("payload") or {})
    if any((p.get("mimeType") or "").lower() in ("text/calendar", "application/ics") for p in parts):
        raise NotAnInvite("calendar invitation; calendar sync handles it")
    texts = [subject]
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

    def __init__(self, *, google: Callable[[], Any], attendee: Any, jobs: Any, email_domain: str, bot_name: str, transcription_model: str, switched_off: Callable[[datetime], set[str]], bot_lock: threading.Lock):
        """switched_off gives the Meet codes of calls the dashboard or the no-rec tag ruled out; bot_lock is the one calendar sync and Record now hold while they check for a live bot and create one."""
        self._google = google
        self._switched_off = switched_off
        self._bot_lock = bot_lock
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
        off: set[str] | None = None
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
            if off is None:
                off = self._switched_off(now)
            if meet_code(invite.meeting_url) in off:
                log.info("gmail %s skipped: %s is switched off for recording", mid, invite.meeting_url)
                continue
            req, seed = dashboard.record_now_request(invite.meeting_url, invite.inviter, self._bot_name, self._model)
            seed["event"]["agenda"] = f"Recorder invited from Google Meet by {dashboard.pretty_name(invite.inviter)}."
            with self._bot_lock:
                if meet_code(invite.meeting_url) in in_call_codes(self._attendee.active_bots()):
                    log.info("gmail %s skipped: a bot is already in %s", mid, invite.meeting_url)
                    continue
                try:
                    bot = self._attendee.create_bot(req)
                except Exception:
                    self._jobs.forget_seen(key)
                    log.exception("gmail %s: could not send a bot to %s, will retry", mid, invite.meeting_url)
                    continue
                self._jobs.seed(bot["id"], **seed)
            log.info("bot %s sent to %s, invited by email by %s", bot["id"], invite.meeting_url, invite.inviter)
            sent += 1
        return sent

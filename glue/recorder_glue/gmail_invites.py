"""Sends the recorder into a Google Meet call when someone in the call invites recorder@ by email from Meet's "Add people", which creates no calendar event for Attendee to see. Only a HireDue person's invite counts (requirement 1). Calendar invitations are left to calendar_sync, which knows the event's time and guests.

Google does not document the format of Meet's invite email, so the parser trusts only what Google itself vouches for: the message comes from Meet's noreply sender with an invitation subject, Gmail's own Authentication-Results says it passed DMARC as google.com, the Meet link is anywhere in the subject or body, and the inviter is the Reply-To address Google sets on mail it sends for a user. Anything the meeting title or description could carry is never read as the inviter. Every Google message it skips is logged with the reason, so the first real invite shows what to adjust.
"""
from __future__ import annotations

import argparse
import base64
import html
import logging
import re
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any, Callable

from . import dashboard
from . import glossary as glossary_mod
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

# How long to leave the inbox alone after Google says the token lacks gmail.readonly: nothing changes until someone mints a new token, so asking every minute only fills the log.
SCOPE_BACKOFF = timedelta(hours=1)

# An invite older than this is about a call that has most likely ended, and on the day the watcher is first switched on it keeps it from sending bots into last night's meetings.
FRESH_FOR = timedelta(minutes=15)


def missing_gmail_scope(error: BaseException) -> bool:
    """True when Google refused a Gmail call because the account token was minted without gmail.readonly: a 403 saying insufficientPermissions or ACCESS_TOKEN_SCOPE_INSUFFICIENT."""
    status = getattr(getattr(error, "resp", None), "status", None) or getattr(error, "status_code", None)
    content = getattr(error, "content", b"") or b""
    text = str(error) + (content.decode("utf-8", "replace") if isinstance(content, bytes) else str(content))
    return str(status) == "403" and any(k in text for k in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "insufficient authentication scopes"))


def skip_reason(invite: "Invite", now: datetime, email_domain: str) -> str | None:
    """Why a parsed invite must not get a bot, before Attendee or the dashboard switches are asked; None when it may."""
    if now - invite.received_at > FRESH_FOR:
        return f"invite from {invite.inviter} is {now - invite.received_at} old"
    if not invite.inviter.endswith("@" + email_domain.lower()):
        return f"{invite.inviter} is not a {email_domain} address"
    return None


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


# Since December 2026 the "Add people" email has no Reply-To; Google writes the inviter's account address into both the subject ("Happening now: a@b.com is inviting you to a video call") and the sender name ("a@b.com (via Google Meet)"). An account address is not something a user can set freely, unlike a display name, and both fields must name the same address.
SUBJECT_INVITER_RE = re.compile(r"^(?:Happening now:\s*)?([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}) is inviting you\b")
SENDER_INVITER_RE = re.compile(r"^([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}) \(via Google Meet\)$")


def inviter_from_google_fields(subject: str, from_header: str) -> str:
    """The inviter's address when the subject and the From display name both carry the same one, else ''."""
    s = SUBJECT_INVITER_RE.match(subject.strip())
    f = SENDER_INVITER_RE.match(parseaddr(from_header)[0].strip())
    if s and f and s.group(1).lower() == f.group(1).lower():
        return s.group(1).lower()
    return ""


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
    inviter = parseaddr((headers.get("reply-to") or [""])[0])[1].lower() or inviter_from_google_fields(subject, (headers.get("from") or [""])[0])
    if "@" not in inviter:
        raise NotAnInvite("no Reply-To, and the subject and sender name do not name the same inviter, so the inviter is unknown")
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
        # Set while the account token lacks gmail.readonly; the Health page shows it. None when the last read worked.
        self.scope_error: str | None = None
        self.last_read_at: datetime | None = None
        self._retry_at: datetime | None = None

    def poll(self, now: datetime | None = None) -> int:
        """Returns how many bots it sent. A token without gmail.readonly is logged once, shown on the Health page, and retried hourly instead of raising every minute."""
        now = now or datetime.now(timezone.utc)
        if self._retry_at and now < self._retry_at:
            return 0
        google = self._google()
        try:
            ids = google.gmail_message_ids(QUERY)
        except Exception as e:
            if not missing_gmail_scope(e):
                raise
            if self.scope_error is None:
                log.warning("gmail invite watch paused: recorder@'s token lacks gmail.readonly (%s). Re-run scripts/google_oauth_bootstrap.py signed in as recorder@; retrying hourly.", str(e)[:200])
            self.scope_error = "the account token lacks gmail.readonly"
            self._retry_at = now + SCOPE_BACKOFF
            return 0
        if self.scope_error:
            log.info("gmail invite watch can read the inbox again")
        self.scope_error, self._retry_at, self.last_read_at = None, None, now
        sent = 0
        off: set[str] | None = None
        for mid in ids:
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
            reason = skip_reason(invite, now, self._domain)
            if reason:
                log.info("gmail %s skipped: %s", mid, reason)
                continue
            if off is None:
                off = self._switched_off(now)
            if meet_code(invite.meeting_url) in off:
                log.info("gmail %s skipped: %s is switched off for recording", mid, invite.meeting_url)
                continue
            req, seed = dashboard.record_now_request(invite.meeting_url, invite.inviter, self._bot_name, self._model, glossary_mod.transcription_prompt(glossary_mod.load(self._jobs)))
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


def dry_run(google: Any, days: int, email_domain: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """What the watcher would make of every Meet email in the last `days` days, without sending a bot or marking anything read. Each row: message_id, received_at, inviter, meeting_url, verdict. An invite that is only too old to act on today says what would have happened when it arrived."""
    now = now or datetime.now(timezone.utc)
    query = QUERY.replace("newer_than:1d", f"newer_than:{int(days)}d")
    rows = []
    for mid in google.gmail_message_ids(query, max_results=500):
        try:
            invite = parse_invite(google.gmail_message(mid))
        except NotAnInvite as e:
            rows.append({"message_id": mid, "received_at": None, "inviter": "", "meeting_url": "", "verdict": f"ignore: {e}"})
            continue
        stale = now - invite.received_at > FRESH_FOR
        reason = skip_reason(invite, invite.received_at if stale else now, email_domain)
        verdict = f"skip: {reason}" if reason else f"send a bot to {invite.meeting_url} (unless one is already in that call or the meeting is switched off)"
        if stale and not reason:
            verdict = "too old to act on now; on arrival it would " + verdict
        rows.append({"message_id": mid, "received_at": invite.received_at.isoformat(), "inviter": invite.inviter, "meeting_url": invite.meeting_url, "verdict": verdict})
    return rows


def main(argv: list[str] | None = None) -> int:
    """python -m recorder_glue.gmail_invites --dry-run --days 30: lists the Meet invite emails in recorder@'s inbox and what the watcher would do with each. Reads the same environment as the glue; creates no bots and writes nothing."""
    parser = argparse.ArgumentParser(prog="python -m recorder_glue.gmail_invites", description=main.__doc__)
    parser.add_argument("--dry-run", action="store_true", help="required: list what would happen, change nothing")
    parser.add_argument("--days", type=int, default=30, help="how far back to look (default 30)")
    args = parser.parse_args(argv)
    if not args.dry_run:
        parser.error("only --dry-run is supported; the live watcher runs inside the glue")
    from .config import Settings
    from .google_clients import GoogleClients

    s = Settings.from_env()
    google = GoogleClients(s.google_client_id, s.google_client_secret, s.google_refresh_token, s.google_youtube_refresh_token)
    try:
        rows = dry_run(google, args.days, s.email_domain)
    except Exception as e:  # noqa: BLE001
        if missing_gmail_scope(e):
            print("recorder@'s token lacks gmail.readonly. Re-run scripts/google_oauth_bootstrap.py and sign in as recorder@.", file=sys.stderr)
            return 2
        raise
    print(f"{len(rows)} Meet email(s) in the last {args.days} days (GMAIL_INVITE_WATCH={'on' if s.gmail_invite_watch else 'off'})")
    for r in rows:
        print(f"{r['received_at'] or '-'}  {r['message_id']}  {r['inviter'] or '-'}  {r['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

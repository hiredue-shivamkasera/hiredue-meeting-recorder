"""The recording rule and the reconcile loop.

A calendar event gets a bot when recorder@ is an attendee, at least one HireDue person (organizer or invitee) is on it, the event has a Google Meet link, its title does not carry the no-record tag, nobody switched it off on the dashboard, and it has not ended yet. A meeting that is already running gets a bot that joins straight away, which is how "add the recorder to a running meeting" works. Deciding is a pure function so the rule is testable without Attendee.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .attendee import AttendeeClient

log = logging.getLogger(__name__)

ACTIVE_BOT_STATES = {"scheduled", "staged", "joining", "joined_not_recording", "joined_recording", "joined_recording_paused", "waiting_room", "leaving", "post_processing"}
CANCELLABLE_BOT_STATES = {"scheduled", "staged"}


NO_HIREDUE_PERSON = "no HireDue person on the invite"


@dataclass(frozen=True)
class Rule:
    recorder_email: str
    no_rec_tag: str
    email_domain: str = "hiredue.com"

    def wants_bot(self, event: dict[str, Any], now: datetime | None = None, overrides: dict[str, bool] | None = None) -> bool:
        return self.skip_reason(event, now, overrides) is None

    def skip_reason(self, event: dict[str, Any], now: datetime | None = None, overrides: dict[str, bool] | None = None) -> str | None:
        """None when the event should get a bot, else the reason it does not, in words the dashboard shows as is."""
        now = now or datetime.now(timezone.utc)
        if event.get("is_deleted"):
            return "deleted"
        if (overrides or {}).get(event_key(event)) is False:
            return "switched off"
        if "meet.google.com/" not in (event.get("meeting_url") or ""):
            return "no Google Meet link"
        if self.no_rec_tag.lower() in (event.get("name") or "").lower():
            return "no-rec tag in the title"
        if not self._recorder_invited(event):
            return "recorder not invited"
        if not has_domain_person(event, self.recorder_email, self.email_domain):
            return NO_HIREDUE_PERSON
        start = _parse_time(event.get("start_time"))
        end = _parse_time(event.get("end_time"))
        if start is None:
            return "no start time"
        if start < now - timedelta(minutes=1) and (end is None or end <= now):
            return "already over"  # or started with no known end
        return None

    def _recorder_invited(self, event: dict[str, Any]) -> bool:
        attendees = event.get("attendees") or []
        for a in attendees:
            email = (a.get("email") if isinstance(a, dict) else a) or ""
            if email.lower() == self.recorder_email:
                return True
        organizer = ((event.get("raw") or {}).get("organizer") or {}).get("email", "")
        return organizer.lower() == self.recorder_email


def invite_people(event: dict[str, Any], recorder_email: str) -> list[tuple[str, str]]:
    """(email, display name or "") for the organizer, then every invitee who did not decline, lowercased and without duplicates. recorder@ and calendar resources (rooms, group calendars under *.calendar.google.com) are not people. Google does not list the organizer among the attendees Attendee passes on, so it comes from raw.organizer. Both the recording rule and who may watch a recording read the invite through this one function."""
    raw = event.get("raw") or {}
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for a in [raw.get("organizer") or {}, *(raw.get("attendees") or event.get("attendees") or [])]:
        email = ((a.get("email") if isinstance(a, dict) else a) or "").lower()
        if not email or email == recorder_email or email.endswith("calendar.google.com") or email in seen:
            continue
        if isinstance(a, dict) and a.get("responseStatus") == "declined":
            continue
        seen.add(email)
        out.append((email, (a.get("displayName") if isinstance(a, dict) else "") or ""))
    return out


def has_domain_person(event: dict[str, Any], recorder_email: str, email_domain: str) -> bool:
    """True when the organizer or an invitee who has not declined is a person at email_domain."""
    return any(email.endswith("@" + email_domain) for email, _ in invite_people(event, recorder_email))


def event_key(event: dict[str, Any]) -> str:
    """The Google event id when Attendee gives it, else Attendee's own id."""
    return event.get("platform_uuid") or event.get("id") or ""


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def build_bot_request(event: dict[str, Any], *, bot_name: str, transcription_model: str, initial_wait_seconds: int = 1200, now: datetime | None = None) -> dict[str, Any]:
    """A meeting that has not started is handed to Attendee by calendar_event_id, so it joins at the event's start. One that has already started is handed over by meeting_url instead: Attendee derives join_at from the event and rejects any join_at in the past, even by seconds, and it refuses meeting_url alongside calendar_event_id."""
    title = (event.get("name") or "Meeting")[:200]
    now = now or datetime.now(timezone.utc)
    start = _parse_time(event.get("start_time"))
    started = start is not None and start <= now
    handle = {"meeting_url": event.get("meeting_url") or ""} if started else {"calendar_event_id": event["id"]}
    return {
        "bot_name": bot_name,
        **handle,
        "deduplication_key": f"event:{event['id']}",
        "metadata": {"event_id": event["id"], "title": title, "start_time": event.get("start_time") or ""},
        "recording_settings": {"format": "mp4", "view": "speaker_view"},
        "transcription_settings": {"openai": {"model": transcription_model}},
        "google_meet_settings": {"use_login": True, "login_mode": "always"},
        "automatic_leave_settings": {
            # Long on purpose: people join late. The glue sends the bot away 5 minutes after the last human leaves (see app.py), so this only matters when nobody ever shows up.
            "only_participant_in_meeting_timeout_seconds": initial_wait_seconds,
            "waiting_room_timeout_seconds": 900,
            "silence_timeout_seconds": 1800,
            "silence_activate_after_seconds": 1800,
        },
    }


def active_bots(event: dict[str, Any]) -> list[dict[str, Any]]:
    return [b for b in event.get("bots") or [] if (b.get("state") or "") in ACTIVE_BOT_STATES]


def reconcile(client: AttendeeClient, rule: Rule, events: list[dict[str, Any]], *, bot_name: str, transcription_model: str, now: datetime | None = None, initial_wait_seconds: int = 1200, overrides: dict[str, bool] | None = None, live_event_ids: set[str] | None = None, finished_event_ids: set[str] | None = None) -> dict[str, int]:
    """Create or cancel bots so each event matches the rule. Returns counts for logging and tests. live_event_ids are the event ids carried in the metadata of bots that are still active: a bot sent into an already-running meeting is created by meeting_url, so Attendee does not link it to the event and it would otherwise be created again on every sync. finished_event_ids are events whose recording already happened (a job exists) or whose bot the glue sent home after everyone left; without them the sync would send a fresh bot into the empty meeting for as long as the event's time window lasts."""
    counts = {"created": 0, "cancelled": 0, "unchanged": 0}
    for event in events:
        wants = rule.wants_bot(event, now, overrides)
        existing = active_bots(event)
        if not existing and event["id"] in (live_event_ids or set()):
            counts["unchanged"] += 1
            continue
        if not existing and event["id"] in (finished_event_ids or set()):
            counts["unchanged"] += 1  # the meeting was recorded, or the glue sent its bot home because everyone left; the event's time window is not a reason to send another
            continue
        if wants and not existing:
            try:
                bot = client.create_bot(build_bot_request(event, bot_name=bot_name, transcription_model=transcription_model, initial_wait_seconds=initial_wait_seconds, now=now))
                log.info("bot %s scheduled for event %s (%s)", bot.get("id"), event["id"], event.get("name"))
                counts["created"] += 1
            except Exception:
                log.exception("could not schedule bot for event %s", event["id"])
        elif not wants and existing:
            for bot in existing:
                if bot.get("state") in CANCELLABLE_BOT_STATES:
                    client.delete_bot(bot["id"])
                    log.info("bot %s cancelled for event %s", bot["id"], event["id"])
                    counts["cancelled"] += 1
        else:
            counts["unchanged"] += 1
    return counts

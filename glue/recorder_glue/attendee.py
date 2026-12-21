"""Thin client for the parts of Attendee's REST API the glue uses. Errors raise httpx.HTTPStatusError so callers can retry."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterator

import httpx

# Recordings uploaded from the website (uploads.py) have ids like up_x3k; Attendee never made them. Every call below that names a bot goes through _bot, so a code path that forgets to check fails here instead of asking Attendee about an id it never issued.
UPLOAD_ID_PREFIX = "up_"


class NotAnAttendeeBot(ValueError):
    """An uploaded recording's id reached a call meant for Attendee's bots."""


def is_upload_id(bot_id: str | None) -> bool:
    return str(bot_id or "").startswith(UPLOAD_ID_PREFIX)


def _bot(bot_id: str) -> str:
    if is_upload_id(bot_id):
        raise NotAnAttendeeBot(f"{bot_id} is an uploaded recording, not an Attendee bot")
    return bot_id


class AttendeeClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 60.0):
        self._http = httpx.Client(base_url=f"{base_url}/api/v1", headers={"Authorization": f"Token {api_key}", "Content-Type": "application/json"}, timeout=timeout)

    def calendar_events(self, calendar_id: str, updated_after: datetime | None = None) -> Iterator[dict[str, Any]]:
        params: dict[str, str] = {"calendar_id": calendar_id}
        if updated_after is not None:
            params["updated_after"] = updated_after.isoformat()
        url: str | None = "/calendar_events"
        while url:
            r = self._http.get(url, params=params if url == "/calendar_events" else None)
            r.raise_for_status()
            body = r.json()
            yield from body.get("results", [])
            url = body.get("next")

    def ping(self) -> str:
        r = self._http.get("/bots", params={"limit": 1})
        r.raise_for_status()
        return f"HTTP {r.status_code}"

    def calendar(self, calendar_id: str) -> dict[str, Any]:
        r = self._http.get(f"/calendars/{calendar_id}")
        r.raise_for_status()
        return r.json()

    def request_calendar_sync(self, calendar_id: str) -> None:
        """Attendee has no sync endpoint, but any PATCH of a calendar enqueues a sync at once (calendars_api_views.py at the pinned commit); an empty body changes nothing else."""
        r = self._http.patch(f"/calendars/{calendar_id}", json={})
        r.raise_for_status()

    def active_bots(self) -> list[dict[str, Any]]:
        """Bots that are in a call or about to be: anything not finished."""
        out = []
        url: str | None = "/bots"
        while url:
            r = self._http.get(url)
            r.raise_for_status()
            body = r.json()
            out.extend(b for b in body.get("results", []) if b.get("state") not in ("ended", "fatal_error", "data_deleted"))
            nxt = body.get("next")
            url = nxt.split("/api/v1", 1)[1] if nxt and "/api/v1" in nxt else None
        return out

    def participant_events(self, bot_id: str) -> list[dict[str, Any]]:
        """Every join/leave Meet reported for this bot, oldest first; empty if Attendee has nothing."""
        _bot(bot_id)
        out: list[dict[str, Any]] = []
        url: str | None = f"/bots/{bot_id}/participant_events"
        while url:
            r = self._http.get(url)
            if r.status_code >= 400:
                return out
            body = r.json()
            out.extend(body.get("results", []))
            nxt = body.get("next")
            url = nxt.split("/api/v1", 1)[1] if nxt and "/api/v1" in nxt else None
        return sorted(out, key=lambda e: e.get("timestamp_ms", 0))

    def participant_names(self, bot_id: str) -> list[str]:
        """Distinct names of the humans Meet showed in the call, in order of first appearance."""
        _bot(bot_id)
        names: list[str] = []
        for ev in self.participant_events(bot_id):
            n = (ev.get("participant_name") or "").strip()
            if n and n not in names:
                names.append(n)
        return names

    def humans_present(self, bot_id: str, bot_name: str) -> int:
        """How many people are in the call right now: joins minus leaves per participant, the bot itself excluded."""
        _bot(bot_id)
        present: set[str] = set()
        for ev in self.participant_events(bot_id):
            if (ev.get("participant_name") or "") == bot_name:
                continue
            uuid = ev.get("participant_uuid") or ev.get("participant_name") or ""
            if ev.get("event_type") == "join":
                present.add(uuid)
            elif ev.get("event_type") == "leave":
                present.discard(uuid)
        return len(present)

    def leave(self, bot_id: str) -> bool:
        _bot(bot_id)
        r = self._http.post(f"/bots/{bot_id}/leave")
        return r.status_code < 400

    def create_bot(self, payload: dict[str, Any]) -> dict[str, Any]:
        r = self._http.post("/bots", json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Attendee refused the bot ({r.status_code}): {r.text[:500]}")
        return r.json()

    def delete_bot(self, bot_id: str) -> None:
        _bot(bot_id)
        r = self._http.delete(f"/bots/{bot_id}")
        if r.status_code not in (200, 204, 404):
            r.raise_for_status()

    def get_bot(self, bot_id: str) -> dict[str, Any]:
        _bot(bot_id)
        r = self._http.get(f"/bots/{bot_id}")
        r.raise_for_status()
        return r.json()

    def recording(self, bot_id: str) -> dict[str, Any]:
        _bot(bot_id)
        r = self._http.get(f"/bots/{bot_id}/recording")
        r.raise_for_status()
        return r.json()

    def transcript(self, bot_id: str) -> list[dict[str, Any]]:
        _bot(bot_id)
        r = self._http.get(f"/bots/{bot_id}/transcript")
        r.raise_for_status()
        return r.json()

    def delete_data(self, bot_id: str) -> None:
        _bot(bot_id)
        r = self._http.post(f"/bots/{bot_id}/delete_data")
        if r.status_code not in (200, 204):
            r.raise_for_status()

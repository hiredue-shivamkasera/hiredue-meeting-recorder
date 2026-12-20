"""Notices that recorder@'s Google Calendar changed, so the glue can make Attendee resync within a minute instead of waiting on Google's push notification, which has arrived 14 minutes late and, when its channel lapses, leaves Attendee's 24-hour periodic sync as the only fallback. It does not decide who gets a bot: that stays with calendar_sync once Attendee has the new events."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

# Each look reaches back this far past the previous one, so an edit Google stamps a little before our clock (skew, or a slow write) is not missed; the seen set stops it counting twice.
OVERLAP = timedelta(minutes=2)

# How often the glue looks. Two minutes is the promise for "add the recorder to a running meeting", and Attendee's own sync plus the webhook back take about two seconds.
WATCH_INTERVAL_SECONDS = 60


class CalendarWatch:
    def __init__(self, list_changes: Callable[[datetime], list[dict[str, str]]]):
        self._list_changes = list_changes
        self._since: datetime | None = None
        self._seen: set[tuple[str, str]] = set()

    def changed(self, now: datetime) -> bool:
        """True when some event was created, edited or deleted since the previous call. The first call only sets the starting point: on startup the glue already runs a full sync."""
        if self._since is None:
            self._since = now
            return False
        items = self._list_changes(self._since - OVERLAP)
        current = {(i.get("id", ""), i.get("updated", "")) for i in items}
        fresh = current - self._seen
        self._seen = current  # anything older than the overlap is no longer returned, so the set stays small
        self._since = now
        return bool(fresh)

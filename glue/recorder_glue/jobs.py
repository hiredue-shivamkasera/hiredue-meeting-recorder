"""Per-bot job state in SQLite so a restart resumes at the failed step instead of uploading twice."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any


class JobStore:
    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS jobs (bot_id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}', last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            c.execute("CREATE TABLE IF NOT EXISTS seen_webhooks (idempotency_key TEXT PRIMARY KEY, received_at TEXT NOT NULL)")
            # Per-meeting "record" switch flipped from the dashboard. Keyed by the Google event id so it survives Attendee re-syncs.
            c.execute("CREATE TABLE IF NOT EXISTS event_overrides (event_key TEXT PRIMARY KEY, record INTEGER NOT NULL, set_by TEXT, updated_at TEXT NOT NULL)")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self._path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def seen_before(self, idempotency_key: str) -> bool:
        if not idempotency_key:
            return False
        with self._lock, self._conn() as c:
            row = c.execute("SELECT 1 FROM seen_webhooks WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if row:
                return True
            c.execute("INSERT INTO seen_webhooks VALUES (?, ?)", (idempotency_key, self._now()))
            return False

    def forget_seen(self, idempotency_key: str) -> None:
        """Undoes seen_before for work that failed, so it is picked up again."""
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM seen_webhooks WHERE idempotency_key = ?", (idempotency_key,))

    def set_override(self, event_key: str, record: bool, set_by: str = "") -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO event_overrides VALUES (?, ?, ?, ?) ON CONFLICT(event_key) DO UPDATE SET record = excluded.record, set_by = excluded.set_by, updated_at = excluded.updated_at", (event_key, int(record), set_by, self._now()))

    def overrides(self) -> dict[str, bool]:
        with self._lock, self._conn() as c:
            return {r["event_key"]: bool(r["record"]) for r in c.execute("SELECT event_key, record FROM event_overrides").fetchall()}

    def seed(self, bot_id: str, **state: Any) -> None:
        """Creates the job row with state already filled, for bots the dashboard starts outside the calendar."""
        self.upsert(bot_id)
        self.save_state(bot_id, **state)

    def upsert(self, bot_id: str, kind: str = "recording") -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO jobs (bot_id, kind, status, created_at, updated_at) VALUES (?, ?, 'queued', ?, ?) ON CONFLICT(bot_id) DO UPDATE SET status = CASE WHEN jobs.status = 'done' THEN 'done' ELSE 'queued' END, updated_at = excluded.updated_at",
                (bot_id, kind, self._now(), self._now()),
            )

    def get(self, bot_id: str) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
            return dict(row) | {"state": json.loads(row["state"])} if row else None

    def state(self, bot_id: str) -> dict[str, Any]:
        job = self.get(bot_id)
        return job["state"] if job else {}

    def save_state(self, bot_id: str, **updates: Any) -> dict[str, Any]:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT state FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
            state = json.loads(row["state"]) if row else {}
            state.update(updates)
            c.execute("UPDATE jobs SET state = ?, updated_at = ? WHERE bot_id = ?", (json.dumps(state), self._now(), bot_id))
            return state

    def mark(self, bot_id: str, status: str, error: str | None = None, bump_attempts: bool = False) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "UPDATE jobs SET status = ?, last_error = ?, attempts = attempts + ?, updated_at = ? WHERE bot_id = ?",
                (status, error, 1 if bump_attempts else 0, self._now(), bot_id),
            )

    def reset_for_retry(self, bot_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE jobs SET status = 'queued', updated_at = ? WHERE bot_id = ?", (self._now(), bot_id))

    def pending(self) -> list[str]:
        with self._conn() as c:
            return [r["bot_id"] for r in c.execute("SELECT bot_id FROM jobs WHERE status IN ('queued', 'running') ORDER BY created_at")]

    def recorded_event_ids(self) -> set[str]:
        """Calendar events that already produced a recording job the glue acted on. A job the glue skipped because nobody joined does not count, so a meeting whose first bot was dropped by Meet can still get a second one."""
        out: set[str] = set()
        for row in self.recent(2000):
            st = row.get("state") or {}
            eid = (st.get("meta") or {}).get("event_id")
            if eid and not st.get("skipped"):
                out.add(eid)
        return out

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) | {"state": json.loads(r["state"])} for r in rows]

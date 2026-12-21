"""Per-bot job state in SQLite so a restart resumes at the failed step instead of uploading twice."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

# Page caches (memo) are dropped whenever this store writes; the TTL only covers writes made outside it, such as a person editing the database by hand.
MEMO_TTL_S = 30


def _writes(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Marks a JobStore method that changes what pages list. The generation moves before and after the write, so a memo computed while the write is in flight is never kept."""
    def wrapper(self: "JobStore", *args: Any, **kwargs: Any) -> Any:
        self._bump()
        try:
            return fn(self, *args, **kwargs)
        finally:
            self._bump()
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


class JobStore:
    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        self._gen_lock = threading.Lock()  # += is not atomic across threads; a lost bump could leave a stale memo in place
        self._gen = 0  # bumped by every write that changes what a page lists; memo() entries from an older generation are thrown away
        self._memo: dict[str, tuple[int, float, Any]] = {}
        self._memo_lock = threading.Lock()
        with self._conn() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS jobs (bot_id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}', last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            c.execute("CREATE TABLE IF NOT EXISTS seen_webhooks (idempotency_key TEXT PRIMARY KEY, received_at TEXT NOT NULL)")
            # Per-meeting "record" switch flipped from the dashboard. Keyed by the Google event id so it survives Attendee re-syncs.
            c.execute("CREATE TABLE IF NOT EXISTS event_overrides (event_key TEXT PRIMARY KEY, record INTEGER NOT NULL, set_by TEXT, updated_at TEXT NOT NULL)")
            # People given access to one recording on its Access panel, on top of founders and HireDue invitees (see access.py).
            c.execute("CREATE TABLE IF NOT EXISTS recording_access (bot_id TEXT NOT NULL, email TEXT NOT NULL, added_by TEXT, added_at TEXT NOT NULL, PRIMARY KEY (bot_id, email))")
            # The Vocabulary page's word list (glossary.py): one row, replaced on every save.
            # Calendar events whose recorder could not be created (a remake deleted the old bot and the create failed, or a plain create failed). Every sync retries them until a bot exists or the meeting no longer wants one.
            c.execute("CREATE TABLE IF NOT EXISTS needs_bot (event_id TEXT PRIMARY KEY, title TEXT, reason TEXT, since TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS glossary (id INTEGER PRIMARY KEY CHECK (id = 1), text TEXT NOT NULL, updated_by TEXT, updated_at TEXT NOT NULL)")
            # v8: soft delete. deleted_at hides a recording from everyone but founders; purged_at marks the tombstone left once its files are gone (purge), which stops the pipeline, the webhook and calendar sync from bringing it back.
            have = {r["name"] for r in c.execute("PRAGMA table_info(jobs)")}
            for col in ("deleted_at", "deleted_by", "purged_at", "purging_at"):
                if col not in have:
                    c.execute(f"ALTER TABLE jobs ADD COLUMN {col} TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS jobs_deleted ON jobs (deleted_at)")

    def _bump(self) -> None:
        with self._gen_lock:
            self._gen += 1

    def memo(self, key: str, compute: Callable[[], Any]) -> Any:
        """compute() once per write generation (or MEMO_TTL_S), shared by every request: the Meetings, Directories and Calendar pages all start from the same listing, and reading it means parsing every job's JSON. Callers must not mutate what it returns."""
        gen = self._gen
        with self._memo_lock:
            hit = self._memo.get(key)
            if hit and hit[0] == gen and time.monotonic() - hit[1] < MEMO_TTL_S:
                return hit[2]
        value = compute()
        with self._memo_lock:
            if self._gen == gen:  # a write landed while computing; do not store a value that may predate it
                if any(g != gen for g, _, _ in self._memo.values()):
                    self._memo = {k: v for k, v in self._memo.items() if v[0] == gen}
                self._memo[key] = (gen, time.monotonic(), value)
        return value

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

    @_writes
    def add_viewer(self, bot_id: str, email: str, added_by: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT OR IGNORE INTO recording_access VALUES (?, ?, ?, ?)", (bot_id, email.lower(), added_by, self._now()))

    @_writes
    def remove_viewer(self, bot_id: str, email: str) -> bool:
        with self._lock, self._conn() as c:
            return c.execute("DELETE FROM recording_access WHERE bot_id = ? AND email = ?", (bot_id, email.lower())).rowcount > 0

    def viewers(self, bot_id: str) -> list[dict[str, str]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT email, added_by, added_at FROM recording_access WHERE bot_id = ? ORDER BY added_at", (bot_id,))]

    def all_viewers(self) -> dict[str, set[str]]:
        """Every explicit grant, by bot id, so a list page checks access without one query per row."""
        out: dict[str, set[str]] = {}
        with self._conn() as c:
            for r in c.execute("SELECT bot_id, email FROM recording_access"):
                out.setdefault(r["bot_id"], set()).add(r["email"])
        return out

    def glossary(self) -> dict[str, Any]:
        """The stored word list as {text, updated_by, updated_at}; text is '' before anyone saved one."""
        with self._conn() as c:
            row = c.execute("SELECT text, updated_by, updated_at FROM glossary WHERE id = 1").fetchone()
        return dict(row) if row else {"text": "", "updated_by": "", "updated_at": ""}

    def save_glossary(self, text: str, by: str) -> dict[str, Any]:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO glossary (id, text, updated_by, updated_at) VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET text = excluded.text, updated_by = excluded.updated_by, updated_at = excluded.updated_at", (text, by, self._now()))
        return self.glossary()

    def needs_bot(self) -> dict[str, dict[str, str]]:
        """event_id to {title, reason, since} for every meeting still waiting for its recorder."""
        with self._conn() as c:
            return {r["event_id"]: {"title": r["title"] or "", "reason": r["reason"] or "", "since": r["since"]} for r in c.execute("SELECT * FROM needs_bot ORDER BY since")}

    def mark_needs_bot(self, event_id: str, title: str, reason: str) -> None:
        """Keeps the first time it went missing; the reason is the latest failure."""
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO needs_bot VALUES (?, ?, ?, ?) ON CONFLICT(event_id) DO UPDATE SET title = excluded.title, reason = excluded.reason", (event_id, title, reason[:300], self._now()))

    def clear_needs_bot(self, event_ids: set[str]) -> None:
        if not event_ids:
            return
        with self._lock, self._conn() as c:
            c.executemany("DELETE FROM needs_bot WHERE event_id = ?", [(e,) for e in event_ids])

    def _write(self, c: sqlite3.Connection, bot_id: str, state: dict[str, Any], touch: bool) -> None:
        """touch=False leaves updated_at alone: background bookkeeping (thumbnails, the YouTube check) must not reorder lists sorted by it, such as the Health page's recent jobs."""
        if touch:
            c.execute("UPDATE jobs SET state = ?, updated_at = ? WHERE bot_id = ? AND purged_at IS NULL", (json.dumps(state), self._now(), bot_id))
        else:
            c.execute("UPDATE jobs SET state = ? WHERE bot_id = ? AND purged_at IS NULL", (json.dumps(state), bot_id))

    @_writes
    def set_action(self, bot_id: str, action: str, *, touch: bool = True, **fields: Any) -> dict[str, Any]:
        """Merges fields into state['actions'][action] under the lock, so the web thread queuing an action and the worker finishing another never overwrite each other's entry."""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT state FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
            state = json.loads(row["state"]) if row else {}
            actions = state.setdefault("actions", {})
            actions[action] = {**actions.get(action, {}), **fields}
            self._write(c, bot_id, state, touch)
            return actions[action]

    @_writes
    def queue_action(self, bot_id: str, action: str, by: str, blocker: Callable[[dict[str, Any]], str | None], again: bool = False) -> tuple[dict[str, Any], bool]:
        """Check-and-set under the lock, so two clicks at once queue one action. Raises ValueError with blocker's reason; returns (current entry, False) when the action is already queued, running or done. again=True lets a done action run once more (Regenerate notes), while a queued or running one still is not queued twice."""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT state FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
            state = json.loads(row["state"]) if row else {}
            reason = blocker(state)
            if reason:
                raise ValueError(reason)
            actions = state.setdefault("actions", {})
            current = actions.get(action) or {}
            if current.get("status") in (("queued", "running") if again else ("queued", "running", "done")):
                return current, False
            actions[action] = {**current, "status": "queued", "error": None, "by": by, "at": self._now()}
            self._write(c, bot_id, state, touch=not again)  # a repeatable action (Regenerate notes) moves updated_at only when its result is written
            return actions[action], True

    def pending_actions(self) -> list[tuple[str, str]]:
        """(bot_id, action) for every on-demand action that was queued or running when the glue stopped."""
        out = []
        for row in self.recent(5000):
            for name, a in (row["state"].get("actions") or {}).items():
                if a.get("status") in ("queued", "running"):
                    out.append((row["bot_id"], name))
        return out

    def seed(self, bot_id: str, **state: Any) -> None:
        """Creates the job row with state already filled, for bots the dashboard starts outside the calendar."""
        self.upsert(bot_id)
        self.save_state(bot_id, **state)

    @_writes
    def upsert(self, bot_id: str, kind: str = "recording") -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO jobs (bot_id, kind, status, created_at, updated_at) VALUES (?, ?, 'queued', ?, ?) ON CONFLICT(bot_id) DO UPDATE SET status = CASE WHEN jobs.status = 'done' THEN 'done' ELSE 'queued' END, updated_at = excluded.updated_at WHERE jobs.deleted_at IS NULL",
                (bot_id, kind, self._now(), self._now()),
            )

    def get(self, bot_id: str) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
            return dict(row) | {"state": json.loads(row["state"])} if row else None

    def state(self, bot_id: str) -> dict[str, Any]:
        job = self.get(bot_id)
        return job["state"] if job else {}

    @_writes
    def save_state(self, bot_id: str, *, touch: bool = True, **updates: Any) -> dict[str, Any]:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT state FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
            state = json.loads(row["state"]) if row else {}
            state.update(updates)
            self._write(c, bot_id, state, touch)
            return state

    @_writes
    def backfill_blurbs(self, make: Callable[[str], str]) -> int:
        """Writes state['blurb'] = make(notes_md) for recordings whose notes were written before blurbs existed, and returns how many. Leaves updated_at alone and skips rows that already have one (even ''), so running it at every start-up only reads."""
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT bot_id, json_extract(state, '$.notes_md') AS notes FROM jobs WHERE json_type(state, '$.blurb') IS NULL AND coalesce(json_extract(state, '$.notes_md'), '') <> ''").fetchall()
            for r in rows:
                c.execute("UPDATE jobs SET state = json_set(state, '$.blurb', ?) WHERE bot_id = ?", (make(r["notes"]), r["bot_id"]))
        return len(rows)

    def light_state(self, bot_id: str) -> dict[str, Any] | None:
        """The state without transcript and notes text, for access checks on routes that do not show them; None when there is no such job."""
        with self._conn() as c:
            row = c.execute("SELECT json_remove(state, '$.transcript_lines', '$.transcript_raw', '$.notes_md') AS state FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
        return json.loads(row["state"]) if row else None

    def image_info(self, bot_id: str) -> dict[str, Any] | None:
        """Only what the thumbnail and sprite routes need (the invite list for the access check, the blob names and thumb_v), pulled out by SQLite so a grid of 40 images never parses 40 states; None when there is no such job."""
        with self._conn() as c:
            row = c.execute("SELECT json_extract(state, '$.event.people') AS people, json_extract(state, '$.thumb') AS thumb, json_extract(state, '$.thumb_v') AS thumb_v, json_extract(state, '$.strip.blob') AS strip, deleted_at, purged_at FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
        if not row:
            return None
        return {"people": json.loads(row["people"]) if row["people"] else [], "thumb": row["thumb"], "thumb_v": row["thumb_v"] or 0, "strip": row["strip"], "deleted_at": row["deleted_at"], "purged_at": row["purged_at"]}

    @_writes
    def drop_state(self, bot_id: str, *keys: str, touch: bool = True) -> dict[str, Any]:
        """Removes keys from the state, for steps that must run again (a YouTube video that YouTube took down)."""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT state FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
            state = json.loads(row["state"]) if row else {}
            for k in keys:
                state.pop(k, None)
            self._write(c, bot_id, state, touch)
            return state

    @_writes
    def mark(self, bot_id: str, status: str, error: str | None = None, bump_attempts: bool = False) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "UPDATE jobs SET status = ?, last_error = ?, attempts = attempts + ?, updated_at = ? WHERE bot_id = ? AND purged_at IS NULL",
                (status, error, 1 if bump_attempts else 0, self._now(), bot_id),
            )

    @_writes
    def reset_for_retry(self, bot_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE jobs SET status = 'queued', updated_at = ? WHERE bot_id = ? AND deleted_at IS NULL", (self._now(), bot_id))

    def pending(self) -> list[str]:
        with self._conn() as c:
            return [r["bot_id"] for r in c.execute("SELECT bot_id FROM jobs WHERE status IN ('queued', 'running') AND deleted_at IS NULL ORDER BY created_at")]

    def recorded_event_ids(self) -> set[str]:
        """Calendar events that already produced a recording job the glue acted on. A job the glue skipped because nobody joined does not count, so a meeting whose first bot was dropped by Meet can still get a second one."""
        out: set[str] = set()
        for row in self.recent(2000, include_deleted=True):  # a deleted or purged recording still happened: its meeting must not get another bot
            st = row.get("state") or {}
            eid = (st.get("meta") or {}).get("event_id")
            if eid and not st.get("skipped"):
                out.add(eid)
        return out

    LIGHT = "json_set(json_remove(state, '$.transcript_lines', '$.transcript_raw', '$.notes_md'), '$.notes_md', CASE WHEN coalesce(json_extract(state, '$.notes_md'), '') <> '' THEN 'y' ELSE '' END)"

    def listing(self, limit: int = 5000, include_deleted: bool = False) -> list[dict[str, Any]]:
        """recent() without each recording's transcript and notes text, for pages that list recordings: a 400-recording library would otherwise parse tens of megabytes of transcript per page view. state['notes_md'] is 'y' or '' so "has notes" still reads true or false. Deleted recordings are left out here, in SQL, so every page, count, folder and background pass built on it skips them without a lookup per row; founders find them with deleted()."""
        with self._conn() as c:
            where = "" if include_deleted else "WHERE deleted_at IS NULL"
            rows = c.execute(f"SELECT bot_id, kind, status, attempts, last_error, created_at, updated_at, {self.LIGHT} AS state FROM jobs {where} ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) | {"state": json.loads(r["state"])} for r in rows]

    def recent(self, limit: int = 50, include_deleted: bool = False) -> list[dict[str, Any]]:
        where = "" if include_deleted else "WHERE deleted_at IS NULL"
        with self._conn() as c:
            rows = c.execute(f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) | {"state": json.loads(r["state"])} for r in rows]

    # v8: soft delete (founders only, enforced by the routes), restore, and the tombstone the purge leaves.

    def deleted(self) -> list[dict[str, Any]]:
        """Recordings deleted but not yet purged, most recently deleted first, with the light state listing() gives: the Recently deleted list."""
        with self._conn() as c:
            rows = c.execute(f"SELECT bot_id, kind, status, created_at, updated_at, deleted_at, deleted_by, purging_at, {self.LIGHT} AS state FROM jobs WHERE deleted_at IS NOT NULL AND purged_at IS NULL ORDER BY deleted_at DESC").fetchall()
            return [dict(r) | {"state": json.loads(r["state"])} for r in rows]

    def deleted_event_ids(self) -> frozenset[str]:
        """Calendar events whose recording was deleted (or purged), so the calendar shows them neither as recorded nor as missed."""
        with self._conn() as c:
            return frozenset(r[0] for r in c.execute("SELECT json_extract(state, '$.meta.event_id') FROM jobs WHERE deleted_at IS NOT NULL") if r[0])

    def is_deleted(self, bot_id: str) -> bool:
        """True for a recording that is deleted (restorable or already purged)."""
        with self._conn() as c:
            row = c.execute("SELECT deleted_at FROM jobs WHERE bot_id = ?", (bot_id,)).fetchone()
        return bool(row and row["deleted_at"])

    @_writes
    def soft_delete(self, bot_id: str, by: str) -> bool:
        """Hides the recording and cancels its queued YouTube, Drive and Doc actions (a running one finishes; the action thread skips deleted recordings before starting). False when there is no such live recording."""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT state FROM jobs WHERE bot_id = ? AND deleted_at IS NULL", (bot_id,)).fetchone()
            if not row:
                return False
            state = json.loads(row["state"])
            for name, a in (state.get("actions") or {}).items():
                if a.get("status") == "queued":
                    state["actions"][name] = {**a, "status": "", "error": None}
            c.execute("UPDATE jobs SET deleted_at = ?, deleted_by = ?, state = ? WHERE bot_id = ?", (self._now(), by, json.dumps(state), bot_id))
            return True

    @_writes
    def restore(self, bot_id: str) -> bool:
        """Undoes soft_delete; False when the recording is not deleted, or its purge has started (purging_at: some of its files may already be gone) or finished."""
        with self._lock, self._conn() as c:
            return c.execute("UPDATE jobs SET deleted_at = NULL, deleted_by = NULL WHERE bot_id = ? AND deleted_at IS NOT NULL AND purged_at IS NULL AND purging_at IS NULL", (bot_id,)).rowcount > 0

    @_writes
    def mark_purging(self, bot_id: str) -> bool:
        """The first step of a purge, before any file is touched: from here on the recording can no longer be restored. True when the row is deleted and not yet purged (a purge already started may be resumed)."""
        with self._lock, self._conn() as c:
            return c.execute("UPDATE jobs SET purging_at = coalesce(purging_at, ?) WHERE bot_id = ? AND deleted_at IS NOT NULL AND purged_at IS NULL", (self._now(), bot_id)).rowcount > 0

    def purge_due(self, before: str) -> list[str]:
        """Bot ids deleted before this ISO time, plus any whose purge started and did not finish, not yet purged, oldest first."""
        with self._conn() as c:
            return [r["bot_id"] for r in c.execute("SELECT bot_id FROM jobs WHERE deleted_at IS NOT NULL AND (deleted_at < ? OR purging_at IS NOT NULL) AND purged_at IS NULL ORDER BY deleted_at", (before,))]

    @_writes
    def tombstone(self, bot_id: str, **extra: Any) -> bool:
        """Replaces a deleted recording's row with what must outlive it: its id, title, meeting (event id), who deleted it and when it was purged. Transcript, notes, links and every other field go. The row stays so webhooks, the pipeline and calendar sync find it and do nothing. False unless the recording is deleted and not yet purged."""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT state FROM jobs WHERE bot_id = ? AND deleted_at IS NOT NULL AND purged_at IS NULL", (bot_id,)).fetchone()
            if not row:
                return False
            meta = json.loads(row["state"]).get("meta") or {}
            keep = {"meta": {"title": meta.get("title") or "", "event_id": meta.get("event_id") or ""}, "purged": True, **extra}
            c.execute("UPDATE jobs SET state = ?, status = 'purged', last_error = NULL, purged_at = ? WHERE bot_id = ?", (json.dumps(keep), self._now(), bot_id))
            return True

    @_writes
    def forget(self, bot_id: str) -> None:
        """Deletes the row outright. Only for rows that should never have existed, such as a daily-check (canary) bot that reached the pipeline."""
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM jobs WHERE bot_id = ?", (bot_id,))
            c.execute("DELETE FROM recording_access WHERE bot_id = ?", (bot_id,))

    @_writes
    def drop_viewers(self, bot_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM recording_access WHERE bot_id = ?", (bot_id,))

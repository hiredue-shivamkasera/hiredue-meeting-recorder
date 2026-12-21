"""Folders the team files recordings into, stored in the glue's SQLite file next to the jobs. A recording can sit in any number of folders (table recording_folders). It knows nothing about who may see a recording: callers pass the set of bot ids the viewer can see and folders filter by it."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

MAX_NAME = 100
# The soft pastel colours a folder can carry (DESIGN.md, Folder colours); each has a light and a dark pair of CSS tokens (.fc-<name> in input.css). None is the default.
COLORS = ("yellow", "peach", "rose", "lavender", "sky", "mint", "sage", "sand")


class FolderError(ValueError):
    """A request the folder rules refuse: empty name, a cycle, or deleting a folder that is not empty."""


class FolderStore:
    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS folders (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, parent_id INTEGER REFERENCES folders(id), created_by TEXT, created_at TEXT NOT NULL)")
            # v2's one-folder-per-recording table. Left in place, unread after the copy below, so a rollback to v2 still finds its folders.
            c.execute("CREATE TABLE IF NOT EXISTS recording_folder (bot_id TEXT PRIMARY KEY, folder_id INTEGER NOT NULL REFERENCES folders(id))")
            c.execute("CREATE TABLE IF NOT EXISTS recording_folders (bot_id TEXT NOT NULL, folder_id INTEGER NOT NULL REFERENCES folders(id), added_by TEXT, added_at TEXT NOT NULL, PRIMARY KEY (bot_id, folder_id))")
            c.execute("CREATE TABLE IF NOT EXISTS folder_migrations (name TEXT PRIMARY KEY, at TEXT NOT NULL)")
            # Copied once, not on every start: a membership someone removed after the copy must not come back from the old table at the next restart.
            if not c.execute("SELECT 1 FROM folder_migrations WHERE name = 'recording_folders'").fetchone():
                now = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO recording_folders SELECT r.bot_id, r.folder_id, 'v2', ? FROM recording_folder r JOIN folders f ON f.id = r.folder_id", (now,))
                c.execute("INSERT INTO folder_migrations VALUES ('recording_folders', ?)", (now,))
            # v6: a colour per folder. ALTER TABLE has no IF NOT EXISTS, so look at the columns first; a second start, or two processes starting together, changes nothing.
            if "color" not in {r["name"] for r in c.execute("PRAGMA table_info(folders)")}:
                try:
                    c.execute("ALTER TABLE folders ADD COLUMN color TEXT")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e):
                        raise
            # Which coloured folder a recording takes its colour from, when it sits in more than one. A missing row means the default (views.recording_colors).
            c.execute("CREATE TABLE IF NOT EXISTS recording_color (bot_id TEXT PRIMARY KEY, folder_id INTEGER NOT NULL, set_by TEXT, set_at TEXT NOT NULL)")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self._path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c

    @staticmethod
    def _name(name: str) -> str:
        name = " ".join((name or "").split())
        if not name:
            raise FolderError("A folder needs a name")
        if len(name) > MAX_NAME:
            raise FolderError(f"Folder names stop at {MAX_NAME} characters")
        return name

    def _require(self, c: sqlite3.Connection, folder_id: int | None) -> None:
        if folder_id is not None and not c.execute("SELECT 1 FROM folders WHERE id = ?", (folder_id,)).fetchone():
            raise KeyError(f"no folder {folder_id}")

    def get(self, folder_id: int) -> dict[str, Any]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
        if not row:
            raise KeyError(f"no folder {folder_id}")
        return dict(row)

    def create(self, name: str, parent_id: int | None, by: str) -> dict[str, Any]:
        name = self._name(name)
        with self._lock, self._conn() as c:
            self._require(c, parent_id)
            cur = c.execute("INSERT INTO folders (name, parent_id, created_by, created_at) VALUES (?, ?, ?, ?)", (name, parent_id, by, datetime.now(timezone.utc).isoformat()))
            folder_id = cur.lastrowid
        return self.get(folder_id)

    def rename(self, folder_id: int, name: str) -> None:
        name = self._name(name)
        with self._lock, self._conn() as c:
            self._require(c, folder_id)
            c.execute("UPDATE folders SET name = ? WHERE id = ?", (name, folder_id))

    @staticmethod
    def check_color(color: str | None) -> str | None:
        """The colour as stored: one of COLORS, or None for '' and None. Raises FolderError for any other value."""
        color = (color or "").strip().lower() or None
        if color is not None and color not in COLORS:
            raise FolderError(f"Pick one of: {', '.join(COLORS)}")
        return color

    def check_name(self, name: str) -> str:
        return self._name(name)

    def check_move(self, folder_id: int, new_parent_id: int | None) -> None:
        """Raises what move() would (KeyError for a missing folder, FolderError for a cycle) without changing anything."""
        with self._conn() as c:
            self._check_move(c, folder_id, new_parent_id)

    def _check_move(self, c: sqlite3.Connection, folder_id: int, new_parent_id: int | None) -> None:
        self._require(c, folder_id)
        self._require(c, new_parent_id)
        cursor = new_parent_id
        while cursor is not None:
            if cursor == folder_id:
                raise FolderError("A folder cannot go inside itself or one of its own subfolders")
            cursor = c.execute("SELECT parent_id FROM folders WHERE id = ?", (cursor,)).fetchone()["parent_id"]

    def set_color(self, folder_id: int, color: str | None) -> None:
        """Gives a folder one of COLORS, or none with None or ''. Raises FolderError for any other value."""
        color = self.check_color(color)
        with self._lock, self._conn() as c:
            self._require(c, folder_id)
            c.execute("UPDATE folders SET color = ? WHERE id = ?", (color, folder_id))

    def color_picks(self) -> dict[str, int]:
        """bot_id to the folder it takes its colour from, for every recording where someone chose one; one query for a whole page."""
        with self._conn() as c:
            return {r["bot_id"]: r["folder_id"] for r in c.execute("SELECT bot_id, folder_id FROM recording_color")}

    def pick_color(self, bot_id: str, folder_id: int | None, by: str = "") -> None:
        """Makes the recording take its colour from folder_id; None goes back to the default. Refuses a folder the recording is not in, or one with no colour."""
        with self._lock, self._conn() as c:
            if folder_id is None:
                c.execute("DELETE FROM recording_color WHERE bot_id = ?", (bot_id,))
                return
            row = c.execute("SELECT color FROM folders WHERE id = ?", (folder_id,)).fetchone()
            if not row:
                raise KeyError(f"no folder {folder_id}")
            if not row["color"]:
                raise FolderError("That folder has no colour")
            if not c.execute("SELECT 1 FROM recording_folders WHERE bot_id = ? AND folder_id = ?", (bot_id, folder_id)).fetchone():
                raise FolderError("Add the recording to that folder first")
            c.execute("INSERT INTO recording_color VALUES (?, ?, ?, ?) ON CONFLICT(bot_id) DO UPDATE SET folder_id = excluded.folder_id, set_by = excluded.set_by, set_at = excluded.set_at", (bot_id, folder_id, by, datetime.now(timezone.utc).isoformat()))

    def move(self, folder_id: int, new_parent_id: int | None) -> None:
        """Reparents a folder; None moves it to the top level. Refuses to put a folder inside itself or any folder below it."""
        with self._lock, self._conn() as c:
            self._check_move(c, folder_id, new_parent_id)
            c.execute("UPDATE folders SET parent_id = ? WHERE id = ?", (new_parent_id, folder_id))

    def delete(self, folder_id: int) -> None:
        with self._lock, self._conn() as c:
            self._require(c, folder_id)
            if c.execute("SELECT 1 FROM folders WHERE parent_id = ?", (folder_id,)).fetchone():
                raise FolderError("Move or delete the subfolders first")
            # Counts every recording, including ones the person deleting cannot see: emptiness is a fact about the folder, not about the viewer.
            if c.execute("SELECT 1 FROM recording_folders WHERE folder_id = ?", (folder_id,)).fetchone():
                raise FolderError("Move the recordings out first")
            c.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
            c.execute("DELETE FROM recording_color WHERE folder_id = ?", (folder_id,))

    def add(self, bot_id: str, folder_id: int, by: str = "") -> None:
        """Puts a recording in one more folder; adding it where it already is changes nothing."""
        with self._lock, self._conn() as c:
            self._require(c, folder_id)
            c.execute("INSERT OR IGNORE INTO recording_folders VALUES (?, ?, ?, ?)", (bot_id, folder_id, by, datetime.now(timezone.utc).isoformat()))

    def remove(self, bot_id: str, folder_id: int) -> bool:
        """Takes a recording out of one folder; False when it was not in it. A colour chosen from that folder goes with it."""
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM recording_color WHERE bot_id = ? AND folder_id = ?", (bot_id, folder_id))
            return c.execute("DELETE FROM recording_folders WHERE bot_id = ? AND folder_id = ?", (bot_id, folder_id)).rowcount > 0

    def assign(self, bot_id: str, folder_id: int | None, by: str = "") -> None:
        """v2's "Move to folder": replaces every folder the recording is in with this one; None takes it out of every folder."""
        with self._lock, self._conn() as c:
            if folder_id is not None:
                self._require(c, folder_id)
            c.execute("DELETE FROM recording_folders WHERE bot_id = ?", (bot_id,))
            c.execute("DELETE FROM recording_color WHERE bot_id = ?", (bot_id,))
            if folder_id is not None:
                c.execute("INSERT INTO recording_folders VALUES (?, ?, ?, ?)", (bot_id, folder_id, by, datetime.now(timezone.utc).isoformat()))

    def forget(self, bot_id: str) -> None:
        """Takes a purged recording out of every folder and drops its colour pick (deletion.py)."""
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM recording_folders WHERE bot_id = ?", (bot_id,))
            c.execute("DELETE FROM recording_color WHERE bot_id = ?", (bot_id,))
            c.execute("DELETE FROM recording_folder WHERE bot_id = ?", (bot_id,))

    def _paths(self, c: sqlite3.Connection) -> dict[int, list[dict[str, Any]]]:
        """Folder id to its path from the top level down to itself, each step {id, name}."""
        rows = {r["id"]: dict(r) for r in c.execute("SELECT id, name, parent_id FROM folders")}
        out: dict[int, list[dict[str, Any]]] = {}
        for fid in rows:
            path, cursor, seen = [], rows.get(fid), set()
            while cursor and cursor["id"] not in seen:  # move() refuses cycles; the seen set only guards against a hand-edited database
                seen.add(cursor["id"])
                path.insert(0, {"id": cursor["id"], "name": cursor["name"]})
                cursor = rows.get(cursor["parent_id"]) if cursor["parent_id"] is not None else None
            out[fid] = path
        return out

    def folders_of(self, bot_id: str) -> list[dict[str, Any]]:
        """Every folder the recording is in as {id, name, path}, path running from the top level down to the folder itself, sorted by path so "Clients / Acme" comes before "Hiring"."""
        with self._conn() as c:
            paths = self._paths(c)
            colors = {r["id"]: r["color"] for r in c.execute("SELECT id, color FROM folders")}
            ids = [r["folder_id"] for r in c.execute("SELECT folder_id FROM recording_folders WHERE bot_id = ?", (bot_id,))]
        out = [{"id": fid, "name": paths[fid][-1]["name"], "color": colors.get(fid), "path": paths[fid]} for fid in ids if fid in paths]
        return sorted(out, key=lambda f: [p["name"].casefold() for p in f["path"]])

    def folder_of(self, bot_id: str) -> dict[str, Any] | None:
        """The first of folders_of, for pages that show a single folder."""
        folders = self.folders_of(bot_id)
        return folders[0] if folders else None

    def memberships(self) -> dict[str, set[int]]:
        """bot_id to the ids of every folder it is in, for each filed recording; list pages use it to split rows by folder in one query."""
        out: dict[str, set[int]] = {}
        with self._conn() as c:
            for r in c.execute("SELECT bot_id, folder_id FROM recording_folders"):
                out.setdefault(r["bot_id"], set()).add(r["folder_id"])
        return out

    def recordings_in(self, folder_id: int, visible: set[str]) -> list[str]:
        """Bot ids filed directly in this folder that the viewer can see."""
        with self._conn() as c:
            self._require(c, folder_id)
            return [r["bot_id"] for r in c.execute("SELECT bot_id FROM recording_folders WHERE folder_id = ? ORDER BY bot_id", (folder_id,)) if r["bot_id"] in visible]

    def tree(self, visible: set[str] | None = None) -> list[dict[str, Any]]:
        """Top-level folders sorted by name, each with 'children', 'count' (recordings directly inside that the viewer can see; every one when visible is None) and 'total' (every recording directly inside, seen or not, which is what decides whether it can be deleted)."""
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM folders ORDER BY name COLLATE NOCASE")]
            filed = [dict(r) for r in c.execute("SELECT bot_id, folder_id FROM recording_folders")]
        nodes = {r["id"]: {**r, "children": [], "count": 0, "total": 0} for r in rows}
        for f in filed:
            if f["folder_id"] in nodes:
                nodes[f["folder_id"]]["total"] += 1
                if visible is None or f["bot_id"] in visible:
                    nodes[f["folder_id"]]["count"] += 1
        top = []
        for r in rows:
            node = nodes[r["id"]]
            parent = nodes.get(r["parent_id"]) if r["parent_id"] is not None else None
            (parent["children"] if parent else top).append(node)
        return top

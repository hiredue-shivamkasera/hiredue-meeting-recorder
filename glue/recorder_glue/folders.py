"""Folders the team files recordings into, stored in the glue's SQLite file next to the jobs. It knows nothing about who may see a recording: callers pass the set of bot ids the viewer can see and folders filter by it."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

MAX_NAME = 100


class FolderError(ValueError):
    """A request the folder rules refuse: empty name, a cycle, or deleting a folder that is not empty."""


class FolderStore:
    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS folders (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, parent_id INTEGER REFERENCES folders(id), created_by TEXT, created_at TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS recording_folder (bot_id TEXT PRIMARY KEY, folder_id INTEGER NOT NULL REFERENCES folders(id))")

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

    def move(self, folder_id: int, new_parent_id: int | None) -> None:
        """Reparents a folder; None moves it to the top level. Refuses to put a folder inside itself or any folder below it."""
        with self._lock, self._conn() as c:
            self._require(c, folder_id)
            self._require(c, new_parent_id)
            cursor = new_parent_id
            while cursor is not None:
                if cursor == folder_id:
                    raise FolderError("A folder cannot go inside itself or one of its own subfolders")
                cursor = c.execute("SELECT parent_id FROM folders WHERE id = ?", (cursor,)).fetchone()["parent_id"]
            c.execute("UPDATE folders SET parent_id = ? WHERE id = ?", (new_parent_id, folder_id))

    def delete(self, folder_id: int) -> None:
        with self._lock, self._conn() as c:
            self._require(c, folder_id)
            if c.execute("SELECT 1 FROM folders WHERE parent_id = ?", (folder_id,)).fetchone():
                raise FolderError("Move or delete the subfolders first")
            # Counts every recording, including ones the person deleting cannot see: emptiness is a fact about the folder, not about the viewer.
            if c.execute("SELECT 1 FROM recording_folder WHERE folder_id = ?", (folder_id,)).fetchone():
                raise FolderError("Move the recordings out first")
            c.execute("DELETE FROM folders WHERE id = ?", (folder_id,))

    def assign(self, bot_id: str, folder_id: int | None) -> None:
        """Files a recording in one folder, replacing any previous folder; None takes it out of every folder."""
        with self._lock, self._conn() as c:
            if folder_id is None:
                c.execute("DELETE FROM recording_folder WHERE bot_id = ?", (bot_id,))
                return
            self._require(c, folder_id)
            c.execute("INSERT INTO recording_folder VALUES (?, ?) ON CONFLICT(bot_id) DO UPDATE SET folder_id = excluded.folder_id", (bot_id, folder_id))

    def folder_of(self, bot_id: str) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT f.* FROM folders f JOIN recording_folder r ON r.folder_id = f.id WHERE r.bot_id = ?", (bot_id,)).fetchone()
        return dict(row) if row else None

    def assignments(self) -> dict[str, int]:
        """bot_id to folder id for every filed recording; the library uses it to split rows by folder in one query."""
        with self._conn() as c:
            return {r["bot_id"]: r["folder_id"] for r in c.execute("SELECT bot_id, folder_id FROM recording_folder")}

    def recordings_in(self, folder_id: int, visible: set[str]) -> list[str]:
        """Bot ids filed directly in this folder that the viewer can see."""
        with self._conn() as c:
            self._require(c, folder_id)
            return [r["bot_id"] for r in c.execute("SELECT bot_id FROM recording_folder WHERE folder_id = ? ORDER BY bot_id", (folder_id,)) if r["bot_id"] in visible]

    def tree(self, visible: set[str] | None = None) -> list[dict[str, Any]]:
        """Top-level folders sorted by name, each with 'children', 'count' (recordings directly inside that the viewer can see; every one when visible is None) and 'total' (every recording directly inside, seen or not, which is what decides whether it can be deleted)."""
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM folders ORDER BY name COLLATE NOCASE")]
            filed = [dict(r) for r in c.execute("SELECT bot_id, folder_id FROM recording_folder")]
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

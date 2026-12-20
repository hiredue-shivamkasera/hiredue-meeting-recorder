"""The recorded-meetings list every v3 view draws from: the Meetings grid and list, Directories and /data/library. Pure: callers pass recorded_meetings rows already filtered to what the viewer may open, and FolderStore.memberships()."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .dashboard import _ist

SORTS = ("newest", "oldest", "title")
FOLDER_ALL, FOLDER_UNFILED = "all", "unfiled"


def _when(r: dict[str, Any]) -> datetime:
    return _ist(r.get("start_time") or r.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)


def library_item(r: dict[str, Any], folder_ids: set[int]) -> dict[str, Any]:
    """One recording as the grid, list and JSON show it."""
    return {
        "bot_id": r["bot_id"],
        "url": f"/r/{r['bot_id']}",
        "title": r["title"],
        "start_time": r.get("start_time") or r.get("created_at") or "",
        "date": r.get("date", ""),
        "date_label": r.get("date_label", ""),
        "duration_s": r.get("duration_s"),
        "people": list(r.get("people_names") or []),
        "folder_ids": sorted(folder_ids),
        "thumb_url": r.get("thumb_url"),
        "has_video": bool(r.get("has_video_file")),
        "youtube_removed": bool(r.get("youtube_removed")),
        "series_id": r.get("series_id") or None,
        "status": r.get("status", ""),
        "has_notes": bool(r.get("has_notes")),
    }


def library_items(rows: list[dict[str, Any]], memberships: dict[str, set[int]], *, folder: str | int = FOLDER_ALL, q: str = "", sort: str = "newest") -> list[dict[str, Any]]:
    """folder is 'all', 'unfiled' or a folder id (recordings filed directly in it); q matches title, people and date, any case; sort is one of SORTS (unknown means newest)."""
    out = []
    needle = (q or "").strip().casefold()
    for r in rows:
        mine = memberships.get(r["bot_id"], set())
        if folder == FOLDER_UNFILED and mine:
            continue
        if folder not in (FOLDER_ALL, FOLDER_UNFILED) and folder not in mine:
            continue
        item = library_item(r, mine)
        if needle and needle not in " ".join([item["title"], *item["people"], r.get("people", ""), r.get("attended", ""), item["date"], item["date_label"]]).casefold():
            continue
        out.append((r, item))
    if sort == "title":
        out.sort(key=lambda p: (p[1]["title"].casefold(), -_when(p[0]).timestamp()))
    else:
        out.sort(key=lambda p: _when(p[0]), reverse=sort != "oldest")
    return [item for _, item in out]

"""Shapes stored recordings and calendar blocks into what the library, watch and calendar pages draw: transcript rows, notes HTML, the Up next list, folder pickers, week and month grids. Pure functions; no I/O and no access checks (callers pass rows the viewer may already see)."""
from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta
from typing import Any

import markdown
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor
from markupsafe import Markup

from .pipeline import plain_bullets

LINE_RE = re.compile(r"^\[(\d+):(\d\d):(\d\d)\]\s*([^:]{1,80}?):\s?(.*)$")


def _stamp(t: int) -> str:
    h, rest = divmod(t, 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60}:{rest % 60:02d}"


def transcript_rows(lines: list[str], shift: float = 0) -> list[dict[str, Any]]:
    """Parses '[hh:mm:ss] Name: text' lines into rows whose 't' and 'stamp' are video times: the line's time plus shift, the seconds of recording before the first words (see transcript.video_shift_seconds). 'first' marks a change of speaker so the page prints the name once per turn. A line in any other shape is kept as text with no timestamp."""
    rows: list[dict[str, Any]] = []
    last = None
    for line in lines:
        m = LINE_RE.match(line.strip())
        if not m:
            rows.append({"t": None, "stamp": "", "speaker": "", "text": line.strip(), "first": False})
            continue
        h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
        speaker = m.group(4).strip()
        t = h * 3600 + mi * 60 + s + round(shift)
        rows.append({"t": t, "stamp": _stamp(t), "speaker": speaker, "text": m.group(5).strip(), "first": speaker != last})
        last = speaker
    return rows


SAFE_SCHEMES = ("http:", "https:", "mailto:")


class _SafeLinks(Treeprocessor):
    """Keeps only http, https and mailto links and removes images, so Markdown cannot turn the model's text into a javascript: or data: URL."""

    def run(self, root):
        for parent in list(root.iter()):
            for el in list(parent):
                if el.tag == "img":
                    parent.remove(el)
                elif el.tag == "a":
                    href = "".join((el.get("href") or "").split()).lower()
                    if href.startswith(SAFE_SCHEMES):
                        el.set("target", "_blank")
                        el.set("rel", "noopener noreferrer")
                    else:
                        el.attrib.pop("href", None)
        return None


class _SafeLinksExtension(Extension):
    def extendMarkdown(self, md):
        md.treeprocessors.register(_SafeLinks(md), "safe_links", 0)  # priority 0 runs after the inline patterns have built every link


def notes_html(notes_md: str) -> Markup:
    """The notes as HTML. The model writes them, so any HTML it emits is escaped first and shows as text, and links are limited to http, https and mailto."""
    return Markup(markdown.markdown(html.escape(plain_bullets(notes_md or ""), quote=False), extensions=[_SafeLinksExtension()]))


def duration_label(seconds: Any) -> str:
    """'1 h 05 min', '42 min', '' when unknown."""
    if not seconds:
        return ""
    m = round(float(seconds) / 60)
    if m < 1:
        return "under 1 min"
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def clock_label(seconds: Any) -> str:
    """'1:05:00' or '42:10', the shape a video player prints, for thumbnail badges."""
    if not seconds:
        return ""
    s = int(seconds)
    return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _ids(value: Any) -> set[int]:
    """A folder id, a set of them, or None, as a set: v2 filed a recording in one folder, v3 in several."""
    if value is None:
        return set()
    return set(value) if isinstance(value, (set, frozenset, list, tuple)) else {value}


def up_next(current: str, series_id: str, folder_id: int | set[int] | None, rows: list[dict[str, Any]], filed: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
    """Recordings to show beside the player: the same series first, then a folder this one is in, then the newest. rows are recorded_meetings rows, newest first; folder_id is the current recording's folder or set of folders; filed maps bot_id to a folder id or a set of them. Each row gains 'reason'."""
    out: list[dict[str, Any]] = []
    seen = {current}
    mine = _ids(folder_id)
    for reason, keep in (("series", lambda r: bool(series_id) and r.get("series_id") == series_id), ("folder", lambda r: bool(mine & _ids(filed.get(r["bot_id"])))), ("recent", lambda r: True)):
        for r in rows:
            if len(out) >= limit:
                return out
            if r["bot_id"] not in seen and keep(r):
                out.append({**r, "reason": reason})
                seen.add(r["bot_id"])
    return out


def folder_options(tree: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tree flattened depth-first for a <select>: each folder with its 'path' ('Sales / Acme'), 'depth', 'below' (its own id plus every descendant's, so a move picker can leave them out), 'count' and 'hidden' (recordings directly inside that the viewer can and cannot open) and 'deep' (what the viewer can open here and in every subfolder, for the tree)."""
    out: list[dict[str, Any]] = []

    def walk(nodes: list[dict[str, Any]], prefix: str, depth: int) -> tuple[set[int], int]:
        ids: set[int] = set()
        seen = 0
        for n in nodes:
            count = n.get("count", 0)
            entry = {"id": n["id"], "name": n["name"], "path": prefix + n["name"], "depth": depth, "count": count, "hidden": max(0, n.get("total", count) - count), "parent_id": n.get("parent_id"), "children": len(n.get("children") or [])}
            out.append(entry)
            below, inside = walk(n.get("children") or [], entry["path"] + " / ", depth + 1)
            entry["below"], entry["deep"] = {n["id"]} | below, count + inside
            ids |= entry["below"]
            seen += entry["deep"]
        return ids, seen

    walk(tree, "", 0)
    return out


def folder_trail(options: list[dict[str, Any]], folder_id: int | None) -> list[dict[str, Any]]:
    """The folders from the top level down to folder_id, for a breadcrumb."""
    by_id = {o["id"]: o for o in options}
    trail = []
    cursor = by_id.get(folder_id) if folder_id is not None else None
    while cursor:
        trail.insert(0, cursor)
        cursor = by_id.get(cursor["parent_id"])
    return trail


def memberships_from(store: Any) -> dict[str, set[int]]:
    """bot_id to the set of folder ids it is filed in. Uses FolderStore.memberships() (v3, a recording in several folders) and falls back to assignments() (v2, one folder each)."""
    if hasattr(store, "memberships"):
        return {b: set(ids) for b, ids in store.memberships().items()}
    return {b: {f} for b, f in store.assignments().items()}


def folder_paths(options: list[dict[str, Any]], folder_ids: Any) -> list[list[dict[str, Any]]]:
    """One breadcrumb per folder a recording is in, each a list of {id, name} from the top level down, sorted by path. Folders that no longer exist are left out."""
    known = {o["id"] for o in options}
    trails = [[{"id": f["id"], "name": f["name"]} for f in folder_trail(options, fid)] for fid in _ids(folder_ids) if fid in known]
    return sorted(trails, key=lambda t: [c["name"].lower() for c in t])


def deep_counts(options: list[dict[str, Any]], memberships: dict[str, set[int]], visible: set[str]) -> dict[int, int]:
    """For each folder, how many recordings the viewer can open in it or any folder below it. A recording filed in two subfolders counts once for their parent."""
    inside: dict[int, set[str]] = {o["id"]: set() for o in options}
    for bot, ids in memberships.items():
        if bot in visible:
            for fid in ids:
                if fid in inside:
                    inside[fid].add(bot)
    return {o["id"]: len(set().union(*(inside[i] for i in o["below"] if i in inside))) for o in options}


def folder_nav(options: list[dict[str, Any]], counts: dict[int, int], current: int | None) -> list[dict[str, Any]]:
    """The folder tree for the Directories sidebar: nested nodes with 'children', 'count' (deep_counts) and 'open' (true on the way down to the current folder; the page's script remembers what the person opened or closed)."""
    trail = {f["id"] for f in folder_trail(options, current)} if current is not None else set()
    nodes = {o["id"]: {**o, "count": counts.get(o["id"], 0), "kids": [], "open": o["id"] in trail, "current": o["id"] == current} for o in options}
    top: list[dict[str, Any]] = []
    for o in options:
        parent = nodes.get(o["parent_id"]) if o["parent_id"] is not None else None
        (parent["kids"] if parent else top).append(nodes[o["id"]])
    return top


def media(state: dict[str, Any], bot_id: str) -> dict[str, Any]:
    """What a card or the watch page needs to draw a recording's picture: thumb_url (None until the thumbnail exists), has_video (false when the MP4 is known to be missing or empty), youtube_removed and the filmstrip metadata."""
    has_file = bool(state.get("blob_name")) or "blob_name" not in state
    strip = state.get("strip") if isinstance(state.get("strip"), dict) else None
    return {
        "thumb_url": f"/r/{bot_id}/thumb.jpg" if state.get("thumb") else None,
        "has_video": has_file and not state.get("video_missing") and not state.get("skipped"),
        "youtube_removed": bool(state.get("youtube_removed")),
        "strip": strip if strip and strip.get("count") and strip.get("interval_s") else None,
    }


def short_people(raw: str) -> dict[str, Any]:
    """'Shivam Kasera, Trisha Mukherjee, Sanglap Kundu' as first names for a card: {'shown': 'Shivam, Trisha', 'more': 1, 'all': the full list}."""
    names = [n.strip() for n in (raw or "").split(",") if n.strip() and n.strip() != "—"]
    return {"shown": ", ".join(n.split(" ")[0] for n in names[:2]), "more": max(0, len(names) - 2), "all": ", ".join(names)}


def card(row: dict[str, Any], state: dict[str, Any], folder_ids: Any, options: list[dict[str, Any]], this_year: str, series_size: int = 0) -> dict[str, Any]:
    """A recorded_meetings row dressed for the grid and list views: picture, length, short people line, folder chips and a date without the current year."""
    label = row.get("date_label") or ""
    paths = folder_paths(options, folder_ids)
    return {
        **row, **media(state, row["bot_id"]),
        "duration": duration_label(row.get("duration_s")), "clock": clock_label(row.get("duration_s")),
        "date_short": label[: -len(this_year) - 1] if this_year and label.endswith(" " + this_year) else label,
        "who": short_people(row.get("attended") or row.get("people") or ""),
        "folders": [{"id": t[-1]["id"], "name": t[-1]["name"], "path": " / ".join(c["name"] for c in t)} for t in paths],
        "folder_ids": sorted(_ids(folder_ids)),
        "series_size": series_size,
    }


def filmstrip(strip: dict[str, Any] | None, src: str, duration_s: Any = None, tile_px: int = 128) -> dict[str, Any] | None:
    """Frames of the sprite sheet for the scrollable timeline, each with its video time and the background offsets that show it at tile_px wide. None when the recording has no strip."""
    if not strip:
        return None
    try:
        interval, cols, count = float(strip["interval_s"]), int(strip["cols"]), int(strip["count"])
        tw, th = int(strip.get("tile_w") or 160), int(strip.get("tile_h") or 90)
    except (KeyError, TypeError, ValueError):
        return None
    if interval <= 0 or cols <= 0 or count <= 0:
        return None
    rows = int(strip.get("rows") or -(-count // cols))
    scale = tile_px / tw
    h = round(th * scale)
    end = float(duration_s) if duration_s else None
    frames = []
    for i in range(count):
        t = int(i * interval)
        if end is not None and t >= end:
            break
        frames.append({"i": i, "t": t, "stamp": _stamp(t), "x": round((i % cols) * tw * scale), "y": round((i // cols) * th * scale)})
    return {"src": src, "frames": frames, "w": tile_px, "h": h, "sheet_w": round(cols * tw * scale), "sheet_h": round(rows * th * scale), "interval": interval}


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def _lanes(blocks: list[dict[str, Any]]) -> None:
    """Side-by-side columns for overlapping blocks in one day, the way Google Calendar splits a slot: each block gets 'lane' and 'lanes' (columns in its cluster)."""
    cluster: list[dict[str, Any]] = []
    cluster_end = None
    lane_ends: list[datetime] = []

    def close() -> None:
        for b in cluster:
            b["lanes"] = len(lane_ends)

    for b in sorted(blocks, key=lambda x: (x["start"], x["end"])):
        s, e = _parse(b["start"]), _parse(b["end"])
        if cluster_end is not None and s >= cluster_end:
            close()
            cluster, lane_ends, cluster_end = [], [], None
        for i, end in enumerate(lane_ends):
            if end <= s:
                b["lane"], lane_ends[i] = i, e
                break
        else:
            b["lane"] = len(lane_ends)
            lane_ends.append(e)
        cluster.append(b)
        cluster_end = max(cluster_end, e) if cluster_end else e
    close()


def week_grid(items: list[dict[str, Any]], monday: date, now: datetime, hour_px: int = 56) -> dict[str, Any]:
    """Seven day columns from monday with each block's pixel 'top' and 'height' on an hour grid. The grid spans 08:00 to 20:00 and grows to fit earlier or later blocks. 'now_top' is set when today is in the week."""
    days = [monday + timedelta(days=i) for i in range(7)]
    first, last = 8, 20
    if now.date() in days:
        first, last = min(first, now.hour), max(last, now.hour + 1)  # the now-line must land on the grid, late at night too
    for it in items:
        s, e = _parse(it["start"]), _parse(it["end"])
        first = min(first, s.hour)
        last = max(last, min(24, e.hour + (1 if e.minute or e.date() > s.date() else 0)))
    cols = []
    for d in days:
        blocks = []
        for it in items:
            s, e = _parse(it["start"]), _parse(it["end"])
            if s.date() != d:
                continue
            e = min(e, datetime.combine(d, datetime.min.time(), s.tzinfo) + timedelta(days=1))
            minutes = (s.hour - first) * 60 + s.minute
            length = max(25, (e - s).total_seconds() / 60)  # a 15-minute standup still needs room for its title
            blocks.append({**it, "top": round(minutes * hour_px / 60), "height": round(length * hour_px / 60) - 2, "time": s.strftime("%H:%M"), "end_time": e.strftime("%H:%M")})
        _lanes(blocks)
        cols.append({"date": d, "iso": d.isoformat(), "dow": d.strftime("%a"), "day": d.day, "today": d == now.date(), "blocks": blocks})
    today_in = now.date() in days
    return {"days": cols, "hours": list(range(first, last)), "first": first, "hour_px": hour_px, "height": (last - first) * hour_px, "now_top": round(((now.hour - first) * 60 + now.minute) * hour_px / 60) if today_in else None, "now_col": days.index(now.date()) if now.date() in days else None}


def month_grid(items: list[dict[str, Any]], month: date, today: date, per_day: int = 3) -> list[list[dict[str, Any]]]:
    """Weeks (Monday first) covering the month; each day lists up to per_day blocks and 'more' for the rest."""
    start = month.replace(day=1)
    start -= timedelta(days=start.weekday())
    nxt = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    weeks = []
    d = start
    while d < nxt or d.weekday() != 0:
        if d.weekday() == 0:
            weeks.append([])
        mine = [{**it, "time": _parse(it["start"]).strftime("%H:%M")} for it in items if _parse(it["start"]).date() == d]
        weeks[-1].append({"date": d, "iso": d.isoformat(), "day": d.day, "in_month": d.month == month.month, "today": d == today, "blocks": mine[:per_day], "more": max(0, len(mine) - per_day)})
        d += timedelta(days=1)
    return weeks

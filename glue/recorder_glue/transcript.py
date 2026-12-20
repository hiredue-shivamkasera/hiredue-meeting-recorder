"""Attendee returns utterances; the Doc wants lines like [00:12:03] Name: text."""
from __future__ import annotations

from typing import Any


def _hms(ms: int) -> str:
    s = max(0, int(ms // 1000))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def utterance_text(u: dict[str, Any]) -> str:
    t = u.get("transcription")
    if isinstance(t, dict):
        return (t.get("transcript") or t.get("text") or "").strip()
    if isinstance(t, str):
        return t.strip()
    return ""


ABSOLUTE_MS = 10**11  # anything past this is a wall-clock epoch value (Attendee sends those), not an offset into the recording


def format_lines(utterances: list[dict[str, Any]]) -> list[str]:
    ordered = sorted(utterances, key=lambda x: x.get("timestamp_ms", 0))
    stamps = [u.get("timestamp_ms", 0) for u in ordered if utterance_text(u)]
    zero = min(stamps) if stamps and min(stamps) > ABSOLUTE_MS else 0
    lines = []
    for u in ordered:
        text = utterance_text(u)
        if not text:
            continue
        lines.append(f"[{_hms(u.get('timestamp_ms', 0) - zero)}] {u.get('speaker_name') or 'Unknown'}: {text}")
    return lines


IST_MS = 19_800_000  # 5 h 30 min
MAX_GAP_MS = 6 * 3600_000  # no call the recorder joins runs longer than this before someone speaks


def video_shift_seconds(utterances: list[dict[str, Any]], recording_start_ms: int | None) -> float | None:
    """Seconds into the video at which format_lines' 00:00:00 falls, so a transcript time plus this is a video time. None when it cannot be worked out."""
    stamps = [u.get("timestamp_ms", 0) for u in utterances if utterance_text(u)]
    if not stamps or not recording_start_ms:
        return None
    zero = min(stamps)
    if zero <= ABSOLUTE_MS:
        return 0.0  # already offsets into the recording, and format_lines printed them unchanged
    # Meet's caption times come back as IST wall-clock read as UTC (seen on bots WkbtfxB5 and GO2rhmMD), so try that reading when the plain one lands before the recording began.
    for gap in (zero - recording_start_ms, zero + IST_MS - recording_start_ms):
        if 0 <= gap <= MAX_GAP_MS:
            return gap / 1000
    return None

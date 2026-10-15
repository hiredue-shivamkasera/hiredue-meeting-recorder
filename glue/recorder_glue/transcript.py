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


def format_lines(utterances: list[dict[str, Any]]) -> list[str]:
    lines = []
    for u in sorted(utterances, key=lambda x: x.get("timestamp_ms", 0)):
        text = utterance_text(u)
        if not text:
            continue
        lines.append(f"[{_hms(u.get('timestamp_ms', 0))}] {u.get('speaker_name') or 'Unknown'}: {text}")
    return lines

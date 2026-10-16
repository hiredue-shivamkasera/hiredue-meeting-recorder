"""Summary, decisions, action items and open questions from the transcript, via any OpenAI-compatible chat endpoint (ai.hiredue.com)."""
from __future__ import annotations

import httpx

SYSTEM_PROMPT = (
    "You write meeting notes for a small startup team in India. Meetings mix Hindi and English. "
    "Write the notes in English; keep short Hindi quotes in Devanagari when they carry the meaning. "
    "Be concrete: name people, numbers, dates and decisions. Do not pad. If something is unclear in the transcript, say so rather than guessing."
)

TEMPLATE = """Meeting: {title}
Date: {date}

Transcript (speaker names come from the Meet participant list):
{transcript}

Write Markdown with exactly these headings, in this order, each followed by plain '- ' bullet points (no checkboxes, no numbering). Use '- (none)' when a section has nothing.

## Summary
## Decisions
## Action items
## Open questions

Action items are one per bullet in the form 'Owner: what, by when' with the owner's name from the transcript, or 'Unassigned' if nobody took it."""

NOTES_VERSION = "2026-10-16.2"


def build_messages(title: str, date: str, transcript_lines: list[str], max_chars: int = 180_000) -> list[dict[str, str]]:
    transcript = "\n".join(transcript_lines)
    if len(transcript) > max_chars:
        transcript = transcript[:max_chars] + "\n[transcript truncated]"
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": TEMPLATE.format(title=title, date=date, transcript=transcript or "(empty transcript)")},
    ]


def generate(base_url: str, api_key: str, model: str, title: str, date: str, transcript_lines: list[str]) -> str:
    r = httpx.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": model, "messages": build_messages(title, date, transcript_lines), "temperature": 0.2},
        timeout=300,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def summary_section(markdown_notes: str) -> str:
    """The '## Summary' section only, for the email body."""
    lines = markdown_notes.splitlines()
    out: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("## "):
            if inside:
                break
            inside = line.strip().lower() == "## summary"
            continue
        if inside:
            out.append(line)
    return "\n".join(out).strip()

"""Summary, decisions, action items and open questions from the transcript, via any OpenAI-compatible chat endpoint (ai.hiredue.com)."""
from __future__ import annotations

import html
import re
import unicodedata

import httpx

from . import glossary as glossary_mod

SYSTEM_PROMPT = (
    "You write meeting notes for a small startup team in India. Meetings mix Hindi and English. "
    "Write the notes in English; keep short Hindi quotes in Devanagari when they carry the meaning. "
    "Be concrete: name people, numbers, dates and decisions. Do not pad. If something is unclear in the transcript, say so rather than guessing."
)

TEMPLATE = """Meeting: {title}
Date: {date}
{glossary}
Transcript (speaker names come from the Meet participant list):
{transcript}

Write Markdown with exactly these headings, in this order, each followed by plain '- ' bullet points (no checkboxes, no numbering). Use '- (none)' when a section has nothing.

## Summary
## Decisions
## Action items
## Open questions

Action items are one per bullet in the form 'Owner: what, by when' with the owner's name from the transcript, or 'Unassigned' if nobody took it."""

NOTES_VERSION = "2026-12-21.1"  # v6: the prompt carries the Vocabulary list


def build_messages(title: str, date: str, transcript_lines: list[str], max_chars: int = 180_000, glossary: glossary_mod.Glossary | None = None) -> list[dict[str, str]]:
    """The chat messages for the notes model. glossary adds HireDue's own words before the transcript, so every section spells them the same way."""
    block = glossary_mod.notes_block(glossary) if glossary else ""
    transcript = "\n".join(transcript_lines)
    if len(transcript) > max_chars:
        transcript = transcript[:max_chars] + "\n[transcript truncated]"
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": TEMPLATE.format(title=title, date=date, glossary=f"\n{block}\n" if block else "", transcript=transcript or "(empty transcript)")},
    ]


def generate(base_url: str, api_key: str, model: str, title: str, date: str, transcript_lines: list[str], glossary: glossary_mod.Glossary | None = None) -> str:
    r = httpx.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": model, "messages": build_messages(title, date, transcript_lines, glossary=glossary), "temperature": 0.2},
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


BLURB_CHARS = 160  # what a list row shows under the title: two lines at the list's width

_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_MARK = re.compile(r"(\*\*|__|`)(.+?)\1")
_MD_EM = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_MD_UNDER = re.compile(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])")  # _x_ but not snake_case
_TABLE_ROW = re.compile(r"^\s*(\||:?-{3,}:?\s*\|)")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?")


def _joins_previous(ch: str) -> bool:
    """True for a character drawn as part of the one before it: combining marks (Devanagari vowel signs, accents), zero-width joiners, variation selectors and emoji skin tones."""
    return unicodedata.category(ch) in ("Mn", "Mc", "Me") or ch in ("\u200d", "\ufe0f") or "\U0001f3fb" <= ch <= "\U0001f3ff"


def blurb(markdown_notes: str, limit: int = BLURB_CHARS) -> str:
    """The Summary section as one line of plain text for a list row: bullets become sentences; Markdown marks, links, tables and HTML entities are dropped or decoded; anything over limit characters is cut at a word (never inside a letter and its marks) and ends in '…'. '' when there is no summary."""
    parts = []
    for line in summary_section(markdown_notes or "").splitlines():
        if _TABLE_ROW.match(line):
            continue
        text = _BULLET.sub("", html.unescape(line)).strip().lstrip("#").strip()
        text = _MD_UNDER.sub(r"\1", _MD_EM.sub(r"\1", _MD_MARK.sub(r"\2", _MD_LINK.sub(r"\1", text))))
        text = " ".join(text.split())
        if not text or text.strip("().").lower() == "none":
            continue
        parts.append(text if text[-1] in ".!?:;…" else text + ".")
    out = " ".join(parts)
    if len(out) <= limit:
        return out
    n = limit - 1
    space = out.rfind(" ", 0, n + 1)
    if space >= limit // 2:  # a word boundary not too far back; one long word is cut where it stands
        n = space
    while n > 0 and _joins_previous(out[n]):  # the next character belongs to the last one kept: cut before that letter instead
        n -= 1
    return out[:n].rstrip(" ,;:.-–—") + "…"

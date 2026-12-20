"""HireDue's own words (product names, people, jargon) that transcription and notes keep getting wrong. Staff edit one list on the Vocabulary page; it is stored in the jobs database (JobStore.glossary). Pure functions here turn it into the OpenAI transcription prompt, a block for the notes prompt, and exact find-and-replace fixes for stored transcripts.

The list is one entry per line. A plain line is a term spelled the right way ("HireDue", "Sanglap"). A line with an arrow is a fix: what the transcript wrongly says on the left, the right spelling on the right ("hire due -> HireDue"); several wrong spellings may share one line, separated by commas ("hire due, hyredue -> HireDue"). Lines starting with # are comments.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

MAX_CHARS = 20_000  # what the Vocabulary page accepts; a list this long is already far past what either prompt can carry
MAX_LINES = 500
MAX_TERM = 100  # characters in one term or one wrong spelling; longer is a pasted sentence, not a word
# Characters that continue a word beyond \w: combining accents, Devanagari and the other Indic scripts (their vowel signs and viramas are combining marks, which \w does not match), and zero-width joiners. Without them 'कम' would match inside 'कमी'.
_WORDISH = r"\w\u0300-\u036F\u0900-\u0963\u0966-\u0DFF\u200C\u200D"  # U+0964 and U+0965 (। and ॥, the Devanagari full stops) end a word
# OpenAI's transcription models read only the last 224 tokens of a prompt (their speech-to-text guide). Terms are short proper nouns that split into 3 or 4 characters a token, so about 700 characters keeps the whole prompt inside that window.
PROMPT_CHARS = 700
PROMPT_LEAD = "HireDue team meeting. Names and terms: "
NOTES_CHARS = 6_000  # the glossary block in the notes prompt; the transcript can be 180,000 characters, so this is small beside it

_ARROW = re.compile(r"\s*(?:→|->|=>)\s*")
_LINE = re.compile(r"^(\[\d+:\d\d:\d\d\]\s*[^:]{1,80}?:\s?)(.*)$")  # '[hh:mm:ss] Name: ' is left alone; only the words after it are fixed


@dataclass(frozen=True)
class Glossary:
    """terms: every right spelling, in the order written, each once. fixes: (wrong, right) pairs. version: a short hash of the transcription prompt the list makes ('' when the list is empty), stored on bots and notes so the code can tell which list they were made with."""

    terms: tuple[str, ...] = ()
    fixes: tuple[tuple[str, str], ...] = ()
    version: str = ""
    _pattern: Any = field(default=None, compare=False, repr=False)


def parse(text: str) -> Glossary:
    """Reads the stored list. Blank lines, # comments and fixes whose wrong side is empty or the same as the right side are dropped; a fix whose wrong side differs only in case is kept, so 'hiredue -> HireDue' corrects the capitals."""
    terms: list[str] = []
    seen_terms: set[str] = set()
    fixes: list[tuple[str, str]] = []
    seen_wrong: set[str] = set()

    def add_term(t: str) -> None:
        if t and t.casefold() not in seen_terms:
            seen_terms.add(t.casefold())
            terms.append(t)

    for raw in (text or "").splitlines():
        line = " ".join(raw.split())
        if not line or line.startswith("#"):
            continue
        parts = _ARROW.split(line, maxsplit=1)
        if len(parts) == 1:
            add_term(line)
            continue
        left, right = parts[0].strip(), parts[1].strip()
        if not right:
            continue
        add_term(right)
        for wrong in (w.strip() for w in left.split(",")):
            key = wrong.casefold()
            if not wrong or wrong == right or key in seen_wrong:
                continue
            seen_wrong.add(key)
            fixes.append((wrong, right))
    prompt = _prompt(terms)
    return Glossary(tuple(terms), tuple(fixes), hashlib.sha1(prompt.encode()).hexdigest()[:10] if prompt else "", _compile(fixes))


def validate(text: str) -> str:
    """The list as it will be stored (line endings normalised, trailing space trimmed). Raises ValueError with a sentence for the page when it is too long."""
    text = "\n".join(line.rstrip() for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip("\n")
    if len(text) > MAX_CHARS:
        raise ValueError(f"The list stops at {MAX_CHARS:,} characters; this one has {len(text):,}.")
    if text.count("\n") + 1 > MAX_LINES:
        raise ValueError(f"The list stops at {MAX_LINES} lines.")
    for n, raw in enumerate(text.split("\n"), 1):
        line = " ".join(raw.split())
        if not line or line.startswith("#"):
            continue
        for part in re.split(r"\s*(?:→|->|=>)\s*|,", line):
            if len(part.strip()) > MAX_TERM:
                raise ValueError(f"Line {n}: “{part.strip()[:40]}…” is longer than {MAX_TERM} characters. Put one term or one spelling per entry.")
    return text


def prompt_terms(terms: list[str] | tuple[str, ...], limit: int = PROMPT_CHARS) -> list[str]:
    """The terms, in the order written, that fit after the lead in limit characters. A term too long for the room left is skipped and the shorter ones after it still go in."""
    used: list[str] = []
    size = len(PROMPT_LEAD) + 1  # +1 for the closing full stop
    for t in terms:
        piece = len(t) + (2 if used else 0)
        if size + piece > limit:
            continue
        used.append(t)
        size += piece
    return used


def _prompt(terms: list[str] | tuple[str, ...], limit: int = PROMPT_CHARS) -> str:
    used = prompt_terms(terms, limit)
    return PROMPT_LEAD + ", ".join(used) + "." if used else ""


def transcription_prompt(g: Glossary, limit: int = PROMPT_CHARS) -> str:
    """The prompt Attendee passes to OpenAI's transcription (transcription_settings.openai.prompt): a short lead sentence and as many terms, in the order written, as fit in limit characters. '' when there are none, so no prompt is sent."""
    return _prompt(g.terms, limit)


def notes_block(g: Glossary, limit: int = NOTES_CHARS) -> str:
    """The glossary as a paragraph for the notes prompt: the right spellings, then the known mishearings. '' when the list is empty. Entries that would pass limit characters are left out whole."""
    if not g.terms and not g.fixes:
        return ""
    lines = ["Glossary of HireDue's own words. The transcript comes from speech recognition and may mishear them. Spell them exactly as written here in every section, and read a mishearing as the word it stands for."]
    size = len(lines[0])

    def add(line: str) -> bool:
        nonlocal size
        if size + len(line) + 1 > limit:
            return False
        lines.append(line)
        size += len(line) + 1
        return True

    if g.terms and add("Right spellings:"):
        for t in g.terms:
            if not add(f"- {t}"):
                break
    if g.fixes and add("Heard as -> means:"):
        for wrong, right in g.fixes:
            if not add(f"- {wrong} -> {right}"):
                break
    return "\n".join(lines)


def _compile(fixes: list[tuple[str, str]] | tuple[tuple[str, str], ...]) -> Any:
    """One regex for every wrong spelling, longest first so 'hire due app' wins over 'hire due' where both start, matched as whole words in any case. Spaces inside a phrase match any run of spaces."""
    if not fixes:
        return None
    wrongs = sorted((w for w, _ in fixes), key=lambda w: (-len(w), w.casefold()))
    alts = "|".join(r"\s+".join(re.escape(part) for part in w.split()) for w in wrongs)
    return re.compile(rf"(?<![{_WORDISH}])(?:{alts})(?![{_WORDISH}])", re.IGNORECASE)


def fix_text(text: str, g: Glossary) -> str:
    """Replaces every wrong spelling in text with its right one: whole words only, any case, in one pass, so a replacement is never itself replaced again."""
    if not g._pattern or not text:
        return text
    right = {" ".join(w.split()).casefold(): r for w, r in g.fixes}
    return g._pattern.sub(lambda m: right.get(" ".join(m.group(0).split()).casefold(), m.group(0)), text)


def fix_lines(lines: list[str], g: Glossary) -> list[str]:
    """fix_text on each transcript line, leaving the '[hh:mm:ss] Name: ' prefix as Meet gave it."""
    if not g._pattern:
        return list(lines)
    out = []
    for line in lines:
        m = _LINE.match(line)
        out.append(m.group(1) + fix_text(m.group(2), g) if m else fix_text(line, g))
    return out


def load(jobs: Any) -> Glossary:
    """The current list from a JobStore. Stores without one (test doubles) give an empty list."""
    get = getattr(jobs, "glossary", None)
    if get is None:
        return Glossary()
    return parse(get().get("text", ""))

"""Speech to text with Mistral's Voxtral on Amazon Bedrock, for audio of two minutes or less.

Voxtral is a chat model that listens, not a transcription API, so this module carries what about 300 real calls showed on 2026-12-29:
- The wording decides the language. Asked plainly it translates Hinglish into English; told to write Hindi in Devanagari it can turn a short English turn into Hindi. Asking for the time of each sentence as well stopped both in most clips.
- Told that speakers mix Hindi and English, it wrote two minutes of a purely English video in Hindi (2026-12-30). The prompt says what to do if Hindi is spoken, never that it is.
- Offered an answer such as [no speech], it gives it for clear speech too, and for whole chunks. It is never offered.
- After the last word it can go on inventing sentences, timed past the end of the audio, or repeat one line until it runs out of tokens.
- On silence it invents speech when asked for times, but asked plainly it reads the name list in the prompt back. That is how silence is recognised, so there is always a name list.
- It does not say who is speaking.
"""
from __future__ import annotations

import logging
import re
from itertools import groupby
from typing import Any

from .bedrock import converse
from .glossary import PROMPT_LEAD

log = logging.getLogger(__name__)

MAX_CLIP_S = 120  # sentence times stayed within a second at this length; at four minutes they drifted by two
UNCLEAR = "[unclear audio]"
_WORDS = "Transcribe this audio word for word in the language spoken. Do not translate. If a sentence is spoken in English, write it in English. If Hindi words are spoken, write those words in Devanagari. "
_TIMED = "Start each sentence on a new line with its start and end time, like [ 0m1s210ms - 0m8s730ms ]. "
_ONLY = "Reply with the transcript only. "
_FALLBACK_NAMES = "HireDue, Sheryians, Instahyre."
_STAMP = re.compile(r"^\s*\[\s*(\d+)m(\d+)s(\d+)ms\s*-\s*(\d+)m(\d+)s(\d+)ms\s*\]\s*(.*)$")
# Fast Hindi came to 6 tokens a second as plain text and 14 with times; double that leaves room and still stops a runaway answer early.
PLAIN_TOKENS_PER_S, TIMED_TOKENS_PER_S = 15, 30
LOOP_LINES = 4  # the same line this many times in a row is the model looping, not a person
END_SLACK_S = 1.0  # a real last sentence can be timed slightly past the end
CHARS_PER_S = 40  # fast speech is about 20 characters a second
UNHEARD_S = 15  # a cut-off answer that stops this far before the end has missed speech

Line = tuple[float, float, str]  # start, end, text


def _with_names(prompt: str) -> str:
    """The Vocabulary line, made up to at least three names: a shorter list read back could be a real answer."""
    if not prompt:
        return PROMPT_LEAD + _FALLBACK_NAMES
    return prompt if prompt.count(",") >= 3 else f"{prompt.rstrip('. ')}, {_FALLBACK_NAMES}"


def _is_name_list(text: str, names: str) -> bool:
    items = [x.strip(" .\n") for x in text.split(",") if x.strip(" .\n")]
    known = names.casefold()
    return len(items) >= 3 and all(x.casefold() in known for x in items)


def _timed_lines(answer: str, duration_s: float) -> list[Line]:
    """The sentences that can be real: a looping line once, and none timed past the end of the audio, except a lone first one in a turn shorter than the model's own rounding."""
    lines: list[Line] = []
    for raw in answer.splitlines():
        m = _STAMP.match(raw)
        if m:
            a, b, c, d, e, f = (int(x) for x in m.groups()[:6])
            lines.append((a * 60 + b + c / 1000, d * 60 + e + f / 1000, m.group(7).strip()))
        elif lines and raw.strip():
            start, end, text = lines[-1]
            lines[-1] = (start, end, f"{text} {raw.strip()}")
    said: list[Line] = []
    for _, run in groupby((x for x in lines if x[2]), key=lambda x: x[2]):
        same = list(run)
        said += same[:1] if len(same) >= LOOP_LINES else same
    fits = [x for x in said if x[1] <= duration_s + END_SLACK_S]
    return [x for x in fits if x[0] < duration_s] or (fits[:1] if fits and fits[0] is said[0] else [])


def transcribe(bedrock: Any, model: str, path: str, duration_s: float, prompt: str) -> dict[str, Any]:
    """What is said in an MP3 of at most MAX_CLIP_S: {'segments': [{start, text}]}, or {'text': ...} when the times are unusable, '' when nobody speaks and UNCLEAR when neither answer can be believed. prompt is glossary.transcription_prompt."""
    names = _with_names(prompt)
    with open(path, "rb") as f:
        audio = {"audio": {"format": "mp3", "source": {"bytes": f.read()}}}
    answer, cut = converse(bedrock, model, [audio, {"text": _WORDS + _TIMED + _ONLY + names}], int(200 + TIMED_TOKENS_PER_S * duration_s))
    lines = _timed_lines(answer, duration_s)
    timed = {"segments": [{"start": start, "text": text} for start, _, text in lines]}
    if _is_name_list(" ".join(x[2] for x in lines), names):
        return {"text": ""}
    if lines and not cut:
        return timed
    text, plain_cut = converse(bedrock, model, [audio, {"text": _WORDS + _ONLY + names}], int(60 + PLAIN_TOKENS_PER_S * duration_s))
    if _is_name_list(text, names):
        return {"text": ""}
    if lines and lines[-1][1] >= duration_s - UNHEARD_S:
        return timed
    if plain_cut or len(text) > CHARS_PER_S * max(duration_s, 1.0):
        log.warning("speech: no believable answer for a %.1f s clip", duration_s)
        return {"text": UNCLEAR}
    return {"text": text}


def words(answer: dict[str, Any]) -> str:
    """transcribe's answer as one line of text."""
    return " ".join(s["text"] for s in answer["segments"]) if "segments" in answer else answer["text"]

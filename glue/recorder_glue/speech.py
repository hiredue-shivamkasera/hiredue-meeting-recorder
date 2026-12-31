"""Speech to text with Mistral's Voxtral on Amazon Bedrock, for audio of two minutes or less.

Voxtral is a chat model that listens, not a transcription API, so this module carries what about 300 real calls showed on 2026-12-29:
- The wording decides the language. Asked plainly it translates Hinglish into English; told to write Hindi in Devanagari it can turn a short English turn into Hindi. Asking for the time of each sentence as well stopped both in most clips.
- Told that speakers mix Hindi and English, it wrote two minutes of a purely English video in Hindi (2026-12-30). The prompt says what to do if Hindi is spoken, never that it is.
- The plain question turned 5 or 6 of 15 short English clips into Hindi. Asked which language it hears, it said English for every one of those, so a Hindi answer is checked with that question. It also said English for 1 clip where people mixed both, which then loses its Hindi.
- Offered an answer such as [no speech], it gives it for clear speech too, and for whole chunks. It is never offered.
- After the last word it can go on inventing sentences, timed past the end of the audio, or repeat one line until it runs out of tokens.
- On silence it invents speech when asked for times, up to 157 words in two silent minutes, so ffmpeg measures the sound first and silence is never sent. On faint noise, asked plainly, it reads the name list in the prompt back, so there is always a name list.
- It does not say who is speaking.
- An answer can stop early or loop while people are still talking. transcribe asks again for the part that is missing, in shorter pieces.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
from itertools import groupby
from typing import Any, Callable

from .bedrock import converse
from .glossary import PROMPT_LEAD

log = logging.getLogger(__name__)

MAX_CLIP_S = 120  # sentence times stayed within a second at this length; at four minutes they drifted by two
UNCLEAR = "[unclear audio]"
_WORDS = "Transcribe this audio word for word in the language spoken. Do not translate. If a sentence is spoken in English, write it in English. If Hindi words are spoken, write those words in Devanagari. "
_ENGLISH = "Transcribe this English audio word for word. "
_LANGUAGE = "Which languages are spoken in this audio? Answer with one word: English, Hindi or both."
_TIMED = "Start each sentence on a new line with its start and end time, like [ 0m1s210ms - 0m8s730ms ]. "
_ONLY = "Reply with the transcript only. "
_FALLBACK_NAMES = "HireDue, Sheryians, Instahyre."
_STAMP = re.compile(r"^\s*\[\s*(\d+)m(\d+)s(\d+)ms\s*-\s*(\d+)m(\d+)s(\d+)ms\s*\]\s*(.*)$")
_PART_STAMP = re.compile(r"\[\s*\d+m[\dms\s-]*\]?")
# Fast Hindi came to 6 tokens a second as plain text and 14 with times; double that leaves room and still stops a runaway answer early.
PLAIN_TOKENS_PER_S, TIMED_TOKENS_PER_S = 15, 30
LOOP_LINES = 4  # the same line this many times in a row is the model looping, not a person
END_SLACK_S = 1.0  # a real last sentence can be timed slightly past the end
USUAL_CHARS_PER_S = 12
CHARS_PER_S = 40  # fast speech is about 20 characters a second
AUDIO_ARGS = ["-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k"]  # one channel at 16 kHz is what speech models resample to anyway
UNHEARD_S = 4  # this much sound after the last sentence means that the answer stopped early
RETRY_PIECE_S = 40  # after a failure on two minutes, pieces this long gave back more words than halves did; 20 s turned some English into Hindi
MIN_PIECE_S = 8  # shorter pieces give the model too little to go on
MIN_SOUND_S = 0.2  # less sound than this is nobody speaking
MAX_REPEATS = 8  # after about this many more pieces, one clip gets no further ones
_QUIET = re.compile(r"silence_(start|end): (-?[\d.]+)")

Line = tuple[float, float, str]  # start, end, text
Runner = Callable[..., Any]


def _with_names(prompt: str) -> str:
    """The Vocabulary line, made up to at least three names: a shorter list read back could be a real answer."""
    if not prompt:
        return PROMPT_LEAD + _FALLBACK_NAMES
    return prompt if prompt.count(",") >= 3 else f"{prompt.rstrip('. ')}, {_FALLBACK_NAMES}"


def _is_name_list(text: str, names: str) -> bool:
    items = [x.strip(" .\n") for x in text.split(",") if x.strip(" .\n")]
    known = names.casefold()
    return len(items) >= 3 and all(x.casefold() in known for x in items)


def _without_loops(text: str) -> tuple[str, bool]:
    """(text, whether it looped). A phrase of up to 12 words said LOOP_LINES times in a row is kept once, and half-written times are dropped."""
    said = _PART_STAMP.sub(" ", text).split()
    out: list[str] = []
    i, looped = 0, False
    while i < len(said):
        for n in range(1, 13):
            times = 1
            while said[i : i + n] == said[i + n * times : i + n * (times + 1)] and len(said) >= i + n * (times + 1):
                times += 1
            if times >= LOOP_LINES:
                out += said[i : i + n]
                i += n * times
                looped = True
                break
        else:
            out.append(said[i])
            i += 1
    return " ".join(out), looped


def _timed_lines(answer: str, duration_s: float, cut: bool = False) -> list[Line]:
    """The sentences that can be real: a looping line once, and none timed past the end of the audio, except a lone first one in a turn shorter than the model's own rounding. In an answer that was cut off, a sentence too long for its time is the model running away and is dropped."""
    lines: list[Line] = []
    for raw in answer.splitlines():
        m = _STAMP.match(raw)
        if m:
            a, b, c, d, e, f = (int(x) for x in m.groups()[:6])
            lines.append((a * 60 + b + c / 1000, d * 60 + e + f / 1000, m.group(7).strip()))
        elif lines and raw.strip():
            start, end, text = lines[-1]
            lines[-1] = (start, end, f"{text} {raw.strip()}")
    whole: list[Line] = []
    for start, end, text in lines:
        text, looped = _without_loops(text)
        if cut and looped:  # its end time is made up as well; the words that are left took about this long
            end = min(end, start + len(text) / USUAL_CHARS_PER_S)
        elif cut and len(text) > CHARS_PER_S * max(end - start, 1.0):
            continue
        whole.append((start, end, text))
    lines = whole
    said: list[Line] = []
    for _, run in groupby((x for x in lines if x[2]), key=lambda x: x[2]):
        same = list(run)
        said += same[:1] if len(same) >= LOOP_LINES else same
    fits = [x for x in said if x[1] <= duration_s + END_SLACK_S]
    return [x for x in fits if x[0] < duration_s] or (fits[:1] if fits and fits[0] is said[0] else [])


def _ask(bedrock: Any, model: str, path: str, duration_s: float, prompt: str) -> tuple[dict[str, Any], float]:
    """(the answer, how far into the clip it can be believed). The answer is as transcribe describes. A Hindi answer for audio that the model itself calls English is asked for again as English."""
    names = _with_names(prompt)
    with open(path, "rb") as f:
        audio = {"audio": {"format": "mp3", "source": {"bytes": f.read()}}}
    answer, heard = _two_questions(bedrock, model, audio, duration_s, names, _WORDS)
    if hindi_share(words(answer)) > 0.3:
        language = converse(bedrock, model, [audio, {"text": _LANGUAGE}], 20)[0].casefold()
        if "english" in language and "hindi" not in language and "both" not in language:
            again, reached = _two_questions(bedrock, model, audio, duration_s, names, _ENGLISH)
            if words(again) not in ("", UNCLEAR):
                return again, reached
    return answer, heard


def _two_questions(bedrock: Any, model: str, audio: dict[str, Any], duration_s: float, names: str, wording: str) -> tuple[dict[str, Any], float]:
    """The timed question, and the plain one when the timed answer was cut off or has no usable times."""
    answer, cut = converse(bedrock, model, [audio, {"text": wording + _TIMED + _ONLY + names}], int(200 + TIMED_TOKENS_PER_S * duration_s))
    lines = _timed_lines(answer, duration_s, cut)
    if _is_name_list(" ".join(x[2] for x in lines), names):
        return {"text": ""}, duration_s
    timed = {"segments": [{"start": start, "text": text} for start, _, text in lines]}
    if lines and not cut:
        return timed, lines[-1][1]
    text, cut = converse(bedrock, model, [audio, {"text": wording + _ONLY + names}], int(60 + PLAIN_TOKENS_PER_S * duration_s))
    if _is_name_list(text, names):
        return {"text": ""}, duration_s
    if lines:  # the timed answer keeps the language; the plain one may translate
        return timed, lines[-1][1]
    text, looped = _without_loops(text)
    if cut or looped or len(text) > CHARS_PER_S * max(duration_s, 1.0):
        return {"text": UNCLEAR}, 0.0
    return {"text": text}, duration_s


def _quiet(path: str, duration_s: float, run: Runner) -> list[tuple[float, float]]:
    """The silent stretches of a clip as (start, end)."""
    p = run(["ffmpeg", "-nostdin", "-hide_banner", "-threads", "1", "-i", path, "-af", "silencedetect=noise=-50dB:d=0.3", "-f", "null", "-"], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg silencedetect exited {p.returncode}")
    found = [(kind, float(at)) for kind, at in _QUIET.findall(p.stderr or "")]
    return [(at, next((t for k, t in found[i + 1 :] if k == "end"), duration_s)) for i, (kind, at) in enumerate(found) if kind == "start"]


def _sound(quiet: list[tuple[float, float]], start: float, end: float) -> float:
    return end - start - sum(max(0.0, min(b, end) - max(a, start)) for a, b in quiet)


def _pause_near(quiet: list[tuple[float, float]], at: float, within: float) -> float:
    """The middle of the nearest pause, so that a cut does not split a word, or at itself when there is none."""
    middles = [(a + b) / 2 for a, b in quiet if abs((a + b) / 2 - at) <= within]
    return min(middles, key=lambda m: abs(m - at), default=at)


def transcribe(bedrock: Any, model: str, path: str, duration_s: float, prompt: str, *, run: Runner = subprocess.run, pieces: bool = False) -> dict[str, Any]:
    """What is said in an MP3 of at most MAX_CLIP_S: {'segments': [{start, text}]}, or {'text': ...} when the times are unusable, '' when nobody speaks and UNCLEAR when no answer can be believed. prompt is glossary.transcription_prompt.

    When the answer stops while people are still talking, the rest is asked for on its own; when it cannot be believed at all, the clip is asked about in shorter pieces. pieces starts with those, for a second opinion on a clip that was answered in the wrong language."""
    left = MAX_REPEATS
    quiet = _quiet(path, duration_s, run)

    def in_pieces(start: float, end: float) -> dict[str, Any]:
        n = max(2, round((end - start) / RETRY_PIECE_S))
        step = (end - start) / n
        edges = [start, *(_pause_near(quiet, start + step * i, step / 4) for i in range(1, n)), end]
        return _join([(a, ask(a, b)) for a, b in zip(edges, edges[1:])])

    def ask(start: float, end: float, pieces: bool = False) -> dict[str, Any]:
        """The answer for one stretch of the clip, with times counted from the start of the clip."""
        nonlocal left
        length = end - start
        if _sound(quiet, start, end) < MIN_SOUND_S:
            return {"text": ""}
        if pieces:
            answer, heard = {"text": UNCLEAR}, 0.0
        elif length == duration_s:
            answer, heard = _ask(bedrock, model, path, length, prompt)
        else:
            left -= 1
            with tempfile.TemporaryDirectory() as tmp:
                piece = os.path.join(tmp, "piece.mp3")
                p = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", path, *AUDIO_ARGS, piece], capture_output=True, text=True, timeout=60)
                if p.returncode != 0:
                    raise RuntimeError(f"ffmpeg exited {p.returncode} while cutting a clip")
                answer, heard = _ask(bedrock, model, piece, length, prompt)
        for s in answer.get("segments", []):
            s["start"] += start
        heard += start
        unclear = answer.get("text") == UNCLEAR
        if left < 2 or not unclear and end - heard < UNHEARD_S or unclear and length < 2 * MIN_PIECE_S:
            return answer
        if unclear:
            return in_pieces(start, end)
        if _sound(quiet, heard, end) < UNHEARD_S:
            return answer
        cut = min(_pause_near(quiet, heard, 1.0), end - UNHEARD_S)
        if cut - start < 1.0:  # no progress: the same question would get the same answer
            return answer
        rest = in_pieces(cut, end) if end - cut > 1.5 * RETRY_PIECE_S else ask(cut, end)
        return answer if rest.get("text") in ("", UNCLEAR) else _join([(start, answer), (cut, rest)])

    answer = ask(0.0, duration_s, pieces)
    if words(answer) == UNCLEAR:
        log.warning("speech: no believable answer for a %.1f s clip", duration_s)
    return answer


def _join(parts: list[tuple[float, dict[str, Any]]]) -> dict[str, Any]:
    """The answers for neighbouring stretches as one. A text without times starts where its stretch does."""
    if all(a.get("text") in ("", UNCLEAR) for _, a in parts):
        return {"text": UNCLEAR if any(a["text"] for _, a in parts) else ""}
    return {"segments": [s for start, a in parts for s in (a.get("segments") or ([{"start": start, "text": a["text"]}] if a.get("text") else []))]}


def hindi_share(text: str) -> float:
    """How much of the text is in Devanagari, from 0 to 1."""
    hindi, latin = len(re.findall(r"[\u0900-\u097F]", text)), len(re.findall(r"[A-Za-z]", text))
    return hindi / (hindi + latin) if hindi + latin else 0.0


def words(answer: dict[str, Any]) -> str:
    """transcribe's answer as one line of text."""
    return " ".join(s["text"] for s in answer["segments"]) if "segments" in answer else answer["text"]

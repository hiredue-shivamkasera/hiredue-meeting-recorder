"""The two Bedrock models: DeepSeek for notes, Voxtral for speech. The awkward answers below were all seen in real calls on 2026-12-29."""
import re
import subprocess

import pytest
from fastapi.testclient import TestClient

from recorder_glue import bedrock, notes, speech, transcriber
from tests.fake_s3 import error


class Bedrock:
    """converse answered from a list of (text, stop reason). The question about the language always gets language, and is counted apart."""

    def __init__(self, *answers, language="Both"):
        self.answers, self.calls, self.language, self.checks = list(answers), [], language, 0

    def converse(self, **kw):
        if asked(kw) == speech._LANGUAGE:
            self.checks += 1
            return {"output": {"message": {"content": [{"text": self.language}]}}, "stopReason": "end_turn"}
        self.calls.append(kw)
        text, stop = self.answers.pop(0)
        return {"output": {"message": {"content": [{"reasoningContent": {}}, {"text": text}] if text else []}}, "stopReason": stop}


def asked(call):
    return call["messages"][0]["content"][-1]["text"]


# Notes.

def test_notes_go_to_the_profile_in_the_setting_without_a_response_format():
    arn = "arn:aws:bedrock:ap-south-1:1:application-inference-profile/abc"
    b = Bedrock(("## Summary\n- ok", "end_turn"))
    assert notes.generate(b, arn, "T", "2026-12-29", ["[00:00:01] A: hi"]) == "## Summary\n- ok"
    call = b.calls[0]
    assert call["modelId"] == arn and "startup" in call["system"][0]["text"] and [m["role"] for m in call["messages"]] == ["user"]
    assert set(call) == {"modelId", "system", "messages", "inferenceConfig"}


@pytest.mark.parametrize("fence", ["```markdown\n{}\n```", "```\n{}\n```", "```json\n{}\n```", "\n```md\n{}```\n"])
def test_a_code_fence_around_the_whole_answer_is_dropped(fence):
    assert bedrock.strip_fence(fence.format("## Summary\n- a")) == "## Summary\n- a"


def test_a_fence_inside_the_notes_stays():
    text = "## Summary\n- run\n```\nls\n```"
    assert bedrock.strip_fence(text) == text


@pytest.mark.parametrize("answer", [("## Summary\n- cut", "max_tokens"), ("", "end_turn")])
def test_cut_off_or_empty_notes_fail_instead_of_being_saved(answer):
    with pytest.raises(RuntimeError):
        notes.generate(Bedrock(answer), "m", "T", "d", ["x"])


# Speech.

@pytest.fixture
def clip(tmp_path):
    p = tmp_path / "chunk_0000.mp3"
    p.write_bytes(b"ID3audio")
    return str(p)


NAMES = "These names may occur, spelled like this: HireDue, Sheryians, Instahyre."


class Ffmpeg:
    """silencedetect with the given silent stretches, and a cutter that writes the times it was asked for into the piece."""

    def __init__(self, *quiet):
        self.quiet, self.cuts = quiet, []

    def __call__(self, cmd, **kw):
        if "-af" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "".join(f"[silencedetect @ 0x1] silence_start: {a}\n[silencedetect @ 0x1] silence_end: {b} | silence_duration: {b - a}\n" for a, b in self.quiet))
        cut = (float(cmd[cmd.index("-ss") + 1]), float(cmd[cmd.index("-t") + 1]))
        self.cuts.append(cut)
        open(cmd[-1], "wb").write(b"piece")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def hear(clip, seconds, *answers, prompt=NAMES, quiet=None, language="Both", **how):
    """quiet left out: nothing is heard after the last sentence, so the answer is never short."""
    b = Bedrock(*answers, language=language)
    ends = [int(m) * 60 + int(s) + 1 for m, s in re.findall(r"- (\d+)m(\d+)s", answers[0][0])] if answers else []
    ff = how.pop("ffmpeg", None) or Ffmpeg(*(quiet if quiet is not None else [(min(max(ends), seconds), seconds)] if ends else []))
    return speech.transcribe(b, "vox", clip, seconds, prompt, run=ff, **how), b.calls


def test_timed_lines_become_segments(clip):
    out, calls = hear(clip, 120.0, ("[ 0m0s114ms - 0m0s964ms ] Good morning team.\n[ 1m5s210ms - 1m9s480ms ] ठीक है, meeting कल है।\nand one more thing", "end_turn"))
    assert out == {"segments": [{"start": 0.114, "text": "Good morning team."}, {"start": 65.21, "text": "ठीक है, meeting कल है। and one more thing"}]}
    call = calls[0]
    assert len(calls) == 1 and call["messages"][0]["content"][0]["audio"] == {"format": "mp3", "source": {"bytes": b"ID3audio"}}
    assert "Do not translate" in asked(call) and "Instahyre" in asked(call) and call["inferenceConfig"]["temperature"] == 0
    assert "system" not in call  # Bedrock refuses Voxtral requests that have one
    assert "no speech" not in asked(call).lower()  # offered that answer, the model gives it for clear speech too


def test_neither_question_tells_the_model_that_hindi_is_spoken(clip):
    _, calls = hear(clip, 120.0, ("x", "end_turn"), ("a", "end_turn"))
    for call in calls:
        assert "mix Hindi" not in asked(call) and "If a sentence is spoken in English, write it in English." in asked(call)  # said as a fact, it turned an English video into Hindi


def test_sentences_timed_past_the_end_of_the_audio_are_invented_and_dropped(clip):
    out, _ = hear(clip, 2.0, ("[ 0m0s696ms - 0m1s816ms ] Can you share your screen?\n[ 0m2s156ms - 0m2s416ms ] Yes.\n[ 0m2s416ms - 0m2s676ms ] Sure.", "max_tokens"), ("क्या आप स्क्रीन शेयर कर सकते हैं?", "end_turn"))
    assert out == {"segments": [{"start": 0.696, "text": "Can you share your screen?"}]}  # the timed answer keeps the language; the plain one may translate


def test_a_one_word_turn_timed_just_past_its_end_is_kept(clip):
    loop = "\n".join(f"[ 0m1s{i}10ms - 0m1s{i}90ms ] Yes." for i in range(2, 9))
    out, _ = hear(clip, 0.54, ("[ 0m0s699ms - 0m1s210ms ] Yes.\n" + loop, "max_tokens"), ("हाँ", "end_turn"))
    assert [s["text"] for s in out["segments"]] == ["Yes."]


def test_the_same_line_over_and_over_is_kept_once(clip):
    out, _ = hear(clip, 60.0, ("\n".join(f"[ 0m{s}s0ms - 0m{s}s900ms ] तो," for s in range(1, 58)), "end_turn"), quiet=[(2.0, 60.0)])
    assert out == {"segments": [{"start": 1.0, "text": "तो,"}]}
    twice, _ = hear(clip, 60.0, ("[ 0m1s0ms - 0m2s0ms ] Yes.\n[ 0m2s0ms - 0m3s0ms ] Yes.", "end_turn"))
    assert len(twice["segments"]) == 2  # people do repeat themselves


def test_silence_reads_the_names_back_and_becomes_nothing(clip):
    invented = "[ 0m1s210ms - 0m8s730ms ] So, I'm going to be talking about HireDue.\n" * 3
    assert hear(clip, 20.0, (invented, "max_tokens"), ("HireDue, Sheryians, Instahyre.", "end_turn"))[0] == {"text": ""}
    listed = "\n".join(f"[ 0m{i}s0ms - 0m{i}s900ms ] {w}," for i, w in enumerate(("HireDue", "Sheryians", "Instahyre")))
    assert hear(clip, 60.0, (listed, "end_turn"))[0] == {"text": ""}
    assert hear(clip, 4.0, ("[ 0m0s100ms - 0m1s0ms ] HireDue.", "end_turn"))[0]["segments"]  # one name can be a real answer


def test_an_empty_vocabulary_still_gives_silence_names_to_read_back(clip):
    out, calls = hear(clip, 4.0, ("x", "max_tokens"), ("HireDue, Sheryians, Instahyre.", "end_turn"), prompt="")
    assert out == {"text": ""} and "HireDue, Sheryians, Instahyre" in asked(calls[0])
    out, calls = hear(clip, 4.0, ("[ 0m0s0ms - 0m1s0ms ] hi", "end_turn"), prompt="These names may occur, spelled like this: Acme.")
    assert "Acme, HireDue, Sheryians, Instahyre." in asked(calls[0])


def test_what_a_loop_hides_is_asked_for_on_its_own(clip):
    loop = "\n".join(f"[ 0m5s{i}ms - 0m5s{i + 1}ms ] haan" for i in range(300))
    ff = Ffmpeg()
    out, _ = hear(clip, 45.0, (loop, "max_tokens"), ("यह सब।", "end_turn"), ("[ 0m0s0ms - 0m39s0ms ] The rest.", "end_turn"), ffmpeg=ff)
    assert [s["text"] for s in out["segments"]] == ["haan", "The rest."] and ff.cuts[0][0] < 6


def test_two_runaway_answers_are_marked_unclear_not_silent(clip):
    assert hear(clip, 12.0, ("x", "max_tokens"), ("x", "max_tokens"))[0] == {"text": speech.UNCLEAR}


RUNAWAY = [("x", "max_tokens"), ("x", "max_tokens")]


def test_a_clip_that_cannot_be_believed_is_asked_about_in_pieces_cut_at_pauses(clip):
    ff = Ffmpeg((41.0, 42.0), (79.0, 79.6))
    line = "[ 0m1s0ms - 0m38s0ms ] "
    out, _ = hear(clip, 120.0, *RUNAWAY, (line + "One.", "end_turn"), (line + "दो।", "end_turn"), (line + "Three.", "end_turn"), ffmpeg=ff)
    assert [(round(a, 1), round(n, 1)) for a, n in ff.cuts] == [(0.0, 41.5), (41.5, 37.8), (79.3, 40.7)]
    assert out == {"segments": [{"start": 1.0, "text": "One."}, {"start": 42.5, "text": "दो।"}, {"start": 80.3, "text": "Three."}]}


def test_pieces_that_all_fail_stop_asking_and_say_unclear(clip):
    out, calls = hear(clip, 120.0, *RUNAWAY * 20)
    assert out == {"text": speech.UNCLEAR} and len(calls) <= 2 * (speech.MAX_REPEATS + 3)


def test_an_answer_that_stops_while_people_talk_is_continued(clip):
    ff = Ffmpeg((30.0, 31.0))
    out, _ = hear(clip, 50.0, ("[ 0m0s0ms - 0m30s0ms ] First half.", "end_turn"), ("[ 0m1s0ms - 0m19s0ms ] Second half.", "end_turn"), ffmpeg=ff)
    assert ff.cuts == [(30.5, 19.5)] and [s["text"] for s in out["segments"]] == ["First half.", "Second half."] and out["segments"][1]["start"] == 31.5


def test_silence_is_never_sent(clip):
    assert hear(clip, 120.0, quiet=[(0.0, 120.0)]) == ({"text": ""}, [])
    ff = Ffmpeg((30.0, 50.0))
    out, calls = hear(clip, 50.0, ("[ 0m0s0ms - 0m30s0ms ] All of it.", "end_turn"), ffmpeg=ff)
    assert len(calls) == 1 and ff.cuts == [] and len(out["segments"]) == 1  # a silent end is not a missing one


def test_a_phrase_repeated_inside_one_sentence_is_kept_once(clip):
    out, _ = hear(clip, 60.0, ("[ 0m1s0ms - 0m58s0ms ] अच्छा बाहर। " + "यह है, " * 400 + "[ 0m34s", "max_tokens"), ("यह है, " * 400, "max_tokens"), quiet=[(4.0, 60.0)])
    assert out == {"segments": [{"start": 1.0, "text": "अच्छा बाहर। यह है,"}]}
    said, _ = hear(clip, 60.0, ("[ 0m1s0ms - 0m58s0ms ] Yeah, yeah, yeah, makes sense.", "end_turn"))
    assert said["segments"][0]["text"] == "Yeah, yeah, yeah, makes sense."


def test_hindi_for_audio_the_model_calls_english_is_asked_for_again(clip):
    hindi, english = ("यह फिल्म दिखाती है।", "end_turn"), ("[ 0m0s0ms - 0m11s0ms ] This film shows it.", "end_turn")
    out, calls = hear(clip, 12.0, ("x", "max_tokens"), hindi, english, quiet=[], language="The audio is in English.")
    assert speech.words(out) == "This film shows it." and "English audio" in asked(calls[2]) and "Instahyre" in asked(calls[2])
    for heard in ("Both", "Hindi", "Hindi and English."):
        assert speech.words(hear(clip, 12.0, ("x", "max_tokens"), hindi, quiet=[], language=heard)[0]) == hindi[0]


def test_a_second_opinion_starts_with_the_pieces(clip):
    ff = Ffmpeg()
    line = "[ 0m1s0ms - 0m39s0ms ] "
    out, calls = hear(clip, 120.0, *[(line + "In English.", "end_turn")] * 3, ffmpeg=ff, pieces=True)
    assert len(calls) == 3 and len(ff.cuts) == 3 and speech.hindi_share(speech.words(out)) == 0


def test_more_words_than_anyone_can_say_in_the_time_are_unclear(clip):
    out, _ = hear(clip, 0.8, ("[ 0m1s210ms - 0m8s730ms ] हेलो", "end_turn"), ("हेलो, मैं एक सॉफ्टवेयर हूँ। मैं आपको बताऊँ कि आपका इंटरव्यू कब है।", "end_turn"))
    assert out == {"text": speech.UNCLEAR}


def test_the_answer_length_is_capped_by_the_audio_length(clip):
    _, calls = hear(clip, 120.0, ("x", "end_turn"), ("a", "end_turn"))
    assert [c["inferenceConfig"]["maxTokens"] for c in calls] == [3800, 1860]


# The transcriber service: what Attendee's bots call in place of OpenAI.

def service(monkeypatch, bedrock_client, seconds, pieces=()):
    monkeypatch.setattr(transcriber, "client", lambda: bedrock_client)
    lengths = iter([seconds, *pieces])

    def run(cmd, **kw):
        if "silencedetect" in " ".join(cmd):
            return subprocess.CompletedProcess(cmd, 0, "", "silence_start: 2\nsilence_end: 300\n")
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, f"{next(lengths)}\n", "")
        for i in range(len(pieces)):
            open(cmd[-1] % i, "wb").write(b"piece%d" % i)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(transcriber.subprocess, "run", run)
    return TestClient(transcriber.app)


def post(client, prompt=NAMES):
    return client.post("/v1/audio/transcriptions", files={"file": ("file.mp3", b"ID3live", "audio/mpeg")}, data={"model": "anything", "prompt": prompt}, headers={"Authorization": "Bearer unused"})


def test_the_service_answers_attendee_in_openais_shape(monkeypatch):
    b = Bedrock(("[ 0m0s100ms - 0m1s0ms ] कल demo है।\n[ 0m1s100ms - 0m2s0ms ] Okay?", "end_turn"))
    r = post(service(monkeypatch, b, 3.0))
    assert r.status_code == 200 and r.json() == {"text": "कल demo है। Okay?"}
    assert b.calls[0]["messages"][0]["content"][0]["audio"]["source"]["bytes"] == b"ID3live" and "HireDue" in asked(b.calls[0])


def test_a_five_minute_turn_is_cut_into_pieces_the_model_can_hear(monkeypatch):
    line = "[ 0m1s0ms - 0m2s0ms ] "
    b = Bedrock((line + "One.", "end_turn"), ("x", "max_tokens"), ("HireDue, Sheryians, Instahyre.", "end_turn"), (line + "Three.", "end_turn"))
    r = post(service(monkeypatch, b, 300.0, (120.0, 120.0, 60.0)))
    assert r.json() == {"text": "One. Three."} and [c["messages"][0]["content"][0]["audio"]["source"]["bytes"] for c in b.calls] == [b"piece0", b"piece1", b"piece1", b"piece2"]


def test_a_bedrock_failure_is_a_502_so_attendee_tries_again(monkeypatch):
    class Down:
        def converse(self, **kw):
            raise error("ThrottlingException", "Converse")

    r = post(service(monkeypatch, Down(), 3.0))
    assert r.status_code == 502 and "ThrottlingException" in r.json()["detail"]

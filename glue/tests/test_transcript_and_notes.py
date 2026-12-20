from recorder_glue import notes
from recorder_glue.transcript import format_lines


def test_format_lines_sorts_and_labels():
    utterances = [
        {"speaker_name": "Sneha", "timestamp_ms": 65000, "duration_ms": 1000, "transcription": {"transcript": "ठीक है, let's ship it"}},
        {"speaker_name": "Shivam", "timestamp_ms": 1000, "duration_ms": 1000, "transcription": {"transcript": "Good morning"}},
        {"speaker_name": "Shivam", "timestamp_ms": 2000, "duration_ms": 1000, "transcription": {"transcript": "   "}},
    ]
    assert format_lines(utterances) == ["[00:00:01] Shivam: Good morning", "[00:01:05] Sneha: ठीक है, let's ship it"]


def test_summary_section_extracts_only_summary():
    md = "## Summary\n- we agreed\n- on things\n## Decisions\n- ship\n## Action items\n- Shivam: x, by Friday\n## Open questions\n- (none)"
    assert notes.summary_section(md) == "- we agreed\n- on things"


def test_summary_section_missing_returns_empty():
    assert notes.summary_section("## Decisions\n- a") == ""


def test_prompt_truncates_long_transcripts():
    msgs = notes.build_messages("T", "2026-10-20", ["x" * 1000] * 500, max_chars=5000)
    assert "[transcript truncated]" in msgs[1]["content"]
    assert "## Open questions" in msgs[1]["content"]


def test_format_lines_makes_epoch_timestamps_relative():
    utterances = [
        {"timestamp_ms": 1792130099000, "speaker_name": "Shivam Kasera", "transcription": {"transcript": "Hello"}},
        {"timestamp_ms": 1792130164000, "speaker_name": "Sneha", "transcription": {"transcript": "Hi"}},
    ]
    assert format_lines(utterances) == ["[00:00:00] Shivam Kasera: Hello", "[00:01:05] Sneha: Hi"]


def test_video_shift_is_the_quiet_time_before_the_first_utterance():
    # The transcript's 00:00:00 is the first person speaking; the video starts when recording started, so seeking needs the gap.
    from recorder_glue.transcript import video_shift_seconds

    start = 1792164590856  # bot_WkbtfxB5Ttflciv1: recording started 15:29:50Z
    assert video_shift_seconds([{"timestamp_ms": start + 184_000, "transcription": {"transcript": "hi"}}], start) == 184.0


def test_video_shift_corrects_caption_times_that_arrive_five_and_a_half_hours_early():
    # Seen on bots WkbtfxB5 and GO2rhmMD: Meet caption times come back as IST wall-clock read as UTC, 19,800,000 ms before the recording's own clock.
    from recorder_glue.transcript import video_shift_seconds

    start = 1792164590856
    assert video_shift_seconds([{"timestamp_ms": 1792144974813, "transcription": {"transcript": "hi"}}], start) == 183.957


def test_video_shift_is_unknown_without_a_start_or_with_an_impossible_gap():
    from recorder_glue.transcript import video_shift_seconds

    u = [{"timestamp_ms": 1792164590856, "transcription": {"transcript": "hi"}}]
    assert video_shift_seconds(u, None) is None
    assert video_shift_seconds([], 1792164590856) is None
    assert video_shift_seconds(u, 1792164590856 + 9 * 3600_000) is None  # neither reading lands inside a call
    assert video_shift_seconds([{"timestamp_ms": 5000, "transcription": {"transcript": "hi"}}], 1792164590856) == 0.0  # offsets already relative to the recording: the printed times are video times

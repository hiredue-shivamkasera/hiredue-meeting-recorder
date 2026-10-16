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

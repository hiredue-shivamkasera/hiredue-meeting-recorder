from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from recorder_glue.blob import RecordingBlobs, blob_name_from_url, call_seconds, download_filename

ATTENDEE_URL = "https://stmeetrecb2c1cd.blob.core.windows.net/recordings/bot_hfuFkuNziOej1W2d-rec_XhjNxFagZkwBLvlZ.mp4?se=2026-12-20T10%3A00%3A00Z&sp=r&sv=2024-11-04&sr=b&sig=abc"
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
BLOBS = RecordingBlobs("stmeetrecb2c1cd", "a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2V5a2U=", "recordings")


def test_blob_name_comes_from_attendees_signed_url():
    assert blob_name_from_url(ATTENDEE_URL, "recordings") == "bot_hfuFkuNziOej1W2d-rec_XhjNxFagZkwBLvlZ.mp4"


def test_blob_name_is_none_when_the_url_points_elsewhere():
    # A URL into another container would make us sign a link to the wrong file, so it reads as "unknown", not as a name.
    assert blob_name_from_url("https://x.blob.core.windows.net/other/a.mp4?sig=1", "recordings") is None
    assert blob_name_from_url(None, "recordings") is None
    assert blob_name_from_url("", "recordings") is None


def test_playback_url_is_read_only_inline_and_short_lived():
    url = BLOBS.playback_url("bot_1-rec_2.mp4", now=NOW)
    p = urlparse(url)
    q = parse_qs(p.query)
    assert p.netloc == "stmeetrecb2c1cd.blob.core.windows.net" and p.path == "/recordings/bot_1-rec_2.mp4"
    assert q["sp"] == ["r"] and q["sr"] == ["b"] and q["rsct"] == ["video/mp4"] and "rscd" not in q
    assert q["se"][0].startswith("2026-12-20T13:00")  # four hours: long enough to watch a long call without the player losing its source mid-way


def test_download_url_asks_the_browser_to_save_with_a_readable_name():
    url = BLOBS.download_url("bot_1-rec_2.mp4", "2026-12-18 Weekly sync.mp4", now=NOW)
    q = parse_qs(urlparse(url).query)
    assert q["rscd"][0] == "attachment; filename=\"2026-12-18 Weekly sync.mp4\"; filename*=UTF-8''2026-12-18%20Weekly%20sync.mp4"
    assert q["sp"] == ["r"]


def test_download_filename_drops_characters_browsers_refuse():
    assert download_filename("2026-12-18", 'Shivam / Sanglap: "GTM"') == "2026-12-18 Shivam Sanglap GTM.mp4"
    assert download_filename("2026-12-18", "") == "2026-12-18 Meeting.mp4"


def test_call_seconds_runs_from_recording_start_to_leaving():
    events = [{"type": "joined_meeting", "created_at": "2026-12-18T05:00:00Z"}, {"type": "recording_permission_granted", "created_at": "2026-12-18T05:00:05Z"}, {"type": "left_meeting", "created_at": "2026-12-18T05:30:05Z"}]
    assert call_seconds(events) == 1800
    # No left_meeting means Attendee never saw the end; a guessed length would show as a real duration in the UI.
    assert call_seconds(events[:2]) is None


def test_download_name_survives_non_ascii_titles():
    # Browsers that ignore filename* need a plain ASCII filename=; the others get the real title from filename*.
    url = BLOBS.download_url("b.mp4", "2026-12-18 Café – sync.mp4", now=NOW)
    cd = parse_qs(urlparse(url).query)["rscd"][0]
    assert cd.startswith('attachment; filename="2026-12-18 Cafe - sync.mp4"; ')
    assert "filename*=UTF-8''2026-12-18%20Caf%C3%A9%20%E2%80%93%20sync.mp4" in cd


def test_size_is_none_for_a_missing_blob_and_upload_sets_the_content_type(tmp_path):
    from azure.core.exceptions import ResourceNotFoundError

    from recorder_glue.blob import RecordingBlobs

    calls = {}

    class Client:
        def __init__(self, name):
            self.name = name

        def get_blob_properties(self):
            if self.name == "gone.mp4":
                raise ResourceNotFoundError("nope")
            return type("Props", (), {"size": 0 if self.name == "empty.mp4" else 42})()

        def upload_blob(self, data, overwrite, content_settings):
            calls[self.name] = (data.read(), overwrite, content_settings.content_type)

    b = RecordingBlobs("stmeetrec", "a2V5", "recordings")
    b._client = Client
    assert b.size("gone.mp4") is None and b.size("empty.mp4") == 0 and b.size("ok.mp4") == 42
    f = tmp_path / "t.jpg"
    f.write_bytes(b"jpg")
    b.upload("thumbs/bot_1.jpg", str(f), "image/jpeg")
    assert calls["thumbs/bot_1.jpg"] == (b"jpg", True, "image/jpeg")

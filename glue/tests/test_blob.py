from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from recorder_glue import blob as blob_mod
from recorder_glue.blob import RecordingBlobs, UploadIncomplete, blob_name_from_url, call_seconds, download_filename
from tests.fake_s3 import BUCKET, HOST, FakeS3, error

ATTENDEE_URL = f"{HOST}/bot_hfuFkuNziOej1W2d-rec_XhjNxFagZkwBLvlZ.mp4?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Expires=1800&X-Amz-Signature=abc"
BLOBS = RecordingBlobs(BUCKET, "ap-south-1")


def query(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def with_fake():
    s3 = FakeS3()
    return RecordingBlobs(BUCKET, "ap-south-1", client=s3), s3


def test_blob_name_comes_from_attendees_signed_url():
    name = "bot_hfuFkuNziOej1W2d-rec_XhjNxFagZkwBLvlZ.mp4"
    assert blob_name_from_url(ATTENDEE_URL, BUCKET) == name
    # boto3 writes one of these three hosts depending on its addressing settings.
    assert blob_name_from_url(f"https://{BUCKET}.s3.amazonaws.com/{name}?X-Amz-Signature=1", BUCKET) == name
    assert blob_name_from_url(f"https://s3.ap-south-1.amazonaws.com/{BUCKET}/{name}?X-Amz-Signature=1", BUCKET) == name


def test_blob_name_is_none_when_the_url_points_elsewhere():
    # A URL into another bucket would make us sign a link to the wrong file, so it reads as "unknown", not as a name.
    for url in ("https://other.s3.ap-south-1.amazonaws.com/a.mp4?X-Amz-Signature=1", "https://s3.ap-south-1.amazonaws.com/other/a.mp4", f"https://{BUCKET}.s3.evil.com/a.mp4", f"https://evil.com/{BUCKET}/a.mp4", f"{HOST}/", "https://stmeetrecb2c1cd.blob.core.windows.net/recordings/a.mp4", None, ""):
        assert blob_name_from_url(url, BUCKET) is None, url


def test_playback_url_is_read_only_inline_and_short_lived():
    url = BLOBS.playback_url("bot_1-rec_2.mp4")
    p, q = urlparse(url), query(url)
    assert f"{p.scheme}://{p.netloc}" == HOST == BLOBS.host and p.path == "/bot_1-rec_2.mp4"  # the regional host: the global one redirects, and the page's CSP names this one
    assert q["response-content-type"] == "video/mp4" and "response-content-disposition" not in q
    assert q["X-Amz-Expires"] == str(4 * 3600)  # long enough to watch a long call; the role's credentials can end it sooner, and the player then asks for a new one


def test_download_url_asks_the_browser_to_save_with_a_readable_name():
    q = query(BLOBS.download_url("bot_1-rec_2.mp4", "2026-12-18 Weekly sync.mp4"))
    assert q["response-content-disposition"] == "attachment; filename=\"2026-12-18 Weekly sync.mp4\"; filename*=UTF-8''2026-12-18%20Weekly%20sync.mp4"
    assert q["X-Amz-Expires"] == "900"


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
    url = BLOBS.download_url("b.mp4", "2026-12-18 Café – sync.mp4")
    cd = query(url)["response-content-disposition"]
    assert cd.startswith('attachment; filename="2026-12-18 Cafe - sync.mp4"; ')
    assert "filename*=UTF-8''2026-12-18%20Caf%C3%A9%20%E2%80%93%20sync.mp4" in cd


def test_size_is_none_for_a_missing_blob_and_upload_sets_the_content_type(tmp_path):
    b, s3 = with_fake()
    s3.put("empty.mp4", b"")
    s3.put("ok.mp4", b"x" * 42)
    assert b.size("gone.mp4") is None and b.size("empty.mp4") == 0 and b.size("ok.mp4") == 42
    assert b.read("gone.jpg") is None and b.read("ok.mp4") == b"x" * 42
    f = tmp_path / "t.jpg"
    f.write_bytes(b"jpg")
    b.upload("thumbs/bot_1.jpg", str(f), "image/jpeg")
    b.put_bytes("canary/bot_1.png", b"png", "image/png")
    assert s3.objects["thumbs/bot_1.jpg"] == b"jpg" and s3.meta["thumbs/bot_1.jpg"]["ContentType"] == "image/jpeg"
    assert s3.objects["canary/bot_1.png"] == b"png" and s3.meta["canary/bot_1.png"]["ContentType"] == "image/png"


def test_a_refused_storage_call_is_an_error_not_a_missing_file(monkeypatch):
    # A role without s3:ListBucket gets 403 for a missing key; reading that as "no file" would mark every recording video_missing.
    b, s3 = with_fake()
    monkeypatch.setattr(s3, "head_object", lambda **k: (_ for _ in ()).throw(error("403")))
    with pytest.raises(Exception, match="403"):
        b.size("bot_1.mp4")


def test_delete_blobs_reports_what_existed_and_refuses_path_tricks():
    b, s3 = with_fake()
    s3.put("bot_1.mp4")
    assert b.delete_blobs(["bot_1.mp4", "thumbs/bot_1.jpg"]) == ["bot_1.mp4"] and not s3.objects
    for bad in ("", "/x", "thumbs/", "a/../b"):
        with pytest.raises(ValueError):
            b.delete_blobs([bad])


def test_list_recent_returns_only_new_files_under_the_prefix():
    b, s3 = with_fake()
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    s3.put("debug_screenshot_shot_a.png", created=now)
    s3.put("debug_screenshot_shot_b.png", created=now - timedelta(hours=2))
    s3.put("bot_1.mp4", created=now)
    assert b.list_recent("debug_screenshot_shot_", now - timedelta(hours=1)) == [{"name": "debug_screenshot_shot_a.png", "created": now}]


# Browser uploads: one multipart upload, a link per part.

def test_a_part_link_writes_one_part_of_one_upload():
    url = BLOBS.part_url("uploaded/up_a.mp4", "mpu1", 7)
    q = query(url)
    assert url.startswith(f"{HOST}/uploaded/up_a.mp4?") and q["uploadId"] == "mpu1" and q["partNumber"] == "7"
    assert q["X-Amz-SignedHeaders"] == "host"  # nothing else the browser would have to send
    assert not [k for k in q if "checksum" in k.lower()]  # newer SDKs sign a checksum of an empty body, which would refuse every part
    assert q["X-Amz-Expires"] == "3600"
    for bad in (("bot_1-rec_1.mp4", "mpu1", 1), ("uploaded/up_a.mp4", "", 1), ("uploaded/up_a.mp4", "mpu1", 0), ("uploaded/up_a.mp4", "mpu1", 10_001)):
        with pytest.raises(ValueError):
            BLOBS.part_url(*bad)  # never a link that could overwrite a recording


def test_begin_upload_keeps_the_files_type_and_refuses_other_names():
    b, s3 = with_fake()
    assert b.begin_upload("uploaded/up_a.mov", "video/quicktime") == "mpu1" and s3.meta["uploaded/up_a.mov"]["ContentType"] == "video/quicktime"
    with pytest.raises(ValueError):
        b.begin_upload("bot_1-rec_1.mp4", "video/mp4")


def test_finalize_joins_an_8_gb_upload_and_its_links_stop_working():
    b, s3 = with_fake()
    uid = b.begin_upload("uploaded/up_a.mp4", "video/mp4")
    part = 8 * 1024 * 1024
    for n in range(1, 1025):  # 1,024 parts is past one page of list_parts, and 8 GB is past S3's 5 GB single-copy limit
        s3.upload_part(uid, n, part)
    assert b.finalize_upload("uploaded/up_a.mp4", uid, 1024 * part) == 1024 * part
    with pytest.raises(Exception, match="NoSuchUpload"):
        s3.upload_part(uid, 1, 5)  # the browser's links can no longer change the file
    assert b.finalize_upload("uploaded/up_a.mp4", uid, 1024 * part) == 1024 * part  # a lost answer: asking again finds the finished file


def test_finalize_refuses_a_short_upload_and_leaves_it_open():
    b, s3 = with_fake()
    uid = b.begin_upload("uploaded/up_a.mp4", "video/mp4")
    with pytest.raises(UploadIncomplete):
        b.finalize_upload("uploaded/up_a.mp4", uid, 100)
    s3.upload_part(uid, 1, 60)
    with pytest.raises(UploadIncomplete) as e:
        b.finalize_upload("uploaded/up_a.mp4", uid, 100)
    assert e.value.arrived == 60 and uid in s3.uploads and not s3.objects
    s3.upload_part(uid, 2, 40)
    assert b.finalize_upload("uploaded/up_a.mp4", uid, 100) == 100


def test_delete_upload_drops_the_parts_or_the_joined_file_and_nothing_else():
    b, s3 = with_fake()
    s3.put("bot_1.mp4")
    uid = b.begin_upload("uploaded/up_a.mp4", "video/mp4")
    b.delete_upload("uploaded/up_a.mp4", uid)
    assert not s3.uploads
    uid = b.begin_upload("uploaded/up_b.mp4", "video/mp4")
    s3.upload_part(uid, 1, 3)
    b.finalize_upload("uploaded/up_b.mp4", uid, 3)
    b.delete_upload("uploaded/up_b.mp4", uid)  # joined, but never made into a recording
    assert list(s3.objects) == ["bot_1.mp4"]
    with pytest.raises(ValueError):
        b.delete_upload("bot_1.mp4", "mpu1")


def test_the_client_is_rebuilt_so_links_start_with_fresh_role_credentials(monkeypatch):
    # The SDK keeps role credentials until they are nearly over, so a link signed late would die within minutes.
    made, clock = [], [1000.0]
    monkeypatch.setattr(blob_mod, "_new_client", lambda region: made.append(region) or object())
    monkeypatch.setattr(blob_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(blob_mod, "_clients", {})
    first = RecordingBlobs(BUCKET, "ap-south-1").s3
    assert RecordingBlobs(BUCKET, "ap-south-1").s3 is first and len(made) == 1
    clock[0] += blob_mod.CLIENT_MAX_AGE_S + 1
    assert RecordingBlobs(BUCKET, "ap-south-1").s3 is not first and len(made) == 2

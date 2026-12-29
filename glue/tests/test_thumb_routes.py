import pytest

from recorder_glue import app as app_mod
from recorder_glue.blob import RecordingBlobs
from recorder_glue.imagecache import ImageCache
from recorder_glue import dashboard

from test_app import as_user, seeded


@pytest.fixture
def blob_reads(monkeypatch):
    """Blob reads answered from a dict, counted, with a fresh image cache per test."""
    reads: list[str] = []
    store = {"thumbs/bot_1.jpg": b"\xff\xd8thumb", "thumbs/bot_1-strip.jpg": b"\xff\xd8strip"}

    def read(self, name):
        reads.append(name)
        return store.get(name)

    monkeypatch.setattr(RecordingBlobs, "read", read)
    monkeypatch.setattr(app_mod, "IMAGES", ImageCache())
    return reads


def test_thumb_and_strip_are_served_by_the_glue_with_a_year_long_cache(tmp_path, blob_reads):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    for path in ("/r/bot_1/thumb.jpg", "/r/bot_1/strip.jpg"):
        assert client.get(path, headers=me, follow_redirects=False).status_code == 404
    worker.jobs.save_state("bot_1", thumb="thumbs/bot_1.jpg", thumb_at_s=700, thumb_v=123, strip={"interval_s": 15, "cols": 10, "rows": 12, "count": 120, "tile_w": 160, "tile_h": 90, "blob": "thumbs/bot_1-strip.jpg"})
    r = client.get("/r/bot_1/thumb.jpg?v=123", headers=me, follow_redirects=False)
    assert r.status_code == 200 and r.content == b"\xff\xd8thumb" and r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "private, max-age=31536000, immutable" and r.headers["etag"] == '"thumb-123"'
    assert client.get("/r/bot_1/strip.jpg?v=123", headers=me).content == b"\xff\xd8strip"
    # The second view comes from memory, and a browser holding the ETag gets a 304 without any bytes.
    assert client.get("/r/bot_1/thumb.jpg?v=123", headers=me).status_code == 200 and blob_reads == ["thumbs/bot_1.jpg", "thumbs/bot_1-strip.jpg"]
    r = client.get("/r/bot_1/thumb.jpg?v=123", headers={**me, "If-None-Match": '"thumb-123"'})
    assert r.status_code == 304 and r.content == b""
    # An old ?v= still gets the current image, but not cached for a year.
    assert client.get("/r/bot_1/thumb.jpg?v=1", headers=me).headers["cache-control"] == "private, no-cache"
    d = client.get("/data/recordings/bot_1", headers=me).json()
    assert d["thumb_url"] == "/r/bot_1/thumb.jpg?v=123"
    assert d["strip"] == {"interval_s": 15, "cols": 10, "rows": 12, "count": 120, "tile_w": 160, "tile_h": 90, "url": "/r/bot_1/strip.jpg?v=123"}


def test_a_thumb_named_in_state_but_missing_in_blob_is_404(tmp_path, blob_reads):
    client, worker = seeded(tmp_path)
    worker.jobs.save_state("bot_1", thumb="thumbs/gone.jpg", thumb_v=5)
    assert client.get("/r/bot_1/thumb.jpg?v=5", headers=as_user("a@hiredue.com")).status_code == 404


def test_image_cache_drops_the_least_recently_used_past_its_cap():
    c = ImageCache(cap_bytes=10)
    assert c.get(("a", 1), lambda: b"12345") == b"12345"
    c.get(("b", 1), lambda: b"12345")
    c.get(("a", 1), lambda: b"never")  # a is now the most recent
    c.get(("c", 1), lambda: b"123")
    assert len(c) == 2 and c.size == 8 and c.get(("b", 1), lambda: b"again") == b"again"
    assert c.get(("x", 1), lambda: None) is None and c.get(("x", 1), lambda: b"made") == b"made"


def test_thumbs_are_404_to_someone_who_cannot_open_the_recording(tmp_path, blob_reads):
    client, worker = seeded(tmp_path)
    worker.jobs.save_state("bot_1", thumb="thumbs/bot_1.jpg", strip={"interval_s": 15, "cols": 10, "rows": 12, "count": 120, "tile_w": 160, "tile_h": 90, "blob": "thumbs/bot_1-strip.jpg"})
    for path in ("/r/bot_1/thumb.jpg", "/r/bot_1/strip.jpg"):
        assert client.get(path, headers=as_user("stranger@hiredue.com"), follow_redirects=False).status_code == 404


def test_a_recording_without_a_playable_mp4_says_so_everywhere(tmp_path):
    client, worker = seeded(tmp_path)
    worker.jobs.save_state("bot_1", video_missing=True)
    me = as_user("a@hiredue.com")
    d = client.get("/data/recordings/bot_1", headers=me).json()
    assert d["has_video_file"] is False and d["video_missing"] is True and d["thumb_url"] is None and d["strip"] is None
    for path in ("/r/bot_1/stream", "/r/bot_1/download"):
        assert client.get(path, headers=me, follow_redirects=False).status_code == 404
    assert not dashboard.has_video_file({"blob_name": "x.mp4", "video_missing": True})


def test_csp_keeps_images_on_this_site_and_video_on_our_bucket(tmp_path):
    seeded(tmp_path)
    csp = app_mod.csp_for(app_mod.app.state.settings)
    assert "img-src 'self' data:;" in csp + ";" and "media-src 'self' https://stmeetrec.s3.ap-south-1.amazonaws.com;" in csp

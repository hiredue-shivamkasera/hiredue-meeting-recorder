from recorder_glue import app as app_mod
from recorder_glue import dashboard

from test_app import as_user, seeded


def test_thumb_and_strip_redirect_to_short_image_links_once_made(tmp_path):
    client, worker = seeded(tmp_path)
    me = as_user("a@hiredue.com")
    for path in ("/r/bot_1/thumb.jpg", "/r/bot_1/strip.jpg"):
        assert client.get(path, headers=me, follow_redirects=False).status_code == 404
    worker.jobs.save_state("bot_1", thumb="thumbs/bot_1.jpg", thumb_at_s=700, thumb_v=123, strip={"interval_s": 15, "cols": 10, "rows": 12, "count": 120, "tile_w": 160, "tile_h": 90, "blob": "thumbs/bot_1-strip.jpg"})
    r = client.get("/r/bot_1/thumb.jpg", headers=me, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("https://stmeetrec.blob.core.windows.net/recordings/thumbs/bot_1.jpg?") and "rsct=image/jpeg" in r.headers["location"]
    assert r.headers["cache-control"].startswith("private")
    assert "/recordings/thumbs/bot_1-strip.jpg?" in client.get("/r/bot_1/strip.jpg", headers=me, follow_redirects=False).headers["location"]
    d = client.get("/data/recordings/bot_1", headers=me).json()
    assert d["thumb_url"] == "/r/bot_1/thumb.jpg?v=123"
    assert d["strip"] == {"interval_s": 15, "cols": 10, "rows": 12, "count": 120, "tile_w": 160, "tile_h": 90, "url": "/r/bot_1/strip.jpg?v=123"}


def test_thumbs_are_404_to_someone_who_cannot_open_the_recording(tmp_path):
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


def test_csp_lets_images_come_from_blob_storage():
    assert "img-src 'self' data: https://*.blob.core.windows.net" in app_mod.CSP

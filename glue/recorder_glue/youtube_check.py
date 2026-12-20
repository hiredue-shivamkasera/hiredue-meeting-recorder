"""Finds recordings whose YouTube copy YouTube has taken down, so the site stops linking to a dead video and offers "Upload to YouTube" again.

Once a day (and once at start-up) every job with a video_id is looked up with videos.list, 50 ids per call (1 quota unit each), using the same YouTube token the uploads use. A video counts as removed when YouTube no longer lists it or its uploadStatus is rejected, deleted or failed. The job then gets youtube_removed = {at, reason, video_id} and its youtube action is reset so the button comes back; a video that reappears has the flag cleared. A successful re-upload clears it too (pipeline._youtube).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

BATCH = 50
CHECK_EVERY_S = 24 * 3600
REMOVED_UPLOAD_STATUSES = ("rejected", "deleted", "failed")

VideosStatus = Callable[[list[str]], dict[str, dict[str, str] | None]]


def removal_reason(status: dict[str, str] | None) -> str | None:
    """Why YouTube no longer plays this video, in words for the watch page; None while it is fine (or still processing)."""
    if status is None:
        return "YouTube no longer lists the video"
    upload = status.get("upload", "")
    if upload in REMOVED_UPLOAD_STATUSES:
        detail = status.get("rejection") or status.get("failure") or ""
        return f"YouTube marked the upload {upload}" + (f" ({detail})" if detail else "")
    return None


def check_youtube(jobs: Any, videos_status: VideosStatus, now: datetime | None = None) -> dict[str, int]:
    """Looks up every uploaded video and sets or clears youtube_removed. Returns counts: checked, removed (newly), restored."""
    now = now or datetime.now(timezone.utc)
    by_video: dict[str, str] = {}
    for job in jobs.listing(5000):
        vid = (job.get("state") or {}).get("video_id")
        if vid:
            by_video[vid] = job["bot_id"]
    ids = list(by_video)
    counts = {"checked": 0, "removed": 0, "restored": 0}
    for i in range(0, len(ids), BATCH):
        batch = ids[i:i + BATCH]
        statuses = videos_status(batch)
        for vid in batch:
            counts["checked"] += 1
            bot_id = by_video[vid]
            st = jobs.state(bot_id)
            if st.get("video_id") != vid:
                continue  # re-uploaded while this pass ran; the new video is checked next time
            reason = removal_reason(statuses.get(vid))
            flagged = st.get("youtube_removed")
            if reason and not flagged:
                log.warning("bot %s: YouTube video %s removed: %s", bot_id, vid, reason)
                jobs.save_state(bot_id, touch=False, youtube_removed={"at": now.isoformat(), "reason": reason, "video_id": vid})
                # "done" would stop the button from queuing a new upload; an empty status offers it again.
                jobs.set_action(bot_id, "youtube", touch=False, status="", error=None, at=now.isoformat())
                counts["removed"] += 1
            elif not reason and flagged:
                log.info("bot %s: YouTube video %s is back", bot_id, vid)
                jobs.save_state(bot_id, touch=False, youtube_removed=None)
                counts["restored"] += 1
    return counts

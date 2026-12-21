"""Deleting recordings (founders only). Delete hides a recording at once (JobStore.soft_delete); for RETENTION it sits in Recently deleted, where a founder can restore it. After that, or straight away with Delete now, purge removes what the site holds for it and leaves a tombstone row.

What purge removes: the video (Attendee's MP4, or the uploaded file under uploaded/), the thumbnail and the filmstrip sprite in Blob storage; local copies in the work directory; Attendee's own data for the bot (delete_data: its recording, transcript and debug files); folder memberships, colour picks and Access grants; and every field of the job row except bot id, title, meeting (event id), who deleted it and when it was purged.

If Attendee refuses to delete a bot's data, the rest still goes and the tombstone says so (attendee_data_left).

What it keeps on purpose: copies outside the site (a YouTube video, a Google Drive file, a Google Doc), which people may have shared or edited; and the tombstone, so a late webhook, a retry or calendar sync never makes the recording again.
"""
from __future__ import annotations

import glob
import logging
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from .attendee import is_upload_id

log = logging.getLogger(__name__)

RETENTION = timedelta(days=30)
PURGE_EVERY_S = 24 * 3600
FIRST_PURGE_AFTER_S = 600


def purge_on(deleted_at: str | None) -> datetime | None:
    """When a recording deleted at deleted_at is removed for good."""
    try:
        return datetime.fromisoformat((deleted_at or "").replace("Z", "+00:00")) + RETENTION
    except ValueError:
        return None


def copies(state: dict[str, Any]) -> list[str]:
    """Copies of this recording outside the site that a purge leaves alone, in words for the delete dialog."""
    out = []
    if state.get("video_id") and not state.get("youtube_removed"):
        out.append("YouTube video")
    if (state.get("drive_file") or {}).get("id"):
        out.append("Google Drive copy")
    if (state.get("doc") or {}).get("id") or (state.get("doc") or {}).get("link"):
        out.append("Google Doc")
    return out


def blob_names(bot_id: str, state: dict[str, Any]) -> list[str]:
    """Every blob the site keeps for one recording: the video and its images, by the names in state and by the thumbnailer's naming rule (thumbs/<id>.jpg, thumbs/<id>-strip.jpg) in case state lost track."""
    names = [state.get("blob_name"), state.get("thumb"), (state.get("strip") or {}).get("blob"), f"thumbs/{bot_id}.jpg", f"thumbs/{bot_id}-strip.jpg"]
    out: list[str] = []
    for n in names:
        if n and n not in out:
            out.append(n)
    return out


def local_files(work_dir: str, bot_id: str) -> list[str]:
    """Local copies in the work directory: the video downloaded for YouTube or Drive (and its .part), thumbnail scratch files, and an upload's audio chunks."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "", bot_id)
    if not safe:
        return []
    found = glob.glob(os.path.join(glob.escape(work_dir), safe + ".*")) + glob.glob(os.path.join(glob.escape(work_dir), "thumbs", safe + ".*")) + glob.glob(os.path.join(glob.escape(work_dir), "thumbs", safe + "-strip.*")) + glob.glob(os.path.join(glob.escape(work_dir), "uploads", safe + "-*"))
    return sorted(set(found))


def _remove(path: str) -> None:
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        os.remove(path)


class Purger:
    """Runs purges. jobs is a JobStore, folders a FolderStore, blobs a RecordingBlobs, attendee an AttendeeClient."""

    def __init__(self, *, jobs: Any, folders: Callable[[], Any], blobs: Any, attendee: Any, work_dir: str, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), sleep: Callable[[float], None] = time.sleep):
        self.jobs = jobs
        self.folders = folders
        self.blobs = blobs
        self.attendee = attendee
        self.work_dir = work_dir
        self.clock = clock
        self.sleep = sleep

    def purge(self, bot_id: str) -> bool:
        """Removes one deleted recording for good, in this order: mark it purging (restore is refused from here on, since files are about to go), ask Attendee to delete the bot's data, delete our blobs, clear local files, folders and grants, then leave the tombstone. Attendee refusing (a bot that has not ended, say) does not stop the purge: it is logged and noted on the tombstone as attendee_data_left for a manual clean-up. Attendee unreachable, or storage failing, raises; the row stays purging and the next daily pass finishes it. False when the recording is not deleted or is already purged."""
        job = self.jobs.get(bot_id)
        if not job or not job.get("deleted_at") or job.get("purged_at"):
            return False
        st = job.get("state") or {}
        names = blob_names(bot_id, st)
        if (self.blobs is None or not self.blobs.configured) and st.get("blob_name"):
            raise RuntimeError("storage is not configured, so the video cannot be deleted")
        if not self.jobs.mark_purging(bot_id):
            return False
        left = "" if is_upload_id(bot_id) else self._delete_attendee_data(bot_id)
        if self.blobs is not None and self.blobs.configured:
            self.blobs.delete_blobs(names)
        for path in local_files(self.work_dir, bot_id):
            try:
                _remove(path)
            except OSError as e:
                log.warning("purge %s: could not remove %s: %s", bot_id, path, e)
        try:
            self.folders().forget(bot_id)
        except Exception as e:  # noqa: BLE001
            log.warning("purge %s: could not clear its folders: %s", bot_id, e)
        self.jobs.drop_viewers(bot_id)
        self.jobs.tombstone(bot_id, **({"attendee_data_left": left} if left else {}))
        log.info("purged recording %s (%s), deleted by %s on %s: removed %s%s", bot_id, (st.get("meta") or {}).get("title", ""), job.get("deleted_by") or "?", job.get("deleted_at"), ", ".join(names), f"; Attendee kept its data ({left})" if left else "")
        return True

    def _delete_attendee_data(self, bot_id: str) -> str:
        """'' when Attendee no longer holds the bot's data: deleted now, no such bot (404), or a 400/409 for a bot already data_deleted. Otherwise Attendee's refusal, for the tombstone. A network failure raises, so the purge is tried again."""
        try:
            self.attendee.delete_data(bot_id)
            return ""
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            if code == 404:
                return ""
            if code in (400, 409) and self._already_deleted(bot_id, e.response.text):
                return ""
            reason = f"HTTP {code}: {e.response.text[:300]}"
            log.warning("purge %s: Attendee would not delete the bot's data (%s); the site's files are removed anyway, clean the bot up in Attendee by hand", bot_id, reason)
            return reason

    def _already_deleted(self, bot_id: str, body: str) -> bool:
        if "data_deleted" in (body or ""):
            return True
        try:
            return (self.attendee.get_bot(bot_id) or {}).get("state") == "data_deleted"
        except Exception:  # noqa: BLE001
            return False

    def purge_due(self) -> int:
        """Purges every recording deleted more than RETENTION ago; one failure does not stop the rest. Returns how many were purged."""
        done = 0
        for bot_id in self.jobs.purge_due((self.clock() - RETENTION).isoformat()):
            try:
                done += self.purge(bot_id)
            except Exception:  # noqa: BLE001
                log.exception("purge of %s failed; it is tried again tomorrow", bot_id)
        return done

    def loop(self) -> None:
        self.sleep(FIRST_PURGE_AFTER_S)
        while True:
            try:
                n = self.purge_due()
                if n:
                    log.info("purge: %d recording(s) removed for good", n)
            except Exception:  # noqa: BLE001
                log.exception("purge pass failed")
            self.sleep(PURGE_EVERY_S)

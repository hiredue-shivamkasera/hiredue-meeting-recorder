"""Short-lived read links to recording MP4s in the Azure Blob container Attendee writes to. The glue signs its own links with the account key so the website can play and download a recording without the file passing through the glue. It writes its own thumbnails under thumbs/, and since v7 signs write-only links for one blob under uploads/ so a browser can upload a video straight to storage. It deletes abandoned uploads under uploads/, and since v8 the files of a recording a founder deleted more than 30 days ago (delete_blobs, called only by deletion.purge), plus the daily check's saved screenshots under canary/."""
from __future__ import annotations

import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, unquote, urlparse

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobClient, BlobSasPermissions, ContainerClient, ContentSettings, generate_blob_sas

# The video player keeps fetching byte ranges with the same URL for as long as the page is open, so the link has to outlive a long call watched with pauses.
PLAYBACK_TTL = timedelta(hours=4)
# Long enough for a slow download to start; the transfer itself keeps going after the link expires.
DOWNLOAD_TTL = timedelta(minutes=15)
# A browser upload's write link: 8 GB at 1 MB/s takes a little over two hours, and the link must last until Put Block List, the last request.
UPLOAD_TTL = timedelta(hours=3)
UPLOAD_PREFIX = "uploads/"
# Where a finished upload is copied by /complete. The browser's write link names one blob under uploads/ and stays valid for UPLOAD_TTL; once the file is copied here and the original deleted, that link can no longer change what the site plays and processes.
FINAL_PREFIX = "uploaded/"
COPY_TIMEOUT_S = 120  # a copy inside one storage account is a metadata operation for block blobs and usually finishes in seconds, even for 8 GB


def blob_name_from_url(url: str | None, container: str) -> str | None:
    """Attendee's GET /bots/{id}/recording URL is a signed link into our container; the path after the container is the blob name. None when the URL is missing or points somewhere else."""
    if not url:
        return None
    path = unquote(urlparse(url).path).lstrip("/")
    prefix = container + "/"
    if not path.startswith(prefix) or len(path) == len(prefix):
        return None
    return path[len(prefix):]


def download_filename(date: str, title: str, ext: str = ".mp4") -> str:
    """'<date> <title>.mp4' with the characters Windows and browsers refuse in a filename removed. ext is the file's own extension for an upload (.mov, .webm, .m4a)."""
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title or "")
    clean = re.sub(r"\s+", " ", clean).strip() or "Meeting"
    return f"{date} {clean}{ext}"


def content_disposition(filename: str) -> str:
    """RFC 6266 attachment header: an ASCII filename= for browsers that ignore filename*, and the real name as UTF-8 in filename*."""
    ascii_name = unicodedata.normalize("NFKD", filename).replace("\u2013", "-").replace("\u2014", "-").encode("ascii", "ignore").decode("ascii")
    ascii_name = re.sub(r"\s+", " ", ascii_name.replace('"', "").replace("\\", "")).strip() or "recording.mp4"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


def call_seconds(events: list[dict[str, Any]]) -> int | None:
    """Recording length from Attendee's bot events: recording permission (or joining) to leaving. Attendee exposes no duration field. None when either end is missing."""
    times: dict[str, datetime] = {}
    for ev in events or []:
        try:
            times.setdefault(ev.get("type", ""), datetime.fromisoformat((ev.get("created_at") or "").replace("Z", "+00:00")))
        except ValueError:
            continue
    start = times.get("recording_permission_granted") or times.get("joined_meeting")
    end = times.get("left_meeting")
    if start is None or end is None or end < start:
        return None
    return int((end - start).total_seconds())


class RecordingBlobs:
    def __init__(self, account_name: str, account_key: str, container: str):
        self.account_name = account_name
        self.account_key = account_key
        self.container = container

    @property
    def configured(self) -> bool:
        return bool(self.account_name and self.account_key)

    def playback_url(self, blob_name: str, now: datetime | None = None, content_type: str = "video/mp4") -> str:
        return self._signed(blob_name, PLAYBACK_TTL, now, content_type=content_type)

    def download_url(self, blob_name: str, filename: str, now: datetime | None = None, content_type: str = "video/mp4") -> str:
        return self._signed(blob_name, DOWNLOAD_TTL, now, content_disposition=content_disposition(filename), content_type=content_type)

    @property
    def host(self) -> str:
        """https://<account>.blob.core.windows.net, for the page's connect-src; '' when storage is not configured."""
        return f"https://{self.account_name}.blob.core.windows.net" if self.account_name else ""

    def upload_url(self, blob_name: str, now: datetime | None = None, ttl: timedelta = UPLOAD_TTL) -> str:
        """A link that may create and write this one blob under uploads/ and nothing else: no read, no list, no delete, no other name (sr=b). The browser adds comp=block and comp=blocklist to it for Put Block and Put Block List."""
        if not blob_name.startswith(UPLOAD_PREFIX):
            raise ValueError(f"upload links are only for blobs under {UPLOAD_PREFIX}")
        if not self.configured:
            raise RuntimeError("AZURE_STORAGE_ACCOUNT_NAME and AZURE_STORAGE_ACCOUNT_KEY are not set")
        now = now or datetime.now(timezone.utc)
        sas = generate_blob_sas(account_name=self.account_name, container_name=self.container, blob_name=blob_name, account_key=self.account_key, permission=BlobSasPermissions(create=True, write=True), start=now - timedelta(minutes=5), expiry=now + ttl, protocol="https")
        return f"{self.host}/{self.container}/{quote(blob_name)}?{sas}"

    def delete_upload(self, blob_name: str) -> bool:
        """Deletes an abandoned upload under uploads/; True when there was a blob. Refuses any other name, so a bug here can never remove a recording."""
        if not blob_name.startswith(UPLOAD_PREFIX):
            raise ValueError(f"only blobs under {UPLOAD_PREFIX} may be deleted")
        try:
            self._client(blob_name).delete_blob()
            return True
        except ResourceNotFoundError:
            return False

    def finalize_upload(self, src: str, dst: str, expect_size: int, timeout_s: float = COPY_TIMEOUT_S, sleep=time.sleep) -> int:
        """Copies a finished upload from uploads/ to dst under uploaded/ inside the account, waits for the copy, checks its size and deletes the original. Returns the copy's size. Raises RuntimeError (after aborting the copy and removing a partial one) when it fails or takes longer than timeout_s; the original is then left for the caller to retry or the sweep to clear."""
        if not src.startswith(UPLOAD_PREFIX) or not dst.startswith(FINAL_PREFIX):
            raise ValueError(f"uploads are copied from {UPLOAD_PREFIX} to {FINAL_PREFIX} only")
        source = self._signed(src, timedelta(minutes=30), None, content_type=None)
        target = self._client(dst)
        copy = target.start_copy_from_url(source)
        waited = 0.0
        status = copy.get("copy_status")
        while status == "pending":
            if waited >= timeout_s:
                try:
                    target.abort_copy(copy["copy_id"])
                finally:
                    self._delete(dst)
                raise RuntimeError(f"copying the upload took longer than {int(timeout_s)}s")
            sleep(1.0)
            waited += 1.0
            status = target.get_blob_properties().copy.status
        if status != "success":
            self._delete(dst)
            raise RuntimeError(f"copying the upload ended with status {status}")
        size = int(target.get_blob_properties().size)
        if size != expect_size:
            self._delete(dst)
            raise RuntimeError(f"the copy has {size} bytes, expected {expect_size}")
        self.delete_upload(src)
        return size

    def _delete(self, name: str) -> None:
        try:
            self._client(name).delete_blob()
        except ResourceNotFoundError:
            pass

    def usage(self) -> dict[str, int]:
        """Bytes and blob counts in the container, from one listing: recordings (Attendee's MP4s and finished uploads under uploaded/), thumbnails, and uploads still arriving under uploads/, counted apart. Slow on a big container, so callers cache it (usage.py)."""
        out = {"bytes": 0, "blobs": 0, "recordings": 0, "recording_bytes": 0, "thumb_bytes": 0, "in_progress": 0, "in_progress_bytes": 0}
        cc = ContainerClient(account_url=self.host, container_name=self.container, credential={"account_name": self.account_name, "account_key": self.account_key})
        for b in cc.list_blobs():
            size = int(b.size or 0)
            out["bytes"] += size
            out["blobs"] += 1
            if b.name.startswith("thumbs/"):
                out["thumb_bytes"] += size
            elif b.name.startswith(UPLOAD_PREFIX):
                out["in_progress"] += 1
                out["in_progress_bytes"] += size
            else:
                out["recordings"] += 1
                out["recording_bytes"] += size
        return out

    def delete_blobs(self, names: list[str]) -> list[str]:
        """Deletes these blobs; a name already gone is not an error. Returns the names that existed. Refuses empty names and anything that looks like a path trick, so a bad state field cannot widen what is removed. Other storage errors raise, so a purge that could not finish is tried again."""
        gone = []
        for name in names:
            if not name or name.endswith("/") or ".." in name.split("/") or name.startswith("/"):
                raise ValueError(f"refusing to delete blob {name!r}")
            try:
                self._client(name).delete_blob(delete_snapshots="include")
                gone.append(name)
            except ResourceNotFoundError:
                pass
        return gone

    def list_recent(self, prefix: str, since: datetime) -> list[dict[str, Any]]:
        """Blobs whose name starts with prefix, created at or after since: [{name, created}]. For Attendee's debug screenshots (canary.py)."""
        cc = ContainerClient(account_url=self.host, container_name=self.container, credential={"account_name": self.account_name, "account_key": self.account_key})
        out = []
        for b in cc.list_blobs(name_starts_with=prefix):
            created = b.creation_time or b.last_modified
            if created and created >= since:
                out.append({"name": b.name, "created": created})
        return out

    def put_bytes(self, blob_name: str, data: bytes, content_type: str) -> None:
        """Writes a small blob from memory (the daily check's copy of a debug screenshot)."""
        self._client(blob_name).upload_blob(data, overwrite=True, content_settings=ContentSettings(content_type=content_type, cache_control="private, max-age=86400"))

    def image_url(self, blob_name: str, now: datetime | None = None) -> str:
        """A 15-minute read link served as a PNG, for the daily check's screenshot."""
        return self._signed(blob_name, DOWNLOAD_TTL, now, content_type="image/png")

    def _client(self, blob_name: str) -> BlobClient:
        return BlobClient(account_url=self.host, container_name=self.container, blob_name=blob_name, credential={"account_name": self.account_name, "account_key": self.account_key})

    def size(self, blob_name: str) -> int | None:
        """Bytes in the blob, or None when there is no such blob. Other storage errors raise."""
        try:
            return int(self._client(blob_name).get_blob_properties().size)
        except ResourceNotFoundError:
            return None

    def read(self, blob_name: str) -> bytes | None:
        """The whole blob, for the small images the glue serves itself (thumbnails and sprite sheets); None when there is no such blob."""
        try:
            return self._client(blob_name).download_blob().readall()
        except ResourceNotFoundError:
            return None

    def upload(self, blob_name: str, path: str, content_type: str) -> None:
        """Writes a local file to the container, replacing any blob of that name. Used for thumbnails only."""
        with open(path, "rb") as f:
            self._client(blob_name).upload_blob(f, overwrite=True, content_settings=ContentSettings(content_type=content_type, cache_control="private, max-age=86400"))

    def _signed(self, blob_name: str, ttl: timedelta, now: datetime | None, content_disposition: str | None = None, content_type: str | None = "video/mp4") -> str:
        if not self.configured:
            raise RuntimeError("AZURE_STORAGE_ACCOUNT_NAME and AZURE_STORAGE_ACCOUNT_KEY are not set")
        now = now or datetime.now(timezone.utc)
        sas = generate_blob_sas(
            account_name=self.account_name,
            container_name=self.container,
            blob_name=blob_name,
            account_key=self.account_key,
            permission=BlobSasPermissions(read=True),
            # Five minutes back so a VM clock slightly ahead of Azure's does not produce a link that is not valid yet.
            start=now - timedelta(minutes=5),
            expiry=now + ttl,
            content_type=content_type,
            content_disposition=content_disposition,
        )
        return f"https://{self.account_name}.blob.core.windows.net/{self.container}/{quote(blob_name)}?{sas}"

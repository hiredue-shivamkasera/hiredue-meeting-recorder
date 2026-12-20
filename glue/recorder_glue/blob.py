"""Short-lived read links to recording MP4s in the Azure Blob container Attendee writes to. The glue signs its own links with the account key so the website can play and download a recording without the file passing through the glue. The only blobs it writes are its own thumbnails under thumbs/; it never writes or deletes a recording."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, unquote, urlparse

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobClient, BlobSasPermissions, ContentSettings, generate_blob_sas

# The video player keeps fetching byte ranges with the same URL for as long as the page is open, so the link has to outlive a long call watched with pauses.
PLAYBACK_TTL = timedelta(hours=4)
# Long enough for a slow download to start; the transfer itself keeps going after the link expires.
DOWNLOAD_TTL = timedelta(minutes=15)


def blob_name_from_url(url: str | None, container: str) -> str | None:
    """Attendee's GET /bots/{id}/recording URL is a signed link into our container; the path after the container is the blob name. None when the URL is missing or points somewhere else."""
    if not url:
        return None
    path = unquote(urlparse(url).path).lstrip("/")
    prefix = container + "/"
    if not path.startswith(prefix) or len(path) == len(prefix):
        return None
    return path[len(prefix):]


def download_filename(date: str, title: str) -> str:
    """'<date> <title>.mp4' with the characters Windows and browsers refuse in a filename removed."""
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title or "")
    clean = re.sub(r"\s+", " ", clean).strip() or "Meeting"
    return f"{date} {clean}.mp4"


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

    def playback_url(self, blob_name: str, now: datetime | None = None) -> str:
        return self._signed(blob_name, PLAYBACK_TTL, now)

    def download_url(self, blob_name: str, filename: str, now: datetime | None = None) -> str:
        return self._signed(blob_name, DOWNLOAD_TTL, now, content_disposition=content_disposition(filename))

    def _client(self, blob_name: str) -> BlobClient:
        return BlobClient(account_url=f"https://{self.account_name}.blob.core.windows.net", container_name=self.container, blob_name=blob_name, credential={"account_name": self.account_name, "account_key": self.account_key})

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

    def _signed(self, blob_name: str, ttl: timedelta, now: datetime | None, content_disposition: str | None = None, content_type: str = "video/mp4") -> str:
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

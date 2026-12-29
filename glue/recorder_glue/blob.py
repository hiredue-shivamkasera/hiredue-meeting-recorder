"""The recordings bucket in S3: short-lived read links so the website can play and download a recording without the file passing through the glue, and part links so a browser can upload a video straight to storage. Credentials come from the EC2 instance role. It writes the glue's own thumbnails under thumbs/. It deletes unfinished uploads, the files of a recording a founder deleted more than 30 days ago (delete_blobs, called only by deletion.purge), and the daily check's saved screenshots under canary/."""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote, unquote, urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

# The video player keeps fetching byte ranges with the same URL for as long as the page is open, so the link has to outlive a long call watched with pauses. It also dies with the role credentials that signed it, up to about six hours; the player asks for a new link when that happens (app.js).
PLAYBACK_TTL = timedelta(hours=4)
# Long enough for a slow download to start; the transfer itself keeps going after the link expires.
DOWNLOAD_TTL = timedelta(minutes=15)
# One 8 MB part. The browser asks for links a few at a time while it uploads, so no link has to last the whole upload.
PART_TTL = timedelta(hours=1)
# Where an uploaded file lives. Its parts are invisible until finalize_upload joins them, and joining ends the upload id every part link carries, so those links can no longer change the file.
FINAL_PREFIX = "uploaded/"
MAX_PARTS = 10_000  # S3's limit for one upload
# The SDK keeps role credentials until 15 minutes before they expire, and a link signed with them dies when they do. A new client asks the instance for its newest credentials, so links start with hours left rather than minutes.
CLIENT_MAX_AGE_S = 15 * 60

IMAGE_CACHE = "private, max-age=86400"

_clients: dict[str, tuple[float, Any]] = {}
_clients_lock = threading.Lock()


def _new_client(region: str) -> Any:
    # The regional endpoint, because links to the global one redirect and the page's CSP allows one host. Checksums only when required: signed into a part link, the SDK's default one would be for an empty body.
    return boto3.Session(region_name=region).client("s3", endpoint_url=f"https://s3.{region}.amazonaws.com", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}, request_checksum_calculation="when_required", response_checksum_validation="when_required"))


def _client(region: str) -> Any:
    with _clients_lock:
        made, client = _clients.get(region, (0.0, None))
        if client is None or time.monotonic() - made > CLIENT_MAX_AGE_S:
            client = _new_client(region)
            _clients[region] = (time.monotonic(), client)
        return client


def _missing(e: ClientError) -> bool:
    return e.response["Error"]["Code"] in ("404", "NoSuchKey")


def _no_such_upload(e: ClientError) -> bool:
    return e.response["Error"]["Code"] == "NoSuchUpload"


class UploadIncomplete(Exception):
    """The parts in storage do not add up to the file the browser promised; arrived is how many bytes are there."""

    def __init__(self, arrived: int, expected: int):
        super().__init__(f"{arrived:,} of {expected:,} bytes")
        self.arrived = arrived


def blob_name_from_url(url: str | None, bucket: str) -> str | None:
    """The object's key in our bucket from the signed link Attendee's GET /bots/{id}/recording returns. None when the URL is missing or points somewhere else."""
    if not url:
        return None
    p = urlparse(url)
    key = unquote(p.path).lstrip("/")
    host = p.hostname or ""
    if re.fullmatch(r"s3(\.[a-z0-9-]+)?\.amazonaws\.com", host):
        name, _, key = key.partition("/")
        return key or None if name == bucket else None
    if re.fullmatch(re.escape(bucket) + r"\.s3(\.[a-z0-9-]+)?\.amazonaws\.com", host):
        return key or None
    return None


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
    def __init__(self, bucket: str, region: str, client: Any = None):
        self.bucket = bucket
        self.region = region
        self._fixed = client

    @property
    def s3(self) -> Any:
        return self._fixed or _client(self.region)

    @property
    def configured(self) -> bool:
        return bool(self.bucket)

    @property
    def host(self) -> str:
        """The bucket's own origin, for the page's Content-Security-Policy; '' when storage is not configured."""
        return f"https://{self.bucket}.s3.{self.region}.amazonaws.com" if self.bucket else ""

    def playback_url(self, blob_name: str, content_type: str = "video/mp4") -> str:
        return self._signed(blob_name, PLAYBACK_TTL, content_type)

    def download_url(self, blob_name: str, filename: str, content_type: str = "video/mp4") -> str:
        return self._signed(blob_name, DOWNLOAD_TTL, content_type, ResponseContentDisposition=content_disposition(filename))

    def image_url(self, blob_name: str) -> str:
        """A 15-minute read link served as a PNG, for the daily check's screenshot."""
        return self._signed(blob_name, DOWNLOAD_TTL, "image/png")

    def _signed(self, blob_name: str, ttl: timedelta, content_type: str, **params: str) -> str:
        self._require_bucket()
        return self.s3.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": blob_name, "ResponseContentType": content_type, **params}, ExpiresIn=int(ttl.total_seconds()))

    def _require_bucket(self) -> None:
        if not self.configured:
            raise RuntimeError("RECORDING_BUCKET is not set")

    def begin_upload(self, blob_name: str, content_type: str) -> str:
        """Opens an upload the browser sends in parts and returns its id. Nothing exists under blob_name until finalize_upload."""
        _upload_name(blob_name)
        self._require_bucket()
        return self.s3.create_multipart_upload(Bucket=self.bucket, Key=blob_name, ContentType=content_type)["UploadId"]

    def part_url(self, blob_name: str, upload_id: str, part: int) -> str:
        """A link that may write this one part of this one upload and nothing else: no read, no list, no delete, no other name."""
        _upload_name(blob_name)
        if not upload_id or not 1 <= part <= MAX_PARTS:
            raise ValueError(f"part {part} of upload {upload_id!r} cannot be signed")
        self._require_bucket()
        return self.s3.generate_presigned_url("upload_part", Params={"Bucket": self.bucket, "Key": blob_name, "UploadId": upload_id, "PartNumber": part}, ExpiresIn=int(PART_TTL.total_seconds()))

    def finalize_upload(self, blob_name: str, upload_id: str, expect_size: int) -> int:
        """Joins the parts into the file and returns its size. S3 joins them in place, so there is no copy and its 5 GB limit on one does not apply. Raises UploadIncomplete, leaving the upload open, when the parts are not expect_size bytes. Asking again after a lost answer finds the finished file."""
        _upload_name(blob_name)
        try:
            parts = [p for page in self.s3.get_paginator("list_parts").paginate(Bucket=self.bucket, Key=blob_name, UploadId=upload_id) for p in page.get("Parts", [])]
            arrived = sum(p["Size"] for p in parts)
            if arrived != expect_size:
                raise UploadIncomplete(arrived, expect_size)
            self.s3.complete_multipart_upload(Bucket=self.bucket, Key=blob_name, UploadId=upload_id, MultipartUpload={"Parts": [{"PartNumber": p["PartNumber"], "ETag": p["ETag"]} for p in parts]})
        except ClientError as e:
            if not _no_such_upload(e):
                raise
        size = self.size(blob_name)
        if size != expect_size:
            raise UploadIncomplete(size or 0, expect_size)
        return size

    def delete_upload(self, blob_name: str, upload_id: str) -> None:
        """Drops an upload that never became a recording: its parts, or the joined file. Refuses any name outside uploaded/, so a bug here can never remove a bot's recording."""
        _upload_name(blob_name)
        try:
            self.s3.abort_multipart_upload(Bucket=self.bucket, Key=blob_name, UploadId=upload_id)
        except ClientError as e:
            if not _no_such_upload(e):
                raise
        self.s3.delete_object(Bucket=self.bucket, Key=blob_name)

    def usage(self) -> dict[str, int]:
        """Bytes and file counts in the bucket: recordings (Attendee's MP4s and finished uploads), thumbnails, and uploads still arriving, counted apart. Slow on a big bucket, so callers cache it (usage.py)."""
        out = {"bytes": 0, "blobs": 0, "recordings": 0, "recording_bytes": 0, "thumb_bytes": 0, "in_progress": 0, "in_progress_bytes": 0}
        for b in self._objects(""):
            out["bytes"] += b["Size"]
            out["blobs"] += 1
            if b["Key"].startswith("thumbs/"):
                out["thumb_bytes"] += b["Size"]
            else:
                out["recordings"] += 1
                out["recording_bytes"] += b["Size"]
        for page in self.s3.get_paginator("list_multipart_uploads").paginate(Bucket=self.bucket, Prefix=FINAL_PREFIX):
            for u in page.get("Uploads", []):
                try:
                    arrived = sum(p["Size"] for parts in self.s3.get_paginator("list_parts").paginate(Bucket=self.bucket, Key=u["Key"], UploadId=u["UploadId"]) for p in parts.get("Parts", []))
                except ClientError as e:
                    if _no_such_upload(e):
                        continue  # finished or cancelled since the listing
                    raise
                out["in_progress"] += 1
                out["in_progress_bytes"] += arrived
                out["bytes"] += arrived
        return out

    def _objects(self, prefix: str):
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            yield from page.get("Contents", [])

    def delete_blobs(self, names: list[str]) -> list[str]:
        """Deletes these files; a name already gone is not an error. Returns the names that existed. Refuses empty names and anything that looks like a path trick, so a bad state field cannot widen what is removed. Other storage errors raise, so a purge that could not finish is tried again."""
        gone = []
        for name in names:
            if not name or name.endswith("/") or ".." in name.split("/") or name.startswith("/"):
                raise ValueError(f"refusing to delete blob {name!r}")
            if self.size(name) is not None:
                self.s3.delete_object(Bucket=self.bucket, Key=name)
                gone.append(name)
        return gone

    def list_recent(self, prefix: str, since: datetime) -> list[dict[str, Any]]:
        """Files whose name starts with prefix, written at or after since: [{name, created}]. For Attendee's debug screenshots (canary.py)."""
        return [{"name": b["Key"], "created": b["LastModified"]} for b in self._objects(prefix) if b["LastModified"] >= since]

    def size(self, blob_name: str) -> int | None:
        """Bytes in the file, or None when there is no such file. Other storage errors raise, including the 403 S3 gives for a missing file when the role lacks s3:ListBucket."""
        try:
            return int(self.s3.head_object(Bucket=self.bucket, Key=blob_name)["ContentLength"])
        except ClientError as e:
            if _missing(e):
                return None
            raise

    def read(self, blob_name: str) -> bytes | None:
        """The whole file, for the small images the glue serves itself (thumbnails and sprite sheets); None when there is no such file."""
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=blob_name)["Body"].read()
        except ClientError as e:
            if _missing(e):
                return None
            raise

    def put_bytes(self, blob_name: str, data: bytes, content_type: str) -> None:
        """Writes a small file from memory (the daily check's copy of a debug screenshot)."""
        self.s3.put_object(Bucket=self.bucket, Key=blob_name, Body=data, ContentType=content_type, CacheControl=IMAGE_CACHE)

    def upload(self, blob_name: str, path: str, content_type: str) -> None:
        """Writes a local file to the bucket, replacing any of that name. Used for thumbnails only."""
        self.s3.upload_file(path, self.bucket, blob_name, ExtraArgs={"ContentType": content_type, "CacheControl": IMAGE_CACHE})


def _upload_name(blob_name: str) -> None:
    if not blob_name.startswith(FINAL_PREFIX):
        raise ValueError(f"browser uploads live under {FINAL_PREFIX} only, not {blob_name!r}")

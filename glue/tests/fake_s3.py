"""An in-memory stand-in for the S3 client calls blob.py makes, with the S3 rules that matter here: an upload id dies once it is completed or aborted, and a missing object answers 404."""
import io
from datetime import datetime, timezone

from botocore.exceptions import ClientError

BUCKET = "prd-hiredue-meeting-recordings"
HOST = f"https://{BUCKET}.s3.ap-south-1.amazonaws.com"


def error(code, op="Op"):
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class FakeS3:
    def __init__(self):
        self.objects = {}  # key -> bytes
        self.meta = {}  # key -> what it was stored with
        self.created = {}
        self.uploads = {}  # upload id -> (key, {part: size})
        self.sizes = {}  # key -> size, for objects too big to hold in a test

    def put(self, key, data=b"x", created=None):
        self.objects[key] = data
        self.created[key] = created or datetime.now(timezone.utc)

    def _size(self, key):
        return self.sizes.get(key, len(self.objects[key]))

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise error("404", "HeadObject")
        return {"ContentLength": self._size(Key)}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise error("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, **meta):
        self.put(Key, Body)
        self.meta[Key] = meta

    def upload_file(self, Filename, Bucket, Key, ExtraArgs):
        with open(Filename, "rb") as f:
            self.put(Key, f.read())
        self.meta[Key] = ExtraArgs

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def create_multipart_upload(self, Bucket, Key, **meta):
        uid = f"mpu{len(self.uploads) + 1}"
        self.uploads[uid] = (Key, {})
        self.meta[Key] = meta
        return {"UploadId": uid}

    def upload_part(self, uid, part, size):
        """What the browser's PUT to a part link does."""
        if uid not in self.uploads:
            raise error("NoSuchUpload", "UploadPart")
        self.uploads[uid][1][part] = size

    def _upload(self, uid, op):
        if uid not in self.uploads:
            raise error("NoSuchUpload", op)
        return self.uploads[uid]

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self._upload(UploadId, "AbortMultipartUpload")
        del self.uploads[UploadId]

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload):
        key, parts = self._upload(UploadId, "CompleteMultipartUpload")
        assert key == Key and [p["PartNumber"] for p in MultipartUpload["Parts"]] == sorted(parts)
        self.put(Key, b"")
        self.sizes[Key] = sum(parts.values())
        del self.uploads[UploadId]

    def get_paginator(self, name):
        s3 = self

        class Pages:
            def paginate(self, Bucket, Prefix="", Key="", UploadId=""):
                if name == "list_parts":
                    parts = sorted(s3._upload(UploadId, "ListParts")[1].items())
                    pages = [parts[i:i + 1000] for i in range(0, len(parts), 1000)] or [[]]
                    return [{"Parts": [{"PartNumber": n, "Size": z, "ETag": f'"e{n}"'} for n, z in page]} if page else {} for page in pages]
                if name == "list_multipart_uploads":
                    return [{"Uploads": [{"Key": k, "UploadId": u} for u, (k, _) in s3.uploads.items() if k.startswith(Prefix)]}]
                return [{"Contents": [{"Key": k, "Size": s3._size(k), "LastModified": s3.created[k]} for k in sorted(s3.objects) if k.startswith(Prefix)]}]

        return Pages()

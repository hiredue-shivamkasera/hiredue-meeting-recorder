"""YouTube, Drive and Gmail as recorder@hiredue.com, all from one refresh token minted by scripts/google_oauth_bootstrap.py."""
from __future__ import annotations

import base64
import logging
from email.mime.text import MIMEText
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaInMemoryUpload

log = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]


class GoogleClients:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        self._creds = Credentials(None, refresh_token=refresh_token, token_uri="https://oauth2.googleapis.com/token", client_id=client_id, client_secret=client_secret, scopes=SCOPES)
        self._creds.refresh(Request())

    def _svc(self, name: str, version: str):
        return build(name, version, credentials=self._creds, cache_discovery=False)

    # YouTube
    def upload_video(self, path: str, title: str, description: str) -> str:
        body = {"snippet": {"title": title[:100], "description": description[:5000], "categoryId": "22"}, "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}}
        media = MediaFileUpload(path, mimetype="video/mp4", chunksize=16 * 1024 * 1024, resumable=True)
        request = self._svc("youtube", "v3").videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                log.info("youtube upload %d%%", int(status.progress() * 100))
        return response["id"]

    def add_to_playlist(self, playlist_id: str, video_id: str) -> None:
        if not playlist_id:
            return
        self._svc("youtube", "v3").playlistItems().insert(part="snippet", body={"snippet": {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()

    def ensure_playlist(self, title: str) -> str:
        yt = self._svc("youtube", "v3")
        page = yt.playlists().list(part="snippet", mine=True, maxResults=50).execute()
        for item in page.get("items", []):
            if item["snippet"]["title"] == title:
                return item["id"]
        created = yt.playlists().insert(part="snippet,status", body={"snippet": {"title": title}, "status": {"privacyStatus": "private"}}).execute()
        return created["id"]

    # Drive and Docs
    def ensure_folder(self, name: str, parent_id: str | None) -> str:
        drive = self._svc("drive", "v3")
        q = f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        if parent_id:
            q += f" and '{parent_id}' in parents"
        found = drive.files().list(q=q, fields="files(id)", supportsAllDrives=True, includeItemsFromAllDrives=True).execute().get("files", [])
        if found:
            return found[0]["id"]
        meta: dict[str, Any] = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
        if parent_id:
            meta["parents"] = [parent_id]
        return drive.files().create(body=meta, fields="id", supportsAllDrives=True).execute()["id"]

    def create_doc_from_html(self, title: str, html: str, folder_id: str) -> dict[str, str]:
        """Drive converts HTML into a real Google Doc, headings included. Simpler than the Docs API batchUpdate dance."""
        drive = self._svc("drive", "v3")
        media = MediaInMemoryUpload(html.encode("utf-8"), mimetype="text/html", resumable=False)
        meta = {"name": title, "mimeType": "application/vnd.google-apps.document", "parents": [folder_id]}
        f = drive.files().create(body=meta, media_body=media, fields="id,webViewLink", supportsAllDrives=True).execute()
        return {"id": f["id"], "link": f["webViewLink"]}

    def share_with_domain(self, file_id: str, domain: str, role: str = "reader") -> None:
        try:
            self._svc("drive", "v3").permissions().create(fileId=file_id, body={"type": "domain", "role": role, "domain": domain}, supportsAllDrives=True).execute()
        except HttpError as e:
            log.warning("could not share %s with %s: %s", file_id, domain, e)

    # Gmail
    def send_email(self, sender: str, to: list[str], subject: str, html: str) -> None:
        if not to:
            return
        msg = MIMEText(html, "html", "utf-8")
        msg["To"] = ", ".join(to)
        msg["From"] = sender
        msg["Subject"] = subject
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        self._svc("gmail", "v1").users().messages().send(userId="me", body={"raw": raw}).execute()

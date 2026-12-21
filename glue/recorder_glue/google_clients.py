"""Calendar, Drive and Gmail as recorder@hiredue.com, and YouTube as the HireDue Team brand channel. Two refresh tokens, both minted by scripts/google_oauth_bootstrap.py: a brand channel is a separate Google identity with no Drive or Gmail, so one token cannot cover both."""
from __future__ import annotations

import base64
import logging
import os
import time
from datetime import datetime
from email.mime.text import MIMEText
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaInMemoryUpload

log = logging.getLogger(__name__)

ACCOUNT_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]
TOKEN_URI = "https://oauth2.googleapis.com/token"


class GoogleClients:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str, youtube_refresh_token: str = ""):
        """youtube_refresh_token belongs to the brand channel. Empty means YouTube calls use the account token, which only works if that account has a channel of its own."""
        # No `scopes` on refresh: google-auth would send them and Google refuses a refresh that names a scope the token was never granted (invalid_scope). Asking for nothing returns the token with every scope it has, and a call that needs more fails on its own with a clear 403.
        self._creds = Credentials(None, refresh_token=refresh_token, token_uri=TOKEN_URI, client_id=client_id, client_secret=client_secret)
        self._creds.refresh(Request())
        if youtube_refresh_token:
            self._yt_creds = Credentials(None, refresh_token=youtube_refresh_token, token_uri=TOKEN_URI, client_id=client_id, client_secret=client_secret)
            self._yt_creds.refresh(Request())
        else:
            self._yt_creds = self._creds

    def _svc(self, name: str, version: str):
        return build(name, version, credentials=self._yt_creds if name == "youtube" else self._creds, cache_discovery=False)

    # YouTube
    def upload_video(self, path: str, title: str, description: str, privacy: str = "private") -> str:
        """privacy: 'unlisted' means anyone holding the link can watch, and the link only travels inside the access-controlled Doc and email; 'private' means only recorder@ can watch."""
        body = {"snippet": {"title": title[:100], "description": description[:5000], "categoryId": "22"}, "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
        media = MediaFileUpload(path, mimetype="video/mp4", chunksize=16 * 1024 * 1024, resumable=True)
        request = self._svc("youtube", "v3").videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                log.info("youtube upload %d%%", int(status.progress() * 100))
        return response["id"]

    def create_event(self, summary: str, start_iso: str, end_iso: str, attendees: list[str], description: str = "", timezone: str = "Asia/Kolkata", send_updates: str = "all", event_id: str = "") -> dict[str, str]:
        """A calendar event on recorder@'s own calendar with a fresh Google Meet link, invitations sent to the attendees (send_updates='none' for the daily check, which invites nobody). Needs the calendar.events scope on the account token. Google sometimes answers before the Meet link exists; then the event is read again for a few seconds."""
        import uuid

        body: dict[str, Any] = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": start_iso, "timeZone": timezone},
            "end": {"dateTime": end_iso, "timeZone": timezone},
            "attendees": [{"email": a} for a in attendees],
            "conferenceData": {"createRequest": {"requestId": uuid.uuid4().hex, "conferenceSolutionKey": {"type": "hangoutsMeet"}}},
            "guestsCanModify": True,
        }
        if event_id:
            body["id"] = event_id  # our own id (base32hex), so a caller can delete the event even when this call fails after Google made it
        svc = self._svc("calendar", "v3")
        ev = svc.events().insert(calendarId="primary", body=body, conferenceDataVersion=1, sendUpdates=send_updates).execute()
        for _ in range(5):
            if ev.get("hangoutLink") or ((ev.get("conferenceData") or {}).get("createRequest") or {}).get("status", {}).get("statusCode") == "failure":
                break
            time.sleep(1)
            ev = svc.events().get(calendarId="primary", eventId=ev["id"]).execute()
        return {"id": ev["id"], "link": ev.get("htmlLink", ""), "meet": ev.get("hangoutLink", "")}

    def delete_event(self, event_id: str) -> None:
        """Deletes an event from recorder@'s calendar without notifying anyone; an event already gone is not an error."""
        try:
            self._svc("calendar", "v3").events().delete(calendarId="primary", eventId=event_id, sendUpdates="none").execute()
        except HttpError as e:
            if getattr(e, "status_code", None) not in (404, 410) and getattr(getattr(e, "resp", None), "status", None) not in (404, 410):
                raise

    def calendar_changes(self, updated_min: datetime) -> list[dict[str, str]]:
        """Id and last-modified time of every event on recorder@'s calendar edited since updated_min, deleted ones included. Asks for two fields only, so a quiet minute costs one small read."""
        svc = self._svc("calendar", "v3")
        out: list[dict[str, str]] = []
        page: str | None = None
        while True:
            body = svc.events().list(calendarId="primary", updatedMin=updated_min.isoformat(), showDeleted=True, maxResults=250, pageToken=page, fields="items(id,updated),nextPageToken").execute()
            out.extend(body.get("items", []))
            page = body.get("nextPageToken")
            if not page:
                return out

    def probe(self, root_folder_id: str, template_id: str) -> str:
        """Touches Drive, Docs and YouTube with the real tokens; raises on the first thing that is broken."""
        folder = self._svc("drive", "v3").files().get(fileId=root_folder_id, fields="name", supportsAllDrives=True).execute()["name"]
        tabs = self._svc("docs", "v1").documents().get(documentId=template_id, includeTabsContent=False).execute()
        channels = self._svc("youtube", "v3").channels().list(part="snippet", mine=True).execute().get("items", [])
        if not channels:
            raise RuntimeError("YouTube token has no channel")
        return f"Drive folder '{folder}', template '{tabs.get('title')}', channel '{channels[0]['snippet']['title']}'"

    def set_video_description(self, video_id: str, description: str) -> None:
        """videos.update replaces the whole snippet, so title and category are read back first."""
        yt = self._svc("youtube", "v3")
        items = yt.videos().list(part="snippet", id=video_id).execute().get("items", [])
        if not items:
            raise RuntimeError(f"video {video_id} not found")
        snippet = items[0]["snippet"]
        body = {"id": video_id, "snippet": {"title": snippet["title"], "categoryId": snippet.get("categoryId", "22"), "description": description[:5000]}}
        yt.videos().update(part="snippet", body=body).execute()

    def video_status(self, video_id: str) -> dict[str, str] | None:
        """None when YouTube no longer lists the video (deleted or removed), else upload, processing and rejection fields."""
        items = self._svc("youtube", "v3").videos().list(part="status,processingDetails", id=video_id).execute().get("items", [])
        if not items:
            return None
        v = items[0]
        return {"upload": v["status"].get("uploadStatus", ""), "rejection": v["status"].get("rejectionReason", ""), "failure": v["status"].get("failureReason", ""), "processing": (v.get("processingDetails") or {}).get("processingStatus", "")}

    def videos_status(self, video_ids: list[str]) -> dict[str, dict[str, str] | None]:
        """One videos.list call (1 quota unit) for up to 50 ids: upload status and the rejection or failure reason for each, None for an id YouTube no longer lists."""
        out: dict[str, dict[str, str] | None] = {v: None for v in video_ids}
        items = self._svc("youtube", "v3").videos().list(part="status", id=",".join(video_ids[:50]), maxResults=50).execute().get("items", [])
        for v in items:
            st = v.get("status") or {}
            out[v["id"]] = {"upload": st.get("uploadStatus", ""), "rejection": st.get("rejectionReason", ""), "failure": st.get("failureReason", ""), "privacy": st.get("privacyStatus", "")}
        return out

    def add_to_playlist(self, playlist_id: str, video_id: str) -> None:
        if not playlist_id:
            return
        self._svc("youtube", "v3").playlistItems().insert(part="snippet", body={"snippet": {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()

    def channel_titles(self) -> list[str]:
        """Titles of the channels the YouTube token can act as. Empty when the token was minted for an account with no channel."""
        page = self._svc("youtube", "v3").channels().list(part="snippet", mine=True).execute()
        return [i["snippet"]["title"] for i in page.get("items", [])]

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

    def copy_doc(self, template_id: str, name: str, folder_id: str) -> dict[str, str]:
        f = self._svc("drive", "v3").files().copy(fileId=template_id, body={"name": name, "parents": [folder_id]}, fields="id,webViewLink", supportsAllDrives=True).execute()
        return {"id": f["id"], "link": f["webViewLink"]}

    def fill_placeholders(self, doc_id: str, values: dict[str, str]) -> None:
        """Replaces {{KEY}} everywhere in the Doc, all tabs. A value with newlines becomes several paragraphs that inherit the placeholder's style and bullet."""
        reqs = [{"replaceAllText": {"containsText": {"text": "{{" + k + "}}", "matchCase": True}, "replaceText": v}} for k, v in values.items()]
        self._svc("docs", "v1").documents().batchUpdate(documentId=doc_id, body={"requests": reqs}).execute()

    def link_text(self, doc_id: str, text: str, url: str) -> None:
        """Turns every run whose content is exactly `text` into a link to `url`, in every tab. Best effort."""
        try:
            docs = self._svc("docs", "v1")
            doc = docs.documents().get(documentId=doc_id, includeTabsContent=True).execute()
            reqs = []
            for tab in doc.get("tabs", []):
                tab_id = tab["tabProperties"]["tabId"]
                stack = list(tab["documentTab"]["body"].get("content", []))
                while stack:
                    el = stack.pop()
                    if "table" in el:
                        for row in el["table"]["tableRows"]:
                            for cell in row["tableCells"]:
                                stack.extend(cell.get("content", []))
                    for run in (el.get("paragraph") or {}).get("elements", []):
                        tr = run.get("textRun")
                        if tr and tr.get("content", "").rstrip("\n") == text:
                            reqs.append({"updateTextStyle": {"range": {"tabId": tab_id, "startIndex": run["startIndex"], "endIndex": run["startIndex"] + len(text)}, "textStyle": {"link": {"url": url}}, "fields": "link"}})
            if reqs:
                docs.documents().batchUpdate(documentId=doc_id, body={"requests": reqs}).execute()
        except HttpError as e:
            log.warning("could not link %s in %s: %s", text, doc_id, e)

    def create_doc_from_html(self, title: str, html: str, folder_id: str) -> dict[str, str]:
        """Drive converts HTML into a real Google Doc, headings included. Simpler than the Docs API batchUpdate dance."""
        drive = self._svc("drive", "v3")
        media = MediaInMemoryUpload(html.encode("utf-8"), mimetype="text/html", resumable=False)
        meta = {"name": title, "mimeType": "application/vnd.google-apps.document", "parents": [folder_id]}
        f = drive.files().create(body=meta, media_body=media, fields="id,webViewLink", supportsAllDrives=True).execute()
        return {"id": f["id"], "link": f["webViewLink"]}

    def share_with_user(self, file_id: str, email: str, role: str) -> bool:
        """No notification mail: the glue sends its own. Returns False (and logs) when Drive refuses, for example an address without a Google account."""
        try:
            self._svc("drive", "v3").permissions().create(fileId=file_id, body={"type": "user", "role": role, "emailAddress": email}, sendNotificationEmail=False, supportsAllDrives=True).execute()
            return True
        except HttpError as e:
            log.warning("could not share %s with %s as %s: %s", file_id, email, role, e)
            return False

    def share_with_group(self, file_id: str, group: str, role: str) -> bool:
        try:
            self._svc("drive", "v3").permissions().create(fileId=file_id, body={"type": "group", "role": role, "emailAddress": group}, sendNotificationEmail=False, supportsAllDrives=True).execute()
            return True
        except HttpError as e:
            log.warning("could not share %s with group %s: %s", file_id, group, e)
            return False

    def unshare_domain(self, file_id: str, domain: str) -> None:
        drive = self._svc("drive", "v3")
        for p in drive.permissions().list(fileId=file_id, fields="permissions(id,type,domain)", supportsAllDrives=True).execute().get("permissions", []):
            if p.get("type") == "domain" and p.get("domain") == domain:
                drive.permissions().delete(fileId=file_id, permissionId=p["id"], supportsAllDrives=True).execute()

    def add_transcript_tab(self, doc_id: str, transcript_lines: list[str], first_tab_title: str = "Notes", tab_title: str = "Transcript") -> str:
        """Renames the first tab and adds a second one holding the transcript as plain paragraphs under a heading. Returns the new tab id."""
        docs = self._svc("docs", "v1")
        doc = docs.documents().get(documentId=doc_id, includeTabsContent=True).execute()
        first_tab = doc["tabs"][0]["tabProperties"]["tabId"]
        res = docs.documents().batchUpdate(documentId=doc_id, body={"requests": [
            {"updateDocumentTabProperties": {"tabProperties": {"tabId": first_tab, "title": first_tab_title}, "fields": "title"}},
            {"addDocumentTab": {"tabProperties": {"title": tab_title, "index": 1}}},
        ]}).execute()
        new_tab = res["replies"][1]["addDocumentTab"]["tabProperties"]["tabId"]
        body = "\n".join(transcript_lines) if transcript_lines else "No transcript was produced."
        docs.documents().batchUpdate(documentId=doc_id, body={"requests": [{"insertText": {"location": {"tabId": new_tab, "index": 1}, "text": body}}]}).execute()
        return new_tab

    def doc_sections(self, doc_id: str) -> dict[str, list[str]]:
        """The Notes tab as it is right now: every bullet or paragraph under each heading, keyed by the lowercased heading text. People edit the Doc after the meeting, so the email reads this, not the stored notes."""
        doc = self._svc("docs", "v1").documents().get(documentId=doc_id, includeTabsContent=True).execute()
        content = doc["tabs"][0]["documentTab"]["body"].get("content", [])
        out: dict[str, list[str]] = {}
        heading = ""
        for el in content:
            p = el.get("paragraph")
            if not p:
                continue
            text = "".join(r.get("textRun", {}).get("content", "") for r in p.get("elements", [])).strip()
            style = (p.get("paragraphStyle") or {}).get("namedStyleType", "")
            if style.startswith("HEADING"):
                heading = text.lower()
                out.setdefault(heading, [])
                continue
            if heading and text and text != "(none)":
                out[heading].append(text)
        return out

    def make_checklist(self, doc_id: str, heading: str = "Action Items") -> None:
        """Turns the bullets under the given heading in the first tab into Docs checkboxes. HTML import cannot produce them, so this runs after the Doc exists. Best effort."""
        try:
            docs = self._svc("docs", "v1")
            doc = docs.documents().get(documentId=doc_id, includeTabsContent=True).execute()
            tab = doc["tabs"][0]
            tab_id = tab["tabProperties"]["tabId"]
            content = tab["documentTab"]["body"].get("content", [])
            start = end = None
            inside = False
            for el in content:
                p = el.get("paragraph")
                if not p:
                    continue
                style = (p.get("paragraphStyle") or {}).get("namedStyleType", "")
                text = "".join(r.get("textRun", {}).get("content", "") for r in p.get("elements", [])).strip()
                if style.startswith("HEADING"):
                    if inside:
                        break
                    inside = text.lower() == heading.lower()
                    continue
                if inside and p.get("bullet"):
                    start = el["startIndex"] if start is None else start
                    end = el["endIndex"]
            if start is None or end is None:
                return
            # HTML import puts every bullet in the Doc on one shared list, so the checkbox preset would spread to all of them. Detaching the range first gives it a list of its own.
            rng = {"tabId": tab_id, "startIndex": start, "endIndex": end}
            docs.documents().batchUpdate(documentId=doc_id, body={"requests": [{"deleteParagraphBullets": {"range": rng}}, {"createParagraphBullets": {"range": rng, "bulletPreset": "BULLET_CHECKBOX"}}]}).execute()
        except HttpError as e:
            log.warning("could not make checklist in %s: %s", doc_id, e)

    def upload_file(self, path: str, name: str, folder_id: str, mimetype: str = "video/mp4") -> dict[str, str]:
        """Resumable upload into a Drive folder as recorder@, in 16 MB chunks so a 3 GB recording does not sit in memory. Returns id and webViewLink."""
        media = MediaFileUpload(path, mimetype=mimetype, chunksize=16 * 1024 * 1024, resumable=True)
        request = self._svc("drive", "v3").files().create(body={"name": name, "parents": [folder_id]}, media_body=media, fields="id,webViewLink", supportsAllDrives=True)
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                log.info("drive upload %d%%", int(status.progress() * 100))
        return {"id": response["id"], "link": response["webViewLink"]}

    def share_with_anyone(self, file_id: str, role: str = "reader") -> None:
        """Anyone holding the link can open the file. Raises when Drive refuses (a Workspace policy can forbid it), so the action shows the reason instead of a link that does not work."""
        self._svc("drive", "v3").permissions().create(fileId=file_id, body={"type": "anyone", "role": role}, supportsAllDrives=True).execute()

    def share_with_domain(self, file_id: str, domain: str, role: str = "reader") -> None:
        try:
            self._svc("drive", "v3").permissions().create(fileId=file_id, body={"type": "domain", "role": role, "domain": domain}, supportsAllDrives=True).execute()
        except HttpError as e:
            log.warning("could not share %s with %s: %s", file_id, domain, e)

    # Gmail
    def gmail_message_ids(self, query: str, max_results: int = 50) -> list[str]:
        """Ids of recorder@'s messages matching a Gmail search, newest first; first page only, which is plenty for a minute's mail. Needs gmail.readonly on the account token."""
        body = self._svc("gmail", "v1").users().messages().list(userId="me", q=query, maxResults=max_results).execute()
        return [m["id"] for m in body.get("messages", [])]

    def gmail_message(self, message_id: str) -> dict[str, Any]:
        return self._svc("gmail", "v1").users().messages().get(userId="me", id=message_id, format="full").execute()

    def send_rich_email(self, sender: str, sender_name: str, to: list[str], subject: str, html: str, text: str, inline_images: dict[str, str] | None = None) -> None:
        """multipart/alternative (text + html) wrapped in multipart/related so images referenced by cid: render inline. inline_images maps a Content-ID to a file path."""
        from email.mime.image import MIMEImage
        from email.mime.multipart import MIMEMultipart
        from email.utils import formataddr

        if not to:
            return
        root = MIMEMultipart("related")
        root["To"] = ", ".join(to)
        root["From"] = formataddr((sender_name, sender))
        root["Subject"] = subject
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(text, "plain", "utf-8"))
        alt.attach(MIMEText(html, "html", "utf-8"))
        root.attach(alt)
        for cid, path in (inline_images or {}).items():
            with open(path, "rb") as f:
                img = MIMEImage(f.read())
            img.add_header("Content-ID", f"<{cid}>")
            img.add_header("Content-Disposition", "inline", filename=os.path.basename(path))
            root.attach(img)
        raw = base64.urlsafe_b64encode(root.as_bytes()).decode("ascii")
        self._svc("gmail", "v1").users().messages().send(userId="me", body={"raw": raw}).execute()

    def send_email(self, sender: str, to: list[str], subject: str, html: str, plain: bool = False) -> None:
        """html is the body; with plain=True it is sent as text/plain instead."""
        if not to:
            return
        msg = MIMEText(html, "plain" if plain else "html", "utf-8")
        msg["To"] = ", ".join(to)
        msg["From"] = sender
        msg["Subject"] = subject
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        self._svc("gmail", "v1").users().messages().send(userId="me", body={"raw": raw}).execute()

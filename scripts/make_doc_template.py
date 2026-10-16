#!/usr/bin/env python3
"""One-time (or whenever the layout changes): build the meeting-notes template Doc in recorder@'s Meeting Recordings folder and store its id as meeting_recorder.doc_template_id. The previous template, if any, is moved to the trash.

Run from the hiredue-dev directory with the glue's virtualenv:
  hiredue-meeting-recorder/glue/.venv/bin/python hiredue-meeting-recorder/scripts/make_doc_template.py
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "glue"))
from recorder_glue.doc_template import build_template  # noqa: E402
from recorder_glue.google_clients import GoogleClients  # noqa: E402

SECRETS = os.environ.get("SECRETS", ".secrets/secrets.json")
NAME = "_Meeting notes template (used by the recorder, do not edit)"


def main() -> None:
    with open(SECRETS) as f:
        mr = json.load(f)["meeting_recorder"]
    g = GoogleClients(mr["google_oauth_client_id"], mr["google_oauth_client_secret"], mr["google_refresh_token"], mr.get("google_youtube_refresh_token", ""))
    docs, drive = g._svc("docs", "v1"), g._svc("drive", "v3")
    old = mr.get("doc_template_id")
    doc_id = build_template(docs, drive, NAME, mr["drive_root_folder_id"])
    if old:
        try:
            drive.files().update(fileId=old, body={"trashed": True}).execute()
        except Exception as e:  # noqa: BLE001
            print("could not trash the old template:", e)
    out = subprocess.run(["jq", "--arg", "t", doc_id, ".meeting_recorder.doc_template_id=$t", SECRETS], capture_output=True, text=True, check=True).stdout
    with open(SECRETS, "w") as f:
        f.write(out)
    print(f"template {doc_id} saved to {SECRETS}: https://docs.google.com/document/d/{doc_id}/edit")


if __name__ == "__main__":
    main()

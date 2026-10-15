#!/usr/bin/env python3
"""After the refresh token exists: create the YouTube playlist and the Drive root folder as recorder@, and write their ids into .secrets/secrets.json.

Run from the hiredue-dev directory with the glue's virtualenv:
  hiredue-meeting-recorder/glue/.venv/bin/python hiredue-meeting-recorder/scripts/google_setup.py
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "glue"))
from recorder_glue.google_clients import GoogleClients  # noqa: E402

SECRETS = os.environ.get("SECRETS", ".secrets/secrets.json")
PLAYLIST = "Meeting Recordings"
FOLDER = "Meeting Recordings"


def main() -> None:
    with open(SECRETS) as f:
        mr = json.load(f)["meeting_recorder"]
    g = GoogleClients(mr["google_oauth_client_id"], mr["google_oauth_client_secret"], mr["google_refresh_token"])
    playlist_id = g.ensure_playlist(PLAYLIST)
    folder_id = g.ensure_folder(FOLDER, None)
    g.share_with_domain(folder_id, "hiredue.com", "reader")
    out = subprocess.run(["jq", "--arg", "p", playlist_id, "--arg", "d", folder_id, ".meeting_recorder.youtube_playlist_id=$p | .meeting_recorder.drive_root_folder_id=$d", SECRETS], capture_output=True, text=True, check=True).stdout
    with open(SECRETS, "w") as f:
        f.write(out)
    print(f"playlist {playlist_id} and folder {folder_id} saved to {SECRETS}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""After the refresh tokens exist: create the Drive root folder as recorder@ and the YouTube playlist on the channel behind the YouTube token, and write their ids into .secrets/secrets.json. Each half is skipped when its id is already stored, and the playlist half is skipped with a hint when the YouTube token is missing.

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
CHANNEL = os.environ.get("CHANNEL", "")  # set to a title to insist on a specific channel, for example "HireDue Team"
FOLDER = "Meeting Recordings"
FOUNDERS = os.environ.get("FOUNDERS_GROUP", "founders@hiredue.com")


def main() -> None:
    with open(SECRETS) as f:
        mr = json.load(f)["meeting_recorder"]
    g = GoogleClients(mr["google_oauth_client_id"], mr["google_oauth_client_secret"], mr["google_refresh_token"], mr.get("google_youtube_refresh_token", ""))
    folder_id = mr.get("drive_root_folder_id") or g.ensure_folder(FOLDER, None)
    # Access model: the founders group holds the whole tree; everyone else is added per Doc by the pipeline, so no domain-wide sharing.
    g.unshare_domain(folder_id, "hiredue.com")
    g.share_with_group(folder_id, FOUNDERS, "writer")
    print("folder shared with", FOUNDERS, "as writer; domain-wide sharing removed")
    playlist_id = mr.get("youtube_playlist_id", "")
    if not playlist_id:
        names = g.channel_titles()  # the brand token when present, else recorder@'s own channel
        if not names:
            sys.exit("no YouTube channel: either create one for recorder@ at youtube.com (avatar, Create a channel) or mint a brand token with google_oauth_bootstrap.py --youtube, then rerun")
        if CHANNEL and CHANNEL not in names:
            sys.exit(f"the YouTube token belongs to {names}, not {CHANNEL!r}; set CHANNEL= to accept any channel")
        print("uploading to channel:", names[0])
        playlist_id = g.ensure_playlist(PLAYLIST)
    out = subprocess.run(["jq", "--arg", "p", playlist_id, "--arg", "d", folder_id, ".meeting_recorder.youtube_playlist_id=$p | .meeting_recorder.drive_root_folder_id=$d", SECRETS], capture_output=True, text=True, check=True).stdout
    with open(SECRETS, "w") as f:
        f.write(out)
    print(f"folder {folder_id} and playlist {playlist_id or '(pending)'} saved to {SECRETS}")


if __name__ == "__main__":
    main()

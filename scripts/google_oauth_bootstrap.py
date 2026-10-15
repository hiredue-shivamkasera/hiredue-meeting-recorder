#!/usr/bin/env python3
"""One-time: mint a refresh token for recorder@hiredue.com covering Calendar, Drive, Gmail and YouTube.

Run on your Mac, signed in to the browser as recorder@hiredue.com. When YouTube asks which channel, pick "HireDue Team", not the account's own channel.

Usage:
  python3 scripts/google_oauth_bootstrap.py --client-json .secrets/keys/<client_secret>.json
The refresh token is written to .secrets/secrets.json under meeting_recorder.google_refresh_token and never printed.
"""
import argparse
import http.server
import json
import secrets
import subprocess
import urllib.parse
import urllib.request
import webbrowser

SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]
PORT = 8765


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client-json", required=True)
    ap.add_argument("--secrets", default=".secrets/secrets.json")
    args = ap.parse_args()
    with open(args.client_json) as f:
        c = json.load(f)
    c = c.get("installed") or c.get("web")
    state = secrets.token_urlsafe(16)
    redirect = f"http://localhost:{PORT}/callback"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(
        {"client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent", "state": state, "login_hint": "recorder@hiredue.com"}
    )
    code_holder: dict[str, str] = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state and "code" in q:
                code_holder["code"] = q["code"][0]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"Done. You can close this tab.")
            else:
                self.send_response(400)
                self.end_headers()

        def log_message(self, *a):
            pass

    print("Opening the consent screen. Sign in as recorder@hiredue.com and pick the HireDue Team channel when asked.")
    webbrowser.open(url)
    srv = http.server.HTTPServer(("localhost", PORT), H)
    while "code" not in code_holder:
        srv.handle_request()
    data = urllib.parse.urlencode({"code": code_holder["code"], "client_id": c["client_id"], "client_secret": c["client_secret"], "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    tok = json.load(urllib.request.urlopen("https://oauth2.googleapis.com/token", data))
    if "refresh_token" not in tok:
        raise SystemExit("No refresh token returned. Revoke the app at myaccount.google.com/permissions and rerun.")
    jq = subprocess.run(
        ["jq", "--arg", "rt", tok["refresh_token"], "--arg", "cid", c["client_id"], "--arg", "cs", c["client_secret"], ".meeting_recorder.google_refresh_token=$rt | .meeting_recorder.google_oauth_client_id=$cid | .meeting_recorder.google_oauth_client_secret=$cs", args.secrets],
        capture_output=True, text=True, check=True,
    )
    with open(args.secrets, "w") as f:
        f.write(jq.stdout)
    print("Refresh token saved to", args.secrets, "(meeting_recorder.google_refresh_token). Granted scopes:", tok.get("scope", ""))


if __name__ == "__main__":
    main()

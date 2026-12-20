#!/usr/bin/env python3
"""One-time: mint the two refresh tokens the glue needs. Run on your Mac from the hiredue-dev directory.

1. Account token (Calendar, Drive, Gmail as recorder@hiredue.com):
     python3 scripts/google_oauth_bootstrap.py --client-json .secrets/keys/<client_secret>.json
   Sign in as recorder@hiredue.com when Google asks.
2. YouTube token (the channel that receives the uploads; any channel the signed-in hiredue.com account owns or manages):
     python3 scripts/google_oauth_bootstrap.py --client-json .secrets/keys/<client_secret>.json --youtube
   Sign in as any owner or manager of the channel (shivam.kasera@ is the owner). Google then lists that person and, indented under them, "HireDue Team": click HireDue Team. Clicking the person gives a token with no channel, which the script reports on its last line.

A brand channel is a separate Google identity with no Drive or Gmail, which is why one token cannot cover both. Tokens are written to .secrets/secrets.json (meeting_recorder.google_refresh_token and meeting_recorder.google_youtube_refresh_token) and never printed.
"""
import argparse
import http.server
import json
import secrets
import subprocess
import urllib.parse
import urllib.request
import webbrowser

ACCOUNT_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",  # the dashboard schedules meetings on recorder@'s calendar
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",  # GMAIL_INVITE_WATCH reads Meet's "Add people" invite emails
]
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]
PORT = 8765


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client-json", required=True)
    ap.add_argument("--secrets", default=".secrets/secrets.json")
    ap.add_argument("--youtube", action="store_true", help="mint the brand channel token (YouTube scopes only) instead of the account token")
    ap.add_argument("--expect-channel", default="Shivam Kasera", help="with --youtube: refuse to save a token whose channel has a different title")
    args = ap.parse_args()
    scopes = YOUTUBE_SCOPES if args.youtube else ACCOUNT_SCOPES + YOUTUBE_SCOPES  # the account token also covers recorder@'s own channel
    key = "google_youtube_refresh_token" if args.youtube else "google_refresh_token"
    with open(args.client_json) as f:
        c = json.load(f)
    c = c.get("installed") or c.get("web")
    state = secrets.token_urlsafe(16)
    redirect = f"http://localhost:{PORT}/callback"
    params = {"client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": " ".join(scopes), "access_type": "offline", "prompt": "consent select_account", "state": state}
    if not args.youtube:
        params["login_hint"] = "recorder@hiredue.com"  # the channel token can be minted by any owner or manager of HireDue Team, so no hint there
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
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

    if args.youtube:
        print("Opening the consent screen. Sign in as any owner or manager of the HireDue Team channel. When Google lists that account AND \"HireDue Team\" under it, click HireDue Team. Clicking the person instead gives a token with no channel.")
    else:
        print("Opening the consent screen. Sign in as recorder@hiredue.com.")
    webbrowser.open(url)
    srv = http.server.HTTPServer(("localhost", PORT), H)
    while "code" not in code_holder:
        srv.handle_request()
    data = urllib.parse.urlencode({"code": code_holder["code"], "client_id": c["client_id"], "client_secret": c["client_secret"], "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    tok = json.load(urllib.request.urlopen("https://oauth2.googleapis.com/token", data))
    if "refresh_token" not in tok:
        raise SystemExit("No refresh token returned. Revoke the app at myaccount.google.com/permissions and rerun.")
    if args.youtube:
        check = json.load(urllib.request.urlopen("https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true&access_token=" + urllib.parse.quote(tok["access_token"])))
        names = [i["snippet"]["title"] for i in check.get("items", [])]
        if args.expect_channel not in names:
            raise SystemExit(f"NOT SAVED. This token belongs to channel {names or 'NONE'}, not {args.expect_channel!r}. On Google's chooser, click the entry named {args.expect_channel!r} that sits under the person's name, then rerun.")
    jq = subprocess.run(
        ["jq", "--arg", "rt", tok["refresh_token"], "--arg", "cid", c["client_id"], "--arg", "cs", c["client_secret"], f".meeting_recorder.{key}=$rt | .meeting_recorder.google_oauth_client_id=$cid | .meeting_recorder.google_oauth_client_secret=$cs", args.secrets],
        capture_output=True, text=True, check=True,
    )
    with open(args.secrets, "w") as f:
        f.write(jq.stdout)
    print("Refresh token saved to", args.secrets, f"(meeting_recorder.{key}). Granted scopes:", tok.get("scope", ""))
    if args.youtube:
        print("This token uploads to channel:", names)


if __name__ == "__main__":
    main()

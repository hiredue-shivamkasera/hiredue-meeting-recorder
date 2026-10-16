#!/usr/bin/env python3
"""Registers recorder@hiredue.com's Google Calendar with Attendee so it can see which meetings the recorder was invited to. Run once from hiredue-dev after google_oauth_bootstrap.py; it reads the OAuth client and refresh token from .secrets/secrets.json and writes meeting_recorder.attendee_calendar_id back. Safe to rerun: the deduplication key makes Attendee refuse a second calendar, and the script then looks the existing one up."""
import argparse
import json
import sys
import urllib.error
import urllib.request

SECRETS = ".secrets/secrets.json"
DEDUP_KEY = "recorder@hiredue.com"


def api(base: str, key: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{base}/api/v1{path}", data=data, method=method, headers={"Authorization": f"Token {key}", "Content-Type": "application/json", "User-Agent": "hiredue-meeting-recorder-setup/1"})  # Cloudflare returns 403 to the default Python user agent
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:500]}


def find_existing(base: str, key: str) -> str | None:
    path = "/calendars"
    while path:
        status, page = api(base, key, "GET", path)
        if status != 200:
            sys.exit(f"listing calendars failed: {status} {page}")
        for cal in page.get("results", []):
            if cal.get("deduplication_key") == DEDUP_KEY:
                return cal["id"]
        nxt = page.get("next")
        path = nxt.split("/api/v1", 1)[1] if nxt else None
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="https://meetings.hiredue.com")
    ap.add_argument("--secrets", default=SECRETS)
    args = ap.parse_args()
    with open(args.secrets) as f:
        secrets = json.load(f)
    mr = secrets["meeting_recorder"]
    for k in ("attendee_api_key", "google_oauth_client_id", "google_oauth_client_secret", "google_refresh_token"):
        if not mr.get(k):
            sys.exit(f"meeting_recorder.{k} missing in {args.secrets}; run google_oauth_bootstrap.py first")
    key = mr["attendee_api_key"]
    status, body = api(args.base_url, key, "POST", "/calendars", {"platform": "google", "client_id": mr["google_oauth_client_id"], "client_secret": mr["google_oauth_client_secret"], "refresh_token": mr["google_refresh_token"], "deduplication_key": DEDUP_KEY, "metadata": {"owner": DEDUP_KEY}})
    if status in (200, 201):
        cal_id = body["id"]
        print(f"calendar created: {cal_id} state={body.get('state')}")
    else:
        cal_id = find_existing(args.base_url, key)
        if not cal_id:
            sys.exit(f"create failed ({status}): {body}")
        print(f"calendar already registered: {cal_id}")
    mr["attendee_calendar_id"] = cal_id
    with open(args.secrets, "w") as f:
        json.dump(secrets, f, indent=2)
        f.write("\n")
    print(f"wrote meeting_recorder.attendee_calendar_id to {args.secrets}")
    status, cal = api(args.base_url, key, "GET", f"/calendars/{cal_id}")
    print(f"calendar state: {cal.get('state')} connection_failure_data: {cal.get('connection_failure_data')}")


if __name__ == "__main__":
    main()

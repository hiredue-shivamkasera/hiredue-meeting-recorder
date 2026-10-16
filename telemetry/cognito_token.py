#!/usr/bin/env python3
"""Keeps /tokens/id_token fresh for Alloy. Signs in to Cognito with the telemetry service account every REFRESH_SECONDS (default 6 hours; the token lives 24) and writes the ID token atomically, so Alloy picks it up without a restart."""
import json
import os
import sys
import time
import urllib.error
import urllib.request

REGION = os.environ["COGNITO_REGION"]
CLIENT_ID = os.environ["COGNITO_CLIENT_ID"]
USERNAME = os.environ["COGNITO_USERNAME"]
PASSWORD = os.environ["COGNITO_PASSWORD"]
TOKEN_PATH = os.environ.get("TOKEN_PATH", "/tokens/id_token")
REFRESH_SECONDS = int(os.environ.get("REFRESH_SECONDS", "21600"))
RETRY_SECONDS = 60


def fetch_id_token() -> str:
    body = json.dumps({"AuthFlow": "USER_PASSWORD_AUTH", "ClientId": CLIENT_ID, "AuthParameters": {"USERNAME": USERNAME, "PASSWORD": PASSWORD}}).encode()
    req = urllib.request.Request(f"https://cognito-idp.{REGION}.amazonaws.com/", data=body, headers={"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": "AWSCognitoIdentityProviderService.InitiateAuth"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["AuthenticationResult"]["IdToken"]


def write_atomically(path: str, value: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(value)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def main() -> None:
    while True:
        try:
            write_atomically(TOKEN_PATH, fetch_id_token())
            print(json.dumps({"level": "INFO", "msg": "id token refreshed", "next_in_s": REFRESH_SECONDS}), flush=True)
            time.sleep(REFRESH_SECONDS)
        except urllib.error.HTTPError as e:
            print(json.dumps({"level": "ERROR", "msg": "cognito refused", "status": e.code, "body": e.read()[:300].decode(errors="replace")}), file=sys.stderr, flush=True)
            time.sleep(RETRY_SECONDS)
        except Exception as e:
            print(json.dumps({"level": "ERROR", "msg": "token refresh failed", "error": f"{type(e).__name__}: {e}"}), file=sys.stderr, flush=True)
            time.sleep(RETRY_SECONDS)


if __name__ == "__main__":
    main()

"""The organisation's Google groups, for the Access dialog's group picker, read live from the Admin SDK Directory API so a group made or removed in Google Workspace shows up without a release. It does not decide who is in a group: the admin panel's token lists each person's groups at sign-in."""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

import httpx

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/admin.directory.group.readonly"
GROUPS_URL = "https://admin.googleapis.com/admin/directory/v1/groups"
# Groups change rarely; ten minutes keeps the picker fresh without calling Google on every watch page.
CACHE_S = 600
# After a failed load, wait this long before asking Google again, so a broken key does not slow every page.
RETRY_AFTER_FAILURE_S = 60
# The first load after a restart may hold one request this long; after that the picker says groups could not be loaded and the load carries on in the background.
FIRST_LOAD_WAIT_S = 3.0


def _service_account_token(key_file: str) -> str:
    import google.auth
    from google.auth.transport.requests import Request

    # The organisation blocks service-account keys, so in production this file is a Workload Identity Federation config (the VM's Azure managed identity acting as the service account); a key file still works locally.
    creds, _ = google.auth.load_credentials_from_file(key_file, scopes=[SCOPE])
    creds.refresh(Request())
    return creds.token


def fetch_groups(key_file: str) -> list[dict[str, str]]:
    """Every group in the Workspace account as {email, name}, sorted by name. The service account (admin-groups-reader@hiredue-admin-auth) holds the Groups Reader admin role itself, so there is no impersonation."""
    if not key_file or not os.path.exists(key_file):
        raise RuntimeError(f"no Google credential file at {key_file or '(GOOGLE_GROUPS_SA_KEY_FILE not set)'}")
    headers = {"Authorization": f"Bearer {_service_account_token(key_file)}"}
    out: list[dict[str, str]] = []
    page = ""
    while True:
        # A service account belongs to no Workspace, so "my_customer" answers "Domain not found"; name the domain instead.
        params = {"domain": "hiredue.com", "maxResults": "200", **({"pageToken": page} if page else {})}
        r = httpx.get(GROUPS_URL, params=params, headers=headers, timeout=15)
        r.raise_for_status()
        body = r.json()
        out += [{"email": str(g.get("email", "")).lower(), "name": str(g.get("name") or g.get("email", ""))} for g in body.get("groups", []) if g.get("email")]
        page = body.get("nextPageToken") or ""
        if not page:
            return sorted(out, key=lambda g: g["name"].lower())


class GroupDirectory:
    """fetch_groups behind a cache that never holds up a request: a stale list is served while a background thread refreshes it, and only the very first load waits, for at most FIRST_LOAD_WAIT_S. list() returns None when nothing has been loaded yet, which callers must show as 'could not load', never as 'no groups'."""

    def __init__(self, fetch: Callable[[], list[dict[str, str]]], clock: Callable[[], float] = time.monotonic, spawn: Callable[[Callable[[], None]], None] | None = None, first_wait_s: float = FIRST_LOAD_WAIT_S):
        self._fetch = fetch
        self._clock = clock
        self._spawn = spawn or (lambda fn: threading.Thread(target=fn, name="glue-groups", daemon=True).start())
        self._first_wait_s = first_wait_s
        self._groups: list[dict[str, str]] | None = None
        self._loaded_at = 0.0
        self._failed_at: float | None = None
        self._refreshing = False
        self._loaded = threading.Event()  # set after each refresh ends, success or not, so the first load can stop waiting
        self._lock = threading.Lock()

    @classmethod
    def from_key_file(cls, key_file: str) -> "GroupDirectory":
        return cls(lambda: fetch_groups(key_file))

    def _refresh(self) -> None:
        try:
            groups = self._fetch()
            with self._lock:
                self._groups, self._loaded_at, self._failed_at = groups, self._clock(), None
        except Exception as e:  # noqa: BLE001
            log.warning("Google groups could not be loaded for the Access dialog: %s", e)
            with self._lock:
                self._failed_at = self._clock()
        finally:
            with self._lock:
                self._refreshing = False
            self._loaded.set()

    def list(self) -> list[dict[str, str]] | None:
        with self._lock:
            now = self._clock()
            fresh = self._groups is not None and now - self._loaded_at < CACHE_S
            backing_off = self._failed_at is not None and now - self._failed_at < RETRY_AFTER_FAILURE_S
            start = not (fresh or backing_off or self._refreshing)
            if start:
                self._refreshing = True
                self._loaded.clear()
            first = self._groups is None and (start or self._refreshing)
        if start:
            self._spawn(self._refresh)
        if first:
            self._loaded.wait(self._first_wait_s)
        with self._lock:
            return self._groups

    def names(self) -> dict[str, str]:
        """Group email to display name, from whatever list() has; empty when nothing could be loaded."""
        return {g["email"]: g["name"] for g in self.list() or []}

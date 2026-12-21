"""Who is looking at the dashboard, and which recordings they may open. Cloudflare Access signs every request it lets through with a JWT (Cf-Access-Jwt-Assertion) for our application audience; the email inside it is the identity the dashboard trusts. Without an audience configured (tests, local runs) the plain header is used instead."""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Protocol

import httpx
import jwt
from fastapi import HTTPException, Request

log = logging.getLogger(__name__)
_jwks_cache: dict[str, Any] = {"at": 0.0, "client": None}


def _jwk_client(team_domain: str) -> jwt.PyJWKClient:
    if _jwks_cache["client"] is None or time.time() - _jwks_cache["at"] > 3600:
        _jwks_cache["client"] = jwt.PyJWKClient(f"https://{team_domain}/cdn-cgi/access/certs", cache_keys=True)
        _jwks_cache["at"] = time.time()
    return _jwks_cache["client"]


def user_email(request: Request, aud: str, team_domain: str) -> str:
    if not aud:
        email = (request.headers.get("Cf-Access-Authenticated-User-Email") or "").lower()
        if not email:
            raise HTTPException(status_code=401, detail="no identity on this request")
        return email
    token = request.headers.get("Cf-Access-Jwt-Assertion") or request.cookies.get("CF_Authorization")
    if not token:
        raise HTTPException(status_code=401, detail="missing Cloudflare Access token")
    try:
        key = _jwk_client(team_domain).get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=aud, issuer=f"https://{team_domain}")
    except (jwt.PyJWTError, httpx.HTTPError) as e:
        log.warning("access token rejected: %s", e)
        raise HTTPException(status_code=401, detail="Cloudflare Access token rejected") from e
    email = (claims.get("email") or "").lower()
    if not email:
        raise HTTPException(status_code=401, detail="token carries no email")
    return email


def can_see(email: str, people_emails: list[str], admins: tuple[str, ...]) -> bool:
    """Admins see every meeting; everyone else only the ones they were invited to."""
    return email in admins or email in {p.lower() for p in people_emails}


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def default_viewers(state: dict[str, Any], admins: tuple[str, ...], email_domain: str) -> list[str]:
    """Founders plus every person at email_domain on the invite (organizer and invitees who did not decline, as the pipeline stored them). Outside guests are never default viewers."""
    out = list(admins)
    for p in (state.get("event") or {}).get("people", []):
        email = (p.get("email") or "").lower()
        if email.endswith("@" + email_domain) and email not in out:
            out.append(email)
    return out


def everyone_grant(email_domain: str) -> str:
    """The grant row that opens a recording to every @email_domain account: stored in recording_access like a person, so every list, count and page that already reads grants honours it."""
    return "*@" + email_domain


def can_view_recording(user: str, state: dict[str, Any], explicit: set[str], admins: tuple[str, ...], email_domain: str) -> bool:
    if user in explicit or (everyone_grant(email_domain) in explicit and user.endswith("@" + email_domain)):
        return True
    return user in default_viewers(state, admins, email_domain)


def can_manage_recording(user: str, state: dict[str, Any], admins: tuple[str, ...], email_domain: str) -> bool:
    """Founders and invitees may add or remove extra viewers and run the sharing actions; people added on the panel may only watch."""
    return user in default_viewers(state, admins, email_domain)


def can_delete(user: str, admins: tuple[str, ...]) -> bool:
    """Only founders delete, restore and purge recordings."""
    return bool(user) and user in admins


class _Store(Protocol):
    def get(self, bot_id: str) -> dict[str, Any] | None: ...
    def viewers(self, bot_id: str) -> list[dict[str, str]]: ...
    def add_viewer(self, bot_id: str, email: str, added_by: str) -> None: ...
    def remove_viewer(self, bot_id: str, email: str) -> bool: ...


class RecordingAccess:
    """The access rules applied to one JobStore. A recording that does not exist is invisible to everyone, founders included, so routes can answer 404 for both cases."""

    def __init__(self, jobs: _Store, admins: tuple[str, ...], email_domain: str):
        self.jobs = jobs
        self.admins = admins
        self.email_domain = email_domain

    def _state(self, bot_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(bot_id)
        return job["state"] if job else None

    def can_view(self, user: str, bot_id: str) -> bool:
        """A deleted recording is visible to founders only, and a purged one to nobody."""
        job = self.jobs.get(bot_id)
        if job is None or job.get("purged_at") or (job.get("deleted_at") and user not in self.admins):
            return False
        return can_view_recording(user, job["state"], {v["email"] for v in self.jobs.viewers(bot_id)}, self.admins, self.email_domain)

    def can_manage(self, user: str, bot_id: str) -> bool:
        job = self.jobs.get(bot_id)
        if job is None or job.get("purged_at") or (job.get("deleted_at") and user not in self.admins):
            return False
        return can_manage_recording(user, job["state"], self.admins, self.email_domain)

    def panel(self, bot_id: str) -> list[dict[str, Any]]:
        """Everyone who can open the recording, each with source 'founder', 'invite' or 'added'. Only 'added' rows can be removed. The everyone grant is not a person, so it is left out here and shown by everyone()."""
        st = self._state(bot_id) or {}
        rows = [{"email": e, "source": "founder" if e in self.admins else "invite", "removable": False, "added_by": "", "added_at": ""} for e in default_viewers(st, self.admins, self.email_domain)]
        seen = {r["email"] for r in rows} | {everyone_grant(self.email_domain)}
        rows += [{"email": v["email"], "source": "added", "removable": True, "added_by": v["added_by"] or "", "added_at": v["added_at"]} for v in self.jobs.viewers(bot_id) if v["email"] not in seen]
        return rows

    def everyone(self, bot_id: str) -> dict[str, str] | None:
        """The everyone grant ({email, added_by, added_at}) when the recording is open to all of email_domain, else None."""
        grant = everyone_grant(self.email_domain)
        return next((v for v in self.jobs.viewers(bot_id) if v["email"] == grant), None)

    def set_everyone(self, bot_id: str, on: bool, by: str) -> None:
        """Opens the recording to every @email_domain account, or closes it again; people added by name keep their access either way."""
        if on:
            self.jobs.add_viewer(bot_id, everyone_grant(self.email_domain), by)
        else:
            self.jobs.remove_viewer(bot_id, everyone_grant(self.email_domain))

    def add(self, bot_id: str, email: str, by: str) -> None:
        email = (email or "").strip().lower()
        if email == everyone_grant(self.email_domain):
            raise ValueError(f"Use the 'Everyone at {self.email_domain}' switch to open a recording to everyone")
        if not EMAIL_RE.match(email):
            raise ValueError(f"'{email}' is not an email address")
        if not email.endswith("@" + self.email_domain):
            # The site only lets @email_domain accounts sign in, so anyone else could never open the recording.
            raise ValueError(f"Only @{self.email_domain} addresses can be added; {email} could not sign in to see it")
        self.jobs.add_viewer(bot_id, email, by)

    def remove(self, bot_id: str, email: str) -> None:
        email = (email or "").strip().lower()
        if email in default_viewers(self._state(bot_id) or {}, self.admins, self.email_domain):
            raise ValueError(f"{email} has access from the invite and cannot be removed here")
        self.jobs.remove_viewer(bot_id, email)

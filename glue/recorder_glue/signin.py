"""Who is signed in. The admin panel (admin.hiredue.com) signs people in with Google through its Cognito user pool and hands the ID token to the framed recorder once; this module checks that token and then carries the person in a signed session cookie. Which recordings that person may open is access.py's job, not this one's."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx
import jwt

log = logging.getLogger(__name__)

# HttpOnly cookie the server reads on every request. The __Host- prefix makes browsers refuse it unless it is Secure, Path=/ and has no Domain, so another hiredue.com host cannot plant or shadow it.
COOKIE = "__Host-mr_session"
# Readable twin with only the email and expiry, so the sign-in page can skip a fresh token exchange while the session has time left and belongs to the same person.
COMPANION = "__Host-mr_who"
# The longest a session lives, however long the admin token had left; the admin panel hands over a fresh token whenever the session has gone, so nobody signs in twice.
SESSION_TTL_S = 8 * 3600
# A session outlives the admin token it came from by at most this, so losing admin access (or a group) reaches the recorder within minutes of the token running out.
PAST_TOKEN_S = 10 * 60
# Clock difference tolerated between Cognito and this VM when checking exp and iat.
LEEWAY_S = 60
# An unknown key id refetches the pool's keys, but no more often than this, so a stream of forged tokens cannot hammer Cognito.
JWKS_REFETCH_MIN_S = 60


class SignInRefused(Exception):
    """The token or the person was refused; reason is a short sentence the admin panel shows."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class Person:
    email: str
    groups: frozenset[str]
    issued_at: int
    expires_at: int = 0  # 0 means issued_at + SESSION_TTL_S

    @property
    def until(self) -> int:
        return self.expires_at or self.issued_at + SESSION_TTL_S


class TokenVerifier:
    """Checks a Cognito ID token from the admin pool: signature against the pool's published keys, issuer, audience (the admin web app), token_use, expiry, the company email domain, and that the person's admin access includes the meeting recorder."""

    def __init__(self, region: str, pool_id: str, client_id: str, email_domain: str, fetch_jwks: Callable[[str], dict[str, Any]] | None = None, clock: Callable[[], float] = time.time):
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
        self.client_id = client_id
        self.email_domain = email_domain
        self._fetch = fetch_jwks or _fetch_jwks
        self._clock = clock
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._lock = threading.Lock()

    def _key(self, kid: str) -> Any:
        with self._lock:
            if kid not in self._keys and self._clock() - self._fetched_at >= JWKS_REFETCH_MIN_S:
                self._fetched_at = self._clock()
                jwks = jwt.PyJWKSet.from_dict(self._fetch(self.issuer + "/.well-known/jwks.json"))
                self._keys = {k.key_id: k.key for k in jwks.keys if k.key_id}
            return self._keys.get(kid)

    def verify(self, token: str) -> Person:
        if not self.client_id:
            log.error("sign-in refused: ADMIN_COGNITO_CLIENT_ID is not set, so no admin token can be checked")
            raise SignInRefused(503, "The meeting recorder is not set up to accept admin sign-ins yet.")
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256":
                raise jwt.InvalidAlgorithmError("expected RS256")
            key = self._key(str(header.get("kid") or ""))
            if key is None:
                raise jwt.InvalidKeyError("unknown key id")
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.client_id, issuer=self.issuer, leeway=LEEWAY_S, options={"require": ["exp", "iat", "iss", "aud"]})
        except jwt.ExpiredSignatureError as e:
            raise SignInRefused(401, "Your admin sign-in has expired. Reload the page to sign in again.") from e
        except (jwt.PyJWTError, httpx.HTTPError, ValueError) as e:
            log.warning("admin token rejected: %s", e)
            raise SignInRefused(401, "The admin panel's sign-in could not be verified.") from e
        if claims.get("token_use") != "id":
            raise SignInRefused(401, "The admin panel sent the wrong kind of token.")
        email = str(claims.get("email") or "").strip().lower()
        if not email.endswith("@" + self.email_domain):
            raise SignInRefused(403, f"Only @{self.email_domain} accounts can open the meeting recorder.")
        if not {"*", "meetings"} & set(str(claims.get("hiredue_access") or "").split()):
            raise SignInRefused(403, "Your admin access does not include the meeting recorder. Ask a founder to add it.")
        groups = claims.get("cognito:groups") or []
        now = int(self._clock())
        return Person(email=email, groups=frozenset(str(g).strip().lower() for g in groups if str(g).strip()), issued_at=now, expires_at=min(int(claims["exp"]) + PAST_TOKEN_S, now + SESSION_TTL_S))


def _fetch_jwks(url: str) -> dict[str, Any]:
    r = httpx.get(url, timeout=10)
    r.raise_for_status()
    return r.json()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, payload: str) -> str:
    return _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())


def session_value(secret: str, person: Person) -> str:
    """The session cookie: base64url JSON of email, groups, issue time and expiry, then an HMAC of it. Plain characters only, so the cookie is never quoted."""
    if not secret:
        raise SignInRefused(503, "The meeting recorder is not set up to accept admin sign-ins yet.")
    payload = _b64(json.dumps({"e": person.email, "g": sorted(person.groups), "t": person.issued_at, "x": person.until}, separators=(",", ":")).encode())
    return f"{payload}.{_sign(secret, payload)}"


def companion_value(person: Person) -> str:
    return _b64(json.dumps({"e": person.email, "t": person.issued_at, "x": person.until}, separators=(",", ":")).encode())


def read_session(secret: str, value: str | None, now: float | None = None) -> Person | None:
    """The person in a session cookie, or None when it is missing, altered, signed with another secret, past its expiry, or older than SESSION_TTL_S."""
    if not secret or not value or "." not in value:
        return None
    payload, sig = value.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(secret, payload)):
        return None
    try:
        data = json.loads(_unb64(payload))
        person = Person(email=str(data["e"]), groups=frozenset(data.get("g") or []), issued_at=int(data["t"]), expires_at=int(data["x"]))
    except (ValueError, KeyError, TypeError):
        return None
    now = time.time() if now is None else now
    if not (now - SESSION_TTL_S < person.issued_at <= now + LEEWAY_S) or now >= person.until:
        return None
    return person


def upload_token(secret: str, upload_id: str, email: str, expires_at: int) -> str:
    """Lets the page finish the one upload it names after the session has ended. Its payload has no issue time, so read_session refuses it as a session."""
    payload = _b64(json.dumps({"u": upload_id, "e": email, "x": expires_at}, separators=(",", ":")).encode())
    return f"{payload}.{_sign(secret, payload)}"


def read_upload_token(secret: str, upload_id: str, value: str | None, now: float | None = None) -> Person | None:
    """Who started this upload, or None when the token is missing, altered, over, or for another upload."""
    if not secret or not value or "." not in value:
        return None
    payload, sig = value.rsplit(".", 1)
    if not hmac.compare_digest(sig.encode(), _sign(secret, payload).encode()):
        return None
    try:
        data = json.loads(_unb64(payload))
        email, expires_at, named = str(data["e"]), int(data["x"]), str(data["u"])
    except (ValueError, KeyError, TypeError):
        return None
    now = time.time() if now is None else now
    return Person(email=email, groups=frozenset(), issued_at=int(now), expires_at=expires_at) if named == upload_id and now < expires_at else None


def safe_next(value: str | None, default: str = "/meetings") -> str:
    """Where the sign-in page goes once the session exists: a path on this site only. Browsers drop tabs and newlines and read a backslash as a slash, so '/\\t/evil.com' and '/\\\\evil.com' become '//evil.com'; any whitespace, control character or backslash is refused outright, and /auth/ pages would loop."""
    if not value or not value.startswith("/") or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in value):
        return default
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or value.startswith("//") or parts.path == "/auth" or parts.path.startswith("/auth/"):
        return default
    return value

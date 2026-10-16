"""Who is looking at the dashboard. Cloudflare Access signs every request it lets through with a JWT (Cf-Access-Jwt-Assertion) for our application audience; the email inside it is the identity the dashboard trusts. Without an audience configured (tests, local runs) the plain header is used instead."""
from __future__ import annotations

import logging
import time
from typing import Any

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

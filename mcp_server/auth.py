"""Verify Cloudflare Access's signed proof of sign-in (CLAUDE.md §7.2).

Cloudflare Access sits in front of the tunnel and signs the owner in (managed
OAuth, the flow Claude's custom connectors use). For every request it forwards
it adds a JWT in the ``Cf-Access-Jwt-Assertion`` header. This module checks it:

- signed (RS256) by one of the team's published keys
  (``https://<team>.cloudflareaccess.com/cdn-cgi/access/certs``)
- issued by that team, for this Access application (audience = AUD tag)
- not expired (60 s clock leeway)
- for an email on the allow-list

So a request that reaches the laptop without passing Access (or with a token
for another app or person) is refused even though the server never sees the
owner's sign-in itself. Nothing here logs or returns the token.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt

log = logging.getLogger(__name__)

HEADER = "cf-access-jwt-assertion"
LEEWAY_SECONDS = 60
KEYS_CACHE_SECONDS = 3600
MIN_REFRESH_INTERVAL = 60  # never refetch keys more than once a minute
FETCH_TIMEOUT_SECONDS = 5

FetchKeys = Callable[[str], dict[str, Any]]


class AuthError(Exception):
    """The request isn't from the signed-in owner. The message is for logs only."""


@dataclass(frozen=True)
class AccessConfig:
    """Which Cloudflare Access app and which people to accept."""

    issuer: str  # https://<team>.cloudflareaccess.com
    audience: str  # the Access application's AUD tag
    allowed_emails: frozenset[str]

    def __post_init__(self) -> None:
        if not (self.issuer.startswith("https://") and self.audience and self.allowed_emails):
            raise ValueError("Access config needs an https issuer, an audience and emails")


def fetch_keys(issuer: str) -> dict[str, Any]:
    """Download the team's public signing keys (JWKS)."""
    url = f"{issuer}/cdn-cgi/access/certs"
    with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_SECONDS) as resp:  # noqa: S310 (https only)
        data: dict[str, Any] = json.load(resp)
    return data


class AccessVerifier:
    """Checks ``Cf-Access-Jwt-Assertion`` tokens. Thread-safe; caches the keys."""

    def __init__(
        self,
        config: AccessConfig,
        fetch: FetchKeys = fetch_keys,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, Any] = {}
        self._fetched_at = float("-inf")

    def _refresh(self, *, force: bool) -> None:
        now = self._clock()
        with self._lock:
            age = now - self._fetched_at
            if age < MIN_REFRESH_INTERVAL or (not force and age < KEYS_CACHE_SECONDS):
                return
            try:
                jwks = jwt.PyJWKSet.from_dict(self._fetch(self.config.issuer))
            except (OSError, ValueError, jwt.PyJWKError, jwt.PyJWKSetError) as exc:
                log.warning("Could not fetch Cloudflare Access keys: %s", type(exc).__name__)
                return
            self._keys = {k.key_id: k for k in jwks.keys if k.key_id}
            self._fetched_at = now

    def _key_for(self, kid: str) -> Any:
        self._refresh(force=False)
        if kid not in self._keys:
            self._refresh(force=True)  # keys rotate; try once more
        if kid not in self._keys:
            raise AuthError("unknown signing key")
        return self._keys[kid].key

    def verify(self, token: str | None) -> str:
        """Return the signed-in owner's email, or raise ``AuthError``."""
        if not token:
            raise AuthError("missing token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise AuthError("malformed token") from None
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise AuthError("unexpected token header")
        key = self._key_for(header["kid"])
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self.config.audience,
                issuer=self.config.issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.InvalidTokenError as exc:
            raise AuthError(f"invalid token: {type(exc).__name__}") from None
        email = str(claims.get("email") or "").lower()
        if email not in self.config.allowed_emails:
            raise AuthError("email not allowed")
        return email

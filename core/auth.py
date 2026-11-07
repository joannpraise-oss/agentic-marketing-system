import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

import httpx
import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core.errors import AuthError, AuthUnavailableError

logger = logging.getLogger(__name__)

AUDIENCE = "authenticated"
JWKS_TTL_SECONDS = 600
# An unknown key id triggers a refetch (Supabase rotated its keys), but at most once per window,
# so tokens with made-up key ids can't make us hammer Supabase.
MIN_REFETCH_SECONDS = 30
FETCH_TIMEOUT_SECONDS = 10
ASYMMETRIC_ALGORITHMS = {"ES256", "RS256", "EdDSA"}
LEGACY_ALGORITHM = "HS256"  # only when SUPABASE_JWT_SECRET is set (projects still on the legacy secret)


@dataclass(frozen=True)
class CurrentUser:
    id: uuid.UUID
    email: Optional[str]


def issuer() -> str:
    return f"{os.getenv('SUPABASE_URL', '').rstrip('/')}/auth/v1"


def _fetch_jwks() -> dict:
    try:
        response = httpx.get(f"{issuer()}/.well-known/jwks.json", timeout=FETCH_TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.error("Could not fetch Supabase signing keys: %s", type(exc).__name__)
        raise AuthUnavailableError() from None


class JWKSCache:
    """Supabase's public signing keys by key id, refetched every JWKS_TTL_SECONDS or on an unknown id."""

    def __init__(self, fetch: Callable[[], dict] = _fetch_jwks, clock: Callable[[], float] = time.monotonic):
        self._fetch = fetch
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: Optional[float] = None
        self._lock = threading.Lock()

    def key(self, kid: Optional[str]) -> Optional[jwt.PyJWK]:
        with self._lock:
            now = self._clock()
            age = None if self._fetched_at is None else now - self._fetched_at
            if age is None or age > JWKS_TTL_SECONDS or (kid not in self._keys and age >= MIN_REFETCH_SECONDS):
                self._refresh(now)
            return self._keys.get(kid)

    def _refresh(self, now: float) -> None:
        try:
            data = self._fetch()
        except AuthUnavailableError:
            if not self._keys:
                raise
            self._fetched_at = now  # keep the keys we have; try again after MIN_REFETCH_SECONDS
            return
        keys = {}
        for jwk in data.get("keys", []) if isinstance(data, dict) else []:
            try:
                key = jwt.PyJWK(jwk)
            except jwt.PyJWTError:
                continue
            if jwk.get("kid") and key.algorithm_name in ASYMMETRIC_ALGORITHMS:
                keys[jwk["kid"]] = key
        self._keys, self._fetched_at = keys, now


def verify_token(token: str, jwks: JWKSCache) -> CurrentUser:
    """The user a Supabase access token belongs to. Raises AuthError("auth_invalid") for any bad token."""
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise AuthError("auth_invalid") from None
    algorithm = header.get("alg")
    if algorithm == LEGACY_ALGORITHM and os.getenv("SUPABASE_JWT_SECRET"):
        key, algorithms = os.environ["SUPABASE_JWT_SECRET"], [LEGACY_ALGORITHM]
    else:
        signing_key = jwks.key(header.get("kid"))
        # The token's alg must be the key's own, so a token can't pick a weaker algorithm.
        if signing_key is None or signing_key.algorithm_name != algorithm:
            logger.info("Rejected a token: unknown signing key or algorithm %s", algorithm)
            raise AuthError("auth_invalid")
        key, algorithms = signing_key.key, [signing_key.algorithm_name]
    try:
        claims = jwt.decode(
            token, key, algorithms=algorithms, audience=AUDIENCE, issuer=issuer(),
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
        user_id = uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        logger.info("Rejected a token: %s", type(exc).__name__)
        raise AuthError("auth_invalid") from None
    if claims.get("is_anonymous"):
        raise AuthError("auth_invalid")
    return CurrentUser(id=user_id, email=claims.get("email"))


_bearer = HTTPBearer(auto_error=False)
_jwks = JWKSCache()


def current_user(credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> CurrentUser:
    """FastAPI dependency: the signed-in user, or 401. Tests override it (see tests/conftest.py)."""
    if credentials is None:
        raise AuthError("auth_required")
    return verify_token(credentials.credentials, _jwks)

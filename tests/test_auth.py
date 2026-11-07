import json
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

from core import auth
from core.auth import CurrentUser, JWKSCache, current_user, verify_token
from core.errors import AuthError, AuthUnavailableError
from main import app

SUPABASE_URL = "https://proj.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
USER_ID = "3f2b8c1e-5d4a-4e6b-9c7d-1a2b3c4d5e6f"


@pytest.fixture(autouse=True)
def supabase_env(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)


def make_key(kid="key-1"):
    """A throwaway ES256 key pair: the private key signs tokens, the JWK is what Supabase would publish."""
    private = ec.generate_private_key(ec.SECP256R1())
    public_jwk = json.loads(ECAlgorithm.to_jwk(private.public_key()))
    public_jwk.update(kid=kid, alg="ES256", use="sig")
    return private, public_jwk


def make_token(private, kid="key-1", algorithm="ES256", **claims):
    body = {
        "sub": USER_ID, "email": "founder@example.com", "aud": "authenticated", "iss": ISSUER,
        "exp": int(time.time()) + 3600, "role": "authenticated",
    }
    body.update(claims)
    body = {k: v for k, v in body.items() if v is not None}
    return jwt.encode(body, private, algorithm=algorithm, headers={"kid": kid})


class FakeJWKS:
    """Stands in for Supabase's JWKS endpoint; counts fetches."""

    def __init__(self, *jwks):
        self.keys = list(jwks)
        self.fetches = 0

    def __call__(self):
        self.fetches += 1
        return {"keys": self.keys}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def key():
    return make_key()


@pytest.fixture
def jwks(key):
    return FakeJWKS(key[1])


@pytest.fixture
def cache(jwks):
    return JWKSCache(fetch=jwks, clock=Clock())


def test_valid_token_gives_the_user(key, cache):
    user = verify_token(make_token(key[0]), cache)

    assert user == CurrentUser(id=uuid.UUID(USER_ID), email="founder@example.com")


@pytest.mark.parametrize("claims", [
    {"exp": int(time.time()) - 60},             # expired
    {"aud": "anon"},                            # wrong audience
    {"iss": "https://other.supabase.co/auth/v1"},  # another project's token
    {"exp": None},                              # no expiry
    {"sub": None},                              # no user
    {"sub": "not-a-uuid"},
    {"is_anonymous": True},                     # anonymous sign-ins aren't accounts
], ids=["expired", "wrong_aud", "wrong_iss", "no_exp", "no_sub", "bad_sub", "anonymous"])
def test_bad_claims_are_rejected(key, cache, claims):
    with pytest.raises(AuthError) as err:
        verify_token(make_token(key[0], **claims), cache)
    assert err.value.code == "auth_invalid"


def test_token_signed_by_another_key_with_the_same_id_is_rejected(cache):
    impostor, _ = make_key("key-1")

    with pytest.raises(AuthError):
        verify_token(make_token(impostor), cache)


@pytest.mark.parametrize("token", ["", "not.a.jwt", "abc"])
def test_malformed_tokens_are_rejected(cache, token):
    with pytest.raises(AuthError):
        verify_token(token, cache)


def test_unsigned_token_is_rejected(cache):
    token = jwt.encode({"sub": USER_ID, "aud": "authenticated", "iss": ISSUER, "exp": int(time.time()) + 60},
                       None, algorithm="none")

    with pytest.raises(AuthError):
        verify_token(token, cache)


def test_hs256_is_refused_without_the_legacy_secret(cache):
    token = make_token("some-secret-at-least-32-bytes-long!!", algorithm="HS256")

    with pytest.raises(AuthError):
        verify_token(token, cache)


def test_hs256_works_when_the_legacy_secret_is_set(monkeypatch, cache):
    secret = "legacy-project-secret-at-least-32-bytes"
    monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)

    assert verify_token(make_token(secret, algorithm="HS256"), cache).id == uuid.UUID(USER_ID)


def test_keys_are_cached(key, jwks, cache):
    verify_token(make_token(key[0]), cache)
    verify_token(make_token(key[0]), cache)

    assert jwks.fetches == 1


def test_rotated_key_is_fetched_once_then_works(key, jwks, cache):
    verify_token(make_token(key[0]), cache)
    cache._clock.now += auth.MIN_REFETCH_SECONDS
    new_private, new_jwk = make_key("key-2")
    jwks.keys.append(new_jwk)  # Supabase rotated: the new key is published

    assert verify_token(make_token(new_private, kid="key-2"), cache).id == uuid.UUID(USER_ID)
    assert jwks.fetches == 2


def test_made_up_key_ids_dont_cause_repeated_fetches(key, jwks, cache):
    verify_token(make_token(key[0]), cache)
    stranger, _ = make_key("made-up")

    for _ in range(5):
        with pytest.raises(AuthError):
            verify_token(make_token(stranger, kid="made-up"), cache)

    assert jwks.fetches == 1  # within MIN_REFETCH_SECONDS of the last fetch


def test_supabase_down_with_no_cached_keys_is_unavailable(key):
    def down():
        raise AuthUnavailableError()

    with pytest.raises(AuthUnavailableError):
        verify_token(make_token(key[0]), JWKSCache(fetch=down))


def test_supabase_down_keeps_using_cached_keys(key, jwks, cache):
    verify_token(make_token(key[0]), cache)
    cache._fetch = lambda: (_ for _ in ()).throw(AuthUnavailableError())
    cache._clock.now += auth.JWKS_TTL_SECONDS + 1

    assert verify_token(make_token(key[0]), cache).id == uuid.UUID(USER_ID)


# --- endpoints, with the conftest login override removed ---

PROTECTED = [
    ("post", "/creative/generate"),
    ("post", "/creative/product-photo"),
    ("post", "/analyze_campaign"),
    ("get", "/me"),
]


@pytest.fixture
def signed_out(client):
    app.dependency_overrides.pop(current_user)
    return client


@pytest.mark.parametrize("method,path", PROTECTED)
def test_no_token_is_401(signed_out, method, path):
    resp = getattr(signed_out, method)(path)

    assert resp.status_code == 401
    assert resp.json()["code"] == "auth_required"
    assert resp.json()["detail"] == "Please sign in."
    assert resp.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("method,path", PROTECTED)
def test_bad_token_is_401(signed_out, method, path):
    resp = getattr(signed_out, method)(path, headers={"Authorization": "Bearer not.a.jwt"})

    assert resp.status_code == 401
    assert resp.json()["code"] == "auth_invalid"


def test_non_bearer_scheme_is_401(signed_out):
    resp = signed_out.get("/me", headers={"Authorization": "Basic dXNlcjpwYXNz"})

    assert resp.status_code == 401
    assert resp.json()["code"] == "auth_required"


def test_real_token_reaches_the_endpoint(signed_out, monkeypatch, key, cache):
    monkeypatch.setattr(auth, "_jwks", cache)

    resp = signed_out.get("/me", headers={"Authorization": f"Bearer {make_token(key[0])}"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["email"] == "founder@example.com"


def test_token_is_never_logged(signed_out, monkeypatch, key, cache, caplog):
    monkeypatch.setattr(auth, "_jwks", cache)
    token = make_token(key[0], exp=int(time.time()) - 60)

    signed_out.get("/me", headers={"Authorization": f"Bearer {token}"})

    assert token not in caplog.text

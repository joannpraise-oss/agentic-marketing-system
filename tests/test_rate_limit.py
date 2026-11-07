import pytest

from core.errors import RateLimitedError
from core.rate_limit import SlidingWindowLimiter
from tests.test_analyze_endpoint import PAYLOAD


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def limiter(clock):
    return SlidingWindowLimiter(clock=clock)


def test_requests_up_to_the_limit_pass_then_429(limiter, clock):
    for _ in range(3):
        limiter.hit("generate:ip:1.2.3.4", 3)
        clock.now += 1

    with pytest.raises(RateLimitedError) as err:
        limiter.hit("generate:ip:1.2.3.4", 3)
    assert err.value.retry_after == 57  # the first hit leaves the window 60s after it was made


def test_window_slides(limiter, clock):
    for _ in range(3):
        limiter.hit("k", 3)
    clock.now += 60

    limiter.hit("k", 3)  # the old hits have left the window


def test_keys_are_counted_separately(limiter):
    limiter.hit("generate:ip:1.1.1.1", 1)

    limiter.hit("generate:ip:2.2.2.2", 1)
    limiter.hit("upload:ip:1.1.1.1", 1)


def test_rejected_requests_dont_count(limiter, clock):
    limiter.hit("k", 1)
    for _ in range(5):
        with pytest.raises(RateLimitedError):
            limiter.hit("k", 1)
    clock.now += 60

    limiter.hit("k", 1)


def test_idle_keys_are_swept(limiter, clock, monkeypatch):
    monkeypatch.setattr("core.rate_limit.MAX_KEYS", 2)
    limiter.hit("a", 5)
    limiter.hit("b", 5)
    clock.now += 61

    limiter.hit("c", 5)

    assert list(limiter._hits) == ["c"]


# --- endpoints ---

def test_endpoint_returns_429_with_retry_after(client, mock_openai, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ANALYZE_PER_MIN", "1")
    assert client.post("/analyze_campaign", json=PAYLOAD).status_code == 200

    resp = client.post("/analyze_campaign", json=PAYLOAD)

    assert resp.status_code == 429
    assert resp.json()["code"] == "rate_limited"
    assert int(resp.headers["retry-after"]) >= 1
    assert len(mock_openai.calls) == 1


def test_user_limit_holds_across_ips(client, mock_openai, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ANALYZE_PER_MIN", "2")
    client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "1.1.1.1"})
    client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "2.2.2.2"})

    resp = client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "3.3.3.3"})

    assert resp.status_code == 429  # the user's own limit: 2 a minute, whatever the IP


def test_one_user_hitting_the_limit_leaves_others_alone(client, mock_openai, monkeypatch):
    from core.auth import CurrentUser, current_user
    from main import app
    from tests.conftest import OTHER_USER_ID

    monkeypatch.setenv("RATE_LIMIT_ANALYZE_PER_MIN", "1")
    client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "1.1.1.1"})
    app.dependency_overrides[current_user] = lambda: CurrentUser(id=OTHER_USER_ID, email="other@example.com")

    resp = client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "2.2.2.2"})

    assert resp.status_code == 200


def test_ip_limit_applies_across_users(client, mock_openai, monkeypatch):
    from core.auth import CurrentUser, current_user
    from main import app
    from tests.conftest import OTHER_USER_ID

    monkeypatch.setenv("RATE_LIMIT_ANALYZE_PER_MIN", "1")
    client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "1.1.1.1"})
    app.dependency_overrides[current_user] = lambda: CurrentUser(id=OTHER_USER_ID, email="other@example.com")

    resp = client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "1.1.1.1"})

    assert resp.status_code == 429


def test_only_the_last_forwarded_address_is_trusted(client, mock_openai, monkeypatch):
    # A client can put anything before Railway's own entry; rotating that part doesn't reset the limit.
    from core.auth import CurrentUser, current_user
    from main import app
    from tests.conftest import OTHER_USER_ID

    monkeypatch.setenv("RATE_LIMIT_ANALYZE_PER_MIN", "1")
    client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "6.6.6.6, 1.1.1.1"})
    app.dependency_overrides[current_user] = lambda: CurrentUser(id=OTHER_USER_ID, email="other@example.com")

    resp = client.post("/analyze_campaign", json=PAYLOAD, headers={"X-Forwarded-For": "7.7.7.7, 1.1.1.1"})

    assert resp.status_code == 429

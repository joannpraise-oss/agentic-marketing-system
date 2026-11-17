import threading
from decimal import Decimal

import pytest
from sqlmodel import Session, delete, select

from core import quota
from core.errors import FreeQuotaError, RunInProgressError
from db.models import Asset, Profile
from services import storage
from tests.conftest import OTHER_USER_ID, TEST_USER
from tests.test_asset_model import make_asset
from tests.test_creative_endpoint import PAYLOAD, PHOTO, mocks, photo_mocks  # noqa: F401 (fixtures)


@pytest.fixture(autouse=True)
def real_default(monkeypatch):
    monkeypatch.setenv("FREE_IMAGES_PER_USER", "5")


def profile(used=0, plan="free"):
    return Profile(user_id=TEST_USER.id, email=TEST_USER.email, free_images_used=used, plan=plan)


def add_profile(engine, used=0, plan="free"):
    with Session(engine) as session:
        session.add(profile(used, plan))
        session.commit()


def counter(engine, user_id=TEST_USER.id):
    with Session(engine) as session:
        return session.get(Profile, user_id).free_images_used


# --- check_free_quota (yours to write) ---

@pytest.mark.parametrize("used,count", [(0, 3), (0, 5), (2, 3), (4, 1)])
def test_runs_within_the_quota_pass(used, count):
    quota.check_free_quota(profile(used), count)


@pytest.mark.parametrize("used,count,remaining", [(4, 2, 1), (3, 3, 2), (0, 6, 5), (5, 1, 0)])
def test_runs_over_the_quota_are_refused(used, count, remaining):
    with pytest.raises(FreeQuotaError) as err:
        quota.check_free_quota(profile(used), count)
    assert (err.value.remaining, err.value.count) == (remaining, count)


def test_remaining_is_never_negative_after_the_limit_is_lowered(monkeypatch):
    monkeypatch.setenv("FREE_IMAGES_PER_USER", "3")

    with pytest.raises(FreeQuotaError) as err:
        quota.check_free_quota(profile(5), 1)
    assert err.value.remaining == 0


def test_the_limit_comes_from_railway(monkeypatch):
    monkeypatch.setenv("FREE_IMAGES_PER_USER", "2")

    quota.check_free_quota(profile(0), 2)
    with pytest.raises(FreeQuotaError):
        quota.check_free_quota(profile(0), 3)


def test_other_plans_have_no_free_quota():
    quota.check_free_quota(profile(50, plan="pro"), 3)


# --- the rest of core.quota ---

def test_default_limit_is_five(monkeypatch):
    monkeypatch.delenv("FREE_IMAGES_PER_USER")

    assert quota.free_images_limit() == 5


def test_missing_profile_is_created_without_opt_in(engine, caplog):
    with Session(engine) as session:
        made = quota.get_or_create_profile(session, TEST_USER)

        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert [r.getMessage() for r in warnings] == [
            f"Profile was missing for user {TEST_USER.id}; creating it (check the handle_new_user trigger)"
        ]
        assert TEST_USER.email not in caplog.text  # the id identifies them; the email stays out of logs

        assert (made.email, made.free_images_used, made.plan) == ("founder@example.com", 0, "free")
        assert made.marketing_opt_in is False
        assert made.onboarded_at is None  # so the welcome card asks about updates


def test_existing_profile_is_returned_without_a_warning(engine, caplog):
    add_profile(engine, used=2)

    with Session(engine) as session:
        assert quota.get_or_create_profile(session, TEST_USER).free_images_used == 2
    assert "Profile was missing" not in caplog.text


def test_saved_images_are_added_in_the_open_transaction(engine):
    add_profile(engine, used=1)

    with Session(engine) as session:
        quota.record_saved_images(session, TEST_USER.id, 2)
        session.rollback()  # nothing commits on its own
    assert counter(engine) == 1

    with Session(engine) as session:
        quota.record_saved_images(session, TEST_USER.id, 2)
        session.commit()
    assert counter(engine) == 3


def test_one_run_per_user():
    with quota.one_run_per_user(TEST_USER.id):
        with pytest.raises(RunInProgressError):
            with quota.one_run_per_user(TEST_USER.id):
                pass
        with quota.one_run_per_user(OTHER_USER_ID):  # someone else's run is fine
            pass


def test_run_lock_is_released_after_an_error():
    with pytest.raises(ValueError):
        with quota.one_run_per_user(TEST_USER.id):
            raise ValueError("boom")

    with quota.one_run_per_user(TEST_USER.id):
        pass


def test_only_one_of_two_parallel_runs_gets_the_lock():
    results, inside = [], threading.Event()
    release = threading.Event()

    def run():
        try:
            with quota.one_run_per_user(TEST_USER.id):
                inside.set()
                release.wait(2)
                results.append("ran")
        except RunInProgressError:
            results.append("refused")

    first = threading.Thread(target=run)
    first.start()
    inside.wait(2)
    run()
    release.set()
    first.join()

    assert sorted(results) == ["ran", "refused"]


# --- /creative/generate ---

def saved(engine):
    with Session(engine) as session:
        return session.exec(select(Asset).order_by(Asset.id)).all()


def test_first_run_creates_the_profile_and_counts_the_images(client, engine, mocks):
    resp = client.post("/creative/generate", json=PAYLOAD)

    assert resp.status_code == 200, resp.text
    assert resp.json()["free_images"] == {"used": 3, "limit": 5}
    assert counter(engine) == 3
    assert {a.user_id for a in saved(engine)} == {TEST_USER.id}


def test_run_bigger_than_whats_left_is_402_before_any_spend(client, engine, mocks):
    add_profile(engine, used=4)

    resp = client.post("/creative/generate", json=PAYLOAD)  # makes 3

    assert resp.status_code == 402
    body = resp.json()
    assert body["code"] == "free_quota_used"
    assert body["remaining"] == 1
    assert body["detail"] == "You have 1 free image left, and this run makes 3. Pick fewer angles."
    assert mocks.planner_calls == [] and mocks.generated == []
    assert counter(engine) == 4


def test_used_up_quota_gets_the_friendly_message(client, engine, mocks):
    add_profile(engine, used=5)

    resp = client.post("/creative/generate", json=PAYLOAD)

    assert resp.status_code == 402
    assert resp.json()["code"] == "free_quota_used"
    assert resp.json()["detail"] == "You’ve used your free images. Thanks for trying Brkeven!"
    assert resp.json()["remaining"] == 0


def test_last_free_images_can_be_used(client, engine, mocks):
    add_profile(engine, used=2)

    resp = client.post("/creative/generate", json=PAYLOAD)

    assert resp.status_code == 200
    assert counter(engine) == 5


def test_an_image_whose_upload_failed_doesnt_use_quota(client, engine, mocks):
    mocks.upload_fail["city"] = storage.StorageError("Storage upload failed: network error (ReadError).")

    resp = client.post("/creative/generate", json=PAYLOAD)

    assert resp.status_code == 200
    assert len(saved(engine)) == 3  # all three paid images are saved, for the spend caps
    assert counter(engine) == 2
    assert resp.json()["free_images"]["used"] == 2


def test_deleting_assets_doesnt_give_quota_back(client, engine, mocks):
    add_profile(engine, used=2)
    assert client.post("/creative/generate", json=PAYLOAD).status_code == 200
    with Session(engine) as session:
        session.exec(delete(Asset))
        session.commit()

    resp = client.post("/creative/generate", json=PAYLOAD)

    assert counter(engine) == 5
    assert resp.status_code == 402


def test_quota_is_checked_before_the_spend_caps(client, engine, mocks):
    add_profile(engine, used=5)
    with Session(engine) as session:
        session.add(make_asset(cost_usd=Decimal("4.99")))
        session.commit()

    assert client.post("/creative/generate", json=PAYLOAD).json()["code"] == "free_quota_used"


def test_own_spend_today_hits_the_per_user_cap(client, engine, mocks, monkeypatch):
    monkeypatch.setenv("MAX_USER_DAILY_COST_USD", "0.03")
    with Session(engine) as session:
        session.add(make_asset(user_id=TEST_USER.id, cost_usd=Decimal("0.01")))
        session.commit()

    resp = client.post("/creative/generate", json=PAYLOAD)  # ~0.028 more

    assert resp.status_code == 402
    assert resp.json()["code"] == "spend_cap_reached"
    assert resp.json()["scope"] == "user_daily"
    assert mocks.generated == []


def test_other_users_spend_doesnt_count_toward_my_cap(client, engine, mocks, monkeypatch):
    monkeypatch.setenv("MAX_USER_DAILY_COST_USD", "0.03")
    with Session(engine) as session:
        session.add(make_asset(user_id=OTHER_USER_ID, cost_usd=Decimal("0.50")))
        session.commit()

    assert client.post("/creative/generate", json=PAYLOAD).status_code == 200


def test_second_run_while_one_is_going_is_409(client, engine, mocks):
    with quota.one_run_per_user(TEST_USER.id):
        resp = client.post("/creative/generate", json=PAYLOAD)

    assert resp.status_code == 409
    assert resp.json()["code"] == "run_in_progress"
    assert mocks.planner_calls == []


def test_another_users_photo_is_refused_before_any_spend(client, engine, photo_mocks):
    other_photo = f"{OTHER_USER_ID}/f51db36f3c08442daae2a6325a563aac.jpg"

    resp = client.post("/creative/generate", json={**PAYLOAD, "product_photo_path": other_photo})

    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_product_photo"
    assert resp.json()["detail"] == "We can't find that product photo. Please upload it again."
    assert photo_mocks.signed == [] and photo_mocks.planner_calls == []


def test_photo_from_before_logins_is_refused(client, photo_mocks):
    resp = client.post("/creative/generate", json={**PAYLOAD, "product_photo_path": PHOTO.split("/")[1]})

    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_product_photo"


def test_own_photo_is_used(client, photo_mocks):
    resp = client.post("/creative/generate", json={**PAYLOAD, "product_photo_path": PHOTO})

    assert resp.status_code == 200, resp.text
    assert photo_mocks.signed == [("product-photos", PHOTO)]


# --- /me ---

def test_me_shows_the_profile_and_limit(client, engine):
    add_profile(engine, used=3)

    resp = client.get("/me")

    assert resp.status_code == 200
    assert resp.json() == {
        "email": "founder@example.com", "name": None, "plan": "free",
        "free_images_used": 3, "free_images_limit": 5, "marketing_opt_in": False, "onboarded": False,
    }


def test_me_creates_a_missing_profile(client, engine):
    assert client.get("/me").json()["free_images_used"] == 0
    assert counter(engine) == 0

import logging
import os
import threading
import uuid
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from core.auth import CurrentUser
from core.errors import FreeQuotaError, RunInProgressError
from db.models import Profile

logger = logging.getLogger(__name__)

DEFAULT_FREE_IMAGES_PER_USER = 5


def free_images_limit() -> int:
    return int(os.getenv("FREE_IMAGES_PER_USER", DEFAULT_FREE_IMAGES_PER_USER))


def get_or_create_profile(session: Session, user: CurrentUser) -> Profile:
    """The user's profile. The signup trigger makes it; this covers a user it missed (opt-in stays off)."""
    profile = session.get(Profile, user.id)
    if profile is not None:
        return profile
    # The trigger is fail-open, so a profile missing here means it failed (or predates it).
    logger.warning("Profile was missing for user %s; creating it (check the handle_new_user trigger)", user.id)
    session.add(Profile(user_id=user.id, email=user.email or ""))
    try:
        session.commit()
    except IntegrityError:  # made meanwhile by the trigger or a parallel request
        session.rollback()
    return session.get(Profile, user.id)


def check_free_quota(profile: Profile, count: int) -> None:
    """Raise FreeQuotaError before a run that would use more free images than the user has left.

    Must do:
      - Only the "free" plan has a quota: for any other plan, return None.
      - Work out how many free images are left: free_images_limit() minus
        profile.free_images_used. It must never be negative (FREE_IMAGES_PER_USER can be
        lowered in Railway after someone has already used more than the new limit).
      - If `count` (the images this run makes) is more than what's left, raise
        FreeQuotaError(remaining=<left>, count=count). The error handler picks the message,
        so don't build one here.
      - Otherwise return None.

    Hint: the 5th of 5 images is allowed, the 6th isn't; let that decide between > and >=.
    Read the limit through free_images_limit(), not os.getenv, so tests can change it.
    tests/test_quota.py has the cases: `pytest tests/test_quota.py`.
    """
    if profile.plan != "free":
        return None
    remaining = max(0, free_images_limit() - profile.free_images_used)
    if count > remaining:
        raise FreeQuotaError(remaining=remaining, count=count)
    return None


def record_saved_images(session: Session, user_id: uuid.UUID, count: int) -> None:
    """Add `count` to the user's counter inside the session's open transaction, so it commits
    with the assets. One UPDATE (not read-then-write), and nothing ever lowers the counter."""
    if count:
        session.execute(
            update(Profile).where(Profile.user_id == user_id)
            .values(free_images_used=Profile.free_images_used + count)
        )


_active_runs: set[uuid.UUID] = set()
_active_runs_lock = threading.Lock()


@contextmanager
def one_run_per_user(user_id: uuid.UUID) -> Iterator[None]:
    """Two runs at once could both pass the quota check, so a user gets one run at a time.

    In memory: right for one Railway instance. With more, this needs a database lock instead.
    """
    with _active_runs_lock:
        if user_id in _active_runs:
            raise RunInProgressError()
        _active_runs.add(user_id)
    try:
        yield
    finally:
        with _active_runs_lock:
            _active_runs.discard(user_id)

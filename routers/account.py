from fastapi import APIRouter, Depends
from sqlmodel import Session

from core import quota
from core.auth import CurrentUser, current_user
from db.database import get_session

router = APIRouter()


@router.get("/me")
def me(session: Session = Depends(get_session), user: CurrentUser = Depends(current_user)):
    """The signed-in user's profile and free images, for the header and the Create tab."""
    profile = quota.get_or_create_profile(session, user)
    return {
        "email": profile.email,
        "name": profile.name,
        "plan": profile.plan,
        "free_images_used": profile.free_images_used,
        "free_images_limit": quota.free_images_limit(),
        "marketing_opt_in": profile.marketing_opt_in,
        "onboarded": profile.onboarded_at is not None,
    }

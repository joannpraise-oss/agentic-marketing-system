import logging

import instructor.core.exceptions as instructor_exc
import openai
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.placeholders import PlaceholdersRemainError
from services.higgsfield import HiggsfieldAuthError, HiggsfieldContentFiltered, HiggsfieldError, HiggsfieldTimeout
from services.product_photo import ProductPhotoError
from services.storage import StorageError

logger = logging.getLogger(__name__)

CONTENT_FILTERED_MESSAGE = (
    "The image service's safety filter declined this image, even after a retry with safer wording. "
    "You weren't charged for it. Try rewording the brief or choosing another format."
)

DEFAULT_RETRY_AFTER = 30

SPEND_CAP_MESSAGES = {
    "run": "This run has reached its spend limit.",
    "daily": "The daily spend limit has been reached. Please try again tomorrow.",
    "user_daily": "You’ve reached today’s limit for your account. Please try again tomorrow.",
}

AUTH_MESSAGES = {
    "auth_required": "Please sign in.",
    "auth_invalid": "Your session has expired. Please sign in again.",
}


class SpendCapError(Exception):
    """A generation would push spend past a cap. `scope` is "run" or "daily"."""

    def __init__(self, scope: str):
        super().__init__(f"{scope} spend cap reached")
        self.scope = scope


class AuthError(Exception):
    """No usable login token. `code` is "auth_required" (none sent) or "auth_invalid"."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class AuthUnavailableError(Exception):
    """Supabase's signing keys couldn't be fetched, so no token can be checked."""


class FreeQuotaError(Exception):
    """A run would make more images than the user's free quota has left."""

    def __init__(self, remaining: int, count: int):
        super().__init__(f"free quota: {remaining} left, run makes {count}")
        self.remaining = remaining
        self.count = count


class RateLimitedError(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"rate limited; retry after {retry_after}s")
        self.retry_after = retry_after


class RunInProgressError(Exception):
    """The user already has a generate run going."""


def error_response(
    request: Request,
    status_code: int,
    code: str,
    detail: str,
    headers: dict[str, str] | None = None,
    **extra,
) -> JSONResponse:
    """Every error leaves the API in this one shape: detail, code, request_id."""
    request_id = getattr(request.state, "request_id", None)
    body = {"detail": detail, "code": code, "request_id": request_id, **extra}
    campaign_id = getattr(request.state, "campaign_id", None)
    if campaign_id is not None:
        body["campaign_id"] = campaign_id
    headers = dict(headers or {})
    if request_id:
        headers["X-Request-ID"] = request_id
    return JSONResponse(body, status_code=status_code, headers=headers)


def internal_error_response(request: Request) -> JSONResponse:
    return error_response(
        request, 500, "internal_error", "Something went wrong on our side. Please try again later."
    )


def _retry_after(exc: openai.APIStatusError) -> str:
    value = exc.response.headers.get("retry-after", "")
    return value if value.isdigit() else str(DEFAULT_RETRY_AFTER)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        errors = [
            {"field": ".".join(str(p) for p in e["loc"] if p != "body"), "message": e["msg"]}
            for e in exc.errors()
        ]
        return error_response(request, 400, "invalid_input", "Invalid request data.", errors=errors)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return error_response(
            request, exc.status_code, f"http_{exc.status_code}", str(exc.detail), headers=exc.headers
        )

    @app.exception_handler(SpendCapError)
    async def spend_cap(request: Request, exc: SpendCapError):
        # 402, not 429: retrying will not help until the cap (or the day) resets.
        message = SPEND_CAP_MESSAGES.get(exc.scope, SPEND_CAP_MESSAGES["daily"])
        return error_response(request, 402, "spend_cap_reached", message, scope=exc.scope)

    @app.exception_handler(AuthError)
    async def auth_error(request: Request, exc: AuthError):
        message = AUTH_MESSAGES.get(exc.code, AUTH_MESSAGES["auth_invalid"])
        return error_response(request, 401, exc.code, message, headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(AuthUnavailableError)
    async def auth_unavailable(request: Request, exc: AuthUnavailableError):
        return error_response(
            request, 503, "auth_unavailable", "Sign-in is temporarily unavailable. Please try again shortly.",
            headers={"Retry-After": str(DEFAULT_RETRY_AFTER)},
        )

    @app.exception_handler(FreeQuotaError)
    async def free_quota_used(request: Request, exc: FreeQuotaError):
        if exc.remaining == 0:
            message = "You’ve used your free images. Thanks for trying Brkeven!"
        else:
            images = "image" if exc.remaining == 1 else "images"
            message = (f"You have {exc.remaining} free {images} left, and this run makes {exc.count}. "
                       "Pick fewer angles.")
        return error_response(request, 402, "free_quota_used", message, remaining=exc.remaining)

    @app.exception_handler(RateLimitedError)
    async def rate_limited(request: Request, exc: RateLimitedError):
        return error_response(
            request, 429, "rate_limited", "Too many requests. Please wait a moment and try again.",
            headers={"Retry-After": str(exc.retry_after)},
        )

    @app.exception_handler(RunInProgressError)
    async def run_in_progress(request: Request, exc: RunInProgressError):
        return error_response(
            request, 409, "run_in_progress", "Your last run is still going. Wait for it to finish, then try again."
        )

    @app.exception_handler(ProductPhotoError)
    async def invalid_product_photo(request: Request, exc: ProductPhotoError):
        return error_response(request, 400, "invalid_product_photo", str(exc))

    @app.exception_handler(PlaceholdersRemainError)
    async def placeholders_remain(request: Request, exc: PlaceholdersRemainError):
        return error_response(
            request, 409, "needs_input",
            "Resolve everything in needs_input before approving this asset: fill in every [▢ ...] "
            "placeholder, and regenerate an image flagged label_mismatch.",
            needs_input=exc.placeholders,
        )

    # Handlers match on the exception's MRO, so the Higgsfield subclasses win over HiggsfieldError.
    @app.exception_handler(HiggsfieldContentFiltered)
    async def image_content_filtered(request: Request, exc: HiggsfieldContentFiltered):
        logger.warning("Every image was rejected by the content filter, after a safer retry (not charged)")
        return error_response(request, 422, "content_filtered", CONTENT_FILTERED_MESSAGE)

    @app.exception_handler(HiggsfieldTimeout)
    async def image_timeout(request: Request, exc: HiggsfieldTimeout):
        return error_response(request, 504, "image_timeout", "Image generation timed out. Please try again.")

    @app.exception_handler(HiggsfieldAuthError)
    async def image_auth(request: Request, exc: HiggsfieldAuthError):
        logger.critical("Higgsfield credentials problem - check HIGGSFIELD_API_KEY: %s", exc)
        return internal_error_response(request)

    @app.exception_handler(HiggsfieldError)
    async def image_provider(request: Request, exc: HiggsfieldError):
        logger.error("Image provider failed: %s", exc)
        return error_response(request, 502, "image_provider_error", "The image service failed. Please try again.")

    @app.exception_handler(StorageError)
    async def storage_error(request: Request, exc: StorageError):
        logger.error("Storage failed: %s", exc)
        return error_response(request, 502, "storage_error", "Could not store the generated file. Please try again.")

    @app.exception_handler(openai.RateLimitError)
    @app.exception_handler(openai.InternalServerError)
    async def ai_busy(request: Request, exc: openai.APIStatusError):
        logger.warning("OpenAI busy (%s): %s", type(exc).__name__, exc)
        return error_response(
            request, 503, "ai_busy", "The AI service is busy. Please retry shortly.",
            headers={"Retry-After": _retry_after(exc)},
        )

    @app.exception_handler(openai.APITimeoutError)
    async def ai_timeout(request: Request, exc: openai.APITimeoutError):
        logger.warning("OpenAI request timed out: %s", exc)
        return error_response(request, 504, "ai_timeout", "The AI service timed out. Please try again.")

    @app.exception_handler(openai.APIConnectionError)
    async def ai_connection(request: Request, exc: openai.APIConnectionError):
        logger.warning("OpenAI connection failed: %s", exc)
        return error_response(request, 502, "ai_unavailable", "Could not reach the AI service.")

    @app.exception_handler(openai.AuthenticationError)
    @app.exception_handler(openai.PermissionDeniedError)
    async def ai_auth(request: Request, exc: openai.APIStatusError):
        # Our credentials problem, not the caller's: log it loudly, say nothing specific.
        logger.critical("OpenAI credentials rejected (%s) - check OPENAI_API_KEY", type(exc).__name__)
        return internal_error_response(request)

    @app.exception_handler(openai.APIError)
    @app.exception_handler(instructor_exc.InstructorRetryException)
    async def ai_bad_response(request: Request, exc: Exception):
        logger.error("AI service returned an unusable response: %s", exc, exc_info=exc)
        return error_response(request, 502, "ai_bad_response", "The AI service returned an invalid response.")

    @app.exception_handler(SQLAlchemyError)
    async def db_error(request: Request, exc: SQLAlchemyError):
        # The request's Session is closed (and rolled back) by get_session on the way out.
        logger.error("Database error: %s", exc, exc_info=exc)
        return error_response(request, 500, "db_error", "A database error occurred. Please try again.")

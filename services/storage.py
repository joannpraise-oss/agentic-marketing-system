import logging
import os
import time
import uuid
from typing import Callable

import httpx

logger = logging.getLogger(__name__)

BUCKET = "assets"  # public: generated creatives
PRODUCT_PHOTO_BUCKET = "product-photos"  # private: customer uploads, shared only via signed URLs
SIGNED_URL_SECONDS = 600
TIMEOUT_SECONDS = 60
# Supabase recommends standard (single-request) uploads only up to 6 MB; above that, resumable (TUS).
STANDARD_UPLOAD_MAX_BYTES = 6 * 1024 * 1024
LEGACY_JWT_PREFIX = "eyJ"  # legacy service_role keys are JWTs; new keys look like sb_secret_...
MAX_LOGGED_ERROR_CHARS = 300
# Wait before each retry; retries happen only on network errors and 5xx, never on 4xx.
RETRY_DELAYS_SECONDS = (0.5, 1.5)


class StorageError(Exception):
    """Upload failed. The message never contains credentials or response bodies."""


class StorageObjectNotFound(StorageError):
    """The requested object isn't in the bucket."""


def check_supabase_url() -> None:
    """Fail fast at startup on a REST endpoint URL instead of the project URL."""
    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    if url.endswith("/rest/v1"):
        raise RuntimeError(
            "SUPABASE_URL must be the project URL (https://<ref>.supabase.co), not the /rest/v1 endpoint."
        )


def _config() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise StorageError("Supabase storage is not configured (SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY).")
    if url.endswith("/rest/v1"):
        raise StorageError("SUPABASE_URL must not end in /rest/v1.")
    return url, key


def _auth_headers(key: str) -> dict[str, str]:
    # New sb_secret_ keys go only in `apikey`; only legacy JWT keys may also be sent as a Bearer token.
    headers = {"apikey": key}
    if key.startswith(LEGACY_JWT_PREFIX):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _error_message(response: httpx.Response, key: str) -> str:
    """Supabase's own explanation: only the `error` / `message` fields, never the key."""
    try:
        body = response.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    parts = [str(body[field]) for field in ("error", "message") if body.get(field)]
    return ": ".join(parts).replace(key, "[redacted]")[:MAX_LOGGED_ERROR_CHARS]


def _is_not_found(response: httpx.Response) -> bool:
    # Supabase reports a missing object as HTTP 400 with {"error": "not_found"} in the body.
    if response.status_code == 404:
        return True
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("error") == "not_found"


def upload_asset(
    data: bytes, content_type: str, extension: str = "", *, sleep: Callable[[float], None] | None = None
) -> str:
    """Upload bytes to the public `assets` bucket and return the public URL."""
    base_url, _ = _config()
    path = f"{uuid.uuid4().hex}{'.' + extension.lstrip('.') if extension else ''}"
    _upload(BUCKET, path, data, content_type, sleep=sleep)
    return f"{base_url}/storage/v1/object/public/{BUCKET}/{path}"


def upload_product_photo(
    data: bytes, *, owner_id: str | None = None, sleep: Callable[[float], None] | None = None
) -> str:
    """Upload a prepared JPEG to the private product-photos bucket; returns its path in the bucket.

    A signed-in user's photo goes in their own folder (<user id>/<uuid>.jpg), so a run can be
    limited to its own user's photos.
    """
    name = f"{uuid.uuid4().hex}.jpg"
    path = f"{owner_id}/{name}" if owner_id else name
    _upload(PRODUCT_PHOTO_BUCKET, path, data, "image/jpeg", sleep=sleep)
    return path


def download_product_photo(path: str) -> bytes:
    """Read an object from the private product-photos bucket."""
    return _private_request("GET", PRODUCT_PHOTO_BUCKET, path, "download").content


def delete_product_photo(path: str) -> None:
    """Delete an object from the private product-photos bucket."""
    _private_request("DELETE", PRODUCT_PHOTO_BUCKET, path, "delete")


def _private_request(method: str, bucket: str, path: str, action: str) -> httpx.Response:
    base_url, key = _config()
    url_path = "authenticated/" if method == "GET" else ""
    try:
        response = httpx.request(
            method, f"{base_url}/storage/v1/object/{url_path}{bucket}/{path}",
            headers=_auth_headers(key), timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.error(
            "Storage %s of %s/%s rejected with status %s: %s", action, bucket, path, exc.response.status_code,
            _error_message(exc.response, key) or "no error message",
        )
        error = StorageObjectNotFound if _is_not_found(exc.response) else StorageError
        raise error(f"Storage {action} failed with status {exc.response.status_code}.") from None
    except httpx.HTTPError as exc:
        logger.error("Storage %s of %s/%s failed: %s", action, bucket, path, type(exc).__name__)
        raise StorageError(f"Storage {action} failed: network error.") from None
    return response


def _label_reference_path(photo_path: str) -> str:
    return f"labels/{photo_path.removesuffix('.jpg')}.txt"


def upload_label_reference(photo_path: str, text: str) -> None:
    """Save the label text read off a product photo, next to the photo in the private bucket."""
    _upload(PRODUCT_PHOTO_BUCKET, _label_reference_path(photo_path), text.encode(), "text/plain; charset=utf-8")


def download_label_reference(photo_path: str) -> str | None:
    """The saved label text for a product photo, or None if it was never read."""
    try:
        response = _private_request("GET", PRODUCT_PHOTO_BUCKET, _label_reference_path(photo_path), "download")
    except StorageObjectNotFound:
        return None
    return response.content.decode()


def create_signed_url(bucket: str, path: str, expires_in: int = SIGNED_URL_SECONDS) -> str:
    """A short-lived URL for a private object. The URL carries a token: never log it."""
    base_url, key = _config()
    try:
        response = httpx.post(
            f"{base_url}/storage/v1/object/sign/{bucket}/{path}",
            json={"expiresIn": expires_in}, headers=_auth_headers(key), timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        signed = response.json()["signedURL"]
    except httpx.HTTPStatusError as exc:
        logger.error(
            "Signing %s/%s rejected with status %s: %s", bucket, path, exc.response.status_code,
            _error_message(exc.response, key) or "no error message",
        )
        error = StorageObjectNotFound if _is_not_found(exc.response) else StorageError
        raise error(f"Could not sign the file URL (status {exc.response.status_code}).") from None
    except httpx.HTTPError as exc:
        logger.error("Signing %s/%s failed: %s", bucket, path, type(exc).__name__)
        raise StorageError("Could not sign the file URL: network error.") from None
    except (ValueError, KeyError, TypeError):
        raise StorageError("Storage returned no signed URL.") from None
    # Supabase returns a path relative to /storage/v1, e.g. "/object/sign/<bucket>/<path>?token=...".
    return f"{base_url}/storage/v1{signed}"


def _upload(
    bucket: str, path: str, data: bytes, content_type: str, *, sleep: Callable[[float], None] | None = None
) -> None:
    sleep = sleep or time.sleep
    base_url, key = _config()
    target = f"{bucket}/{path}"
    # x-upsert: if an attempt landed but its response was lost, the retry overwrites the
    # same (random, unique) path instead of failing as a duplicate.
    headers = {**_auth_headers(key), "Content-Type": content_type, "x-upsert": "true"}
    size_kb = len(data) / 1024
    if len(data) > STANDARD_UPLOAD_MAX_BYTES:
        logger.warning("Upload of %s is %.1f KB, over Supabase's 6 MB standard-upload guidance", target, size_kb)
    attempts = len(RETRY_DELAYS_SECONDS) + 1
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        try:
            response = httpx.post(
                f"{base_url}/storage/v1/object/{bucket}/{path}",
                content=data, headers=headers, timeout=TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            logger.info(
                "Uploaded %s (%.1f KB) in %.2fs (attempt %s/%s)",
                target, size_kb, time.monotonic() - started, attempt, attempts,
            )
            return
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            logger.error(
                "Storage upload of %s (%.1f KB) rejected with status %s after %.2fs (attempt %s/%s): %s",
                target, size_kb, status, time.monotonic() - started, attempt, attempts,
                _error_message(exc.response, key) or "no error message",
            )
            error = StorageError(f"Storage upload failed with status {status}.")
            if status < 500:
                raise error from None
        except httpx.HTTPError as exc:
            logger.error(
                "Storage upload of %s (%.1f KB) failed after %.2fs (attempt %s/%s): %s",
                target, size_kb, time.monotonic() - started, attempt, attempts, type(exc).__name__,
            )
            error = StorageError(f"Storage upload failed: network error ({type(exc).__name__}).")
        if attempt < attempts:
            sleep(RETRY_DELAYS_SECONDS[attempt - 1])
    raise error

"""``Idempotency-Key`` middleware — a retried mutation returns the first response, not a second effect.

The client sends a unique key per logical operation; the first request runs and
its response (status, headers, body) is cached in Redis for ``ttl_seconds``. A
repeat with the same key and the same body returns that cached response; the
same key with a different body is refused (``422 idempotency.key_reused``).
Keys are scoped to the caller's token (org + user) so tenants cannot collide.

A ``401`` is never kept: the client refreshes its session and sends the same key again, and that attempt has to run.
Nor is a ``429``: nothing was done, and the same key comes again once there is room.
Nor is a body that is not text, a downloaded file, which the stored record could not give back as it was.
"""

from __future__ import annotations

import hashlib
import json
import logging

import jwt
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from dsystem.dependencies._settings import get_jwt_secret
from dsystem.i18n import get_language, translate

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOCK_TTL = 120
_NEVER_KEPT = frozenset({401, 429})
_KEY_REUSED = "idempotency.key_reused"
_KEY_REUSED_MESSAGE = "Idempotency-Key was already used with a different payload"
_IN_PROGRESS = "idempotency.in_progress"
_IN_PROGRESS_MESSAGE = "The same request is still being processed"


def _error(request: Request, status_code: int, key: str, fallback: str) -> JSONResponse:
    """Answer in the caller's language: middleware runs before the app's handlers can translate."""
    message = translate(key, get_language(request)) or fallback
    return JSONResponse(
        status_code=status_code,
        content={"code": key, "key": key, "message": message, "params": {}, "detail": message},
    )


def _caller_scope(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return "anon"
    try:
        payload = jwt.decode(auth[7:], get_jwt_secret(), algorithms=["HS256"])
    except (jwt.PyJWTError, RuntimeError):
        return "anon"
    return f"{payload.get('org_id')}:{payload.get('user_id')}"


def _stored(response: Response, payload: bytes, body_hash: str) -> str | None:
    if response.status_code in _NEVER_KEPT or not 200 <= response.status_code < 500:
        return None
    try:
        body = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return json.dumps(
        {
            "status": "done",
            "body_hash": body_hash,
            "status_code": response.status_code,
            "headers": {k: v for k, v in response.headers.items() if k.lower() != "content-length"},
            "media_type": response.media_type,
            "body": body,
        }
    )


async def _release(redis, redis_key: str) -> None:
    try:
        await redis.delete(redis_key)
    except Exception as exc:
        logger.warning("idempotency release failed: %s", exc)


class IdempotencyMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, ttl_seconds: int = 86400, prefix: str = "idem"):
        super().__init__(app)
        self.ttl = ttl_seconds
        self.prefix = prefix

    async def dispatch(self, request: Request, call_next):
        key = request.headers.get(HEADER)
        if not key or request.method not in _METHODS:
            return await call_next(request)

        body = await request.body()
        body_hash = hashlib.sha256(body).hexdigest()
        redis_key = f"{self.prefix}:{_caller_scope(request)}:{request.method}:{request.url.path}:{key}"

        try:
            from dsystem.dependencies._settings import get_redis

            redis = await get_redis()
            cached = await redis.get(redis_key)
        except Exception as exc:
            logger.warning("idempotency lookup failed, running request: %s", exc)
            return await call_next(request)

        if cached:
            record = json.loads(cached)
            if record.get("body_hash") != body_hash:
                return _error(request, 422, _KEY_REUSED, _KEY_REUSED_MESSAGE)
            if record.get("status") == "in_progress":
                return _error(request, 409, _IN_PROGRESS, _IN_PROGRESS_MESSAGE)
            headers = dict(record.get("headers") or {})
            headers["Idempotent-Replayed"] = "true"
            return Response(
                content=record.get("body", ""),
                status_code=int(record.get("status_code", 200)),
                headers=headers,
                media_type=record.get("media_type"),
            )

        try:
            claimed = await redis.set(
                redis_key, json.dumps({"status": "in_progress", "body_hash": body_hash}), nx=True, ex=_LOCK_TTL
            )
        except Exception as exc:
            logger.warning("idempotency claim failed, running request: %s", exc)
            return await call_next(request)
        if not claimed:
            return _error(request, 409, _IN_PROGRESS, _IN_PROGRESS_MESSAGE)

        try:
            response = await call_next(request)
            payload = b"".join([chunk async for chunk in response.body_iterator])
        except Exception:
            await _release(redis, redis_key)
            raise

        record = _stored(response, payload, body_hash)
        if record is None:
            await _release(redis, redis_key)
        else:
            try:
                await redis.set(redis_key, record, ex=self.ttl)
            except Exception as exc:
                logger.warning("idempotency store failed: %s", exc)

        return Response(
            content=payload,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
        )

"""How many requests one person may make, whatever they ask for (2026-12-25).

A signed-in caller is counted by user, never by address: a whole office sits behind one address, and one busy person
there must not stop the rest. A caller without a token of ours is counted by address. Each service counts for itself,
every worker of it in the same Redis; while Redis does not answer, each worker counts on its own.

A request belongs to one bucket: a rule the service names by path (``rules``), a file made on demand (``.xlsx``,
``.pdf``), or everything else. A bucket may hold several windows ("600/minute;6000/hour"), and all of them have to have
room. A refused request is not counted, so a client that never stops still gets its share and no more.

The limits come from the environment (``RATE_LIMIT_*``). Install it inside CORS, so the browser may read the answer,
and outside ``IdempotencyMiddleware``, so a refusal is never kept as the answer to a key.
"""

from __future__ import annotations

import hmac
import logging
import math
import time

import jwt
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from dsystem.dependencies._settings import get_jwt_secret
from dsystem.dependencies.service_auth import get_service_secret
from dsystem.i18n import get_language, translate
from dsystem.rate_counter import RateCounter, Ticket, Window, parse_windows
from dsystem.utils.client_address import client_address

logger = logging.getLogger(__name__)

_KEY = "common.too_many_requests"
_MESSAGE = "Too many requests. Try again in {retry_after} s"
_FILES = (".xlsx", ".pdf")
_LOG_EVERY_SECONDS = 60


class RateLimitSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_USER: str = "600/minute;6000/hour"
    RATE_LIMIT_ADDRESS: str = "300/minute;3000/hour"
    RATE_LIMIT_FILES: str = "30/minute;300/hour"


settings = RateLimitSettings()


def caller_key(request: Request) -> str:
    """``user:<id>`` for a token we signed, ``address:<ip>`` for anyone else.

    An expired token still names its owner: a tab left open all night is that person, not the office's address.
    """
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        try:
            payload = jwt.decode(
                token, get_jwt_secret(), algorithms=["HS256"], options={"verify_exp": False, "verify_aud": False}
            )
        except (jwt.PyJWTError, RuntimeError):
            payload = {}
        person = payload.get("user_id") or payload.get("sub")
        if person:
            return f"user:{person}"
    return f"address:{client_address(request) or 'unknown'}"


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp, *, service: str, rules: tuple[tuple[str, str], ...] = ()):
        self.app = app
        self.service = service
        self._rules = tuple((prefix, parse_windows(value)) for prefix, value in rules)
        self._user = parse_windows(settings.RATE_LIMIT_USER)
        self._address = parse_windows(settings.RATE_LIMIT_ADDRESS)
        self._files = parse_windows(settings.RATE_LIMIT_FILES)
        self._counter = RateCounter(f"rate:{service}")
        self._logged: dict[str, float] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not settings.RATE_LIMIT_ENABLED:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if self._is_service(request):
            await self.app(scope, receive, send)
            return
        caller = caller_key(request)
        bucket, windows = self._bucket(self._path(scope), caller)
        ticket = await self._counter.take(f"{bucket}:{caller}", windows)
        if ticket.refused_by is None:
            await self.app(scope, receive, send)
            return
        self._log(bucket, caller, ticket.refused_by)
        await self._answer(request, caller, ticket)(scope, receive, send)

    @staticmethod
    def _path(scope: Scope) -> str:
        """The path the routes match on. The proxy strips the service's name, and ``root_path`` strips it once more."""
        path, root = scope["path"], scope.get("root_path", "")
        return path[len(root) :] if root and path.startswith(f"{root}/") else path

    @staticmethod
    def _is_service(request: Request) -> bool:
        secret, sent = get_service_secret(), request.headers.get("x-service-secret")
        return bool(secret and sent) and hmac.compare_digest(sent.encode(), secret.encode())

    def _bucket(self, path: str, caller: str) -> tuple[str, tuple[Window, ...]]:
        for prefix, windows in self._rules:
            if path.startswith(prefix):
                return prefix, windows
        if path.endswith(_FILES):
            return "files", self._files
        return "all", self._user if caller.startswith("user:") else self._address

    def _log(self, bucket: str, caller: str, window: Window) -> None:
        now = time.monotonic()
        name = f"{bucket}:{caller}"
        if now - self._logged.get(name, -math.inf) < _LOG_EVERY_SECONDS:
            return
        if len(self._logged) > 1000:
            self._logged.clear()
        self._logged[name] = now
        logger.warning(
            "rate limit: %s refused in %s at %s, over %s in %ss",
            caller,
            self.service,
            bucket,
            window.limit,
            window.seconds,
        )

    @staticmethod
    def _answer(request: Request, caller: str, ticket: Ticket) -> JSONResponse:
        params = {
            "retry_after": ticket.retry_after,
            "scope": caller.partition(":")[0],
            "limit": ticket.refused_by.limit,
            "window_seconds": ticket.refused_by.seconds,
        }
        message = translate(_KEY, get_language(request), params) or _MESSAGE.format(**params)
        return JSONResponse(
            status_code=429,
            content={"code": _KEY, "key": _KEY, "message": message, "params": params, "detail": message},
            headers={"Retry-After": str(ticket.retry_after)},
        )

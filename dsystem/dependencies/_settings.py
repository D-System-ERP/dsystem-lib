import os

_jwt_secret: str | None = None
_redis_url: str | None = None
_redis_client = None

_MAX_CONNECTIONS = 50
_TIMEOUT_SECONDS = 5


def set_jwt_secret(secret: str):
    global _jwt_secret
    _jwt_secret = secret


def get_jwt_secret() -> str:
    secret = _jwt_secret or os.environ.get("JWT_SECRET_KEY")
    if not secret:
        raise RuntimeError("JWT secret is not configured: call set_jwt_secret() or set JWT_SECRET_KEY")
    return secret


def set_redis_url(url: str):
    global _redis_url, _redis_client
    _redis_url = url
    _redis_client = None


def _get_redis_url() -> str:
    return _redis_url or os.environ.get("REDIS_URL", "redis://localhost:6379/0")


async def get_redis():
    """The process's one client. A caller past the last connection waits for one instead of failing: the token checks
    read a failure as "nothing revoked", so a burst of requests let a revoked session through."""
    global _redis_client
    if _redis_client is None:
        import redis.asyncio as aioredis

        pool = aioredis.BlockingConnectionPool.from_url(
            _get_redis_url(),
            decode_responses=True,
            max_connections=_MAX_CONNECTIONS,
            timeout=_TIMEOUT_SECONDS,
            socket_connect_timeout=_TIMEOUT_SECONDS,
        )
        _redis_client = aioredis.Redis(connection_pool=pool)
    return _redis_client

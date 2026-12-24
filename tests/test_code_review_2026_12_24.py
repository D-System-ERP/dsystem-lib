"""The code review of 2026-12-24: a save refused with ``401`` runs again after the refresh, a session closed from
another device loses its access token at once, a markup file is refused whatever hides its first letters."""

from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException, Response, UploadFile
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import DBAPIError, IntegrityError
from starlette.datastructures import Headers

from dsystem.dependencies import _settings, auth
from dsystem.dependencies import upload as upload_module
from dsystem.dependencies.upload import PERMISSIVE_EXACT, PERMISSIVE_PREFIXES, upload_to_storage
from dsystem.exceptions import NotFoundException
from dsystem.files import require_own_file
from dsystem.handlers import register_handlers
from dsystem.middleware.idempotency import IdempotencyMiddleware
from tests.test_idempotency import FakeRedis


def _app(monkeypatch, fake) -> FastAPI:
    async def _get_redis():
        return fake

    monkeypatch.setattr(_settings, "get_redis", _get_redis)
    app = FastAPI()
    app.add_middleware(IdempotencyMiddleware)
    app.state.calls = 0

    @app.post("/save")
    async def save():
        app.state.calls += 1
        if app.state.calls == 1:
            raise HTTPException(401, {"code": "token_stale"})
        return {"saved": True}

    @app.post("/crash")
    async def crash():
        app.state.calls += 1
        raise RuntimeError("boom")

    @app.post("/export")
    async def export():
        return Response(b"PK\x03\x04\xff\xfe\x00", media_type="application/zip")

    return app


async def _post(app: FastAPI, path: str):
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.post(path, headers={"Idempotency-Key": "k"})


@pytest.mark.asyncio
async def test_a_save_refused_for_its_token_runs_again_after_the_refresh(monkeypatch):
    app = _app(monkeypatch, FakeRedis())
    assert (await _post(app, "/save")).status_code == 401
    again = await _post(app, "/save")
    assert (again.status_code, again.json()) == (200, {"saved": True})
    replayed = await _post(app, "/save")
    assert replayed.headers["Idempotent-Replayed"] == "true" and app.state.calls == 2


@pytest.mark.asyncio
async def test_a_crash_and_a_file_leave_nothing_under_the_key(monkeypatch):
    fake = FakeRedis()
    app = _app(monkeypatch, fake)
    await _post(app, "/crash")
    await _post(app, "/crash")
    assert app.state.calls == 2 and fake.store == {}
    first, second = await _post(app, "/export"), await _post(app, "/export")
    assert first.content == second.content == b"PK\x03\x04\xff\xfe\x00" and fake.store == {}


@pytest.mark.asyncio
async def test_a_redis_that_fails_on_the_claim_lets_the_request_run(monkeypatch):
    class Failing(FakeRedis):
        async def set(self, *args, **kwargs):
            raise ConnectionError("down")

    app = _app(monkeypatch, Failing())
    app.state.calls = 1
    assert (await _post(app, "/save")).status_code == 200


class FakePipeline:
    def __init__(self, store: dict):
        self.store, self.answers = store, []

    def get(self, key):
        self.answers.append(self.store.get(key))

    def exists(self, key):
        self.answers.append(int(key in self.store))

    def zcard(self, key):
        self.answers.append(0)

    def zscore(self, key, member):
        self.answers.append(None)

    async def execute(self):
        return self.answers


@pytest.mark.asyncio
@pytest.mark.parametrize("check_role", [True, False])
async def test_a_closed_sessions_token_is_refused(monkeypatch, check_role):
    store: dict[str, str] = {}

    async def _get_redis():
        return SimpleNamespace(pipeline=lambda transaction: FakePipeline(store))

    monkeypatch.setattr(_settings, "get_redis", _get_redis)
    user = SimpleNamespace(
        user_id=uuid4(),
        session_id="s1",
        role_id=uuid4() if check_role else None,
        role_version=3,
        is_superuser=False,
    )
    store[auth.role_version_key(user.role_id)] = "3"
    await auth._enforce_token_state(user, 100)
    store[auth.closed_session_key("s2")] = "1"
    await auth._enforce_token_state(user, 100)
    store[auth.closed_session_key("s1")] = "1"
    with pytest.raises(HTTPException) as refused:
        await auth._enforce_token_state(user, 100)
    assert refused.value.detail["code"] == "token_revoked"


@pytest.mark.asyncio
async def test_a_caller_past_the_last_redis_connection_waits(monkeypatch):
    monkeypatch.setattr(_settings, "_redis_client", None)
    client = await _settings.get_redis()
    pool = client.connection_pool
    monkeypatch.setattr(_settings, "_redis_client", None)
    assert type(pool).__name__ == "BlockingConnectionPool" and pool.timeout == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw", "declared"),
    [
        (b"\xef\xbb\xbf<svg onload=alert(1)>", "image/png"),
        ("\ufeff<html>".encode("utf-16-le"), "text/plain"),
        (b"  <svg/>", "text/csv"),
        (b"no markup at first sight <svg/>", "image/svg+xml"),
    ],
)
async def test_markup_is_refused_whatever_hides_it(raw, declared):
    file = UploadFile(BytesIO(raw), filename="a.png", headers=Headers({"content-type": declared}))
    with pytest.raises(HTTPException) as refused:
        await upload_to_storage(
            file,
            path_builder=lambda safe, _type: safe,
            allowed_exact=PERMISSIVE_EXACT,
            allowed_prefixes=PERMISSIVE_PREFIXES,
        )
    assert refused.value.status_code == 415


@pytest.mark.asyncio
async def test_a_text_file_with_a_byte_order_mark_is_taken(monkeypatch):
    monkeypatch.setattr(upload_module, "upload_bytes", lambda path, raw, content_type: path)
    file = UploadFile(BytesIO(b"\xef\xbb\xbfa;b\n1;2"), filename="a.csv", headers=Headers({"content-type": "text/csv"}))
    result = await upload_to_storage(file, path_builder=lambda safe, _type: safe, allowed_exact=PERMISSIVE_EXACT)
    assert result.mime_type == "text/csv"


@pytest.mark.asyncio
async def test_a_file_of_another_organization_is_not_found():
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

    class Base(DeclarativeBase):
        pass

    class File(Base):
        __tablename__ = "files"
        id: Mapped[int] = mapped_column(primary_key=True)
        organization_id: Mapped[int]

    asked = []

    class Session:
        async def scalar(self, statement):
            asked.append(str(statement))
            return None

    await require_own_file(Session(), File, uuid4(), None)
    assert asked == []
    with pytest.raises(NotFoundException) as refused:
        await require_own_file(Session(), File, uuid4(), uuid4())
    assert refused.value.code == "file.not_found" and "organization_id" in asked[0]


class _DriverError(Exception):
    def __init__(self, sqlstate: str, **fields):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate
        self.__dict__.update(fields)


def _database_app(error: Exception) -> FastAPI:
    app = FastAPI()
    register_handlers(app)

    @app.api_route("/rows", methods=["GET", "PATCH"])
    async def rows() -> dict:
        raise error

    return app


@pytest.mark.parametrize(
    ("error", "method", "expected"),
    [
        (
            IntegrityError("UPDATE", {}, _DriverError("23502", column_name="name")),
            "PATCH",
            (422, "validation.field_required", {"field": "name"}),
        ),
        (DBAPIError("UPDATE", {}, _DriverError("22003")), "PATCH", (422, "common.value_out_of_range", {})),
        (DBAPIError("UPDATE", {}, _DriverError("22001")), "PATCH", (422, "common.value_out_of_range", {})),
        (DBAPIError("SELECT", {}, _DriverError("22003")), "GET", (500, "common.internal_error", {})),
        (DBAPIError("UPDATE", {}, _DriverError("22012")), "PATCH", (500, "common.internal_error", {})),
    ],
)
@pytest.mark.asyncio
async def test_a_value_the_column_cannot_hold_is_the_callers_422(error, method, expected):
    transport = ASGITransport(app=_database_app(error), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.request(method, "/rows")

    body = response.json()
    assert (response.status_code, body["key"], body["params"]) == expected

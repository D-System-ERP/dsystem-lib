"""Requests are counted by person, or by address when nobody is signed in — and nobody else pays for a loop."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from dsystem import rate_counter
from dsystem.dependencies import _settings
from dsystem.dependencies.service_auth import set_service_secret
from dsystem.middleware import IdempotencyMiddleware, RateLimitMiddleware, rate_limit
from dsystem.rate_counter import RateCounter, Window, _wait, parse_windows

SECRET = "rate-limit-secret"
ORIGIN = "https://demo.dsystem.uz"


class FakePipeline:
    def __init__(self, redis):
        self.redis, self.calls = redis, []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, args))

    async def execute(self):
        if self.redis.down:
            raise ConnectionError("redis is away")
        return [getattr(self.redis, f"do_{name}")(*args) for name, args in self.calls]


class FakeRedis:
    def __init__(self):
        self.counts, self.ttl, self.store, self.down = {}, {}, {}, False

    def pipeline(self, transaction=False):
        return FakePipeline(self)

    def do_get(self, key):
        return self.counts.get(key)

    def do_incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def do_decr(self, key):
        self.counts[key] -= 1
        return self.counts[key]

    def do_expire(self, key, seconds):
        self.ttl[key] = seconds

    def do_delete(self, *keys):
        for key in keys:
            self.counts.pop(key, None)

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1_800_000_000.0

        def time(self):
            return self.now

        monotonic = time

    clock = Clock()
    monkeypatch.setattr(rate_limit, "time", clock)
    monkeypatch.setattr(rate_counter, "time", clock)
    return clock


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()

    async def _get_redis():
        return fake

    monkeypatch.setattr(_settings, "get_redis", _get_redis)
    return fake


@pytest.fixture
def build(monkeypatch, redis, clock):
    monkeypatch.setattr(_settings, "_jwt_secret", SECRET)
    monkeypatch.setattr(rate_limit.settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(rate_limit.settings, "RATE_LIMIT_USER", "5/minute;8/hour")
    monkeypatch.setattr(rate_limit.settings, "RATE_LIMIT_ADDRESS", "3/minute")
    monkeypatch.setattr(rate_limit.settings, "RATE_LIMIT_FILES", "2/minute")

    def _build(**kwargs):
        app = FastAPI(root_path="/crm")
        app.state.ran = 0

        @app.api_route("/{path:path}", methods=["GET", "POST"])
        async def anything(path: str):
            app.state.ran += 1
            return {"path": path}

        app.add_middleware(IdempotencyMiddleware)
        app.add_middleware(RateLimitMiddleware, service="crm", **kwargs)
        app.add_middleware(CORSMiddleware, allow_origins=[ORIGIN], allow_methods=["*"], allow_headers=["*"])
        return app

    yield _build
    set_service_secret("")


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def _token(user_id="u1", secret=SECRET, minutes=30, **claims) -> dict:
    payload = {"user_id": user_id, "exp": datetime.now(timezone.utc) + timedelta(minutes=minutes), **claims}
    return {"Authorization": f"Bearer {jwt.encode(payload, secret, algorithm='HS256')}"}


async def _statuses(client, times, path="/api/v1/partners", **kwargs) -> list[int]:
    return [(await client.get(path, **kwargs)).status_code for _ in range(times)]


async def test_a_person_over_the_limit_is_refused_and_a_colleague_at_the_same_address_is_not(build):
    app = build()
    office = {"X-Forwarded-For": "84.54.1.1"}
    async with _client(app) as client:
        looping = await _statuses(client, 7, headers=_token("u1") | office)
        colleague = await _statuses(client, 5, headers=_token("u2") | office)
        signing_in = await _statuses(client, 1, headers=office)

    assert looping == [200] * 5 + [429] * 2
    assert colleague == [200] * 5 and signing_in == [200]
    assert app.state.ran == 11


async def test_two_sessions_of_one_person_share_the_limit(build):
    async with _client(build()) as client:
        first = await _statuses(client, 3, headers=_token("u1", sid="a"))
        second = await _statuses(client, 3, headers=_token("u1", sid="b"))

    assert first + second == [200] * 5 + [429]


async def test_the_refusal_says_when_to_come_back_in_the_callers_language_and_the_browser_may_read_it(build):
    async with _client(build()) as client:
        await _statuses(client, 5, headers=_token())
        refused = await client.get("/api/v1/partners", headers=_token() | {"Origin": ORIGIN})

    body = refused.json()
    assert refused.status_code == 429
    assert refused.headers["access-control-allow-origin"] == ORIGIN
    assert refused.headers["retry-after"] == str(body["params"]["retry_after"])
    assert body["code"] == body["key"] == "common.too_many_requests"
    assert body["params"]["scope"] == "user" and body["params"]["limit"] == 5 and body["params"]["window_seconds"] == 60
    assert 1 <= body["params"]["retry_after"] <= 120


async def test_waiting_as_told_is_enough(build, clock):
    async with _client(build()) as client:
        await _statuses(client, 5, headers=_token())
        refused = await client.get("/api/v1/partners", headers=_token())
        clock.now += refused.json()["params"]["retry_after"]
        assert await _statuses(client, 1, headers=_token()) == [200]


async def test_the_longer_window_stops_a_loop_that_stays_under_the_shorter_one(build, clock):
    statuses = []
    async with _client(build()) as client:
        for _ in range(4):
            statuses += await _statuses(client, 4, headers=_token())
            clock.now += 120
        refused = await client.get("/api/v1/partners", headers=_token())

    assert statuses == [200] * 8 + [429] * 8
    assert refused.json()["params"]["window_seconds"] == 3600


async def test_refused_requests_are_not_counted(build, redis):
    async with _client(build()) as client:
        await _statuses(client, 50, headers=_token())

    assert sorted(redis.counts.values()) == [5, 5]
    assert set(redis.ttl.values()) == {121, 7201}


async def test_an_address_written_by_the_caller_does_not_make_somebody_new(build):
    async with _client(build()) as client:
        statuses = [
            (await client.get("/x", headers={"X-Forwarded-For": f"10.0.0.{i}, 84.54.1.1"})).status_code
            for i in range(5)
        ]

    assert statuses == [200] * 3 + [429] * 2


async def test_a_token_signed_by_another_is_counted_by_address(build):
    async with _client(build()) as client:
        statuses = [
            (await client.get("/x", headers=_token(f"made-up-{i}", secret="not-ours"))).status_code for i in range(5)
        ]

    assert statuses == [200] * 3 + [429] * 2


async def test_an_expired_token_is_still_its_owner(build):
    async with _client(build()) as client:
        statuses = await _statuses(client, 6, headers=_token(minutes=-600))

    assert statuses == [200] * 5 + [429]


async def test_a_panel_token_is_counted_by_its_subject(build):
    async with _client(build()) as client:
        headers = _token(None, sub="root", aud="platform")
        assert await _statuses(client, 6, headers=headers) == [200] * 5 + [429]


async def test_a_named_path_and_a_file_have_their_own_room(build):
    async with _client(build(rules=(("/api/v1/push/", "1/minute"),))) as client:
        push = await _statuses(client, 3, path="/api/v1/push/config", headers=_token())
        doubled = await _statuses(client, 1, path="/crm/api/v1/push/subscriptions", headers=_token())
        report = await _statuses(client, 3, path="/api/v1/reports/documents.xlsx", headers=_token())
        rest = await _statuses(client, 5, headers=_token())

    assert push == [200, 429, 429] and doubled == [429]
    assert report == [200, 200, 429]
    assert rest == [200] * 5


async def test_a_service_of_ours_is_never_limited_and_a_guessed_secret_is(build):
    set_service_secret("internal")
    async with _client(build()) as client:
        ours = await _statuses(client, 20, path="/api/internal/users", headers={"X-Service-Secret": "internal"})
        guessed = await _statuses(client, 4, path="/api/internal/users", headers={"X-Service-Secret": "guess"})

    assert ours == [200] * 20
    assert guessed == [200] * 3 + [429]


async def test_preflights_are_free(build):
    async with _client(build()) as client:
        headers = {"Origin": ORIGIN, "Access-Control-Request-Method": "GET"}
        preflights = [(await client.options("/x", headers=headers)).status_code for _ in range(10)]
        assert preflights == [200] * 10
        assert await _statuses(client, 3) == [200] * 3


async def test_with_redis_away_the_worker_counts_on_its_own_and_goes_back(build, redis, clock, caplog):
    redis.down = True
    async with _client(build()) as client:
        with caplog.at_level(logging.WARNING, logger=rate_counter.__name__):
            away = await _statuses(client, 7, headers=_token())
        redis.down = False
        clock.now += 6
        back = await _statuses(client, 6, headers=_token())

    assert away == [200] * 5 + [429] * 2
    assert sum("Redis does not answer" in line for line in caplog.messages) == 1
    assert back == [200] * 5 + [429]


async def test_a_refusal_is_not_kept_as_the_answer_to_its_key(build, clock):
    app = build()
    headers = _token() | {"Idempotency-Key": "k1"}
    async with _client(app) as client:
        await _statuses(client, 5, headers=_token())
        refused = await client.post("/api/v1/partners", json={}, headers=headers)
        clock.now += refused.json()["params"]["retry_after"]
        repeated = await client.post("/api/v1/partners", json={}, headers=headers)

    assert (refused.status_code, repeated.status_code) == (429, 200)
    assert "Idempotent-Replayed" not in repeated.headers


async def test_a_refusal_of_the_services_own_is_not_kept_either(build):
    app = FastAPI()
    answers = [429, 200]

    @app.post("/login")
    async def login():
        return JSONResponse({}, status_code=answers.pop(0))

    app.add_middleware(IdempotencyMiddleware)
    async with _client(app) as client:
        statuses = [(await client.post("/login", headers={"Idempotency-Key": "k"})).status_code for _ in range(2)]

    assert statuses == [429, 200]


async def test_a_loop_is_logged_once_a_minute(build, caplog, clock):
    async with _client(build()) as client:
        with caplog.at_level(logging.WARNING, logger=rate_limit.__name__):
            await _statuses(client, 40, headers=_token("u9"))
    assert [line for line in caplog.messages if "refused" in line] == [
        "rate limit: user:u9 refused in crm at all, over 5 in 60s"
    ]


async def test_switched_off_it_lets_everything_through(build, monkeypatch):
    app = build()
    monkeypatch.setattr(rate_limit.settings, "RATE_LIMIT_ENABLED", False)
    async with _client(app) as client:
        assert await _statuses(client, 20) == [200] * 20


def test_the_wait_is_never_too_short():
    window = Window(10, 60)
    for elapsed in (0.0, 13.7, 59.9):
        for previous in range(0, 11):
            for current in range(0, 11):
                wait = _wait(window, elapsed, previous, current)
                if wait == 0:
                    continue
                moment = elapsed + wait
                if moment < 60:
                    assert _wait(window, moment, previous, current) == 0
                elif moment < 120:
                    assert _wait(window, moment - 60, current, 0) == 0


@pytest.mark.parametrize("value", ["", "ten/minute", "0/minute", "10/week", "10", "10/0minutes"])
def test_a_limit_that_cannot_be_read_stops_the_service(value):
    with pytest.raises(ValueError):
        parse_windows(value)


def test_several_windows_are_read():
    assert parse_windows("600/minute; 6000/hour") == (Window(600, 60), Window(6000, 3600))
    assert parse_windows("5/15minutes") == (Window(5, 900),)


@pytest.mark.parametrize("down", [False, True])
async def test_attempts_sent_together_do_not_all_pass_and_a_success_wipes_the_slate(redis, clock, down):
    redis.down = down
    counter, five = RateCounter("sign-in"), parse_windows("5/15minutes")

    together = await asyncio.gather(*(counter.take("who", five) for _ in range(20)))
    passed = [ticket for ticket in together if ticket.refused_by is None]
    after = await counter.take("who", five)
    await counter.give_back(passed[0])
    freed = await counter.take("who", five)
    await counter.forget(freed)
    fresh = [(await counter.take("who", five)).refused_by for _ in range(6)]

    assert len(passed) == 5
    assert after.refused_by == Window(5, 900) and after.retry_after > 0
    assert freed.refused_by is None
    assert fresh == [None] * 5 + [Window(5, 900)]

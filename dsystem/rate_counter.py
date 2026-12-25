"""Counts how often something happens inside a moving window — requests of a person, failed sign-ins (2026-12-25).

Counted on arrival, before the work is done, so a hundred attempts sent at the same moment cannot all pass a check none
of them has failed yet. What should not have counted is given back (``give_back``), and a success may wipe the slate
(``forget``). The counts live in Redis, shared by every worker; while Redis does not answer, each worker keeps its own.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
_LIMIT = re.compile(r"([1-9]\d*)/([1-9]\d*)?\s*(second|minute|hour|day)s?")
_REDIS_TIMEOUT_SECONDS = 0.5
_REDIS_PAUSE_SECONDS = 5.0
_LOCAL_KEYS = 50_000


@dataclass(frozen=True)
class Window:
    limit: int
    seconds: int


@dataclass(frozen=True)
class Slot:
    current: str
    previous: str
    seconds: int


@dataclass(frozen=True)
class Ticket:
    slots: tuple[Slot, ...]
    in_redis: bool
    refused_by: Window | None = None
    retry_after: int = 0


def parse_windows(value: str) -> tuple[Window, ...]:
    """``"600/minute;6000/hour"`` or ``"5/15minutes"``; a limit that cannot be read stops the service at start."""
    windows = []
    for part in value.split(";"):
        match = _LIMIT.fullmatch(part.strip())
        if match is None:
            raise ValueError(f"not a rate limit: {value!r}")
        limit, times, unit = match.groups()
        windows.append(Window(int(limit), int(times or 1) * _UNITS[unit]))
    return tuple(windows)


def _wait(window: Window, elapsed: float, previous: int, current: int) -> int:
    """Whole seconds until one more fits; 0 when it fits now.

    The window before counts for the part of it that is still inside the moving one, so a full window right before the
    turn and another right after it do not add up to twice the limit.
    """
    left = 1 - elapsed / window.seconds
    room = window.limit - 1
    if previous * left + current <= room:
        return 0
    if current <= room:
        seconds = (left - (room - current) / previous) * window.seconds
    else:
        seconds = (left + 1 - room / current) * window.seconds
    return max(1, math.ceil(seconds))


class _LocalCounts:
    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    def take(self, slots: tuple[Slot, ...]) -> list[tuple[int, int]]:
        if len(self._counts) > _LOCAL_KEYS:
            self._counts.clear()
        taken = []
        for slot in slots:
            before = self._counts.get(slot.current, 0)
            self._counts[slot.current] = before + 1
            taken.append((self._counts.get(slot.previous, 0), before))
        return taken

    def give_back(self, slots: tuple[Slot, ...]) -> None:
        for slot in slots:
            self._counts[slot.current] = max(0, self._counts.get(slot.current, 0) - 1)

    def forget(self, slots: tuple[Slot, ...]) -> None:
        for slot in slots:
            self._counts.pop(slot.current, None)
            self._counts.pop(slot.previous, None)


async def _pipeline():
    from dsystem.dependencies._settings import get_redis

    return (await get_redis()).pipeline(transaction=False)


async def _take(slots: tuple[Slot, ...]) -> list[tuple[int, int]]:
    pipe = await _pipeline()
    for slot in slots:
        pipe.get(slot.previous)
        pipe.incr(slot.current)
        pipe.expire(slot.current, slot.seconds * 2 + 1)
    answers = await pipe.execute()
    return [(int(answers[i] or 0), int(answers[i + 1]) - 1) for i in range(0, len(answers), 3)]


async def _give_back(slots: tuple[Slot, ...]) -> None:
    pipe = await _pipeline()
    for slot in slots:
        pipe.decr(slot.current)
        pipe.expire(slot.current, slot.seconds * 2 + 1)
    await pipe.execute()


async def _forget(slots: tuple[Slot, ...]) -> None:
    pipe = await _pipeline()
    for slot in slots:
        pipe.delete(slot.current, slot.previous)
    await pipe.execute()


class RateCounter:
    def __init__(self, prefix: str):
        self.prefix = prefix
        self._local = _LocalCounts()
        self._redis_away_until = 0.0

    async def take(self, key: str, windows: tuple[Window, ...]) -> Ticket:
        """Count one more. A ticket with ``refused_by`` was over the limit, and was not counted."""
        now = time.time()
        slots = tuple(self._slot(key, window, now) for window in windows)
        in_redis, counts = await self._count(slots)
        waits = [
            (_wait(window, now % window.seconds, previous, current), window)
            for window, (previous, current) in zip(windows, counts, strict=True)
        ]
        retry_after, window = max(waits, key=lambda item: item[0])
        ticket = Ticket(slots, in_redis)
        if retry_after == 0:
            return ticket
        await self.give_back(ticket)
        return Ticket(slots, in_redis, window, retry_after)

    async def give_back(self, ticket: Ticket) -> None:
        """Take this one off the count again."""
        await self._undo(ticket, _give_back, self._local.give_back)

    async def forget(self, ticket: Ticket) -> None:
        """Start the count of this key from nothing."""
        await self._undo(ticket, _forget, self._local.forget)

    def _slot(self, key: str, window: Window, now: float) -> Slot:
        turn = int(now // window.seconds)
        name = f"{self.prefix}:{key}:{window.seconds}"
        return Slot(f"{name}:{turn}", f"{name}:{turn - 1}", window.seconds)

    async def _count(self, slots: tuple[Slot, ...]) -> tuple[bool, list[tuple[int, int]]]:
        if time.monotonic() >= self._redis_away_until:
            try:
                return True, await asyncio.wait_for(_take(slots), _REDIS_TIMEOUT_SECONDS)
            except Exception as exc:
                self._redis_away(exc)
        return False, self._local.take(slots)

    async def _undo(self, ticket: Ticket, in_redis, locally) -> None:
        if not ticket.in_redis:
            locally(ticket.slots)
            return
        try:
            await asyncio.wait_for(in_redis(ticket.slots), _REDIS_TIMEOUT_SECONDS)
        except Exception as exc:
            self._redis_away(exc)

    def _redis_away(self, exc: Exception) -> None:
        self._redis_away_until = time.monotonic() + _REDIS_PAUSE_SECONDS
        logger.warning("rate limit: Redis does not answer, this worker counts on its own: %r", exc)

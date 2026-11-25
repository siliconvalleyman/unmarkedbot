import asyncio
import contextlib
from contextlib import asynccontextmanager
from time import time
from uuid import uuid4

from redis.asyncio import BlockingConnectionPool, Redis
from redis.exceptions import RedisError

from unmarked.errors import Code, Failure

READY = "unmarked:queue:ready"
RESERVATIONS = "unmarked:queue:reservations"
DELAYED = "unmarked:queue:delayed"


class Queue:
    def __init__(self, url: str, max_connections: int = 72):
        self.redis = Redis.from_pool(
            BlockingConnectionPool.from_url(
                url,
                max_connections=max_connections,
                timeout=4,
                decode_responses=True,
                socket_connect_timeout=4,
                socket_timeout=8,
            )
        )

    async def publish(self, job_id: str, ready_at: float | None = None) -> None:
        await self.redis.zadd(READY, {job_id: time() if ready_at is None else ready_at}, nx=True)

    async def schedule(self, job_id: str, ready_at: float) -> None:
        await self.redis.zadd(DELAYED, {job_id: ready_at})

    async def discard(self, job_ids: list[str]) -> None:
        if job_ids:
            async with self.redis.pipeline() as commands:
                for key in (READY, DELAYED):
                    commands.zrem(key, *job_ids)
                await commands.execute()

    async def promote_due(self) -> None:
        await self.redis.eval(
            """
            local clock = redis.call('TIME')
            local now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000
            local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now, 'WITHSCORES', 'LIMIT', 0, 128)
            for i = 1, #due, 2 do
                redis.call('ZADD', KEYS[2], 'NX', due[i + 1], due[i])
                redis.call('ZREM', KEYS[1], due[i])
            end
            """,
            2,
            DELAYED,
            READY,
        )

    async def publish_batch(self, jobs: dict[str, float]) -> None:
        if jobs:
            await self.redis.zadd(READY, jobs, nx=True)

    @asynccontextmanager
    async def admission(self, limit: int, *, cached_key: str | None = None):
        reservation = uuid4().hex
        admitted = await self.redis.eval(
            """
            local clock = redis.call('TIME')
            local now = tonumber(clock[1])
            redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now)
            local pending = redis.call('ZCARD', KEYS[1]) + redis.call('ZCARD', KEYS[2])
                            + redis.call('ZCARD', KEYS[3])
            if pending >= tonumber(ARGV[1]) then return 0 end
            redis.call('ZADD', KEYS[3], now + 120, ARGV[2])
            redis.call('EXPIRE', KEYS[3], 121)
            if KEYS[4] and redis.call('EXISTS', KEYS[4]) == 1 then return 2 end
            return 1
            """,
            4 if cached_key else 3,
            READY,
            DELAYED,
            RESERVATIONS,
            *([cached_key] if cached_key else []),
            limit,
            reservation,
        )
        if not admitted:
            raise Failure(Code.BUSY)
        try:
            yield admitted == 2
        finally:
            with contextlib.suppress(RedisError, OSError, TimeoutError):
                await self.redis.zrem(RESERVATIONS, reservation)

    async def pace_media(self, namespace: str, rate: int, count: int = 1) -> None:
        delay = await self.redis.eval(
            """
            local stamp = redis.call('TIME')
            local now = stamp[1] * 1000000 + stamp[2]
            local interval = math.ceil(1000000 / tonumber(ARGV[1]))
            local due = math.max(now, tonumber(redis.call('GET', KEYS[1]) or now))
            local finish = due + interval * tonumber(ARGV[2])
            redis.call('PSETEX', KEYS[1], math.ceil((finish - now) / 1000) + 100, finish)
            return due - now
            """,
            1,
            "unmarked:media-rate:" + namespace,
            rate,
            count,
        )
        if delay:
            await asyncio.sleep(delay / 1_000_000)

    async def next(self) -> str | None:
        entry = await self.redis.bzpopmin(READY, timeout=3)
        return str(entry[1]) if entry else None

    async def counts(self) -> int:
        async with self.redis.pipeline(transaction=False) as commands:
            commands.zcard(READY)
            commands.zcard(DELAYED)
            counts = await commands.execute()
        return sum(counts)

    @asynccontextmanager
    async def lock(self, key: str, ttl: int):
        name = "unmarked:lock:" + key
        token = uuid4().hex
        acquired = await self.redis.set(name, token, ex=ttl, nx=True)
        renew = None
        lost = False
        if acquired:
            owner = asyncio.current_task()

            async def extend():
                nonlocal lost
                try:
                    while True:
                        await asyncio.sleep(ttl / 3)
                        result = await self.redis.eval(
                            "if redis.call('GET',KEYS[1]) == ARGV[1] then "
                            "return redis.call('EXPIRE',KEYS[1],ARGV[2]) end",
                            1,
                            name,
                            token,
                            ttl,
                        )
                        if not result:
                            break
                except (RedisError, OSError, TimeoutError):
                    pass
                lost = True
                if owner is not None:
                    owner.cancel()

            renew = asyncio.create_task(extend())
        try:
            yield bool(acquired)
        except asyncio.CancelledError:
            if lost:
                raise Failure(Code.SERVICE) from None
            raise
        finally:
            if renew is not None:
                renew.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await renew
                with contextlib.suppress(RedisError, OSError, TimeoutError):
                    await self.redis.eval(
                        "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end",
                        1,
                        name,
                        token,
                    )

    @asynccontextmanager
    async def wait_lock(self, key: str, timeout: int):
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            async with self.lock(key, 50) as acquired:
                if acquired:
                    yield
                    return
            if asyncio.get_running_loop().time() >= deadline:
                raise Failure(Code.TIMEOUT)
            await asyncio.sleep(0.15)

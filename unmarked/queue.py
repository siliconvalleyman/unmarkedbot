import asyncio
import contextlib
from contextlib import asynccontextmanager
from time import time
from uuid import uuid4

from redis.asyncio import BlockingConnectionPool, Redis
from redis.exceptions import RedisError

from unmarked.errors import Code, Failure

FREE = "unmarked:queue:free"
PREMIUM = "unmarked:queue:premium"
RESERVATIONS = "unmarked:queue:reservations"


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

    async def publish(self, job_id: str, premium: bool) -> None:
        await self.redis.zadd(PREMIUM if premium else FREE, {job_id: time()}, nx=True)

    async def publish_batch(self, jobs: list[tuple[str, bool]]) -> None:
        stamp = time()
        free = {job_id: stamp for job_id, premium in jobs if not premium}
        paid = {job_id: stamp for job_id, premium in jobs if premium}
        async with self.redis.pipeline(transaction=False) as commands:
            if free:
                commands.execute_command("ZADD", FREE, "NX", *(v for key in free for v in (stamp, key)))
            if paid:
                commands.execute_command("ZADD", PREMIUM, "NX", *(v for key in paid for v in (stamp, key)))
            if free or paid:
                await commands.execute()

    @asynccontextmanager
    async def admission(self, limit: int):
        reservation = uuid4().hex
        if not await self.redis.eval(
            """
            local clock = redis.call('TIME')
            local now = tonumber(clock[1])
            redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now)
            local pending = redis.call('ZCARD', KEYS[1]) + redis.call('ZCARD', KEYS[2])
                            + redis.call('ZCARD', KEYS[3])
            if pending >= tonumber(ARGV[1]) then return 0 end
            redis.call('ZADD', KEYS[3], now + 120, ARGV[2])
            redis.call('EXPIRE', KEYS[3], 121)
            return 1
            """,
            3,
            FREE,
            PREMIUM,
            RESERVATIONS,
            limit,
            reservation,
        ):
            raise Failure(Code.RATE)
        try:
            yield
        finally:
            with contextlib.suppress(RedisError, OSError, TimeoutError):
                await self.redis.zrem(RESERVATIONS, reservation)

    async def pace_media(self, namespace: str, rate: int) -> None:
        delay = await self.redis.eval(
            """
            local stamp = redis.call('TIME')
            local now = stamp[1] * 1000000 + stamp[2]
            local interval = math.ceil(1000000 / tonumber(ARGV[1]))
            local due = math.max(now, tonumber(redis.call('GET', KEYS[1]) or now))
            redis.call('PSETEX', KEYS[1], math.ceil((due + interval - now) / 1000) + 100,
                       due + interval)
            return due - now
            """,
            1,
            "unmarked:media-rate:" + namespace,
            rate,
        )
        if delay:
            await asyncio.sleep(delay / 1_000_000)

    async def next(self, premium_first: bool) -> str | None:
        keys = (PREMIUM, FREE) if premium_first else (FREE, PREMIUM)
        entry = await self.redis.bzpopmin(keys, timeout=3)
        return str(entry[1]) if entry else None

    async def counts(self) -> tuple[int, int]:
        first, second = await asyncio.gather(self.redis.zcard(FREE), self.redis.zcard(PREMIUM))
        return int(first), int(second)

    async def rate(self, key: str, limit: int, seconds: int = 60) -> None:
        count = await self.redis.eval(
            """
            local value = redis.call('INCR', KEYS[1])
            if value == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
            return value
            """,
            1,
            f"unmarked:rate:{key}",
            seconds,
        )
        if count > limit:
            raise Failure(Code.RATE)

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

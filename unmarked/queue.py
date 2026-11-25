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
DELAYED_FREE = "unmarked:queue:delayed:free"
DELAYED_PREMIUM = "unmarked:queue:delayed:premium"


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

    async def schedule(self, job_id: str, premium: bool, ready_at: float) -> None:
        await self.redis.zadd(DELAYED_PREMIUM if premium else DELAYED_FREE, {job_id: ready_at})

    async def discard(self, job_ids: list[str]) -> None:
        if job_ids:
            async with self.redis.pipeline() as commands:
                for key in (FREE, PREMIUM, DELAYED_FREE, DELAYED_PREMIUM):
                    commands.zrem(key, *job_ids)
                await commands.execute()

    async def promote_due(self) -> None:
        await self.redis.eval(
            """
            local clock = redis.call('TIME')
            local now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000
            for i = 1, 2 do
                local due = redis.call('ZRANGEBYSCORE', KEYS[i], '-inf', now, 'LIMIT', 0, 128)
                for _, id in ipairs(due) do
                    redis.call('ZADD', KEYS[i + 2], 'NX', now, id)
                    redis.call('ZREM', KEYS[i], id)
                end
            end
            """,
            4,
            DELAYED_FREE,
            DELAYED_PREMIUM,
            FREE,
            PREMIUM,
        )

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
    async def admission(self, limit: int, *, platform: str = "", platform_limit: int = 0):
        reservation = uuid4().hex
        if not await self.redis.eval(
            """
            local clock = redis.call('TIME')
            local now = tonumber(clock[1])
            if tonumber(ARGV[3]) > 0 then
                local rate = redis.call('INCR', KEYS[6])
                if rate == 1 then redis.call('EXPIRE', KEYS[6], 60) end
                if rate > tonumber(ARGV[3]) then return 0 end
            end
            redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now)
            local pending = redis.call('ZCARD', KEYS[1]) + redis.call('ZCARD', KEYS[2])
                            + redis.call('ZCARD', KEYS[3]) + redis.call('ZCARD', KEYS[4])
                            + redis.call('ZCARD', KEYS[5])
            if pending >= tonumber(ARGV[1]) then return 0 end
            redis.call('ZADD', KEYS[3], now + 120, ARGV[2])
            redis.call('EXPIRE', KEYS[3], 121)
            return 1
            """,
            6,
            FREE,
            PREMIUM,
            RESERVATIONS,
            DELAYED_FREE,
            DELAYED_PREMIUM,
            f"unmarked:rate:platform:{platform}",
            limit,
            reservation,
            platform_limit,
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

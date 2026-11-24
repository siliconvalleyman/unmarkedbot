import asyncio
import contextlib
from contextlib import asynccontextmanager
from time import time
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError

from unmarked.errors import Code, Failure

FREE = "unmarked:queue:free"
PREMIUM = "unmarked:queue:premium"


class Queue:
    def __init__(self, url: str):
        self.redis = Redis.from_url(url, decode_responses=True, socket_connect_timeout=4, socket_timeout=8)

    async def publish(self, job_id: str, premium: bool) -> None:
        await self.redis.zadd(PREMIUM if premium else FREE, {job_id: time()}, nx=True)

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
            await asyncio.sleep(2)

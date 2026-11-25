import asyncio
import contextlib
import json
from time import time

from redis.exceptions import RedisError

from unmarked.repository import Repository, digest

CACHE_ERRORS = (RedisError, OSError, TimeoutError)


def valid_files(files) -> bool:
    return bool(
        isinstance(files, list)
        and 0 < len(files) <= 30
        and all(
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"]
            and item.get("kind") in ("photo", "video", "audio", "document")
            and type(item.get("size")) is int
            and item["size"] > 0
            for item in files
        )
    )


class DeliveryCache:
    def __init__(self, redis, repo: Repository):
        self.redis = redis
        self.repo = repo
        self.namespace = repo.config.bot_token.partition(":")[0] or "default"

    def request_key(self, job) -> str:
        return self.source_key(job.url, job.platform, job.output)

    def source_key(self, url: str, platform: str, output: str) -> str:
        transport = str(self.repo.config.upload_bytes) if output in ("auto", "inspect") else ""
        return f"unmarked:hot:{self.namespace}:" + digest(platform, url, output, transport)

    def file_key_parts(self, job) -> tuple[str, str]:
        transport = str(self.repo.config.upload_bytes) if job.output in ("auto", "inspect") else ""
        return "\0".join(("2", self.namespace, job.platform)), "\0".join((job.output, transport))

    def file_key(self, job, media_id: str) -> str:
        prefix, suffix = self.file_key_parts(job)
        return digest(prefix, media_id, suffix)

    async def document(self, key: str) -> dict | None:
        try:
            async with asyncio.timeout(0.4):
                value = await self.redis.get(key)
            if value and len(value) <= 65536:
                entry = json.loads(value)
                if isinstance(entry, dict):
                    return entry
        except (*CACHE_ERRORS, ValueError):
            pass
        return None

    async def put(self, key: str, entry: dict, seconds: int | None = None) -> None:
        value = json.dumps(entry, separators=(",", ":"))
        if len(value) > 65536:
            return
        with contextlib.suppress(*CACHE_ERRORS):
            async with asyncio.timeout(0.4):
                await self.redis.set(
                    key, value, ex=self.repo.config.cache_access_seconds if seconds is None else seconds
                )

    async def hot(self, job) -> tuple[str, list[dict]] | None:
        entry = await self.document(self.request_key(job))
        if (
            entry
            and isinstance(entry.get("expires"), (int, float))
            and entry["expires"] > time()
            and isinstance(entry.get("media"), str)
            and valid_files(entry.get("files"))
        ):
            return entry["media"], entry["files"]
        return None

    async def lookup(self, job) -> tuple[str, list[dict]] | None:
        if hit := await self.hot(job):
            return hit
        prefix, suffix = self.file_key_parts(job)
        # Match the existing NUL-delimited SHA-256 keys without rebuilding legacy rows.
        verified = await self.repo.verified_cache(job.url, prefix.encode() + b"\0", b"\0" + suffix.encode())
        if not verified:
            return None
        media_id, expires, files = verified
        if not valid_files(files):
            return None
        await self.remember(job, media_id, files, expires.timestamp())
        return media_id, files

    async def remember(self, job, media_id: str, files: list[dict], expires: float) -> None:
        seconds = int(expires - time())
        if seconds > 0:
            await self.put(
                self.request_key(job), {"media": media_id, "expires": expires, "files": files}, seconds
            )

    async def invalidate(self, job, media_id, files) -> None:
        await self.repo.invalidate_cache(self.file_key(job, media_id), files)
        with contextlib.suppress(*CACHE_ERRORS):
            async with asyncio.timeout(0.4):
                await self.redis.eval(
                    """
                    local raw = redis.call('GET', KEYS[1])
                    if not raw then return end
                    local entry = cjson.decode(raw)
                    local expected = cjson.decode(ARGV[1])
                    if #entry.files ~= #expected then return end
                    for i, id in ipairs(expected) do
                        if entry.files[i].id ~= id then return end
                    end
                    redis.call('DEL', KEYS[1])
                    """,
                    1,
                    self.request_key(job),
                    json.dumps([item["id"] for item in files]),
                )

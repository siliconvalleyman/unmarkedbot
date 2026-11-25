"""Transactional owner controls for the existing lease and cache lifecycle."""

import contextlib
import json
from datetime import datetime

from redis.exceptions import RedisError
from sqlalchemy import delete, text

from unmarked.errors import RETRYABLE, Code, Failure
from unmarked.models import Alias, Audit, Cache, History, Job, Setting
from unmarked.monitor import CLEANUP
from unmarked.repository import now
from unmarked.urls import digest, normalize

INVALID_CACHE = """
CASE WHEN json_typeof(files) <> 'array' THEN true
     ELSE json_array_length(files) = 0 OR EXISTS (
         SELECT 1 FROM json_array_elements(files) AS item
         WHERE coalesce(item->>'id', '') = '' OR coalesce(item->>'kind', '') NOT IN
               ('video', 'photo', 'audio', 'document')
     )
END
"""


async def control(repo, queue, owner, action, value):
    if owner not in repo.config.admins:
        raise Failure(Code.BANNED)
    if action == "retry_job":
        await retry_job(repo, queue, owner, value)
        return
    timestamp = now()
    async with repo.sessions.begin() as db:
        # Serialize pause/resume and maintenance changes across owner sessions.
        await db.execute(text("SELECT pg_advisory_xact_lock(704193125)"))
        if action == "pause_queue":
            if not await db.get(Setting, "queue_pause"):
                db.add(Setting(name="queue_pause", value=timestamp.isoformat()))
        elif action == "resume_queue":
            if paused := await db.get(Setting, "queue_pause"):
                await db.execute(
                    text("""
                    UPDATE download_jobs SET deadline_at = deadline_at +
                        greatest(interval '0', :ended - greatest(:started, coalesce(queued_at, created_at)))
                    WHERE state = 'queued' AND deadline_at IS NOT NULL
                """),
                    {"ended": timestamp, "started": datetime.fromisoformat(paused.value)},
                )
                await db.delete(paused)
        elif action == "cancel_job":
            job = await db.get(Job, value, with_for_update=True)
            if job is None or not (
                job.state in ("queued", "waiting")
                or job.state == "running"
                and (job.lease_until is None or job.lease_until <= now())
            ):
                raise Failure(Code.EXPIRED)
            await repo._terminal(db, job, "cancelled", Code.CANCELLED, diagnostics={"stage": "queue"})
        elif action == "purge_cache":
            await db.execute(delete(Cache).where(Cache.expires_at <= timestamp))
            await db.execute(delete(Alias).where(Alias.expires_at <= timestamp))
        elif action == "invalid_cache":
            await db.execute(delete(Cache).where(text(INVALID_CACHE)))
        elif action == "recover_queue":
            # Dispatch will claim expired leases normally. Never change a live lease.
            await db.execute(
                text("""
                UPDATE download_jobs SET lease_until = now()
                WHERE state = 'running' AND lease_until IS NULL
            """)
            )
        elif action == "cleanup":
            pass
        else:
            raise Failure(Code.EXPIRED)
        db.add(Audit(admin_id=owner, action=action, target=value))
    if action == "cancel_job":
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            await queue.discard([value])
    elif action == "recover_queue":
        await queue.publish_batch(await repo.active_jobs())
    elif action == "cleanup":
        await queue.redis.set(CLEANUP, str(timestamp.timestamp()), nx=True, ex=300)


async def retry_job(repo, queue, owner, request_id):
    if owner not in repo.config.admins:
        raise Failure(Code.BANNED)
    raw = await queue.redis.get(f"unmarked:retry:{request_id}")
    if not raw:
        raise Failure(Code.EXPIRED)
    grant = json.loads(raw)
    async with repo.sessions() as db:
        previous = await db.get(Job, request_id)
        history = await db.get(History, request_id)
    if (
        previous is None
        or history is None
        or previous.state != "failed"
        or previous.delivered
        or history.error not in RETRYABLE
        or not grant.get("retry")
        or grant.get("user") != previous.user_id
    ):
        raise Failure(Code.EXPIRED)
    link = normalize(grant["source"], repo.config.extra_hosts)
    async with queue.admission(repo.config.max_queued_jobs):
        job = await repo.submit(
            previous.user_id,
            link,
            None,
            grant["output"],
            job_id=digest("owner-retry", request_id)[:32],
            presentation={"manual_retry": True},
            audit=Audit(admin_id=owner, action="retry_job", target=request_id),
        )
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            await queue.publish(job.id)


async def cache_state(repo):
    async with repo.sessions() as db:
        cache = (
            await db.execute(
                text(f"""
            SELECT count(*) AS entries, count(*) FILTER (WHERE expires_at <= now()) AS expired,
                   count(*) FILTER (WHERE {INVALID_CACHE}) AS invalid,
                   coalesce(sum(CASE WHEN json_typeof(files) = 'array' THEN json_array_length(files)
                                     ELSE 0 END), 0) AS file_ids,
                   pg_total_relation_size('media_cache') + pg_total_relation_size('media_aliases') AS bytes
            FROM media_cache
        """)
            )
        ).one()
        use = (
            await db.execute(
                text("""
            SELECT coalesce(sum((diagnostics->>'cache_hits')::int), 0) AS hits,
                   coalesce(sum((diagnostics->>'cache_misses')::int), 0) AS misses,
                   coalesce(sum((diagnostics->>'saved_bytes')::bigint), 0) AS bandwidth,
                   avg((diagnostics->'timings'->>'total')::float) FILTER (WHERE cache_hit) AS warm,
                   avg((diagnostics->'timings'->>'total')::float) FILTER (WHERE NOT cache_hit) AS cold,
                   count(diagnostics->'timings'->>'total') FILTER (WHERE cache_hit) AS saved_count
            FROM download_history WHERE created_at >= now() - interval '1 day' AND outcome = 'success'
        """)
            )
        ).one()
        return cache, use

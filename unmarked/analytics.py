"""PostgreSQL reports over retained requests and anonymized daily history."""

import csv
import io
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import text

from unmarked.repository import now

ARCHIVED_DAY = date(1, 1, 1)

PERIODS = {"today": "Сегодня", "yesterday": "Вчера", "week": "7 дней", "month": "30 дней", "all": "Всё время"}

DETAIL = """
SELECT (h.created_at AT TIME ZONE 'UTC')::date AS day, h.platform, h.outcome,
       coalesce(h.error, '') AS error, coalesce(h.diagnostics->>'media', '') AS media,
       h.cache_hit AS cached, count(*) AS requests,
       coalesce(sum((h.diagnostics->'timings'->>'total')::float), 0) AS duration_sum,
       count(h.diagnostics->'timings'->>'total') AS duration_count, max(h.created_at) AS last_at
FROM download_history h
"""

# Lock the batch before archiving it. Each row is rolled up and deleted in one transaction.
ARCHIVE = text(
    """
WITH batch AS MATERIALIZED (
    SELECT id FROM download_jobs WHERE finished_at < :threshold
    ORDER BY finished_at LIMIT 2000 FOR UPDATE SKIP LOCKED
), archived AS (
    INSERT INTO download_daily
"""
    + DETAIL
    + """
    JOIN batch ON batch.id = h.job_id
    GROUP BY 1, 2, 3, 4, 5, 6
    ON CONFLICT (day, platform, outcome, error, media, cached) DO UPDATE SET
        requests = download_daily.requests + excluded.requests,
        duration_sum = download_daily.duration_sum + excluded.duration_sum,
        duration_count = download_daily.duration_count + excluded.duration_count,
        last_at = greatest(download_daily.last_at, excluded.last_at)
)
DELETE FROM download_jobs USING batch WHERE download_jobs.id = batch.id
"""
)


COMPACT = text("""
WITH older AS (
    DELETE FROM download_daily WHERE day < :threshold AND day > :archived_day
    RETURNING *
)
INSERT INTO download_daily
SELECT :archived_day, platform, outcome, error, media, cached,
       sum(requests), sum(duration_sum), sum(duration_count), max(last_at)
FROM older GROUP BY platform, outcome, error, media, cached
ON CONFLICT (day, platform, outcome, error, media, cached) DO UPDATE SET
    requests = download_daily.requests + excluded.requests,
    duration_sum = download_daily.duration_sum + excluded.duration_sum,
    duration_count = download_daily.duration_count + excluded.duration_count,
    last_at = greatest(download_daily.last_at, excluded.last_at)
""")


def bounds(period):
    today = now().replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "all":
        return None, today + timedelta(days=1)
    days = {"today": 0, "yesterday": 1, "week": 6, "month": 29}[period]
    return today - timedelta(days=days), today if period == "yesterday" else today + timedelta(days=1)


async def report(repo, period):
    start, end = bounds(period)
    live = "WHERE h.created_at < :end"
    archived = "WHERE day < CAST(:end_day AS date)"
    users = "WHERE created_at < :end"
    if start:
        live += " AND h.created_at >= :start"
        archived += " AND day >= CAST(:start_day AS date)"
        users += " AND created_at >= :start"
    params = {"start": start, "end": end, "start_day": start.date() if start else None, "end_day": end.date()}
    async with repo.sessions() as db:
        rows = (
            (
                await db.execute(
                    text(f"""
                SELECT day, platform, outcome, error, media, cached, sum(requests)::bigint AS requests,
                       sum(duration_sum) AS duration_sum, sum(duration_count)::bigint AS duration_count,
                       max(last_at) AS last_at
                FROM ({DETAIL} {live} GROUP BY 1,2,3,4,5,6
                      UNION ALL SELECT * FROM download_daily {archived}) data
                GROUP BY 1,2,3,4,5,6 ORDER BY 1,2,3,4,5,6
            """),
                    params,
                )
            )
            .mappings()
            .all()
        )
        growth = dict(
            (
                await db.execute(
                    text(f"""
                SELECT (created_at AT TIME ZONE 'UTC')::date, count(*) FROM users
                {users} GROUP BY 1 ORDER BY 1
            """),
                    params,
                )
            ).all()
        )
    return rows, growth


def csv_report(rows, growth):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        (
            "Дата UTC",
            "Платформа",
            "Исход",
            "Ошибка",
            "Тип медиа",
            "Из кэша",
            "Завершено",
            "Среднее время, с",
            "Новые пользователи",
        )
    )
    for row in rows:
        writer.writerow(
            (
                "Архив" if row["day"] == ARCHIVED_DAY else row["day"],
                row["platform"],
                row["outcome"],
                row["error"],
                row["media"],
                int(row["cached"]),
                row["requests"],
                round(row["duration_sum"] / row["duration_count"], 3) if row["duration_count"] else "",
                "",
            )
        )
    for day, count in growth.items():
        writer.writerow((day, "", "", "", "", "", "", "", count))
    return output.getvalue().encode("utf-8-sig")


def counts(rows, key):
    totals: dict = defaultdict(int)
    for row in rows:
        totals[row[key]] += row["requests"]
    return totals


async def active_users(repo):
    today, _ = bounds("today")
    async with repo.sessions() as db:
        return (
            await db.execute(
                text("""
            SELECT count(*) AS total, count(*) FILTER (WHERE created_at >= :today) AS new,
                   count(*) FILTER (WHERE active_at >= now() - interval '1 day') AS daily,
                   count(*) FILTER (WHERE active_at >= now() - interval '7 days') AS weekly,
                   count(*) FILTER (WHERE active_at >= now() - interval '30 days') AS monthly
            FROM users
        """),
                {"today": today},
            )
        ).one()


async def latency(repo):
    async with repo.sessions() as db:
        return (
            await db.execute(
                text("""
            SELECT avg(duration) AS average,
                   percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY duration) AS percentiles
            FROM (
                SELECT (diagnostics->'timings'->>'delivery_e2e')::float AS duration
                FROM download_history WHERE outcome = 'success'
                      AND created_at >= now() - interval '24 hours'
            ) samples
        """)
            )
        ).one()


async def recent_platforms(repo):
    async with repo.sessions() as db:
        return {
            row.platform: row
            for row in (
                await db.execute(
                    text("""
                SELECT platform, count(*) FILTER (WHERE outcome = 'success' OR
                    (outcome = 'failed' AND error IN ('network','unavailable','timeout','rate','process')
                     AND coalesce(diagnostics->>'stage', 'extractor') IN
                         ('metadata','download','download_headers','extractor','short_redirect','resolve_link',
                          'ffmpeg_subprocess','merge','processing'))) AS samples,
                       count(*) FILTER (WHERE outcome = 'failed' AND
                           coalesce(diagnostics->>'stage', 'extractor') IN
                               ('metadata','download','download_headers','extractor','short_redirect','resolve_link',
                                'ffmpeg_subprocess','merge','processing')
                           AND error IN ('network','unavailable','timeout','rate','process')) AS failed,
                       count(*) FILTER (WHERE outcome = 'failed' AND
                           diagnostics->>'stage' IN ('metadata','extractor')) AS extraction_errors,
                       avg((diagnostics->'timings'->>'metadata')::float) AS extraction,
                       avg((diagnostics->'timings'->>'download')::float) AS download,
                       avg((diagnostics->'timings'->>'total')::float)
                           FILTER (WHERE outcome = 'success') AS delivery
                FROM download_history WHERE created_at > now() - interval '1 hour'
                GROUP BY platform
            """)
                )
            ).all()
        }


async def pending_count(repo):
    async with repo.sessions() as db:
        return await db.scalar(text("SELECT count(*) FROM download_jobs WHERE state = 'queued'"))


async def queue_state(repo):
    async with repo.sessions() as db:
        return (
            await db.execute(
                text("""
            SELECT count(*) FILTER (WHERE state = 'queued') AS pending,
                   count(*) FILTER (WHERE state = 'running') AS running,
                   count(*) FILTER (WHERE state = 'waiting') AS waiting,
                   count(*) FILTER (WHERE state = 'failed') AS failed,
                   count(*) FILTER (WHERE state = 'running' AND
                      (lease_until IS NULL OR lease_until <= now())) AS stalled,
                   coalesce(sum(greatest(attempt - 1, 0)), 0) AS retries
            FROM download_jobs
        """)
            )
        ).one()

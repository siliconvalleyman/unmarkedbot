# Unmarked Robot latency and stall audit

Baseline revision `4f8e720`. Measurements use the Windows test host with Python 3.12, PostgreSQL 17.12 and Redis 8.10.2. The load replay uses an isolated database, 48 harness ingress slots, a PostgreSQL pool of four plus two overflow connections, 16 resident delivery slots and three processor slots. Both revisions use fixture delays of 3 ms per Telegram call and 35 ms per processor call. Media pacing is raised to 1,000 sends per second in both harnesses to expose application bottlenecks. The production default stays at 25 media sends per second.

## Bottlenecks reproduced before the changes

| Controlled case | Baseline | Updated |
| --- | ---: | ---: |
| Independent chat receives its update while another chat waits on slow work | 1,386 ms | 140 ms |
| Cached photo behind four slow cold requests | 1,598 ms | 64 ms |
| Cached photo when an upload status edit would take 1.25 s | 1,323 ms | 73 ms |
| Constrained VP9-to-H.264 conversion, median over five runs | 557 ms | 313 ms |

The worker previously assigned every resident slot to cold work under load. It now keeps one slot available for cached media and format menus when more than one delivery slot is configured. Over-capacity cold jobs use scheduled Redis entries backed by PostgreSQL. These deferrals preserve the retry budget. Warm delivery skips the upload status edit. The focused benchmark verifies that both warm requests used cached Telegram file IDs and skipped the delayed edit.

The polling loop previously waited for a whole batch. It now runs bounded, ordered work per chat while continuing to poll. It advances the Telegram offset only past a contiguous completed prefix. An unsuccessful update can be retried without replaying completed work from another chat in the window.

The pre-change Windows deployment had a 1080p conversion using the only processor slot while an Instagram request waited. The synthetic conversion rehearsal uses an eight-second 480×270 source and a 230,000-byte cap. The updated first-pass bitrate constraint cut encoding invocations from two to one per run. Both outputs fit the same cap. The baseline output was 128,093 bytes and the updated output was 227,880 bytes at the same dimensions. Compatible streams still take the stream-copy route.

## Burst workload

Cold requests use distinct unseen links. Warm requests repeat those links from new accounts. Timings include admission and queueing. They measure the application on this host with controlled network responses.

| Users | Cold acknowledgement P95 | Warm acknowledgement P95 | Cold delivery P95 | Warm delivery P95 |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 225 → 207 ms | 142 → 112 ms | 638 → 555 ms | 288 → 224 ms |
| 50 | 552 → 518 ms | 528 → 244 ms | 2.29 → 2.24 s | 1.60 → 1.11 s |
| 100 | 1.03 → 1.15 s | 1.21 → 1.06 s | 4.51 → 4.22 s | 2.32 → 2.26 s |
| 500 | 7.00 → 7.35 s | 7.69 → 7.05 s | 21.94 → 23.89 s | 12.68 → 11.96 s |

The 500 ms acknowledgement target and the one-second cached delivery target held at 10 users. Warm delivery exceeded one second at 50 users. At 500 users, the main sweep measured a 9% cold delivery regression. A second paired run tested the updated revision first and measured 22.92 → 21.11 s for cold delivery P95 and 10.68 → 11.20 s for warm delivery P95. The direction of the gains varied across these saturated runs. Three processor slots, database admission, Telegram media pacing, source response time, CPU and bandwidth still determine capacity. The local Windows bot uses one processor slot.

The 500-request warm replay used about 25% fewer Telegram calls and throughput increased from 37.6 to 40.0 jobs/s. At 100 simultaneous requests for one URL, delivery P95 moved from 2.37 to 2.21 s. Both revisions used one processor call and one Telegram upload for all 100 requests, then reused the file ID for the other 99.

## Media paths and operations

- YouTube retains its quality and MP3/M4A choices. Eligible anonymous selections reuse direct streams or native HLS manifests from inspection. An unusable saved transport can trigger one fresh extraction on compatible failures.
- Instagram, Facebook and Pinterest use returned public renditions directly where possible. TikTok videos use the native extractor first, with gallery fallback on compatible format failures. TikTok photo posts continue through the gallery path. Access errors and provider rate limits stop fallback.
- The worker and Telegram client reuse asynchronous HTTP pools. Binary uploads stream from disk with an upload-specific deadline. Processor work, metadata inspection and local media tools have separate limits. The job deadline covers queueing and retries. A periodic sweep expires unstarted jobs and releases their admission slots. Progress is throttled, and attempt directories are removed on completion or by the stale-file cleanup task.
- `/admin` → **Queue & server** exposes acknowledgement, queue, processor slot and request, extraction, download, processing, upload pacing, upload and total delivery histograms. It also shows file-ID reuse, cold deferrals, shared download waits and provider errors.

The live processor passed the authorized MDN photo and the Blender YouTube trailer’s video and M4A selections, with zero attempt directories left behind. The Instagram, TikTok, Facebook and Pinterest branches were exercised with controlled fixtures. Provider-wide latency and live Telegram throughput remain unmeasured. A Telegram outage can delay the final chat update even when the job has already reached a terminal state. This host had no Docker runtime for Linux container verification.

Validation passed 67 automated tests, the live processor suite, Ruff, mypy, migration downgrade and upgrade, and the Alembic schema check.

## Modified files

| Area | Files |
| --- | --- |
| Ingress and delivery | `unmarked/bot.py`, `unmarked/worker.py`, `unmarked/telegram_io.py`, `unmarked/i18n.py` |
| Queue and persistence | `unmarked/queue.py`, `unmarked/repository.py`, `unmarked/models.py`, `migrations/versions/0003_job_deadlines.py` |
| Media and profiling | `unmarked/processor.py`, `unmarked/media_child.py`, `unmarked/gallery.py`, `unmarked/transcode.py`, `unmarked/metrics.py` |
| Configuration | `unmarked/config.py`, `.env.example`, `docker-compose.yml` |
| Regression tests and workloads | `tests/test_integration.py`, `tests/test_performance_paths.py`, `benchmarks/run.py`, `benchmarks/stalls.py`, `benchmarks/encode.py` |
| Documentation | `README.md`, `benchmarks/performance-report.md` |

## Reproduction

Use disposable PostgreSQL and Redis services. Set `DATABASE_URL` and `TEST_DATABASE_URL` to a PostgreSQL database ending in `_test` and `TEST_REDIS_URL` to database 15. The replay truncates the test tables and clears that Redis database. Keep the database pool, delivery concurrency and fixture configuration identical on both revisions. The current harnesses ignore `.env`.

```sh
python -m alembic upgrade head
python -m benchmarks.run --shared
python -m benchmarks.stalls
python -m benchmarks.encode
```

The two new benchmarks can be copied to the baseline worktree for replay. Both use the benchmark fixtures already available there.

## Admin Control Center V1.0

The paired test compares baseline `57cb294` with the control center on Windows, Python 3.13, PostgreSQL 17, and Redis 8. The harness used isolated databases, real bot, repository and worker code, a controlled processor fixture, and a Telegram test double. An owner was configured in both versions. Three paired runs switched execution order in the middle pair. The table reports medians across the three runs.

| Concurrent users | Cache | P95 acknowledgement, before → after | P95 delivery, before → after | Jobs/s, before → after | SQL statements, before → after |
|---:|---|---:|---:|---:|---:|
| 10 | Cold | 305 → 288 ms | 601 → 606 ms | 14.3 → 14.2 | 172 → 173 |
| 10 | Warm | 128 → 154 ms | 229 → 281 ms | 29.3 → 30.4 | 82 → 82 |
| 50 | Cold | 647 → 573 ms | 3,015 → 2,801 ms | 13.4 → 16.6 | 834 → 827 |
| 50 | Warm | 373 → 402 ms | 1,249 → 912 ms | 36.6 → 43.1 | 405 → 406 |

Telegram call counts were identical for each before-and-after scenario. The 10-user warm run recorded a 52 ms P95 delivery increase. These short local bursts are sensitive to scheduling variance and cannot establish production latency or the cost of simultaneous dashboard use.

Validation on the same workstation passed the full local PostgreSQL and Redis suite, Alembic schema verification and downgrade/upgrade, Ruff, and mypy. The opt-in live test passed separately with the repository's public CC0 video fixture through the real proxy and processor. Telegram's read-only `getMe` call succeeded. Actual Telegram upload, production load, and every upstream platform require verification on the deployment.

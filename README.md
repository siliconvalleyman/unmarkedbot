# Unmarked Robot

Unmarked Robot is a Telegram-only media downloader. Send a link in a private bot chat. Instagram, TikTok, Facebook, Pinterest and other short-form posts are downloaded automatically. Long-form videos show a thumbnail, duration, available resolutions and audio formats. The interface starts in Russian. Users can explicitly switch to English or Uzbek under **Настройки → Язык интерфейса** or with `/language`.

`/start` opens the main menu. Menus and download stages update the current message. Use **Отменить** on a pending download or `/cancel` to stop your active jobs. Retry buttons remain available on eligible failures for the format-menu timeout. After delivery, the status message is removed and the final attachment carries the confirmation.

The bot handles public media that the requester is authorized to download. The adapter registry includes Instagram, TikTok, YouTube, Pinterest, Facebook, X, Threads, Reddit, VK, Vimeo, Dailymotion, SoundCloud and Rutube. Each host is a routing target. Actual availability depends on the post and the deployment’s network. Use the live checks below to qualify the platforms you intend to advertise. Public photo and carousel extraction uses gallery-dl where there is a matching post extractor. Threads uses public page metadata. Audio and video use yt-dlp with native downloaders. An operator may enable other host suffixes with `GENERIC_HOSTS`.

## Deploy with Docker Compose

1. Install Docker Engine and Compose v2 on a Linux host, or use Docker Desktop with Linux containers.
2. Copy `.env.example` to `.env`. Set `BOT_TOKEN` from [@BotFather](https://t.me/BotFather), a random hex `POSTGRES_PASSWORD`, your numeric `ADMIN_IDS`, and `SUPPORT_CONTACT`. Configure contact information in the bot profile as well.
3. Start the services.

   ```sh
   docker compose up -d --build
   docker compose ps
   docker compose logs -f bot worker processor
   ```

4. In Telegram, open your bot and run `/start`. Send an authorized test link. Use `/admin` from an account in `ADMIN_IDS`.

The migration service runs before the bot and worker. Compose keeps PostgreSQL, Redis, the media processor, the egress proxy and the optional Bot API server off published ports. The bot health port is published to loopback for local checks or a reverse proxy.

### Webhook or polling

Long polling is the default. For webhooks, set `WEBHOOK_URL` to the public HTTPS base URL and `WEBHOOK_SECRET` to a random value of at least 24 letters, digits, underscores, or hyphens. Forward `POST /telegram` to `127.0.0.1:8080` using a TLS reverse proxy and preserve the `X-Telegram-Bot-Api-Secret-Token` header. Set `WEBHOOK_HOST_PORT` if 8080 is taken. When going back to polling, remove the webhook settings and recreate the bot container. Keep one polling instance per token.

### Optional local Telegram Bot API

1. Obtain `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` from [my.telegram.org](https://my.telegram.org).
2. For a token previously connected to the cloud Bot API, call the official cloud `logOut` method before switching. Follow Telegram’s documented cooldown when switching back. [Telegram Bot API](https://core.telegram.org/bots/api#logout)
3. Set `BOT_API_URL=http://telegram-api:8081`, enable the `local-api` profile, and raise the file limits to the intended values.

   ```sh
   docker compose --profile local-api up -d --build
   ```

Cloud media uploads are capped at 50 MB and local uploads at 2,000 MB. Photos also have a separate 10 MB Telegram constraint. Configure enough disk for processing and intermediate streams before raising the per-file limit. Use a dedicated disk or a volume quota if the host needs a hard spool capacity. [Telegram Bot API limits](https://core.telegram.org/bots/api#using-a-local-bot-api-server)

## Configuration

| Environment variable | Default or purpose |
| --- | --- |
| `BOT_TOKEN`, `POSTGRES_PASSWORD` | Required BotFather token and Compose database password. Use a random hex database password or supply an explicitly escaped DSN. |
| `ADMIN_IDS`, `SUPPORT_CONTACT` | Numeric admin IDs separated by commas or spaces and the contact for support and payment disputes. |
| `DATABASE_URL`, `REDIS_URL` | Compose uses its private PostgreSQL and Redis. Override for local development and testing. Use PostgreSQL with `postgresql+asyncpg://`. |
| `FREE_DAILY`, `PREMIUM_DAILY` | 5 and 50 downloads per UTC day. Admin can set both in Telegram. |
| `FREE_FILE_MB`, `PREMIUM_FILE_MB` | 25 and 49 decimal MB. Set both within the Telegram upload cap. |
| `PREMIUM_STARS` | 150 Stars per 30 days. Admin price changes affect newly created invoices. |
| `REFERRAL_CREDITS`, `REFERRAL_DOWNLOADS` | 3 bonus downloads after 2 successful distinct media requests. |
| `USER_PER_MINUTE`, `PLATFORM_PER_MINUTE` | 8 incoming download requests per user and 60 admissions per platform in 60-second windows. |
| `MAX_LINKS`, `MAX_ATTACHMENTS` | 5 URLs per message and 10 items per post. |
| `WORKER_CONCURRENCY`, `PROCESSOR_CONCURRENCY` | 3 simultaneous jobs in each service. Size them to the host and planned worker replicas. |
| `DELIVERY_CONCURRENCY`, `UPDATE_CONCURRENCY` | Up to 16 resident worker jobs and 16 concurrent Telegram chat handlers. Above one delivery slot, the worker reserves one for requests with cached media or format menus. Processing still has a separate limit. |
| `MAX_QUEUED_JOBS`, `DATABASE_POOL_SIZE`, `DATABASE_POOL_OVERFLOW` | 4,096 queued admissions and a pool of 8 plus 4 overflow connections per bot or worker process. |
| `FRAGMENT_CONCURRENCY`, `PROCESSOR_BANDWIDTH_MBPS` | Up to 3 concurrent native media fragments. An optional download bandwidth budget per processor service. Zero leaves bandwidth unrestricted by the application. |
| `CACHE_ACCESS_SECONDS`, `MEDIA_SENDS_PER_SECOND` | 300 seconds before a source must be checked again and 25 media sends per second across workers for a bot token. |
| `DOWNLOAD_TIMEOUT`, `TELEGRAM_TIMEOUT`, `MAX_ATTEMPTS` | 360 and 180 seconds, with up to 3 attempts on retryable failures. |
| `INSPECTION_TIMEOUT`, `MEDIA_TOOL_TIMEOUT` | 45 seconds for format inspection and 150 seconds per FFmpeg invocation. FFprobe uses at most 20 seconds. |
| `TELEGRAM_CONTROL_TIMEOUT`, `UPDATE_TIMEOUT`, `JOB_TIMEOUT` | 8 seconds for Telegram control requests, 30 seconds per polling handler and 600 seconds across queueing, processing, upload and retries. Selecting a YouTube format starts a new job deadline. |
| `MENU_MINUTES`, `RETENTION_DAYS`, `CACHE_DAYS` | 20 minutes for format menus, 30 days for task history, 30 days for files and aliases. |
| `DISK_RESERVE_MB`, `SPOOL_BUDGET_MB` | 512 MB free-space reserve and 8,192 MB processing budget. Each processor slot receives a share of the budget. |
| `PROCESSOR_MEMORY`, `PROCESSOR_CPUS` | 2 GB and 2.5 cores per processor container. |
| `GENERIC_HOSTS` | Comma-separated approved host suffixes. Empty by default. |
| `BROADCAST_PER_SECOND`, `LOG_LEVEL` | 20 admin broadcast messages per second and `INFO` logging. |
| `WEBHOOK_URL`, `WEBHOOK_SECRET`, `WEBHOOK_HOST_PORT` | Optional webhook endpoint settings. `WEBHOOK_HOST_PORT` defaults to 8080. |
| `BOT_API_URL`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | Optional self-hosted Bot API settings. |
| `WEBHOOK_PORT`, `SPOOL`, `PROCESSOR_URL` | Standalone overrides. Default to 8080, `spool`, and `http://127.0.0.1:8090`. Compose supplies its own spool and processor URL. |
| `PROCESSOR_HOST`, `PROCESSOR_PORT`, `PROXY_URL`, `PROXY_HOST`, `PROXY_PORT` | Standalone network options. Defaults use loopback, processor port 8090 and proxy port 3128. Compose binds them on its isolated processing network. |

## Operations

- **Queue and caching.** PostgreSQL owns the job state, quota reservation, deadlines, leases and delivery checkpoints. Redis handles priority dispatch, scheduled retries, throttling and distributed locks. The worker rebuilds pending dispatch entries from PostgreSQL after a Redis restart. Cache entries use Telegram `file_id`s and get rebuilt on Telegram file-reference errors. A crash after Telegram accepts an upload and before the checkpoint commits can cause an individual attachment to be sent again.
- **Admin.** `/admin` shows retained download statistics, activity, premium and Stars totals, queue and disk state, and sanitized error codes. Admins can search for users, ban or unban them, manage manual grants, patch prices and daily limits, toggle platforms and maintenance, manage ads, refund Stars, and confirm broadcasts. Refund a paid charge to change the corresponding paid entitlement. Admin statistics on downloads cover the retained history period.
- **Payments.** Purchases use recurring Telegram Stars invoice links. Checkout validates the payer and stored price. Only a verified Telegram successful-payment update activates entitlement. Renewal uses Telegram’s recorded expiration. `/premium` exposes payment history and renewal controls. Test purchases with a bot you control. [Telegram Stars payment workflow](https://core.telegram.org/bots/payments-stars)
- **Referrals.** A first-time account can be attributed once, through its `/start` referral parameter. Self-referrals and duplicate Telegram IDs are rejected. Qualification counts distinct successful download IDs. The bot cannot determine whether one person controls several Telegram accounts.
- **Security and privacy.** Keep the processor on an internal network with only the dedicated egress proxy. The proxy resolves and connects to vetted public IPs, including when extractors follow redirects. The processor receives no database, Redis, or Telegram credentials. It rejects private or access-controlled media. Temporary files are deleted after jobs, and stale directories get reaped. PostgreSQL retains user accounts, referrals and financial records for service operation. Expiration removes download and application audit history according to `RETENTION_DAYS`.

## Back up and restore

Run commands in a shell that preserves binary output, such as Bash. Store dumps in an access-controlled location outside the repository. PostgreSQL is authoritative. Redis queue entries are rebuilt on restart, while Redis-only callback data, rate counters, and in-progress admin input may expire.

```sh
docker compose exec -T db pg_dump -Fc -U unmarked -d unmarked > unmarked.dump

# Use a new database for a restore rehearsal.
docker compose exec -T db createdb -U unmarked unmarked_restore
docker compose exec -T db pg_restore --exit-on-error -U unmarked -d unmarked_restore < unmarked.dump
docker compose exec -T db psql -U unmarked -d unmarked_restore -c 'SELECT version_num FROM alembic_version;'
```

To cut over, set `DATABASE_URL` to the restored database, stop bot and worker, rerun `docker compose run --rm migrate`, and recreate both services. When using the local Bot API, preserve its own state volume with your host backup procedure as well.

## Development and checks

For local development, run PostgreSQL and Redis, install Python 3.12+, Deno, FFmpeg, and FFprobe, then install the application.

```sh
python -m pip install -r requirements.txt
python -m pip install -e '.[test]'
python -m alembic upgrade head
```

Start `python -m unmarked.egress`, `python -m unmarked.processor`, `python -m unmarked.worker`, and `python -m unmarked.bot` in separate terminals. Use matching `SPOOL` directories for the processor and worker. For production, use Compose so the extractor cannot use direct network egress.

```sh
ruff check .
ruff format --check .
mypy unmarked
pytest -ra
docker compose config -q
```

Set `TEST_DATABASE_URL` to an isolated PostgreSQL database ending in `_test`, migrate it, and set `TEST_REDIS_URL` to an isolated Redis database numbered 15 to enable the integration tests. The suite truncates its test tables and clears that Redis database.

### Live smoke tests

Use public URLs for media you own or have permission to download. Start the proxy and processor and set `LIVE_PROCESSOR_URL`, `LIVE_SPOOL`, and `LIVE_CASES`. The last variable is a JSON array of objects containing `url` and `output`, and an optional `kind` to assert. For example, use `auto` for short posts and photos, and `inspect` for a long-form menu. Add `LIVE_TELEGRAM_CHAT_ID` and a real `BOT_TOKEN` if the test bot may send test files to that chat. The recipient must start the test bot first.

```sh
pytest -m live -ra
```

A live pass applies only to the URL and deployment tested. Provider authentication, age restrictions, geographic availability and upstream changes may prevent extraction. For a manual end-to-end check, run `/start`, submit every authorized fixture, choose a long-form format, resubmit a previously uploaded file and check the admin cache hit count. Use Telegram’s dedicated Stars test environment for checkout, renewal and refund verification before offering paid service.

### Verification in this workspace

The live processor retrieved an [MDN sample video](https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4) and [photo](https://interactive-examples.mdn.mozilla.net/media/cc0-images/surfer-240-200.jpg). For YouTube, it listed real choices and downloaded both video and M4A from the [Big Buck Bunny trailer](https://www.youtube.com/watch?v=GJVwbyAY4Sk), by the Blender Foundation under [CC BY 3.0](https://peach.blender.org/about/). The Vimeo extractor reported that its web client required sign-in for the [Blender fixture](https://vimeo.com/1084537). The other platform adapters still need authorized provider fixtures.

PostgreSQL, Redis, FFmpeg, and FFprobe ran locally for the automated integration suite. Compose validated its service definitions. The Windows test host lacked a Docker daemon, and GitHub Actions reported a startup failure before it ran the Linux build. Live Telegram command handling, delivery and file reuse, Stars checkout, and refunds still need your test bot token, a private Telegram chat, and Telegram’s Stars test environment.

## Performance audits

See the [latency and stall audit](benchmarks/performance-report.md) for measurements against `4f8e720`, the current workload limits, and commands to reproduce the benchmarks. Migration `0003` adds nullable queue and deadline timestamps to existing jobs. Apply it before starting the updated bot and worker.

### Earlier optimization pass

The comparison uses the pre-optimization revision `fc6f42f` and the optimization revision `d39a7b6`. Both ran on the same Windows host with Python 3.12, PostgreSQL 17.12, and Redis 8.10.2. Each case sends a simultaneous burst through Aiogram with 48 harness ingress slots, real PostgreSQL and Redis, and local fixtures for Telegram and the processor. Fixtures add 3 ms per Telegram request and 35 ms per processor request. The optimized run raised media pacing to 1,000/s to measure application capacity. The production default is 25/s. Cold cases used distinct, previously unseen links. Warm cases repeated those links from new accounts.

| Users | Cold acknowledgement P95 | Warm acknowledgement P95 | Cold delivery P95 | Warm delivery P95 |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 291 → 249 ms | 195 → 146 ms | 0.75 → 0.57 s | 0.53 → 0.26 s |
| 50 | 764 → 493 ms | 701 → 333 ms | 3.03 → 1.89 s | 2.23 → 1.10 s |
| 100 | 1.49 → 1.09 s | 1.40 → 1.36 s | 5.53 → 3.41 s | 4.21 → 2.41 s |
| 500 | 8.32 → 6.58 s | 7.65 → 6.12 s | 29.80 → 18.93 s | 19.37 → 9.84 s |

- At 500 users, warm delivery P50 fell from 14.02 to 7.93 s and P99 from 19.85 to 10.00 s. Warm throughput rose from 24.9 to 48.6 jobs/s. SQL statements fell from 16,146 to 4,545 and Python process CPU time from 20.03 to 10.34 s. Peak working set rose from 230.7 to 233.4 MB. Cold throughput rose from 16.1 to 25.4 jobs/s with the same three processing slots.
- For 100 simultaneous requests for one link, delivery P95 fell from 10.13 to 2.15 s. Each revision performed one processor request and one upload, then reused the Telegram file ID for the other 99 sends. The optimized worker removed distributed locks from valid cache hits and reserved processing slots for misses.
- A local HLS test with 12 fragments and 40 ms response delay per fragment moved the same payload at 0.498 MB/s with one fragment in flight and 1.474 MB/s with three. The payload hashes matched. A separate lossless MP4 test reduced median remux-plus-thumbnail time from 196 to 160 ms and cut FFprobe invocations from two to one.
- A live Blender trailer fixture produced the format menu, video, and M4A. M4A reused the inspection without a second metadata extraction. The video fell back to fresh metadata. The live MDN photo smoke test also passed. These fixtures establish correctness for the tested paths. Provider-wide request savings and real Telegram throughput remain unmeasured.

The audit found redundant account, access, quota, and delivery writes, locks on hot cache hits, repeated format inspection, and a second probe after a lossless remux. The update path now bounds per-chat concurrency and queue admission. Redis caches validated file IDs and public menu data. Processor-only snapshots hold short-lived transport data for eligible anonymous selections. Existing access and quota checks still run for delivery. An exact source must have a recent anonymous check before a file ID can be reused. Provider access changes can take up to the configured cache check interval to appear.

The 300 ms acknowledgement target held at 10 simulated users. Larger bursts still spend time in admission and PostgreSQL, and the warm-cache delivery gain at 500 users was 49%, below the 70–90% target. Use `/admin` → **Queue & server** to check acknowledgement and queue percentiles, cache reuse, platform errors, and processor resources before tuning delivery or processing limits. Size the combined database pools within the PostgreSQL connection budget. Measure the self-hosted Bot API on the deployment host if large uploads dominate. Hardware acceleration has no measured benefit for the stream-copy workload.

To reproduce, start isolated PostgreSQL and Redis services, set the test DSN and Redis DB 15 as above, and apply migrations. The load harness truncates test data and flushes that Redis database. Run the same harness from each revision with PostgreSQL, Redis, and fixture settings held fixed.

```sh
python -m benchmarks.run --shared
python -m benchmarks.media
python -m benchmarks.fragments
```

Validation included 56 automated tests, migration upgrade and downgrade, Ruff, mypy, and Compose configuration for both profiles.

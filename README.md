# Unmarked Robot

Unmarked Robot is a Telegram-only media downloader. Send a link in a private bot chat. Short-form posts, photo galleries and SoundCloud audio are processed automatically. Long-form videos show a thumbnail, duration, and available format buttons. Russian is the fallback language, with English and Uzbek available in `/language`.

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
| `DELIVERY_CONCURRENCY`, `UPDATE_CONCURRENCY` | Up to 16 resident worker jobs and 16 concurrent Telegram chat handlers. Processing still has a separate limit. |
| `MAX_QUEUED_JOBS`, `DATABASE_POOL_SIZE`, `DATABASE_POOL_OVERFLOW` | 4,096 queued admissions and a pool of 8 plus 4 overflow connections per bot or worker process. |
| `FRAGMENT_CONCURRENCY`, `PROCESSOR_BANDWIDTH_MBPS` | Up to 3 concurrent native media fragments. An optional download bandwidth budget per processor service. Zero leaves bandwidth unrestricted by the application. |
| `CACHE_ACCESS_SECONDS`, `MEDIA_SENDS_PER_SECOND` | 300 seconds before a source must be checked again and 25 media sends per second across workers for a bot token. |
| `DOWNLOAD_TIMEOUT`, `TELEGRAM_TIMEOUT`, `MAX_ATTEMPTS` | 360 and 180 seconds, with up to 3 attempts on retryable failures. |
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

- **Queue and caching.** PostgreSQL owns the job state, quota reservation, leases and delivery checkpoints. Redis handles priority dispatch, throttling and distributed locks. The worker rebuilds pending dispatch entries from PostgreSQL after a Redis restart. Cache entries use Telegram `file_id`s and get rebuilt on Telegram file-reference errors. A crash after Telegram accepts an upload and before the checkpoint commits can cause an individual attachment to be sent again.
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

# Instant Delivery Engine

The comparison starts at `a584076`. Measurements end when Telegram returns the sent media. The setup used Windows, Python 3.13, PostgreSQL 17, Redis 8, and the cloud Bot API for the live tests.

## Live cached delivery

Both revisions received synthetic updates in an isolated database and sent the same public CC0 MP4 to the configured owner's private Telegram chat. The cache was seeded with a real Telegram File ID. The trial order was baseline, update, update, baseline, with two sends per trial. The fixture messages were removed afterward. The timing includes dispatch, account lookup, admission, the worker lease, and the real media send.

| Revision | Successful sends | Median | Range | Separate status sends |
|---|---:|---:|---:|---:|
| Baseline | 4/4 | 422 ms | 346–456 ms | 4 |
| Updated | 4/4 | 229 ms | 202–253 ms | 0 |

The new path reduced median delivery by 46% on this sample. A missing or rejected File ID falls back to the existing checked download path. The worker still checks the account, platform, cancellation, and lease.

## Local concurrent delivery

Three sweeps per revision used identical loopback media, isolated PostgreSQL and Redis, and a Telegram API test double. These are medians of each run's percentiles. “130 ms” adds that delay to each status-message response to model a remote control round trip. The 0 ms profile still has the harness's 3 ms API delay.

| Added status delay | Requests | Cache | Baseline P50 / P95 / P99 (ms) | Updated P50 / P95 / P99 (ms) |
|---:|---:|---|---:|---:|
| 0 ms | 10 | Cold | 586 / 668 / 668 | 605 / 665 / 665 |
| 0 ms | 10 | Warm | 216 / 249 / 249 | 236 / 272 / 272 |
| 0 ms | 50 | Cold | 1,847 / 2,652 / 2,663 | 1,643 / 2,452 / 2,506 |
| 0 ms | 50 | Warm | 1,007 / 1,232 / 1,290 | 985 / 1,231 / 1,315 |
| 0 ms | 100 | Same cold URL | 1,860 / 2,301 / 2,425 | 1,537 / 1,959 / 2,064 |
| 130 ms | 10 | Cold | 622 / 687 / 687 | 577 / 632 / 632 |
| 130 ms | 10 | Warm | 385 / 431 / 431 | 171 / 188 / 188 |
| 130 ms | 50 | Cold | 1,574 / 2,152 / 2,179 | 1,811 / 2,444 / 2,593 |
| 130 ms | 50 | Warm | 1,058 / 1,232 / 1,335 | 725 / 891 / 921 |
| 130 ms | 100 | Same cold URL | 1,670 / 2,129 / 2,187 | 1,757 / 2,173 / 2,303 |

All controlled jobs delivered media. The 50-user warm workload used 50 Telegram API calls instead of 150, and the median SQL count with 130 ms status delay dropped from 405 to 357. The 100-user collision used one processor request, one upload, and 99 File ID sends. Cold-burst variance remains, including a 292 ms P95 regression at 50 users in the delayed-status profile.

## Download and Telegram transports

The same 1,128,375-byte CC0 MP4 passed SHA-256 equality across three native HTTP, yt-dlp, and aria2 downloads each. Median transfer was 1.49 s for native HTTP (0.76 MB/s), 2.28 s for yt-dlp (0.50 MB/s), and 3.92 s for single-connection aria2 (0.29 MB/s). Native first-chunk times were 396–1,143 ms. This supports the existing native path for known direct media and continued use of yt-dlp for provider extraction and fallback. aria2 adds no runtime dependency.

| Real cloud Bot API transport | Successful sends | Elapsed range |
|---|---:|---:|
| Telegram File ID | 2/2 | 0.180–0.181 s |
| Telegram fetch by URL | 2/2 | 0.162–0.198 s |
| Disk-backed multipart, including CDN fetch | 2/2 | 4.71–6.78 s |
| HTTP source streamed into multipart | 2/2 | 3.97–4.39 s |

The staged CDN fetch took 0.74–1.47 s, with first bytes in 136–537 ms. Multipart after staging took 3.97–5.31 s, an effective payload rate of 0.21–0.28 MB/s. That rate includes Telegram's server-side time. These data identify the upload call as the largest measured delay on this host. They do not isolate hosting egress capacity or establish a rate limit.

URL sends followed upload and File ID tests for the same public clip, so Telegram-side caching may have affected that timing. Streaming delivered the full sample with source collection and upload on the same request. Neither experimental route can replace the general path until it preserves input validation, file integrity, format handling and upstream restrictions. Cloud and local Bot API support different limits and the local API requires a separately configured endpoint for a representative comparison. [Telegram file delivery](https://core.telegram.org/bots/api#sending-files) · [Local Bot API](https://core.telegram.org/bots/api#using-a-local-bot-api-server)

## Platform and fragment coverage

Each controlled fixture succeeded 8/8 on both revisions. The provider fixture returns metadata in about 25 ms, so these results measure routing and processing, plus a local HTTP transfer. They supply no live provider availability estimate.

| Platform | Baseline processor P50 / P95 / P99 (ms) | Updated processor P50 / P95 / P99 (ms) |
|---|---:|---:|
| Instagram | 92 / 106 / 106 | 89 / 114 / 114 |
| TikTok | 87 / 101 / 101 | 88 / 110 / 110 |
| YouTube, 360p after inspection | 85 / 95 / 95 | 87 / 105 / 105 |
| Facebook | 90 / 105 / 105 | 97 / 112 / 112 |
| Pinterest | 89 / 105 / 105 | 88 / 106 / 106 |

The compatible MP4 required zero FFmpeg invocations. The final processor also passed the live CC0 direct video and the live YouTube inspection and 360p selection tests. In the existing fragment fixture, transfer medians were 776, 293 and 256 ms for 1, 3 and 6 streams, with identical output bytes. Three remains the production default. Measure real provider errors and throughput before increasing it.

## Reproduction

The app benchmarks require an isolated PostgreSQL database ending in `_test` and Redis database 15. They clear the selected Redis test DB. The live command sends a public video to the configured consenting owner and removes the benchmark messages. Use a separate test bot for a local Bot API comparison. Both versions can run the same benchmark scripts.

```sh
python -m benchmarks.run --users 10 50 --shared --ack-ms 130
python -m benchmarks.lifecycle --runs 8
python -m benchmarks.fragments
python -m benchmarks.http_transport --runs 3 --aria2 /path/to/aria2c
python -m benchmarks.telegram_transport --runs 2 --send-to-configured-owner
python -m benchmarks.telegram_transport --runs 2 --app-cache --send-to-configured-owner
```

Use `/admin` → **Производительность** on the deployment to compare actual media-delivery latency, cache lookup latency, extraction, source HTTP response timing and multipart throughput. The dashboard uses measured data from each path. Formats requiring merging or transcoding still use validated staged processing.

# Smart media recognition validation

Reference release `1443c94`. The revised code uses the same Python 3.13, FFmpeg, PostgreSQL and Redis installation on Windows. The load tests use an isolated migrated PostgreSQL database, Redis DB 15, a loopback processor fixture and a simulated Telegram API. Live downloads use the media processor, real egress proxy and external media hosts. Times from the two environments measure different operations.

## Findings

| Observed cause | Change |
| --- | --- |
| The extractor resolved short links after the worker had already selected a platform, output and cache key. | The worker resolves supported aliases through an internal async endpoint, validates each hop, rechecks platform access and uses the canonical URL for queue processing and the Telegram file ID cache. |
| Mixed posts sent every attachment in its own API call and stored separate progress checkpoints. | The worker batches contiguous compatible items in source order. It keeps confirmed checkpoints between groups and uses the same grouping for new uploads and for cached files. Telegram rejections can fall back to individual sends. |
| An interrupted direct transfer restarted from the beginning. | A partial file can resume once with a strong validator and a checked byte range. A known expired gallery rendition triggers one fresh extraction. |
| The egress proxy applied a 60-second timeout to each direction of a TLS tunnel independently. A large download stopped even as the source was still sending bytes. | The tunnel now expires after 60 seconds without traffic in either direction. Per-write timeouts and the media job deadline still bound stalled connections. |
| Compatible photos could be resized or re-encoded before Telegram received them. | Valid compatible images move directly into the upload spool. Animated images and supported originals that exceed Telegram's photo dimensions can use document delivery. |
| Extracted text links, Telegram entities and platform aliases could occupy separate positions in one submission. | The bot reads links in display order, preserves access parameters, collapses equivalent URLs and resolves remaining duplicates before processing. Independent links use the existing adaptive worker pool. |

The existing free queue, persistent Telegram file IDs, subprocess isolation, resource budgets, cancellation, locale selection and native format menu remain in use. Platform limits and authentication failures still control what the bot can download anonymously.

## Benchmarks

### Ten-item photo and video album

Run `python -m benchmarks.albums --runs 30 --round-trip-ms 25` in both revisions. Copy the benchmark file into the reference checkout to exercise its original worker. The fixture uses cached IDs, checks order and models a 25 ms Bot API round trip. Redis pacing, SQL execution, file I/O and provider latency are outside this measurement.

| Metric | Reference | Updated |
| --- | ---: | ---: |
| Telegram requests per album | 10 | 1 |
| Partial checkpoints before final success | 9 | 0 |
| Median | 328.37 ms | 32.86 ms |
| P95 | 348.87 ms | 41.12 ms |
| P99 | 355.95 ms | 41.36 ms |

The interrupted-transfer test writes the first three of six bytes, then receives only the remaining three. It rejects a mismatched byte range. The multi-link integration test submits a short alias, its canonical pin and an independent failing post. Only two processor calls occur. A second user receives the same three cached items without another processor call.

In the image preparation benchmark, both paths received the same generated 5.08 MB JPEG at 3,600 × 2,400. The reference preparation took 590 ms and resized it to 2,560 × 1,707. The updated preparation took 17 ms and kept the original bytes and dimensions. Each figure averages two medians of 12 local runs, with timed work starting after input was written to disk.

### Concurrent single-item delivery

Run `python -m benchmarks.run --users 10 50 --shared`. The shared case sends the same media to 100 users. These fixtures do not model real Telegram upload throughput.

The table reports P50 / P95 / P99 in milliseconds, averaged over two runs per revision in reference → updated → updated → reference order.

| Scenario | Reference acknowledgment | Updated acknowledgment | Reference delivery | Updated delivery |
| --- | ---: | ---: | ---: | ---: |
| 10 users, cold | 439 / 504 / 504 | 466 / 539 / 539 | 947 / 1,104 / 1,104 | 965 / 1,076 / 1,076 |
| 10 users, warm | 123 / 304 / 304 | 116 / 295 / 295 | 448 / 520 / 520 | 482 / 567 / 567 |
| 50 users, cold | 556 / 947 / 1,406 | 711 / 1,090 / 1,346 | 3,234 / 4,699 / 4,794 | 3,347 / 4,698 / 4,871 |
| 50 users, warm | 531 / 840 / 1,206 | 361 / 495 / 957 | 1,911 / 2,423 / 2,478 | 1,498 / 1,873 / 1,942 |
| 100 users, shared | 1,110 / 1,832 / 2,029 | 1,181 / 1,909 / 2,139 | 3,450 / 4,642 / 4,773 | 3,489 / 4,381 / 4,505 |

All 440 deliveries in the updated paired load runs completed. Each shared run performed one processor request and one upload, followed by 99 sends using a cached file ID. Total requests were 301 in both versions. Single-item cold acknowledgment was slower in the updated measurements, and 50-user cached P95 remained above one second. Host timing varied across repeated runs. The isolated album benchmark demonstrates the effect of grouping directly through API request counts.

## Validation matrix

| Source | Controlled coverage | Live result |
| --- | --- | --- |
| Direct HTTP(S) | URL validation, signed query preservation, unsafe redirects, transfer resumption, image preservation and document fallback | MDN JPEG and MP4 passed, including the HTTP-to-HTTPS image URL. NASA's Apollo 11 MP3, a 30 MB 1080p H.264 sample and an approximately 43 MB archive video passed. |
| YouTube | Watch, mobile, short and share aliases, genuine format selection, stream choices, audio conversion, cached delivery and cancellation | The Blender Foundation fixture passed video from a `youtu.be` URL, explicit 720p selection and M4A export. |
| Instagram | Reel/post canonicalization, shared-link routing, automatic delivery and mixed-album recovery | Live photo, reel and mixed carousel remain unverified. No authorized post fixtures were available. |
| TikTok | Standard and shortened routing, photo-post recognition, native download and gallery fallback | Both NASA video samples timed out during metadata extraction after about 15 seconds. No authorized slideshow fixture was available. |
| Facebook | Mobile/watch/video/reel canonicalization, share-link resolution, automatic delivery | Live video and photo posts remain unverified. No authorized post fixtures were available. |
| Pinterest | Pin and shortened-link routing, automatic mixed delivery, canonical deduplication and cached album | Live image, video and multi-image pins remain unverified. No authorized pin fixtures were available. |
| SoundCloud | Short-URL and audio routing | The NASA track was reachable in a browser reference. Anonymous extraction from this host received HTTP 403. |
| Vimeo | Format-menu routing | The public Blender fixture returned a restricted result during anonymous extraction. |
| X, Threads, Reddit, VK, Dailymotion and Rutube | Existing routing and extractor tests | Live extraction remains unverified. No authorized, reachable post fixtures were available for this run. |
| Telegram | Aiogram dispatch, group payloads and receipts, retry, cache reuse, cleanup and cancellation with a simulated Bot API | Real Bot API authentication succeeded. Live media delivery remains unverified because no authorized test chat was configured. |

The live fixtures came from public collections with reuse permission. The matrix describes the sampled requests and does not estimate the production download success rate. [MDN examples](https://developer.mozilla.org/en-US/docs/Web/URI/Reference/Fragment/Media_fragments) · [Blender Foundation film license](https://peach.blender.org/about/) · [H.264 sample files](https://test-videos.co.uk/bigbuckbunny/mp4-h264) · [NASA historical audio](https://www.nasa.gov/historical-sounds/) · [NASA's SoundCloud track license](https://soundcloud.com/nasa/apollo-11-we-have-a-lift-off)

The automated suite passed all 92 unit and integration tests. It includes a one-way download that exceeds the idle window and a separate check that a silent tunnel closes. The live test entry point was skipped in that run and executed separately with explicit fixtures. Ruff lint, formatting and mypy checks passed.

Ten of 16 distinct live scenarios passed. The other cases were two TikTok metadata timeouts, restricted access from SoundCloud and Vimeo, an unavailable Blender mirror file and a Google Storage HTTP 403. The first run of the approximately 43 MB archive file failed in the transfer stage after 123.55 seconds and two connections. The same file completed with the fixed proxy in 212.06 seconds of end-to-end test time, including redirect resolution and processing. [Archive video fixture](https://archive.org/details/BigBuckBunny_328)

## Modified files

- Recognition and UI feedback in `unmarked/urls.py`, `bot.py`, `i18n.py` and `errors.py`.
- Source extraction and compatibility in `unmarked/gallery.py`, `media_child.py`, `processor.py` and `transcode.py`. Connection lifecycle in `unmarked/egress.py`.
- Delivery, queueing and persisted job state in `unmarked/telegram_io.py`, `worker.py`, `queue.py` and `repository.py`.
- Validation in `tests/test_integration.py`, `test_live.py`, `test_performance_paths.py`, `test_recognition.py` and `test_urls_and_formats.py`.
- Reproducible album timings in `benchmarks/albums.py` and operating notes in `README.md`.

## Deployment

Upgrade the bot, worker, processor and egress proxy together. The worker calls the processor's new internal `/resolve` route and large transfers rely on the proxy's corrected idle timeout. Apply the normal Compose rebuild or restart the configured native services together. The current release requires no new database migration, dependency, credential or infrastructure service. Keep the processor and egress endpoints private. Configure per-message and per-post limits alongside host CPU, disk and processing budgets.

Telegram's [media group API](https://core.telegram.org/bots/api#sendmediagroup) accepts 2–10 compatible items. Audio and document groups each use a single media type. The bot preserves order across group boundaries. A connection loss after Telegram accepts a message and before the database commits still creates an ambiguous outcome. A later retry can resend that uncheckpointed group. File upload capacity depends on the [Telegram Bot API deployment](https://core.telegram.org/bots/api#using-a-local-bot-api-server).

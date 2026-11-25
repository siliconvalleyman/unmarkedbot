# Unmarked Robot performance investigation

## What was measured

Baseline commit `4d10f03`. Both revisions ran on the same Windows test host with 12 logical CPUs, 15.4 GiB RAM, 3.6 GiB available at the deployment check, and 64.2 GiB free on the media drive. The running Windows deployment was still on database migration `0003`. Its configuration allowed one processor and one download worker with a 1,024 MB spool budget. Six retained jobs included one successful Instagram job at 400.9 seconds and five failures. These historical durations include queueing and possible format-selection time.

The read-only Telegram API probe took 546 ms on its first request and 127–171 ms on the reused connection. Its endpoint was `getMe`, a control request. The probe did not send messages or uploads. The table records one system DNS and TCP probe per host. TCP is measured before TLS.

| Host | DNS | TCP |
| --- | ---: | ---: |
| YouTube | 2.3 ms | 103.8 ms |
| Instagram | 26.7 ms | 189.7 ms |
| TikTok | 25.7 ms | 285.3 ms |
| Facebook | 37.9 ms | 195.9 ms |
| Pinterest | 38.3 ms | 89.1 ms |

## Delays reproduced and fixed

| Controlled case | Baseline | Updated |
| --- | ---: | ---: |
| Unrelated cold request while three clients request the same slow URL | 1,684 ms | 111 ms |
| Cold delivery with a slow status edit | 927 ms | 106 ms |
| Unreachable first TCP address with a reachable alternative | 4,055 ms | 313 ms |
| Media child process startup and imports, P50 | 1,251 ms | 611 ms |
| Repeated connections to the same host, resolver calls | 12 | 1 |

- Duplicate followers occupied all cold admission slots while one processor slot was idle. Single-flight leaders now hold cold admission. Followers use bounded separate capacity. Shared Telegram file ID caching and distributed leases still deduplicate work across workers.
- A cold delivery awaited an optional Telegram edit before uploading. The edit now runs alongside the upload and is cancelled during cleanup if delivery finishes first.
- The egress proxy resolved every tunnel and waited sequentially for an unreachable address. It now caches vetted public addresses for 15 seconds, shares outstanding DNS lookups, and starts an alternate address after 250 ms. It still rejects DNS answers containing non-public addresses and connects to the numeric address it validated.
- Each media attempt loaded SQLAlchemy, both downloader libraries, and Pillow even for direct media. The child now imports only the libraries its path needs. Compatible, validated fast-start H.264/AAC MP4s are moved into the spool output and uploaded as-is. Other files use the existing FFmpeg remux or encode path.
- The live 360p clip offered both fragmented HLS with separate audio and a muxed direct HTTPS rendition at the same resolution and frame rate. Direct compatible renditions now rank earlier, with a bounded alternate on eligible transfer failures. The direct file was 2.32 MB, compared with 3.40 MB for the separate-stream rendition selected by the baseline.

## Controlled platform benchmarks

Each case exercised the actual local routing and conversion code 12 times with a fast-start MP4 served over loopback. Provider extraction was a controlled 25 ms fixture. PostgreSQL and the Telegram API were outside this processor benchmark. All numbers are milliseconds.

| Platform | Baseline P50 / P95 / P99 | Updated P50 / P95 / P99 |
| --- | ---: | ---: |
| Instagram | 186 / 220 / 220 | 80 / 99 / 99 |
| TikTok | 189 / 212 / 212 | 79 / 101 / 101 |
| YouTube, inspection then 360p | 181 / 208 / 208 | 78 / 89 / 89 |
| Facebook | 180 / 189 / 189 | 78 / 96 / 96 |
| Pinterest | 183 / 200 / 200 | 78 / 91 / 91 |

Across those fixtures, local media transfer P50 was about 4–6 ms and measured write time was below 1 ms P50. FFprobe P50 was 44–45 ms. FFmpeg P50 fell from 103–110 ms to zero on this compatible input. In the fragment fixture, increasing parallel downloads from three to six reduced median transfer from 300 to 244 ms, with identical payload hashes. The default remains three to limit simultaneous requests to upstream providers.

## Live YouTube and concurrent delivery

Two runs per revision used the authorized Blender trailer. Times include launching the processor child. Live download timing includes the provider transport and local writes. The M4A variant uses the same source path and payload on both revisions.

| Operation | Baseline wall time | Updated wall time |
| --- | ---: | ---: |
| Format inspection | 6.90–24.17 s | 6.66–7.00 s |
| 360p after inspection | 21.55–23.33 s | 3.88–6.42 s |
| M4A after inspection | 18.21–18.22 s | 17.73–28.51 s |

The live 360p transfer fell from 19.76–21.77 s to 2.67–5.26 s. Both revisions reused inspection metadata for the video and audio selections. Updated metadata retrieval was about 5 s for this clip. M4A transfer still took 16.66–27.44 s, while local processing took about 85 ms. Two direct Requests downloads of the exact same public audio transport returned HTTP 200 headers in 302–354 ms, then took 16.50–17.70 s to read a 1.60 MB body. This isolates the dominant delay to the host’s transfer path for that rendition. Disk guard checks totalled about 4–7 ms during updated video runs. The other four platforms had controlled extraction benchmarks and real DNS/TCP probes. Their live media throughput remains unverified.

The load harness ran real PostgreSQL and Redis with controlled Telegram and processor delays. Three processor slots and high fixture-only send pacing exposed application capacity. Figures are P50 / P95 / P99 in milliseconds.

| Workload | Baseline ack | Updated ack | Baseline delivery | Updated delivery |
| --- | ---: | ---: | ---: | ---: |
| 10 cold | 143 / 166 / 166 | 143 / 169 / 169 | 453 / 493 / 493 | 434 / 468 / 468 |
| 10 cached | 59 / 109 / 109 | 52 / 99 / 99 | 175 / 193 / 193 | 187 / 218 / 218 |
| 50 cold | 314 / 417 / 421 | 285 / 568 / 588 | 1,437 / 2,061 / 2,153 | 1,343 / 1,831 / 1,926 |
| 50 cached | 159 / 416 / 450 | 195 / 321 / 583 | 762 / 1,025 / 1,032 | 865 / 1,069 / 1,082 |
| 100 same URL | 456 / 921 / 1,000 | 517 / 937 / 986 | 1,505 / 1,877 / 1,926 | 1,566 / 1,942 / 2,187 |

The revised 10-user burst met the acknowledgement and cached-delivery targets. Some general load percentiles regressed in this sweep. The 50-user cached burst still exceeded one second at P95. The 100-user shared case used one processor call, one upload, and 99 Telegram file-ID sends in both revisions. The focused stall tests isolate the effects of processor contention and the optional status edit.

## Operations and reproduction

- Size the processor and worker together. Start at `PROCESSOR_CONCURRENCY=2`, `WORKER_CONCURRENCY=2` and `SPOOL_BUDGET_MB=4096` on this Windows host. Check host RAM during concurrent encodes before raising either limit. Linux uses cgroup CPU and RAM and observes ingress pressure when a bandwidth budget is configured. Windows samples CPU and physical memory.
- `/admin` → **Очередь и сервер** shows URL parse, queue, cache, processor startup, metadata, FFprobe, FFmpeg, disk and upload histograms. The proxy emits separate DNS and TCP histograms without source URLs. Compare stage P95 on the actual deployment before tuning further.
- Use the cloud Bot API until binary upload timing establishes a transport bottleneck. A local API server can lift the cloud upload-size ceiling and remove the service-to-Bot-API HTTP hop. It still needs a network path to Telegram. The audit measured Telegram control requests and simulated uploads, so it supplies no production upload-speed comparison. [Telegram Bot API](https://core.telegram.org/bots/api#using-a-local-bot-api-server)
- Probe candidate deployment locations with authorized clips. Compare provider metadata and transfer time as well as warm Telegram round trips. A fast disk and additional FFmpeg workers cannot address the measured M4A transfer time.

Use an isolated PostgreSQL database ending in `_test` and Redis database 15. The load and stall fixtures clear data in those test services. Copy `benchmarks/lifecycle.py` and `benchmarks/stalls.py` to the archived baseline to use identical cases.

```sh
python -m benchmarks.lifecycle
python -m benchmarks.run --users 10 50 --shared
python -m benchmarks.stalls
python -m benchmarks.fragments
```

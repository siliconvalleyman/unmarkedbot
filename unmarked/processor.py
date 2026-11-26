import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import sys
import time
from collections import OrderedDict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.parse import urljoin

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, TCPConnector, web

from unmarked.config import MB, Config
from unmarked.errors import Code, Failure, provider_rate
from unmarked.formats import is_audio_output
from unmarked.resources import Resources, headroom, resources
from unmarked.urls import needs_resolution, normalize, redirect_target, shared_cache_allowed

ID = re.compile(r"^[0-9a-f]{32}$")
OUTPUTS = {"inspect", "auto", "video"}
RESOLUTION = re.compile(r"[1-9][0-9]{0,5}")


def work_path(spool: Path, attempt: str) -> Path:
    if not ID.fullmatch(attempt):
        raise web.HTTPBadRequest()
    return spool / attempt


def disk_exceeded(path: Path, ceiling: int, reserve: int) -> bool:
    if shutil.disk_usage(path).free < reserve:
        return True
    total = 0
    for folder, _, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += (Path(folder) / name).lstat().st_size
            except FileNotFoundError:
                continue
            if total > ceiling:
                return True
    return False


def stale_attempts(spool: Path, protected: frozenset[Path], max_age: float) -> list[Path]:
    deadline = time.time() - max_age
    stale = []
    for path in spool.iterdir():
        if path not in protected and ID.fullmatch(path.name) and not path.is_symlink():
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime < deadline:
                    stale.append(path)
    return stale


async def terminate(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        if os.name == "nt":
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/T",
                    "/F",
                    "/PID",
                    str(process.pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(killer.wait(), timeout=3)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        killer.kill()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(killer.wait(), timeout=1)
            except OSError:
                pass
            if process.returncode is None:
                process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), timeout=2)


async def run_child(request: dict, path: Path, config: Config) -> dict:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join(str(Path(part).absolute()) for part in sys.path if part),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "HOME": str(path),
        "TMPDIR": str(path),
        "TEMP": str(path),
        "TMP": str(path),
        "PROXY_URL": config.proxy_url,
        "MAX_ATTACHMENTS": str(config.max_attachments),
        "GENERIC_HOSTS": config.generic_hosts,
        "UNMARKED_FFMPEG_THREADS": str(request.get("threads", 2)),
        "UNMARKED_MEDIA_TOOL_TIMEOUT": str(config.media_tool_timeout),
    }
    request = {**request, "spawn_started": time.perf_counter()}
    disk_seconds = 0.0

    async def exceeds_budget() -> bool:
        nonlocal disk_seconds
        start = time.perf_counter()
        try:
            return await asyncio.to_thread(
                disk_exceeded, path, request["budget"], config.disk_reserve_mb * MB
            )
        finally:
            disk_seconds += time.perf_counter() - start

    p = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "unmarked.media_child",
        cwd=path,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=os.name != "nt",
    )
    communicate = asyncio.create_task(p.communicate(json.dumps(request).encode()))
    try:
        timeout = (
            min(config.inspection_timeout, config.download_timeout)
            if request["output"] == "inspect"
            else config.download_timeout
        )
        async with asyncio.timeout(timeout):
            while True:
                done, _ = await asyncio.wait([communicate], timeout=1)
                if done:
                    output, _ = communicate.result()
                    break
                if await exceeds_budget():
                    return {"error": Code.DISK.value, "stage": "disk_checks"}
        if p.returncode:
            return {"error": Code.PROCESS.value, "stage": "child_start"}
        if await exceeds_budget():
            return {"error": Code.DISK.value, "stage": "disk_checks"}
        result = json.loads(output)
        result.setdefault("timings", {})["disk_checks"] = disk_seconds
        return result
    except TimeoutError:
        return {"error": Code.TIMEOUT.value, "stage": "processor_rpc"}
    finally:
        if p.returncode is None or (os.name != "nt" and not communicate.done()):
            await terminate(p)
        if not communicate.done():
            communicate.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await communicate


def make_app(config: Config) -> web.Application:
    app = web.Application(client_max_size=16384)
    spool = config.spool.resolve()
    spool.mkdir(exist_ok=True, parents=True)
    capacity = asyncio.Semaphore(config.processor_concurrency)
    active: set[Path] = set()
    cleanup_requested: set[Path] = set()
    snapshots: OrderedDict[str, tuple[float, dict]] = OrderedDict()
    sample: Resources | None = None
    sampling = asyncio.Lock()
    slot_limit = config.processor_concurrency
    outbound = web.AppKey("redirect_http", ClientSession)

    async def redirect_pool(application):
        async with ClientSession(
            connector=TCPConnector(limit=16),
            timeout=ClientTimeout(total=5, connect=3),
            cookie_jar=DummyCookieJar(),
            trust_env=False,
        ) as http:
            application[outbound] = http
            yield

    app.cleanup_ctx.append(redirect_pool)

    async def resolve(req):
        try:
            body = await req.json()
            if not isinstance(body, dict) or not isinstance(body.get("url"), str):
                raise web.HTTPBadRequest()
            link = normalize(body["url"], config.extra_hosts)
            visited: set[str] = set()
            async with asyncio.timeout(10):
                while needs_resolution(link):
                    if link.url in visited or len(visited) >= 8:
                        raise Failure(Code.UNAVAILABLE)
                    visited.add(link.url)
                    async with app[outbound].get(
                        link.url, proxy=config.proxy_url, allow_redirects=False
                    ) as response:
                        if response.status == 429:
                            raise provider_rate(response.headers.get("Retry-After", ""))
                        if response.status in (401, 403):
                            raise Failure(Code.RESTRICTED)
                        if response.status >= 500:
                            raise Failure(Code.NETWORK)
                        location = response.headers.get("Location")
                        if response.status not in (301, 302, 303, 307, 308) or not location:
                            raise Failure(Code.UNAVAILABLE)
                        link = redirect_target(link, urljoin(link.url, location), config.extra_hosts)
            return web.json_response({"url": link.url})
        except Failure as exc:
            return web.json_response({"error": exc.code.value, "retry_after": exc.retry_after})
        except TimeoutError:
            return web.json_response({"error": Code.TIMEOUT.value})
        except ClientError:
            return web.json_response({"error": Code.NETWORK.value})
        except (TypeError, ValueError) as exc:
            raise web.HTTPBadRequest() from exc

    children: set[Path] = set()

    async def process(req):
        nonlocal sample, slot_limit
        path = work_path(spool, req.match_info["attempt"])
        data = await req.json()
        limit = data.get("limit")
        output = data.get("output")
        if (
            type(limit) is not int
            or not MB <= limit <= 2000 * MB
            or not isinstance(output, str)
            or not (output in OUTPUTS or is_audio_output(output) or RESOLUTION.fullmatch(output))
        ):
            raise web.HTTPBadRequest()
        try:
            link = normalize(data.get("url", ""), config.extra_hosts)
        except (Failure, AttributeError) as exc:
            raise web.HTTPBadRequest() from exc
        if sample is None or time.monotonic() - sample.sampled_at > 2:
            async with sampling:
                if sample is None or time.monotonic() - sample.sampled_at > 2:
                    current = await asyncio.to_thread(resources)
                    slot_limit = headroom(
                        sample,
                        current,
                        config.processor_concurrency,
                        len(active),
                        config.processor_bandwidth_mbps * 125_000,
                    )
                    sample = current
        assert sample is not None
        if capacity.locked() or len(active) >= slot_limit:
            return web.json_response({"error": Code.BUSY.value, "stage": "processor_capacity"})
        async with capacity:
            budget = config.spool_budget_mb * MB // config.processor_concurrency
            disk = await asyncio.to_thread(shutil.disk_usage, spool)
            budget = min(budget, (disk.free - config.disk_reserve_mb * MB) // config.processor_concurrency)
            if budget < 8 * MB:
                return web.json_response({"error": Code.DISK.value, "stage": "disk_checks"})
            if len(active) >= slot_limit:
                return web.json_response({"error": Code.BUSY.value, "stage": "processor_capacity"})
            if path in active:
                raise web.HTTPConflict()
            active.add(path)
            created = keep = False
            mkdir = asyncio.create_task(asyncio.to_thread(path.mkdir, mode=0o750))
            try:
                try:
                    await asyncio.shield(mkdir)
                    created = True
                except FileExistsError as exc:
                    raise web.HTTPConflict() from exc
                except asyncio.CancelledError:
                    with contextlib.suppress(OSError):
                        await mkdir
                        created = True
                    raise
                rate = config.processor_bandwidth_mbps * 125_000 // config.processor_concurrency
                threads = max(1, min(4, int(sample.cores / max(1, slot_limit))))
                fragments = (
                    min(config.fragment_concurrency, max(1, rate // MB))
                    if rate
                    else config.fragment_concurrency
                )
                payload: dict = {
                    "limit": limit,
                    "output": data["output"],
                    "url": link.url,
                    "budget": budget,
                    "threads": threads,
                    "fragments": fragments,
                    "rate": rate,
                }
                cacheable = shared_cache_allowed(link.url, link.platform)
                if cacheable and output not in ("inspect", "auto"):
                    item = snapshots.pop(link.url, None)
                    if item and item[0] > time.monotonic():
                        snapshots[link.url] = item
                        payload["snapshot"] = item[1]
                children.add(path)
                try:
                    result = await run_child(payload, path, config)
                finally:
                    children.discard(path)
                if (snapshot := result.pop("_snapshot", None)) and cacheable:
                    if isinstance(snapshot, dict) and len(json.dumps(snapshot)) <= 12_000:
                        snapshots[link.url] = (time.monotonic() + 90, snapshot)
                        snapshots.move_to_end(link.url)
                        while len(snapshots) > 192:
                            snapshots.popitem(last=False)
                keep = "files" in result
                return web.json_response(result)
            except (OSError, ValueError):
                return web.json_response({"error": Code.PROCESS.value, "stage": "processor_io"})
            finally:
                active.discard(path)
                remove_requested = path in cleanup_requested
                cleanup_requested.discard(path)
                if created and (remove_requested or not keep):
                    await asyncio.to_thread(shutil.rmtree, path, True)

    async def remove(req):
        path = work_path(spool, req.match_info["attempt"])
        if path in active:
            cleanup_requested.add(path)
        else:
            await asyncio.to_thread(shutil.rmtree, path, True)
        return web.Response(status=204)

    reap_lock = asyncio.Lock()

    async def cleanup():
        async with reap_lock:
            for url, entry in list(snapshots.items()):
                if entry[0] <= time.monotonic():
                    snapshots.pop(url, None)
            expired = await asyncio.to_thread(
                stale_attempts, spool, frozenset(active), config.job_timeout + 120
            )
            for path in expired:
                if path not in active:
                    await asyncio.to_thread(shutil.rmtree, path, True)

    async def reap(application):
        async def loop():
            while True:
                await asyncio.sleep(60)
                await cleanup()

        task = asyncio.create_task(loop())
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    app.cleanup_ctx.append(reap)

    async def cleanup_request(req):
        await cleanup()
        return web.json_response({"complete": True})

    def tools():
        installed = {}
        for package in ("yt-dlp", "gallery-dl"):
            with contextlib.suppress(PackageNotFoundError):
                installed[package] = version(package)
        return installed, bool(shutil.which("ffmpeg")), bool(shutil.which("ffprobe"))

    installed, ffmpeg, ffprobe = tools()
    health_sample: Resources | None = None
    health_values: tuple[float | None, float | None, float | None] = (None, None, None)

    async def health(req):
        from unmarked.monitor import utilization

        nonlocal health_sample, health_values
        disk = await asyncio.to_thread(shutil.disk_usage, spool)
        if health_sample is None or time.monotonic() - health_sample.sampled_at >= 5:
            current = await asyncio.to_thread(resources)
            if health_sample is None or current.sampled_at > health_sample.sampled_at:
                health_values = utilization(health_sample, current)
                health_sample = current
        available = disk.free > config.disk_reserve_mb * MB
        cpu, memory, receive = health_values
        return web.json_response(
            {
                "active": len(active),
                "children": len(children),
                "free_bytes": disk.free,
                "total_bytes": disk.total,
                "slots": slot_limit,
                "cpu": cpu,
                "memory": memory,
                "receive": receive,
                "ready": available,
                "extractors": installed,
                "ffmpeg": ffmpeg,
                "ffprobe": ffprobe,
            },
            status=200 if available else 503,
        )

    app.router.add_post("/cleanup", cleanup_request)
    app.router.add_post("/attempt/{attempt}", process)
    app.router.add_post("/resolve", resolve)
    app.router.add_delete("/attempt/{attempt}", remove)
    app.router.add_get("/health", health)
    return app


if __name__ == "__main__":
    settings = Config()
    web.run_app(
        make_app(settings),
        host=settings.processor_host,
        port=settings.processor_port,
        access_log=None,
        handler_cancellation=True,
    )

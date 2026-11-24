import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path

from aiohttp import web

from unmarked.config import MB, Config
from unmarked.errors import Code, Failure
from unmarked.resources import Resources, headroom, resources
from unmarked.urls import normalize

ID = re.compile(r"^[0-9a-f]{32}$")
OUTPUTS = {"inspect", "auto", "mp3", "m4a", "2160", "1440", "1080", "720", "480", "360"}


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
    }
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
        async with asyncio.timeout(config.download_timeout):
            while True:
                done, _ = await asyncio.wait([communicate], timeout=1)
                if done:
                    output, _ = communicate.result()
                    break
                if await asyncio.to_thread(
                    disk_exceeded, path, request["budget"], config.disk_reserve_mb * MB
                ):
                    return {"error": Code.DISK.value}
        if p.returncode:
            return {"error": Code.PROCESS.value}
        return json.loads(output)
    except TimeoutError:
        return {"error": Code.TIMEOUT.value}
    finally:
        if p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                if os.name != "nt":
                    os.killpg(p.pid, signal.SIGKILL)
                else:
                    await asyncio.to_thread(
                        subprocess.run,
                        ["taskkill", "/T", "/F", "/PID", str(p.pid)],
                        capture_output=True,
                        check=False,
                    )
                    if p.returncode is None:
                        p.kill()
            await p.wait()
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
    snapshots: OrderedDict[str, tuple[float, dict]] = OrderedDict()
    sample: Resources | None = None
    slot_limit = config.processor_concurrency

    async def process(req):
        nonlocal sample, slot_limit
        path = work_path(spool, req.match_info["attempt"])
        data = await req.json()
        limit = data.get("limit")
        if type(limit) is not int or not MB <= limit <= 2000 * MB or data.get("output") not in OUTPUTS:
            raise web.HTTPBadRequest()
        try:
            link = normalize(data.get("url", ""), config.extra_hosts)
        except (Failure, AttributeError) as exc:
            raise web.HTTPBadRequest() from exc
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
        if capacity.locked() or len(active) >= slot_limit:
            return web.json_response({"error": Code.RATE.value})
        async with capacity:
            budget = config.spool_budget_mb * MB // config.processor_concurrency
            disk = await asyncio.to_thread(shutil.disk_usage, spool)
            if disk.free < config.disk_reserve_mb * MB + budget or limit * 3 > budget:
                return web.json_response({"error": Code.DISK.value})
            if len(active) >= slot_limit:
                return web.json_response({"error": Code.RATE.value})
            try:
                path.mkdir(mode=0o750)
            except FileExistsError as exc:
                raise web.HTTPConflict() from exc
            active.add(path)
            try:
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
                if data["output"] not in ("inspect", "auto"):
                    item = snapshots.pop(link.url, None)
                    if item and item[0] > time.monotonic():
                        snapshots[link.url] = item
                        payload["snapshot"] = item[1]
                result = await run_child(payload, path, config)
                if snapshot := result.pop("_snapshot", None):
                    if isinstance(snapshot, dict) and len(json.dumps(snapshot)) <= 12_000:
                        snapshots[link.url] = (time.monotonic() + 90, snapshot)
                        snapshots.move_to_end(link.url)
                        while len(snapshots) > 192:
                            snapshots.popitem(last=False)
                return web.json_response(result)
            except (OSError, ValueError):
                return web.json_response({"error": Code.PROCESS.value})
            finally:
                active.discard(path)

    async def remove(req):
        path = work_path(spool, req.match_info["attempt"])
        if path not in active and path.is_dir() and not path.is_symlink():
            await asyncio.to_thread(shutil.rmtree, path, True)
        return web.Response(status=204)

    async def reap(application):
        async def loop():
            while True:
                await asyncio.sleep(60)
                for url, entry in list(snapshots.items()):
                    if entry[0] <= time.monotonic():
                        snapshots.pop(url, None)
                max_age = config.download_timeout + config.telegram_timeout * config.max_attachments + 600
                for path in spool.iterdir():
                    try:
                        if (
                            ID.fullmatch(path.name)
                            and path not in active
                            and not path.is_symlink()
                            and time.time() - path.stat().st_mtime > max_age
                        ):
                            await asyncio.to_thread(shutil.rmtree, path, True)
                    except FileNotFoundError:
                        continue

        task = asyncio.create_task(loop())
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    app.cleanup_ctx.append(reap)

    async def health(req):
        disk = await asyncio.to_thread(shutil.disk_usage, spool)
        available = disk.free > config.disk_reserve_mb * MB
        return web.json_response(
            {
                "active": len(active),
                "free_bytes": disk.free,
                "slots": slot_limit,
                "memory": sample.memory if sample else None,
                "cpu_usec": sample.cpu_usec if sample else None,
            },
            status=200 if available else 503,
        )

    app.router.add_post("/attempt/{attempt}", process)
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

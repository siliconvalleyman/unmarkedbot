import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from aiohttp import web

from unmarked.config import MB, Config
from unmarked.errors import Code, Failure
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

    async def process(req):
        path = work_path(spool, req.match_info["attempt"])
        data = await req.json()
        limit = data.get("limit")
        if type(limit) is not int or not MB <= limit <= 2000 * MB or data.get("output") not in OUTPUTS:
            raise web.HTTPBadRequest()
        try:
            normalize(data.get("url", ""), config.extra_hosts)
        except (Failure, AttributeError) as exc:
            raise web.HTTPBadRequest() from exc
        if capacity.locked():
            return web.json_response({"error": Code.RATE.value})
        async with capacity:
            budget = config.spool_budget_mb * MB // config.processor_concurrency
            if shutil.disk_usage(spool).free < config.disk_reserve_mb * MB + budget or limit * 3 > budget:
                return web.json_response({"error": Code.DISK.value})
            try:
                path.mkdir(mode=0o750)
            except FileExistsError as exc:
                raise web.HTTPConflict() from exc
            active.add(path)
            try:
                payload = {"limit": limit, "output": data["output"], "url": data["url"], "budget": budget}
                return web.json_response(await run_child(payload, path, config))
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
            import time

            while True:
                await asyncio.sleep(60)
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
        available = shutil.disk_usage(spool).free > config.disk_reserve_mb * MB
        return web.json_response(
            {"active": len(active), "free_bytes": shutil.disk_usage(spool).free},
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

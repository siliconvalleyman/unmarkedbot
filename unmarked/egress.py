import asyncio
import contextlib
import json
import re
import socket
from collections import OrderedDict, deque
from collections.abc import Callable
from time import monotonic, perf_counter
from urllib.parse import urlunsplit

from unmarked.config import Config
from unmarked.errors import Failure, configure_logging, log
from unmarked.urls import http_parts, public_address

HEADER = re.compile(rb"^[!#$%&'*+.^_`|~0-9a-zA-Z-]+$")
IDLE_SECONDS = 60
HOP_HEADERS = {
    b"host",
    b"connection",
    b"proxy-connection",
    b"proxy-authorization",
    b"keep-alive",
    b"upgrade",
    b"te",
    b"transfer-encoding",
    b"trailer",
    b"content-length",
    b"expect",
}


async def resolve_public(host: str, port: int) -> list[tuple[int, str]]:
    results = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys((int(family), str(addr[0])) for family, _, _, _, addr in results))
    if not addresses or any(not public_address(address) for _, address in addresses):
        raise ValueError("destination refused")
    return addresses


class DNSCache:
    def __init__(self, ttl: float = 15, capacity: int = 512):
        self.ttl = ttl
        self.capacity = capacity
        self.entries: OrderedDict[tuple[str, int], tuple[float, list[tuple[int, str]]]] = OrderedDict()
        self.pending: dict[tuple[str, int], asyncio.Task] = {}
        self.dns = deque[float](maxlen=512)
        self.tcp = deque[float](maxlen=512)
        self.hits = 0

    async def get(self, host: str, port: int) -> list[tuple[int, str]]:
        key = host, port
        if entry := self.entries.pop(key, None):
            if entry[0] > monotonic():
                self.entries[key] = entry
                self.hits += 1
                return entry[1]
        if key not in self.pending:
            self.pending[key] = asyncio.create_task(self.refresh(key))
            self.pending[key].add_done_callback(observe_result)
        return await asyncio.shield(self.pending[key])

    async def refresh(self, key):
        started = perf_counter()
        try:
            async with asyncio.timeout(3):
                records = await resolve_public(*key)
            self.entries[key] = monotonic() + self.ttl, records
            if len(self.entries) > self.capacity:
                self.entries.popitem(last=False)
            return records
        finally:
            self.dns.append(perf_counter() - started)
            self.pending.pop(key, None)


def observe_result(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


DNS = DNSCache()


async def connect_public(host: str, port: int, cache: DNSCache = DNS):
    addresses = list(await cache.get(host, port))
    if addresses:
        family = addresses[0][0]
        for index, (other, _) in enumerate(addresses[1:], 1):
            if other != family:
                addresses.insert(1, addresses.pop(index))
                break
    pending: set[asyncio.Task] = set()
    started = perf_counter()
    try:
        async with asyncio.timeout(4):
            while pending or addresses:
                if addresses and not pending:
                    family, address = addresses.pop(0)
                    pending.add(asyncio.create_task(asyncio.open_connection(address, port, family=family)))
                can_add = bool(addresses and len(pending) < 2)
                done, _ = await asyncio.wait(
                    pending, timeout=0.25 if can_add else None, return_when=asyncio.FIRST_COMPLETED
                )
                winner = None
                for task in done:
                    pending.remove(task)
                    try:
                        connection = task.result()
                    except OSError:
                        continue
                    if winner is None:
                        winner = connection
                    else:
                        connection[1].close()
                if winner is not None:
                    return winner
                if can_add:
                    family, address = addresses.pop(0)
                    pending.add(asyncio.create_task(asyncio.open_connection(address, port, family=family)))
    finally:
        cache.tcp.append(perf_counter() - started)
        for task in pending:
            task.cancel()
        for result in await asyncio.gather(*pending, return_exceptions=True):
            if isinstance(result, tuple):
                result[1].close()
    raise OSError("destination unavailable")


def parse_request(raw: bytes) -> tuple[str, str, int, bytes | None]:
    if len(raw) > 32768:
        raise ValueError("header limit")
    first, *headers = raw[:-4].split(b"\r\n")
    method, target, version = first.decode("ascii").split(" ")
    if version not in ("HTTP/1.0", "HTTP/1.1"):
        raise ValueError("HTTP version refused")
    if method == "CONNECT":
        parts, host = http_parts("https://" + target)
        if parts.port != 443 or parts.path or parts.query or parts.fragment:
            raise ValueError("invalid CONNECT authority")
        return method, host, 443, None
    if method not in ("GET", "HEAD"):
        raise ValueError("proxy method refused")
    parts, host = http_parts(target)
    if parts.scheme != "http" or parts.fragment:
        raise ValueError("invalid HTTP target")
    forwarded = []
    connection: set[bytes] = set()
    for header in headers:
        key, sep, val = header.partition(b":")
        if not sep or not HEADER.fullmatch(key) or any(c < 32 and c != 9 or c == 127 for c in val):
            raise ValueError("invalid header")
        key = key.lower()
        if key in (b"transfer-encoding", b"upgrade") or (key == b"content-length" and val.strip() != b"0"):
            raise ValueError("request body refused")
        if key in (b"connection", b"proxy-connection"):
            connection.update(value.strip().lower() for value in val.split(b","))
        forwarded.append((key, val))
    origin = urlunsplit(("", "", parts.path or "/", parts.query, ""))
    authority = f"[{host}]" if ":" in host else host
    request = [f"{method} {origin} HTTP/1.1".encode(), f"Host: {authority}".encode(), b"Connection: close"]
    request.extend(key + b":" + val for key, val in forwarded if key not in HOP_HEADERS | connection)
    return method, host, 80, b"\r\n".join(request) + b"\r\n\r\n"


async def relay(
    source: asyncio.StreamReader,
    destination: asyncio.StreamWriter,
    activity: Callable[[], None] | None = None,
) -> None:
    while True:
        async with asyncio.timeout(None if activity else IDLE_SECONDS):
            chunk = await source.read(65536)
        if not chunk:
            break
        if activity:
            activity()
        destination.write(chunk)
        async with asyncio.timeout(IDLE_SECONDS):
            await destination.drain()
    if destination.can_write_eof():
        destination.write_eof()


async def tunnel(reader, writer, upstream, peer) -> None:
    last_activity = monotonic()

    def mark_activity() -> None:
        nonlocal last_activity
        last_activity = monotonic()

    async with asyncio.TaskGroup() as group:
        pending = {
            group.create_task(relay(reader, peer, mark_activity)),
            group.create_task(relay(upstream, writer, mark_activity)),
        }
        while pending:
            remaining = IDLE_SECONDS - (monotonic() - last_activity)
            if remaining <= 0:
                raise TimeoutError("idle tunnel")
            _, pending = await asyncio.wait(pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = None
    started = False
    try:
        async with asyncio.timeout(10):
            raw = await reader.readuntil(b"\r\n\r\n")
            method, host, port, request = parse_request(raw)
            upstream, peer = await connect_public(host, port)
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
        else:
            assert request is not None
            peer.write(request)
            await peer.drain()
        started = True
        if method == "CONNECT":
            await tunnel(reader, writer, upstream, peer)
        else:
            await relay(upstream, writer)
    except (
        ValueError,
        Failure,
        OSError,
        TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
        ExceptionGroup,
    ):
        if not started:
            with contextlib.suppress(OSError):
                writer.write(b"HTTP/1.1 403 Destination refused\r\nConnection: close\r\n\r\n")
                await writer.drain()
    finally:
        if peer:
            peer.close()
        writer.close()


async def serve(config: Config) -> None:
    capacity = asyncio.Semaphore(128)

    async def accept(reader, writer):
        if capacity.locked():
            writer.close()
            return
        async with capacity:
            await handle(reader, writer)

    async def report():
        while True:
            await asyncio.sleep(30)
            summary: dict[str, int | dict] = {"dns_hits": DNS.hits}
            DNS.hits = 0
            for label, samples in (("dns", DNS.dns), ("tcp", DNS.tcp)):
                ordered = sorted(samples)
                samples.clear()
                if ordered:
                    summary[label] = {
                        "samples": len(ordered),
                        **{
                            f"p{p}_ms": round(ordered[(len(ordered) - 1) * p // 100] * 1000, 2)
                            for p in (50, 95, 99)
                        },
                    }
            if len(summary) > 1:
                log.info("egress_timing %s", json.dumps(summary))

    server = await asyncio.start_server(accept, config.proxy_host, config.proxy_port, limit=32768)
    task = asyncio.create_task(report())
    try:
        async with server:
            await server.serve_forever()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    settings = Config()
    configure_logging(settings.log_level)
    asyncio.run(serve(settings))

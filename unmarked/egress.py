import asyncio
import contextlib
import re
import socket
from urllib.parse import urlunsplit

from unmarked.config import Config
from unmarked.errors import Failure
from unmarked.urls import http_parts, public_address

HEADER = re.compile(rb"^[!#$%&'*+.^_`|~0-9a-zA-Z-]+$")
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


async def connect_public(host: str, port: int):
    for family, address in await resolve_public(host, port):
        try:
            async with asyncio.timeout(4):
                return await asyncio.open_connection(address, port, family=family)
        except (OSError, TimeoutError):
            continue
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


async def relay(source: asyncio.StreamReader, destination: asyncio.StreamWriter) -> None:
    while True:
        async with asyncio.timeout(60):
            chunk = await source.read(65536)
            if not chunk:
                break
            destination.write(chunk)
            await destination.drain()
    if destination.can_write_eof():
        destination.write_eof()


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
            async with asyncio.TaskGroup() as group:
                group.create_task(relay(reader, peer))
                group.create_task(relay(upstream, writer))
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

    server = await asyncio.start_server(accept, config.proxy_host, config.proxy_port, limit=32768)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve(Config()))

import os
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Resources:
    cores: float
    memory: int | None
    memory_limit: int | None
    cpu_usec: int | None
    sampled_at: float
    received_bytes: int | None = None


def resources(root: Path = Path("/sys/fs/cgroup")) -> Resources:
    cores = float(os.cpu_count() or 1)
    memory = limit = cpu = None
    received = None
    try:
        quota, period = (root / "cpu.max").read_text().split()
        if quota != "max":
            cores = min(cores, int(quota) / int(period))
    except (OSError, ValueError, ZeroDivisionError):
        pass
    try:
        memory = int((root / "memory.current").read_text())
        value = (root / "memory.max").read_text().strip()
        limit = None if value == "max" else int(value)
    except (OSError, ValueError):
        pass
    try:
        cpu = int(dict(line.split() for line in (root / "cpu.stat").read_text().splitlines())["usage_usec"])
    except (OSError, ValueError, KeyError):
        pass
    try:
        rows = Path("/proc/net/dev").read_text().splitlines()[2:]
        interfaces = [row.split(":", 1) for row in rows]
        received = sum(int(values.split()[0]) for name, values in interfaces if name.strip() != "lo")
    except (OSError, ValueError, IndexError):
        pass
    return Resources(cores, memory, limit, cpu, time.monotonic(), received)


def headroom(
    previous: Resources | None,
    current: Resources,
    ceiling: int,
    active: int,
    bandwidth: int = 0,
) -> int:
    if current.memory is not None and current.memory_limit is not None:
        free_slots = max(0, (current.memory_limit - current.memory) // 160_000_000)
        ceiling = min(ceiling, max(1, active + free_slots))
    if previous and current.cpu_usec is not None and previous.cpu_usec is not None and active > 1:
        elapsed_cpu = (current.cpu_usec - previous.cpu_usec) / 1_000_000
        elapsed_wall = current.sampled_at - previous.sampled_at
        if elapsed_cpu > 0.9 * elapsed_wall * current.cores:
            ceiling = min(ceiling, active - 1)
    if (
        bandwidth
        and active > 1
        and previous
        and current.received_bytes is not None
        and previous.received_bytes is not None
    ):
        elapsed_wall = current.sampled_at - previous.sampled_at
        if current.received_bytes - previous.received_bytes > 0.9 * bandwidth * elapsed_wall:
            ceiling = min(ceiling, active - 1)
    return max(1, ceiling)

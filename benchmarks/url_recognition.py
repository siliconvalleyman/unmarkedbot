"""Measure local URL recognition on a short message and a dense Telegram message."""

import argparse
import json
import statistics
from time import perf_counter_ns

from unmarked.urls import find_links


def dense_message():
    parts = []
    entities = []
    offset = 0
    for index in range(100):
        prefix = "🎬 "
        url = f"https://www.instagram.com/p/Test{index}/"
        part = f"{prefix}{url} "
        if index % 2 == 0:
            entities.append((offset + 3, len(url), url))
        offset += len(part.encode("utf-16-le")) // 2
        parts.append(part)
    return "".join(parts), entities


def measure(name, message, entities, expected, runs):
    assert len(find_links(message, entities, 128)) == expected
    for _ in range(200):
        find_links(message, entities, 128)
    samples = []
    for _ in range(runs):
        started = perf_counter_ns()
        find_links(message, entities, 128)
        samples.append((perf_counter_ns() - started) / 1000)
    percentiles = statistics.quantiles(samples, n=100, method="inclusive")
    return {
        "case": name,
        "samples": runs,
        "p50_us": round(percentiles[49], 2),
        "p95_us": round(percentiles[94], 2),
        "p99_us": round(percentiles[98], 2),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=4000)
    args = parser.parse_args()
    if args.runs < 2:
        parser.error("--runs must be at least 2")
    print(json.dumps(measure("one link", "🎬 https://www.instagram.com/p/Test/", [], 1, args.runs)))
    print(json.dumps(measure("dense message", *dense_message(), 100, args.runs)))

"""Activity timeline and sparkline. Written by the executor agent (qwen3:8b)."""

from __future__ import annotations


def buckets(
    timestamps: list[float], now: float, width_s: float = 60.0, count: int = 30
) -> list[int]:
    buckets = [0] * count
    for ts in timestamps:
        age = now - ts
        if age < 0 or age >= width_s * count:
            continue
        bucket_index = count - 1 - int(age // width_s)
        buckets[bucket_index] += 1
    return buckets


def sparkline(counts: list[int]) -> str:
    if not counts:
        return ""
    max_count = max(counts)
    if max_count == 0:
        return " " * len(counts)
    symbols = " ▁▂▃▄▅▆▇█"
    result = []
    for count in counts:
        scale = round(count / max_count * 8)
        result.append(symbols[scale])
    return "".join(result)

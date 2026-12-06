"""Relative operating weights for hotspot sampling; they are not audience shares."""
import json
from collections import Counter
from datetime import date
from functools import lru_cache
from pathlib import Path


_POLICY_PATH = Path(__file__).resolve().parents[1] / "integrations/dsh/hotspot-collector/lib/radar-policy.json"
_POLICY = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
PLATFORM_WEIGHTS = _POLICY["platform_weights"]
DAILY_ESTIMATE_CNY = _POLICY["daily_estimate_cny"]


def official_rank(row):
    """Only a positive position delivered by a platform ranking is comparable within it."""
    rank = row.get("rank")
    if row.get("kind") == "平台热榜" and type(rank) is int and rank > 0:
        return rank
    return None


def calendar_offset(day, slots_per_day):
    """Use the batch's Beijing calendar date, including when replaying a saved batch."""
    return (date.fromisoformat(str(day)) - date(1970, 1, 1)).days * slots_per_day


@lru_cache(maxsize=256)
def _weighted_cycle(platforms):
    slots = []
    for platform in platforms:
        weight = PLATFORM_WEIGHTS.get(platform, 1)
        slots.extend(((2 * n + 1) / weight, -weight, platform) for n in range(weight))
    return tuple(platform for _, _, platform in sorted(slots))


def next_platform(available, counts, offset=0):
    """Continue the weighted cycle from today's offset, counting actual attempts this batch."""
    platforms = tuple(sorted(available))
    cycle = _weighted_cycle(platforms)
    preceding = Counter(cycle[:offset % len(cycle)])

    def priority(platform):
        weight = PLATFORM_WEIGHTS.get(platform, 1)
        used = preceding[platform] + counts.get(platform, 0)
        return (2 * used + 1) / weight, -weight, platform

    return min(platforms, key=priority)

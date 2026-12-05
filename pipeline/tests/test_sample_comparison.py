from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sample_comparison import compare_samples


def sample(day, ids):
    return {"observed_at": f"2026-12-{day:02}T12:00:00+08:00", "source_id": "douyin", "search_types": ["video"],
            "publish_time": 7, "sort_type": 2, "sampling": {"limit": 3, "comment_limit": 5, "reply_limit": 2, "comment_pages": 1},
            "queries": [{"keyword": "签名", "state": "ok", "checks": [{"state": "ok"}]}],
            "works": [{"video_id": w, "comments": [{"comment_id": c} for c in cs]} for w, cs in ids]}


def test_counts_only_newly_observed_ids_against_latest_earlier_comparable_sample():
    current = sample(4, [("a", ["1", "2"]), ("b", ["1"])])
    previous = sample(3, [("a", ["1"]), ("c", [])])
    assert compare_samples(current, [previous, sample(1, []), current, sample(5, [])]) == {
        "state": "comparable", "previous_at": previous["observed_at"], "new_works": 1, "recurring_works": 1, "new_comments": 2}


def test_old_partial_or_different_settings_do_not_supply_a_baseline():
    current = sample(4, [])
    old = sample(3, [])
    deep, missing, bad = (deepcopy(old) for _ in range(3))
    deep["sampling"]["comment_pages"] = 2
    del missing["sampling"]
    bad["queries"][0]["state"] = "partial"
    assert compare_samples(current, [deep, missing, bad]) == {"state": "no_baseline"}
    assert compare_samples(bad, [old]) == {"state": "partial"}

import json
import sys
from collections import Counter
from datetime import date, timedelta
from math import gcd
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hotspot_radar import BatchBusy, batch_lock, run_batch, seeds_for
from hotspot_radar_priority import PLATFORM_WEIGHTS, calendar_offset, next_platform


DAY = date(2026, 12, 5)


def candidate(i, platform="dcloud", **fields):
    return {"platform": platform, "id": str(i), "title": f"问题 {i} 上传失败", "url": f"https://example.org/{platform}/{i}",
            "kind": "仓库近期更新", "can_inspect": True, **fields}


def render(report, path):
    (path / "map.html").write_text(report["status"], encoding="utf-8")


def test_same_batch_reuses_evidence_and_offline_report(tmp_path):
    calls = []

    def discover(db, *, deep, seeds):
        assert not deep and seeds
        rows = [candidate(i, platform) for i in range(5) for platform in ("qqchannel", "dcloud")]
        return [*rows, rows[0], candidate(99, can_inspect=False)], []

    def inspect(row):
        calls.append((row["platform"], row["id"]))
        return {"status": "ok", "excerpt": "反复上传三次，页面仍然报错。", "details_method": "post",
                "url": row["url"], "comments": []}

    result = run_batch(tmp_path, DAY, "daily", tmp_path/"test.sqlite", discover, inspect, render)
    assert result["inspected"] == result["attempted"] == result["planned"] == len(set(calls)) == 6
    assert {r["platform"] for r in result["items"]} == {"qqchannel", "dcloud"}
    assert result["candidate_count"] == 11 and result["status"] == "complete"
    out = tmp_path / DAY.isoformat() / "daily"
    (out/"map.html").unlink()
    again = run_batch(tmp_path, DAY, "daily", None, None, None, render)
    assert again == result and (out/"map.html").is_file() and len(calls) == 6
    assert json.loads((out/"report.json").read_text(encoding="utf-8")) == result


def test_different_batches_admit_each_original_once_and_revisit_next_day(tmp_path):
    calls = []
    def inspect(row):
        calls.append(row["id"])
        return {"status":"ok", "excerpt":"原帖实读", "url":row["url"]}

    def run(day, mode, rows):
        return run_batch(tmp_path, day, mode, None, lambda *a, **k:(rows, []), inspect, render)

    run(DAY, "daily", [candidate(1), candidate(2)])
    # A previous installation may have only its original per-batch archive.
    (tmp_path / DAY.isoformat() / "post-reads.sqlite3").unlink()
    report = run(DAY, "special", [candidate(1), candidate(999, url=candidate(2)["url"]+"?utm_source=other"), candidate(3)])
    assert calls == ["1", "2", "3"]
    assert report["dedup"]["same_day_skipped"] == 2 and report["inspected"] == 1
    report = run(DAY+timedelta(days=1), "daily", [candidate(1), candidate(4)])
    assert calls[-2:] == ["4", "1"]
    assert report["dedup"]["recent_revisits"] == 1


def test_concurrent_modes_share_preflight_claim_for_same_work(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    started, release = Event(), Event()
    calls = []
    def inspect(row):
        calls.append(row["id"])
        started.set()
        assert release.wait(8)
        return {"status":"ok", "excerpt":"可读正文"}
    def run(mode):
        return run_batch(tmp_path, DAY, mode, None, lambda *a, **k:([candidate(4)], []), inspect, render)
    with ThreadPoolExecutor(2) as pool:
        daily = pool.submit(run, "daily")
        try:
            assert started.wait(5)
            special = run("special")
        finally:
            release.set()
        assert daily.result()["inspected"] == 1
    assert calls == ["4"] and special["dedup"]["same_day_skipped"] == 1


def test_special_counts_only_evidence_and_stops_limited_platform(tmp_path):
    def discover(db, *, deep, seeds):
        assert deep
        return ([candidate(i, p) for p in ("dcloud", "qqchannel", "douyin") for i in range(3)],
                [{"platform":"v2ex", "status":"ok", "count":5}])

    calls = []
    def inspect(row):
        calls.append(row["platform"])
        if row["platform"] == "qqchannel":
            return {"status": "rate_limited", "note": "限流。"}
        if row["platform"] == "douyin":
            return {"status": "ok", "excerpt": ""}
        return {"status": "ok", "comments": [{"id":"1","text":"试过三次，找到了解法。"}]}

    report = run_batch(tmp_path, DAY, "special", None, discover, inspect, render)
    assert (report["planned"], report["inspected"], report["status"]) == (180, 3, "partial")
    assert calls.count("qqchannel") == 1
    assert all("url" in row for row in report["items"])
    assert report["issues"] and report["seeds"] == seeds_for(DAY)
    assert seeds_for(DAY) != seeds_for(date(2026,12,6))


def test_interrupt_does_not_resend_uncertain_request_on_resume(tmp_path):
    attempted = []
    def discover(db, *, deep, seeds):
        return [candidate(i) for i in range(12)], []

    def inspect(row):
        attempted.append(row["id"])
        if len(attempted) == 2:
            raise KeyboardInterrupt
        return {"status":"ok","excerpt":"具体操作记录"}

    with pytest.raises(KeyboardInterrupt):
        run_batch(tmp_path, DAY, "daily", None, discover, inspect, render)
    result = run_batch(tmp_path, DAY, "daily", None, None, inspect, render)
    assert result["inspected"] == 6 and result["attempted"] == 7
    assert len(set(attempted)) == len(attempted)
    assert any(issue["status"] == "interrupted" for issue in result["issues"])


def test_overlapping_run_is_rejected(tmp_path):
    with batch_lock(tmp_path):
        with pytest.raises(BatchBusy):
            with batch_lock(tmp_path):
                pytest.fail("second owner")


def test_weighted_platform_allocation_matches_policy_over_100_slots():
    counts = Counter()
    for _ in range(100):
        counts[next_platform(reversed(PLATFORM_WEIGHTS), counts)] += 1
    assert counts == PLATFORM_WEIGHTS


@pytest.mark.parametrize("slots", [6, 8])
@pytest.mark.parametrize("available", [tuple(PLATFORM_WEIGHTS), ("qqchannel","dcloud","superuser")])
def test_calendar_rotation_realizes_weights_across_days(slots, available):
    total_weight = sum(PLATFORM_WEIGHTS[p] for p in available)
    divisor = gcd(total_weight, slots)
    cumulative = Counter()
    for day_index in range(total_weight // divisor):
        batch = Counter()
        offset = calendar_offset(DAY + timedelta(days=day_index), slots)
        for _ in range(slots):
            source = next_platform(available, batch, offset)
            assert next_platform(reversed(available), batch, offset) == source
            batch[source] += 1
        cumulative.update(batch)
    assert cumulative == {p:PLATFORM_WEIGHTS[p] * slots // divisor for p in available}


def test_platform_selected_before_lane_and_rank_applies_within_one_source(tmp_path):
    def discover(db, *, deep, seeds):
        rows = []
        for platform in reversed(PLATFORM_WEIGHTS):
            for i in range(8, 0, -1):
                # QQ only has search position; foreign open-discovery results must
                # not force a domestic search candidate out of its allocated slot.
                ranked = platform != "qqchannel"
                rows.append(candidate(i, platform, title=seeds[0], seed="" if ranked else seeds[0],
                                      kind="平台热榜" if ranked else "社区搜索", rank=i))
        return rows, []

    report = run_batch(tmp_path, DAY, "daily", None, discover,
                       lambda _: {"status":"ok", "excerpt":"原帖实读"}, render)
    rows = report["items"]
    assert Counter(row["platform"] for row in rows) == {"douyin":2, "weibo":1, "zhihu":2, "qqchannel":1}
    assert [row["id"] for row in rows if row["platform"] == "douyin"] == ["1","2"]
    assert next(row["id"] for row in rows if row["platform"] == "qqchannel") == "8"


def test_discovery_rate_limit_keeps_observed_zhihu_text_and_suppresses_live_qq_read(tmp_path):
    def discover(db, *, deep, seeds):
        return [candidate(1, "qqchannel", discovery_blocked=True),
                candidate(2, "zhihu", discovery_blocked=True, summary="榜单实附原帖摘要"),
                candidate(3, "superuser")], []

    def inspect(row):
        assert row["platform"] != "qqchannel"
        if row["platform"] == "zhihu":
            assert not row["follow_comments"]
        return {"status":"ok","excerpt":"已观察到的内容"}

    report = run_batch(tmp_path, DAY, "daily", None, discover, inspect, render)
    assert [row["platform"] for row in report["items"]] == ["zhihu", "superuser"]

def test_manual_cli_requires_permission_for_new_network_batch(tmp_path, monkeypatch):
    import sys
    import pytest
    import hotspot_radar as radar

    output = tmp_path / "reports"
    monkeypatch.setattr(sys, "argv", ["hotspot_radar.py", "--out", str(output)])
    with pytest.raises(SystemExit) as denied:
        radar.main()
    assert denied.value.code == 2
    assert not output.exists()

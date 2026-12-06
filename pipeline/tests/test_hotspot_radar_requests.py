import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotspot_radar_sources as radar
from hotspot_radar_requests import DiscoveryReceipts, DiscoveryStopped


def test_online_request_shared_by_manual_daily_and_special_with_real_observation_time(tmp_path, monkeypatch):
    day = tmp_path / "2026-12-05"
    calls = []
    def search(keyword):
        calls.append(keyword)
        return [{"id": keyword or "top", "title":"标题", "summary":"联系 hi@example.com",
                 "author_key":"never-record-this", "can_read":False, "refine_query":"新搜索"}]
    monkeypatch.setattr(radar.zhihu, "search", search)
    monkeypatch.setattr(radar.time, "sleep", lambda _:None)
    first = DiscoveryReceipts(day)
    rows, stamp = radar.fetch_channel_page(first, "zhihu", " 报名 ", lambda:search("报名"))
    assert rows[0]["refine_query"] == "新搜索" and rows[0]["can_read"] is False
    daily = DiscoveryReceipts(day)
    one = list(radar._channel_posts("zhihu", ["报名", "材料"], False, daily))
    special = DiscoveryReceipts(day)
    two = list(radar._channel_posts("zhihu", ["报名", "材料", "审批"], True, special))
    assert calls == ["报名", "", "材料", "审批"]
    assert daily.stats("zhihu")["reused"] == 1 and special.stats("zhihu")["reused"] == 3
    assert one[1]["observed_at"] == two[1]["observed_at"] == stamp
    assert radar.inspect_candidate(two[1])["observed_at"] == stamp
    with sqlite3.connect(first.file) as conn:
        saved = str(conn.execute("SELECT result FROM discovery").fetchall())
    assert "example.com" not in saved and "never-record-this" not in saved
    # The following day and another platform are independent observations.
    radar.fetch_channel_page(DiscoveryReceipts(tmp_path / "2026-12-06"), "zhihu", "报名", lambda:search("报名"))
    radar.fetch_channel_page(special, "qqchannel", "报名", lambda:search("报名"))
    assert len(calls) == 6


def test_concurrent_inflight_request_and_interrupted_receipt_cannot_redispatch(tmp_path):
    seen, release = Event(), Event()
    first, second = DiscoveryReceipts(tmp_path), DiscoveryReceipts(tmp_path)
    def load():
        seen.set()
        assert release.wait(8)
        return []
    def again():
        pytest.fail("duplicate source operation")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(radar.fetch_channel_page, first, "qqchannel", "报名", load)
        assert seen.wait(8)
        try:
            with pytest.raises(DiscoveryStopped, match="回执未知"):
                radar.fetch_channel_page(second, "qqchannel", "报名", again)
        finally:
            release.set()
        assert pending.result()[0] == []
    assert radar.fetch_channel_page(second, "qqchannel", "报名", again)[0] == []

    def interrupted():
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        radar.fetch_channel_page(first, "qqchannel", "资料", interrupted)
    with pytest.raises(DiscoveryStopped, match="回执未知"):
        radar.fetch_channel_page(DiscoveryReceipts(tmp_path), "qqchannel", "资料", again)


def test_failures_and_rate_limit_remain_distinct_and_do_not_repeat(tmp_path):
    first, second = DiscoveryReceipts(tmp_path), DiscoveryReceipts(tmp_path)
    def error():
        raise RuntimeError("返回格式无法识别")
    def limited():
        raise RuntimeError("平台限流")
    def again():
        pytest.fail("replayed network failure")
    for ledger, send in [(first,error), (second,again)]:
        with pytest.raises(DiscoveryStopped, match="格式") as exc:
            radar.fetch_channel_page(ledger, "qqchannel", "报名", send)
        assert exc.value.kind == "unavailable"
    with pytest.raises(DiscoveryStopped, match="限流"):
        radar.fetch_channel_page(first, "qqchannel", "照片", limited)
    with pytest.raises(DiscoveryStopped, match="限流"):
        radar.fetch_channel_page(second, "qqchannel", "其他", again)
    assert first.stats("qqchannel") == dict(dispatched=2, reused=0, suppressed=0, failed=2)
    assert second.stats("qqchannel") == dict(dispatched=0, reused=0, suppressed=2, failed=0)


def test_public_requests_pagination_and_scope_survive_new_process(tmp_path, monkeypatch):
    calls = []
    def github(repo, path):
        calls.append((repo, path))
        return []
    def stack(path, params):
        calls.append((path, tuple(sorted(params.items()))))
        return [], False
    def v2ex():
        calls.append("v2ex")
        return []
    monkeypatch.setattr(radar, "_github", github)
    monkeypatch.setattr(radar, "_stack_page", stack)
    monkeypatch.setattr(radar, "fetch_v2ex", v2ex)
    monkeypatch.setattr(radar.time, "sleep", lambda _:None)
    for module in (radar.qq, radar.weibo, radar.zhihu):
        monkeypatch.setattr(module, "search", lambda seed:[])
    for deep in [False, False, True, True]:
        _, statuses = radar.collect_candidates(None, deep=deep, seeds=["报名"], cache_dir=tmp_path)
    assert len(calls) == len(set(calls))
    assert sum(isinstance(c,tuple) and c[0]=="dcloudio/uni-app" for c in calls) == 2
    assert len([c for c in calls if isinstance(c,tuple) and c[0]=="questions"]) == 7
    assert {s["discovery_requests"]["dispatched"] for s in statuses} == {0}
    assert all(s["discovery_requests"]["reused"] >= 1 for s in statuses if s["platform"] != "douyin")

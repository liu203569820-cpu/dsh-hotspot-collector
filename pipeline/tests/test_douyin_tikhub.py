"""TikHub 只读抖音适配器与每日 5 毛硬预算账本离线单测（不发起真实外网请求）。"""
from __future__ import annotations

import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import douyin_tikhub as th
from hotspot_service import create_app


HOST = "http://127.0.0.1:18791"
BJ = timezone(timedelta(hours=8))


def test_default_daily_budget_cap_is_strictly_under_50_fen_and_resets_at_beijing_midnight(tmp_path):
    clock = [datetime(2026, 12, 7, 23, 55, tzinfo=BJ)]
    budget = th.TikHubBudget(tmp_path / "budget.sqlite3", now_fn=lambda: clock[0])

    status0 = budget.status()
    assert status0["cap_cny"] == 0.5
    assert status0["cap_usd"] == 0.068
    assert status0["spent_usd"] == 0.0
    assert status0["day"] == "2026-12-07"

    # 6 次搜索 ($0.060) + 8 次读评 ($0.008) = $0.068 (<= ¥0.50)
    for _ in range(6):
        ok, ev = budget.reserve("search_video")
        assert ok and ev is not None
    for _ in range(8):
        ok, ev = budget.reserve("comment_list")
        assert ok and ev is not None

    # 达到硬上限：第 9 次读评与任何搜索均被拒绝
    assert budget.can_afford("comment_list") is False
    assert budget.reserve("comment_list") == (False, None)
    assert budget.reserve("search_general") == (False, None)
    st_full = budget.status()
    assert st_full["exhausted_for_comment"] is True
    assert st_full["exhausted_for_search"] is True
    assert st_full["spent_cny_est"] <= 0.50

    # 跨到北京时间次日 00:01 自动重置额度
    clock[0] = datetime(2026, 12, 8, 0, 1, tzinfo=BJ)
    st_next = budget.status()
    assert st_next["day"] == "2026-12-08"
    assert st_next["spent_usd"] == 0.0
    assert budget.reserve("search_general")[0] is True


def test_concurrent_budget_reservations_never_exceed_daily_cap(tmp_path):
    # $0.020 只够 2 次搜索
    budget = th.TikHubBudget(tmp_path / "race.sqlite3", cap_micro_usd=20_000)
    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        ok, _ = budget.reserve("search_video")
        results.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(results) == 2
    assert budget.status()["spent_usd"] == 0.02


def test_collect_search_comments_replies_contract_and_pii_scrubbing(tmp_path):
    calls = []
    secret_key = "fixture-test-never-leak-9999"

    def fake_requester(method, path, *, params=None, body=None, api_key="", timeout=20.0):
        assert api_key == secret_key
        calls.append((method, path, params, body))
        if path == "/api/v1/douyin/search/fetch_general_search_v1":
            return 200, {
                "code": 200,
                "data": {
                    "data": [
                        {"type": 99, "user_list": [{"uid": "skip"}]},
                        {
                            "aweme_info": {
                                "aweme_id": "1000000000000000011",
                                "aweme_type": 68,
                                "desc": "报名照片压缩交流 @私密昵称 13800138000",
                                "create_time": 1796500000,
                                "images": [{"uri": "img1"}],
                            }
                        },
                    ]
                },
            }
        if path == "/api/v1/douyin/app/v3/fetch_video_comments":
            # 确认始终发送官方默认 count=20，避免游标 bug
            assert params["count"] == 20
            if params["cursor"] == 0:
                return 200, {
                    "code": 200,
                    "data": {
                        "has_more": 1,
                        "cursor": 20,
                        "comments": [
                            {
                                "cid": "1001",
                                "text": "示例照片超过了大小限制 微信:abc12345",
                                "reply_comment_total": 2,
                                "user": {"uid": "90001", "nickname": "发言人甲"},
                            }
                        ],
                    },
                }
            return 200, {
                "code": 200,
                "data": {
                    "has_more": 0,
                    "cursor": 40,
                    "comments": [
                        {
                            "cid": "1002",
                            "text": "我也想了解一下",
                            "reply_comment_total": 0,
                            "user": {"uid": "90002", "nickname": "路人隐私名"},
                        }
                    ],
                },
            }
        if path == "/api/v1/douyin/app/v3/fetch_video_comment_replies":
            # 确认严格使用 item_id 而非 aweme_id，且 count=20
            assert params == {"item_id": "1000000000000000011", "comment_id": "1001", "cursor": 0, "count": 20}
            return 200, {
                "code": 200,
                "data": {
                    "has_more": 0,
                    "comments": [
                        {"cid": "2001", "text": "尺寸有限制吗？", "user": {"uid": "90001", "nickname": "发言人甲"}}
                    ],
                },
            }
        pytest.fail(f"Unexpected endpoint: {method} {path}")

    report = th.collect_douyin_tikhub(
        "报名照片压缩",
        limit=3,
        comment_limit=5,
        reply_limit=2,
        comment_pages=2,
        budget_db=tmp_path / "b.sqlite3",
        api_key=secret_key,
        requester=fake_requester,
    )

    assert report["state"] == "ok"
    assert len(calls) == 4  # 1 次综合搜索 + 2 页一级评论 + 1 次楼中楼
    assert report["works"][0]["kind"] == "image-text"
    assert report["works"][0]["url"] == "https://www.douyin.com/note/1000000000000000011"
    assert [c["comment_id"] for c in report["comments"]] == ["1001", "1002", "2001"]
    assert report["comments"][2]["parent_id"] == "1001"
    assert report["distinct_commenters"] == 2
    # $0.010 + $0.001 + $0.001 + $0.001 = $0.013
    assert report["budget"]["spent_usd"] == 0.013

    dumped = json.dumps(report, ensure_ascii=False)
    for sensitive in (secret_key, "13800138000", "私密昵称", "abc12345", "发言人甲", "路人隐私名", "90001"):
        assert sensitive not in dumped


def test_collect_stops_mid_run_when_budget_runs_out_and_handles_null_comments(tmp_path):
    # $0.011：只够 1 次搜索 ($0.010) + 1 页评论 ($0.001)，第 2 页评论应被本地预算熔断
    budget = th.TikHubBudget(tmp_path / "tight.sqlite3", cap_micro_usd=11_000)
    calls = []

    def fake_requester(method, path, **kwargs):
        calls.append(path)
        if "search" in path:
            return 200, {"code": 200, "data": {"aweme_list": [{"aweme_id": "1000000000000000099", "desc": "测试视频"}]}}
        return 200, {"code": 200, "data": {"has_more": 1, "cursor": 20, "comments": [{"cid": "1", "text": "第一页评论", "reply_comment_total": 1}]}}

    report = th.collect_douyin_tikhub(
        "测试词",
        search_types=("video",),
        comment_pages=2,
        reply_limit=2,
        budget=budget,
        api_key="fixture-test",
        requester=fake_requester,
    )
    assert len(calls) == 2  # 未发出第 2 页评论和楼中楼请求
    assert report["state"] == "partial"
    assert any(c["state"] == "budget_exceeded" and c["code"] == "DAILY_BUDGET_CAP_REACHED" for c in report["checks"])

    # 验证 comments: null 按合法空评论处理
    null_budget = th.TikHubBudget(tmp_path / "null.sqlite3", cap_micro_usd=5_000)
    empty_report = th.collect_douyin_tikhub(
        "1000000000000000099",
        comment_limit=5,
        reply_limit=0,
        budget=null_budget,
        api_key="fixture-test",
        requester=lambda *_a, **_kw: (200, {"code": 200, "data": {"comments": None, "has_more": 0}}),
    )
    assert empty_report["state"] == "ok"
    assert empty_report["comments"] == []


def test_fetch_metadata_tikhub_extracts_counts_and_respects_budget(tmp_path):
    ids = ["1000000000000000001", "1000000000000000002", "1000000000000000003"]
    budget = th.TikHubBudget(tmp_path / "meta.sqlite3", cap_micro_usd=2_000)  # 只够查 2 个作品

    def fake_req(method, path, *, params=None, **_kw):
        assert method == "GET" and path == "/api/v1/douyin/app/v3/fetch_one_video"
        vid = params["aweme_id"]
        return 200, {
            "code": 200,
            "data": {
                "aweme_detail": {
                    "aweme_id": vid,
                    "desc": f"标题 {vid} 13900001111",
                    "create_time": 1796500000,
                    "author": {"nickname": "作者隐私"},
                    "statistics": {"comment_count": 42},
                }
            },
        }

    res = th.fetch_metadata_tikhub(ids, budget=budget, api_key="fixture-test", requester=fake_req)
    assert res["request_count"] == 2
    assert res["state"] == "partial"
    assert res["code"] == "DAILY_BUDGET_CAP_REACHED"
    assert set(res["works"]) == {ids[0], ids[1]}
    assert res["works"][ids[0]]["comment_count"] == 42
    assert res["missing_ids"] == [ids[2]]
    assert "作者隐私" not in json.dumps(res, ensure_ascii=False)
    assert "13900001111" not in json.dumps(res, ensure_ascii=False)


def test_service_end_to_end_tikhub_keyword_run_health_and_daily_cap(tmp_path, monkeypatch):
    key_file = tmp_path / "tikhub.key"
    secret = "fixture-local-file-token-xyz"
    key_file.write_text(f"# 私有密钥\n{secret}\n", encoding="utf-8")
    monkeypatch.delenv("TIKHUB_API_KEY", raising=False)
    monkeypatch.setenv("TIKHUB_API_KEY_FILE", str(key_file))
    monkeypatch.setenv("TIKHUB_ENABLED", "1")
    monkeypatch.setenv("TIKHUB_DAILY_CNY_CAP", "0.50")

    def fake_requester(method, path, *, params=None, body=None, api_key="", timeout=20.0):
        assert api_key == secret
        if "search" in path:
            return 200, {"code": 200, "data": {"data": [{"aweme_info": {"aweme_id": "1000000000000000123", "desc": "报名照片讨论"}}]}}
        if "comment_replies" in path:
            return 200, {"code": 200, "data": {"has_more": 0, "comments": [{"cid": "2", "text": "请试一下压缩图片"}]}}
        return 200, {"code": 200, "data": {"has_more": 0, "comments": [{"cid": "1", "text": "照片太大传不上去", "reply_comment_total": 1}]}}

    monkeypatch.setattr(th, "_default_requester", fake_requester)

    db_path = tmp_path / "workflow.sqlite3"
    api = TestClient(create_app(db=db_path, archive=tmp_path), base_url=HOST)

    # 1. /api/health 点亮搜索与读评能力，且返回日限 5 毛预算信息
    h = api.get("/api/health").json()
    assert h["ok"] is True
    assert h["service"] == "hotspot-collector"
    assert h["version"] == 1
    assert h["capabilities"]["live_keyword_search"] is True
    assert h["capabilities"]["direct_comments"] is True
    assert h["capabilities"]["douyin_provider"] == "tikhub"
    assert h["tikhub_budget"]["cap_cny"] == 0.5
    assert secret not in json.dumps(h)

    # 2. /api/tikhub/budget 不暴露密钥
    b = api.get("/api/tikhub/budget").json()
    assert b["enabled"] is True and b["key_configured"] is True
    assert secret not in json.dumps(b)
    assert "key_file" not in b

    for path in ("/api/runs", "/api/topics"):
        assert api.post(path, json={}).status_code == 428
    assert api.get("/api/tikhub/budget").json()["budget"]["calls_today"] == 0
    api.headers["x-hotspot-cost"] = "confirmed"

    # 3. 发起关键词搜索 + 读评 + 楼中楼全链路
    res = api.post("/api/runs", json={"keyword": "报名照片压缩", "days": 0, "mode": "sample", "request_id": "tk-1"})
    assert res.status_code in (200, 202)
    run_id = res.json()["run"]["run_id"]
    for _ in range(100):
        detail = api.get(f"/api/runs/{run_id}").json()
        if detail["run"]["state"] != "running":
            break
        time.sleep(0.02)

    assert detail["run"]["state"] == "ok"
    assert detail["run"]["source_id"] == "S4-DOUYIN-TIKHUB"
    assert detail["run"]["work_count"] == 1
    assert detail["run"]["comment_count"] == 1
    assert detail["run"]["reply_count"] == 1
    assert secret not in json.dumps(detail)

    # 4. 预算耗尽后，新提交直接在入口 429 拦截，不新建运行批次
    ledger = th.TikHubBudget(db_path)
    while ledger.can_afford("search_video"):
        ledger.reserve("search_video")
    blocked = api.post("/api/runs", json={"keyword": "再次搜索", "days": 0, "mode": "sample", "request_id": "tk-2"})
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "DAILY_BUDGET_EXCEEDED"
    assert "0.50" in blocked.json()["error"]["message"]

    # 5. 关闭开关立刻回退为非 TikHub 模式（一键回滚）
    monkeypatch.setenv("TIKHUB_ENABLED", "0")
    assert th.is_enabled() is False


def test_combined_budget_summary_reports_50_fen_douyin_plus_50_fen_other_equals_1_yuan(tmp_path, monkeypatch):
    import sqlite3

    other_db = tmp_path / "other_budget.sqlite3"
    with sqlite3.connect(other_db) as conn:
        conn.executescript("""
            CREATE TABLE radar_requests (
                id INTEGER PRIMARY KEY, session TEXT, day TEXT, started INTEGER,
                startSeq INTEGER, turn INTEGER, step INTEGER, cost INTEGER
            );
            CREATE TABLE other_charges (
                id INTEGER PRIMARY KEY, day TEXT, kind TEXT, started INTEGER,
                estimate INTEGER, cost INTEGER
            );
        """)
        conn.execute("INSERT INTO radar_requests VALUES (1,'s','2026-12-07',1,0,1,1,15000000)")
        conn.execute("INSERT INTO other_charges VALUES (1,'2026-12-07','fast_review',1,500000,2000000)")
        conn.execute("INSERT INTO other_charges VALUES (2,'2026-12-07','topic_search',1,2000000,4000000)")

    now = datetime(2026, 12, 7, 20, 30, tzinfo=BJ)
    wf_db = tmp_path / "wf.sqlite3"
    tk = th.TikHubBudget(wf_db, now_fn=lambda: now)
    tk.reserve("search_general")  # $0.010 -> ¥0.0735

    summary = th.combined_budget_summary(wf_db, other_db, now=now)
    assert summary["day"] == "2026-12-07"
    assert summary["douyin"]["cap_cny"] == 0.5
    assert summary["other"]["cap_cny"] == 0.5
    assert summary["total"]["cap_cny"] == 1.0
    assert summary["other"]["breakdown_cny"] == {"radar_model": 0.15, "fast_review": 0.02, "topic_search": 0.04}
    assert summary["other"]["spent_cny_est"] == 0.21
    assert summary["other"]["remaining_cny_est"] == 0.29
    assert summary["total"]["spent_cny_est"] == round(summary["douyin"]["spent_cny_est"] + 0.21, 4)

    # 通过 FastAPI GET /api/budget/summary 也可直接查询汇总
    monkeypatch.setattr(th, "DEFAULT_OTHER_BUDGET_DB", other_db)
    api = TestClient(create_app(db=wf_db, archive=tmp_path), base_url=HOST)
    resp = api.get("/api/budget/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["douyin"]["cap_cny"] == 0.5
    assert body["other"]["cap_cny"] == 0.5
    assert body["total"]["cap_cny"] == 1.0


def test_parse_key_strips_bearer_prefix_and_401_does_not_burn_daily_budget(tmp_path):
    assert th._parse_key_text('# comment\nBearer "fixture-clean-123"\n') == "fixture-clean-123"
    assert th._parse_key_text("Authorization: Bearer fixture-clean-456\n") == "fixture-clean-456"
    assert th._parse_key_text("TIKHUB_API_KEY='fixture-clean-789'\n") == "fixture-clean-789"

    budget = th.TikHubBudget(tmp_path / "b401.sqlite3")
    report = th.collect_douyin_tikhub(
        "测试词",
        budget=budget,
        api_key="fixture-bad",
        requester=lambda *_a, **_kw: (401, {"code": 401, "message": "Invalid token"}),
    )
    assert report["state"] == "auth_required"
    assert report["checks"][0]["code"] == "HTTP_401"
    # 明确网关 401 不消耗本地 5 毛预算
    assert budget.status()["spent_usd"] == 0.0
    assert budget.status()["calls_today"] == 0



def test_provider_is_opt_in_even_when_a_key_is_present(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "offline-fixture")
    for value in ("", "auto", "0", "unexpected"):
        monkeypatch.setenv("TIKHUB_ENABLED", value)
        assert not th.is_enabled()
        assert not th._load_api_key()
    monkeypatch.setenv("TIKHUB_ENABLED", "1")
    assert th.is_enabled()


def test_unknown_provider_result_never_retries_or_follows_redirects(monkeypatch):
    calls = []

    class FakeOpener:
        def open(self, req, timeout):
            calls.append(req.full_url)
            raise TimeoutError("offline timeout")

    def make(handler):
        assert handler.redirect_request(None, None, 302, None, {}, "https://example.org") is None
        return FakeOpener()

    monkeypatch.setattr(th, "build_opener", make)
    method, path = th.ALLOWED_ENDPOINTS["comment_list"]
    assert th._default_requester(method, path, timeout=1, api_key="fixture") == (0, None)
    assert calls == [th.BASE_URL + path]

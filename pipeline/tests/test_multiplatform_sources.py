"""B站（免费公开）与小红书 / X / Reddit（TikHub 共用日预算白名单）离线单测。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import douyin_tikhub as th
import hotspot_bilibili_source as bili
import hotspot_reddit_source as reddit
import hotspot_twitter_source as twitter
import hotspot_xiaohongshu_source as xhs
from test_hotspot_service import client


def test_tikhub_allowlist_blocks_unregistered_expensive_endpoints():
    with pytest.raises(ValueError):
        th._default_requester("GET", "/api/v1/kuaishou/app/fetch_videos_batch", api_key="fixture-x", timeout=5)
    with pytest.raises(ValueError):
        th._default_requester("GET", "/api/v1/wechat_mp/v2/fetch_article_detail", api_key="fixture-x", timeout=5)
    with pytest.raises(ValueError):
        th.tikhub_call_json("not_allowed_op", api_key="fixture-x")


def test_bilibili_free_search_read_and_problem_store_ingest(tmp_path, monkeypatch):
    def fake_fetch(url, **_kw):
        if "popular" in url:
            return {
                "code": 0,
                "data": {
                    "list": [
                        {
                            "bvid": "BV1Demo00001",
                            "aid": 100000000000001,
                            "title": "PDF 压缩神器评测 13800138000",
                            "desc": "实测多个工具",
                            "stat": {"reply": 88},
                            "owner": {"mid": 123456},
                        }
                    ]
                },
            }
        if "search/type" in url:
            return {
                "code": 0,
                "data": {
                    "result": [
                        {
                            "bvid": "BV1Demo00001",
                            "title": '<em class="keyword">PDF</em> 压缩实测',
                            "description": "压缩后还是模糊",
                            "review": 88,
                            "mid": 123456,
                        }
                    ]
                },
            }
        if "web-interface/view" in url:
            return {
                "code": 0,
                "data": {
                    "bvid": "BV1Demo00001",
                    "aid": 100000000000001,
                    "title": "PDF 压缩实测",
                    "desc": "压缩后还是模糊",
                    "stat": {"reply": 88},
                    "owner": {"mid": 123456},
                },
            }
        if "x/v2/reply" in url:
            return {
                "code": 0,
                "data": {
                    "replies": [
                        {
                            "rpid_str": "5001",
                            "content": {"message": "手机端压缩完上传还是超 200KB 微信:abc1234"},
                            "replies": [
                                {"rpid_str": "5002", "content": {"message": "我换电脑浏览器才过"}}
                            ],
                        }
                    ]
                },
            }
        pytest.fail(f"Unexpected URL: {url}")

    monkeypatch.setattr(bili, "_fetch_json", fake_fetch)
    api = client(tmp_path)

    pop = api.post("/api/problems/sources/bilibili/search", json={"query": "", "request_id": "b1"}).json()
    assert len(pop["items"]) == 1
    assert pop["items"][0]["id"] == "BV1Demo00001"
    assert "13800138000" not in json.dumps(pop, ensure_ascii=False)

    srch = api.post("/api/problems/sources/bilibili/search", json={"query": "PDF", "request_id": "b2"}).json()
    assert srch["items"][0]["title"] == "PDF 压缩实测"

    read_res = api.post("/api/problems/sources/bilibili/read", json={"post_id": "BV1Demo00001", "request_id": "b3"}).json()
    assert read_res["status"] == "ok"
    assert read_res["comments_read"] == 2
    assert read_res["receipt"]["new_comments"] == 2

    batch = api.get("/api/problems/review/batch?platform=bilibili&for_model=false").json()["items"]
    assert len(batch) == 2
    dumped = json.dumps(batch, ensure_ascii=False)
    assert "abc1234" not in dumped
    assert "https://www.bilibili.com/video/BV1Demo00001" in dumped


def test_xiaohongshu_twitter_reddit_share_single_tikhub_daily_budget(tmp_path, monkeypatch):
    secret = "fixture-multi-test-never-leak"
    monkeypatch.setenv("TIKHUB_API_KEY", secret)
    monkeypatch.setenv("TIKHUB_ENABLED", "1")
    monkeypatch.setenv("TIKHUB_DAILY_CNY_CAP", "0.50")

    def fake_requester(method, path, *, params=None, body=None, api_key="", timeout=20.0):
        assert api_key == secret
        if path == "/api/v1/xiaohongshu/app_v2/search_notes":
            return 200, {
                "code": 200,
                "data": {
                    "data": {
                        "items": [
                            {
                                "note": {
                                    "id": "111111110000000000000001",
                                    "title": "报名照片压缩避坑 13900001111",
                                    "desc": "演示上传流程",
                                    "comments_count": 12,
                                    "user": {"userid": "u_xhs_1"},
                                }
                            }
                        ]
                    }
                },
            }
        if path == "/api/v1/xiaohongshu/app_v2/get_note_comments":
            return 200, {
                "code": 200,
                "data": {
                    "data": {
                        "comments": [
                            {
                                "id": "c_xhs_1",
                                "content": "请问怎么调整图片大小 微信:xhs999",
                                "sub_comment_count": 1,
                                "sub_comments": [
                                    {"id": "c_xhs_2", "content": "试一下按尺寸缩放"}
                                ],
                            }
                        ]
                    }
                },
            }
        if path == "/api/v1/twitter/web/fetch_trending":
            return 200, {"code": 200, "data": {"trends": [{"name": "AI Agents"}]}}
        if path == "/api/v1/twitter/web/fetch_search_timeline":
            return 200, {
                "code": 200,
                "data": {
                    "timeline": [
                        {
                            "tweet_id": "1000000000000000001",
                            "text": "Need a lightweight local PDF tool without subscription",
                            "replies": 15,
                            "user_info": {"rest_id": "9988"},
                        }
                    ]
                },
            }
        if path == "/api/v1/twitter/web/fetch_tweet_detail":
            return 200, {
                "code": 200,
                "data": {
                    "tweet_id": "1000000000000000001",
                    "text": "Need a lightweight local PDF tool without subscription",
                },
            }
        if path == "/api/v1/twitter/web/fetch_post_comments":
            return 200, {
                "code": 200,
                "data": {
                    "thread": [
                        {"tweet_id": "1000000000000000002", "text": "Every web PDF tool hits a paywall after 2 files!"}
                    ]
                },
            }
        if path == "/api/v1/reddit/app/fetch_dynamic_search":
            return 200, {
                "code": 200,
                "data": {
                    "children": [
                        {
                            "id": "t3_demo001",
                            "postTitle": "Any truly offline PDF compressor?",
                            "selftext": "Tired of uploading private scans",
                            "commentCount": 24,
                            "subreddit": {"name": "r/software"},
                        }
                    ]
                },
            }
        if path == "/api/v1/reddit/app/fetch_post_details":
            assert params["post_id"] == "t3_demo001"
            return 200, {
                "code": 200,
                "data": {
                    "postInfoById": {
                        "id": "t3_demo001",
                        "title": "Any truly offline PDF compressor?",
                        "selftext": "Tired of uploading private scans",
                    }
                },
            }
        if path == "/api/v1/reddit/app/fetch_post_comments":
            assert params["post_id"] == "t3_demo001"
            return 200, {
                "code": 200,
                "data": {
                    "postInfoById": {
                        "commentForest": {
                            "trees": [
                                {
                                    "node": {
                                        "id": "t1_red001",
                                        "body": "Ghostscript works but CLI flags are painful",
                                        "children": [
                                            {"node": {"id": "t1_red002", "body": "Agreed, needs a simple GUI"}}
                                        ],
                                    }
                                }
                            ]
                        }
                    }
                },
            }
        pytest.fail(f"Unexpected TikHub path: {method} {path}")

    monkeypatch.setattr(th, "_default_requester", fake_requester)
    api = client(tmp_path)

    for platform in ("xiaohongshu", "twitter", "reddit"):
        for action in ("search", "read"):
            assert api.post(f"/api/problems/sources/{platform}/{action}", json={}).status_code == 428
    api.headers["x-hotspot-cost"] = "confirmed"

    # 1. 小红书搜笔记 + 读评
    xs = api.post("/api/problems/sources/xiaohongshu/search", json={"query": "报名照片压缩", "request_id": "x1"}).json()
    assert xs["items"][0]["id"] == "111111110000000000000001"
    assert "13900001111" not in json.dumps(xs, ensure_ascii=False)
    xr = api.post("/api/problems/sources/xiaohongshu/read", json={"post_id": "111111110000000000000001", "request_id": "x2"}).json()
    assert xr["status"] == "ok" and xr["comments_read"] == 2
    assert "xhs999" not in json.dumps(xr, ensure_ascii=False)

    # 2. X / Twitter 趋势 + 搜推文 + 读评
    xt = api.post("/api/problems/sources/twitter/search", json={"query": "", "request_id": "t0"}).json()
    assert xt["items"][0]["can_read"] is False and xt["items"][0]["refine_query"] == "AI Agents"
    xts = api.post("/api/problems/sources/twitter/search", json={"query": "PDF tool", "request_id": "t1"}).json()
    assert xts["items"][0]["id"] == "1000000000000000001"
    xtr = api.post("/api/problems/sources/twitter/read", json={"post_id": "1000000000000000001", "request_id": "t2"}).json()
    assert xtr["status"] == "ok" and xtr["comments_read"] == 1

    # 3. Reddit 搜帖 + 读评
    rs = api.post("/api/problems/sources/reddit/search", json={"query": "offline PDF", "request_id": "r1"}).json()
    assert rs["items"][0]["id"] == "demo001"
    rr = api.post("/api/problems/sources/reddit/read", json={"post_id": "demo001", "request_id": "r2"}).json()
    assert rr["status"] == "ok" and rr["comments_read"] == 2

    # 4. 所有三个 TikHub 新平台全部汇总进同一个每日 ¥0.50 预算池，且绝不泄露密钥
    budget = api.get("/api/budget/summary").json()
    # xhs_search($0.01) + xhs_comments($0.001) + x_trending($0.001) + x_search($0.005)
    # + x_detail($0.001) + x_comments($0.001) + reddit_search($0.005) + reddit_detail($0.001) + reddit_comments($0.001) = $0.026
    assert budget["douyin"]["spent_usd"] == 0.026
    assert budget["douyin"]["calls_today"] == 9
    assert secret not in json.dumps(budget)

    # 5. 预算打满后，TikHub 跨平台请求立即熔断，不发出外网请求；而免费的 B站 不受影响
    ledger = th.TikHubBudget(tmp_path / "db.sqlite3")
    while ledger.can_afford("xhs_comments"):
        ledger.reserve("xhs_comments")
    blocked = api.post("/api/problems/sources/xiaohongshu/search", json={"query": "超额测试", "request_id": "x_over"})
    assert blocked.status_code == 503
    assert "上限" in blocked.json()["error"]["message"]
    monkeypatch.setattr(bili, "_fetch_json", lambda *_a, **_kw: {"code": 0, "data": {"list": []}})
    free_ok = api.post("/api/problems/sources/bilibili/search", json={"query": "", "request_id": "b_free"})
    assert free_ok.status_code == 200

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotspot_radar_sources as radar


def issue(number, updated, **kw):
    return {"number": number, "html_url": f"https://github.com/dcloudio/uni-app/issues/{number}",
            "title": "原帖标题", "updated_at": updated, "created_at": "2020-01-01T01:02:03Z",
            "comments": 2, "body": "真实问题正文。邮箱 hi@example.com", **kw}


def test_repo_recent_update_is_not_a_new_post_and_body_is_distinct_from_comments(monkeypatch):
    now = datetime.now(timezone.utc)
    cases = [issue(12, now.isoformat()), issue(13, now.isoformat(), pull_request={}),
             issue(14, (now - timedelta(days=60)).isoformat()), issue(12, now.isoformat())]
    def fetch(_source, url, suffix, *args):
        if suffix.startswith("?"):
            return cases
        assert suffix == "/12/comments?per_page=8"
        return [{"id": 42, "issue_url": url + "/12", "body": "我的机器上也发生了"},
                {"id": 91, "issue_url": url + "/999", "body": "其他原帖"}]
    monkeypatch.setattr(radar, "fetch_rows", fetch)
    rows = list(radar._repo_posts(True))
    assert len(rows) == 1 and rows[0]["published_at"].startswith("2020")
    assert rows[0]["updated_at"] == now.isoformat() and rows[0]["rank"] is None
    detail = radar.inspect_candidate(rows[0])
    assert detail["status"] == "ok" and "真实问题" in detail["excerpt"] and "example.com" not in detail["excerpt"]
    assert detail["comments"] == [{"id": "42", "text": "我的机器上也发生了"}]


def test_one_source_cannot_remove_other_results_and_rank_is_not_a_read(monkeypatch):
    def fail(*unused, **kwargs):
        raise RuntimeError("该来源已限流。")
    monkeypatch.setattr(radar, "_repo_posts", fail)
    monkeypatch.setattr(radar, "_mini_posts", lambda deep: [])
    monkeypatch.setattr(radar, "_superuser_posts", lambda deep: [])
    monkeypatch.setattr(radar, "_channel_posts", lambda *args: [])
    monkeypatch.setattr(radar, "_douyin_posts", lambda *args: [])
    monkeypatch.setattr(radar, "fetch_v2ex", lambda: [
        {"url": "https://www.v2ex.com/t/42", "title": "一个发现", "comments": 55, "rank": 1, "updated_at": None}])
    posts, coverage = radar.collect_candidates(None, deep=False, seeds=["报名"])
    assert len(coverage) == 8 and len(posts) == 1
    assert next(s for s in coverage if s["platform"] == "dcloud")["status"] == "rate_limited"
    assert posts[0]["metric"] == 55 and posts[0]["can_inspect"] is False
    assert radar.inspect_candidate(posts[0])["status"] == "metadata_only"


def test_community_search_position_is_never_a_rank(monkeypatch):
    def search(seed):
        return [{"id":"42", "title":"观察结果", "summary":"有原文", "rank":7}]
    monkeypatch.setattr(radar.zhihu, "search", search)
    monkeypatch.setattr(radar.time, "sleep", lambda _: None)
    ranked, found = radar._channel_posts("zhihu", ["生活服务"], False)
    assert (ranked["kind"], ranked["rank"]) == ("平台热榜",7)
    assert (found["kind"], found["rank"]) == ("社区搜索",None)


def test_partial_source_records_stop_after_rate_limit(monkeypatch):
    def channel(platform, seeds, deep):
        if platform == "qqchannel":
            yield radar._candidate(platform, {"id":"1", "title":"场景候选"}, "社区搜索")
            raise RuntimeError("限流")
    monkeypatch.setattr(radar, "_channel_posts", channel)
    for name in ("_v2_posts", "_repo_posts", "_douyin_posts", "_mini_posts", "_superuser_posts"):
        monkeypatch.setattr(radar, name, lambda *args: [])
    rows, coverage = radar.collect_candidates(None, deep=False, seeds=["报名"])
    assert len(rows) == 1 and rows[0]["discovery_blocked"]
    assert next(s for s in coverage if s["platform"] == "qqchannel")["status"] == "partial"


def test_raw_source_detail_requires_observed_quote_and_confirmed_link(monkeypatch):
    row = radar._candidate("qqchannel", {"id": "abc", "title": "搜索结果"}, "社区搜索")
    monkeypatch.setattr(radar.qq, "read", lambda _: {
        "post": {"id": "abc", "url": "https://pd.qq.com/s/X"}, "comments": [], "status": "unavailable"})
    empty = radar.inspect_candidate(row)
    assert empty["status"] == "unavailable" and empty["url"] == "https://pd.qq.com/s/X"
    monkeypatch.setattr(radar.qq, "read", lambda _: {
        "post": {"id": "wrong", "url": "https://pd.qq.com/s/X"}, "comments": [{"id": "1", "text": "some"}], "status": "ok"})
    assert radar.inspect_candidate(row)["status"] == "unavailable"


def test_followup_rate_limit_keeps_genuine_body_and_discloses_missing_comments(monkeypatch):
    def limited(*args):
        raise HTTPError(radar.ENDPOINT, 429, "rate", {}, None)
    monkeypatch.setattr(radar, "fetch_rows", limited)
    post = radar._candidate("dcloud", {"id": "12", "title": "问题", "summary": "已在真实原帖出现的细节"}, "仓库近期更新")
    details = radar.inspect_candidate({**post, "follow_comments": True})
    assert details["status"] == "ok" and details["excerpt"] and not details["comments"]
    assert details["platform_blocked"] and "429" in details["note"]


def test_international_control_has_real_views_dated_attribution_and_comment(monkeypatch):
    stamp = int(datetime.now(timezone.utc).timestamp())
    questions = [{"question_id": 42, "title": "Which PDF?", "body": "<p>A real description &amp; example</p>",
                  "link": "https://superuser.com/questions/42/which-pdf", "last_activity_date": stamp,
                  "creation_date": stamp-4000000, "view_count": 206, "owner":{"display_name":"Example"},
                  "content_license":"CC BY-SA 4.0"}]
    comments = [{"post_id":42, "comment_id":33, "body":"<p>Try printing as PDF.</p>",
                 "owner":{"display_name":"Second"}, "creation_date":stamp, "content_license":"CC BY-SA 4.0"}]
    def page(path, params):
        assert params["order"] == "desc"
        return (questions if path=="questions" else comments), False
    monkeypatch.setattr(radar, "_stack_page", page)
    monkeypatch.setattr(radar.time, "sleep", lambda _: None)
    items = list(radar._superuser_posts(False))
    assert len(items) == 1 and items[0]["rank"] is None
    detail = radar.inspect_candidate(items[0])
    assert detail["excerpt"] == "A real description & example"
    assert detail["metric"] == 206 and detail["metric_name"] == "累计浏览量"
    assert detail["license"] == "CC BY-SA 4.0" and detail["attribution"] == "Example"
    assert detail["comments"][0]["attribution"] == "Second"
    assert detail["published_at"] != detail["updated_at"]


def test_stack_backoff_preserves_observed_data_and_stops_followup_requests(monkeypatch):
    hits = []
    def page(path, params):
        hits.append(path)
        assert len(hits) == 1
        return [], True
    monkeypatch.setattr(radar, "_stack_page", page)
    import pytest
    with pytest.raises(RuntimeError, match="退避"):
        list(radar._superuser_posts(True))
    assert hits == ["questions"]


def test_douyin_retired_capability_is_reported_without_retrying_it(monkeypatch):
    import pytest
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("retired CLI command ran"))
    monkeypatch.setattr(radar, "urlopen", lambda *a, **kw: pytest.fail("unexpected network"))
    with pytest.raises(RuntimeError, match="作品详情入口已下线.*28001056"):
        radar._douyin_posts()
    result = radar.inspect_candidate({"platform":"douyin", "id":"1000000000000000501",
        "url":"https://www.douyin.com/video/1000000000000000501"})
    assert result["status"] == "unavailable" and result["platform_blocked"] and not result["comments"]
    assert "28001056" in result["note"]


def test_douyin_radar_reuses_only_this_beijing_days_verified_comments(tmp_path, monkeypatch):
    import json
    import sqlite3
    import pytest
    db = tmp_path / "collector.sqlite3"
    wid = "1000000000000000501"
    def snapshot(stamp, work, comments):
        return json.dumps({"observed_at":stamp, "works":[{"video_id":work, "kind":"image-text", "title":"上传",
                           "comments":comments}], "queries":[]})
    fresh = {"comment_id":"13", "text":"操作失败，联系 hi@example.com"}
    reply = {"comment_id":"14", "parent_id":"13", "text":"换电脑完成"}
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE douyin_discovery(report_json TEXT)")
        conn.executemany("INSERT INTO douyin_discovery VALUES (?)", [(s,) for s in (
            snapshot("2026-12-04T15:59:59Z", wid, [{"comment_id":"11","text":"昨天的"}]),
            snapshot("2026-12-04T16:00:00Z", wid, [fresh]),
            snapshot("2026-12-05T00:10:00+08:00", wid, [fresh,reply]),
            snapshot("2026-12-05T07:00:00+08:00", "1000000000000000502", []),
        )])
    monkeypatch.setattr(radar, "_now", lambda:"2026-12-05T00:00:00Z")
    monkeypatch.setattr(radar, "urlopen", lambda *a, **kw: pytest.fail("unexpected network"))
    candidate, = radar._douyin_posts(db)
    assert candidate["id"] == wid and candidate["url"] == "https://www.douyin.com/note/" + wid
    assert candidate["rank"] is None and "本机" in candidate["kind"]
    detail = radar.inspect_candidate(candidate)
    assert detail["status"] == "ok" and not detail["excerpt"]
    assert detail["observed_at"] == candidate["observed_at"] == "2026-12-05T00:10:00+08:00"
    assert {row["id"] for row in detail["comments"]} == {"13", "14"}
    assert detail["comments"][-1]["parent_id"] == "13" and "example.com" not in str(detail["comments"])
    monkeypatch.setattr(radar, "_now", lambda:"2026-12-06T00:00:00Z")
    assert radar.inspect_candidate(candidate)["status"] == "unavailable"
    with pytest.raises(RuntimeError, match="28001056"):
        radar._douyin_posts(db)

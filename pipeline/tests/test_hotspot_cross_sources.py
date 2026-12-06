import hotspot_cross_sources as sources
from test_hotspot_service import client


def request(api, platform, action, **payload):
    return api.post(f"/api/problems/sources/{platform}/{action}", json=dict(request_id="test-source", **payload))


def test_interactive_search_and_radar_share_results_both_ways(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from hotspot_radar_requests import DiscoveryReceipts
    from hotspot_radar_sources import fetch_channel_page

    root = tmp_path / "radar"
    day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    ledger = DiscoveryReceipts(root / day)
    calls = []
    def load(query):
        calls.append(query)
        return [{"id":"1", "title":"公开问题", "url":"https://example.org/1", "can_read":True}]

    monkeypatch.setattr(sources, "lookup", lambda db, platform, query:load(query))
    original, stamp = fetch_channel_page(ledger, "qqchannel", "报名", lambda:load("报名"))
    hit = sources.collect(tmp_path / "map.db", "qqchannel", "search", "报名", root)
    assert hit["cached"] and hit["observed_at"] == stamp and hit["items"][0]["id"] == original[0]["id"]
    other = sources.collect(tmp_path / "map.db", "qqchannel", "search", "考试", root)
    assert not other["cached"]
    _, next_stamp = fetch_channel_page(ledger, "qqchannel", "考试", lambda:load("unexpected"))
    assert next_stamp == other["observed_at"] and calls == ["报名", "考试"]


def test_discovery_comment_import_replay_and_human_review(tmp_path, monkeypatch):
    api = client(tmp_path)
    hit = {"id": "p1", "url": "", "title": "报名照片怎么改", "summary": "联系 13912345678"}
    resolved = dict(hit, url="https://pd.qq.com/s/abc", author_key="a1")
    calls = []
    monkeypatch.setattr(sources, "lookup", lambda *args: calls.append("search") or [hit])
    monkeypatch.setattr(sources, "sample", lambda *args: calls.append("read") or {
        "post": resolved, "status": "ok", "comments": [{"id": "c1", "text": "报名时删不掉旧材料"}]})
    assert request(api, "qqchannel", "read", post_id="p1").status_code == 422
    result = request(api, "qqchannel", "search", query="考试").json()
    assert "13912345678" not in str(result)
    assert request(api, "qqchannel", "search", query="考试").json()["cached"]
    assert request(api, "weibo", "read", post_id="p1").status_code == 422
    assert not api.get("/api/problems/review/batch").json()["items"]
    first = request(api, "qqchannel", "read", post_id="p1").json()
    assert first["post"]["url"] == resolved["url"] and first["receipt"]["new_comments"] == 1
    assert request(api, "qqchannel", "read", post_id="p1").json()["cached"]
    assert calls == ["search", "read"]
    rows = api.get("/api/problems/review/batch?platform=qqchannel&for_model=false").json()["items"]
    assert [(row["work_url"], row["text"]) for row in rows] == [(resolved["url"], "报名时删不掉旧材料")]
    assert not api.get("/api/problems/review/batch?platform=douyin").json()["items"]


def test_failed_reads_are_unknown_and_rankings_are_not_comments(tmp_path, monkeypatch):
    api = client(tmp_path)
    topic = {"title":"考试","url":"","id":"hot:abc","can_read":False,"refine_query":"考试"}
    monkeypatch.setattr(sources, "lookup", lambda *args: [topic])
    assert request(api, "weibo","search",query="").json()["items"][0]["refine_query"] == "考试"
    assert request(api, "weibo","read",post_id="hot:abc").status_code == 422
    def unavailable(*args):
        raise RuntimeError("知乎授权待配置。")
    monkeypatch.setattr(sources, "lookup", unavailable)
    for _ in range(2):
        res = request(api, "zhihu","search",query="考试")
        assert res.status_code == 503 and "授权" in res.json()["error"]["message"]
    assert not api.get("/api/problems/review/batch").json()["items"]

"""Exercise public-index topic -> bounded research runs without network access."""
import sys
import threading
import time
import sqlite3
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import WorkflowEngine
from hotspot_service import create_app
from hotspot_topics import IndexedPost, TopicRequest, apply_metadata, choose, extracts


KEYWORD = "报名证件照压缩"
OLD = "7710000000000000001"
NEW = "7710000000000000002"
OTHER = "7710000000000000003"


def url(vid):
    return f"https://www.douyin.com/video/{vid}"


def request(candidates, key="offline-topic-1"):
    return {"keyword": KEYWORD, "provider": "public_web_index", "request_id": key,
            "queries": [KEYWORD], "query_count": 1, "source_count": len(candidates), "candidates": candidates}


def client(tmp_path, collect):
    return TestClient(create_app(tmp_path / "topics.sqlite", tmp_path, collect, capabilities=lambda: {
        "live_keyword_search": False, "direct_comments": True, "local_discovery": True
    }), base_url="http://127.0.0.1:18791")


def report(vid, comments):
    work = {"video_id": vid, "kind": "video", "title": "证件照", "url": url(vid), "comments": comments}
    checks = [{"operation": "comment list", "state": "ok", "count": 1, "code": None},
              {"operation": "comment reply-list", "state": "ok", "count": 1, "code": None}]
    return {"source_id": "S4-DOUYIN-OFFICIAL", "observed_at": "2026-12-04T23:00:00+08:00",
            "queries": [{"keyword": url(vid), "state": "ok", "work_count": 1, "checks": checks}], "works": [work]}


@pytest.mark.parametrize("override", [{"query_count": 9}, {"provider": "arbitrary_web_scrape"}, {"request_id": "../invalid"},
                                      {"candidates": [{"url": url(NEW)}] * 41}])
def test_rejects_invalid_topic_protocol(override):
    with pytest.raises(ValidationError):
        TopicRequest.model_validate({**request([]), **override})


def test_choose_preserves_one_original_link_filters_domains_and_excludes_known_work():
    hits = [IndexedPost(url=f"{url(NEW)}?utm_source=search", title="照片"),
            IndexedPost(url=url(NEW), title="报名证件照压缩后上传模糊怎么办"),
            IndexedPost(url=f"https://www.douyin.com/note/{OTHER}", title="报名证件照压缩后审核不通过"),
            IndexedPost(url=url(OLD), title="报名证件照压缩不通过"),
            IndexedPost(url=f"https://www.douyin.com.example.org/video/{NEW}", title=KEYWORD),
            IndexedPost(url="https://www.douyin.com/search/报名", title=KEYWORD)]
    works = choose(KEYWORD, hits, {OLD})
    assert len(works) == 3
    by_id = {w["video_id"]: w for w in works}
    assert by_id[NEW]["url"] == url(NEW) and "模糊" in by_id[NEW]["title"]
    assert by_id[OTHER]["url"] == f"https://www.douyin.com/note/{OTHER}"
    assert {w["video_id"] for w in works if w["selected"]} == {NEW, OTHER}
    assert by_id[OLD]["seen_before"]


def test_previously_indexed_unsampled_work_can_still_yield_evidence():
    hit = IndexedPost(url=url(OTHER), title=KEYWORD)
    result, = choose(KEYWORD, [hit], {OTHER}, set())
    assert result["seen_before"] and not result["previously_sampled"] and result["selected"]


def test_promotional_comment_threads_cannot_become_evidence():
    rows = [{"comment_id": "51", "parent_id": None, "text": "私信我，报名审核不通过可以付费包过"},
            {"comment_id": "52", "parent_id": "51", "text": "想付费，还是报错怎么解决"},
            {"comment_id": "53", "parent_id": None, "text": "显示上传格式不符合，原图太大怎么办"}]
    found = extracts({"discovery": report(NEW, rows)}, url(NEW), "offline", KEYWORD)
    assert [c["comment_id"] for c in found] == ["53"]


def test_topic_retries_use_one_research_run_and_original_comment_evidence(tmp_path):
    entered, finish = threading.Event(), threading.Event()
    calls = []
    question = "报名照片压到20KB太模糊，上传失败怎么办？"
    reply = "我试了两次，改成要求的像素就过了"

    def collect(run_id, options):
        calls.append((run_id, options))
        entered.set()
        assert finish.wait(8)
        comments = [{"comment_id": "41", "parent_id": None, "text": question},
                    {"comment_id": "42", "parent_id": "41", "text": reply}]
        with WorkflowEngine(tmp_path / "topics.sqlite") as db:
            db.record_douyin_discovery(run_id, report(NEW, comments))

    c = client(tmp_path, collect)
    with WorkflowEngine(tmp_path / "topics.sqlite") as db:
        db.record_douyin_discovery("prior-sample", report(OLD, []))
    data = request([{"url": url(OLD), "title": KEYWORD}, {"url": url(NEW), "title": KEYWORD},
                    {"url": url(NEW) + "?from=second-index", "title": KEYWORD}])
    assert c.get("/api/topics/latest").json() is None
    try:
        started = c.post("/api/topics", json=data)
        assert started.is_success and entered.wait(3)
        topic_id = started.json()["topic_id"]
        active = c.post("/api/topics", json=data)
        assert active.is_success and active.json()["topic_id"] == topic_id
        assert c.get("/api/topics/by-request/offline-topic-1").json()["state"] == "running"
        assert c.post("/api/topics", json={**data, "keyword": "其他选题"}).status_code == 409
    finally:
        finish.set()
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        item = c.get("/api/topics/" + topic_id).json()
        if item["state"] not in ("running", "queued"):
            break
        time.sleep(.05)
    assert item["state"] == "ok"
    assert item["summary"]["candidates"] == 2 and item["summary"]["new_works"] == 1
    assert item["summary"]["selected"] == 1
    assert (item["summary"]["root_comments"], item["summary"]["replies"]) == (1, 1)
    assert len(calls) == 1 and calls[0][1]["mode"] == "research" and calls[0][1]["keyword"] == url(NEW)
    evidence = {e["comment_id"]: e for e in item["evidence"]}
    assert evidence["42"]["text"] == reply and evidence["42"]["parent_text"] == question
    assert set(evidence) == {"41", "42"}
    assert all(e["run_id"] == calls[0][0] and e["url"] == url(NEW) for e in item["evidence"])
    assert c.post("/api/topics", json=data).json() == item == c.get("/api/topics/latest").json()
    assert len(calls) == 1


def test_empty_index_results_are_empty_and_never_contact_douyin(tmp_path):
    def disallowed(*args):
        pytest.fail("empty study started a research run")
    c = client(tmp_path, disallowed)
    data = request([])
    result = c.post("/api/topics", json=data)
    assert result.is_success
    body = result.json()
    assert body["state"] == "empty" and not body["evidence"]
    assert body["summary"]["new_works"] == body["summary"]["selected"] == 0
    assert c.get("/api/runs").json()["runs"] == []
    assert c.get("/api/topics/by-request/unknown").status_code == 404


def test_metadata_reserves_recent_work_and_distinguishes_zero_from_unknown():
    ids = [str(int(NEW) + n) for n in range(5)]
    popular, older, recent, empty, unknown = ids
    data = {"keyword": KEYWORD, "notes": [], "summary": {},
            "works": choose(KEYWORD, [IndexedPost(url=url(k), title=KEYWORD) for k in ids], set())}
    def info(n, year):
        return {"title": KEYWORD, "comment_count": n, "published_at": f"{year}-01-01T00:00:00+00:00"}
    known = {popular: info(100, 2024), older: info(50, 2025), recent: info(2, 2026), empty: info(0, 2026)}
    apply_metadata(data, {"state": "partial", "works": known, "request_count": 1})
    assert [w["video_id"] for w in data["works"] if w["selected"]] == [popular, recent]
    by_id = {w["video_id"]: w for w in data["works"]}
    assert by_id[recent]["date_source"] == "douyin_work"
    assert by_id[empty]["discussion_count"] == 0 and by_id[unknown].get("discussion_count") is None
    assert data["summary"]["metadata_calls"] == 1
    # A known zero stays out even when there is only one other candidate with unknown reach.
    data["works"] = [by_id[empty], by_id[unknown]]
    apply_metadata(data, {"state": "partial", "works": known, "request_count": 0})
    assert by_id[unknown]["selected"] and not by_id[empty]["selected"]
    assert data["summary"]["metadata_calls"] == 0


def test_dsh_index_cache_reuses_same_topic_links_without_new_search(tmp_path):
    def disallowed(*args):
        pytest.fail("cache-only study made a collection request")
    c = client(tmp_path, disallowed)
    with WorkflowEngine(tmp_path / "topics.sqlite") as db:
        db.record_douyin_discovery("existing", report(OLD, []))
    payload = request([{"url": url(OLD), "title": KEYWORD}])
    payload["provider"] = "dsh_web_search"
    started = c.post("/api/topics", json=payload)
    assert started.is_success and started.json()["summary"]["selected"] == 0
    cache = c.get("/api/topics/index-cache", params={"keyword": KEYWORD}).json()
    assert cache["provider"] == "dsh_web_search" and cache["query_count"] == 0 and cache["cache_hit"] is True
    assert [w["url"] for w in cache["candidates"]] == [url(OLD)]
    assert cache["source_count"] == payload["source_count"] and cache["queries"] == payload["queries"]
    assert c.get("/api/topics/index-cache", params={"keyword": "其他选题"}).json() is None
    assert c.get("/api/runs").json()["active_run_id"] is None


def test_partial_index_results_and_daily_normalization_survive_sidecar_replay(tmp_path):
    api = client(tmp_path, lambda *args: pytest.fail("unexpected platform request"))
    payload = dict(request([]), keyword="ＡＩ　报名", provider="dsh_web_search",
                   index_day="2026-12-05", index_state="partial", query_count=2)
    receipt = api.post("/api/topics", json=payload).json()
    assert receipt["state"] == receipt["index_state"] == "partial"
    repeat = api.post("/api/topics", json=dict(payload, keyword="ai  报名")).json()
    assert repeat["topic_id"] == receipt["topic_id"]
    cached = api.get("/api/topics/index-cache", params={"keyword":"AI 报名","day":"2026-12-05"}).json()
    assert cached["index_state"] == "partial" and cached["query_count"] == 0
    assert api.get("/api/topics/index-cache", params={"keyword":"ai 报名","day":"2026-12-06"}).json() is None


def test_topic_rate_limit_stops_all_remaining_comment_reads(tmp_path):
    attempts = []
    def collect(run_id, options):
        attempts.append(options["keyword"])
        snapshot = report(NEW, [])
        snapshot["works"] = []
        snapshot["queries"] = [{"keyword": options["keyword"], "state": "rate_limited", "work_count": None,
                                "checks": [{"operation": "comment list", "state": "rate_limited", "count": None}]}]
        with WorkflowEngine(tmp_path / "topics.sqlite") as db:
            db.record_douyin_discovery(run_id, snapshot)
    c = client(tmp_path, collect)
    first = c.post("/api/topics", json=request([{"url": url(k), "title": KEYWORD} for k in (NEW, OTHER)]))
    assert first.is_success
    endpoint = "/api/topics/" + first.json()["topic_id"]
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        result = c.get(endpoint).json()
        if result["state"] not in ("running", "queued"):
            break
        time.sleep(.05)
    assert len(attempts) == 1 and result["state"] in {"partial", "failed"}
    assert {w["state"] for w in result["works"]} == {"not_run", "failed"}


def test_historical_topic_reprojects_full_raw_sample_retaining_anchored_followup(tmp_path):
    keyword = "考试报名 证件照 照片审核 上传失败 怎么办 有没有"
    raw = [{"comment_id": str(n), "parent_id": None, "text": msg} for n, msg in enumerate([
        "油价啥时候降啊？还在打仗吗", "公务员局，新名词，好像以前没有这个机构，", "打游戏失败怎么办？",
        "审核工具上传后闪退怎么办"], 11)]
    raw += [{"comment_id": str(i), "parent_id": "14", "text": txt} for i, txt in enumerate([
        "弄好了 换个电脑就行了", "[尬笑]", "!!!", "油价啥时候降啊？还在打仗吗"], 20)]
    c = client(tmp_path, lambda *args: pytest.fail("reading past topic fetched new content"))
    rid = "closed-run"
    old = {"topic_id": "historical", "keyword": keyword, "state": "ok", "works": [{"url": url(NEW), "run_id": rid}],
           "evidence": [{"url": url(NEW), "run_id": rid, "comment_id": "11", "text": raw[0]["text"]}]}
    dbpath = tmp_path / "topics.sqlite"
    with WorkflowEngine(dbpath) as db:
        db.record_douyin_discovery(rid, report(NEW,raw))
    with sqlite3.connect(dbpath) as con:
        con.execute("INSERT INTO hotspot_topics VALUES(?,?,?)", ("historical", "legacy", json.dumps(old, ensure_ascii=False)))
    for path in ("/api/topics/historical", "/api/topics/latest", "/api/topics/by-request/legacy"):
        found = c.get(path).json()["evidence"]
        assert {row["comment_id"] for row in found} == {"14", "20"}
        assert next(e for e in found if e["comment_id"] == "20")["parent_text"] == "审核工具上传后闪退怎么办"
    with sqlite3.connect(dbpath) as con:
        assert json.loads(con.execute("SELECT data FROM hotspot_topics").fetchone()[0]) == old
        archive = json.loads(con.execute("SELECT report_json FROM douyin_discovery WHERE run_id=?", (rid,)).fetchone()[0])
        assert archive["works"][0]["comments"] == raw


def test_lively_but_off_topic_works_do_not_consume_evidence_slots(tmp_path):
    calls = []
    ids = [str(int(NEW) + n) for n in range(6)]
    def collect(rid, options):
        vid = options["keyword"].split("/")[-1]
        calls.append(vid)
        body = "油价啥时候降啊？还在打仗吗" if len(calls) < 3 else "报名照片上传失败应该怎么办"
        with WorkflowEngine(tmp_path / "topics.sqlite") as db:
            db.record_douyin_discovery(rid, report(vid,[{"text": body, "comment_id": "20", "parent_id": None}]))
    c = client(tmp_path, collect)
    start = c.post("/api/topics", json=request([{"url": url(k), "title": KEYWORD} for k in ids]))
    assert start.is_success
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = c.get("/api/topics/" + start.json()["topic_id"]).json()
        if job["state"] not in ("running","queued"):
            break
        time.sleep(.05)
    assert job["state"] == "ok" and job["summary"]["selected"] == len(calls) == 4
    assert {e["url"] for e in job["evidence"]} == {url(vid) for vid in calls[-2:]}

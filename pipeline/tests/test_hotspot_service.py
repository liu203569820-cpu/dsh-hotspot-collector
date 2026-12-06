import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import WorkflowEngine
from hotspot_service import create_app
from hotspot_service import RunRequest, SEARCH_RETIRED, advertised_commands, summarize


HOST = "http://127.0.0.1:18791"


def client(tmp_path, collect=None, archive=None, capabilities=None):
    allowed = lambda: {"live_keyword_search": True, "direct_comments": True, "local_discovery": True}
    return TestClient(create_app(tmp_path / "db.sqlite3", archive or tmp_path, collect,
                                 capabilities=capabilities or allowed), base_url=HOST)


@pytest.fixture
def history(tmp_path):
    # These small local snapshots exercise the supported archive format without live posts.
    first, second = "1000000000000000601", "1000000000000000602"
    def work(vid, text, replies=()):
        return {"video_id": vid, "url": f"https://www.douyin.com/video/{vid}",
                "comments": [{"comment_id": "1", "parent_id": None, "text": text}, *replies]}

    photo = work(first, "测试照片压缩时如何不改尺寸？",
                 [{"comment_id": "2", "parent_id": "1", "text": "示例回复：上传图片时能保留尺寸吗？"}])
    saving = work(second, "测试苹果设备如何保存文件？")
    for filename, run_id, date, works in (
        ("PDF签名-快照.json", "fixture_first", "2024-01-01", [photo]),
        ("uniapp插件-快照.json", "fixture_second", "2024-01-02", [photo, saving]),
    ):
        report = {"observed_at": date + "T12:00:00+00:00", "works": works,
                  "queries": [{"keyword": "示例文件", "state": "partial", "work_count": len(works),
                               "checks": []}]}
        snapshot = {"run_id": run_id, "douyin_discovery": report, "source_health": []}
        (tmp_path / filename).write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def test_history_displays_original_observations_and_compact_links(tmp_path, history):
    c = client(tmp_path, archive=history)
    overview = c.get("/api/runs").json()
    assert overview["active_run_id"] is None
    runs = overview["runs"]
    assert {r["origin"] for r in runs} == {"history"}
    assert len(runs) == 2
    assert sum(r["work_count"] for r in runs) == 3
    assert sum(r["comment_count"] for r in runs) == 3
    assert sum(r["reply_count"] for r in runs) == 2
    detail = c.get("/api/runs/fixture_second").json()
    assert detail["run"]["state"] == "partial"
    assert detail["comparison"]["state"] == "partial"
    assert "https://www.douyin.com/" in detail["leads"]
    compact = c.get("/api/runs/fixture_second/leads").json()
    assert set(compact) == {"run_id", "state", "leads"}
    assert compact["leads"] == detail["leads"]


def test_cache_only_discovery_has_deduped_relevant_quotes_and_coverage(tmp_path, history):
    def no_live_call(*args):
        pytest.fail("local history search used an external collector")
    c = client(tmp_path, no_live_call, history)
    r = c.get("/api/discover", params={"q": "照片压缩 不改尺寸"}).json()
    assert r["scope"] == "local_history" and r["scanned_runs"] == 2 and r["scanned_works"] == 2
    assert r["matched_works"] == 1 and r["works"][0]["video_id"] == "1000000000000000601"
    assert r["observed_until"] and "尺寸" in r["works"][0]["excerpt"]
    p = c.get("/api/discover", params={"q": "苹果 保存", "limit": 1}).json()
    assert len(p["works"]) == 1 and p["works"][0]["video_id"] == "1000000000000000602"
    assert "苹果" in p["works"][0]["excerpt"]
    assert c.get("/api/discover", params={"q": "不可能命中XYZQQ"}).json()["matched_works"] == 0
    assert c.get("/api/discover", params={"q": "我"}).status_code == 422


def test_help_command_catalog_and_disabled_live_search(tmp_path):
    txt = "search is a description\nAvailable Commands:\n  comment   read search notes\n  help   help\n\nFlags:\n  search   words\n"
    assert advertised_commands(txt) == {"comment", "help"}
    c = client(tmp_path, capabilities=lambda: {"live_keyword_search": False, "direct_comments": True, "local_discovery": True})
    assert c.get("/api/health").json()["capabilities"]["live_keyword_search"] is False
    res = c.post("/api/runs", json={"keyword": "苹果 保存", "request_id": "blocked"})
    assert res.status_code == 422 and res.json()["error"]["code"] == "SEARCH_UNAVAILABLE"
    assert c.get("/api/runs").json()["runs"] == []


def test_clients_discover_the_packaged_usage_without_collecting(tmp_path):
    def no_collect(*args):
        pytest.fail("reading the usage guide started collection")

    c = client(tmp_path, no_collect)
    for path in ("/api/health", "/api/runs", "/api/runs/missing"):
        assert '</api/usage>; rel="help"' in c.get(path).headers["link"]
    assert c.get("/api/health").json()["usage"] == "/api/usage"
    assert "/api/usage" in c.get("/openapi.json").json()["paths"]
    guide = c.get("/api/usage").json()
    assert guide["tools"]["hotspot_find"]["example"]["keyword"]
    assert guide["workflows"] and guide["rules"]
    assert c.get("/api/runs").json()["runs"] == []


def test_research_api_runs_cli_and_reports_context_and_actual_call_counts(tmp_path, monkeypatch):
    import douyin_cli as dy
    calls = []
    def fixture_fetch(binary, argv, keys, timeout, *, paging=None):
        calls.append(argv)
        if argv[:2] == ["comment", "list"]:
            assert argv[-1] == "15"
            paging.update(more="false")
            return "ok", None, [{"cid": 100, "text": "上传20KB照片怎么又失败了", "reply_count": 2}]
        assert argv[:2] == ["comment", "reply-list"] and argv[-3:] == ["4", "--comment-id", "100"]
        return "ok", None, [{"cid": 101, "text": "改成原来的尺寸通过了"}]
    monkeypatch.setattr(dy, "_executable", lambda: "fixture-cli")
    monkeypatch.setattr(dy, "_fetch", fixture_fetch)
    c = client(tmp_path)
    job = c.post("/api/runs", json={"keyword": "1000000000000000401", "mode": "research", "days": 0})
    assert job.status_code in (200, 202)
    link = "/api/runs/" + job.json()["run"]["run_id"]
    for _ in range(100):
        compact = c.get(link + "/leads").json()
        if compact["state"] != "running":
            break
        time.sleep(.02)
    assert compact["state"] == "ok"
    result = compact["research"]
    assert len(calls) == 2 and result["request_counts"] == {"root_pages": 1, "reply_threads": 1, "total": 2}
    assert result["stored_text_counts"] == {"roots": 1, "replies": 1}
    assert result["short_threads"][0]["replies"][0]["comment_id"] == "101"
    assert c.get(link).json()["research"] == result


def test_runs_are_idempotent_before_and_after_completion(tmp_path):
    ready = threading.Event()
    finish = threading.Event()
    calls = []

    def collect(run_id, options):
        calls.append(run_id)
        ready.set()
        assert finish.wait(5)
        report = {"observed_at": "2026-12-04T16:00:00+00:00", "works": [],
                  "queries": [{"keyword": options["keyword"], "state": "empty", "work_count": 0, "checks": []}]}
        with WorkflowEngine(tmp_path / "db.sqlite3") as eng:
            eng.record_douyin_discovery(run_id, report)

    c = client(tmp_path, collect)
    data = {"keyword": "PDF 签名", "request_id": "trial"}
    started = c.post("/api/runs", json=data)
    assert started.status_code == 202 and ready.wait(2)
    rid = started.json()["run"]["run_id"]
    assert c.get("/api/runs").json()["active_run_id"] == rid
    assert c.post("/api/runs", json=data).json()["reused"]
    assert c.post("/api/runs", json={**data, "request_id": "alias"}).json()["run"]["run_id"] == rid
    assert c.post("/api/runs", json={**data, "mode": "deep"}).status_code == 409
    assert c.post("/api/runs", json={"keyword": "different"}).json()["active_run_id"] == rid
    finish.set()
    for _ in range(100):
        if c.get(f"/api/runs/{rid}").json()["run"]["state"] == "empty":
            break
        time.sleep(.01)
    resumed = client(tmp_path, collect)
    assert resumed.post("/api/runs", json=data).json()["run"]["state"] == "empty"
    assert resumed.post("/api/runs", json={**data, "request_id": "alias"}).json()["run"]["run_id"] == rid
    assert calls == [rid]


def test_origin_host_fields_and_bounded_body(tmp_path):
    c = client(tmp_path)
    assert c.get("/api/health").json()["ok"]
    assert c.get("/api/health", headers={"host": "attack.example"}).status_code == 403
    assert c.post("/api/runs", json={"keyword": "x"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/runs", content="keyword=x").status_code == 415
    for bad in ({"keyword": ""}, {"keyword": "a", "mode": "unbounded"}, {"keyword": "a", "account": "x"},
                {"keyword": "a", "days": 60}, {"keyword": "a", "request_id": "../outside"}):
        assert c.post("/api/runs", json=bad).status_code == 422
    assert c.post("/api/runs", json={"keyword": "a"*5000}).status_code == 413
    assert c.get("/api/runs/no-record/leads").status_code == 404
    assert c.get("/api/runs").json()["runs"] == []


def test_direct_work_uses_canonical_url_and_disallows_publication_window(tmp_path):
    link = "https://www.douyin.com/note/1000000000000000501"
    assert RunRequest(keyword=link + "?tracking=" + "X" * 130 + "#foo").keyword == link
    assert RunRequest(keyword="1000000000000000601").keyword.endswith("/video/1000000000000000601")
    c = client(tmp_path)
    response = c.post("/api/runs", json={"keyword": link, "days": 7})
    assert response.status_code == 422 and response.json()["error"]["code"] == "WORK_TIME_FILTER"
    assert c.post("/api/runs", json={"keyword": "https://unrelated.example/video/123"}).status_code == 422
    assert c.get("/api/runs").json()["runs"] == []


def test_retired_search_is_visible_and_failed_counts_are_unknown(tmp_path):
    c = client(tmp_path)
    failed = {"observed_at": "2026-12-05T00:00:00+08:00", "works": [],
              "queries": [{"keyword": "search", "work_count": None, "state": "error",
                           "checks": [{"operation": "search video", "state": "error", "code": "28001056", "count": None}]}]}
    other_zone = {**failed, "observed_at": "2026-12-04T17:00:00+00:00"}
    with WorkflowEngine(tmp_path / "db.sqlite3") as eng:
        eng.record_douyin_discovery("older", failed)
        eng.record_douyin_discovery("newer", other_zone)
    assert [r["run_id"] for r in c.get("/api/runs").json()["runs"]] == ["newer", "older"]
    result = c.get("/api/runs/older").json()
    assert result["run"]["message"] == SEARCH_RETIRED and SEARCH_RETIRED in result["leads"]
    assert result["run"]["work_count"] is None and result["run"]["comment_count"] is None
    partial = {**failed, "works": [{"video_id": "100", "comments": []}],
               "queries": [{"keyword": "source", "state": "partial", "work_count": 1,
                            "checks": [{"operation": "comment list", "state": "error", "code": "HTTP_ERROR", "count": None}]}]}
    assert summarize(partial)["comment_count"] is None


def test_failure_never_implies_zero_and_does_not_expose_exception(tmp_path):
    def broken(*_):
        raise RuntimeError("sensitive-test-placeholder")
    c = client(tmp_path, broken)
    started = c.post("/api/runs", json={"keyword": "失败测试", "request_id": "negative"}).json()
    rid = started["run"]["run_id"]
    for _ in range(100):
        result = c.get(f"/api/runs/{rid}").json()
        if result["run"]["state"] == "failed":
            break
        time.sleep(.01)
    assert result["run"]["state"] == "failed"
    assert result["run"]["work_count"] is None and result["run"]["comment_count"] is None
    assert "sensitive-test-placeholder" not in json.dumps(result)


def test_customer_and_dsh_review_the_same_map_without_touching_other_copies(tmp_path, monkeypatch):
    import sqlite3
    import hotspot_problem_api
    import hotspot_service as service
    from hotspot_problem_store import init_schema

    primary = tmp_path / "pipeline/data/workflow.sqlite3"
    primary.parent.mkdir(parents=True)
    relative = "outputs/need-map-demo/trial.sqlite3"
    shared = tmp_path / relative
    shared.parent.mkdir(parents=True)
    init_schema(shared)
    (primary.parent / "problem-map-preview.json").write_text(json.dumps({"database": relative, "port": 18795}))
    monkeypatch.setattr(service, "DEFAULT_DB", primary)
    monkeypatch.setattr(hotspot_problem_api, "RADAR_OUTPUT", tmp_path / "outputs/hotspot-radar")

    def create(db, preview, title):
        api = TestClient(service.create_app(db, tmp_path, preview=preview), base_url=HOST)
        result = api.post("/api/problems/review/edit", json={"request_id": "review-" + title, "action": "create", "title": title})
        assert result.json().get("ok"), result.text

    create(primary, False, "Browser")
    create(shared, True, "Desktop")
    isolated = tmp_path / "unrelated.sqlite3"
    create(isolated, True, "Isolated")

    def titles(db):
        with sqlite3.connect(db) as conn:
            return sorted(row[0] for row in conn.execute("SELECT title FROM need_problem"))

    assert titles(shared) == ["Browser", "Desktop"]
    assert titles(primary) == []
    assert titles(isolated) == ["Isolated"]

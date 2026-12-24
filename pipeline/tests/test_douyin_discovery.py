"""离线测试日常入口，命中/空结果/授权错误均由固定响应模拟。"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cli
from engine import WorkflowEngine
from renderer import render_douyin_leads


@pytest.fixture(autouse=True)
def forbid_fallback_even_if_a_paid_source_is_available(monkeypatch):
    monkeypatch.setattr(cli, "tikhub_enabled", lambda: True)
    monkeypatch.setattr(cli, "collect_douyin_tikhub", lambda *a, **kw: pytest.fail("unexpected provider switch"))


def test_scheduled_search_keeps_evidence_without_counting_people_twice(tmp_path, monkeypatch, capsys):
    calls = []

    def collect(keyword, **kwargs):
        calls.append(keyword)
        assert kwargs["timeout"] == 24
        assert (kwargs["publish_time"], kwargs["sort_type"], kwargs["search_types"]) == (7, 2, ("video",))
        work = {"video_id": "100", "kind": "video", "title": "照片被退回", "url": "https://www.douyin.com/video/100",
                "published_at": "2025-01-01T00:00:00+00:00"}
        comment = {"video_id": "100", "comment_id": "200", "parent_id": None, "text": "上传总是失败怎么办？", "nickname": "SHOULD_NOT_BE_STORED"}
        ok = {"operation": "search.video", "state": "ok", "count": 1, "code": None}
        rows = {"operation": "comment.list", "state": "ok", "count": 1, "code": None, "nontext_count": 2}
        denied = {"operation": "comment.list", "state": "access_denied", "count": None, "code": "DENIED"}
        partial = keyword == "词二"
        return {"keyword": keyword, "state": "partial" if partial else "ok", "works": [work],
                "comments": [comment], "checks": [ok, denied] if partial else [ok, rows],
                "distinct_commenters": None}

    monkeypatch.setattr(cli, "collect_douyin", collect)
    out = tmp_path / "result.json"
    brief = tmp_path / "brief.md"
    db = tmp_path / "run.sqlite"
    args = cli.build_parser().parse_args(["run-scheduled", "--douyin-provider", "official", "--live", "--allow-network", "--db", str(db),
        "--run-id", "test", "--keyword", "词一", "--keyword", "词一", "--keyword", "词二",
        "--douyin-days", "7", "--douyin-sort", "2", "--timeout", "24", "--out-json", str(out),
        "--out-brief", str(brief), "--print-leads"])
    assert args.func(args) == 0
    compact = capsys.readouterr().out
    assert compact.count("上传总是失败怎么办") == 1
    assert "https://www.douyin.com/video/100" in compact
    assert "access_denied" in compact and "未知" in compact
    assert "微程选型雷达简报" not in compact
    snapshot = json.loads(out.read_text(encoding="utf-8"))
    report = snapshot["douyin_discovery"]
    assert calls == ["词一", "词二"]
    assert [q["state"] for q in report["queries"]] == ["ok", "partial"]
    assert report["works"][0]["keywords"] == calls and len(report["works"]) == 1
    assert len(report["works"][0]["comments"]) == 1
    assert "SHOULD_NOT_BE_STORED" not in json.dumps(snapshot)
    assert report["queries"][1]["checks"][-1]["count"] is None
    assert not snapshot["cards"] and not snapshot["actions"]
    assert "上传总是失败怎么办" in brief.read_text(encoding="utf-8")
    assert "发布于 2025-01-01" in brief.read_text(encoding="utf-8")
    assert report["queries"][0]["checks"][1]["nontext_count"] == 2
    assert "尚未提交项目评估" in brief.read_text(encoding="utf-8")
    assert "请先排查" not in brief.read_text(encoding="utf-8")
    assert report["publish_time"] == 7 and report["sort_type"] == 2
    with WorkflowEngine(db_path=db) as engine:
        assert engine.export_snapshot("test")["douyin_discovery"] == report


@pytest.mark.parametrize("override", [None, 22.0])
def test_unavailable_is_unknown_and_other_sources_still_run(tmp_path, monkeypatch, override):
    order = []

    def collect(keyword, **kwargs):
        order.append(keyword)
        assert kwargs["timeout"] == (override or 45.0)
        assert (kwargs["publish_time"], kwargs["sort_type"], kwargs["search_types"]) == (0, 0, ("video", "image-text"))
        state = "empty" if keyword == "空词" else "auth_required"
        return {"keyword": keyword, "state": state, "works": [], "comments": [],
                "checks": [{"operation": "search.video", "state": state, "count": 0 if state == "empty" else None, "code": None}]}

    def fetch(src, **kwargs):
        order.append(src["source_id"])
        assert kwargs["timeout_sec"] == (override or 10.0)
        return {"kind": "fetch", "id": src["source_id"], "status": 200, "body": '{"items":[]}'}

    monkeypatch.setattr(cli, "collect_douyin", collect)
    monkeypatch.setattr(cli, "fetch_live_source", fetch)
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"sources": [
        {"source_id": "official-search", "source_tier": "S4", "format": "douyin_official_cli", "enabled": True,
         "search_terms": ["空词", "鉴权失败", "同批后续词"]},
        {"source_id": "supporting", "enabled": True, "format": "json_list"},
        {"source_id": "manual-inbox", "enabled": True, "format": "manual"}]}), encoding="utf-8")
    out = tmp_path / "result.json"
    args = cli.build_parser().parse_args(["run-scheduled", "--douyin-provider", "official", "--live", "--allow-network", "--registry", str(registry),
        "--db", ":memory:", "--out-json", str(out)] + (["--timeout", str(override)] if override else []))
    assert args.func(args) == 0
    snapshot = json.loads(out.read_text(encoding="utf-8"))
    assert order == ["空词", "鉴权失败", "supporting"]
    assert [row["raw_count"] for row in snapshot["source_health"]] == [0, None, None, 0]
    assert snapshot["source_health"][2]["fetch_status"] == "FETCH_NOT_RUN"
    queries = snapshot["douyin_discovery"]["queries"]
    assert [q["work_count"] for q in queries] == [0, None, None]
    assert [q["state"] for q in queries] == ["empty", "auth_required", "not_run"]


def test_douyin_keeps_existing_network_gate(monkeypatch):
    monkeypatch.setattr(cli, "collect_douyin", lambda *a, **kw: pytest.fail("unexpected call"))
    parser = cli.build_parser()
    args = parser.parse_args(["run-scheduled", "--db", ":memory:"])
    assert args.func(args) == 0
    args = parser.parse_args(["run-scheduled", "--live", "--db", ":memory:"])
    with pytest.raises(PermissionError):
        args.func(args)


def test_compact_leads_caps_sources_filters_and_deduplicates():
    repeat = "上传总是失败怎么办？"
    groups = [
        ["👍👍", "需要批量压缩文件的可以私信我免费领取教程", repeat, "怎么批量压缩照片？", "照片无法导出怎么办？"],
        [repeat, "如何把文件压缩到指定大小？" + "甲" * 100, "报名系统上传照片失败怎么办？"],
        ["怎么把表格转成 PDF？", "如何导出带签名的 PDF？"],
    ]
    works = []
    for index, texts in enumerate(groups, start=1):
        works.append({"video_id": str(index), "url": f"https://www.douyin.com/video/{index}",
                      "comments": [{"comment_id": str(cid), "parent_id": "123" if index == 2 else None,
                                    "text": text} for cid, text in enumerate(texts, start=1)]})
    report = {"works": works, "queries": [{"keyword": "上传", "state": "ok", "checks": []}]}
    compact = render_douyin_leads(report)
    assert compact.count("https://www.douyin.com/video/") == 5
    assert all(1 <= compact.count(work["url"]) <= 2 for work in works)
    assert compact.count(repeat) == 1
    assert "回复" in compact and "评论" in compact
    assert "私信" not in compact and "👍" not in compact
    excerpts = re.findall(r"「(.*?)」", compact)
    assert len(excerpts) == 5 and all(0 < len(excerpt) <= 60 for excerpt in excerpts)


def test_compact_leads_distinguishes_failed_search_from_no_matching_text():
    failed = {"works": [], "queries": [{"keyword": "报名", "state": "unavailable",
              "checks": [{"operation": "search video", "state": "unavailable"}]}]}
    message = render_douyin_leads(failed)
    assert "search video" in message and "unavailable" in message and "未知" in message
    sampled = {"works": [{"url": "https://www.douyin.com/video/123", "comments": [{"text": "谢谢分享"}]}],
               "queries": [{"keyword": "报名", "state": "ok", "checks": []}]}
    message = render_douyin_leads(sampled)
    assert "未匹配" in message and "评论" in message

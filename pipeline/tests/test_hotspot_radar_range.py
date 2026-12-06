import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hotspot_radar_range import build_range


def post(platform, post_id, url, comments=0, scene="文件处理"):
    return {"platform": platform, "id": post_id, "url": url, "scene": scene,
            "comments": [{"text": "回复"} for _ in range(comments)]}


def store(root, day, items, sources, mode="daily", status="complete", **extra):
    path = root / day / mode / "report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"date": day, "mode": mode, "status": status, "inspected": len(items),
                                "items": items, "sources": [{"platform": p, "status": s}
                                                            for p,s in sources.items()], **extra}), encoding="utf-8")
    return path


def test_cross_day_identity_and_observation_counts(tmp_path):
    old = post("dcloud", "7", "https://Example.org/issue?id=7", 2)
    alias = post("miniprogram_github", "repo#7", "https://example.org:443/issue?utm_source=a&id=7#comment", 1)
    renamed = post("miniprogram_github", "repo#7", "https://example.org/changed-link", 1)
    unrelated = post("dcloud", "8", "https://example.org/issue?id=8", 0)
    store(tmp_path, "2026-12-01", [old], {"dcloud":"ok", "douyin":"unavailable"})
    store(tmp_path, "2026-12-02", [alias], {"miniprogram_github":"ok"}, status="partial")
    store(tmp_path, "2026-12-03", [renamed,unrelated], {"miniprogram_github":"ok", "dcloud":"ok"})
    store(tmp_path, "2026-12-03", [post("test","1","https://example.org/no")], {"test":"ok"}, mode="special")
    result = build_range(tmp_path, date(2026,12,1), date(2026,12,4))
    days = result["days"]
    assert [r["date"] for r in days] == ["2026-12-01","2026-12-02","2026-12-03","2026-12-04"]
    assert [r["inspected"] for r in days] == [1,1,3,None]
    assert result["totals"] == {"calendar_days":4,"report_days":3,"observed_days":3,"unique_posts":3,
                                "post_observations":5,"comment_observations":4}
    assert days[2]["platforms"]["test"] == 1
    assert all(r["platforms"]["douyin"] is None for r in days)
    matrix = {(r["platform"],r["scene"]):r for r in result["matrix"]}
    assert matrix["miniprogram_github","文件处理"]["dates"] == ["2026-12-02","2026-12-03"]
    assert matrix["miniprogram_github","文件处理"]["unique_posts"] == 1
    assert matrix["dcloud","文件处理"]["observations"] == 2


def test_day_search_receipts_and_midnight_spillover(tmp_path):
    from hotspot_radar_day import build_day
    late = dict(post("test","1","https://example.org/1"), observed_at="2026-12-02T00:03:00+08:00")
    receipt = {"same_day_skipped":4, "recent_revisits":1}
    path = store(tmp_path, "2026-12-01", [late], {"test":"ok"}, dedup=receipt)
    report = json.loads(path.read_text(encoding="utf-8"))
    report["sources"][0]["discovery_requests"] = {"dispatched":3, "reused":2}
    path.write_text(json.dumps(report), encoding="utf-8")
    old = build_day(tmp_path, date(2026,12,1))
    assert old["dedup"]["same_day_skipped"] == 4 and old["dedup"]["discovery"]["reused"] == 2
    assert "复用已有结果 2 次" in old["summary"]
    assert "dedup" not in build_day(tmp_path, date(2026,12,2))


def test_missing_failed_zero_and_damaged_files_are_distinct(tmp_path):
    store(tmp_path, "2026-12-02", [], {"qqchannel":"rate_limited"},status="failed")
    store(tmp_path, "2026-12-03", [], {"qqchannel":"empty","douyin":"unavailable"},status="partial")
    file = store(tmp_path, "2026-12-04", [], {"qqchannel":"ok"})
    file.write_text("{broken", encoding="utf-8")
    store(tmp_path, "2026-12-05", [], {"qqchannel":"unavailable"},status="partial")
    store(tmp_path, "2026-12-06", [], {"qqchannel":"ok"},status="partial",
          issues=[{"platform":"qqchannel","status":"rate_limited"}])
    result = build_range(tmp_path,date(2026,12,1),date(2026,12,6))
    days = result["days"]
    assert [r["status"] for r in days] == ["missing","failed","partial","invalid","partial","partial"]
    assert [r["inspected"] for r in days] == [None,None,0,None,None,None]
    assert [r["platforms"]["qqchannel"] for r in days] == [None,None,0,None,None,None]
    assert days[5]["source_status"]["qqchannel"] == "rate_limited"
    assert result["totals"]["unique_posts"] == 0 and result["totals"]["observed_days"] == 1
    all_missing = build_range(tmp_path,date(2026,11,1),date(2026,11,1))
    assert all_missing["totals"]["unique_posts"] is None
    assert all_missing["totals"]["comment_observations"] is None


def test_range_validation_and_wrong_report_identity(tmp_path):
    for start,end,mode in [(date(2026,12,2),date(2026,12,1),"daily"),
                           (date(2024,1,1),date(2026,1,1),"daily"),
                           (date(2026,12,1),date(2026,12,1),"../special")]:
        with pytest.raises(ValueError):
            build_range(tmp_path,start,end,mode)
    path = store(tmp_path,"2026-12-01",[],{})
    data = json.loads(path.read_text(encoding="utf-8"))
    data["date"] = "2026-11-30"
    path.write_text(json.dumps(data),encoding="utf-8")
    assert build_range(tmp_path,date(2026,12,1),date(2026,12,1))["days"][0]["status"] == "invalid"


def test_successful_zero_and_report_days_across_calendar_boundaries(tmp_path):
    store(tmp_path, "2024-02-29", [], {}, status="complete")
    result = build_range(tmp_path, date(2024,2,28), date(2024,3,1))
    assert [r["inspected"] for r in result["days"]] == [None,0,None]
    assert result["totals"]["unique_posts"] == 0
    assert result["totals"]["comment_observations"] == 0

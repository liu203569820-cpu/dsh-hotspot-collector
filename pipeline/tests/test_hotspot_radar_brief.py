import json
import sys
from collections import Counter
from pathlib import Path
from datetime import date

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hotspot_radar_brief import BriefConflict, compact_report, publish_brief
from hotspot_radar import seeds_for, seed_plan, run_batch


DAY = "2026-12-05"


def fixture(root):
    out = root / DAY / "daily"
    out.mkdir(parents=True)
    rows = [{"id":str(i),"scene":"开放发现","title":f"操作 {i}","excerpt":"保存失败，重新设置后解决。","comments":[],
             "url":f"https://example.org/{i}","kind":"测试样本","platform":"qqchannel" if i==8 else "dcloud"}
            for i in range(10)]
    report = {"date":DAY, "mode":"daily", "status":"complete", "finished_at":"2026-12-05T07:05:00+08:00",
              "items":rows, "sources":[], "planned":10, "inspected":10, "candidate_count":20,"summary":"实读 10 篇。"}
    (out/"report.json").write_text(json.dumps(report),encoding="utf-8")
    return out


def test_compact_balances_platforms_and_bounds_payload(tmp_path):
    fixture(tmp_path)
    data = compact_report(tmp_path,DAY,"daily")
    assert len(data["evidence"]) == 8 and {r["platform"] for r in data["evidence"][:2]} == {"dcloud","qqchannel"}
    assert [r["index"] for r in data["evidence"]] == list(range(1,9))
    assert all(row["quote"] and row["url"] for row in data["evidence"])


def test_model_sample_uses_platform_weights_and_keeps_real_ranks(tmp_path):
    path = fixture(tmp_path) / "report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    weights = {"douyin":30, "weibo":25, "zhihu":20, "qqchannel":15, "v2ex":4,
               "dcloud":3, "miniprogram_github":2, "superuser":1}
    template = report["items"][0]
    report["items"] = [
        {**template, "platform":platform, "url":f"https://example.org/{platform}/{i}",
         "kind":"社区搜索" if platform == "qqchannel" else "平台热榜", "rank":i}
        for platform in reversed(weights) for i in range(9, 0, -1)
    ]
    path.write_text(json.dumps(report), encoding="utf-8")
    data = compact_report(tmp_path, DAY, "daily")
    counts = Counter(item["platform"] for item in data["evidence"])
    assert counts == {"douyin":2, "weibo":2, "zhihu":2, "qqchannel":1, "v2ex":1}
    allocation = data["platform_allocation"]
    assert allocation["target_percent"] == weights
    assert allocation["selected"] == {p:counts[p] for p in weights}
    assert allocation["daily_estimate_cny"] == 0.50
    assert allocation["reference_cny"]["douyin"] == 0.15
    assert allocation["reference_cny"]["superuser"] == 0.005
    assert [item["rank"] for item in data["evidence"] if item["platform"] == "douyin"] == [1,2]
    assert all("rank" not in item for item in data["evidence"] if item["platform"] == "qqchannel")


def test_unreadable_leads_do_not_consume_model_slots(tmp_path):
    path = fixture(tmp_path) / "report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    row = report["items"][0]
    report["items"] = ([{**row, "platform":"douyin", "url":""}] * 9
                       + [{**row, "platform":"weibo", "excerpt":""}] * 9
                       + [{**row, "platform":"weibo", "url":f"https://example.org/weibo/{i}"} for i in range(10)])
    path.write_text(json.dumps(report), encoding="utf-8")
    data = compact_report(tmp_path, DAY, "daily")
    distribution = data["platform_allocation"]["selected"]
    assert distribution["weibo"] == 8 and distribution["douyin"] == 0 and sum(distribution.values()) == 8
    assert len({item["url"] for item in data["evidence"]}) == 8


def test_publish_is_validated_idempotent_and_rerenders(tmp_path):
    out = fixture(tmp_path)
    seen = []
    def render(report, path):
        assert path == out
        seen.append(report["agent_brief"])
        (path/"map.html").write_text("published", encoding="utf-8")

    findings=[{"finding":"保存时遇到困难。","evidence_urls":["https://example.org/1"]}]
    receipt = publish_brief(tmp_path,DAY,"daily",findings,render=render)
    again = publish_brief(tmp_path,DAY,"daily",findings,render=render)
    assert receipt["published_at"] == again["published_at"] and len(seen) == 2
    assert json.loads((out/"report.json").read_text(encoding="utf-8"))["agent_brief"]["findings"] == findings
    with pytest.raises(BriefConflict):
        publish_brief(tmp_path,DAY,"daily",[{**findings[0],"finding":"另一个版本"}],render=render)
    for bad in ([], findings*4, [{"finding":"猜测","evidence_urls":["https://other.org/"]}],
                [{"finding":"a"*301,"evidence_urls":["https://example.org/1"]}]):
        with pytest.raises(ValueError):
            publish_brief(tmp_path,DAY,"daily",bad,render=render)
    with pytest.raises(ValueError):
        compact_report(tmp_path,"../elsewhere","daily")


def test_next_focus_is_grounded_and_only_changes_one_slot_tomorrow(tmp_path):
    fixture(tmp_path)
    tomorrow=date(2026,12,6)
    defaults=seeds_for(tomorrow)
    focus=next(scene for scene in compact_report(tmp_path,DAY,"daily")["available_scenes"] if scene not in defaults)
    findings=[{"finding":"只有这份样本支持这个方向。","evidence_urls":["https://example.org/1"]}]
    with pytest.raises(ValueError):
        publish_brief(tmp_path,DAY,"daily",findings,{"scene":focus,"evidence_url":"https://example.org/invented"},render=lambda *a:None)
    steering={"scene":focus,"evidence_url":"https://example.org/1"}
    publish_brief(tmp_path,DAY,"daily",findings,steering,render=lambda *a:None)
    assert seed_plan(tmp_path,tomorrow)["seeds"] == [focus,*defaults[:2]]
    assert seed_plan(tmp_path,date(2026,12,7))["focus_source"] is None
    seen=[]
    def collect(db,*,deep,seeds):
        seen.extend(seeds)
        return [],[]
    result=run_batch(tmp_path,tomorrow,"special",None,collect,None,lambda *a:None)
    assert result["seeds"]==seen and result["focus_source"]["scene"]==focus
    assert result["focus_source"]["mode"]=="daily"

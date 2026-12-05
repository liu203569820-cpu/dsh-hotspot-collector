"""离线自测套件：验证 SQLite 持久化幂等、来源超时零推荐形态 1a、AUTH_PENDING 硬拦截与 TrendRadar 隔离读取。

纯离线零外网请求，使用临时目录，退出码 0 表示全通过。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from collector import fetch_live_source, load_source_registry, load_trendradar_handoff  # noqa: E402
from engine import (  # noqa: E402
    FETCH_EMPTY_UNKNOWN,
    FETCH_FAILED,
    FETCH_OK_MATCHED,
    FETCH_OK_NO_MATCH,
    STATE_APPROVED,
    STATE_READY,
    STATE_REJECTED,
    STATUS_ZERO_REC,
    WorkflowEngine,
)
from renderer import render_brief_markdown, render_card_markdown  # noqa: E402


def test_timeout_zero_rec_mode_1a_rendering() -> None:
    """来源全部超时得到 0 张卡时，必须渲染为形态 1a，严禁写“全部未通过门禁”。"""
    events = [
        {"kind": "fetch", "id": "S1-TIMEOUT", "source_tier": "S1", "status": 0, "body": "", "error": "TimeoutError"}
    ]
    with WorkflowEngine(":memory:") as eng:
        snap = eng.process_events(events, run_id="run_timeout_demo")
    assert snap["recommendation_status"] == STATUS_ZERO_REC
    assert snap["cards"] == []
    assert snap["source_health"][0]["fetch_status"] == FETCH_FAILED
    assert snap["source_health"][0]["raw_count"] is None
    assert snap["source_health"][0]["matched_count"] is None

    md = render_brief_markdown(snap, trigger_label="定时汇总", date_str="2026-12-01")
    assert "本次未取得可评估线索" in md
    assert "`FETCH_FAILED`" in md
    assert "`null`" in md
    assert "全部未通过 G1–G5" not in md
    assert "Go card_" not in md


def test_rejected_card_hides_go_and_blocks_dev_approval() -> None:
    """缺独立痛点的手动评估卡必须保持 REJECTED_ZERO_REC，隐藏 Go 指令且对 Go 零研发动作。"""
    ev_assess = {
        "kind": "assess",
        "event_id": "m_nopain",
        "trigger_type": "manual",
        "topic": ["wxapp", "no-pain-demo", "tester"],
        "input": "评估：无痛点热词",
        "evidence": {
            "sources": [{"url": "https://notice.invalid/1"}],
            "pain_evidence": [],
            "free_gap_record": None,
            "timing": {},
            "fit_ref": None,
            "prices_cny": [8],
            "payment_proof": None,
        },
    }
    with WorkflowEngine(":memory:") as eng:
        snap1 = eng.process_events([ev_assess], run_id="run_reject_demo")
        card = snap1["cards"][0]
        assert card["state"] == STATE_REJECTED
        assert card["payment_status"] == "UNVERIFIED"
        card_md = render_card_markdown(card)
        assert f"Go {card['card_id']}" not in card_md
        assert "不提供研发批准指令" in card_md

        # 强行发送老板 Go 也不得登记研发动作
        snap2 = eng.process_events(
            [{"kind": "approval", "actor": "owner", "command": f"Go {card['card_id']}"}],
            run_id="run_reject_go_attempt",
        )
        assert snap2["actions"] == []
        assert snap2["cards"][0]["state"] == STATE_REJECTED
        assert snap2["cards"][0]["authorization"]["dev_approved"] is False


def test_sqlite_persistence_and_two_layer_idempotency() -> None:
    """跨进程重启 SQLite 后，同 event_id 重投忽略、同题新 event_id 递增版本号，三本工时分账正常。"""
    evidence_ready = {
        "sources": [{"url": "https://notice.invalid/spec"}],
        "pain_evidence": [{"url": "https://feedback.invalid/u1"}],
        "free_gap_record": {
            "baseline": "免费表",
            "observed_gap": "手机手工摘抄易错",
            "comparison_ref": "fixture:c1",
        },
        "timing": {
            "evaluated_at": "2026-11-01T00:00:00+00:00",
            "lead_hours": 24,
            "deadline": "2026-11-05T00:00:00+00:00",
            "needed_hours": 6,
            "repeat_ref": None,
        },
        "fit_ref": "fixture:fit",
        "prices_cny": [8, 148],
        "payment_proof": None,
    }
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "state.sqlite3"
        with WorkflowEngine(db) as eng1:
            eng1.process_event(
                {
                    "kind": "assess",
                    "event_id": "s1",
                    "trigger_type": "scheduled",
                    "topic": ["wxapp", "sample-quote", "maker"],
                    "input": "定时发现",
                    "evidence": evidence_ready,
                }
            )
            eng1.record_owner_minutes("eval_review", 4.5, "审阅简报")

        with WorkflowEngine(db) as eng2:
            # 手动新事件命中同题（大小写与空格差异）+ 重投同一事件 m1
            m1 = {
                "kind": "assess",
                "event_id": "m1",
                "trigger_type": "manual",
                "topic": [" WXAPP ", "Sample-Quote", "maker "],
                "input": "评估：示例报价",
                "evidence": evidence_ready,
            }
            snap = eng2.process_events([m1, dict(m1)])
            assert len(snap["cards"]) == 1
            c = snap["cards"][0]
            assert c["card_id"] == "card_84169d6e6676"
            assert c["card_revision"] == 2
            assert [t["event_id"] for t in c["triggers"]] == ["s1", "m1"]
            assert len(snap["deliveries"]) == 2
            assert c["state"] == STATE_READY

            # 两次老板 Go 仅产生一次授权动作
            go = {"kind": "approval", "actor": "owner", "command": "Go card_84169d6e6676"}
            snap_go = eng2.process_events([go, dict(go)])
            assert snap_go["cards"][0]["state"] == STATE_APPROVED
            assert len(snap_go["actions"]) == 1


def test_registry_blocks_auth_pending_and_offline_guard() -> None:
    """验证默认登记表通过校验，强行启用 AUTH_PENDING 源会抛 PermissionError，离线保护拦截外网。"""
    reg_path = PIPELINE_DIR / "config" / "sources.registry.json"
    sources = load_source_registry(reg_path)
    assert any(s["compliance_status"] == "AUTH_PENDING" and not s["enabled"] for s in sources)

    # 篡改一份临时登记表启用 AUTH_PENDING 源 -> 必须抛 PermissionError
    with tempfile.TemporaryDirectory() as td:
        bad_reg = Path(td) / "bad.json"
        raw = json.loads(reg_path.read_text(encoding="utf-8"))
        for s in raw["sources"]:
            if s["compliance_status"] == "AUTH_PENDING":
                s["enabled"] = True
        bad_reg.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        try:
            load_source_registry(bad_reg)
            raise AssertionError("预期应拦截 AUTH_PENDING 源启用")
        except PermissionError:
            pass

    # 离线模式强调用 fetch_live_source 必须抛 PermissionError
    try:
        fetch_live_source(sources[0], allow_network=False)
        raise AssertionError("预期离线模式应禁止外网采集")
    except PermissionError:
        pass


def test_trendradar_isolated_handoff_file_loading() -> None:
    """验证只读 JSON 文件隔离读取 TrendRadar 快照的四种状态分类。"""
    with tempfile.TemporaryDirectory() as td:
        handoff = Path(td) / "tr.json"
        handoff.write_text(
            json.dumps(
                {
                    "feeds": [
                        {"source_id": "tr-match", "source_tier": "S4", "entries": [{"title": "教资证件照规格报错"}]},
                        {"source_id": "tr-nomatch", "source_tier": "S4", "entries": [{"title": "明星八卦热搜"}]},
                        {"source_id": "tr-empty", "source_tier": "S4", "entries": []},
                        {"source_id": "tr-timeout", "source_tier": "S4", "error": "TimeoutError"},
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        events = load_trendradar_handoff(handoff)
        with WorkflowEngine(":memory:") as eng:
            snap = eng.process_events(events, run_id="run_tr_isolated")
        statuses = {r["source_id"]: r["fetch_status"] for r in snap["source_health"]}
        assert statuses == {
            "tr-match": FETCH_OK_MATCHED,
            "tr-nomatch": FETCH_OK_NO_MATCH,
            "tr-empty": FETCH_EMPTY_UNKNOWN,
            "tr-timeout": FETCH_FAILED,
        }


def test_cli_end_to_end_timeout_failure_output() -> None:
    """通过真实 CLI 子进程执行来源超时+零推荐端到端场景，验证返回码 0 与简报渲染。"""
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        ev_file = td_path / "timeout_events.json"
        ev_file.write_text(
            json.dumps(
                [
                    {
                        "kind": "fetch",
                        "id": "S1-EXAM-TIMEOUT",
                        "source_tier": "S1",
                        "status": 0,
                        "body": "",
                        "error": "TimeoutError: connect timed out",
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        brief_out = td_path / "brief.md"
        json_out = td_path / "snap.json"
        db_out = td_path / "run.sqlite3"
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(PIPELINE_DIR / "cli.py"),
                "run-scheduled",
                "--db",
                str(db_out),
                "--run-id",
                "run_cli_timeout_test",
                "--events-json",
                str(ev_file),
                "--out-brief",
                str(brief_out),
                "--out-json",
                str(json_out),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == 0, proc.stderr
        brief_txt = brief_out.read_text(encoding="utf-8")
        assert "本次未取得可评估线索" in brief_txt
        assert "TimeoutError: connect timed out" in brief_txt
        assert "全部未通过 G1–G5" not in brief_txt


def main() -> int:
    tests = [
        test_timeout_zero_rec_mode_1a_rendering,
        test_rejected_card_hides_go_and_blocks_dev_approval,
        test_sqlite_persistence_and_two_layer_idempotency,
        test_registry_blocks_auth_pending_and_offline_guard,
        test_trendradar_isolated_handoff_file_loading,
        test_cli_end_to_end_timeout_failure_output,
    ]
    for fn in tests:
        fn()
        print(f"PASS  {fn.__name__}")
    print(f"OFFLINE_SELF_TEST: {len(tests)}/{len(tests)}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

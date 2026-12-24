"""微程最小双触发热点采集与简报管线 CLI 入口（Windows / Ubuntu 通用，零第三方依赖）。

子命令：
- replay-acceptance : 黑盒对接 验收样例 inputs.json，逐例隔离沙箱产出 observations.json
- run-scheduled     : 定时入口（离线读隔离快照/事件 JSON，或放行后 --live --allow-network 实机采集），输出简报与 JSON
- eval-manual       : 老板主动入口（评估关键词/链接），复用同一 SQLite 与幂等状态机，输出决策卡与回执
- approve           : 登记老板显式 Go/Kill 指令（硬校验 actor=owner 与卡片就绪状态）
- check-registry    : 校验源合规登记表（验证 AUTH_PENDING 源未被启用）
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from collector import fetch_live_source, load_source_registry, load_trendradar_handoff  # noqa: E402
from douyin_cli import collect_douyin  # noqa: E402
from douyin_discovery import collect_discovery  # noqa: E402
from douyin_tikhub import SOURCE_ID as TIKHUB_SOURCE_ID, collect_douyin_tikhub, is_enabled as tikhub_enabled  # noqa: E402
from engine import WorkflowEngine  # noqa: E402
from renderer import render_brief_markdown, render_card_markdown, render_douyin_leads  # noqa: E402


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def cmd_replay_acceptance(args: argparse.Namespace) -> int:
    """黑盒运行外部验收输入集合：每用例独立空白内存 SQLite，严禁读取预期或参考实现。"""
    cases = _read_json(Path(args.inputs))
    if not isinstance(cases, list):
        raise ValueError("inputs.json 必须是包含 {id, events} 对象的数组")

    observations: Dict[str, Any] = {}
    for case in cases:
        case_id = str(case["id"])
        events = case["events"]
        with WorkflowEngine(db_path=":memory:", engine_name="lightweight_fallback") as eng:
            observations[case_id] = eng.process_events(events, run_id=f"replay_{case_id}")

    out_text = json.dumps(observations, ensure_ascii=False, indent=2)
    if args.out:
        _write_text(Path(args.out), out_text + "\n")
    else:
        print(out_text)
    return 0


def cmd_run_scheduled(args: argparse.Namespace, *, quiet: bool = False) -> int:
    if args.keyword and not args.live:
        raise ValueError("--keyword 用于实机搜索，请搭配 --live --allow-network")
    run_id = args.run_id or datetime.now(timezone.utc).strftime("run_%Y%m%d_%H%M%S_%f")
    events: List[Dict[str, Any]] = []
    discovery = None
    engine_name = "lightweight_fallback"

    if args.events_json:
        loaded = _read_json(Path(args.events_json))
        events.extend(loaded if isinstance(loaded, list) else loaded.get("events", []))

    if args.trendradar_handoff:
        engine_name = "trendradar_isolated"
        events.extend(load_trendradar_handoff(Path(args.trendradar_handoff)))

    if args.live:
        if not args.allow_network:
            raise PermissionError("使用 --live 实机抓源必须显式传入 --allow-network 确认已获外网放行授权")
        registry_path = Path(args.registry)
        sources = load_source_registry(registry_path)
        for src in sources:
            if not src.get("enabled") or src.get("format") == "manual" or src.get("activation") == "plugin_on_demand":
                continue
            if src.get("format") == "douyin_official_cli":
                selected_type = args.douyin_type or ("video" if args.douyin_days else "both")
                search_types = ("video", "image-text") if selected_type == "both" else (selected_type,)
                provider = getattr(args, "douyin_provider", "auto")
                use_tikhub = provider == "tikhub" or (provider == "auto" and tikhub_enabled())
                if use_tikhub:
                    active_src = {**src, "source_id": TIKHUB_SOURCE_ID}
                    collector_fn = lambda term, **kw: collect_douyin_tikhub(term, budget_db=args.db, **kw)
                else:
                    active_src = src
                    collector_fn = collect_douyin
                health_events, discovery = collect_discovery(
                    active_src, args.keyword, collector_fn, search_types=search_types, publish_time=args.douyin_days,
                    sort_type=args.douyin_sort, limit=args.douyin_works, comment_limit=args.douyin_comments,
                    reply_limit=args.douyin_replies, comment_pages=args.douyin_pages, reply_threads=args.douyin_reply_threads,
                    timeout=45.0 if args.timeout is None else args.timeout,
                )
                events.extend(health_events)
            else:
                events.append(fetch_live_source(src, allow_network=True, timeout_sec=10.0 if args.timeout is None else args.timeout))

    with WorkflowEngine(db_path=args.db, engine_name=engine_name) as eng:
        if discovery is not None:
            eng.record_douyin_discovery(run_id, discovery)
        snapshot = eng.process_events(events, run_id=run_id, current_run_health=discovery is not None)

    print_brief = not quiet and (args.print_brief or not (args.print_leads or args.out_brief or args.out_json))
    if args.out_brief or print_brief:
        brief_md = render_brief_markdown(snapshot, trigger_label="定时汇总")
        if args.out_brief:
            _write_text(Path(args.out_brief), brief_md)
    if args.out_json:
        _write_text(Path(args.out_json), json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    if args.print_leads and not quiet:
        print(render_douyin_leads(snapshot.get("douyin_discovery")))
    elif print_brief:
        print(brief_md)
    return 0


def cmd_eval_manual(args: argparse.Namespace) -> int:
    run_id = args.run_id or datetime.now(timezone.utc).strftime("manual_%Y%m%d_%H%M%S")
    if args.event_json:
        event = _read_json(Path(args.event_json))
        event["kind"] = "assess"
        event["trigger_type"] = "manual"
    else:
        topic = [p.strip() for p in args.topic.split("|")]
        sources = [{"url": args.source_url}] if args.source_url else []
        event = {
            "kind": "assess",
            "event_id": args.event_id,
            "trigger_type": "manual",
            "topic": topic,
            "input": args.query,
            "evidence": {
                "sources": sources,
                "pain_evidence": [],
                "free_gap_record": None,
                "timing": {},
                "fit_ref": None,
                "prices_cny": [],
                "payment_proof": None,
            },
        }

    with WorkflowEngine(db_path=args.db, engine_name="lightweight_fallback") as eng:
        snapshot = eng.process_events([event], run_id=run_id)

    if args.out_json:
        _write_text(Path(args.out_json), json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")

    card_md = "\n---\n\n".join(render_card_markdown(c) for c in snapshot["cards"]) if snapshot["cards"] else ""
    if args.out_card:
        _write_text(Path(args.out_card), card_md)
    else:
        print(card_md)
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    event = {"kind": "approval", "actor": args.actor, "command": f"{args.verb} {args.card_id}"}
    run_id = datetime.now(timezone.utc).strftime("approve_%Y%m%d_%H%M%S")
    with WorkflowEngine(db_path=args.db, engine_name="lightweight_fallback") as eng:
        snapshot = eng.process_events([event], run_id=run_id)
    print(json.dumps({"cards": snapshot["cards"], "actions": snapshot["actions"]}, ensure_ascii=False, indent=2))
    return 0


def cmd_check_registry(args: argparse.Namespace) -> int:
    sources = load_source_registry(Path(args.registry))
    summary = [
        {
            "source_id": s["source_id"],
            "tier": s.get("source_tier"),
            "status": s.get("compliance_status"),
            "enabled": bool(s.get("enabled", False)),
        }
        for s in sources
    ]
    print(json.dumps({"ok": True, "sources": summary}, ensure_ascii=False, indent=2))
    return 0


def cmd_route_signal(args: argparse.Namespace) -> int:
    """手动评估一张共用热点卡，仅在本机输出建议。"""
    from shared_signal import route_signal

    signal = json.loads(sys.stdin.buffer.read().decode("utf-8-sig")) if args.input == "-" else _read_json(Path(args.input))
    result = route_signal(signal, args.at or datetime.now(timezone.utc).isoformat())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="微程双触发选型采集与简报管线 V0")
    sub = parser.add_subparsers(dest="command", required=True)

    p_rep = sub.add_parser("replay-acceptance", help="黑盒运行 验收样例 inputs.json")
    p_rep.add_argument("--inputs", required=True, help="inputs.json 路径")
    p_rep.add_argument("--out", help="输出 observations.json 路径")
    p_rep.set_defaults(func=cmd_replay_acceptance)

    p_sch = sub.add_parser("run-scheduled", help="运行定时采集与简报汇总")
    p_sch.add_argument("--db", default="pipeline/data/workflow.sqlite3", help="SQLite 状态库路径")
    p_sch.add_argument("--run-id", help="自定义批次 ID")
    p_sch.add_argument("--events-json", help="离线事件/模拟响应 JSON 路径")
    p_sch.add_argument("--trendradar-handoff", help="TrendRadar 隔离进程只读交接 JSON 路径")
    p_sch.add_argument("--live", action="store_true", help="启用轻量回退实机抓源")
    p_sch.add_argument("--allow-network", action="store_true", help="显式确认已获人类放行外网采集")
    p_sch.add_argument("--registry", default=str(HERE / "config" / "sources.registry.json"))
    p_sch.add_argument("--timeout", type=float, help="覆盖每次调用的超时秒数；抖音默认 45 秒，其他源默认 10 秒")
    p_sch.add_argument("--keyword", action="append", help="微程抖音搜索词，可重复；覆盖登记表中的默认词")
    p_sch.add_argument("--douyin-works", type=int, default=3, help="每词采样作品上限")
    p_sch.add_argument("--douyin-comments", type=int, default=5, help="每页一级评论采样上限")
    p_sch.add_argument("--douyin-pages", type=int, choices=(1, 2, 3, 4), default=1, help="每部作品最多读取的一级评论页数")
    p_sch.add_argument("--douyin-reply-threads", type=int, choices=(1, 2, 3), default=1, help="每部作品最多抽查几个独立评论串")
    p_sch.add_argument("--douyin-replies", type=int, default=2, help="抽查楼中楼时的回复采样上限")
    p_sch.add_argument("--douyin-days", type=int, choices=(0, 1, 7, 180), default=0, help="作品发布时窗，0=不限")
    p_sch.add_argument("--douyin-sort", type=int, choices=(0, 1, 2), default=0, help="作品排序，0=综合、1=最多点赞、2=最新发布")
    p_sch.add_argument("--douyin-type", choices=("both", "video", "image-text"),
                       help="默认搜视频与图文；指定非零天数时默认仅搜支持发布时窗的视频")
    p_sch.add_argument("--douyin-provider", choices=("auto", "official", "tikhub"), default="auto",
                       help="抖音采集后端：auto 在显式启用 TikHub 且已配置密钥时使用 TikHub，否则走官方 CLI")
    p_sch.add_argument("--out-brief", help="输出 Markdown 简报路径")
    p_sch.add_argument("--out-json", help="输出快照 JSON 路径")
    stdout_mode = p_sch.add_mutually_exclusive_group()
    stdout_mode.add_argument("--print-brief", action="store_true", help="同时向标准输出打印简报")
    stdout_mode.add_argument("--print-leads", action="store_true", help="标准输出仅打印抖音采集缺口和最多 5 条有来源的评论线索")
    p_sch.set_defaults(func=cmd_run_scheduled)

    p_man = sub.add_parser("eval-manual", help="老板主动触发评估单条词或链接")
    p_man.add_argument("--db", default="pipeline/data/workflow.sqlite3")
    p_man.add_argument("--run-id")
    p_man.add_argument("--event-json", help="结构化 assess 事件 JSON 路径")
    p_man.add_argument("--event-id", default="manual_cli_1")
    p_man.add_argument("--topic", default="wxapp|manual-topic|general-user", help="platform|task|audience")
    p_man.add_argument("--query", default="评估：手动输入词")
    p_man.add_argument("--source-url", default="")
    p_man.add_argument("--out-card", help="输出单卡 Markdown 路径")
    p_man.add_argument("--out-json", help="输出快照 JSON 路径")
    p_man.set_defaults(func=cmd_eval_manual)

    p_app = sub.add_parser("approve", help="登记老板 Go/Kill 指令")
    p_app.add_argument("--db", default="pipeline/data/workflow.sqlite3")
    p_app.add_argument("--actor", default="owner")
    p_app.add_argument("--verb", choices=["Go", "Kill"], required=True)
    p_app.add_argument("--card-id", required=True)
    p_app.set_defaults(func=cmd_approve)

    p_reg = sub.add_parser("check-registry", help="校验源合规登记表")
    p_reg.add_argument("--registry", default=str(HERE / "config" / "sources.registry.json"))
    p_reg.set_defaults(func=cmd_check_registry)

    p_route = sub.add_parser("route-signal", help="共用热点卡的微程与频道评估（本地只读）")
    p_route.add_argument("--input", required=True, help="卡片 JSON 文件路径，- 表示标准输入")
    p_route.add_argument("--at", help="带时区的评估时间，默认现在")
    p_route.set_defaults(func=cmd_route_signal)
    return parser


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args()
    try:
        return int(args.func(args))
    except (OSError, ValueError, KeyError, PermissionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

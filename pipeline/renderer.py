"""简报（模板 A）与单卡决策卡（模板 B）Markdown 渲染器。

严格执行规范 V3 渲染边界：
- 形态 1a（evaluated_count == 0，如全部来源超时/空结果）：明确说明未取得可评估线索，严禁输出“全部未通过门禁”
- 形态 1b（evaluated_count > 0，全部拦截）：输出门禁拦截原因表，严禁展示 Go 指令
- 形态 2（1 项达标或有明确唯一首选）：仅对 CARD_READY_AWAITING_GO 显示 Go/Kill 指令
- 形态 3（2-3 项达标但暂未排出唯一首选）：如实列出并列就绪卡与待补证差异
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape
import re
from typing import Any, Dict, List, Optional
from douyin_evidence import OBSTACLE as _OBSTACLE, PROMOTION as _PROMOTION, QUESTION as _QUESTION, TASK as _TASK

from engine import (
    FETCH_FAILED,
    STATE_READY,
    STATE_REJECTED,
    STATUS_ZERO_REC,
)


def _fmt_count(val: Optional[int]) -> str:
    return "null" if val is None else str(val)


def _quote(text: str) -> str:
    plain = escape(" ".join(text.split()), quote=False)
    return re.sub(r"([\\`*_{}\[\]()|!~])", r"\\\1", plain)


def _lead_excerpt(text: str) -> str:
    text = " ".join(text.split())
    task = _TASK.search(text)
    signal = _OBSTACLE.search(text) or _QUESTION.search(text)
    if not task or not signal or _PROMOTION.search(text):
        return ""
    if len(text) <= 60:
        return text
    # Keep the task or problem visible even if a long comment begins with a greeting.
    start = min(max(0, min(task.start(), signal.start()) - 8), len(text) - 58)
    end = start + 58
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def render_douyin_leads(discovery: Optional[Dict[str, Any]]) -> str:
    """Render a bounded plain-text view of the collected evidence without another lookup."""
    if not discovery:
        return "本批未取得抖音采集记录，评论线索未知。"
    works = discovery.get("works", [])
    gaps = {}
    for query in discovery.get("queries", []):
        failed = [c for c in query.get("checks", []) if c["state"] not in ("ok", "empty")]
        for check in failed:
            gaps[f"{check['operation']} {check['state']}"] = None
        if not failed and query["state"] not in ("ok", "empty"):
            gaps[f"检索或评论 {query['state']}"] = None
    lines = ["采集缺口涉及 " + "、".join(gaps) + "，相应范围的线索未知。"] if gaps else []
    seen = set()
    found = 0
    for work in works:
        if not work.get("url"):
            continue
        per_work = 0
        for comment in work.get("comments", []):
            excerpt = _lead_excerpt(comment.get("text") or "")
            key = re.sub(r"[\W_]+", "", excerpt.casefold())
            if not key or key in seen:
                continue
            seen.add(key)
            kind = "回复" if comment.get("parent_id") else "评论"
            lines.append(f"- {kind}「{excerpt}」 {work['url']}")
            found += 1
            per_work += 1
            if per_work == 2 or found == 5:
                break
        if found == 5:
            break
    if not found:
        if any(work.get("comments") for work in works):
            lines.append("已读取的评论或回复中未匹配到带来源的任务或问题短摘。")
        elif works:
            lines.append("已取得作品，本批未取得有正文的评论或回复。")
        elif not gaps:
            lines.append("本次检索未返回作品。")
    return "\n".join(lines)


def _douyin_section(report: Dict[str, Any]) -> List[str]:
    days = report.get("publish_time", 0)
    window = f"近 {days} 天" if days else "不限"
    sort = {0: "综合", 1: "最多点赞", 2: "最新发布"}[report.get("sort_type", 0)]
    kinds = "、".join({"video": "视频", "image-text": "图文"}[kind] for kind in report.get("search_types", ("video", "image-text")))
    lines = ["", "### 微程首选发现源 · 抖音作品与评论", "",
             f"采样时间 {report['observed_at']}。检索{kinds}，作品发布时窗为{window}，按{sort}排序。"
             "每个关键词单独统计可见样本；判断热度变化还需比较多次同条件采样。", ""]
    for query in report["queries"]:
        people = query["distinct_commenters"]
        works = query["work_count"]
        lines.append(f"- {_quote(query['keyword'])} · `{query['state']}` · 见到的作品 {works if works is not None else '未知'}，"
                     f"可核对的评论账号数 {people if people is not None else '未知'}。")
        for check in query["checks"]:
            if check["state"] not in ("ok", "empty"):
                lines.append(f"  - {_quote(check['operation'])} 返回 `{check['state']}`。")
            if check.get("nontext_count"):
                lines.append(f"  - {_quote(check['operation'])} 返回 {check['nontext_count']} 条无正文记录。")
    if report["works"]:
        lines.extend(["", "按原作品去重。短摘用于复查具体任务，与付款、试用意向分别取证。", ""])
    for work in report["works"]:
        title = _quote(work["title"] or work["video_id"])
        published = f" · 发布于 {work['published_at']}" if work.get("published_at") else ""
        lines.append(f"- [{title}]({work['url']}){published} · 本次保存评论及回复短摘 {len(work['comments'])} 条。")
        for comment in work["comments"][:2]:
            kind = "回复" if comment["parent_id"] else "评论"
            lines.append(f"  - {kind}「{_quote(comment['text'])}」")
    return lines


def render_brief_markdown(
    snapshot: Dict[str, Any],
    *,
    trigger_label: str = "定时汇总",
    top_pick_card_id: Optional[str] = None,
    date_str: Optional[str] = None,
) -> str:
    run_id = snapshot.get("run_id", "run_unknown")
    engine = snapshot.get("engine", "lightweight_fallback")
    source_health: List[Dict[str, Any]] = snapshot.get("source_health") or []
    cards: List[Dict[str, Any]] = snapshot.get("cards") or []
    date_display = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    ready_cards = [c for c in cards if c.get("state") == STATE_READY]
    rejected_cards = [c for c in cards if c.get("state") == STATE_REJECTED]
    evaluated_count = len(cards)
    observed_works = (snapshot.get("douyin_discovery") or {}).get("works") or []

    # 判定简报四态：1a / 1b / 2 / 3
    if evaluated_count == 0:
        mode = "1a"
        failed_sources = [s["source_id"] for s in source_health if s.get("fetch_status") == FETCH_FAILED]
        reason_hint = (
            f"失败来源：{', '.join(failed_sources)}" if failed_sources else "无命中线索或来源返回空结果"
        )
        conclusion_line = (
            f"`{STATUS_ZERO_REC}`（**本次未取得可评估线索**，{reason_hint}；详见第 1 节来源状态，无可用 `Go` 指令）"
        )
        if observed_works:
            conclusion_line = f"`{STATUS_ZERO_REC}` · **已发现 {len(observed_works)} 个不同作品，尚未提交项目评估。**"
    elif len(ready_cards) == 0:
        mode = "1b"
        conclusion_line = (
            f"`{STATUS_ZERO_REC}`（**已评估 {evaluated_count} 条线索但全部未通过 G1–G5 门禁**；详见第 3 节拦截原因，无可用 `Go` 指令）"
        )
    elif len(ready_cards) == 1 or (top_pick_card_id and any(c["card_id"] == top_pick_card_id for c in ready_cards)):
        mode = "2"
        pick_id = top_pick_card_id if top_pick_card_id else ready_cards[0]["card_id"]
        conclusion_line = (
            f"`HAS_RECOMMENDATION`（已给出 1 个唯一首选 `{pick_id}`；仅对 `CARD_READY_AWAITING_GO` 卡片可回复 `Go {pick_id}` 或 `Kill {pick_id}`）"
        )
    else:
        mode = "3"
        conclusion_line = (
            f"`HAS_RECOMMENDATION`（共 {len(ready_cards)} 项通过 G1–G5 门禁，排序依据尚不足以强推唯一首选；可要求补证，或直接对任一就绪卡回复 `Go <card_id>` / `Kill <card_id>`）"
        )

    lines: List[str] = [
        f"# 微程选型雷达简报 · {date_display}（{trigger_label}）",
        "",
        f"- **运行批次**：`{run_id}` ｜ **引擎**：`{engine}`",
        f"- **本次结论**：{conclusion_line}",
        "- **硬刹车提示**：**未收到老板对就绪卡的 `Go <card_id>` 前，系统不会开始任何编码。**",
        "",
        "## 1. 数据源健康状态（断源条数记 null，绝不当零热度）",
    ]

    if not source_health:
        lines.append("> 本次运行无外部采集源记录（例如纯老板手动提交单条评估）。")
    else:
        lines.extend(
            [
                "| 源ID | 层级 | 状态 | 原始条数 | 命中条数 | 备注 |",
                "| :--- | :---: | :--- | :---: | :---: | :--- |",
            ]
        )
        for s in source_health:
            note = str(s.get("diagnostic_note") or "").replace("|", "\\|")
            lines.append(
                f"| `{s['source_id']}` | {s.get('source_tier', '-')} | `{s['fetch_status']}` | "
                f"`{_fmt_count(s.get('raw_count'))}` | `{_fmt_count(s.get('matched_count'))}` | {note} |"
            )

    if snapshot.get("douyin_discovery"):
        lines.extend(_douyin_section(snapshot["douyin_discovery"]))
    lines.extend(["", "## 2. 本期推荐结果（0–3 项）"])
    if mode == "1a" and observed_works:
        lines.append("> 先复查作品和评论里提到的任务、现有解法与使用成本，再将证据充分的线索提交评估。")
    elif mode == "1a":
        lines.append(
            "> **本次未取得可评估线索（`ZERO_RECOMMENDATION`）**：本期未采集到进入门禁评估的线索（`evaluated_count = 0`），"
            "具体来源状态与超时/报错明细见第 1 节。**不视为“未通过门禁”或“0 热度”**，无需老板投入研发时间。"
        )
    elif mode == "1b":
        lines.append(
            f"> **本周无达标推荐（`ZERO_RECOMMENDATION`）**：本期共评估 {evaluated_count} 条线索，全部未通过 G1–G5 硬门禁，"
            "无需老板投入研发时间。拦截原因见第 3 节。"
        )
    elif mode == "2":
        pick_id = top_pick_card_id if top_pick_card_id else ready_cards[0]["card_id"]
        ordered = sorted(ready_cards, key=lambda c: (0 if c["card_id"] == pick_id else 1, c["card_id"]))
        lines.extend(
            [
                "| 顺位 | 卡片 ID | 主题三元组 | 版本 | 付费证据状态 | 挂牌价(CNY) | 结论 |",
                "| :---: | :--- | :--- | :---: | :--- | :--- | :--- |",
            ]
        )
        for idx, c in enumerate(ordered[:3], start=1):
            topic_txt = " / ".join(c.get("topic") or [])
            prices_txt = ", ".join(str(p) for p in (c.get("prices_cny") or [])) or "无/未核实"
            if c["card_id"] == pick_id:
                verdict = f"**唯一首选**（`{STATE_READY}`，可回 `Go {c['card_id']}`）"
            else:
                verdict = f"备选（`{STATE_READY}`）"
            lines.append(
                f"| **{idx}** | `{c['card_id']}` | {topic_txt} | R{c['card_revision']} | `{c['payment_status']}` | {prices_txt} | {verdict} |"
            )
    else:
        lines.append(
            f"> **多项达标、暂未排出唯一首选**：以下 {len(ready_cards)} 项均通过 G1–G5 硬门禁，排序依据尚不足以强推唯一首选。"
            "老板可要求补证，或直接对任一就绪卡回复 `Go <card_id>`。"
        )
        lines.extend(
            [
                "",
                "| 卡片 ID | 主题三元组 | 版本 | 付费证据状态 | 挂牌价(CNY) | 状态 |",
                "| :--- | :--- | :---: | :--- | :--- | :--- |",
            ]
        )
        for c in ready_cards[:3]:
            topic_txt = " / ".join(c.get("topic") or [])
            prices_txt = ", ".join(str(p) for p in (c.get("prices_cny") or [])) or "无/未核实"
            lines.append(
                f"| `{c['card_id']}` | {topic_txt} | R{c['card_revision']} | `{c['payment_status']}` | {prices_txt} | `{c['state']}` |"
            )

    lines.extend(["", "## 3. 本期拦截与未通过线索（严禁附 Go 指令）"])
    if evaluated_count == 0 and observed_works:
        lines.append("> 本批进入项目评估 0 项。")
    elif evaluated_count == 0:
        lines.append("> 本期未进入门禁评估（0 条被拦截线索），请先排查第 1 节来源状态。")
    elif not rejected_cards:
        lines.append("> 本期无被门禁拦截的线索。")
    else:
        lines.extend(
            [
                "| 卡片 ID | 主题三元组 | 拒绝码（G1–G5） | 付费证据状态 | 挂牌价(CNY) |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for c in rejected_cards:
            topic_txt = " / ".join(c.get("topic") or [])
            codes = ", ".join(f"`{code}`" for code in (c.get("reject_codes") or []))
            prices_txt = ", ".join(str(p) for p in (c.get("prices_cny") or [])) or "无/未核实"
            lines.append(
                f"| `{c['card_id']}` | {topic_txt} | {codes} | `{c['payment_status']}` | {prices_txt} |"
            )

    return "\n".join(lines) + "\n"


def render_card_markdown(card: Dict[str, Any]) -> str:
    """按模板 B 渲染单张决策卡：拒绝态严禁展示 Go 指令。"""
    card_id = card["card_id"]
    state = card["state"]
    topic_txt = " / ".join(card.get("topic") or [])
    prices_txt = ", ".join(f"¥{p}" for p in (card.get("prices_cny") or [])) or "无/未核实"
    triggers = card.get("triggers") or []
    trig_lines = [
        f"  - `{t['event_id']}` | `{t.get('ts', '')}` | `{t['trigger_type']}` | {t.get('input', '')}"
        for t in triggers
    ]
    unverified = card.get("unverified_items") or [
        "站内真实搜索量、竞品销量与真实付费转化率",
        "真实用户同任务实测耗时与弃单率",
        "本人微信后台实时类目、100 UV 流量主与个人虚拟支付准入",
    ]

    lines = [
        f"# 标准候选决策卡 · `{card_id}`（Revision {card['card_revision']}）",
        "",
        f"- **规范幂等键 (`topic_key`)**：`{card['topic_key']}`",
        f"- **主题三元组**：{topic_txt}",
        f"- **当前状态**：`{state}`（评估已授权；研发批准=`{card['authorization']['dev_approved']}`）",
        f"- **挂牌价参考**：{prices_txt}（付费意愿证据状态：`{card['payment_status']}`，挂牌价不等于付费意愿）",
        "- **触发记录**：",
        *trig_lines,
        "",
        "## 审批 / 门禁结论",
    ]

    if state == STATE_READY:
        lines.append(
            f"- **审批指令**：通过 G1–G5 门禁。批准进入立项研发请回复 `Go {card_id}`；放弃请回复 `Kill {card_id}`。"
        )
    elif state == STATE_REJECTED:
        codes = ", ".join(f"`{code}`" for code in (card.get("reject_codes") or []))
        lines.append(
            f"- **拦截结论**：未通过门禁（{codes}），**不提供研发批准指令**（对被拦截卡发送批准指令不会登记研发）；需补充缺证后重新评估。"
        )
    else:
        lines.append(f"- **状态说明**：当前卡片已进入终态 `{state}`。")

    lines.extend(
        [
            "",
            "## 上线 30 天末周边界与止损说明（获批研发后适用）",
            "- 第 1–23 天完成首单者计入完整隔周复用观察池；第 24–30 天（如第 29 天）首次完成任务者标记 `OBSERVATION_WINDOW_INCOMPLETE`（观察期不足），分别诊断触达、付款、复用与维护工时后再决定止损或顺延 7 天观察。",
            "",
            "## 显式未核实清单",
            *[f"- [ ] {item}：**`未核实`**" for item in unverified],
            "",
        ]
    )
    return "\n".join(lines)

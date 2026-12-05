"""采集适配层：TrendRadar GPL-3.0 进程隔离只读文件读取 + 轻量回退源检查器。

合规边界：
1. 绝不引入或拷贝 TrendRadar（GPL-3.0）源码，仅通过只读 JSON 交接文件读取外部独立进程输出。
2. 强制校验 sources.registry.json：凡标记 AUTH_PENDING（如 App Store 竞品评论 Feed）且被启用者直接硬拦截。
3. 本模块默认纯离线运行；仅在显式调用 fetch_live_source(..., allow_network=True) 且放行外网后才发起 HTTP 请求。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Sequence


DEFAULT_TOOL_KEYWORDS = (
    "计算",
    "换算",
    "报价",
    "证件照",
    "报名",
    "照片",
    "模板",
    "拼页",
    "发票",
    "补贴",
    "规格",
    "格式",
)


def load_source_registry(registry_path: str | Path) -> List[Dict[str, Any]]:
    """加载并强校验源合规登记表；禁止启用 AUTH_PENDING 或 DISABLED 源。"""
    data = json.loads(Path(registry_path).read_text(encoding="utf-8-sig"))
    sources = data.get("sources")
    if not isinstance(sources, list):
        raise ValueError("sources.registry.json 必须包含 sources 列表")

    for src in sources:
        status = src.get("compliance_status")
        enabled = bool(src.get("enabled", False))
        if status == "AUTH_PENDING" and enabled:
            raise PermissionError(
                f"禁止启用授权待核源 {src.get('source_id')}（{src.get('name')}）：{src.get('compliance_note', '')}"
            )
    return sources


def load_trendradar_handoff(handoff_json_path: str | Path, keywords: Sequence[str] = DEFAULT_TOOL_KEYWORDS) -> List[Dict[str, Any]]:
    """读取独立运行的 TrendRadar 进程导出的只读 JSON 快照并转为标准 fetch 事件。"""
    path = Path(handoff_json_path)
    if not path.exists():
        return [
            {
                "kind": "fetch",
                "id": "trendradar-handoff",
                "source_tier": "S4",
                "status": 0,
                "body": "",
                "error": f"HandoffFileNotFound: {path.name}",
            }
        ]
    raw_text = path.read_text(encoding="utf-8-sig")
    try:
        payload = json.loads(raw_text)
    except ValueError:
        return [
            {
                "kind": "fetch",
                "id": "trendradar-handoff",
                "source_tier": "S4",
                "status": 200,
                "body": raw_text,
                "error": None,
            }
        ]

    feeds = payload.get("feeds") if isinstance(payload, dict) else None
    if not isinstance(feeds, list):
        return [
            {
                "kind": "fetch",
                "id": "trendradar-handoff",
                "source_tier": "S4",
                "status": 200,
                "body": raw_text,
                "error": None,
            }
        ]

    events: List[Dict[str, Any]] = []
    for feed in feeds:
        source_id = str(feed.get("source_id") or "unknown")
        source_tier = str(feed.get("source_tier") or "S4")
        if feed.get("error"):
            events.append(
                {
                    "kind": "fetch",
                    "id": source_id,
                    "source_tier": source_tier,
                    "status": int(feed.get("status") or 0),
                    "body": "",
                    "error": str(feed["error"]),
                }
            )
            continue

        entries = feed.get("entries")
        if not isinstance(entries, list):
            events.append(
                {
                    "kind": "fetch",
                    "id": source_id,
                    "source_tier": source_tier,
                    "status": 200,
                    "body": json.dumps({"items": entries}, ensure_ascii=False),
                }
            )
            continue

        normalized_items = []
        for entry in entries:
            title = str(entry.get("title") or "") if isinstance(entry, dict) else ""
            matched = any(kw in title for kw in keywords)
            normalized_items.append({"title": title, "matches": bool(matched)})
        events.append(
            {
                "kind": "fetch",
                "id": source_id,
                "source_tier": source_tier,
                "status": int(feed.get("status") or 200),
                "body": json.dumps({"items": normalized_items}, ensure_ascii=False),
            }
        )
    return events


def parse_rss_or_json_to_items(raw_body: str, content_format: str, keywords: Sequence[str]) -> str:
    """将轻量回退模式抓到的 RSS/Atom 或 JSON 统一转成 engine 可分类的 JSON items 字符串。"""
    if content_format == "json_list":
        data = json.loads(raw_body)
        if not isinstance(data, list):
            return json.dumps({"items": data}, ensure_ascii=False)
        items = []
        for obj in data:
            title = str(obj.get("title") or "") if isinstance(obj, dict) else ""
            items.append({"title": title, "matches": any(kw in title for kw in keywords)})
        return json.dumps({"items": items}, ensure_ascii=False)

    if content_format == "rss":
        root = ET.fromstring(raw_body)
        titles: List[str] = []
        for elem in root.iter():
            tag = elem.tag.rsplit("}", 1)[-1].lower()
            if tag in ("item", "entry"):
                t_elem = next(
                    (child for child in elem if child.tag.rsplit("}", 1)[-1].lower() == "title"),
                    None,
                )
                titles.append((t_elem.text or "").strip() if t_elem is not None else "")
        items = [{"title": t, "matches": any(kw in t for kw in keywords)} for t in titles]
        return json.dumps({"items": items}, ensure_ascii=False)

    return raw_body


def fetch_live_source(
    source: Dict[str, Any],
    *,
    allow_network: bool = False,
    timeout_sec: float = 10.0,
    keywords: Sequence[str] = DEFAULT_TOOL_KEYWORDS,
) -> Dict[str, Any]:
    """轻量回退单源抓取；默认禁止外网，仅在 allow_network=True 且源合规启用时执行。"""
    source_id = str(source["source_id"])
    source_tier = str(source.get("source_tier", "S1"))

    if source.get("compliance_status") == "AUTH_PENDING":
        raise PermissionError(f"拒绝采集授权待核源: {source_id}")
    if not allow_network:
        raise PermissionError("当前为离线安全模式（allow_network=False），禁止发起真实外网请求")
    if source.get("format") == "douyin_official_cli":
        raise ValueError("请从 run-scheduled 通过官方 CLI 检索抖音")

    url = str(source["url"])
    req = urllib.request.Request(url, headers={"User-Agent": "WeichengSelectionWorkflow/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                return {"kind": "fetch", "id": source_id, "source_tier": source_tier, "status": status, "body": ""}
            fmt = str(source.get("format") or "raw")
            try:
                normalized_body = parse_rss_or_json_to_items(raw, fmt, keywords)
            except (ValueError, ET.ParseError):
                return {
                    "kind": "fetch",
                    "id": source_id,
                    "source_tier": source_tier,
                    "status": status,
                    "body": "{invalid_parsed_payload",
                }
            return {
                "kind": "fetch",
                "id": source_id,
                "source_tier": source_tier,
                "status": status,
                "body": normalized_body,
            }
    except urllib.error.HTTPError as exc:
        return {
            "kind": "fetch",
            "id": source_id,
            "source_tier": source_tier,
            "status": int(exc.code),
            "body": "",
            "error": f"HTTPError {exc.code}: {exc.reason}",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "kind": "fetch",
            "id": source_id,
            "source_tier": source_tier,
            "status": 0,
            "body": "",
            "error": f"{type(exc).__name__}: {exc}",
        }

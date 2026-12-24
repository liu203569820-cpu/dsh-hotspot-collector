"""小红书（Xiaohongshu App-V2）跨平台采集适配器（经 TikHub 白名单接口，共用每日 ¥0.50 预算上限）。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from douyin_tikhub import tikhub_call_json
from hotspot_problem_store import public_excerpt


NOTE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
COMMENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:+=-]{1,128}$")


def _clean_id(value: Any, pattern: re.Pattern[str]) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text if pattern.fullmatch(text) else None


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _unwrap_data(payload: dict[str, Any]) -> Any:
    cur: Any = payload
    for _ in range(3):
        if isinstance(cur, dict) and "data" in cur and isinstance(cur["data"], (dict, list)):
            cur = cur["data"]
        else:
            break
    return cur


def _extract_note_card(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    note = raw.get("note") if isinstance(raw.get("note"), dict) else (
        raw.get("note_card") if isinstance(raw.get("note_card"), dict) else raw
    )
    note_id = (
        _clean_id(note.get("id"), NOTE_ID_RE)
        or _clean_id(note.get("note_id"), NOTE_ID_RE)
        or _clean_id(raw.get("id"), NOTE_ID_RE)
        or _clean_id(raw.get("note_id"), NOTE_ID_RE)
    )
    if not note_id:
        return None
    raw_title = note.get("display_title") or note.get("title") or note.get("desc") or raw.get("title") or ""
    raw_desc = note.get("desc") or note.get("content") or raw_title
    title = public_excerpt(raw_title)[:120] or "小红书笔记"
    summary = public_excerpt(raw_desc)[:300]
    interact = note.get("interact_info") if isinstance(note.get("interact_info"), dict) else {}
    comments_count = _int_or_none(
        note.get("comments_count")
        or interact.get("comment_count")
        or note.get("comment_count")
        or raw.get("comment_count")
    )
    user = note.get("user") if isinstance(note.get("user"), dict) else {}
    author = _clean_id(user.get("userid") or user.get("user_id") or user.get("id"), COMMENT_ID_RE)
    note_type = str(note.get("type") or raw.get("type") or "").lower()
    kind = "视频笔记" if "video" in note_type else "图文笔记"
    item: dict[str, Any] = {
        "id": note_id,
        "title": title,
        "summary": summary,
        "url": f"https://www.xiaohongshu.com/explore/{note_id}",
        "kind": kind,
        "can_read": True,
    }
    if comments_count is not None:
        item["comments_count"] = comments_count
    if author:
        item["author_key"] = author
    return item


def _find_note_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = _unwrap_data(payload)
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if not isinstance(data, dict):
        return []
    for key in ("items", "notes", "list", "feeds", "data"):
        val = data.get(key)
        if isinstance(val, list):
            return [r for r in val if isinstance(r, dict)]
    return []


def search(query: str, *, budget_db: str | Path | None = None, requester=None) -> list[dict[str, Any]]:
    text = str(query or "").strip()
    if len(text) > 80:
        raise RuntimeError("小红书搜索词最长 80 个字符。")
    if any(ord(ch) < 32 for ch in text):
        raise RuntimeError("小红书搜索词应为单行普通文本。")
    if not text:
        doc = tikhub_call_json("xhs_hot_feed", params={"cursor": ""}, budget_db=budget_db, requester=requester)
    else:
        doc = tikhub_call_json(
            "xhs_search_notes",
            params={"keyword": text, "page": 1, "sort_type": "general"},
            budget_db=budget_db,
            requester=requester,
        )
    seen: dict[str, dict[str, Any]] = {}
    for row in _find_note_rows(doc):
        item = _extract_note_card(row)
        if item and item["id"] not in seen:
            seen[item["id"]] = item
        if len(seen) >= 12:
            break
    return list(seen.values())


def _extract_comments(payload: dict[str, Any], limit: int = 25) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    data = _unwrap_data(payload)
    rows: list[Any] = []
    if isinstance(data, dict):
        for key in ("comments", "items", "list"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    elif isinstance(data, list):
        rows = data
    comments: list[dict[str, Any]] = []
    seen: set[str] = set()
    best_sub_candidate: dict[str, Any] | None = None

    for raw in rows:
        if not isinstance(raw, dict):
            continue
        cid = _clean_id(raw.get("id") or raw.get("comment_id"), COMMENT_ID_RE)
        body = public_excerpt(raw.get("content") or raw.get("text") or "")
        if not cid or not body or cid in seen:
            continue
        seen.add(cid)
        comments.append({"id": cid, "text": body})
        sub_list = raw.get("sub_comments") if isinstance(raw.get("sub_comments"), list) else []
        for sub in sub_list:
            if not isinstance(sub, dict):
                continue
            sid = _clean_id(sub.get("id") or sub.get("comment_id"), COMMENT_ID_RE)
            sbody = public_excerpt(sub.get("content") or sub.get("text") or "")
            if sid and sbody and sid not in seen:
                seen.add(sid)
                comments.append({"id": sid, "text": sbody, "parent_id": cid})
            if len(comments) >= limit:
                return comments, best_sub_candidate
        sub_total = _int_or_none(raw.get("sub_comment_count")) or 0
        if sub_total > len(sub_list) and (
            best_sub_candidate is None or sub_total > best_sub_candidate["sub_total"]
        ):
            best_sub_candidate = {"comment_id": cid, "sub_total": sub_total}
        if len(comments) >= limit:
            break
    return comments, best_sub_candidate


def read(post_id: str, *, budget_db: str | Path | None = None, requester=None) -> dict[str, Any]:
    nid = _clean_id(post_id, NOTE_ID_RE)
    if not nid:
        raise RuntimeError("无效的小红书笔记 ID。")
    doc = tikhub_call_json(
        "xhs_comments",
        params={"note_id": nid, "cursor": "", "index": 0, "pageArea": "UNFOLDED", "sort_strategy": "latest_v2"},
        budget_db=budget_db,
        requester=requester,
    )
    comments, sub_candidate = _extract_comments(doc, limit=25)
    # 仅在评论页未内嵌完子评且最热楼层仍有二级回复时，再补 1 次子评（共 2 次调用 ≈ ¥0.015）
    if sub_candidate and len(comments) < 25:
        try:
            sub_doc = tikhub_call_json(
                "xhs_sub_comments",
                params={"note_id": nid, "comment_id": sub_candidate["comment_id"], "cursor": "", "index": 0},
                budget_db=budget_db,
                requester=requester,
            )
            sub_rows, _ = _extract_comments(sub_doc, limit=10)
            existing = {c["id"] for c in comments}
            for item in sub_rows:
                if item["id"] not in existing and len(comments) < 25:
                    existing.add(item["id"])
                    comments.append({"id": item["id"], "text": item["text"], "parent_id": sub_candidate["comment_id"]})
        except RuntimeError:
            pass

    post: dict[str, Any] = {
        "id": nid,
        "title": f"小红书笔记 {nid}",
        "url": f"https://www.xiaohongshu.com/explore/{nid}",
    }
    status = "ok" if comments else "empty"
    return {
        "post": post,
        "comments": comments,
        "status": status,
        "note": "通过 TikHub 小红书 App-V2 采样评论（共用每日 ¥0.50 TikHub 预算）。",
    }

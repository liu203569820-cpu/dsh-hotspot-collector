"""Reddit（Reddit-App）跨平台采集适配器（经 TikHub 白名单接口，共用每日 ¥0.50 预算上限）。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from douyin_tikhub import tikhub_call_json
from hotspot_problem_store import public_excerpt


POST_ID_RE = re.compile(r"^[a-z0-9]{4,16}$")
COMMENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:+=-]{1,128}$")


def _clean_post_id(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().lower()
    if text.startswith("t3_"):
        text = text[3:]
    return text if POST_ID_RE.fullmatch(text) else None


def _clean_comment_id(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if text.lower().startswith("t1_"):
        text = text[3:]
    return text if COMMENT_ID_RE.fullmatch(text) else None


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


def _extract_post(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    node = raw.get("node") if isinstance(raw.get("node"), dict) else (
        raw.get("post") if isinstance(raw.get("post"), dict) else (
            raw.get("data") if isinstance(raw.get("data"), dict) and ("title" in raw["data"] or "id" in raw["data"]) else raw
        )
    )
    pid = _clean_post_id(node.get("id") or node.get("post_id") or node.get("name") or raw.get("id"))
    if not pid:
        return None
    raw_title = node.get("postTitle") or node.get("title") or ""
    raw_body = node.get("selftext") or node.get("body") or node.get("content") or node.get("text") or ""
    if isinstance(raw_body, dict):
        raw_body = raw_body.get("markdown") or raw_body.get("text") or ""
    title = public_excerpt(raw_title)[:140] or f"Reddit 帖子 {pid}"
    summary = public_excerpt(raw_body)[:300] or title
    sub = node.get("subreddit")
    if isinstance(sub, dict):
        sub = sub.get("name") or sub.get("displayNamePrefixed") or ""
    sub_label = public_excerpt(str(sub or ""))[:40]
    comments_count = _int_or_none(
        node.get("commentCount")
        or node.get("num_comments")
        or node.get("comments_count")
    )
    author = node.get("author") or node.get("authorInfo")
    if isinstance(author, dict):
        author = author.get("id") or author.get("name")
    author_key = _clean_comment_id(author)
    item: dict[str, Any] = {
        "id": pid,
        "title": title,
        "summary": summary,
        "url": f"https://www.reddit.com/comments/{pid}",
        "kind": f"Reddit · {sub_label}" if sub_label else "Reddit 帖子",
        "can_read": True,
    }
    if comments_count is not None:
        item["comments_count"] = comments_count
    if author_key:
        item["author_key"] = author_key
    return item


def _walk_lists(obj: Any, keys: tuple[str, ...], depth: int = 0) -> list[dict[str, Any]]:
    if depth > 4:
        return []
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if not isinstance(obj, dict):
        return []
    for k in keys:
        val = obj.get(k)
        if isinstance(val, list) and val:
            return [r for r in val if isinstance(r, dict)]
    for v in obj.values():
        if isinstance(v, dict):
            found = _walk_lists(v, keys, depth + 1)
            if found:
                return found
    return []


def search(query: str, *, budget_db: str | Path | None = None, requester=None) -> list[dict[str, Any]]:
    text = str(query or "").strip()
    if len(text) > 80:
        raise RuntimeError("Reddit 搜索词最长 80 个字符。")
    if any(ord(ch) < 32 for ch in text):
        raise RuntimeError("Reddit 搜索词应为单行普通文本。")
    if not text:
        doc = tikhub_call_json(
            "reddit_popular",
            params={"language": "en-US", "sort": "HOT", "time": "DAY", "need_format": "true"},
            budget_db=budget_db,
            requester=requester,
        )
    else:
        doc = tikhub_call_json(
            "reddit_search",
            params={
                "language": "en-US",
                "query": text,
                "search_type": "post",
                "sort": "RELEVANCE",
                "time_range": "month",
                "need_format": "true",
            },
            budget_db=budget_db,
            requester=requester,
        )
    data = _unwrap_data(doc)
    rows = _walk_lists(data, ("children", "posts", "edges", "items", "list"))
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = _extract_post(row)
        if item and item["id"] not in seen:
            seen[item["id"]] = item
        if len(seen) >= 12:
            break
    return list(seen.values())


def _extract_comment_nodes(obj: Any, out: list[dict[str, Any]], seen: set[str], limit: int,
                           parent_id: str | None = None, depth: int = 0) -> None:
    if len(out) >= limit or depth > 6:
        return
    if isinstance(obj, list):
        for item in obj:
            _extract_comment_nodes(item, out, seen, limit, parent_id=parent_id, depth=depth + 1)
            if len(out) >= limit:
                return
        return
    if not isinstance(obj, dict):
        return

    node = obj.get("node") if isinstance(obj.get("node"), dict) else (
        obj.get("comment") if isinstance(obj.get("comment"), dict) else obj
    )
    cid = _clean_comment_id(node.get("id") or node.get("comment_id") or node.get("name"))
    raw_body = node.get("body") or node.get("text") or node.get("content") or ""
    if isinstance(raw_body, dict):
        raw_body = raw_body.get("markdown") or raw_body.get("text") or ""
    body = public_excerpt(raw_body)
    effective_parent = parent_id
    if cid and body and cid not in seen:
        seen.add(cid)
        entry: dict[str, Any] = {"id": cid, "text": body}
        explicit_parent = _clean_comment_id(node.get("parentId") or node.get("parent_id"))
        chosen_parent = explicit_parent if (explicit_parent and explicit_parent in seen) else (
            parent_id if (parent_id and parent_id in seen) else None
        )
        if chosen_parent and chosen_parent != cid:
            entry["parent_id"] = chosen_parent
        out.append(entry)
        effective_parent = cid
        if len(out) >= limit:
            return

    for child_key in ("trees", "children", "replies", "comments", "commentForest", "postInfoById", "edges"):
        if child_key in obj and obj[child_key] is not node:
            _extract_comment_nodes(obj[child_key], out, seen, limit, parent_id=effective_parent, depth=depth + 1)
        elif child_key in node and node[child_key] is not node:
            _extract_comment_nodes(node[child_key], out, seen, limit, parent_id=effective_parent, depth=depth + 1)


def read(post_id: str, *, budget_db: str | Path | None = None, requester=None) -> dict[str, Any]:
    pid = _clean_post_id(post_id)
    if not pid:
        raise RuntimeError("无效的 Reddit 帖子 ID。")
    full_id = f"t3_{pid}"
    detail_doc = tikhub_call_json(
        "reddit_post_detail",
        params={"language": "en-US", "post_id": full_id, "need_format": "true"},
        budget_db=budget_db,
        requester=requester,
    )
    detail_data = _unwrap_data(detail_doc)
    post_obj = detail_data.get("postInfoById") if isinstance(detail_data, dict) and isinstance(detail_data.get("postInfoById"), dict) else detail_data
    post = _extract_post(post_obj) if isinstance(post_obj, dict) else None
    if not post:
        post = {"id": pid, "title": f"Reddit 帖子 {pid}", "url": f"https://www.reddit.com/comments/{pid}"}

    comments_doc = tikhub_call_json(
        "reddit_comments",
        params={"language": "en-US", "post_id": full_id, "sort_type": "CONFIDENCE", "need_format": "true"},
        budget_db=budget_db,
        requester=requester,
    )
    comments: list[dict[str, Any]] = []
    _extract_comment_nodes(_unwrap_data(comments_doc), comments, set(), limit=25)

    status = "ok" if comments else "empty"
    return {
        "post": post,
        "comments": comments,
        "status": status,
        "note": "通过 TikHub Reddit App 白名单采样帖子与评论（共用每日 ¥0.50 TikHub 预算）。",
    }

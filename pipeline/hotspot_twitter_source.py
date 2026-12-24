"""Twitter / X（Twitter-Web）跨平台采集适配器（经 TikHub 白名单接口，共用每日 ¥0.50 预算上限）。"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from douyin_tikhub import tikhub_call_json
from hotspot_problem_store import public_excerpt


TWEET_ID_RE = re.compile(r"^[1-9][0-9]{0,24}$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:+=-]{1,128}$")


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


def _extract_tweet(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    tid = _clean_id(raw.get("tweet_id") or raw.get("rest_id") or raw.get("id_str") or raw.get("id"), TWEET_ID_RE)
    if not tid:
        return None
    body = public_excerpt(raw.get("text") or raw.get("full_text") or raw.get("display_text") or "")
    if not body:
        return None
    user = raw.get("user_info") if isinstance(raw.get("user_info"), dict) else (
        raw.get("author") if isinstance(raw.get("author"), dict) else (
            raw.get("user") if isinstance(raw.get("user"), dict) else {}
        )
    )
    author = _clean_id(user.get("rest_id") or user.get("id_str") or user.get("id"), SAFE_ID_RE)
    replies = _int_or_none(raw.get("replies") or raw.get("reply_count"))
    item: dict[str, Any] = {
        "id": tid,
        "title": body[:120],
        "summary": body[:300],
        "url": f"https://x.com/i/status/{tid}",
        "kind": "推文",
        "can_read": True,
    }
    if replies is not None:
        item["comments_count"] = replies
    if author:
        item["author_key"] = author
    return item


def _extract_trends(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = _unwrap_data(payload)
    rows: list[Any] = []
    if isinstance(data, dict):
        for key in ("trends", "timeline", "items", "list"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    elif isinstance(data, list):
        rows = data
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in rows:
        name = raw.get("name") or raw.get("query") or raw.get("title") if isinstance(raw, dict) else (raw if isinstance(raw, str) else "")
        topic = public_excerpt(name)[:80]
        if not topic or topic in seen:
            continue
        seen.add(topic)
        digest = hashlib.sha256(topic.encode("utf-8")).hexdigest()[:12]
        out.append({
            "id": f"trend:{digest}",
            "title": topic,
            "url": "",
            "kind": "X 热门趋势",
            "can_read": False,
            "refine_query": topic,
        })
        if len(out) >= 12:
            break
    return out


def search(query: str, *, budget_db: str | Path | None = None, requester=None) -> list[dict[str, Any]]:
    text = str(query or "").strip()
    if len(text) > 80:
        raise RuntimeError("X / Twitter 搜索词最长 80 个字符。")
    if any(ord(ch) < 32 for ch in text):
        raise RuntimeError("X / Twitter 搜索词应为单行普通文本。")
    if not text:
        doc = tikhub_call_json("x_trending", params={"country": "UnitedStates"}, budget_db=budget_db, requester=requester)
        return _extract_trends(doc)
    doc = tikhub_call_json(
        "x_search",
        params={"keyword": text, "search_type": "Top"},
        budget_db=budget_db,
        requester=requester,
    )
    data = _unwrap_data(doc)
    rows: list[Any] = []
    if isinstance(data, dict):
        for key in ("timeline", "tweets", "items", "list"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    elif isinstance(data, list):
        rows = data
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = _extract_tweet(row)
        if item and item["id"] not in seen:
            seen[item["id"]] = item
        if len(seen) >= 12:
            break
    return list(seen.values())


def read(post_id: str, *, budget_db: str | Path | None = None, requester=None) -> dict[str, Any]:
    tid = _clean_id(post_id, TWEET_ID_RE)
    if not tid:
        raise RuntimeError("无效的 X / Twitter 推文 ID。")
    detail_doc = tikhub_call_json("x_tweet_detail", params={"tweet_id": tid}, budget_db=budget_db, requester=requester)
    detail_data = _unwrap_data(detail_doc)
    tweet = _extract_tweet(detail_data) if isinstance(detail_data, dict) else None
    post: dict[str, Any] = tweet or {
        "id": tid,
        "title": f"X 推文 {tid}",
        "url": f"https://x.com/i/status/{tid}",
    }

    comments_doc = tikhub_call_json("x_comments", params={"tweet_id": tid}, budget_db=budget_db, requester=requester)
    cdata = _unwrap_data(comments_doc)
    rows: list[Any] = []
    if isinstance(cdata, dict):
        for key in ("thread", "timeline", "comments", "replies", "items"):
            if isinstance(cdata.get(key), list):
                rows = cdata[key]
                break
    elif isinstance(cdata, list):
        rows = cdata

    comments: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        cid = _clean_id(raw.get("tweet_id") or raw.get("rest_id") or raw.get("id_str") or raw.get("id"), TWEET_ID_RE)
        body = public_excerpt(raw.get("text") or raw.get("full_text") or "")
        if not cid or cid == tid or not body or cid in seen:
            continue
        seen.add(cid)
        entry: dict[str, Any] = {"id": cid, "text": body}
        reply_to = _clean_id(raw.get("in_reply_to_status_id_str") or raw.get("reply_to_tweet_id"), TWEET_ID_RE)
        if reply_to and reply_to != tid and reply_to in seen:
            entry["parent_id"] = reply_to
        comments.append(entry)
        if len(comments) >= 20:
            break

    status = "ok" if comments else "empty"
    return {
        "post": post,
        "comments": comments,
        "status": status,
        "note": "通过 TikHub Twitter-Web 采样推文与评论（共用每日 ¥0.50 TikHub 预算）。",
    }

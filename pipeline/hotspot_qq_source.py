"""Read public Tencent Channel search results and one bounded page of discussion."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from douyin_cli import _excerpt


_ID = re.compile(r"[a-zA-Z0-9_:-]{1,256}")
_SHARE = re.compile(r"https://pd\.qq\.com/s/[a-zA-Z0-9_-]+/?")
_CALLS = {
    "search": ("manage", "search-guild-content"),
    "detail": ("feed", "get-feed-detail"),
    "comments": ("feed", "get-feed-comments"),
}


def _executable():
    configured = os.environ.get("TENCENT_CHANNEL_CLI")
    if configured:
        candidate = Path(configured)
        if candidate.is_absolute() and candidate.is_file():
            return str(candidate)
        raise RuntimeError("未找到 TENCENT_CHANNEL_CLI 指定的腾讯频道 CLI。")
    executable = shutil.which("tencent-channel-cli.exe" if os.name == "nt" else "tencent-channel-cli")
    if executable:
        return executable
    raise RuntimeError("未找到腾讯官方频道 CLI，可用 TENCENT_CHANNEL_CLI 指向已安装的可执行文件。")


def _call(operation, params):
    try:
        proc = subprocess.run(
            [_executable(), *_CALLS[operation], "--json"], input=json.dumps(params, ensure_ascii=False).encode(),
            capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("腾讯频道只读请求超时。") from None
    except OSError:
        raise RuntimeError("无法启动腾讯频道 CLI。") from None
    try:
        wire = json.loads(proc.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise RuntimeError("腾讯频道 CLI 未返回可识别的 JSON。") from None
    if not isinstance(wire, dict):
        raise RuntimeError("腾讯频道返回格式无法识别。")
    if proc.returncode or wire.get("success") is False or wire.get("error"):
        # Inspect only the error envelope; never display account details, raw stderr or credentials.
        error = json.dumps(wire.get("error") or wire.get("message") or {}, ensure_ascii=False).lower()
        if re.search(r"\b(429|153)\b|限流|频繁|rate.limit", error):
            raise RuntimeError("腾讯频道请求受到限流，请稍后再试。")
        if re.search(r"登录|未授权|auth|token|login", error):
            raise RuntimeError("腾讯频道授权未就绪或已过期。")
        if re.search(r"权限|permission|forbidden|20047|130000", error):
            raise RuntimeError("当前授权无法读取这个腾讯频道帖子。")
        raise RuntimeError("腾讯频道只读请求失败。")
    if not isinstance(wire.get("data"), dict):
        raise RuntimeError("腾讯频道返回格式无法识别。")
    return wire["data"]


def _identifier(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else ""


def _post(row):
    if not isinstance(row, dict) or not _identifier(row.get("feed_id")):
        raise RuntimeError("腾讯频道帖子缺少可核对的原始编号。")
    content = _excerpt(row.get("content") or row.get("content_snippet"))
    title = _excerpt(row.get("title")) or content[:80] or "腾讯频道帖子"
    url = row.get("share_url")
    post = {"id": row["feed_id"], "title": title, "url": url if isinstance(url, str) and _SHARE.fullmatch(url) else ""}
    if content:
        post["summary"] = content
    author = str(row.get("author_id") or "")
    if re.fullmatch(r"[1-9][0-9]{0,19}", author):
        post["author_key"] = hashlib.sha256(("qq-channel-author:" + author).encode()).hexdigest()[:32]
    count = row.get("comment_count")
    if type(count) is int and count >= 0:
        post["comments_count"] = count
    return post


def search(query):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 160 or any(ord(c) < 32 for c in query):
        raise ValueError("请输入 1 到 160 个字符的单行搜索词。")
    data = _call("search", {"scope": "feed", "keyword": query.strip()})
    rows = data.get("feeds")
    if rows is None and data.get("has_more") is False:
        return []
    if not isinstance(rows, list):
        raise RuntimeError("腾讯频道搜索结果格式无法识别。")
    # Global search often returns just feed_id and title. Resolve the real short URL on selection.
    unique = {}
    for row in rows[:20]:
        post = _post(row)
        unique.setdefault(post["id"], post)
    return list(unique.values())


def _quoted(comment):
    body = comment.get("content")
    if isinstance(body, dict):
        body = body.get("text")
    quote = _excerpt(comment.get("content_text") or body or comment.get("text"))
    return quote if quote != "[动画表情]" else ""


def read(post_id):
    if not _identifier(post_id):
        raise ValueError("无效的腾讯频道帖子编号。")
    args = {"feed_id": post_id}
    detail = _call("detail", args).get("feed")
    post = _post(detail)
    if post["id"] != post_id or not post["url"]:
        raise RuntimeError("腾讯频道未返回匹配原帖的官方分享链接。")
    for field in ("guild_id", "channel_id"):
        value = str(detail.get(field) or "")
        if re.fullmatch(r"[1-9][0-9]{0,19}", value):
            args[field] = value
    data = _call("comments", {**args, "count": 10, "rank_type": 2, "reply_list_num": 3})
    rows = data.get("comments")
    # CLI 1.0.10 can omit the repeated comments field on a genuinely empty last page.
    if rows is None and data.get("has_more") is False and post.get("comments_count") == 0:
        rows = []
    if not isinstance(rows, list):
        return {"post": post, "comments": [], "status": "unavailable"}
    comments = {}
    for row in rows[:10]:
        if not isinstance(row, dict):
            continue
        cid = _identifier(row.get("comment_id"))
        if not cid:
            continue
        quote = _quoted(row)
        if quote:
            comments.setdefault(cid, {"id": cid, "text": quote})
        for reply in (row.get("replies_preview") or [])[:3]:
            if not isinstance(reply, dict):
                continue
            rid, text = _identifier(reply.get("reply_id")), _quoted(reply)
            if rid and text:
                comments.setdefault(rid, {"id": rid, "text": text, "parent_id": cid})
    status = "ok" if comments else "unavailable" if rows or data.get("has_more") or post.get("comments_count") else "empty"
    return {"post": post, "comments": list(comments.values()), "status": status}

"""Weibo public posts/comments via the official CLI and its existing OAuth session."""
import html
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlencode


CLI_ENTRY = Path(__file__).parent / "data/source-tools/weibo/node_modules/@weibo-ai/weibo-cli/dist/index.js"
SERVICE_HELP = "微博需要有效的免费体验服务。请在微博开放平台核对认证、体验状态和接口次数。"


def _run_cli(*args):
    node = shutil.which("node")
    if CLI_ENTRY.is_file() and node:
        command = [node, str(CLI_ENTRY)]
    elif os.name == "nt":
        shim = shutil.which("weibo-cli.cmd")
        entry = Path(shim).parent / "node_modules/@weibo-ai/weibo-cli/dist/index.js" if shim else None
        if not node or not entry or not entry.is_file():
            raise RuntimeError("本机缺少微博官方 CLI，请安装 @weibo-ai/weibo-cli 后再刷新。")
        command = [node, str(entry)]
    elif executable := shutil.which("weibo-cli"):
        command = [executable]
    else:
        raise RuntimeError("本机缺少微博官方 CLI，请安装 @weibo-ai/weibo-cli 后再刷新。")
    try:
        result = subprocess.run([*command, *args, "--output", "json"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=15, env={**os.environ, "NODE_ENV": "production"},
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("微博官方 CLI 启动失败或请求超时，请稍后重试。") from None
    if result.returncode:
        if args[:2] == ("auth", "whoami"):
            raise RuntimeError("微博账号状态未能确认，请检查网络或在本机运行 weibo-cli auth login。")
        raise RuntimeError("微博未返回所请求的数据，请检查当前体验服务的接口权限和剩余次数。")
    if len(result.stdout) > 3_000_000:
        raise RuntimeError("微博响应超过采集大小限制。")
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise RuntimeError("微博官方 CLI 返回了无法读取的数据。") from None


def _trial():
    account = _run_cli("auth", "whoami")
    status = account.get("service_status") if isinstance(account, dict) else None
    if not isinstance(status, dict):
        raise RuntimeError(SERVICE_HELP)
    if status.get("kind") == "formal_active":
        raise RuntimeError("当前微博账号使用按积分计费的正式服务，本次采集只使用免费体验。")
    if status.get("kind") != "trial_active":
        raise RuntimeError(SERVICE_HELP)


def _rows(payload, key):
    # The CLI may wrap upstream data in result when the platform reports billing/outcome metadata.
    for _ in range(4):
        if isinstance(payload, list):
            if not all(isinstance(row, dict) for row in payload):
                break
            return payload
        if not isinstance(payload, dict) or payload.get("error") or payload.get("error_code"):
            break
        for name in (key, "result", "data"):
            if name in payload:
                payload = payload[name]
                break
        else:
            break
    raise RuntimeError("微博返回的内容结构或权限状态不支持本次采集。")


def _number(value):
    text = str(value)
    return text if re.fullmatch(r"[1-9][0-9]{0,23}", text) else None


def _id(row):
    return _number(row.get("idstr")) or _number(row.get("id")) or _number(row.get("mid"))


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", value)).split())[:limit]


def _post(row):
    post_id = _id(row)
    if not post_id:
        raise RuntimeError("微博返回的博文缺少可核对的原帖 ID。")
    summary = _text(row.get("text_raw") or row.get("text"), 500)
    post = {"id": post_id, "title": summary[:100] or "微博原帖", "summary": summary,
            "url": f"https://m.weibo.cn/detail/{post_id}"}
    user = row.get("user")
    if isinstance(user, dict) and (author := _id(user)):
        post["author_key"] = author
    count = row.get("comments_count")
    if type(count) is int and count >= 0:
        post["comments_count"] = count
    return post


def search(query):
    query = str(query or "").strip()
    if len(query) > 120:
        raise RuntimeError("微博搜索词最长 120 个字符。")
    if query.startswith("--") or any(ord(ch) < 32 for ch in query):
        raise RuntimeError("微博搜索词应为单行普通文本。")
    _trial()
    if not query:
        return _hot_words()
    payload = _run_cli("search", "statuses/limited", "--q", query, "--type", "1", "--count", "10")
    posts = {}
    for row in _rows(payload, "statuses")[:10]:
        post = _post(row)
        posts.setdefault(post["id"], post)
    return list(posts.values())


def _hot_words():
    catalog = _run_cli("commands", "list", "--group", "search", "--available")
    commands = catalog.get("commands") if isinstance(catalog, dict) else None
    if not isinstance(commands, list):
        raise RuntimeError("微博官方 CLI 未返回可用命令清单。")
    if not any(isinstance(row, dict) and row.get("action") == "hot_word/biz" for row in commands):
        raise RuntimeError("当前微博账号的免费体验未开放热搜榜，可输入关键词搜索可访问的博文。")
    rows = _rows(_run_cli("search", "hot_word/biz"), "data")
    topics = {}
    for rank, row in enumerate(rows[:10], 1):
        word = _text(row.get("word"), 120)
        if not word:
            continue
        topic_id = "hot:" + hashlib.sha256(word.encode()).hexdigest()[:24]
        topics.setdefault(topic_id, {"id": topic_id, "title": word, "rank": rank, "summary": f"微博热搜第 {rank} 位",
                                     "url": "https://s.weibo.com/weibo?" + urlencode({"q": word}),
                                     "kind": "topic", "refine_query": word, "can_read": False})
    if rows and not topics:
        raise RuntimeError("微博热搜响应未包含可用的热词。")
    return list(topics.values())


def read(post_id):
    post_id = _number(post_id)
    if not post_id:
        raise RuntimeError("微博原帖 ID 无效。")
    _trial()
    payload = _run_cli("comments", "show/all", "--id", post_id, "--count", "20")
    rows = _rows(payload, "comments")[:20]
    post = _post({"idstr": post_id})
    comments = {}
    for row in rows:
        status = row.get("status")
        if isinstance(status, dict) and _id(status):
            if _id(status) != post_id:
                raise RuntimeError("微博评论的原帖 ID 不一致，已停止导入。")
            post = _post(status)
        comment_id, text = _id(row), _text(row.get("text_raw") or row.get("text"), 1000)
        if comment_id and text:
            parent = row.get("reply_comment")
            parent_id = _id(parent) if isinstance(parent, dict) else None
            comments[comment_id] = {"id": comment_id, "text": text, "parent_id": parent_id}
    state = "ok" if comments else ("unavailable" if rows else "empty")
    return {"post": post, "comments": list(comments.values()), "status": state}

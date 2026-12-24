"""B站（Bilibili）免费公开只读采集适配器（直连国内公开接口，不消耗 TikHub 额度）。"""
from __future__ import annotations

import html
import json
import re
from http.cookiejar import CookieJar
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from hotspot_problem_store import public_excerpt


BVID_RE = re.compile(r"^BV[A-Za-z0-9]{10}$")
NUMERIC_RE = re.compile(r"^[1-9][0-9]{0,24}$")
MAX_BYTES = 3_000_000
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

_COOKIE_JAR = CookieJar()
_OPENER = build_opener(ProxyHandler({}), HTTPCookieProcessor(_COOKIE_JAR))
_SESSION_PRIMED = False


def _strip_tags(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _prime_session() -> None:
    global _SESSION_PRIMED
    if _SESSION_PRIMED:
        return
    try:
        req = Request("https://www.bilibili.com/", headers={"User-Agent": HEADERS["User-Agent"]})
        with _OPENER.open(req, timeout=8) as resp:
            resp.read(4096)
        _SESSION_PRIMED = True
    except (HTTPError, URLError, OSError):
        pass


def _fetch_json(url: str, *, need_session: bool = False) -> dict[str, Any]:
    if need_session:
        _prime_session()
    req = Request(url, headers=HEADERS)
    try:
        with _OPENER.open(req, timeout=12) as resp:
            raw = resp.read(MAX_BYTES + 1)
    except HTTPError as exc:
        if exc.code in (412, 429):
            raise RuntimeError("B站公开搜索接口本次触发频控（HTTP %d），请稍后重试或留空关键词查看综合热门榜。" % exc.code) from None
        raise RuntimeError(f"B站公开接口暂不可用（HTTP {exc.code}）。") from None
    except (URLError, TimeoutError, OSError):
        raise RuntimeError("B站公开接口网络连接失败或超时，请稍后重试。") from None
    if len(raw) > MAX_BYTES:
        raise RuntimeError("B站响应超过采集大小限制。")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise RuntimeError("B站返回了无法解析的数据。") from None
    if not isinstance(doc, dict):
        raise RuntimeError("B站返回数据结构异常。")
    code = doc.get("code")
    if code not in (0, None):
        if code in (-412, -509, -799):
            raise RuntimeError(f"B站公开接口限流（错误码 {code}），请稍后重试。")
        raise RuntimeError(f"B站公开接口返回异常状态（错误码 {code}）。")
    return doc


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _video_item(row: dict[str, Any], *, kind: str) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    bvid = str(row.get("bvid") or "").strip()
    if not BVID_RE.fullmatch(bvid):
        return None
    title = public_excerpt(_strip_tags(row.get("title")))[:120] or f"B站视频 {bvid}"
    desc = public_excerpt(_strip_tags(row.get("desc") or row.get("description") or ""))[:300]
    stat = row.get("stat") if isinstance(row.get("stat"), dict) else {}
    reply_count = _int_or_none(stat.get("reply") if stat else row.get("review"))
    owner = row.get("owner") if isinstance(row.get("owner"), dict) else {}
    mid = str(owner.get("mid") or row.get("mid") or "").strip()
    item: dict[str, Any] = {
        "id": bvid,
        "title": title,
        "summary": desc or title,
        "url": f"https://www.bilibili.com/video/{bvid}",
        "kind": kind,
        "can_read": True,
    }
    if reply_count is not None:
        item["comments_count"] = reply_count
    if NUMERIC_RE.fullmatch(mid):
        item["author_key"] = mid
    return item


def search(query: str, *, fetch_json=None) -> list[dict[str, Any]]:
    text = str(query or "").strip()
    if len(text) > 80:
        raise RuntimeError("B站搜索词最长 80 个字符。")
    if any(ord(ch) < 32 for ch in text):
        raise RuntimeError("B站搜索词应为单行普通文本。")
    loader = fetch_json or _fetch_json
    if not text:
        doc = loader("https://api.bilibili.com/x/web-interface/popular?ps=12&pn=1")
        rows = ((doc.get("data") or {}).get("list") or []) if isinstance(doc.get("data"), dict) else []
        kind = "B站综合热门"
    else:
        qs = urlencode({"search_type": "video", "keyword": text, "page": 1})
        url = f"https://api.bilibili.com/x/web-interface/search/type?{qs}"
        doc = loader(url, need_session=True) if fetch_json is None else loader(url)
        rows = ((doc.get("data") or {}).get("result") or []) if isinstance(doc.get("data"), dict) else []
        kind = "B站视频搜索"

    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = _video_item(row, kind=kind)
        if item and item["id"] not in seen:
            seen[item["id"]] = item
        if len(seen) >= 12:
            break
    return list(seen.values())


def read(post_id: str, *, fetch_json=None) -> dict[str, Any]:
    bvid = str(post_id or "").strip()
    if not BVID_RE.fullmatch(bvid):
        raise RuntimeError("无效的 B站视频 BV 号。")
    loader = fetch_json or _fetch_json
    view_doc = loader(f"https://api.bilibili.com/x/web-interface/view?{urlencode({'bvid': bvid})}")
    vdata = view_doc.get("data") if isinstance(view_doc.get("data"), dict) else None
    if not vdata:
        raise RuntimeError("未找到对应的 B站公开视频信息。")
    aid = str(vdata.get("aid") or "").strip()
    if not NUMERIC_RE.fullmatch(aid):
        raise RuntimeError("B站视频缺少有效的稿件编号（aid）。")
    post = _video_item(vdata, kind="B站视频")
    if not post:
        raise RuntimeError("B站视频信息核验失败。")

    reply_url = f"https://api.bilibili.com/x/v2/reply?{urlencode({'type': 1, 'oid': aid, 'pn': 1, 'ps': 20, 'sort': 2})}"
    reply_doc = loader(reply_url)
    rdata = reply_doc.get("data") if isinstance(reply_doc.get("data"), dict) else {}
    rows = rdata.get("replies") if isinstance(rdata.get("replies"), list) else []

    comments: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        cid = str(raw.get("rpid_str") or raw.get("rpid") or "").strip()
        msg = public_excerpt((raw.get("content") or {}).get("message") if isinstance(raw.get("content"), dict) else "")
        if not NUMERIC_RE.fullmatch(cid) or not msg or cid in seen:
            continue
        seen.add(cid)
        comments.append({"id": cid, "text": msg})
        sub_list = raw.get("replies") if isinstance(raw.get("replies"), list) else []
        for sub in sub_list:
            if not isinstance(sub, dict):
                continue
            sid = str(sub.get("rpid_str") or sub.get("rpid") or "").strip()
            smsg = public_excerpt((sub.get("content") or {}).get("message") if isinstance(sub.get("content"), dict) else "")
            if NUMERIC_RE.fullmatch(sid) and smsg and sid not in seen:
                seen.add(sid)
                comments.append({"id": sid, "text": smsg, "parent_id": cid})
            if len(comments) >= 25:
                break
        if len(comments) >= 25:
            break

    status = "ok" if comments else "empty"
    return {
        "post": post,
        "comments": comments,
        "status": status,
        "note": "通过 B站免费公开只读接口采样视频热评与楼中楼（零 API 费）。",
    }

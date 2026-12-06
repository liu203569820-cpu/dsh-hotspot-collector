"""Search and trending topics from Zhihu's official, per-account data API."""
import json
import os
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_quota_lock = threading.Lock()
_number = r"([1-9][0-9]{0,23})"
_urls = (
    ("a", "www.zhihu.com", rf"/question/{_number}/answer/{_number}"),
    ("a", "www.zhihu.com", rf"/answer/{_number}"),
    ("q", "www.zhihu.com", rf"/question/{_number}"),
    ("p", "zhuanlan.zhihu.com", rf"/p/{_number}"),
)


def _get(secret, path, params):
    url = "https://developer.zhihu.com/api/v1/" + path + "?" + urlencode(params)
    headers = {"Authorization": "Bearer " + secret, "X-Request-Timestamp": str(int(time.time())),
               "Accept": "application/json", "Content-Type": "application/json"}
    try:
        with build_opener(_NoRedirect()).open(Request(url, headers=headers), timeout=10) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise RuntimeError("知乎响应超过采集大小限制。")
        payload = json.loads(body)
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise RuntimeError("知乎授权失败，请检查该账号的 Access Secret 和接口权限。") from None
        if exc.code == 429:
            raise RuntimeError("知乎接口已限流，请稍后重试。") from None
        raise RuntimeError("知乎开放平台请求未成功。") from None
    except (URLError, OSError, ValueError, UnicodeError):
        raise RuntimeError("知乎开放平台网络或数据格式异常。") from None
    code = payload.get("Code") if isinstance(payload, dict) else None
    if code == 20001:
        raise RuntimeError("知乎鉴权失败，请检查 ZHIHU_ACCESS_SECRET。")
    if code in (30001, 30002, 30003):
        raise RuntimeError("知乎限制了本次查询，请核对额度和频率。")
    if code != 0 or "Data" not in payload:
        raise RuntimeError("知乎开放平台未返回可用结果。")
    return payload["Data"]


def _link(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme != "https":
        return None
    for kind, host, pattern in _urls:
        if host == url.netloc and (match := re.fullmatch(pattern, url.path.rstrip("/"))):
            return ":".join((kind, *match.groups())), f"https://{host}{match[0]}"
    return None


def _free_list(secret, api, params):
    # Each query consumes one call. Serialize the quota check and read in this worker.
    with _quota_lock:
        quotas = _get(secret, "quota", {"APIIDs": api})
        permitted = isinstance(quotas, list) and any(
            isinstance(row, dict) and row.get("APIID") == api and
            type(row.get("RemainingQuota")) is int and row["RemainingQuota"] > 0 for row in quotas)
        if not permitted:
            raise RuntimeError("知乎未返回该接口可用的每日免费次数，请查看个人中心用量统计。")
        data = _get(secret, "content/" + api, params)
    if not isinstance(data, dict) or not isinstance(data.get("Items"), list):
        raise RuntimeError("知乎开放平台返回了无法识别的条目。")
    return data["Items"]


def _access_secret():
    secret = os.environ.get("ZHIHU_ACCESS_SECRET", "").strip()
    if not secret and os.name == "nt":
        # Windows' user environment can be updated while the desktop app stays open.
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, kind = winreg.QueryValueEx(key, "ZHIHU_ACCESS_SECRET")
            secret = value.strip() if kind == winreg.REG_SZ and isinstance(value, str) else ""
        except OSError:
            pass
    return secret


def search(query):
    secret = _access_secret()
    if not secret:
        raise RuntimeError("请在知乎开放平台个人中心取得 Access Secret，为本机采集服务设置 ZHIHU_ACCESS_SECRET。")
    query = str(query or "").strip()
    if len(query) > 120:
        raise RuntimeError("知乎搜索词最长 120 个字符。")
    api = "zhihu_search" if query else "hot_list"
    rows = _free_list(secret, api, {"Query": query, "Count": 10} if query else {"Limit": 10})
    posts = {}
    for position, row in enumerate(rows[:10], 1):
        if not isinstance(row, dict):
            raise RuntimeError("知乎条目格式异常。")
        link = _link(row.get("Url"))
        title = row.get("Title")
        if not link or not isinstance(title, str) or not title.strip():
            continue
        post_id, url = link
        summary = row.get("ContentText") or row.get("Summary")
        item = {"id": post_id, "title": title.strip()[:240], "url": url,
                "summary": summary.strip()[:500] if isinstance(summary, str) else ""}
        if not query:
            item["rank"] = position
        count = row.get("CommentCount")
        if type(count) is int and count >= 0:
            item["comments_count"] = count
        posts.setdefault(post_id, item)
    if rows and not posts:
        raise RuntimeError("知乎返回了结果，但没有可核对的问题、回答或文章链接。")
    return list(posts.values())


def read(post_id):
    parts = str(post_id).split(":")
    kind, ids = parts[0], parts[1:]
    if len(ids) not in (1, 2) or any(not re.fullmatch(_number, value) for value in ids):
        raise RuntimeError("知乎原帖 ID 无效。")
    if kind == "a" and len(ids) == 2:
        url = f"https://www.zhihu.com/question/{ids[0]}/answer/{ids[1]}"
    elif kind in ("q", "a", "p") and len(ids) == 1:
        base = {"q": "www.zhihu.com/question", "a": "www.zhihu.com/answer", "p": "zhuanlan.zhihu.com/p"}
        url = f"https://{base[kind]}/{ids[0]}"
    else:
        raise RuntimeError("知乎原帖 ID 无效。")
    # Search snippets and curated text have no stable comment ID or parent reference.
    return {"post": {"id": post_id, "title": "知乎原帖", "url": url}, "comments": [],
            "status": "unavailable", "reason": "该接口提供原文线索。公开搜索未提供可核对 ID 的第三方评论。"}

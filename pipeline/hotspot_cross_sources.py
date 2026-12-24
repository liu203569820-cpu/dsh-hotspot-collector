"""On-demand discovery and comment sampling for the needs map."""
import importlib
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from hotspot_problem_api import failure, read_command
from hotspot_problem_review import ReviewError
from hotspot_problem_store import ingest_external, public_excerpt
from hotspot_public_source import PublicFeed, V2EX_ID, fetch_v2ex, read_public_issue


MODULES = {
    "qqchannel": "hotspot_qq_source",
    "weibo": "hotspot_weibo_source",
    "zhihu": "hotspot_zhihu_source",
    "bilibili": "hotspot_bilibili_source",
    "xiaohongshu": "hotspot_xiaohongshu_source",
    "twitter": "hotspot_twitter_source",
    "reddit": "hotspot_reddit_source",
}
RADAR_SHARED_MODULES = {"qqchannel", "weibo", "zhihu"}
TIKHUB_MODULES = {"xiaohongshu", "twitter", "reddit"}
PLATFORMS = {*MODULES, "dcloud", "v2ex"}
TTL = 3600


class SourceError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def lookup(db, platform, query, *, budget_db=None):
    if platform in MODULES:
        mod = importlib.import_module(MODULES[platform])
        return mod.search(query, budget_db=budget_db or db) if platform in TIKHUB_MODULES else mod.search(query)
    feed = PublicFeed(db) if platform == "dcloud" else PublicFeed(db, fetch_v2ex, V2EX_ID)
    result = feed.refresh()
    if result["state"] not in ("ok", "empty"):
        raise RuntimeError("公开来源本次未能刷新，请到工作台来源栏查看上次采样。")
    return [dict(id=item["url"].rsplit("/", 1)[1], title=item["title"], url=item["url"],
                 comments_count=item["comments"]) for item in result["items"]
            if query.casefold() in item["title"].casefold()]


def sample(platform, post_id, db=None):
    if platform == "v2ex":
        raise SourceError(422, "DISCOVERY_ONLY", "V2EX 当前只收录热榜和回链，请打开原帖查看回复。")
    if platform == "dcloud":
        return read_public_issue(post_id)
    mod = importlib.import_module(MODULES[platform])
    return mod.read(post_id, budget_db=db) if platform in TIKHUB_MODULES else mod.read(post_id)


def public_item(item):
    # Only return discovery metadata to the workbench and the DSH tool.
    fields = {key: item[key] for key in ("id", "url", "comments_count", "kind", "can_read") if key in item}
    fields["title"] = public_excerpt(item["title"])
    for key in ("summary", "refine_query"):
        if item.get(key):
            fields[key] = public_excerpt(item[key])
    return fields


def collect(db, platform, action, value, cache_root=None, *, budget_db=None):
    """Cache successful requests; a short lease coalesces repeated clicks across workers."""
    if platform not in PLATFORMS or action not in ("search", "read"):
        raise SourceError(404, "UNKNOWN_SOURCE", "未知来源或操作。")
    if not isinstance(value, str) or len(value) > (80 if action == "search" else 512):
        raise SourceError(422, "INVALID_INPUT", "关键词或原帖编号格式无效。")
    value = value.strip()
    if not value and (action == "read" or platform == "qqchannel"):
        raise SourceError(422, "MISSING_INPUT", "请填写搜索关键词或选择原帖。")
    now = time.time()
    beijing = timezone(timedelta(hours=8))
    today = datetime.fromtimestamp(now, beijing).date()
    shared_search = cache_root is not None and action == "search" and platform in RADAR_SHARED_MODULES
    key = (platform, action, value)
    with closing(sqlite3.connect(db, timeout=5)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS hotspot_source_cache(
            platform TEXT, action TEXT, input TEXT, until REAL, payload TEXT, PRIMARY KEY(platform,action,input))""")
        conn.execute("BEGIN IMMEDIATE")
        candidate = conn.execute("""SELECT item.value FROM hotspot_source_cache s,
                json_each(s.payload,'$.items') item WHERE s.platform=? AND s.action='search'
                AND json_extract(item.value,'$.id')=? ORDER BY s.until DESC LIMIT 1""",
                (platform, value)).fetchone() if action == "read" else None
        if action == "read" and not candidate:
            raise SourceError(422, "POST_NOT_DISCOVERED", "请先从该来源的搜索结果中选择原帖。")
        if candidate and json.loads(candidate[0]).get("can_read") is False:
            raise SourceError(422, "TOPIC_ONLY", "这是热搜词，先搜索该词再选择具体博文。")
        row = conn.execute("SELECT until,payload FROM hotspot_source_cache WHERE platform=? AND action=? AND input=?", key).fetchone()
        if row and row[0] > now:
            if row[1] is None:
                raise SourceError(409, "SOURCE_BUSY", "同一请求正在处理，请稍后查看。")
            data = json.loads(row[1])
            if not shared_search or data.get("search_day") == today.isoformat():
                if "error" in data:
                    raise SourceError(*data["error"])
                return dict(data, cached=True)
        lease = now + 180
        conn.execute("INSERT OR REPLACE INTO hotspot_source_cache VALUES(?,?,?,?,NULL)", (*key, lease))
    try:
        observed = datetime.now(timezone.utc).isoformat()
        reused = False
        if action == "search":
            if shared_search:
                from hotspot_radar_requests import DiscoveryReceipts
                from hotspot_radar_sources import fetch_channel_page
                ledger = DiscoveryReceipts(Path(cache_root) / today.isoformat())
                rows, observed = fetch_channel_page(ledger, platform, value, lambda:lookup(db, platform, value))
                reused = bool(ledger.stats(platform)["reused"])
            else:
                rows = lookup(db, platform, value, budget_db=budget_db) if platform in TIKHUB_MODULES else lookup(db, platform, value)
            data = {"items": [public_item(row) for row in rows[:12]]}
        else:
            result = sample(platform, value, budget_db or db) if platform in TIKHUB_MODULES else sample(platform, value)
            if result["post"]["id"] != value:
                raise ValueError("source identity mismatch")
            discovered = json.loads(candidate[0])
            if discovered.get("title") and (
                not result["post"].get("title")
                or platform in ("weibo", "zhihu", "xiaohongshu")
                or str(result["post"].get("title", "")).startswith(("小红书笔记 ", "X 推文 ", "Reddit 帖子 "))
            ):
                result["post"]["title"] = discovered["title"]
            state = result["status"]
            if state not in ("ok", "empty", "unavailable"):
                raise ValueError("invalid source state")
            receipt = None
            if state in ("ok", "empty"):
                receipt = ingest_external(db, platform, result["post"], result["comments"], observed_at=observed)
            data = {"post": public_item(result["post"]), "status": state, "comments_read": len(result["comments"]),
                    "receipt": receipt, "note": result.get("reason") or result.get("note", "")}
        data.update(platform=platform, observed_at=observed, cached=reused)
        ttl = 60 if data.get("status") == "unavailable" else TTL
    except (SourceError, RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, SourceError):
            error = [exc.status, exc.code, str(exc)]
        elif isinstance(exc, RuntimeError):
            # Adapters only expose curated diagnostics, never upstream payloads or credentials.
            error = [503, "SOURCE_UNAVAILABLE", str(exc)]
        elif isinstance(exc, (HTTPError, URLError)):
            error = [503, "SOURCE_UNAVAILABLE", "来源暂不可用，请稍后重试；本次评论数未知。"]
        else:
            error = [502, "INVALID_SOURCE", "来源返回的数据无法核对，本次未计入需求图。"]
        data, ttl = {"error": error}, 30
    if shared_search:
        data["search_day"] = today.isoformat()
    with closing(sqlite3.connect(db, timeout=5)) as conn, conn:
        conn.execute("UPDATE hotspot_source_cache SET until=?,payload=? WHERE platform=? AND action=? AND input=? AND until=?",
                     (time.time() + ttl, json.dumps(data, ensure_ascii=False), *key, lease))
    if "error" in data:
        raise SourceError(*data["error"])
    return data


def sources_router(db, cache_root=None, *, budget_db=None):
    router = APIRouter(prefix="/api/problems/sources")

    @router.post("/{platform}/{action}")
    async def run(platform: str, action: str, request: Request):
        try:
            payload = await read_command(request)
            value = payload.get("query", "") if action == "search" else payload.get("post_id")
            return await run_in_threadpool(collect, db, platform, action, value, cache_root, budget_db=budget_db)
        except (ReviewError, SourceError) as exc:
            return failure(exc.status, exc.code, exc.message if isinstance(exc, ReviewError) else str(exc))
    return router

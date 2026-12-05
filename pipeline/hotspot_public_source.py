"""Fixed first-party feeds for developer issues and currently popular topics."""
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from fastapi import APIRouter

from collector import load_source_registry
from douyin_cli import _excerpt


SOURCE_ID = "S2-DCLOUD-UNIAPP"
ENDPOINT = "https://api.github.com/repos/dcloudio/uni-app/issues"
V2EX_ID = "S4-V2EX-HOT"
V2EX_ENDPOINT = "https://www.v2ex.com/api/topics/hot.json"
REGISTRY = Path(__file__).parent / "config" / "sources.registry.json"


def fetch_rows(source_id, endpoint, query="", accept="application/json"):
    source = next((s for s in load_source_registry(REGISTRY) if s["source_id"] == source_id), {})
    if not source.get("enabled") or source.get("url") != endpoint:
        raise ValueError("SOURCE_DISABLED")
    request = Request(endpoint + query, headers={"Accept": accept, "User-Agent": "Weicheng-Hotspot-Collector"})
    with urlopen(request, timeout=12) as response:
        body = response.read(3_000_001)
    if len(body) > 3_000_000:
        raise ValueError("SOURCE_TOO_LARGE")
    return json.loads(body)


def fetch_issues():
    rows = fetch_rows(SOURCE_ID, ENDPOINT, "?state=open&sort=updated&direction=desc&per_page=30",
                      "application/vnd.github+json")
    return public_issues(rows)


def fetch_v2ex():
    return public_topics(fetch_rows(V2EX_ID, V2EX_ENDPOINT))


def read_public_issue(issue_number):
    if not re.fullmatch(r"[1-9][0-9]{0,11}", issue_number):
        raise ValueError("INVALID_ISSUE")
    suffix = "/" + issue_number
    row = fetch_rows(SOURCE_ID, ENDPOINT, suffix)
    items = public_issues([row])
    if not items or items[0]["url"] != "https://github.com/dcloudio/uni-app/issues/" + issue_number:
        raise ValueError("INVALID_ISSUE")
    post = dict(items[0], id=issue_number, author_key=str((row.get("user") or {}).get("id") or ""))
    rows = fetch_rows(SOURCE_ID, ENDPOINT, suffix + "/comments?per_page=20")
    if not isinstance(rows, list):
        raise ValueError("INVALID_RESPONSE")
    comments = [{"id": str(item["id"]), "text": item.get("body_text") or item.get("body") or ""} for item in rows
                if isinstance(item, dict) and type(item.get("id")) is int and item.get("issue_url") == ENDPOINT + suffix]
    return {"post": post, "comments": comments, "status": "ok" if comments else "unavailable" if rows else "empty"}


def public_issues(rows):
    if not isinstance(rows, list):
        raise ValueError("INVALID_RESPONSE")
    items = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("INVALID_RESPONSE")
        if "pull_request" in row:
            continue
        url = row.get("html_url", "")
        if not re.fullmatch(r"https://github\.com/dcloudio/uni-app/issues/[1-9][0-9]*", url) or not row.get("title"):
            raise ValueError("INVALID_ISSUE")
        items[url] = {"title": _excerpt(row["title"]), "url": url,
                      "updated_at": row.get("updated_at"), "comments": row.get("comments")}
    return list(items.values())[:10]


def public_topics(rows):
    if not isinstance(rows, list):
        raise ValueError("INVALID_RESPONSE")
    items = {}
    for rank, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise ValueError("INVALID_TOPIC")
        match = re.fullmatch(r"(https://www\.v2ex\.com/t/([1-9][0-9]*))(?:#reply[0-9]+)?", str(row.get("url", "")))
        title = _excerpt(row.get("title"))
        if not match or not title or ("id" in row and str(row["id"]) != match[2]):
            raise ValueError("INVALID_TOPIC")
        url = match[1]
        if url in items:
            continue
        updated_at = None
        stamp = row.get("last_touched") or row.get("last_modified")
        if type(stamp) is int and 0 < stamp <= 253402300799:
            updated_at = datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()
        count = row.get("replies")
        items[url] = {"title": title, "url": url, "updated_at": updated_at, "rank": rank,
                      "comments": count if type(count) is int and count >= 0 else None}
        if len(items) == 10:
            break
    return list(items.values())


class PublicFeed:
    def __init__(self, db, fetch=fetch_issues, source_id=SOURCE_ID):
        self.db, self.fetch, self.source_id = db, fetch, source_id
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS hotspot_public_feed (
                source_id TEXT PRIMARY KEY, observed_at TEXT, payload TEXT, retry_after REAL NOT NULL DEFAULT 0,
                error TEXT, lease_until REAL NOT NULL DEFAULT 0)""")
            conn.execute("INSERT OR IGNORE INTO hotspot_public_feed(source_id) VALUES (?)", (self.source_id,))

    def read(self):
        with closing(sqlite3.connect(self.db)) as conn:
            observed, payload, error, lease_until = conn.execute(
                "SELECT observed_at,payload,error,lease_until FROM hotspot_public_feed WHERE source_id=?", (self.source_id,)).fetchone()
        items = json.loads(payload) if payload is not None else []
        if error:
            state = "unavailable" if payload is None else "stale"
        elif payload is None:
            state = "not_run"
        else:
            state = "ok" if items else "empty"
        return {"source_id": self.source_id, "state": state, "observed_at": observed, "items": items,
                "error": error, "refreshing": lease_until > time.time()}

    def refresh(self):
        started = time.time()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            changed = conn.execute("""UPDATE hotspot_public_feed SET lease_until=?
                WHERE source_id=? AND lease_until<=? AND retry_after<=?""",
                (started + 40, self.source_id, started, started)).rowcount
        if not changed:
            return dict(self.read(), cached=True)
        try:
            items = self.fetch()
            stamp = datetime.now(timezone.utc).isoformat()
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("""UPDATE hotspot_public_feed SET observed_at=?,payload=?,error=NULL,
                    retry_after=?,lease_until=0 WHERE source_id=? AND lease_until=?""",
                    (stamp, json.dumps(items, ensure_ascii=False), time.time() + 3600, self.source_id, started + 40))
        except (HTTPError, URLError, OSError, ValueError, TypeError) as exc:
            code = f"HTTP_{exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE hotspot_public_feed SET error=?,retry_after=?,lease_until=0 WHERE source_id=? AND lease_until=?",
                             (code, time.time() + 300, self.source_id, started + 40))
        return dict(self.read(), cached=False)


def public_router(db):
    router = APIRouter()
    for name, feed in (("dcloud", PublicFeed(db)), ("v2ex", PublicFeed(db, fetch_v2ex, V2EX_ID))):
        router.add_api_route(f"/api/sources/{name}", feed.read, methods=["GET"])
        router.add_api_route(f"/api/sources/{name}/refresh", feed.refresh, methods=["POST"])
    return router

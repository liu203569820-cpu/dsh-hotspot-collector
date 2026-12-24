"""Read-only Baidu search trends, Tieba hot topics and a single topic's thread list."""
import hashlib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from collector import load_source_registry
from hotspot_problem_store import public_excerpt


BAIDU_ID = "S4-BAIDU-HOT"
TIEBA_ID = "S4-TIEBA-HOT"
BAIDU_ENDPOINT = "https://top.baidu.com/board?tab=realtime"
TIEBA_ENDPOINT = "https://tieba.baidu.com/hottopic/browse/topicList?res_type=1"
REGISTRY = Path(__file__).parent / "config" / "sources.registry.json"
MAX_BYTES = 2_000_000
_LINKS = {
    "baidu": ("www.baidu.com", "/s", "wd"),
    "tieba": ("tieba.baidu.com", "/hottopic/browse/hottopic", "topic_name"),
}
_ID = r"[1-9][0-9]{0,23}"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_page(source_id, endpoint, *, topic_url=None):
    source = next((s for s in load_source_registry(REGISTRY) if s["source_id"] == source_id), {})
    if source.get("enabled") is not True or source.get("url") != endpoint:
        raise ValueError("SOURCE_DISABLED")
    url = endpoint
    if topic_url is not None:
        url = normalize_board_url("tieba", topic_url)
        if source_id != TIEBA_ID or not url:
            raise ValueError("INVALID_TOPIC_URL")
    request = Request(url, headers={"Accept": "text/html", "User-Agent": "Weicheng-Hotspot-Collector"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=12) as response:
            if response.status != 200:
                raise ValueError("INVALID_RESPONSE")
            body = response.read(MAX_BYTES + 1)
    except HTTPException:
        raise ValueError("INVALID_RESPONSE") from None
    if len(body) > MAX_BYTES:
        raise ValueError("SOURCE_TOO_LARGE")
    return body.decode("utf-8-sig")


def normalize_board_url(source: str, url: str) -> str | None:
    """Keep only the board's own HTTPS search/topic target and its identity fields."""
    if source not in _LINKS or not isinstance(url, str) or len(url) > 4096 or re.search(r"[\x00-\x20\\#]", url):
        return None
    host, path, key = _LINKS[source]
    try:
        link = urlsplit(url)
        if (link.scheme, link.netloc, link.path) != ("https", host, path):
            return None
        if re.search(r"%(?![0-9a-fA-F]{2})", link.query):
            return None
        params = parse_qs(link.query, keep_blank_values=True, max_num_fields=12, errors="strict")
    except ValueError:
        return None
    values = params.get(key, [])
    if len(values) != 1 or not values[0].strip() or len(values[0]) > 240 or re.search(r"[\x00-\x1f\x7f]", values[0]):
        return None
    safe = {}
    if source == "tieba":
        ids = params.get("topic_id", [])
        if len(ids) != 1 or not re.fullmatch(_ID, ids[0]):
            return None
        safe["topic_id"] = ids[0]
    safe[key] = values[0]
    return f"https://{host}{path}?" + urlencode(safe)


def _topic(item_id, title, url, rank, heat):
    # Neither board publishes the time the topic originated, or an exact comment count.
    return {"id": item_id, "title": title, "url": url, "rank": rank, "heat": heat,
            "updated_at": None, "comments": None, "kind": "topic", "can_read": False}


def parse_baidu(page):
    _, marker, tail = page.partition("<!--s-data:")
    blob, end, _ = tail.partition("-->")
    if not marker or not end:
        raise ValueError("INVALID_BAIDU_BOARD")
    try:
        payload = json.loads(blob)
        cards = payload["data"]["cards"]
        card = next(c for c in cards if c.get("typeName") == "realtime")
        rows = card["content"]
    except (KeyError, TypeError, AttributeError, StopIteration, RecursionError, ValueError):
        raise ValueError("INVALID_BAIDU_BOARD") from None
    if not isinstance(rows, list):
        raise ValueError("INVALID_BAIDU_BOARD")
    stamp = str(card.get("updateTime"))
    updated = datetime.fromtimestamp(int(stamp), tz=timezone.utc).isoformat() if re.fullmatch(r"[1-9][0-9]{9}", stamp) else None
    items = {}
    for row in rows:
        # The pinned story also has index 0. Exclude it so natural rank 1 stays rank 1.
        if not isinstance(row, dict) or row.get("isTop"):
            continue
        index = row.get("index")
        title = public_excerpt(row.get("word"))
        url = normalize_board_url("baidu", row.get("rawUrl") or row.get("url"))
        if not title or not url or type(index) is not int or not 0 <= index < 50:
            continue
        key = hashlib.sha256(url.encode()).hexdigest()[:24]
        score = str(row.get("hotScore"))
        heat = score if re.fullmatch(r"[0-9]{1,16}", score) else None
        item = _topic(key, title, url, index + 1, heat)
        item["board_updated_at"] = updated
        items.setdefault(key, item)
        if len(items) == 50:
            break
    if not items:
        raise ValueError("INVALID_BAIDU_BOARD")
    return list(items.values())


class _TiebaList(HTMLParser):
    """Extract only whitelisted fields within a topic or thread list item."""
    def __init__(self, threads):
        super().__init__()
        self.row_class = "thread-item" if threads else "topic-top-item"
        self.fields = ({("a", "track-thread-title"): "title", ("span", "reply-num"): "replies",
                        ("p", "content"): "summary"} if threads else
                       {("a", "topic-text"): "title", ("span", "topic-num"): "heat"})
        self.rows = []
        self.row = self.field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "li":
            self.row = {} if self.row_class in classes else None
            self.field = None
        if self.row is None:
            return
        for cls in classes:
            field = self.fields.get((tag, cls))
            if field:
                self.field = tag, field
                self.row[field] = ""
                if field == "title":
                    self.row["url"] = attrs.get("href") or ""
                break

    def handle_data(self, data):
        if self.field:
            key = self.field[1]
            self.row[key] = (self.row[key] + data)[:1024]

    def handle_endtag(self, tag):
        if tag == "li" and self.row is not None:
            self.rows.append(self.row)
            self.row = self.field = None
        elif self.field and self.field[0] == tag:
            self.field = None


def parse_tieba(page, *, threads=False):
    parser = _TiebaList(threads)
    parser.feed(page)
    parser.close()
    items = {}
    for rank, row in enumerate(parser.rows[:10 if threads else 30], 1):
        title = public_excerpt(row.get("title"))
        if not title:
            continue
        if threads:
            match = re.fullmatch(rf"(?:https://tieba\.baidu\.com)?/p/({_ID})", row["url"])
            if not match:
                continue
            key = match[1]
            count = row.get("replies", "").strip()
            item = {"id": key, "title": title, "url": "https://tieba.baidu.com/p/" + key,
                    "replies": int(count) if re.fullmatch(r"[0-9]{1,12}", count) else None,
                    "summary": public_excerpt(row.get("summary"))[:160]}
        else:
            url = normalize_board_url("tieba", row["url"])
            if not url:
                continue
            key = parse_qs(urlsplit(url).query)["topic_id"][0]
            score = re.fullmatch(r"([0-9]{1,12}(?:\.[0-9]{1,3})?[Ww万亿]?)\s*实时讨论", row.get("heat", "").strip())
            item = _topic(key, title, url, rank, score[1] if score else None)
        items.setdefault(key, item)
    if not items:
        raise ValueError("INVALID_TIEBA_THREADS" if threads else "INVALID_TIEBA_BOARD")
    return list(items.values())


def fetch_baidu():
    return parse_baidu(_read_page(BAIDU_ID, BAIDU_ENDPOINT))


def fetch_tieba():
    return parse_tieba(_read_page(TIEBA_ID, TIEBA_ENDPOINT))


def fetch_tieba_threads(topic_url):
    """The caller selects a discovered topic. No pagination, profiles or comment requests."""
    if not topic_url:
        raise ValueError("INVALID_TOPIC_URL")
    return parse_tieba(_read_page(TIEBA_ID, TIEBA_ENDPOINT, topic_url=topic_url), threads=True)

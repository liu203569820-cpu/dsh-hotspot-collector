"""基于 TikHub 只读接口的抖音热点与评论采集适配器（内置北京时间每日预算硬上限）。

安全与费用边界：
1. 仅允许向 https://api.tikhub.io 发起已登记的只读 Douyin 端点请求，绝不执行写操作。
2. 密钥仅从环境变量 TIKHUB_API_KEY 或本机私有文件（通过 TIKHUB_API_KEY_FILE 指定）读取，
   绝不写入日志、错误消息或采集报告。
3. 每次联网前先在 SQLite 事务内原子扣减当日（Asia/Shanghai）估算费用，默认日上限 ¥0.50
   （按保守汇率 7.35 折算为 $0.068 / 68,000 micro-USD），超额立刻熔断返回 budget_exceeded。
4. 输出结构与 douyin_cli.collect_douyin / hotspot_work_metadata.fetch_metadata 保持兼容，
   但 source_id 明确标识为 S4-DOUYIN-TIKHUB，不混充已下线的官方 CLI 来源。
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from douyin_cli import (
    SEARCH_TYPES,
    SUCCESS,
    _NON_TEXT_COMMENT,
    _comment,
    _count_arg,
    _envelopes,
    _excerpt,
    _field,
    _identifier,
    _published_at,
    _reply_parent,
    _research_parents,
    parse_work_reference,
)
from douyin_evidence import text_key


SOURCE_ID = "S4-DOUYIN-TIKHUB"
BASE_URL = "https://api.tikhub.io"
POLICY_FILE = Path(__file__).resolve().parents[1] / "integrations" / "dsh" / "hotspot-collector" / "lib" / "radar-policy.json"
DEFAULT_OTHER_BUDGET_DB = Path(__file__).resolve().parents[1] / "outputs" / "hotspot-radar-deployment" / "budget.sqlite3"
BEIJING = timezone(timedelta(hours=8))
RADAR_UNITS_PER_YUAN = 100_000_000
UNSETTLED_RADAR_FALLBACK_UNITS = 5_000_000

# 本地预算以固定汇率估算，实际支出以渠道账单为准。
CNY_PER_USD = 7.35
DEFAULT_DAILY_CNY_CAP = 0.50
DEFAULT_DAILY_MICRO_USD_CAP = 68_000  # $0.068 * 7.35 = ¥0.4998 <= ¥0.50
MAX_DAILY_MICRO_USD_CAP = 50_000_000  # 防配置误填的硬顶（$50）
MAX_RESPONSE_BYTES = 5_000_000

# 按 TikHub OpenAPI 公开报价的保守上限（单位：micro-USD，1 USD = 1,000,000）。
# 所有已登记的 TikHub 平台（抖音 / 小红书 / X / Reddit）共用同一北京时间每日 ¥0.50 硬上限。
COSTS_MICRO_USD = {
    # 抖音（5 个只读端点）
    "search_video": 10_000,     # $0.010 / 次（抖音专用视频搜索）
    "search_general": 10_000,   # $0.010 / 次（抖音综合搜索，一次覆盖视频与图文）
    "video_detail": 1_000,      # $0.001 / 次（单作品详情）
    "comment_list": 1_000,      # $0.001 / 次（一级评论单页，固定 count=20）
    "comment_replies": 1_000,   # $0.001 / 次（二级楼中楼单页，固定 count=20）
    # 小红书 App-V2（6 个只读端点）
    "xhs_search_notes": 10_000, # $0.010 / 次保守估价（笔记搜索）
    "xhs_hot_feed": 1_000,      # $0.001 / 次（创作者热点灵感）
    "xhs_image_detail": 1_000,  # $0.001 / 次（图文笔记详情）
    "xhs_video_detail": 1_000,  # $0.001 / 次（视频笔记详情）
    "xhs_comments": 1_000,      # $0.001 / 次（笔记一级评论）
    "xhs_sub_comments": 1_000,  # $0.001 / 次（笔记二级评论）
    # Twitter / X Web（4 个只读端点）
    "x_search": 5_000,          # $0.005 / 次保守估价（关键词搜推文）
    "x_trending": 1_000,        # $0.001 / 次（热门趋势）
    "x_tweet_detail": 1_000,    # $0.001 / 次（单条推文详情）
    "x_comments": 1_000,        # $0.001 / 次（推文评论列表）
    # Reddit App（4 个只读端点）
    "reddit_search": 5_000,     # $0.005 / 次保守估价（关键词搜帖）
    "reddit_popular": 1_000,    # $0.001 / 次（热门榜单）
    "reddit_post_detail": 1_000,# $0.001 / 次（单帖详情）
    "reddit_comments": 1_000,   # $0.001 / 次（帖子评论）
}

ALLOWED_ENDPOINTS = {
    # 抖音
    "search_video": ("POST", "/api/v1/douyin/search/fetch_video_search_v1"),
    "search_general": ("POST", "/api/v1/douyin/search/fetch_general_search_v1"),
    "video_detail": ("GET", "/api/v1/douyin/app/v3/fetch_one_video"),
    "comment_list": ("GET", "/api/v1/douyin/app/v3/fetch_video_comments"),
    "comment_replies": ("GET", "/api/v1/douyin/app/v3/fetch_video_comment_replies"),
    # 小红书 App-V2
    "xhs_search_notes": ("GET", "/api/v1/xiaohongshu/app_v2/search_notes"),
    "xhs_hot_feed": ("GET", "/api/v1/xiaohongshu/app_v2/get_creator_hot_inspiration_feed"),
    "xhs_image_detail": ("GET", "/api/v1/xiaohongshu/app_v2/get_image_note_detail"),
    "xhs_video_detail": ("GET", "/api/v1/xiaohongshu/app_v2/get_video_note_detail"),
    "xhs_comments": ("GET", "/api/v1/xiaohongshu/app_v2/get_note_comments"),
    "xhs_sub_comments": ("GET", "/api/v1/xiaohongshu/app_v2/get_note_sub_comments"),
    # Twitter / X Web
    "x_search": ("GET", "/api/v1/twitter/web/fetch_search_timeline"),
    "x_trending": ("GET", "/api/v1/twitter/web/fetch_trending"),
    "x_tweet_detail": ("GET", "/api/v1/twitter/web/fetch_tweet_detail"),
    "x_comments": ("GET", "/api/v1/twitter/web/fetch_post_comments"),
    # Reddit App
    "reddit_search": ("GET", "/api/v1/reddit/app/fetch_dynamic_search"),
    "reddit_popular": ("GET", "/api/v1/reddit/app/fetch_popular_feed"),
    "reddit_post_detail": ("GET", "/api/v1/reddit/app/fetch_post_details"),
    "reddit_comments": ("GET", "/api/v1/reddit/app/fetch_post_comments"),
}
ALLOWED_PATHS = frozenset(path for _, path in ALLOWED_ENDPOINTS.values())
DEFAULT_WORKFLOW_DB = Path(__file__).resolve().parent / "data" / "workflow.sqlite3"

STOP = {"auth_required", "rate_limited", "unavailable", "access_denied", "budget_exceeded"}
# TikHub 官方文档明确提示评论接口 count 保持默认 20，否则可能破坏分页游标。
TIKHUB_COMMENT_PAGE_SIZE = 20


def key_file_path() -> Path | None:
    custom = (os.environ.get("TIKHUB_API_KEY_FILE") or "").strip()
    return Path(custom).expanduser() if custom else None


def _parse_key_text(text: str) -> str:
    for line in text.splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        if re.match(r"(?i)^TIKHUB_API_KEY\s*=", item):
            item = item.split("=", 1)[1].strip()
        if re.match(r"(?i)^Authorization\s*:", item):
            item = item.split(":", 1)[1].strip()
        if re.match(r"(?i)^Bearer\s+", item):
            item = re.sub(r"(?i)^Bearer\s+", "", item).strip()
        item = item.strip('"').strip("'").strip()
        if item and not any(ord(ch) < 32 for ch in item):
            return item
    return ""


def _load_api_key() -> str:
    # Merely installing the plugin or configuring a key must not enable paid calls.
    if os.environ.get("TIKHUB_ENABLED", "").strip() != "1":
        return ""
    direct = (os.environ.get("TIKHUB_API_KEY") or "").strip()
    if direct:
        cleaned = _parse_key_text(direct)
        if cleaned:
            return cleaned
    path = key_file_path()
    try:
        if path and path.is_file():
            return _parse_key_text(path.read_text(encoding="utf-8-sig"))
    except OSError:
        return ""
    return ""


def has_api_key() -> bool:
    return bool(_load_api_key())


def is_enabled() -> bool:
    return has_api_key()


def _load_policy() -> dict[str, Any]:
    try:
        if POLICY_FILE.is_file():
            data = json.loads(POLICY_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def daily_cap_micro_usd() -> int:
    raw_usd = (os.environ.get("TIKHUB_DAILY_USD_CAP") or "").strip()
    if raw_usd:
        try:
            usd = float(raw_usd)
            if math.isfinite(usd) and usd >= 0:
                return min(int(round(usd * 1_000_000)), MAX_DAILY_MICRO_USD_CAP)
        except ValueError:
            pass
    raw_cny = (os.environ.get("TIKHUB_DAILY_CNY_CAP") or "").strip()
    if raw_cny:
        try:
            cny = float(raw_cny)
            if math.isfinite(cny) and cny >= 0:
                # 向下取整，保证按保守汇率绝不超过设定的人民币上限。
                return min(int(math.floor((cny / CNY_PER_USD) * 1_000_000)), MAX_DAILY_MICRO_USD_CAP)
        except ValueError:
            pass
    policy_cny = _load_policy().get("douyin_daily_cny")
    if isinstance(policy_cny, (int, float)) and not isinstance(policy_cny, bool) and math.isfinite(policy_cny) and policy_cny >= 0:
        return min(int(math.floor((float(policy_cny) / CNY_PER_USD) * 1_000_000)), MAX_DAILY_MICRO_USD_CAP)
    return DEFAULT_DAILY_MICRO_USD_CAP


def other_budget_status(other_db_path: str | Path | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """只读读取非抖音付费项（晨报研判 / Fast 深读 / DSH 联网发现）的今日共用预算（默认 ¥0.50/天）。"""
    policy = _load_policy()
    raw_cap = policy.get("daily_estimate_cny")
    cap_cny = float(raw_cap) if isinstance(raw_cap, (int, float)) and not isinstance(raw_cap, bool) and raw_cap >= 0 else 0.50
    day = today_beijing(now)
    db_path = Path(other_db_path) if other_db_path is not None else DEFAULT_OTHER_BUDGET_DB
    radar_units = 0
    fast_units = 0
    topic_units = 0
    if db_path.is_file():
        try:
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "radar_requests" in tables:
                    row = conn.execute(
                        "SELECT COALESCE(SUM(COALESCE(cost, ?)), 0) FROM radar_requests WHERE day=?",
                        (UNSETTLED_RADAR_FALLBACK_UNITS, day),
                    ).fetchone()
                    radar_units = int(row[0] or 0) if row else 0
                if "other_charges" in tables:
                    for kind, total in conn.execute(
                        "SELECT kind, COALESCE(SUM(COALESCE(cost, estimate)), 0) FROM other_charges WHERE day=? GROUP BY kind",
                        (day,),
                    ):
                        if kind == "fast_review":
                            fast_units = int(total or 0)
                        elif kind == "topic_search":
                            topic_units = int(total or 0)
        except sqlite3.Error:
            pass
    cap_units = int(round(cap_cny * RADAR_UNITS_PER_YUAN))
    spent_units = radar_units + fast_units + topic_units
    remaining_units = max(0, cap_units - spent_units)
    return {
        "day": day,
        "timezone": "Asia/Shanghai",
        "cap_cny": round(cap_cny, 2),
        "spent_cny_est": round(spent_units / RADAR_UNITS_PER_YUAN, 4),
        "remaining_cny_est": round(remaining_units / RADAR_UNITS_PER_YUAN, 4),
        "exhausted": spent_units >= cap_units,
        "breakdown_cny": {
            "radar_model": round(radar_units / RADAR_UNITS_PER_YUAN, 4),
            "fast_review": round(fast_units / RADAR_UNITS_PER_YUAN, 4),
            "topic_search": round(topic_units / RADAR_UNITS_PER_YUAN, 4),
        },
    }


def combined_budget_summary(workflow_db: str | Path | None = None, other_db_path: str | Path | None = None,
                            *, now: datetime | None = None) -> dict[str, Any]:
    """汇总热点采集器当日全部付费预算：抖音（≤ ¥0.50）+ 其他全部（≤ ¥0.50）= 合计 ≤ ¥1.00。"""
    douyin = TikHubBudget(workflow_db, now_fn=(lambda: now) if now is not None else None).status()
    other = other_budget_status(other_db_path, now=now)
    total_cap = round(douyin["cap_cny"] + other["cap_cny"], 2)
    total_spent = round(douyin["spent_cny_est"] + other["spent_cny_est"], 4)
    total_remaining = round(max(0.0, total_cap - total_spent), 4)
    return {
        "day": douyin["day"],
        "timezone": "Asia/Shanghai",
        "douyin": douyin,
        "other": other,
        "total": {
            "cap_cny": total_cap,
            "spent_cny_est": total_spent,
            "remaining_cny_est": total_remaining,
        },
    }


def today_beijing(now: datetime | None = None) -> str:
    moment = now.astimezone(BEIJING) if now is not None else datetime.now(BEIJING)
    return moment.date().isoformat()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TikHubBudget:
    """北京时间按日原子预算账本（先扣额度再发请求，宁可保守绝不超支）。"""

    def __init__(self, db_path: str | Path | None = None, *, cap_micro_usd: int | None = None,
                 now_fn: Callable[[], datetime] | None = None):
        self.db_path = Path(db_path).resolve() if db_path is not None and str(db_path) != ":memory:" else None
        self.cap_micro_usd = daily_cap_micro_usd() if cap_micro_usd is None else max(0, int(cap_micro_usd))
        self._now_fn = now_fn or (lambda: datetime.now(BEIJING))
        self._memory_conn: sqlite3.Connection | None = None
        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._session() as conn:
            self._init_schema(conn)

    def _session(self):
        if self.db_path is None:
            if self._memory_conn is None:
                self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
                self._memory_conn.row_factory = sqlite3.Row
            return _NoCloseContext(self._memory_conn)
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return closing(conn)

    @staticmethod
    def _init_schema(conn: sqlite3.Connection) -> None:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS tikhub_budget_daily (
                day TEXT PRIMARY KEY,
                spent_micro_usd INTEGER NOT NULL DEFAULT 0,
                call_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tikhub_budget_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                created_at TEXT NOT NULL,
                operation TEXT NOT NULL,
                cost_micro_usd INTEGER NOT NULL,
                outcome TEXT NOT NULL
            );
        """)

    def _day(self) -> str:
        return today_beijing(self._now_fn())

    def status(self) -> dict[str, Any]:
        day = self._day()
        with self._session() as conn:
            row = conn.execute(
                "SELECT spent_micro_usd, call_count, updated_at FROM tikhub_budget_daily WHERE day=?",
                (day,),
            ).fetchone()
        spent = int(row["spent_micro_usd"]) if row else 0
        calls = int(row["call_count"]) if row else 0
        cap = self.cap_micro_usd
        remaining = max(0, cap - spent)
        return {
            "provider": "tikhub",
            "day": day,
            "timezone": "Asia/Shanghai",
            "cap_cny": round((cap / 1_000_000) * CNY_PER_USD, 2),
            "cap_usd": round(cap / 1_000_000, 4),
            "spent_usd": round(spent / 1_000_000, 4),
            "spent_cny_est": round((spent / 1_000_000) * CNY_PER_USD, 4),
            "remaining_usd": round(remaining / 1_000_000, 4),
            "remaining_cny_est": round((remaining / 1_000_000) * CNY_PER_USD, 4),
            "calls_today": calls,
            "exhausted_for_comment": remaining < COSTS_MICRO_USD["comment_list"],
            "exhausted_for_search": remaining < COSTS_MICRO_USD["search_video"],
            "fx_rate_cny_per_usd": CNY_PER_USD,
            "updated_at": row["updated_at"] if row else None,
        }

    def can_afford(self, operation: str) -> bool:
        cost = COSTS_MICRO_USD[operation]
        day = self._day()
        with self._session() as conn:
            row = conn.execute("SELECT spent_micro_usd FROM tikhub_budget_daily WHERE day=?", (day,)).fetchone()
        spent = int(row["spent_micro_usd"]) if row else 0
        return spent + cost <= self.cap_micro_usd

    def reserve(self, operation: str) -> tuple[bool, int | None]:
        cost = COSTS_MICRO_USD[operation]
        day = self._day()
        stamp = _utc_now()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT spent_micro_usd, call_count FROM tikhub_budget_daily WHERE day=?",
                    (day,),
                ).fetchone()
                spent = int(row["spent_micro_usd"]) if row else 0
                calls = int(row["call_count"]) if row else 0
                if spent + cost > self.cap_micro_usd:
                    conn.execute("ROLLBACK")
                    return False, None
                conn.execute(
                    """INSERT INTO tikhub_budget_daily(day, spent_micro_usd, call_count, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(day) DO UPDATE SET
                         spent_micro_usd=excluded.spent_micro_usd,
                         call_count=excluded.call_count,
                         updated_at=excluded.updated_at""",
                    (day, spent + cost, calls + 1, stamp),
                )
                cur = conn.execute(
                    """INSERT INTO tikhub_budget_events(day, created_at, operation, cost_micro_usd, outcome)
                       VALUES (?, ?, ?, ?, 'reserved')""",
                    (day, stamp, operation, cost),
                )
                conn.execute("COMMIT")
                return True, int(cur.lastrowid)
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def record_outcome(self, event_id: int | None, outcome: str, *, refund: bool = False) -> None:
        if event_id is None:
            return
        safe_outcome = re.sub(r"[^a-zA-Z0-9_:-]", "_", str(outcome))[:48] or "unknown"
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if refund:
                    row = conn.execute(
                        "SELECT day, cost_micro_usd, outcome FROM tikhub_budget_events WHERE id=?",
                        (event_id,),
                    ).fetchone()
                    if row and row["outcome"] == "reserved":
                        conn.execute(
                            """UPDATE tikhub_budget_daily
                               SET spent_micro_usd = MAX(0, spent_micro_usd - ?),
                                   call_count = MAX(0, call_count - 1),
                                   updated_at = ?
                               WHERE day = ?""",
                            (int(row["cost_micro_usd"]), _utc_now(), row["day"]),
                        )
                conn.execute("UPDATE tikhub_budget_events SET outcome=? WHERE id=?", (safe_outcome, event_id))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise


class _NoCloseContext:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        return self.conn

    def __exit__(self, *_exc) -> None:
        return None


class _NoProviderRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_requester(method: str, path: str, *, params: dict[str, Any] | None = None,
                       body: dict[str, Any] | None = None, api_key: str, timeout: float) -> tuple[int, dict[str, Any] | None]:
    if path not in ALLOWED_PATHS:
        raise ValueError("仅允许调用白名单已登记的 TikHub 只读端点")
    url = BASE_URL + path
    if params:
        url = url + "?" + urlencode(params, quote_via=quote)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "Weicheng-Hotspot-Collector/1.0",
    }
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=payload, headers=headers, method=method)
    # A single reservation covers one request. A timeout is not proof the provider did not bill.
    try:
        with build_opener(_NoProviderRedirects()).open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            status = int(resp.status)
    except HTTPError as exc:
        with exc:
            try:
                raw = exc.read(65536)
                doc = json.loads(raw.decode("utf-8", errors="replace")) if raw else None
            except (ValueError, OSError):
                doc = None
            return int(exc.code), doc if isinstance(doc, dict) else None
    except (URLError, TimeoutError, OSError):
        return 0, None
    if len(raw) > MAX_RESPONSE_BYTES:
        return status, None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return status, None
    return status, doc if isinstance(doc, dict) else None


def _classify_http_or_envelope(status: int, doc: dict[str, Any] | None) -> tuple[str, str] | None:
    if status == 0:
        return "unavailable", "TIKHUB_NETWORK_ERROR"
    if status == 401:
        return "auth_required", "HTTP_401"
    if status == 402:
        return "budget_exceeded", "UPSTREAM_INSUFFICIENT_BALANCE"
    if status == 403:
        return "access_denied", "HTTP_403"
    if status == 429:
        return "rate_limited", "HTTP_429"
    if 500 <= status <= 599:
        return "unavailable", f"HTTP_{status}"
    if status != 200:
        return "error", f"HTTP_{status}"
    if not isinstance(doc, dict):
        return "invalid_response", "TIKHUB_INVALID_JSON"

    top_code = doc.get("code")
    if top_code is not None and str(top_code) not in {"200", "0"}:
        code_str = str(top_code)
        if code_str == "401":
            return "auth_required", "TIKHUB_401"
        if code_str == "402":
            return "budget_exceeded", "UPSTREAM_INSUFFICIENT_BALANCE"
        if code_str == "403":
            return "access_denied", "TIKHUB_403"
        if code_str == "429":
            return "rate_limited", "TIKHUB_429"
        if re.fullmatch(r"5\d\d", code_str):
            return "unavailable", f"TIKHUB_{code_str}"
        safe = code_str if re.fullmatch(r"[0-9A-Za-z_]{1,32}", code_str) else "REMOTE_ERROR"
        return "error", f"TIKHUB_{safe}"

    inner = doc.get("data")
    if isinstance(inner, dict):
        st = inner.get("status_code")
        if st is not None and str(st) not in {"0", "200", ""}:
            safe = str(st) if re.fullmatch(r"-?\d{1,10}", str(st)) else "UPSTREAM_STATUS"
            return "error", f"DOUYIN_{safe}"
    return None


def _tikhub_call(operation: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None,
                 timeout: float = 20.0, budget: TikHubBudget, api_key: str,
                 requester: Callable[..., tuple[int, dict[str, Any] | None]] | None = None) -> tuple[str, str | None, dict[str, Any] | None]:
    if not api_key:
        return "auth_required", "TIKHUB_KEY_MISSING", None
    method, path = ALLOWED_ENDPOINTS[operation]
    allowed, event_id = budget.reserve(operation)
    if not allowed:
        return "budget_exceeded", "DAILY_BUDGET_CAP_REACHED", None
    call_fn = requester or _default_requester
    status, doc = call_fn(method, path, params=params, body=body, api_key=api_key, timeout=timeout)
    failure = _classify_http_or_envelope(status, doc)
    if failure:
        # 明确被网关 401/402/403 拒签的请求不会产生 TikHub 上游扣费，退回本地预算占额；超时/5xx 仍保守计入。
        unbilled = status in (401, 402, 403)
        budget.record_outcome(event_id, failure[0], refund=unbilled)
        return failure[0], failure[1], None
    budget.record_outcome(event_id, "ok")
    return "ok", None, doc


def tikhub_call_json(
    operation: str,
    *,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    budget_db: str | Path | None = None,
    budget: TikHubBudget | None = None,
    api_key: str | None = None,
    requester: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """跨平台（小红书 / X / Reddit）共用的 TikHub 白名单只读调用入口，统一受每日 ¥0.50 预算账本保护。"""
    if operation not in ALLOWED_ENDPOINTS:
        raise ValueError(f"未登记的 TikHub 操作：{operation}")
    if api_key is None and not is_enabled():
        raise RuntimeError("TikHub 采集开关已关闭或未配置密钥，本次未联网。")
    key = api_key if api_key is not None else _load_api_key()
    ledger = budget or TikHubBudget(budget_db if budget_db is not None else DEFAULT_WORKFLOW_DB)
    state, code, doc = _tikhub_call(
        operation,
        params=params,
        body=body,
        timeout=timeout,
        budget=ledger,
        api_key=key,
        requester=requester,
    )
    if state == "ok" and isinstance(doc, dict):
        return doc
    if state == "budget_exceeded":
        if code == "DAILY_BUDGET_CAP_REACHED":
            cap = ledger.status()["cap_cny"]
            raise RuntimeError(f"今日 TikHub 共用采集预算（上限 ¥{cap:.2f}/天）已用尽，明天 00:00（北京时间）自动恢复。")
        raise RuntimeError("TikHub 账户余额不足或该接口不支持免费额度，请到 user.tikhub.io 核对余额。")
    if state == "auth_required":
        raise RuntimeError("TikHub 密钥未配置或鉴权失败，请检查本机密钥文件。")
    if state == "access_denied":
        raise RuntimeError("TikHub 当前密钥缺少该接口权限或账户受限。")
    if state == "rate_limited":
        raise RuntimeError("TikHub 接口触发频率限流，请稍后再试。")
    raise RuntimeError(f"TikHub 上游暂不可用（{code or state}），请稍后重试。")


def _extract_work(raw: dict[str, Any], default_kind: str = "video") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    item = raw
    for wrapper in ("aweme_info", "aweme_detail", "item_info", "video_info"):
        nested = item.get(wrapper)
        if isinstance(nested, dict):
            item = nested
            break
    vid = _identifier(_field(item, "aweme_id", "item_id", "video_id", "id"))
    if vid is None:
        return None
    aweme_type = item.get("aweme_type")
    images = item.get("images")
    if default_kind == "image-text" or aweme_type == 68 or (isinstance(images, list) and bool(images)):
        kind, path = "image-text", "note"
    else:
        kind, path = "video", "video"
    work: dict[str, Any] = {
        "video_id": vid,
        "kind": kind,
        "url": f"https://www.douyin.com/{path}/{vid}",
        "title": _excerpt(_field(item, "desc", "item_title", "title", "caption", "description")),
    }
    stamp = _published_at(_field(item, "create_time", "publish_time", "published_at"))
    if stamp is not None:
        work["published_at"] = stamp
    return work


def _extract_list(doc: dict[str, Any], list_keys: tuple[str, ...], paging: dict[str, str] | None = None) -> tuple[str, str | None, list[Any]]:
    for obj in _envelopes(doc):
        for key in list_keys:
            rows = obj.get(key)
            if isinstance(rows, list):
                if paging is not None:
                    more = _field(obj, "has_more", "HasMore")
                    if more is not None:
                        paging["more"] = "true" if more in (True, 1, "1", "true", "True") else "false"
                    token = _field(obj, "next_cursor", "cursor", "next_page_token", "NextCursor", "Cursor")
                    if token is not None and re.fullmatch(r"[0-9]{1,25}", str(token)):
                        paging["next"] = str(token)
                return ("ok" if rows else "empty"), None, rows
    # TikHub 在评论数为 0 时有时返回 comments: null 且 has_more: 0，不应误判为协议损坏。
    for obj in _envelopes(doc):
        if any(key in obj and obj.get(key) is None for key in list_keys):
            if paging is not None:
                paging["more"] = "false"
            return "empty", None, []
    return "invalid_response", "TIKHUB_LIST_MISSING", []


def collect_douyin_tikhub(
    keyword: str,
    *,
    limit: int = 5,
    comment_limit: int = 10,
    reply_limit: int = 3,
    comment_pages: int = 1,
    reply_threads: int = 1,
    search_types: tuple[str, ...] = SEARCH_TYPES,
    timeout: float = 20.0,
    publish_time: int | None = None,
    sort_type: int | None = None,
    budget_db: str | Path | None = None,
    budget: TikHubBudget | None = None,
    api_key: str | None = None,
    requester: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
) -> dict[str, Any]:
    """通过 TikHub 只读端点执行受日预算约束的抖音检索、一级评论翻页与楼中楼采样。"""
    direct = parse_work_reference(keyword)
    if direct:
        keyword = direct["url"]
        if publish_time or not comment_limit:
            raise ValueError("原作品链接直接读取评论，请选择不限日期，一级评论上限须大于零")
    elif isinstance(keyword, str) and keyword.strip().lower().startswith(("http:", "https:")):
        raise ValueError("请提供抖音作品的 HTTPS 长链接或作品 ID")
    if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 128 or "\x00" in keyword:
        raise ValueError("keyword must be 1–128 characters")
    _count_arg(limit, "limit", 1, 20)
    _count_arg(comment_limit, "comment_limit", 0, 50)
    _count_arg(reply_limit, "reply_limit", 0, 50)
    _count_arg(comment_pages, "comment_pages", 1, 4)
    _count_arg(reply_threads, "reply_threads", 1, 3)
    research = reply_threads > 1 or comment_pages > 2
    kinds = tuple(dict.fromkeys(search_types))
    if not kinds or any(kind not in SEARCH_TYPES for kind in kinds):
        raise ValueError("unsupported search_types")
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ValueError("timeout must be within (0,120]")
    if publish_time is not None and (type(publish_time) is not int or publish_time not in (0, 1, 7, 180)):
        raise ValueError("publish_time must be 0, 1, 7, or 180")
    if sort_type is not None:
        _count_arg(sort_type, "sort_type", 0, 2)

    keyword = keyword.strip()
    token = _load_api_key() if api_key is None else api_key
    ledger = budget or TikHubBudget(budget_db)
    checks: list[dict[str, Any]] = []
    works: dict[str, dict[str, Any]] = {}
    comments: dict[tuple[str, str], dict[str, Any]] = {}
    stops: list[dict[str, Any]] = []
    authors: set[str] = set()
    author_coverage = 0

    def stopped() -> bool:
        return bool(checks and checks[-1]["state"] in STOP)

    if not direct:
        # 只发起 1 次搜索请求（$0.01）：同时要视频和图文时走综合搜索，避免花双倍搜索费。
        if kinds == ("video",):
            op_key, op_label, content_type, default_kind = "search_video", "search video", "1", "video"
        elif kinds == ("image-text",):
            op_key, op_label, content_type, default_kind = "search_general", "search image-text", "2", "image-text"
        else:
            op_key, op_label, content_type, default_kind = "search_general", "search", "0", "video"

        body = {
            "keyword": keyword,
            "cursor": 0,
            "sort_type": str(sort_type or 0),
            "publish_time": str(publish_time or 0),
            "filter_duration": "0",
            "content_type": content_type,
            "search_id": "",
            "backtrace": "",
        }
        state, code, doc = _tikhub_call(op_key, body=body, timeout=timeout, budget=ledger, api_key=token, requester=requester)
        parsed_works: list[dict[str, Any]] = []
        if state == "ok" and doc is not None:
            list_state, list_code, rows = _extract_list(doc, ("aweme_list", "data", "video_list"))
            if list_state not in SUCCESS:
                state, code = list_state, list_code
            else:
                for row in rows:
                    work = _extract_work(row, default_kind)
                    if work and work["video_id"] not in works:
                        parsed_works.append(work)
                        works[work["video_id"]] = work
                        if len(works) >= limit:
                            break
                state = "ok" if parsed_works else "empty"
                code = None
        checks.append({
            "operation": op_label,
            "state": state,
            "count": len(parsed_works) if state in SUCCESS else None,
            "code": code,
        })
    else:
        works[direct["video_id"]] = direct

    def register(comment: dict[str, Any], row: dict[str, Any]) -> None:
        nonlocal author_coverage
        key = comment["video_id"], comment["comment_id"]
        if key in comments:
            return
        comments[key] = comment
        user = row.get("user")
        if isinstance(user, dict) and (uid := _identifier(user.get("uid"))):
            authors.add(uid)
            author_coverage += 1

    def read_comments(op_key: str, op_label: str, params: dict[str, Any], work: dict[str, Any],
                      reply_parent_id: str | None, cap: int, *, paging: dict[str, str] | None = None, **ids):
        state, code, doc = _tikhub_call(op_key, params=params, timeout=timeout, budget=ledger, api_key=token, requester=requester)
        parsed: list[tuple[dict[str, Any], dict[str, Any]]] = []
        nontext = 0
        if state == "ok" and doc is not None:
            list_state, list_code, raw = _extract_list(
                doc, ("comments", "comment_list", "reply_list", "replies"), paging=paging
            )
            if list_state not in SUCCESS:
                state, code = list_state, list_code
            else:
                for row in raw[:cap]:
                    if isinstance(row, dict):
                        normalized = _comment(row, work, reply_parent_id)
                        if normalized is _NON_TEXT_COMMENT:
                            nontext += 1
                        elif normalized is not None:
                            parsed.append((normalized, row))
                if len(parsed) + nontext != min(len(raw), cap):
                    state = "partial" if parsed or nontext else "invalid_response"
                    code = "UNRECOGNIZED_ROWS"
                else:
                    state = "ok" if (parsed or nontext) else "empty"
                    code = None
        count = len(parsed) if state in SUCCESS or state == "partial" else None
        entry = {"operation": op_label, "state": state, "count": count, "code": code, **ids}
        if nontext:
            entry["nontext_count"] = nontext
        checks.append(entry)
        return parsed

    for work in works.values():
        if not comment_limit or stopped():
            break
        vid = work["video_id"]
        roots: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        seen_text: set[str] = set()
        requested_cursors: set[str] = set()
        stop = {"video_id": vid, "root_stop": "page_budget", "reply_stop": "no_eligible_threads"}
        cursor = "0"

        for page in range(1, comment_pages + 1):
            paging: dict[str, str] = {}
            requested_cursors.add(cursor)
            batch = read_comments(
                "comment_list",
                "comment list",
                {"aweme_id": vid, "cursor": int(cursor), "count": TIKHUB_COMMENT_PAGE_SIZE},
                work,
                None,
                comment_limit,
                paging=paging,
                video_id=vid,
                page=page,
            )
            before = len(seen_text)
            for comment, row in batch:
                if comment["comment_id"] not in roots:
                    roots[comment["comment_id"]] = (comment, row)
                    identity = text_key(comment["text"])
                    if identity:
                        seen_text.add(identity)
            if checks[-1]["state"] not in SUCCESS:
                stop["root_stop"] = checks[-1]["state"]
                break
            if paging.get("more") in ("0", "false"):
                stop["root_stop"] = "source_exhausted"
                break
            if research and page > 1 and before == len(seen_text):
                stop["root_stop"] = "no_new_text"
                break
            if page == comment_pages:
                break
            next_cursor = paging.get("next")
            if next_cursor is None or next_cursor in requested_cursors:
                stop["root_stop"] = "no_next_cursor"
                if paging.get("more") in ("1", "true"):
                    checks[-1].update(state="partial", code="PAGINATION_CURSOR_MISSING_OR_REPEATED")
                break
            cursor = next_cursor

        for comment, row in roots.values():
            register(comment, row)
        if research:
            stops.append(stop)

        skip_replies = stopped() or (research and checks[-1]["state"] in {"access_denied", "api_retired", "budget_exceeded"})
        if not reply_limit or skip_replies:
            stop["reply_stop"] = checks[-1]["state"] if skip_replies else "disabled"
            continue

        if research:
            parents = _research_parents(roots.values(), reply_threads)
        else:
            parent = _reply_parent(roots.values())
            parents = [parent] if parent else []

        for parent in parents:
            replies = read_comments(
                "comment_replies",
                "comment reply-list",
                {"item_id": vid, "comment_id": parent, "cursor": 0, "count": TIKHUB_COMMENT_PAGE_SIZE},
                work,
                parent,
                reply_limit,
                video_id=vid,
                parent_id=parent,
            )
            for reply, reply_row in replies:
                register(reply, reply_row)
            if checks[-1]["state"] not in SUCCESS:
                stop["reply_stop"] = checks[-1]["state"]
                if research or stopped():
                    break
            else:
                stop["reply_stop"] = "thread_budget" if len(parents) == reply_threads else "selected_threads_read"

    if direct and not any(c["state"] in SUCCESS or c.get("count") is not None for c in checks):
        works.clear()
    failures = [c["state"] for c in checks if c["state"] not in SUCCESS]
    if not failures:
        state = "ok" if works else "empty"
    elif works or any(c["state"] in SUCCESS for c in checks):
        state = "partial"
    else:
        state = failures[0]

    return {
        "keyword": keyword,
        "state": state,
        "works": list(works.values()),
        "comments": list(comments.values()),
        "sampled_comment_count": len(comments),
        "distinct_commenters": len(authors) if comments and author_coverage == len(comments) else None,
        "checks": checks,
        "budget": ledger.status(),
        **({"stops": stops} if research else {}),
    }


def fetch_metadata_tikhub(
    ids: list[str],
    *,
    timeout: float = 20.0,
    budget_db: str | Path | None = None,
    budget: TikHubBudget | None = None,
    api_key: str | None = None,
    requester: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
    max_calls: int = 8,
) -> dict[str, Any]:
    """用单作品详情端点（$0.001/次）低成本预检作品标题、日期与评论数，避开高价批量接口。"""
    keys = list(dict.fromkeys(str(v) for v in ids))
    if len(keys) > 20 or any(not re.fullmatch(r"[1-9][0-9]{14,18}", key) or int(key) > 2**63 - 1 for key in keys):
        raise ValueError("Expected up to 20 positive int64 Douyin work IDs.")
    out: dict[str, Any] = {"state": "empty", "works": {}, "missing_ids": keys.copy(), "request_count": 0, "code": None}
    if not keys:
        return out

    token = _load_api_key() if api_key is None else api_key
    ledger = budget or TikHubBudget(budget_db)
    last_error: tuple[str, str | None] | None = None

    for key in keys[:max(1, min(max_calls, len(keys)))]:
        state, code, doc = _tikhub_call(
            "video_detail",
            params={"aweme_id": key},
            timeout=timeout,
            budget=ledger,
            api_key=token,
            requester=requester,
        )
        if state != "budget_exceeded" and code != "TIKHUB_KEY_MISSING":
            out["request_count"] += 1
        if state != "ok" or doc is None:
            last_error = (state, code)
            if state in STOP:
                break
            continue
        detail = None
        for obj in _envelopes(doc):
            if isinstance(obj.get("aweme_detail"), dict):
                detail = obj["aweme_detail"]
                break
            if isinstance(obj.get("aweme_details"), list) and obj["aweme_details"] and isinstance(obj["aweme_details"][0], dict):
                detail = obj["aweme_details"][0]
                break
        if not isinstance(detail, dict):
            continue
        found_id = _identifier(_field(detail, "aweme_id", "item_id", "id"))
        if found_id and found_id != key:
            continue
        stats = detail.get("statistics") if isinstance(detail.get("statistics"), dict) else {}
        raw_count = stats.get("comment_count")
        count = int(raw_count) if re.fullmatch(r"[0-9]{1,18}", str(raw_count)) else None
        out["works"][key] = {
            "title": _excerpt(_field(detail, "desc", "item_title", "title", "caption")),
            "published_at": _published_at(_field(detail, "create_time", "publish_time")),
            "comment_count": count,
        }

    out["missing_ids"] = [key for key in keys if key not in out["works"]]
    if out["works"]:
        out["state"] = "partial" if out["missing_ids"] or last_error else "ok"
        if last_error:
            out["code"] = last_error[1]
    elif last_error:
        out["state"], out["code"] = last_error
    return out

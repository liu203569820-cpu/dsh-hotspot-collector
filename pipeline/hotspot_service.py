"""Local DSH sidecar. A browser and shell clients share the same pipeline run IDs."""
from __future__ import annotations

import argparse
import json
import logging
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from cli import build_parser, cmd_run_scheduled
from douyin_cli import _executable, parse_work_reference
from douyin_discovery import summarize_samples
from douyin_evidence import compact_research
from douyin_tikhub import (
    TikHubBudget,
    combined_budget_summary,
    fetch_metadata_tikhub,
    has_api_key as tikhub_has_key,
    is_enabled as tikhub_enabled,
)
from engine import WorkflowEngine
from hotspot_discovery import discover
from hotspot_cross_sources import sources_router
from hotspot_problem_api import problems_router
from hotspot_problem_store import init_schema, sync_report
from hotspot_public_source import public_router
from hotspot_radar_map import radar_router
from hotspot_topics import topics_router
from hotspot_work_metadata import fetch_metadata
from renderer import render_douyin_leads
from sample_comparison import compare_samples


HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "outputs" / "douyin-archive"
DEFAULT_DB = HERE / "data" / "workflow.sqlite3"
USAGE_GUIDE = HERE.parent / "integrations" / "dsh" / "hotspot-collector" / "lib" / "usage.json"
BOUNDS = {
    "sample": {"works": 3, "comments": 5, "replies": 2, "pages": 1},
    "deep": {"works": 3, "comments": 10, "replies": 3, "pages": 2},
    "research": {"works": 1, "comments": 15, "replies": 4, "pages": 4, "reply_threads": 3},
}
SEARCH_RETIRED = "本次抖音搜索返回 28001056（该接口能力已下线）。可粘贴抖音原作品链接或作品 ID 直接读取评论。"


def now():
    return datetime.now(timezone.utc).isoformat()


def advertised_commands(text):
    part = re.search(r"(?ms)^Available Commands:\s*\n(.*?)(?=^\S|\Z)", text)
    return set(re.findall(r"(?m)^\s{2,}([a-z][a-z0-9-]*)[ \t]+\S", part[1])) if part else set()


class CliCapabilities:
    """Discover commands without reading credentials or delaying DSH's readiness check."""
    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.commands = None
        self.retry_at = 0
        self.get()

    def get(self):
        if tikhub_enabled():
            return {"local_discovery": True, "live_keyword_search": True, "direct_comments": True,
                    "douyin_provider": "tikhub"}
        executable = _executable()
        try:
            stat = Path(executable).stat() if executable else None
        except OSError:
            stat = None
        if stat is None:
            return {"local_discovery": True, "live_keyword_search": False, "direct_comments": False,
                    "douyin_provider": "official"}
        key = (executable, stat.st_size, stat.st_mtime_ns)
        with self.lock:
            if key != self.key or time.monotonic() >= self.retry_at:
                self.key, self.commands, self.retry_at = key, None, float("inf")
                threading.Thread(target=self.probe, args=(key,), daemon=True).start()
            supported = self.commands
        return {"local_discovery": True, "live_keyword_search": "search" in supported if supported is not None else None,
                "direct_comments": "comment" in supported if supported is not None else None,
                "douyin_provider": "official"}

    def probe(self, key):
        commands = set()
        try:
            p = subprocess.run([key[0], "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if p.returncode == 0:
                commands = advertised_commands(p.stdout.decode("utf-8", errors="replace"))
        except (OSError, subprocess.TimeoutExpired):
            pass
        with self.lock:
            if self.key == key:
                self.commands = commands or None
                self.retry_at = float("inf") if commands else time.monotonic() + 30


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    keyword: str
    days: Literal[0, 1, 7, 180] = 0
    mode: Literal["sample", "deep", "research"] = "sample"
    request_id: str | None = None

    @field_validator("keyword")
    @classmethod
    def valid_keyword(cls, value):
        if any(ord(ch) < 32 for ch in value):
            raise ValueError("关键词含控制字符")
        value = " ".join(value.split())
        ref = parse_work_reference(value)
        if ref:
            return ref["url"]
        if re.match(r"(?i)^(?:[a-z][a-z0-9+.-]*://|www\.|v\.douyin\.com/)", value):
            raise ValueError("需要抖音原作品链接，支持 /video/ 或 /note/ 路径。")
        if not 1 <= len(value) <= 80:
            raise ValueError("关键词须为 1 至 80 个字符")
        return value

    @field_validator("request_id")
    @classmethod
    def valid_key(cls, value):
        if value is not None and not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", value):
            raise ValueError("无效的请求标识")
        return value


def read_archive(directory):
    """Only the explicitly accepted live captures; never scan fixtures or sample databases."""
    records = {}
    for filename in ("近7天证件照-快照.json", "PDF签名-快照.json", "uniapp插件-快照.json"):
        path = directory / filename
        if path.is_file():
            snapshot = json.loads(path.read_text("utf-8"))
            records[snapshot["run_id"]] = (snapshot["douyin_discovery"], snapshot["source_health"])
    photo = directory / "证件照压缩200KB-首次实查.json"
    thread = directory / "清晰度反馈-楼中楼.json"
    if photo.is_file() and thread.is_file():
        sample = json.loads(photo.read_text("utf-8"))
        replies = json.loads(thread.read_text("utf-8"))
        sample["comments"].extend(replies["replies"])
        sample["checks"].append({"operation": "comment reply-list", "state": replies["state"],
                                 "count": replies["raw_reply_count"], "code": replies["code"],
                                 "video_id": replies["video_id"], "parent_id": replies["parent_id"]})
        _, report = summarize_samples([sample], {"source_id": "S4-DOUYIN-OFFICIAL", "source_tier": "S4"})
        report.update(observed_at=replies["observed_at"], publish_time=0, sort_type=0,
                      search_types=["video", "image-text"])
        records["real_photo_20261204"] = (report, [])
    return records


def summarize(report):
    queries = report["queries"]
    works = report["works"]
    states = {query["state"] for query in queries}
    if states <= {"ok", "empty"}:
        state = "ok" if works else "empty"
    elif works or states.intersection({"ok", "partial", "empty"}):
        state = "partial"
    else:
        state = "failed"
    keys = {(w["video_id"], c["comment_id"]): bool(c.get("parent_id"))
            for w in works for c in w.get("comments", [])}
    known_counts = state != "failed"
    all_checks = [c for q in queries for c in q.get("checks", [])]
    retired = any(c.get("operation", "").startswith("search ") and str(c.get("code")) == "28001056"
                  for c in all_checks)
    counts_known = {}
    for op in ("comment list", "comment reply-list"):
        checks = [c for c in all_checks if c.get("operation") == op]
        counts_known[op] = known_counts and (not checks or any(c.get("count") is not None for c in checks))
    summary = {"state": state, "observed_at": report["observed_at"],
            "keywords": [q["keyword"] for q in queries],
            "work_count": len(works) if works or all(q.get("work_count") is not None for q in queries) else None,
            "comment_count": sum(not nested for nested in keys.values()) if counts_known["comment list"] else None,
            "reply_count": sum(keys.values()) if counts_known["comment reply-list"] and counts_known["comment list"] else None,
            "days": report.get("publish_time"),
            "sort_type": report.get("sort_type"), "source_id": report.get("source_id")}
    if retired:
        summary["message"] = SEARCH_RETIRED
    return summary


class Problem(Exception):
    def __init__(self, status, code, message, **extra):
        self.status = status
        self.payload = {"error": {"code": code, "message": message}, **extra}


class Runs:
    def __init__(self, db, archive, collect=None, capabilities=None):
        self.db = Path(db).resolve()
        self.archive = read_archive(Path(archive))
        self.collect = collect or self.run_cli
        self.capabilities = capabilities or CliCapabilities().get
        with WorkflowEngine(self.db):
            pass
        with closing(self.connect()) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS hotspot_jobs (
                    run_id TEXT PRIMARY KEY, options TEXT NOT NULL, started TEXT NOT NULL,
                    state TEXT NOT NULL, message TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS hotspot_one_running ON hotspot_jobs(state) WHERE state='running';
                CREATE TABLE IF NOT EXISTS hotspot_requests (
                    request_id TEXT PRIMARY KEY, options TEXT NOT NULL, run_id TEXT NOT NULL
                );
            """)

    def connect(self):
        c = sqlite3.connect(self.db, timeout=5)
        c.row_factory = sqlite3.Row
        return c

    def reconcile(self, conn):
        # Report is persisted by run-scheduled before the worker acknowledges completion.
        conn.execute("""UPDATE hotspot_jobs SET state='finished' WHERE state='running'
                        AND EXISTS (SELECT 1 FROM douyin_discovery d WHERE d.run_id=hotspot_jobs.run_id)""")
        # Long enough for a full deep run with per-call deadlines. Never resubmit a lost request.
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        conn.execute("""UPDATE hotspot_jobs SET state='failed',message='上次采集未交付，可能因服务退出中断。'
                        WHERE state='running' AND julianday(started) < julianday(?)""", (cutoff,))

    def run_cli(self, run_id, options):
        bounds = BOUNDS[options["mode"]]
        provider = "tikhub" if self.capabilities().get("douyin_provider") == "tikhub" else "official"
        argv = ["run-scheduled", "--live", "--allow-network", "--db", str(self.db),
                "--registry", str(HERE / "config" / "sources.registry.json"), "--run-id", run_id,
                "--douyin-provider", provider,
                "--keyword=" + options["keyword"], "--douyin-days", str(options["days"]),
                "--douyin-sort", "2" if options["days"] else "0",
                "--douyin-works", str(bounds["works"]), "--douyin-comments", str(bounds["comments"]),
                "--douyin-replies", str(bounds["replies"]), "--douyin-pages", str(bounds["pages"]),
                "--douyin-reply-threads", str(bounds.get("reply_threads", 1))]
        args = build_parser().parse_args(argv)
        # The engine persists the same report as the CLI. Suppress the CLI console rendering.
        cmd_run_scheduled(args, quiet=True)

    def worker(self, run_id, options):
        try:
            self.collect(run_id, options)
            with closing(self.connect()) as conn, conn:
                row = conn.execute("SELECT report_json FROM douyin_discovery WHERE run_id=?", (run_id,)).fetchone()
                if not row:
                    raise RuntimeError("MissingDiscovery")
                conn.execute("UPDATE hotspot_jobs SET state='finished',message=NULL WHERE run_id=?", (run_id,))
        except (Exception, SystemExit) as exc:
            # Untrusted CLI errors may contain account details, URLs or paths.
            logging.warning("Hotspot collection %s failed (%s)", run_id, type(exc).__name__)
            with closing(self.connect()) as conn, conn:
                conn.execute("UPDATE hotspot_jobs SET state='failed',message=? WHERE run_id=?",
                             ("采集未生成可读报告（" + type(exc).__name__ + "）。", run_id))
            return
        try:
            sync_report(self.db, run_id, json.loads(row["report_json"]), "live")
        except Exception as exc:
            logging.warning("Problem map index pending for run %s (%s)", run_id, type(exc).__name__)

    def start(self, req):
        options = req.model_dump(exclude={"request_id"})
        wire = json.dumps(options, ensure_ascii=False, sort_keys=True)
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self.reconcile(conn)
            prior = conn.execute("SELECT options,run_id FROM hotspot_requests WHERE request_id=?",
                                 (req.request_id,)).fetchone()
            if prior:
                if prior["options"] != wire:
                    raise Problem(409, "REQUEST_CONFLICT", "同一请求号已用于不同条件。")
                return prior["run_id"], True
            active = conn.execute("SELECT run_id,options FROM hotspot_jobs WHERE state='running'").fetchone()
            if active and active["options"] != wire:
                raise Problem(409, "BUSY", "另一批采集正在进行。", active_run_id=active["run_id"])
            if not active:
                direct = parse_work_reference(options["keyword"])
                capabilities = self.capabilities()
                allowed = capabilities["direct_comments" if direct else "live_keyword_search"]
                if allowed is None:
                    raise Problem(503, "CAPABILITIES_PENDING", "正在确认抖音 CLI 能力，请稍后重试。")
                if not allowed and direct:
                    raise Problem(503, "COMMENTS_UNAVAILABLE", "本机官方 CLI 暂未提供读评命令。")
                if not allowed:
                    raise Problem(422, "SEARCH_UNAVAILABLE", "本机官方 CLI 未提供实时关键词搜索。可用 /api/discover 查本地历史，也可在抖音站内搜索后粘贴原作品链接读评。")
                if capabilities.get("douyin_provider") == "tikhub":
                    needed = "comment_list" if direct else "search_video"
                    budget = TikHubBudget(self.db)
                    if not budget.can_afford(needed):
                        info = budget.status()
                        raise Problem(
                            429,
                            "DAILY_BUDGET_EXCEEDED",
                            f"今日 TikHub 预算上限（¥{info['cap_cny']:.2f}）已用尽（约已用 ¥{info['spent_cny_est']:.2f}），明日北京时间 00:00 自动恢复。",
                            budget=info,
                        )
            run_id = active["run_id"] if active else "hot_" + uuid.uuid4().hex
            if not active:
                conn.execute("INSERT INTO hotspot_jobs VALUES (?, ?, ?, 'running', NULL)", (run_id, wire, now()))
            if req.request_id:
                conn.execute("INSERT INTO hotspot_requests VALUES (?,?,?)", (req.request_id, wire, run_id))
        if not active:
            threading.Thread(target=self.worker, args=(run_id, options), daemon=True).start()
        return run_id, bool(active)

    def detail(self, run_id, *, summary_only=False, comparison=False):
        with closing(self.connect()) as conn:
            job = conn.execute("SELECT * FROM hotspot_jobs WHERE run_id=?", (run_id,)).fetchone()
            row = conn.execute("SELECT report_json FROM douyin_discovery WHERE run_id=?", (run_id,)).fetchone()
            health = [] if summary_only else [dict(x) for x in conn.execute("""SELECT source_id,source_tier,fetch_status,raw_count,
                matched_count,diagnostic_note FROM source_health_log WHERE run_id=? ORDER BY id""", (run_id,))]
        report = json.loads(row[0]) if row else None
        if not job and not report and run_id in self.archive:
            report, health = self.archive[run_id]
        if not job and not report:
            raise Problem(404, "RUN_NOT_FOUND", "没有找到该批次。")
        options = json.loads(job["options"]) if job else {}
        run = {"run_id": run_id, "origin": "live" if job else "history", "mode": options.get("mode"),
               "bounds": BOUNDS.get(options.get("mode")), "started_at": job["started"] if job else None,
               "message": job["message"] if job else None}
        if report:
            run.update(summarize(report))
        else:
            run.update(state=job["state"], observed_at=None, keywords=[options["keyword"]], days=options["days"],
                       work_count=None, comment_count=None, reply_count=None)
        if summary_only:
            return run
        result = {"run": run, "discovery": report, "leads": render_douyin_leads(report), "source_health": health}
        if report and run["mode"] == "research":
            result["research"] = compact_research(report)
        if run["message"] == SEARCH_RETIRED:
            result["leads"] = SEARCH_RETIRED + "\n" + result["leads"]
            result["source_health"] = [
                {**health_row, "diagnostic_note": SEARCH_RETIRED}
                if health_row["fetch_status"] == "FETCH_FAILED" else health_row for health_row in health
            ]
        if comparison:
            result["comparison"] = self.comparison(report) if report else {"state": "no_baseline"}
        return result

    def comparison(self, report):
        if not report.get("queries") or not report.get("sampling"):
            return compare_samples(report, ())
        with closing(self.connect()) as conn:
            rows = conn.execute("""SELECT report_json FROM douyin_discovery WHERE
                json_extract(report_json,'$.queries[0].keyword')=?
                AND julianday(json_extract(report_json,'$.observed_at')) < julianday(?)
                ORDER BY julianday(json_extract(report_json,'$.observed_at')) DESC LIMIT 30""",
                (report["queries"][0]["keyword"], report["observed_at"]))
            earlier = [json.loads(row[0]) for row in rows]
        earlier.extend(old for old, _ in self.archive.values())
        return compare_samples(report, earlier)

    def discovery(self, query, limit):
        # Archive and main DB can contain the same run_id. Prefer the engine's stored report.
        reports = {key: report for key, (report, _) in self.archive.items()}
        with closing(self.connect()) as conn:
            rows = conn.execute("""SELECT run_id,report_json FROM douyin_discovery
                ORDER BY julianday(json_extract(report_json,'$.observed_at')) DESC LIMIT 201""").fetchall()
        for row in rows[:200]:
            reports[row["run_id"]] = json.loads(row["report_json"])
        result = discover(list(reports.items()), query, limit)
        result.update(history_truncated=len(rows) > 200, recent_run_limit=200)
        return result

    def list(self, limit=50):
        with closing(self.connect()) as conn, conn:
            self.reconcile(conn)
            ids = [r[0] for r in conn.execute("""SELECT run_id FROM (
                SELECT run_id, started AS ts FROM hotspot_jobs
                UNION ALL SELECT d.run_id, json_extract(d.report_json,'$.observed_at') FROM douyin_discovery d
                WHERE NOT EXISTS(SELECT 1 FROM hotspot_jobs j WHERE d.run_id=j.run_id)
            ) ORDER BY julianday(ts) DESC LIMIT ?""", (limit,))]
        ids = list(dict.fromkeys([*ids, *self.archive]))
        runs = [self.detail(run_id, summary_only=True) for run_id in ids]
        runs.sort(key=lambda r: datetime.fromisoformat(r["observed_at"] or r["started_at"]).timestamp(), reverse=True)
        return {"runs": runs[:limit], "active_run_id": next((r["run_id"] for r in runs if r["state"] == "running"), None)}


def map_databases(db):
    """Keep the existing editable map and never attach it to an unrelated database."""
    db, live_db = Path(db).resolve(), DEFAULT_DB.resolve()
    workspace = live_db.parents[2]
    if db != live_db and not db.is_relative_to((workspace / "outputs").resolve()):
        return db, None
    settings = workspace / "pipeline" / "data" / "problem-map-preview.json"
    if not settings.exists():
        return db, live_db if db == live_db else None
    relative = json.loads(settings.read_text(encoding="utf-8-sig")).get("database")
    if not isinstance(relative, str) or not re.fullmatch(r"outputs/need-map-[a-zA-Z0-9_-]+/trial\.sqlite3", relative):
        raise ValueError("需求地图数据库配置无效。")
    mapped = (workspace / relative).resolve()
    if not mapped.is_relative_to((workspace / "outputs").resolve()) or not mapped.is_file():
        raise ValueError("需求地图数据库路径无效。")
    if db in (live_db, mapped):
        return mapped, live_db
    return db, None


def create_app(db=DEFAULT_DB, archive=ARCHIVE, collect=None, port=18791, capabilities=None, *, preview=False):
    store = Runs(db, archive, collect, capabilities)
    init_schema(store.db)
    app = FastAPI(title="微程热点采集器", version="1.0", docs_url=None, redoc_url=None,
                  description="首次接入请读取 GET /api/usage，查看工具选择、参数示例、联网与写入条件及下一步。")
    app.include_router(public_router(db))
    app.include_router(radar_router(db=db, archive=store.archive))
    def resolve_metadata(ids):
        if store.capabilities().get("douyin_provider") == "tikhub":
            return fetch_metadata_tikhub(ids, budget_db=store.db)
        return fetch_metadata(ids)

    app.include_router(topics_router(store, lambda url, key: RunRequest(keyword=url, mode="research", request_id=key),
                                     metadata=resolve_metadata if collect is None else None))
    map_db, fact_db = map_databases(store.db)
    if map_db != Path(store.db).resolve():
        init_schema(map_db)
    app.include_router(problems_router(map_db, archive, preview=preview, fact_db=fact_db))
    from hotspot_radar import OUT as radar_output
    app.include_router(sources_router(map_db, radar_output if fact_db else Path(db).parent / "hotspot-radar", budget_db=store.db))
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "").lower()
        origin = request.headers.get("origin")
        if host not in hosts or (origin and origin != "http://" + host):
            return JSONResponse({"error": {"code": "LOCAL_ONLY", "message": "仅接受本机同源请求。"}}, status_code=403)
        if request.method == "POST" and request.headers.get("content-type", "").split(";")[0].lower() != "application/json":
            return JSONResponse({"error": {"code": "JSON_REQUIRED", "message": "请使用 JSON 投单。"}}, status_code=415)
        if preview and request.method != "GET" and not request.url.path.startswith("/api/problems/"):
            return JSONResponse({"error": {"code": "PREVIEW_ONLY", "message": "验收副本仅开放需求地图。"}}, status_code=403)
        # The desktop proxy and the standalone workbench must both record an explicit choice.
        if (request.method == "POST" and tikhub_enabled()
                and (request.url.path in {"/api/runs", "/api/topics"} or re.fullmatch(
                    r"/api/problems/sources/(?:xiaohongshu|twitter|reddit)/(?:search|read)", request.url.path))
                and request.headers.get("x-hotspot-cost") != "confirmed"):
            return JSONResponse({"error": {"code": "CONFIRM_COST", "message": "请先确认本次 TikHub 采集费用。"}},
                                status_code=428)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers.append("Link", '</api/usage>; rel="help"')
        return response

    @app.exception_handler(Problem)
    async def problem(_request, exc):
        return JSONResponse(exc.payload, status_code=exc.status)

    @app.get("/api/health")
    def health():
        with closing(store.connect()) as conn:
            conn.execute("SELECT 1 FROM hotspot_jobs LIMIT 1").fetchone()
        caps = {**store.capabilities(), "problem_map": True, "multi_source": True}
        payload = {"ok": True, "service": "hotspot-collector", "version": 1, "usage": "/api/usage",
                   "capabilities": caps, "problem_map_preview": preview}
        if caps.get("douyin_provider") == "tikhub":
            payload["tikhub_budget"] = TikHubBudget(store.db).status()
        return payload

    @app.get("/api/tikhub/budget")
    def tikhub_budget_status():
        return {
            "enabled": store.capabilities().get("douyin_provider") == "tikhub",
            "key_configured": tikhub_has_key(),
            "budget": TikHubBudget(store.db).status(),
        }

    @app.get("/api/budget/summary")
    def budget_summary():
        return combined_budget_summary(store.db)

    @app.get("/api/usage", summary="查看采集器使用方法")
    def usage():
        """只读随插件发布的说明，含调用示例、权限和费用边界、结果的后续用法。"""
        return FileResponse(USAGE_GUIDE, media_type="application/json")

    @app.get("/api/discover")
    def search_local(q: str = "", limit: int = 12):
        if not 1 <= len(q.strip()) <= 80 or not 1 <= limit <= 30:
            raise Problem(422, "INVALID_QUERY", "请输入 1 至 80 个字符的关键词，limit 须为 1 至 30。")
        try:
            return store.discovery(q.strip(), limit)
        except ValueError as exc:
            raise Problem(422, "INVALID_QUERY", str(exc)) from None

    @app.get("/api/runs")
    def list_runs(limit: int = 50):
        if not 1 <= limit <= 100:
            raise Problem(422, "INVALID_LIMIT", "limit 须为 1 至 100。")
        return store.list(limit)

    @app.get("/api/runs/{run_id}")
    def detail(run_id: str):
        return store.detail(run_id, comparison=True)

    @app.get("/api/runs/{run_id}/leads")
    def leads(run_id: str):
        result = store.detail(run_id)
        compact = {"run_id": run_id, "state": result["run"]["state"], "leads": result["leads"]}
        if "research" in result:
            compact["research"] = result["research"]
        return compact

    @app.post("/api/runs")
    async def start(request: Request):
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > 4096:
                raise Problem(413, "TOO_LARGE", "工单超过 4 KB。")
            chunks.extend(chunk)
        try:
            parsed = RunRequest.model_validate_json(bytes(chunks))
        except ValidationError as exc:
            reason = exc.errors(include_url=False, include_input=False, include_context=False)[0]["msg"]
            if reason.startswith("Value error, "):
                reason = reason.removeprefix("Value error, ")
            else:
                reason = "请检查关键词、请求号、模式或时间范围。"
            raise Problem(422, "INVALID_REQUEST", reason) from None
        if parsed.days and parse_work_reference(parsed.keyword):
            raise Problem(422, "WORK_TIME_FILTER", "指定作品按原链接读评论，请把时间范围选为不限。")
        run_id, reused = store.start(parsed)
        run = store.detail(run_id, summary_only=True)
        return JSONResponse({"run": run, "reused": reused}, status_code=202 if run["state"] == "running" else 200)

    assets = HERE / "hotspot_ui"

    @app.get("/")
    def home():
        return FileResponse(assets / "index.html")

    @app.get("/problems")
    def problem_map():
        return FileResponse(assets / "problems.html")

    @app.get("/static/{name}")
    def static(name: str):
        if name not in ("app.js", "app.css", "problems.js", "problems.css", "usage.js", "usage.css"):
            raise Problem(404, "NOT_FOUND", "没有找到该资源。")
        return FileResponse(assets / name)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="微程热点采集本地服务")
    parser.add_argument("--port", type=int, default=18791)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--problem-map-preview", action="store_true")
    args = parser.parse_args()
    if args.problem_map_preview and (args.db.resolve() == DEFAULT_DB.resolve() or not args.db.is_file()):
        parser.error("需求地图验收模式需要已有的独立数据库副本。")
    uvicorn.run(create_app(db=args.db, port=args.port, preview=args.problem_map_preview),
                host="127.0.0.1", port=args.port, proxy_headers=False)

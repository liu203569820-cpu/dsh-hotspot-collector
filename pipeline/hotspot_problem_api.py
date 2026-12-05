"""Local endpoints for browsing and reviewing saved discussion evidence."""
import json
import re
import sqlite3
from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from hotspot_problem_review import ReviewError, apply_change, review_batch
from hotspot_problem_store import detail, overview, sync_reports


Window = Literal["7d", "30d", "all"]


def failure(status, code, message):
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


async def read_command(request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            raise ReviewError(413, "TOO_LARGE", "操作超过 4 KB，请缩小范围后重试。")
        raw.extend(chunk)
    try:
        command = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ReviewError(422, "INVALID_JSON", "请提交有效的 JSON 对象。") from None
    if not isinstance(command, dict):
        raise ReviewError(422, "INVALID_JSON", "请提交有效的 JSON 对象。")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", str(command.get("request_id") or "")):
        raise ReviewError(422, "INVALID_REQUEST_ID", "操作需要一个有效的请求号。")
    return command


def problems_router(db, archive, *, preview=False):
    router = APIRouter(prefix="/api/problems")

    @router.get("")
    def list_problems(window: Window = "7d"):
        return {**overview(db, window=window), "preview": preview}

    @router.get("/review/batch")
    def batch(limit: int = Query(5, ge=1, le=10), reprocess: bool = False, for_model: bool = True,
              cursor: str | None = Query(None, max_length=256),
              platform: Literal["douyin","qqchannel","weibo","zhihu","dcloud","v2ex"] | None = None):
        try:
            return review_batch(db, limit, reprocess=reprocess, for_model=for_model, cursor=cursor, platform=platform)
        except ReviewError as exc:
            return failure(exc.status, exc.code, exc.message)

    @router.get("/{problem_id}")
    def problem_detail(problem_id: str, window: Window = "7d",
                       cursor: str | None = Query(None, pattern=r"^ev_[0-9a-f]{32}$")):
        found = detail(db, problem_id, window=window, cursor=cursor)
        if not found:
            return failure(404, "PROBLEM_NOT_FOUND", "没有找到该问题。")
        return found

    async def apply(request, actor):
        try:
            command = await read_command(request)
            return await run_in_threadpool(apply_change, db, command, actor)
        except ReviewError as exc:
            return failure(exc.status, exc.code, exc.message)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return failure(503, "DB_BUSY", "本机数据库正在写入，请稍后用同一个请求号重试。")

    @router.post("/review/edit")
    async def edit(request: Request):
        return await apply(request, "human")

    @router.post("/review/suggest")
    async def suggest(request: Request):
        return await apply(request, "ai")

    @router.post("/sync")
    async def sync(request: Request):
        try:
            await read_command(request)
            return await run_in_threadpool(sync_reports, db, archive)
        except ReviewError as exc:
            return failure(exc.status, exc.code, exc.message)

    return router

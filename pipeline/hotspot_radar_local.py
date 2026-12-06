"""Calendar evidence from the collector's read-only local stores."""
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hotspot_problem_store import _coverage_checks, _normalized_works, public_excerpt
from hotspot_radar_feed import feed_observations


PROJECT = Path(__file__).resolve().parents[1]
MAIN_DB = PROJECT / "pipeline/data/workflow.sqlite3"
PREVIEW_CONFIG = MAIN_DB.with_name("problem-map-preview.json")
BEIJING = timezone(timedelta(hours=8))


def _paths(db):
    path = Path(db).resolve()
    paths = {path}
    try:
        relative = json.loads(PREVIEW_CONFIG.read_text(encoding="utf-8-sig"))["database"]
        if isinstance(relative, str) and re.fullmatch(r"outputs/need-map-[\w-]+/trial\.sqlite3", relative):
            preview = (PROJECT / relative).resolve()
            if preview.is_relative_to((PROJECT / "outputs").resolve()) and path in {preview, MAIN_DB}:
                paths.update([preview, MAIN_DB])
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return sorted(p for p in paths if p.is_file())


def _observed_day(stamp):
    try:
        value = datetime.fromisoformat(stamp)
        if value.tzinfo:
            return value.astimezone(BEIJING).date().isoformat()
    except (TypeError, ValueError):
        pass
    return None


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


_DOUYIN_STAMP = "CASE WHEN json_valid(report_json) THEN json_extract(report_json, '$.observed_at') END"


def list_local_days(db, archive=None):
    days = set()
    for path in _paths(db):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            tables = _tables(conn)
            if "need_run" in tables:
                days.update(_observed_day(row[0]) for row in conn.execute(
                    "SELECT DISTINCT observed_at FROM need_run WHERE origin IN ('history','live','external')"))
            if "douyin_discovery" in tables:
                days.update(_observed_day(row[0]) for row in conn.execute(f"SELECT DISTINCT {_DOUYIN_STAMP} FROM douyin_discovery"))
            days.update(day for day, _, _ in feed_observations(conn))
    days.update(_observed_day(report.get("observed_at")) for report, _ in (archive or {}).values())
    days.discard(None)
    return days


def _bucket(day):
    return {"date":day, "status":"complete", "items":[], "leads":[], "sources":[], "issues":[]}


def _add_douyin(data, reports, first, last):
    day = _observed_day(data.get("observed_at"))
    if not day or not first <= day <= last:
        return
    report = reports.setdefault(day, _bucket(day))
    works, _ = _normalized_works(data)
    checks = _coverage_checks(data)
    states = {q.get("state") for q in data.get("queries", [])}
    had_evidence = False
    for wid, (url, title, _, _, rows) in works.items():
        comments = [{"id":cid, "text":public_excerpt(text), "parent_id":parent}
                    for cid, (text,parent) in rows.items()]
        item = {"platform":"douyin", "id":wid, "title":public_excerpt(title) or wid, "url":url,
                "observed_at":data["observed_at"], "scene":"关键词采集", "kind":"作品检索"}
        if comments:
            item.update(comments=comments, details_method="原评论与楼中楼")
            report["items"].append(item)
            had_evidence = True
        else:
            report["leads"].append(item)
    if had_evidence:
        status = "ok"
    elif any(checks.values()) or works:
        status = "metadata_only"
    else:
        status = "empty" if states and states <= {"ok", "empty"} else "unavailable"
    report["sources"].append({"platform":"douyin","status":status})
    if states - {"ok", "empty"}:
        report["issues"].append({"platform":"douyin","status":"partial","message":"部分检索或读评未取得完整结果。"})


def _add_normalized(conn, reports, first, last):
    # Read the comment version seen by the original run, including parent replies.
    # The latest version in need_comment can belong to a different day.
    query = """
        WITH runs AS (
            SELECT run_id, observed_at, origin FROM need_run
            WHERE origin IN ('external','history','live') AND date(observed_at,'+8 hours') BETWEEN ? AND ?
        ), comments AS (
            SELECT s.run_id,c.platform,c.work_id,c.comment_id,s.text,s.parent_id
            FROM runs r JOIN need_comment_seen s ON s.run_id=r.run_id
            JOIN need_comment c ON c.evidence_id=s.evidence_id
        )
        SELECT r.run_id,r.observed_at,r.origin,w.platform,w.work_id,w.work_url,w.title,
               ws.attempted,ws.success,c.comment_id,c.text,c.parent_id
        FROM runs r JOIN need_work_seen ws ON ws.run_id=r.run_id
        JOIN need_work w ON w.platform=ws.platform AND w.work_id=ws.work_id
        LEFT JOIN comments c ON c.run_id=r.run_id AND c.platform=w.platform AND c.work_id=w.work_id
        ORDER BY r.observed_at,r.run_id,w.platform,w.work_id,c.comment_id
    """
    items = {}
    for row in conn.execute(query, (first,last)):
        day = _observed_day(row["observed_at"])
        if not day:
            continue
        key = (day,row["run_id"],row["platform"],row["work_id"])
        if key not in items:
            items[key] = ({"id":row["work_id"], "platform":row["platform"], "url":row["work_url"],
                           "title":public_excerpt(row["title"]) or row["work_id"], "observed_at":row["observed_at"],
                           "scene":"原帖回查" if row["origin"] == "external" else "关键词采集",
                           "kind":"采集器原帖记录", "comments":[]}, bool(row["success"]), bool(row["attempted"]))
        if row["text"] and row["comment_id"]:
            items[key][0]["comments"].append({"id":row["comment_id"],"parent_id":row["parent_id"],
                                             "text":public_excerpt(row["text"])})
    for (day, _, platform, _), (item, success, attempted) in items.items():
        r = reports.setdefault(day, _bucket(day))
        if item["comments"]:
            item["details_method"] = "查看原评论或回复"
            r["items"].append(item)
            status = "ok"
        else:
            r["leads"].append(item)
            status = "unavailable" if attempted and not success else "metadata_only"
        r["sources"].append({"platform":platform,"status":status})


def load_local_reports(db, start, end, archive=None):
    first, last = start.isoformat(), end.isoformat()
    reports = {}
    for path in _paths(db):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            tables = _tables(conn)
            if {"need_run","need_work_seen","need_work","need_comment_seen","need_comment"} <= tables:
                _add_normalized(conn, reports, first, last)
            if "douyin_discovery" in tables:
                query = f"SELECT report_json FROM douyin_discovery WHERE date({_DOUYIN_STAMP},'+8 hours') BETWEEN ? AND ?"
                for (raw,) in conn.execute(query, (first, last)):
                    _add_douyin(json.loads(raw), reports, first, last)
            for day, platform, leads in feed_observations(conn, start, end):
                r = reports.setdefault(day, _bucket(day))
                r["leads"].extend(leads)
                r["sources"].append({"platform":platform, "status":"metadata_only" if leads else "empty"})
    for data, _ in (archive or {}).values():
        _add_douyin(data, reports, first, last)
    for r in reports.values():
        states = defaultdict(set)
        for s in r["sources"]:
            states[s["platform"]].add(s["status"])
        r["sources"] = []
        for p, observed in states.items():
            state = ("ok" if "ok" in observed else "metadata_only" if "metadata_only" in observed
                     else "empty" if "empty" in observed else "unavailable")
            r["sources"].append({"platform":p,"status":state})
            if "unavailable" in observed and len(observed) > 1:
                r["issues"].append({"platform":p,"status":"partial","message":"部分采集未取得正文或评论。"})
        if r["issues"] or any(s["status"] == "unavailable" for s in r["sources"]):
            r["status"] = "partial"
    return reports

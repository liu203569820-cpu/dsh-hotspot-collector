"""Evidence, attribution and observation counts for the local needs map."""

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from douyin_cli import _excerpt


LOCAL_TZ = timezone(timedelta(hours=8))
TERMINAL_REVIEW = {"processed", "no_issue", "human_no_issue"}
PLATFORM = "douyin"
SCHEMA = """
CREATE TABLE IF NOT EXISTS need_meta (
    key TEXT PRIMARY KEY, value INTEGER NOT NULL
);
INSERT OR IGNORE INTO need_meta VALUES ('schema_version', 1), ('source_revision', 0);
CREATE TABLE IF NOT EXISTS need_work (
    platform TEXT NOT NULL, work_id TEXT NOT NULL, work_url TEXT NOT NULL, title TEXT NOT NULL,
    author_key TEXT, author_source TEXT, PRIMARY KEY (platform, work_id)
);
CREATE TABLE IF NOT EXISTS need_comment (
    evidence_id TEXT PRIMARY KEY, platform TEXT NOT NULL, work_id TEXT NOT NULL,
    comment_id TEXT NOT NULL, parent_id TEXT, text TEXT NOT NULL,
    first_seen TEXT, last_seen TEXT, version TEXT NOT NULL,
    UNIQUE (platform, work_id, comment_id),
    FOREIGN KEY (platform, work_id) REFERENCES need_work(platform, work_id)
);
CREATE INDEX IF NOT EXISTS need_comment_parent ON need_comment(platform, work_id, parent_id);
CREATE INDEX IF NOT EXISTS need_comment_first_seen ON need_comment(first_seen);
CREATE TABLE IF NOT EXISTS need_credit (
    evidence_id TEXT PRIMARY KEY REFERENCES need_comment(evidence_id),
    comment_url TEXT NOT NULL, attribution TEXT NOT NULL, license TEXT NOT NULL, license_url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS need_run (
    run_id TEXT PRIMARY KEY, origin TEXT NOT NULL, report_hash TEXT NOT NULL, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS need_work_seen (
    run_id TEXT REFERENCES need_run(run_id) ON DELETE CASCADE, platform TEXT NOT NULL, work_id TEXT NOT NULL,
    attempted INTEGER NOT NULL, success INTEGER NOT NULL, has_text INTEGER NOT NULL,
    PRIMARY KEY (run_id, platform, work_id),
    FOREIGN KEY (platform, work_id) REFERENCES need_work(platform, work_id)
);
CREATE TABLE IF NOT EXISTS need_comment_seen (
    run_id TEXT REFERENCES need_run(run_id) ON DELETE CASCADE,
    evidence_id TEXT REFERENCES need_comment(evidence_id), text TEXT NOT NULL, parent_id TEXT,
    PRIMARY KEY (run_id, evidence_id)
);
CREATE INDEX IF NOT EXISTS need_comment_observations ON need_comment_seen(evidence_id);
CREATE TABLE IF NOT EXISTS need_problem (
    problem_id TEXT PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '', exclusion TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unverified', status_note TEXT NOT NULL DEFAULT '',
    queue_position INTEGER, queue_reason TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1, merged_into TEXT REFERENCES need_problem(problem_id)
);
CREATE TABLE IF NOT EXISTS need_assignment (
    evidence_id TEXT REFERENCES need_comment(evidence_id),
    problem_id TEXT REFERENCES need_problem(problem_id),
    role TEXT NOT NULL CHECK(role IN ('mention','context','excluded')),
    assigned_by TEXT NOT NULL CHECK(assigned_by IN ('ai','human')),
    quote TEXT NOT NULL DEFAULT '', fields_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (evidence_id, problem_id)
);
CREATE TABLE IF NOT EXISTS need_rule_problem (
    rule_key TEXT PRIMARY KEY, problem_id TEXT NOT NULL REFERENCES need_problem(problem_id)
);
CREATE INDEX IF NOT EXISTS need_assignment_problem ON need_assignment(problem_id, evidence_id);
CREATE TABLE IF NOT EXISTS need_review (
    evidence_id TEXT PRIMARY KEY REFERENCES need_comment(evidence_id),
    state TEXT, fingerprint TEXT, model_version TEXT, prompt_version TEXT
);
CREATE TABLE IF NOT EXISTS need_change (
    actor TEXT NOT NULL, request_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
    result_json TEXT NOT NULL, change_json TEXT NOT NULL DEFAULT '{}', PRIMARY KEY (actor, request_id)
);
"""


def connect(db):
    conn = sqlite3.connect(db, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_schema(db):
    with closing(connect(db)) as conn:
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")


def _digest(value):
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _date(raw):
    if not isinstance(raw, str):
        raise ValueError("缺少采集时间。")
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("采集时间缺少时区。")
    return value.astimezone(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _id(value):
    if isinstance(value, (str, int)) and re.fullmatch(r"[1-9][0-9]{0,24}", str(value)):
        return str(value)
    return None


def public_excerpt(value):
    text = _excerpt(value)
    return re.sub(r"(?<![A-Za-z0-9])(?:[1-9][0-9]{16}[0-9Xx]|[1-9][0-9]{14})(?![A-Za-z0-9])",
                  "[已略]", text)


def _normalized_works(report):
    if not isinstance(report.get("works"), list):
        raise ValueError("采集报告缺少作品列表。")
    valid, missing = {}, 0
    for raw in report["works"]:
        vid = _id(raw.get("video_id")) if isinstance(raw, dict) else None
        if not vid:
            missing += 1
            continue
        prefix = "note" if raw.get("kind") == "image-text" or raw.get("url") == f"https://www.douyin.com/note/{vid}" else "video"
        author = raw.get("author_key")
        source = raw.get("author_source")
        if not isinstance(author, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", author) or not isinstance(source, str) or not source:
            author = source = None
        item = valid.setdefault(vid, (f"https://www.douyin.com/{prefix}/{vid}", str(raw.get("title") or "")[:240],
                                      author, source, {}))
        for row in raw.get("comments") or []:
            cid = _id(row.get("comment_id")) if isinstance(row, dict) else None
            if not cid or not isinstance(row.get("text"), str) or not row["text"].strip():
                missing += 1
                continue
            item[4].setdefault(cid, (row["text"][:240], _id(row.get("parent_id"))))
    return valid, missing


def _coverage_checks(report):
    checked = {}
    for query in report.get("queries", ()):
        for check in query.get("checks", ()):
            vid = _id(check.get("video_id"))
            if not vid or check.get("operation") != "comment list" or check.get("state") == "not_run":
                continue
            checked[vid] = checked.get(vid, False) or check.get("state") in {"ok", "empty"}
    return checked


def _update_work_evidence(conn, platform, work_id):
    rows = conn.execute(
        """SELECT c.evidence_id,c.comment_id,s.text,s.parent_id,r.observed_at,r.run_id
           FROM need_comment c JOIN need_comment_seen s USING(evidence_id) JOIN need_run r USING(run_id)
           WHERE c.platform=? AND c.work_id=?
           ORDER BY r.observed_at,r.run_id""", (platform, work_id))
    first_seen, latest = {}, {}
    for row in rows:
        first_seen.setdefault(row["evidence_id"], row["observed_at"])
        latest[row["comment_id"]] = row
    children = defaultdict(list)
    for row in latest.values():
        if row["parent_id"]:
            children[row["parent_id"]].append((row["comment_id"], row["text"]))
    conn.execute("UPDATE need_comment SET first_seen=NULL,last_seen=NULL WHERE platform=? AND work_id=?",
                 (platform, work_id))
    for cid, row in latest.items():
        parent = latest.get(row["parent_id"])
        version = _digest([row["text"], row["parent_id"], parent["text"] if parent else None,
                           sorted(children[cid])])
        conn.execute("""UPDATE need_comment SET text=?,parent_id=?,first_seen=?,last_seen=?,version=?
                       WHERE evidence_id=?""",
                     (row["text"], row["parent_id"], first_seen[row["evidence_id"]], row["observed_at"],
                      version, row["evidence_id"]))


def _write_observations(db, platform, run_id, origin, observed, report_hash, works, checked, missing):
    conflicts = 0
    new_comments = 0
    with closing(connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        prior = conn.execute("SELECT origin,report_hash FROM need_run WHERE run_id=?", (run_id,)).fetchone()
        if prior and tuple(prior) == (origin, report_hash):
            return {"state": "skipped", "works": len(works), "missing": missing, "author_conflicts": 0,
                    "new_comments": 0}
        affected = {tuple(row) for row in conn.execute(
            "SELECT platform,work_id FROM need_work_seen WHERE run_id=?", (run_id,))}
        if any(source != platform for source, _ in affected):
            raise ValueError("采样批次与已有来源冲突。")
        conn.execute("DELETE FROM need_run WHERE run_id=?", (run_id,))
        conn.execute("INSERT INTO need_run VALUES (?,?,?,?)", (run_id, origin, report_hash, observed))
        for vid, (url, title, author, author_source, comments) in works.items():
            prior_author = conn.execute("SELECT author_key FROM need_work WHERE platform=? AND work_id=?",
                                        (platform, vid)).fetchone()
            if prior_author and prior_author[0] and author and prior_author[0] != author:
                conflicts += 1
            conn.execute("""INSERT INTO need_work VALUES (?,?,?,?,?,?) ON CONFLICT(platform,work_id) DO UPDATE SET
                            work_url=CASE WHEN excluded.title='' THEN need_work.work_url ELSE excluded.work_url END,
                            title=COALESCE(NULLIF(excluded.title,''),need_work.title),
                            author_key=COALESCE(need_work.author_key,excluded.author_key),
                            author_source=COALESCE(need_work.author_source,excluded.author_source)""",
                         (platform, vid, url, title, author, author_source))
            conn.execute("INSERT INTO need_work_seen VALUES (?,?,?,?,?,?)",
                         (run_id, platform, vid, vid in checked, checked.get(vid, False), bool(comments)))
            affected.add((platform, vid))
            for cid, (body, parent) in comments.items():
                eid = "ev_" + _digest([platform, vid, cid])[:32]
                inserted = conn.execute(
                    """INSERT INTO need_comment(evidence_id,platform,work_id,comment_id,parent_id,text,version)
                       VALUES (?,?,?,?,?,?,'') ON CONFLICT(evidence_id) DO NOTHING""",
                    (eid, platform, vid, cid, parent, body))
                new_comments += inserted.rowcount
                conn.execute("INSERT INTO need_comment_seen VALUES (?,?,?,?)", (run_id, eid, body, parent))
        for source, vid in affected:
            _update_work_evidence(conn, source, vid)
        conn.execute("UPDATE need_meta SET value=value+1 WHERE key='source_revision'")
    return {"state": "processed", "works": len(works), "missing": missing, "author_conflicts": conflicts,
            "new_comments": new_comments}


def sync_report(db, run_id, report, origin):
    observed = _stamp(_date(report.get("observed_at")))
    works, missing = _normalized_works(report)
    checked = _coverage_checks(report)
    work_count = len(works)
    for vid in checked.keys() - works.keys():
        works[vid] = (f"https://www.douyin.com/video/{vid}", "", None, None, {})
    result = _write_observations(db, PLATFORM, run_id, origin, observed, _digest(report), works, checked, missing)
    return dict(result, works=work_count)


def _source_id(value):
    if type(value) not in (str, int):
        return None
    value = str(value)
    return value if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:+=-]{0,255}", value) else None


def _external_url(platform, work_id, url):
    """Accept only the originating provider's public permalink for this item."""
    if not isinstance(url, str):
        return None
    if platform == "qqchannel":
        return url if re.fullmatch(r"https://pd\.qq\.com/s/[A-Za-z0-9_-]+", url) else None
    if platform == "bilibili":
        canonical = f"https://www.bilibili.com/video/{work_id}" if re.fullmatch(r"BV[A-Za-z0-9]{10}", work_id) else ""
    elif platform == "xiaohongshu":
        canonical = f"https://www.xiaohongshu.com/explore/{work_id}" if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", work_id) else ""
    elif platform == "twitter":
        canonical = f"https://x.com/i/status/{work_id}" if re.fullmatch(r"[1-9][0-9]{0,24}", work_id) else ""
    elif platform == "reddit":
        canonical = f"https://www.reddit.com/comments/{work_id}" if re.fullmatch(r"[a-z0-9]{4,16}", work_id) else ""
    elif platform == "zhihu":
        match = re.fullmatch(r"(q|a|p):([1-9][0-9]*)(?::([1-9][0-9]*))?", work_id)
        if not match:
            return None
        kind, number, reply = match.groups()
        if reply:
            canonical = f"https://www.zhihu.com/question/{number}/answer/{reply}" if kind == "a" else ""
        else:
            base = {"q": "www.zhihu.com/question", "a": "www.zhihu.com/answer", "p": "zhuanlan.zhihu.com/p"}[kind]
            canonical = f"https://{base}/{number}"
    else:
        base = {"weibo": "m.weibo.cn/detail", "v2ex": "www.v2ex.com/t", "dcloud": "github.com/dcloudio/uni-app/issues"}
        if platform not in base or not re.fullmatch(r"[1-9][0-9]*", work_id):
            return None
        canonical = f"https://{base[platform]}/{work_id}"
    return canonical if canonical and url == canonical else None


def ingest_external(db, platform, post, comments, *, observed_at=None):
    """Import one successful read into the SQLite file at db; an empty read adds coverage only."""
    if not isinstance(post, dict) or not isinstance(comments, list):
        raise ValueError("来源须提供原帖和本次读取的评论列表。")
    wid = _source_id(post.get("id"))
    url = _external_url(platform, wid, post.get("url")) if wid and isinstance(platform, str) else None
    if not url:
        raise ValueError("原帖缺少可核对的平台编号或官方链接。")
    if observed_at is None:
        observed_at = datetime.now(timezone.utc).isoformat()
    observed = _stamp(_date(observed_at))
    rows, missing = {}, 0
    for row in comments:
        cid = _source_id(row.get("id")) if isinstance(row, dict) else None
        text = public_excerpt(row.get("text")) if cid else ""
        if not text:
            missing += 1
            continue
        parent = _source_id(row.get("parent_id"))
        rows.setdefault(cid, (text, parent if parent != cid else None))
    if missing and not rows:
        raise ValueError("已返回的记录中没有可回查的评论编号与正文。")
    author = _source_id(post.get("author_key"))
    works = {wid: (url, public_excerpt(post.get("title")), author, "official" if author else None, rows)}
    signature = _digest(works)
    run_id = "ext_" + _digest([platform, wid, observed, signature])[:32]
    init_schema(db)
    result = _write_observations(db, platform, run_id, "external", observed, signature, works, {wid: True}, missing)
    return dict(result, accepted=len(rows), run_id=run_id)


def sync_reports(db, archive_dir, cursor=None, limit=None):
    from hotspot_service import read_archive

    cursor = cursor or ""
    with closing(connect(db)) as conn:
        live = {row["run_id"]: row["report_json"] for row in conn.execute(
            "SELECT run_id,report_json FROM douyin_discovery WHERE run_id>?", (cursor,))}
    archive = read_archive(Path(archive_dir))
    batch_ids = sorted(key for key in live.keys() | archive.keys() if key > cursor)
    keys = batch_ids if limit is None else batch_ids[:limit]
    result = dict(processed=0, skipped=0, failed=0, changed=0, missing=0, author_conflicts=0,
                  failures=[], next_cursor=keys[-1] if len(keys) < len(batch_ids) else None)
    for run_id in keys:
        try:
            if run_id in live:
                report, origin = json.loads(live[run_id]), "live"
            else:
                report, origin = archive[run_id][0], "history"
            summary = sync_report(db, run_id, report, origin)
        except (AttributeError, KeyError, TypeError, ValueError):
            result["failed"] += 1
            result["failures"].append(run_id)
            continue
        result[summary["state"]] += 1
        result["missing"] += summary["missing"]
        result["author_conflicts"] += summary["author_conflicts"]
    result["changed"] = result["processed"]
    return result


def _range(window, now_utc):
    now_utc = now_utc or datetime.now(timezone.utc)
    local_day = now_utc.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    days = {"7d": 7, "30d": 30, "all": None}[window]
    return (_stamp(local_day - timedelta(days=days - 1)) if days else None,
            _stamp(local_day + timedelta(days=1)) if days else None, _stamp(now_utc))


def _canonical(problems, problem_id):
    original = problems.get(problem_id)
    visited = set()
    while original and original["merged_into"]:
        if problem_id in visited:
            raise ValueError("问题合并关系存在循环。")
        visited.add(problem_id)
        problem_id = original["merged_into"]
        original = problems.get(problem_id)
    return problem_id if original else None


def resolve_problem(conn, problem_id):
    problems = {item["problem_id"]: item for item in conn.execute("SELECT problem_id,merged_into FROM need_problem")}
    return _canonical(problems, problem_id)


def _window_clause(column):
    return f"{column} IS NOT NULL AND (? IS NULL OR {column} >= ?) AND {column} <= ?"


def _snapshot(conn, start, as_of):
    bounds = (start, start, as_of)
    rows = conn.execute(
        """SELECT w.*,r.observed_at FROM need_work_seen w JOIN need_run r USING(run_id) WHERE """
        + _window_clause("r.observed_at"), bounds)
    lists = {key: set() for key in ("attempted_works", "successful_works", "text_works", "known_works", "sample_days")}
    for row in rows:
        key = row["platform"], row["work_id"]
        lists["known_works"].add(key)
        for flag, group in (("attempted", "attempted_works"), ("success", "successful_works"), ("has_text", "text_works")):
            if row[flag]:
                lists[group].add(key)
        if row["attempted"] or row["has_text"]:
            lists["sample_days"].add(_date(row["observed_at"]).astimezone(LOCAL_TZ).date())
    coverage = {key: len(value) for key, value in lists.items()}
    evidence = {row["evidence_id"]: row for row in conn.execute(
        """SELECT c.*,w.author_key,w.work_url,w.title AS work_title,rv.state,rv.fingerprint,rv.model_version,
                  credit.comment_url,credit.attribution,credit.license,credit.license_url,
                  (SELECT s.run_id FROM need_comment_seen s JOIN need_run r USING(run_id)
                   WHERE s.evidence_id=c.evidence_id ORDER BY r.observed_at,r.run_id LIMIT 1) AS run_id
           FROM need_comment c JOIN need_work w USING(platform,work_id)
           LEFT JOIN need_review rv USING(evidence_id) LEFT JOIN need_credit credit USING(evidence_id)
           WHERE """ + _window_clause("c.first_seen"), bounds)}
    coverage["distinct_comments"] = len(evidence)
    pending = sum(row["state"] not in TERMINAL_REVIEW or row["fingerprint"] != row["version"] for row in evidence.values())
    problems = {row["problem_id"]: row for row in conn.execute("SELECT * FROM need_problem")}
    canonical_ids = {pid: _canonical(problems, pid) for pid in problems}
    grouped = defaultdict(dict)
    for row in conn.execute("SELECT * FROM need_assignment"):
        eid, pid = row["evidence_id"], row["problem_id"]
        if eid not in evidence or not canonical_ids[pid] or row["role"] == "excluded":
            continue
        direct = grouped[canonical_ids[pid]].get(eid)
        if not direct or (row["role"] == "mention" and direct["role"] != "mention"):
            grouped[canonical_ids[pid]][eid] = row
    return coverage, pending, evidence, problems, canonical_ids, grouped


def _issue(row, group, evidence):
    mentions = [evidence[eid] for eid, assignment in group.items() if assignment["role"] == "mention"]
    known = {(item["platform"], item["author_key"]) for item in mentions if item["author_key"]}
    unknown = {(item["platform"], item["work_id"]) for item in mentions if not item["author_key"]}
    data = {key: row[key] for key in ("title", "category", "description", "exclusion", "status", "status_note",
                                     "version", "queue_position", "queue_reason")}
    return {**data, "id": row["problem_id"], "mention_count": len(mentions),
            "automatic_mention_count": sum(_method(group[item["evidence_id"]], item) == "rule" for item in mentions),
            "work_count": len({(item["platform"], item["work_id"]) for item in mentions}),
            "known_author_count": len(known) if known else None, "unknown_author_work_count": len(unknown)}


def _revision(conn):
    imported = conn.execute("SELECT value FROM need_meta WHERE key='source_revision'").fetchone()[0]
    edited = conn.execute("SELECT COUNT(*) FROM need_change").fetchone()[0]
    return f"{imported}.{edited}"


def _method(assignment, item):
    if assignment["assigned_by"] == "ai" and (item["model_version"] or "").startswith("local-demand-rules-"):
        return "rule"
    return assignment["assigned_by"]


def overview(db, window="7d", now_utc=None):
    start, end, as_of = _range(window, now_utc)
    with closing(connect(db)) as conn:
        conn.execute("BEGIN")
        coverage, pending, evidence, problems, canonical, groups = _snapshot(conn, start, as_of)
        issues = [_issue(problems[pid], group, evidence) for pid, group in groups.items()
                  if any(row["role"] == "mention" for row in group.values())]
        issues.sort(key=lambda row: (-row["mention_count"], -row["work_count"], -(row["known_author_count"] or 0), row["id"]))
        leading = issues[0]["mention_count"] if issues else 0
        leaders = [row["id"] for row in issues if row["mention_count"] == leading]
        mentioned = {eid for group in groups.values() for eid, link in group.items() if link["role"] == "mention"}
        # Count evidence once per platform even if one comment mentions two needs.
        sources = {}
        for eid, item in evidence.items():
            counts = sources.setdefault(item["platform"], {"distinct_comments":0, "mentioned_comments":0})
            counts["distinct_comments"] += 1
            if eid in mentioned:
                counts["mentioned_comments"] += 1
        coverage["by_platform"] = sources
        auto = {eid for group in groups.values() for eid, link in group.items()
                if link["role"] == "mention" and _method(link, evidence[eid]) == "rule"}
        summary = {"ranked_issues":len(issues), "mentioned_comments":len(mentioned), "automatic_mentions":len(auto),
                   "leading_mentions":leading, "leader_ids":leaders, "leader_count":len(leaders)}
        queue = [{"id": pid, "title": row["title"], "position": row["queue_position"], "reason": row["queue_reason"]}
                 for pid, row in problems.items() if canonical[pid] == pid and row["queue_position"] is not None]
        queue.sort(key=lambda row: (row["position"], row["id"]))
        return {"snapshot_revision": _revision(conn), "window": window, "start_at": start, "end_at": end,
                "as_of": as_of, "coverage": coverage, "unassigned_count": pending, "issues": issues, "queue": queue,
                "summary":summary}


def detail(db, problem_id, window="7d", cursor=None, now_utc=None):
    start, _, as_of = _range(window, now_utc)
    with closing(connect(db)) as conn:
        conn.execute("BEGIN")
        _, _, evidence, problems, canonical, groups = _snapshot(conn, start, as_of)
        target = canonical.get(problem_id)
        if not target:
            return None
        group = groups.get(target, {})
        keys = sorted(eid for eid in group if not cursor or eid > cursor)
        records = []
        for eid in keys[:20]:
            item, assignment = evidence[eid], group[eid]
            public_columns = ("evidence_id", "comment_id", "parent_id", "text", "first_seen")
            context = conn.execute(
                """SELECT evidence_id,comment_id,parent_id,text,first_seen FROM need_comment
                   WHERE platform=? AND work_id=? AND first_seen <= ?
                     AND (comment_id=? OR parent_id=?) ORDER BY first_seen,comment_id""",
                (item["platform"], item["work_id"], as_of, item["parent_id"], item["comment_id"]))
            parent, replies = None, []
            for row in context:
                record = dict(row)
                if row["comment_id"] == item["parent_id"]:
                    parent = record
                else:
                    replies.append(record)
            record = {key: item[key] for key in (*public_columns, "version", "run_id", "platform", "work_id", "work_url", "work_title")}
            record.update({key: assignment[key] for key in ("role", "assigned_by", "quote")})
            record["assignment_method"] = _method(assignment, item)
            if item["comment_url"]:
                record.update({key:item[key] for key in ("comment_url","attribution","license","license_url")})
            record.update(parent=parent, replies=replies, fields=json.loads(assignment["fields_json"]))
            records.append(record)
        return {**_issue(problems[target], group, evidence), "requested_id": problem_id,
                "snapshot_revision": _revision(conn), "evidence": records,
                "next_cursor": keys[19] if len(keys) > 20 else None}

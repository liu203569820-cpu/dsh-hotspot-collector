"""Local review of comment-derived problems."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import uuid
from contextlib import closing

from hotspot_problem_store import connect, public_excerpt as _public_excerpt, resolve_problem


STATUSES = {"unverified", "inquiry", "guide_only", "official_only", "execution_friction", "candidate"}
FINDING_NAMES = {"goal", "blocker", "attempt", "outcome", "workaround"}
ALLOWED_FIELDS = {"title": 80, "category": 32, "description": 240, "exclusion": 160,
                  "status_note": 240, "queue_reason": 240}
TOKEN_KEY = secrets.token_bytes(32)


class ReviewError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _invalid(message):
    return ReviewError(422, "INVALID_REVIEW", message)


def _conflict(message, code="REVIEW_CONFLICT"):
    return ReviewError(409, code, message)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _text(value, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise _invalid("请检查文本是否为空或超过长度限制。")
    return value.strip()


def _review_revision(con, key):
    latest = con.execute("""
        SELECT rowid FROM need_change WHERE json_extract(change_json,'$.command.evidence_id')=?
        ORDER BY rowid DESC LIMIT 1
    """, (key,)).fetchone()
    return latest[0] if latest else 0


def _token(con, evidence, candidates, reprocess):
    identity = evidence["evidence_id"]
    data = [identity, evidence["version"], _review_revision(con, identity), candidates, reprocess]
    wire = base64.urlsafe_b64encode(_json(data).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(TOKEN_KEY, wire.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{wire}.{sig}"


def _verify_token(con, value, evidence):
    if not isinstance(value, str) or len(value) > 2048 or not re.fullmatch(r"[A-Za-z0-9_-]+\.[a-f0-9]{64}", value):
        raise _conflict("归组批次凭据无效，请重新读取待归组批次。")
    wire, sig = value.split(".", 1)
    actual = hmac.new(TOKEN_KEY, wire.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(actual, sig):
        raise _conflict("归组批次凭据过期，请重新读取待归组批次。")
    key, version, revision, candidates, reprocess = json.loads(base64.urlsafe_b64decode(wire + "=" * (-len(wire) % 4)))
    if (key, version) != (evidence["evidence_id"], evidence["version"]):
        raise _conflict("评论或上下文已更新，请重新读取待归组批次。")
    if revision != _review_revision(con, key):
        raise _conflict("这条评论已有较新的归组结果，请重新读取待归组批次。")
    return candidates, reprocess


def review_batch(db, limit=5, *, reprocess=False, for_model=True, cursor=None, platform=None):
    if type(limit) is not int or not 1 <= limit <= 10:
        raise _invalid("每次可读取 1 至 10 条待归组评论。")
    if platform is not None and platform not in ("douyin", "qqchannel", "weibo", "zhihu", "dcloud", "v2ex",
                                                "miniprogram_github", "superuser",
                                                "bilibili", "xiaohongshu", "twitter", "reddit"):
        raise _invalid("请选择已接入的评论来源。")
    with closing(connect(db)) as con, con:
        con.execute("BEGIN")
        candidates = [{
            "id": row["problem_id"],
            **{key: _public_excerpt(row[key]) for key in ("title", "category", "description", "exclusion")},
        } for row in con.execute("""
            SELECT problem_id, title, category, description, exclusion
            FROM need_problem WHERE merged_into IS NULL ORDER BY rowid DESC LIMIT 12
        """)]
        ids = [row["id"] for row in candidates]
        items = []
        rows = con.execute("""
            SELECT c.*, w.work_url FROM need_comment c
            JOIN need_work w ON w.platform=c.platform AND w.work_id=c.work_id
            LEFT JOIN need_review r ON r.evidence_id=c.evidence_id
            WHERE c.first_seen IS NOT NULL
              AND (? IS NULL OR c.platform=?)
              AND NOT EXISTS(SELECT 1 FROM need_assignment a WHERE a.evidence_id=c.evidence_id AND a.assigned_by='human')
              AND (
                (? AND r.state IN ('processed','no_issue'))
                OR (NOT ? AND (r.state IS NULL OR r.state='needs_review'
                    OR (r.fingerprint<>c.version AND (r.state<>'human_no_issue' OR NOT ?))))
              )
              AND (NOT ? OR ? IS NULL OR c.evidence_id>?)
            ORDER BY CASE WHEN ? THEN c.evidence_id END,
              (r.state='needs_review') NULLS FIRST, c.first_seen DESC, c.evidence_id
            LIMIT ?
        """, (platform, platform, reprocess, reprocess, for_model, reprocess, cursor, cursor, reprocess, limit + 1)).fetchall()
        for row in rows[:limit]:
            context_key = (row["platform"], row["work_id"])
            parent = con.execute("""SELECT text FROM need_comment
                WHERE platform=? AND work_id=? AND comment_id=? AND first_seen IS NOT NULL""",
                (*context_key, row["parent_id"])).fetchone()
            thread_parent = row["parent_id"] or row["comment_id"]
            replies = [{
                "evidence_id": reply["evidence_id"],
                "text": _public_excerpt(reply["text"]),
            } for reply in con.execute("""SELECT evidence_id,text FROM need_comment
                WHERE platform=? AND work_id=? AND parent_id=? AND evidence_id<>? AND first_seen IS NOT NULL
                ORDER BY comment_id LIMIT 3""", (*context_key, thread_parent, row["evidence_id"]))]
            item = {key: row[key] for key in ("evidence_id", "version", "platform")}
            if not for_model:
                item.update({key: row[key] for key in ("work_id", "work_url", "comment_id", "parent_id")})
            item.update(text=_public_excerpt(row["text"]), parent_text=_public_excerpt(parent[0]) if parent else None,
                        replies=replies, batch_ref=_token(con, row, ids, reprocess))
            items.append(item)
    next_cursor = items[-1]["evidence_id"] if reprocess and len(rows) > limit else None
    return {"items": items, "candidates": candidates, "reprocess": bool(reprocess), "next_cursor": next_cursor}


def _problem_fields(fields, *, create=False):
    if not isinstance(fields, dict):
        raise _invalid("请填写问题信息。")
    clean = {key: _text(fields[key], limit, required=(key == "title"))
             for key, limit in ALLOWED_FIELDS.items() if key in fields}
    if create and "title" not in clean:
        raise _invalid("请填写问题标题。")
    if "status" in fields:
        if not isinstance(fields["status"], str) or fields["status"] not in STATUSES:
            raise _invalid("请选择已知的核验状态。")
        clean["status"] = fields["status"]
    if "queue_position" in fields:
        position = fields["queue_position"]
        if position is not None and (type(position) is not int or not 1 <= position <= 9999):
            raise _invalid("待查顺序须为 1 至 9999 或空值。")
        clean["queue_position"] = position
    return clean


def _new_problem(con, request_id, fields, *, actor):
    clean = _problem_fields(fields, create=True)
    if actor == "ai":
        if set(clean) - {"title", "category", "description", "exclusion"}:
            raise _invalid("AI 归组只能建议问题及其归类范围。")
        clean = {key: _public_excerpt(value) for key, value in clean.items()}
        prior = con.execute("""
            SELECT problem_id FROM need_problem WHERE title=? AND category=? AND merged_into IS NULL
            ORDER BY rowid LIMIT 1
        """, (clean["title"], clean.get("category", ""))).fetchone()
        if prior:
            return prior[0]
    problem_id = uuid.uuid5(uuid.NAMESPACE_URL, f"weicheng-need-map/{actor}/{request_id}").hex
    keys = ["problem_id", *clean]
    con.execute(f"INSERT INTO need_problem ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                (problem_id, *clean.values()))
    return problem_id


def _active_problem(con, key, expected_version=None):
    key = _text(key, 128, required=True)
    final_key = resolve_problem(con, key)
    if final_key is None:
        raise ReviewError(404, "PROBLEM_NOT_FOUND", "没有找到这个问题。")
    if final_key != key:
        raise _conflict("此问题已合并，请刷新后编辑合并目标。")
    row = con.execute("SELECT * FROM need_problem WHERE problem_id=?", (key,)).fetchone()
    if expected_version is not None and (type(expected_version) is not int or row["version"] != expected_version):
        raise _conflict("问题已被更改，请刷新后重试。")
    return row


def _expected(command, key):
    value = command.get(key)
    if type(value) is not int or value < 1:
        raise _invalid("编辑需要附上所读到的问题版本。")
    return value


def _evidence(con, key):
    key = _text(key, 128, required=True)
    row = con.execute("SELECT * FROM need_comment WHERE evidence_id=? AND first_seen IS NOT NULL", (key,)).fetchone()
    if row is None:
        raise ReviewError(404, "EVIDENCE_NOT_FOUND", "这条评论当前没有可追溯的采样记录。")
    return row


def _quote(command, evidence, *, required):
    value = _text(command.get("quote", ""), 240, required=required)
    if value and value not in _public_excerpt(evidence["text"]):
        raise _invalid("引用须逐字出自本次提供的评论短摘。")
    return value


def _set_assignment(con, evidence_id, problem_id, role, actor, quote="", findings=None):
    con.execute("""
        INSERT INTO need_assignment(evidence_id,problem_id,role,assigned_by,quote,fields_json)
        VALUES(?,?,?,?,?,?) ON CONFLICT(evidence_id,problem_id) DO UPDATE SET
        role=excluded.role,assigned_by=excluded.assigned_by,quote=excluded.quote,
        fields_json=excluded.fields_json,version=need_assignment.version+1
    """, (evidence_id, problem_id, role, actor, quote, _json(findings or {})))


def _mark_review(con, evidence, state, model_version=None, prompt_version=None):
    con.execute("""
        INSERT INTO need_review(evidence_id,state,fingerprint,model_version,prompt_version)
        VALUES(?,?,?,?,?) ON CONFLICT(evidence_id) DO UPDATE SET
        state=excluded.state,fingerprint=excluded.fingerprint,
        model_version=COALESCE(excluded.model_version,need_review.model_version),
        prompt_version=COALESCE(excluded.prompt_version,need_review.prompt_version)
    """, (evidence["evidence_id"], state, evidence["version"], model_version, prompt_version))


def _bump_problem(con, problem_id):
    con.execute("UPDATE need_problem SET version=version+1 WHERE problem_id=?", (problem_id,))
    return con.execute("SELECT version FROM need_problem WHERE problem_id=?", (problem_id,)).fetchone()[0]


def _group_assignments(con, problem_id, evidence_id=None):
    rows = con.execute("""
        WITH RECURSIVE ids(id) AS (
            SELECT ? UNION
            SELECT p.problem_id FROM need_problem p JOIN ids ON p.merged_into=ids.id
        )
        SELECT a.* FROM need_assignment a JOIN ids ON ids.id=a.problem_id
        WHERE (? IS NULL OR a.evidence_id=?)
        ORDER BY a.evidence_id, a.problem_id
    """, (problem_id, evidence_id, evidence_id))
    return [dict(row) for row in rows]


def _apply_ai(con, command, request_id):
    evidence = _evidence(con, command.get("evidence_id"))
    evidence_id = evidence["evidence_id"]
    allowed_ids, reprocess = _verify_token(con, command.get("batch_ref"), evidence)
    if command.get("version") != evidence["version"]:
        raise _conflict("评论或上下文已更新，请重新读取待归组批次。")
    current = con.execute("SELECT * FROM need_review WHERE evidence_id=?", (evidence_id,)).fetchone()
    old = [dict(row) for row in con.execute("SELECT * FROM need_assignment WHERE evidence_id=?", (evidence_id,))]
    if (current and current["state"] == "human_no_issue") or any(row["assigned_by"] == "human" for row in old):
        raise _conflict("人工已核定这条证据，请保留其归属。")
    if not reprocess and current and current["fingerprint"] == evidence["version"] and current["state"] in ("processed", "no_issue"):
        raise _conflict("这条评论已归组，请读取下一批。")
    role = command.get("role")
    if role not in ("mention", "context", "no_issue", "needs_review"):
        raise _invalid("请选择提及、上下文、无问题或待复核。")
    state = {"mention": "processed", "context": "processed"}.get(role, role)
    problem_id = None
    model_version = _text(command.get("model_version", "unknown"), 96)
    prompt_version = _text(command.get("prompt_version", "unknown"), 96)
    if role in ("mention", "context"):
        key = command.get("problem_id")
        proposal = command.get("new_problem")
        if (key is None) == (proposal is None):
            raise _invalid("请选择一个已有问题或提交一个新的问题建议。")
        quote = _quote(command, evidence, required=True)
        fields = command.get("findings", {})
        if not isinstance(fields, dict) or set(fields) - FINDING_NAMES:
            raise _invalid("请按任务、卡点、尝试、结果与替代代价填写归纳。")
        findings = {name: _public_excerpt(_text(value, 180)) if value is not None else None
                    for name, value in fields.items()}
        if key is not None:
            if key not in allowed_ids:
                raise _invalid("请选择本次提供的问题候选。")
            problem_id = _active_problem(con, key)["problem_id"]
        else:
            problem_id = _new_problem(con, request_id, proposal, actor="ai")
    if role != "needs_review":
        con.execute("DELETE FROM need_assignment WHERE evidence_id=? AND assigned_by='ai'", (evidence_id,))
        if problem_id:
            _set_assignment(con, evidence_id, problem_id, role, "ai", quote, findings)
    _mark_review(con, evidence, state, model_version, prompt_version)
    touched = {resolve_problem(con, row["problem_id"]) for row in old} if role != "needs_review" else set()
    if problem_id:
        touched.add(problem_id)
    changed = {key: _bump_problem(con, key) for key in sorted(touched - {None})}
    return {"state": state, "problem_id": problem_id, "version": changed.get(problem_id)}, {"before": old}


def _apply_human(con, command, request_id):
    action = command.get("action")
    if action == "create":
        key = _new_problem(con, request_id, command, actor="human")
        if command.get("evidence_id") is None:
            return {"problem_id": key, "version": 1}, {}
        role = command.get("role", "mention")
        if role not in ("mention", "context"):
            raise _invalid("评论可以作为问题的提及证据或上下文。")
        evidence = _evidence(con, command["evidence_id"])
        if command.get("version", evidence["version"]) != evidence["version"]:
            raise _conflict("评论或上下文已更新，请刷新后重试。")
        quote = _quote(command, evidence, required=False) or _public_excerpt(evidence["text"])
        _set_assignment(con, evidence["evidence_id"], key, role, "human", quote)
        _mark_review(con, evidence, "processed")
        return {"problem_id": key, "version": 1}, {}
    if action == "dismiss":
        evidence = _evidence(con, command.get("evidence_id"))
        if command.get("version") != evidence["version"]:
            raise _conflict("评论或上下文已更新，请刷新后重试。")
        identity = evidence["evidence_id"]
        if con.execute("SELECT 1 FROM need_assignment WHERE evidence_id=? AND role<>'excluded'", (identity,)).fetchone():
            raise _conflict("这条评论已有归属，请先从相关问题移出。")
        _mark_review(con, evidence, "human_no_issue")
        return {"state": "human_no_issue"}, {}
    if action not in ("update", "assign", "split", "merge"):
        raise _invalid("请选择支持的问题编辑操作。")
    problem = _active_problem(con, command.get("problem_id"), _expected(command, "expected_version"))
    key = problem["problem_id"]
    audit = {"before": dict(problem)}
    if action == "update":
        fields = _problem_fields(command)
        if not fields:
            raise _invalid("请填写需要更新的问题信息。")
        con.execute("UPDATE need_problem SET " + ",".join(f"{k}=?" for k in fields) + " WHERE problem_id=?",
                    (*fields.values(), key))
    elif action == "assign":
        evidence = _evidence(con, command.get("evidence_id"))
        role = command.get("role")
        if role not in ("mention", "context", "excluded"):
            raise _invalid("请选择提及、上下文或移出。")
        quote = _quote(command, evidence, required=False)
        identity = evidence["evidence_id"]
        previous = _group_assignments(con, key, identity)
        audit["assignments"] = previous
        for row in previous:
            con.execute("""UPDATE need_assignment SET role=?,assigned_by='human',version=version+1
                WHERE evidence_id=? AND problem_id=?""", (role, identity, row["problem_id"]))
        _set_assignment(con, identity, key, role, "human", quote or _public_excerpt(evidence["text"]))
        _mark_review(con, evidence, "processed")
    elif action == "split":
        identities = command.get("evidence_ids")
        if not isinstance(identities, list) or not 1 <= len(identities) <= 40 or any(not isinstance(i, str) for i in identities):
            raise _invalid("每次可拆分 1 至 40 条已归组证据。")
        identities = list(dict.fromkeys(identities))
        selected = {i: _group_assignments(con, key, i) for i in identities}
        if any(not any(row["role"] == "mention" for row in rows) for rows in selected.values()):
            raise _invalid("拆分只能移动原问题中有效的提及证据。")
        audit["assignments"] = selected
        new_key = _new_problem(con, request_id, command.get("new_problem"), actor="human")
        for identity, rows in selected.items():
            evidence = _evidence(con, identity)
            mention = next(row for row in rows if row["role"] == "mention")
            for row in rows:
                con.execute("""UPDATE need_assignment SET role='excluded',assigned_by='human',version=version+1
                    WHERE evidence_id=? AND problem_id=?""", (identity, row["problem_id"]))
            _set_assignment(con, identity, key, "excluded", "human", mention["quote"])
            _set_assignment(con, identity, new_key, "mention", "human", mention["quote"],
                            json.loads(mention["fields_json"]))
            _mark_review(con, evidence, "processed")
        _bump_problem(con, key)
        return {"problem_id": new_key, "version": 1, "previous_problem_id": key}, audit
    else:
        target = _active_problem(con, command.get("target_id"), _expected(command, "target_version"))
        target_id = target["problem_id"]
        if key == target_id:
            raise _invalid("同一个问题无需合并。")
        rows = _group_assignments(con, key) + _group_assignments(con, target_id)
        excluded_by_human = {r["evidence_id"] for r in rows if r["role"] == "excluded" and r["assigned_by"] == "human"}
        overlaps = [r for r in rows if r["role"] == "mention" and r["evidence_id"] in excluded_by_human]
        if overlaps and command.get("confirm_conflicts") is not True:
            raise _conflict("有争议的证据已被人工排除。确认后按人工排除合并。", "MERGE_CONFLICT")
        for row in overlaps:
            con.execute("""UPDATE need_assignment SET role='excluded',assigned_by='human',version=version+1
                WHERE evidence_id=? AND problem_id=?""", (row["evidence_id"], row["problem_id"]))
        audit.update(target_before=dict(target), assignments=overlaps)
        con.execute("UPDATE need_problem SET merged_into=?,version=version+1 WHERE problem_id=?", (target_id, key))
        return {"problem_id": target_id, "version": _bump_problem(con, target_id), "previous_problem_id": key}, audit
    return {"problem_id": key, "version": _bump_problem(con, key)}, audit


def apply_change(db, command, actor):
    if actor not in ("ai", "human") or not isinstance(command, dict):
        raise _invalid("无法处理这项归组操作。")
    request_id = _text(command.get("request_id"), 128, required=True)
    if not re.fullmatch(r"[0-9A-Za-z_-]+", request_id):
        raise _invalid("请求编号格式无效。")
    payload_hash = hashlib.sha256(_json(command).encode("utf-8")).hexdigest()
    with closing(connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        prior = con.execute("SELECT payload_hash,result_json FROM need_change WHERE actor=? AND request_id=?",
                            (actor, request_id)).fetchone()
        if prior:
            if prior["payload_hash"] != payload_hash:
                raise _conflict("同一请求编号已用于不同操作。")
            return json.loads(prior["result_json"])
        change = _apply_ai if actor == "ai" else _apply_human
        result, audit = change(con, command, request_id)
        result["ok"] = True
        audit["command"] = {key: value for key, value in command.items() if key not in ("batch_ref", "quote")}
        con.execute("INSERT INTO need_change(actor,request_id,payload_hash,result_json,change_json) VALUES(?,?,?,?,?)",
                    (actor, request_id, payload_hash, _json(result), _json(audit)))
        return result

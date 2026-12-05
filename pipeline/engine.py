"""微程双触发选型工作流 V2 核心引擎与 SQLite 状态存储（纯标准库，Windows/Ubuntu 通用）。

工作流的主要规则如下。
- 空响应与断源四态分类（FETCH_OK_MATCHED / FETCH_OK_NO_MATCH / FETCH_EMPTY_UNKNOWN / FETCH_FAILED）
- 两层幂等去重：事件级 event_id 去重 + 选题级 SHA-1 topic_key 归并
- 五道门禁 G1-G5 顺序校验与零推荐门禁（ZERO_RECOMMENDATION）
- 评估授权（eval_authorized）与研发批准（dev_approved）硬分账，未获有效老板 Go 零研发动作
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


FETCH_OK_MATCHED = "FETCH_OK_MATCHED"
FETCH_OK_NO_MATCH = "FETCH_OK_NO_MATCH"
FETCH_EMPTY_UNKNOWN = "FETCH_EMPTY_UNKNOWN"
FETCH_FAILED = "FETCH_FAILED"
FETCH_NOT_RUN = "FETCH_NOT_RUN"

STATE_READY = "CARD_READY_AWAITING_GO"
STATE_REJECTED = "REJECTED_ZERO_REC"
STATE_APPROVED = "DEV_APPROVED"
STATE_KILLED = "ARCHIVED_KILLED"

STATUS_HAS_REC = "HAS_RECOMMENDATION"
STATUS_ZERO_REC = "ZERO_RECOMMENDATION"


def _non_empty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_topic_key(topic: Sequence[str]) -> Tuple[str, str]:
    """按规范对 (platform, core_task, audience) 规范化并计算 40 位小写 SHA-1 与 card_id。"""
    if not isinstance(topic, (list, tuple)) or len(topic) != 3 or not all(_non_empty_text(p) for p in topic):
        raise ValueError("topic 必须包含 3 个非空字符串：(target_platform, core_task, target_audience)")
    normalized = "|".join(part.strip().casefold() for part in topic)
    topic_key = hashlib.sha1(normalized.encode("utf-8")).hexdigest()
    card_id = f"card_{topic_key[:12]}"
    return topic_key, card_id


def classify_fetch_observation(event: Dict[str, Any]) -> Dict[str, Any]:
    """将单次源采集响应严格分类为规范定义的四态，绝不把断源条数写成 0 或武断标限流。"""
    row: Dict[str, Any] = {
        "source_id": str(event["id"]),
        "source_tier": str(event.get("source_tier", "S1")),
        "fetch_status": FETCH_FAILED,
        "raw_count": None,
        "matched_count": None,
        "diagnostic_note": "",
    }
    if event.get("skipped"):
        row["fetch_status"] = FETCH_NOT_RUN
        row["diagnostic_note"] = str(event["skipped"])
        return row
    if event.get("error"):
        row["diagnostic_note"] = str(event["error"]).strip() or "Unknown transport error"
        return row

    status = event.get("status")
    if type(status) is not int or not (200 <= status < 300):
        row["diagnostic_note"] = f"HTTP status: {status}"
        return row

    body = event.get("body")
    if not _non_empty_text(body):
        row["diagnostic_note"] = "Empty response body"
        return row

    try:
        parsed = json.loads(body)
    except ValueError:
        row["diagnostic_note"] = "Invalid JSON"
        return row

    items = parsed.get("items") if isinstance(parsed, dict) else None
    if not isinstance(items, list) or not all(
        isinstance(item, dict) and isinstance(item.get("matches"), bool) for item in items
    ):
        row["diagnostic_note"] = "Expected JSON object with items list containing boolean matches"
        return row

    raw_count = len(items)
    matched_count = sum(1 for item in items if item["matches"] is True)
    if raw_count == 0:
        row["fetch_status"] = FETCH_EMPTY_UNKNOWN
    elif matched_count == 0:
        row["fetch_status"] = FETCH_OK_NO_MATCH
    else:
        row["fetch_status"] = FETCH_OK_MATCHED

    row["raw_count"] = raw_count
    row["matched_count"] = matched_count
    return row


def _has_valid_url_records(records: Any) -> bool:
    if not isinstance(records, list):
        return False
    return any(isinstance(item, dict) and _non_empty_text(item.get("url")) for item in records)


def _check_window_or_recurrence(timing: Any) -> bool:
    """门禁 G4：检查下周期复用证据，或严格校验带时区的上线后剩余窗口。"""
    if not isinstance(timing, dict):
        return False
    if _non_empty_text(timing.get("repeat_ref")):
        return True

    lead_hours = timing.get("lead_hours")
    needed_hours = timing.get("needed_hours")
    for val in (lead_hours, needed_hours):
        if type(val) not in (int, float) or not math.isfinite(val) or val < 0:
            return False

    evaluated_raw = timing.get("evaluated_at")
    deadline_raw = timing.get("deadline")
    if not (_non_empty_text(evaluated_raw) and _non_empty_text(deadline_raw)):
        return False

    try:
        start = datetime.fromisoformat(evaluated_raw.replace("Z", "+00:00"))
        cutoff = datetime.fromisoformat(deadline_raw.replace("Z", "+00:00"))
        if start.utcoffset() is None or cutoff.utcoffset() is None:
            return False
        remaining = cutoff - start - timedelta(hours=float(lead_hours))
        return remaining > timedelta(0) and remaining >= timedelta(hours=float(needed_hours))
    except (ValueError, TypeError, OverflowError):
        return False


def evaluate_gates(evidence: Dict[str, Any]) -> List[str]:
    """按 G1-G5 固定顺序评估证据，返回全部未通过的拒绝码列表。"""
    if not isinstance(evidence, dict):
        return [
            "REJECT_NO_SOURCE",
            "REJECT_NO_PAIN_EVIDENCE",
            "REJECT_FREE_SUFFICIENT",
            "REJECT_WINDOW_EXPIRED",
            "REJECT_COMPLIANCE_OR_OPS",
        ]

    gap = evidence.get("free_gap_record")
    gap_ok = isinstance(gap, dict) and all(
        _non_empty_text(gap.get(field)) for field in ("baseline", "observed_gap", "comparison_ref")
    )
    checks = [
        (_has_valid_url_records(evidence.get("sources")), "REJECT_NO_SOURCE"),
        (_has_valid_url_records(evidence.get("pain_evidence")), "REJECT_NO_PAIN_EVIDENCE"),
        (gap_ok, "REJECT_FREE_SUFFICIENT"),
        (_check_window_or_recurrence(evidence.get("timing")), "REJECT_WINDOW_EXPIRED"),
        (_non_empty_text(evidence.get("fit_ref")), "REJECT_COMPLIANCE_OR_OPS"),
    ]
    return [code for passed, code in checks if not passed]


class WorkflowEngine:
    """支持 SQLite 持久化或内存沙箱隔离的双触发选型引擎。"""

    def __init__(self, db_path: str | Path = ":memory:", engine_name: str = "lightweight_fallback") -> None:
        self.db_path = str(db_path)
        self.engine_name = engine_name
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "WorkflowEngine":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS seen_events (
                event_id TEXT PRIMARY KEY,
                event_kind TEXT NOT NULL,
                processed_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS source_health_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_tier TEXT NOT NULL,
                fetch_status TEXT NOT NULL,
                raw_count INTEGER,
                matched_count INTEGER,
                diagnostic_note TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS douyin_discovery (
                run_id TEXT PRIMARY KEY,
                report_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS cards (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id TEXT UNIQUE NOT NULL,
                topic_key TEXT UNIQUE NOT NULL,
                topic_json TEXT NOT NULL,
                card_revision INTEGER NOT NULL,
                state TEXT NOT NULL,
                reject_codes_json TEXT NOT NULL,
                payment_status TEXT NOT NULL,
                prices_cny_json TEXT NOT NULL,
                triggers_json TEXT NOT NULL,
                eval_authorized INTEGER NOT NULL,
                dev_approved INTEGER NOT NULL,
                dev_approved_at TEXT,
                unverified_json TEXT NOT NULL,
                latest_evidence_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS deliveries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                event_id TEXT NOT NULL,
                card_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                card_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS owner_time_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                minutes REAL NOT NULL,
                note TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def record_owner_minutes(self, category: str, minutes: float, note: str = "") -> None:
        """三本工时分账：eval_review / launch_setup / monthly_maintenance。"""
        allowed = {"eval_review", "launch_setup", "monthly_maintenance"}
        if category not in allowed:
            raise ValueError(f"未知工时分类 {category}，仅允许 {sorted(allowed)}")
        if type(minutes) not in (int, float) or minutes < 0:
            raise ValueError("minutes 必须为非负数值")
        self.conn.execute(
            "INSERT INTO owner_time_ledger(category, minutes, note, recorded_at) VALUES (?, ?, ?, ?)",
            (category, float(minutes), note, _utc_now_iso()),
        )
        self.conn.commit()

    def record_douyin_discovery(self, run_id: str, report: Dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO douyin_discovery(run_id, report_json) VALUES (?, ?) "
            "ON CONFLICT(run_id) DO UPDATE SET report_json=excluded.report_json",
            (run_id, json.dumps(report, ensure_ascii=False)),
        )
        self.conn.commit()

    def _event_seen(self, event_id: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM seen_events WHERE event_id = ?", (event_id,)).fetchone()
        return row is not None

    def _mark_event_seen(self, event_id: str, event_kind: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO seen_events(event_id, event_kind, processed_at) VALUES (?, ?, ?)",
            (event_id, event_kind, _utc_now_iso()),
        )

    def process_event(self, event: Dict[str, Any], run_id: str = "run_default") -> None:
        kind = event.get("kind")
        now = _utc_now_iso()

        if kind == "fetch":
            row = classify_fetch_observation(event)
            self.conn.execute(
                """
                INSERT INTO source_health_log(
                    run_id, source_id, source_tier, fetch_status, raw_count, matched_count, diagnostic_note, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    row["source_id"],
                    row["source_tier"],
                    row["fetch_status"],
                    row["raw_count"],
                    row["matched_count"],
                    row["diagnostic_note"],
                    now,
                ),
            )
            self.conn.commit()
            return

        if kind == "approval":
            actor = event.get("actor")
            tokens = str(event.get("command", "")).strip().split()
            if actor != "owner" or len(tokens) != 2:
                return
            verb, target_card_id = tokens[0], tokens[1]
            card_row = self.conn.execute("SELECT * FROM cards WHERE card_id = ?", (target_card_id,)).fetchone()
            if not card_row:
                return
            if verb == "Go":
                # 硬刹车：仅对 CARD_READY_AWAITING_GO 且尚未批准的卡登记一次授权；重投 Go 幂等忽略
                if card_row["state"] == STATE_READY and card_row["dev_approved"] == 0:
                    self.conn.execute(
                        "UPDATE cards SET state = ?, dev_approved = 1, dev_approved_at = ?, updated_at = ? WHERE card_id = ?",
                        (STATE_APPROVED, now, now, target_card_id),
                    )
                    self.conn.execute(
                        "INSERT INTO actions(run_id, card_id, kind, recorded_at) VALUES (?, ?, ?, ?)",
                        (run_id, target_card_id, STATE_APPROVED, now),
                    )
                    self.conn.commit()
            elif verb == "Kill":
                if card_row["state"] in (STATE_READY, STATE_REJECTED):
                    self.conn.execute(
                        "UPDATE cards SET state = ?, updated_at = ? WHERE card_id = ?",
                        (STATE_KILLED, now, target_card_id),
                    )
                    self.conn.commit()
            return

        if kind != "assess":
            raise ValueError(f"不支持的事件类型: {kind}")

        trigger_type = event.get("trigger_type")
        if trigger_type not in ("scheduled", "manual"):
            raise ValueError(f"不支持的 trigger_type: {trigger_type}")

        event_id = str(event.get("event_id", "")).strip()
        if not event_id:
            raise ValueError("assess 事件必须提供非空 event_id")

        # 第一层幂等：同 event_id 重投直接忽略，不加版、不重发回执
        if self._event_seen(event_id):
            return
        self._mark_event_seen(event_id, "assess")

        # 第二层幂等：同 topic_key 归并更新同一张卡
        topic = event.get("topic")
        topic_key, card_id = compute_topic_key(topic)
        evidence = event.get("evidence") or {}
        reject_codes = evaluate_gates(evidence)
        payment_status = "EVIDENCED" if _non_empty_text(evidence.get("payment_proof")) else "UNVERIFIED"
        prices_cny = list(evidence.get("prices_cny") or [])
        unverified_items = list(event.get("unverified_items") or [])
        trigger_entry = {
            "event_id": event_id,
            "ts": str(event.get("ts") or now),
            "trigger_type": trigger_type,
            "input": str(event.get("input") or ""),
        }

        existing = self.conn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
        if existing is None:
            new_state = STATE_REJECTED if reject_codes else STATE_READY
            self.conn.execute(
                """
                INSERT INTO cards(
                    card_id, topic_key, topic_json, card_revision, state, reject_codes_json,
                    payment_status, prices_cny_json, triggers_json, eval_authorized,
                    dev_approved, dev_approved_at, unverified_json, latest_evidence_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, NULL, ?, ?, ?)
                """,
                (
                    card_id,
                    topic_key,
                    json.dumps(list(topic), ensure_ascii=False),
                    1,
                    new_state,
                    json.dumps(reject_codes, ensure_ascii=False),
                    payment_status,
                    json.dumps(prices_cny, ensure_ascii=False),
                    json.dumps([trigger_entry], ensure_ascii=False),
                    json.dumps(unverified_items, ensure_ascii=False),
                    json.dumps(evidence, ensure_ascii=False),
                    now,
                ),
            )
        else:
            triggers = json.loads(existing["triggers_json"])
            triggers.append(trigger_entry)
            new_rev = int(existing["card_revision"]) + 1
            if existing["dev_approved"] == 1:
                new_state = existing["state"]
            else:
                new_state = STATE_REJECTED if reject_codes else STATE_READY
            self.conn.execute(
                """
                UPDATE cards
                SET card_revision = ?, state = ?, reject_codes_json = ?, payment_status = ?,
                    prices_cny_json = ?, triggers_json = ?, unverified_json = ?,
                    latest_evidence_json = ?, updated_at = ?
                WHERE card_id = ?
                """,
                (
                    new_rev,
                    new_state,
                    json.dumps(reject_codes, ensure_ascii=False),
                    payment_status,
                    json.dumps(prices_cny, ensure_ascii=False),
                    json.dumps(triggers, ensure_ascii=False),
                    json.dumps(unverified_items, ensure_ascii=False),
                    json.dumps(evidence, ensure_ascii=False),
                    now,
                    card_id,
                ),
            )

        delivery_kind = "manual_reply" if trigger_type == "manual" else "scheduled_brief"
        self.conn.execute(
            "INSERT INTO deliveries(run_id, event_id, card_id, kind, recorded_at) VALUES (?, ?, ?, ?, ?)",
            (run_id, event_id, card_id, delivery_kind, now),
        )
        self.conn.commit()

    def process_events(self, events: Sequence[Dict[str, Any]], run_id: str = "run_default", *, current_run_health: bool = False) -> Dict[str, Any]:
        for event in events:
            self.process_event(event, run_id=run_id)
        return self.export_snapshot(run_id=run_id, current_run_health=current_run_health)

    def export_snapshot(self, run_id: str = "run_default", *, current_run_health: bool = False) -> Dict[str, Any]:
        health_sql = "SELECT source_id, source_tier, fetch_status, raw_count, matched_count, diagnostic_note FROM source_health_log"
        if current_run_health:
            health_sql += " WHERE run_id = ?"
        health_rows = self.conn.execute(health_sql + " ORDER BY id ASC", (run_id,) if current_run_health else ()).fetchall()
        source_health = [
            {
                "source_id": r["source_id"],
                "source_tier": r["source_tier"],
                "fetch_status": r["fetch_status"],
                "raw_count": r["raw_count"],
                "matched_count": r["matched_count"],
                "diagnostic_note": r["diagnostic_note"],
            }
            for r in health_rows
        ]

        card_rows = self.conn.execute("SELECT * FROM cards ORDER BY seq ASC").fetchall()
        cards: List[Dict[str, Any]] = []
        for r in card_rows:
            reject_codes = json.loads(r["reject_codes_json"])
            cards.append(
                {
                    "card_id": r["card_id"],
                    "topic_key": r["topic_key"],
                    "topic": json.loads(r["topic_json"]),
                    "card_revision": r["card_revision"],
                    "state": r["state"],
                    "reject_codes": reject_codes,
                    "payment_status": r["payment_status"],
                    "prices_cny": json.loads(r["prices_cny_json"]),
                    "triggers": json.loads(r["triggers_json"]),
                    "authorization": {
                        "eval_authorized": bool(r["eval_authorized"]),
                        "dev_approved": bool(r["dev_approved"]),
                        "dev_approved_at": r["dev_approved_at"],
                    },
                    "unverified_items": json.loads(r["unverified_json"]),
                }
            )

        delivery_rows = self.conn.execute(
            "SELECT event_id, card_id, kind FROM deliveries ORDER BY id ASC"
        ).fetchall()
        deliveries = [
            {"event_id": r["event_id"], "card_id": r["card_id"], "kind": r["kind"]} for r in delivery_rows
        ]

        action_rows = self.conn.execute("SELECT card_id, kind FROM actions ORDER BY id ASC").fetchall()
        actions = [{"card_id": r["card_id"], "kind": r["kind"]} for r in action_rows]

        has_pick = any((not c["reject_codes"]) and c["state"] != STATE_KILLED for c in cards)
        snapshot = {
            "run_id": run_id,
            "engine": self.engine_name,
            "recommendation_status": STATUS_HAS_REC if has_pick else STATUS_ZERO_REC,
            "source_health": source_health,
            "cards": cards,
            "deliveries": deliveries,
            "actions": actions,
        }
        observation = self.conn.execute("SELECT report_json FROM douyin_discovery WHERE run_id = ?", (run_id,)).fetchone()
        if observation:
            snapshot["douyin_discovery"] = json.loads(observation[0])
        return snapshot

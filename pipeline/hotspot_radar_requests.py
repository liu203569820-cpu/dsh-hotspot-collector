"""Shared SQLite receipts for one Beijing day's bounded radar discovery operations."""
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class DiscoveryStopped(RuntimeError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class DiscoveryReceipts:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.file = directory / "search-receipts.sqlite3"
        self.counts = defaultdict(Counter)
        with closing(sqlite3.connect(self.file)) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS discovery(
                    platform TEXT NOT NULL, operation TEXT NOT NULL, params TEXT NOT NULL,
                    state TEXT NOT NULL, stamp TEXT NOT NULL, result TEXT, reason TEXT,
                    PRIMARY KEY(platform,operation,params));
                CREATE TABLE IF NOT EXISTS paused(platform TEXT PRIMARY KEY, reason TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            conn.execute("INSERT OR IGNORE INTO settings VALUES('window_anchor',?)", (self.now(),))
            self.anchor = datetime.fromisoformat(conn.execute(
                "SELECT value FROM settings WHERE name='window_anchor'").fetchone()[0])

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def stats(self, platform):
        return {key: self.counts[platform][key] for key in ("dispatched", "reused", "suppressed", "failed")}

    def fetch(self, platform, operation, params, load, classify):
        # A manual keyword may contain personal information. Identity only needs its digest.
        encoded = json.dumps(params, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        key = platform, operation, hashlib.sha256(encoded).hexdigest()
        counts = self.counts[platform]
        with closing(sqlite3.connect(self.file, timeout=10)) as conn:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT state,stamp,result,reason FROM discovery "
                                   "WHERE platform=? AND operation=? AND params=?", key).fetchone()
                if row:
                    state, stamp, result, reason = row
                    if state == "ok":
                        counts["reused"] += 1
                        return json.loads(result), stamp
                    counts["suppressed"] += 1
                    raise DiscoveryStopped(state, reason or "同一查询正在执行或回执未知，本日不重复请求。")
                paused = conn.execute("SELECT reason FROM paused WHERE platform=?", (platform,)).fetchone()
                if paused:
                    counts["suppressed"] += 1
                    raise DiscoveryStopped("rate_limited", paused[0])
                conn.execute("INSERT INTO discovery VALUES(?,?,?,'pending',?,NULL,NULL)", (*key, self.now()))
            counts["dispatched"] += 1
            try:
                result, pause = load()
                wire = json.dumps(result, ensure_ascii=False)
            except (OSError, RuntimeError, ValueError) as exc:
                kind, reason = classify(exc)
                counts["failed"] += 1
                with conn:
                    conn.execute("UPDATE discovery SET state=?,reason=? WHERE platform=? AND operation=? AND params=?",
                                 (kind, reason, *key))
                    if kind == "rate_limited":
                        conn.execute("INSERT OR REPLACE INTO paused VALUES(?,?)", (platform, reason))
                raise DiscoveryStopped(kind, reason) from exc
            stamp = self.now()
            with conn:
                conn.execute("UPDATE discovery SET state='ok',stamp=?,result=? "
                             "WHERE platform=? AND operation=? AND params=?", (stamp, wire, *key))
                if pause:
                    conn.execute("INSERT OR REPLACE INTO paused VALUES(?,?)", (platform, pause))
            return result, stamp

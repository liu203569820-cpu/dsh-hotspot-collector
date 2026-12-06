"""Reserve original posts before dispatch, across the day's radar batches."""
import json
import sqlite3
from contextlib import closing
from datetime import timedelta

from hotspot_radar_day import post_url


def post_keys(platform, work_id, url):
    keys = {("id", platform, str(work_id))} if work_id else set()
    if url:
        try:
            keys.add(("url", "", post_url(url)))
        except ValueError:
            pass
    return keys


def recently_read(root, day):
    keys = set()
    for offset in range(1, 8):
        directory = root / (day - timedelta(days=offset)).isoformat()
        for path in directory.glob("*/report.json"):
            try:
                report = json.loads(path.read_text(encoding="utf-8"))
                for item in report["items"]:
                    keys.update(post_keys(item["platform"], item.get("id"), item.get("url")))
            except (ValueError, OSError, TypeError, KeyError):
                # A missing previous observation only affects priority. Today's
                # dispatch reservations below must still succeed before any read.
                continue
    return keys


class DayReads:
    def __init__(self, progress, directory, mode):
        self.db = progress
        self.mode = mode
        progress.execute("ATTACH DATABASE ? AS shared_reads", (str(directory / "post-reads.sqlite3"),))
        progress.execute("""CREATE TABLE IF NOT EXISTS shared_reads.post_keys(
            kind TEXT, platform TEXT, value TEXT, owner TEXT NOT NULL,
            PRIMARY KEY(kind,platform,value))""")
        # Recover pre-upgrade batches, including a dispatched request whose reply was lost.
        # Completed reports also work if only the JSON archive was retained.
        historical = []
        for previous in ("daily", "special"):
            archived = directory / previous / "report.json"
            if archived.is_file():
                for item in json.loads(archived.read_text(encoding="utf-8")).get("items", []):
                    historical.extend(self.entries(previous, item["platform"], item.get("id"), item.get("url")))
            checkpoint = directory / previous / "progress.sqlite3"
            if not checkpoint.is_file():
                continue
            with closing(sqlite3.connect(checkpoint.resolve().as_uri() + "?mode=ro", uri=True)) as old:
                if not old.execute("SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone():
                    continue
                discovery = old.execute("SELECT payload FROM state WHERE name='discovery'").fetchone()
                candidates = {(r["platform"],str(r["id"])):r.get("url") for r in
                              (json.loads(discovery[0])["candidates"] if discovery else [])}
                for platform, work_id, result in old.execute("SELECT platform,work_id,result FROM samples"):
                    historical.extend(self.entries(previous, platform, work_id, candidates.get((platform,work_id))))
                    if result:
                        historical.extend(self.entries(previous, platform, work_id, json.loads(result).get("url")))
        with progress:
            progress.executemany("INSERT OR IGNORE INTO shared_reads.post_keys VALUES(?,?,?,?)", historical)

    @staticmethod
    def entries(mode, platform, work_id, url):
        owner = json.dumps([mode, platform, str(work_id)], ensure_ascii=False)
        return [(*key, owner) for key in post_keys(platform, work_id, url)]

    def keys(self):
        return set(self.db.execute("SELECT kind,platform,value FROM shared_reads.post_keys"))

    def reserve(self, platform, work_id, url, lane):
        entries = self.entries(self.mode, platform, work_id, url)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for entry in entries:
                prior = self.db.execute("SELECT owner FROM shared_reads.post_keys WHERE kind=? AND platform=? AND value=?",
                                        entry[:3]).fetchone()
                if prior:
                    self.db.executemany("INSERT OR IGNORE INTO shared_reads.post_keys VALUES(?,?,?,?)",
                                        [(*row[:3], prior[0]) for row in entries])
                    return False
            self.db.executemany("INSERT INTO shared_reads.post_keys VALUES(?,?,?,?)", entries)
            self.db.execute("INSERT INTO samples VALUES(?,?,?,NULL)", (platform,work_id,lane))
        return True

    def finish(self, platform, work_id, detail):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if detail.get("status") == "ok":
                # Different short links can disclose their shared destination only after opening.
                for row in self.entries(self.mode, platform, work_id, detail["url"]):
                    self.db.execute("INSERT OR IGNORE INTO shared_reads.post_keys VALUES(?,?,?,?)", row)
                    owner = self.db.execute("SELECT owner FROM shared_reads.post_keys WHERE kind=? AND platform=? AND value=?",
                                            row[:3]).fetchone()[0]
                    if owner != row[3]:
                        detail.update(status="duplicate", note="本日已记录同一原帖。")
            self.db.execute("UPDATE samples SET result=? WHERE platform=? AND work_id=?",
                            (json.dumps(detail, ensure_ascii=False), platform, work_id))

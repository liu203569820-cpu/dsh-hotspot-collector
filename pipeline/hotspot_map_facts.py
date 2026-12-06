"""Project observed collection runs into the editable needs map, keeping its review history."""
import sqlite3
from contextlib import closing
from pathlib import Path

from hotspot_problem_store import _write_observations, connect


def sync_live_facts(map_db, fact_db):
    if fact_db is None or Path(map_db).resolve() == Path(fact_db).resolve():
        return
    with closing(connect(map_db)) as target:
        seen = {row["run_id"]: (row["origin"], row["report_hash"]) for row in
                target.execute("SELECT run_id,origin,report_hash FROM need_run")}
    source_uri = Path(fact_db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True, timeout=5)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        for run in source.execute("SELECT * FROM need_run ORDER BY observed_at,run_id"):
            rid = run["run_id"]
            if seen.get(rid) == (run["origin"], run["report_hash"]):
                continue
            works, checked = {}, {}
            platform = None
            for row in source.execute("""SELECT w.*,s.attempted,s.success FROM need_work_seen s
                    JOIN need_work w USING(platform,work_id) WHERE s.run_id=?""", (rid,)):
                if platform is not None and platform != row["platform"]:
                    raise ValueError("同一采样批次中出现多个来源。")
                platform = row["platform"]
                wid = row["work_id"]
                works[wid] = (row["work_url"], row["title"], row["author_key"], row["author_source"], {})
                if row["attempted"]:
                    checked[wid] = bool(row["success"])
            if platform is None:
                continue
            for row in source.execute("""SELECT c.work_id,c.comment_id,s.text,s.parent_id FROM need_comment_seen s
                    JOIN need_comment c USING(evidence_id) WHERE s.run_id=?""", (rid,)):
                works[row["work_id"]][4][row["comment_id"]] = (row["text"], row["parent_id"])
            _write_observations(map_db, platform, rid, run["origin"], run["observed_at"],
                                run["report_hash"], works, checked, 0)

"""Read previously observed public list entries as dated leads for the calendar."""
import json
import re
from datetime import datetime, timedelta, timezone

from hotspot_problem_store import public_excerpt
from hotspot_public_source import SOURCE_ID, V2EX_ID


_FEEDS = {
    SOURCE_ID: ("dcloud", r"https://github\.com/dcloudio/uni-app/issues/([1-9]\d*)", "仓库近期更新"),
    V2EX_ID: ("v2ex", r"https://www\.v2ex\.com/t/([1-9]\d*)", "社区热榜"),
}


def feed_observations(conn, start=None, end=None):
    """Yield the Beijing observation date, platform and its saved list of metadata."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hotspot_public_feed'").fetchone():
        return
    for source, stamp, payload in conn.execute(
        "SELECT source_id,observed_at,payload FROM hotspot_public_feed WHERE payload IS NOT NULL"
    ):
        if source not in _FEEDS or not stamp:
            continue
        try:
            observed = datetime.fromisoformat(stamp)
            if observed.tzinfo is None:
                continue
            day = observed.astimezone(timezone(timedelta(hours=8))).date()
            if (start and day < start) or (end and day > end):
                continue
            rows = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if not isinstance(rows, list):
            continue
        platform, pattern, kind = _FEEDS[source]
        leads = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            link = str(row.get("url") or "")
            match = re.fullmatch(pattern, link)
            if match and row.get("title"):
                leads.append({"id":match[1], "platform":platform, "kind":kind, "url":link,
                              "title":public_excerpt(row["title"]), "rank":row.get("rank"),
                              "metric":row.get("comments"), "metric_name":"平台回复数",
                              "observed_at":stamp, "updated_at":row.get("updated_at")})
        yield day.isoformat(), platform, leads

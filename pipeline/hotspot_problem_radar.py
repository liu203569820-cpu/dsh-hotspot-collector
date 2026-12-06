"""Index saved radar comment observations without contacting their providers."""
import json
import re
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from hotspot_problem_store import (_date, _digest, _external_url, _source_id, _stamp,
                                   _write_observations, connect, public_excerpt)
from hotspot_radar_day import checked_report


def _identity(item):
    platform = item["platform"]
    wid, url = str(item.get("id") or ""), item.get("url")
    if not isinstance(url, str) or not wid:
        return None
    if platform == "superuser":
        if wid.isdecimal() and re.fullmatch(r"https://superuser\.com/questions/" + re.escape(wid) + r"(?:/[A-Za-z0-9_%~-]+)?/?", url):
            return wid, url
    elif platform == "miniprogram_github":
        from hotspot_radar_sources import MINI_REPOS
        repo, sep, num = wid.partition("#")
        if sep and repo in MINI_REPOS and num.isdecimal() and url == f"https://github.com/{repo}/issues/{num}":
            return wid, url
    elif platform == "douyin":
        if wid.isdecimal() and url in (f"https://www.douyin.com/video/{wid}", f"https://www.douyin.com/note/{wid}"):
            return wid,url
    elif _source_id(wid) and _external_url(platform,wid,url):
        return wid,url
    return None


def _credit(row, wid, cid):
    link = f"https://superuser.com/questions/{wid}#comment{cid}_{wid}"
    license_url = row.get("license_url","")
    if row.get("url") != link or not isinstance(license_url,str) or not re.fullmatch(
            r"https://(?:creativecommons\.org/licenses/by-sa/(?:2\.5|3\.0|4\.0)/|superuser\.com/help/licensing)", license_url):
        return None
    return (link,public_excerpt(row.get("attribution")),public_excerpt(row.get("license")),license_url)


def sync_radar_evidence(db, root):
    if root is None:
        return
    root = Path(root).resolve()
    with closing(connect(db)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS need_radar_file (
            source TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)""")
        markers = dict(conn.execute("SELECT source,fingerprint FROM need_radar_file"))
    for path in sorted(root.glob("????-??-??/*/report.json")):
        day, mode = path.parent.parent.name, path.parent.name
        if mode not in ("daily","special") or not path.resolve().is_relative_to(root):
            continue
        source = day + "/" + mode
        stat = path.stat()
        fingerprint = f"{stat.st_mtime_ns}:{stat.st_size}"
        if markers.get(source) == fingerprint:
            continue
        try:
            report = checked_report(json.loads(path.read_text(encoding="utf-8")), day, mode)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        batches, credits = defaultdict(dict), {}
        for item in report["items"]:
            platform = item["platform"]
            identity = _identity(item)
            if not identity:
                continue
            wid, url = identity
            try:
                time = _stamp(_date(item.get("observed_at") or report.get("finished_at")))
            except (ValueError,TypeError):
                continue
            author = _source_id(item.get("author_key"))
            works = batches[platform,time]
            entry = works.setdefault(wid,(url,public_excerpt(item.get("title")),author,"official" if author else None,{}))
            for row in item.get("comments") or ():
                if not isinstance(row,dict):
                    continue
                cid = _source_id(row.get("id") or row.get("comment_id"))
                text = public_excerpt(row.get("text"))
                if not cid or not text:
                    continue
                if platform == "superuser":
                    credit = _credit(row,wid,cid)
                    if not credit:
                        continue
                    credits["ev_" + _digest([platform,wid,cid])[:32]] = credit
                entry[4].setdefault(cid,(text,_source_id(row.get("parent_id"))))
        prefix = "radar_" + _digest(source)[:16] + "_"
        with closing(connect(db)) as conn:
            previous = {r["run_id"]:(r["platform"],r["observed_at"]) for r in conn.execute(
                """SELECT DISTINCT r.run_id,s.platform,r.observed_at FROM need_run r JOIN need_work_seen s USING(run_id)
                WHERE r.origin='radar' AND substr(r.run_id,1,?)=?""",(len(prefix),prefix))}
        for (platform,time),works in batches.items():
            run_id = prefix + _digest([platform,time])[:24]
            previous.pop(run_id,None)
            checked = {wid:True for wid,entry in works.items() if entry[4]}
            _write_observations(db,platform,run_id,"radar",time,_digest(works),works,checked,0)
        for run_id,(platform,time) in previous.items():
            _write_observations(db,platform,run_id,"radar",time,_digest({}),{}, {},0)
        with closing(connect(db)) as conn, conn:
            conn.executemany("INSERT OR REPLACE INTO need_credit VALUES(?,?,?,?,?)",
                             ((key,*value) for key,value in credits.items()))
            conn.execute("INSERT OR REPLACE INTO need_radar_file VALUES(?,?)",(source,fingerprint))

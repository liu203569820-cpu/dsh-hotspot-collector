"""Run one bounded, model-free daily or extended observation of public sources."""
import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from functools import partial
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from douyin_evidence import evidence_score
from hotspot_radar_priority import calendar_offset, next_platform, official_rank
from hotspot_radar_reads import DayReads, post_keys, recently_read


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs" / "hotspot-radar"
DB = ROOT / "pipeline" / "data" / "workflow.sqlite3"
BJ = timezone(timedelta(hours=8))
TARGET = {"daily": 6, "special": 180}
SCENES = {
    "考试报名": ("报名", "审核", "缴费", "准考证", "证件照", "exam registration", "exam application"),
    "办事填表": ("表格", "填表", "材料", "申请", "提交", "签名", "登记", "spreadsheet", "excel", "signature", "form field"),
    "文件处理": ("文件", "上传", "压缩", "转换", "分辨率", "文档", "导出", "pdf", "file", "folder", "upload", "conversion", "backup"),
    "设备使用": ("设备", "手机", "电脑", "闪退", "系统更新", "兼容", "摄像头", "windows", "keyboard", "laptop", "driver", "phone", "monitor", "device"),
    "生活服务": ("就医", "预约", "出行", "停车", "报销", "配送", "排队", "appointment", "parking", "booking"),
    "开发调试": ("编译", "插件", "构建", "报错", "部署", "运行时", "sdk", "构建失败", "compile", "build", "plugin", "debug", "runtime"),
    "社群协作": ("群聊", "频道", "活动报名", "通知", "协作", "提醒", "排班", "打卡", "calendar", "notification", "collaborat", "meeting"),
}
PUBLIC_FIELDS = ("platform","id","title","url","kind","rank","metric","metric_name","observed_at",
                 "published_at","updated_at","seed","scene","attribution","license","license_url")


def now():
    return datetime.now(BJ).isoformat(timespec="seconds")


def seeds_for(day):
    scenes = list(SCENES)
    start = day.toordinal() % len(scenes)
    return [scenes[(start + step) % len(scenes)] for step in (0, 2, 4)]


def seed_plan(root, day):
    seeds = seeds_for(day)
    yesterday = (day - timedelta(days=1)).isoformat()
    for mode in ("daily","special"):
        file = Path(root)/yesterday/mode/"report.json"
        if not file.exists():
            continue
        try:
            previous = json.loads(file.read_text(encoding="utf-8"))
        except (OSError,ValueError):
            continue
        brief = previous.get("agent_brief")
        if previous.get("date") != yesterday or previous.get("mode") != mode or not brief or brief.get("source") != "DSH":
            continue
        focus = brief.get("next_focus") or {}
        scene, link = focus.get("scene"), focus.get("evidence_url")
        if isinstance(scene,str) and scene in SCENES and link in {r.get("url") for r in previous.get("items",[])} and link:
            # One slot can be steered. The other two and the open discovery slot retain their role.
            return {"seeds":([scene]+[s for s in seeds if s != scene])[:3], "focus_source":{
                    "date":yesterday,"mode":mode,"scene":scene,"evidence_url":link}}
        break
    return {"seeds":seeds,"focus_source":None}


def scene_of(row, seeds):
    text = (row.get("title","") + " " + (row.get("excerpt") or row.get("summary") or "")).casefold()
    matches = {s: sum(word in text for word in (s, *SCENES[s])) for s in SCENES}
    best = max((*seeds, *SCENES), key=matches.get)
    if matches[best]:
        return best
    return row["seed"] if row.get("seed") in seeds else "开放发现"


class BatchBusy(RuntimeError):
    pass


@contextmanager
def batch_lock(directory):
    # OS releases the advisory lock on exit, even after an interrupted process.
    with (directory/"run.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BatchBusy("同一日期和模式的雷达正在采集。") from exc
        yield


def json_text(value):
    return json.dumps(value, ensure_ascii=False)


def public_fields(row):
    return {key: row[key] for key in PUBLIC_FIELDS if row.get(key) is not None}


def unique_candidates(rows, seeds):
    selected = []
    ids, urls = set(), set()
    for row in rows:
        platform = row.get("platform")
        wid = str(row.get("id") or "")
        url = (row.get("url") or "").strip()
        if not platform or not wid or not row.get("title"):
            continue
        key = (platform, wid)
        if key in ids or (url and (platform,url) in urls):
            continue
        ids.add(key)
        if url:
            urls.add((platform,url))
        selected.append({**row, "id":wid, "url":url, "scene":scene_of(row, seeds), "_order":len(selected)})
    return selected


def candidate_key(row):
    return row["platform"], row["id"]


def pick(rows, completed, counts, seeds, offset=0):
    # Allocate source first: an international open-discovery item must not
    # displace a domestic source just because that source only offers search.
    platform = next_platform({r["platform"] for r in rows}, counts, offset)
    rows = [r for r in rows if r["platform"] == platform]
    # Within this source every third successful slot tries open discovery.
    lane = "open" if completed % 3 == 2 else "scene"
    preferred = [r for r in rows if (not r.get("seed") if lane == "open" else r["scene"] in seeds)]
    if not preferred:
        lane = "scene" if lane == "open" else "open"
        preferred = rows
    def order(r):
        rank = official_rank(r)
        relevance = evidence_score(r["title"]) if lane == "scene" else 0
        return rank is None, rank or 0, -relevance, r["_order"]
    return min(preferred, key=order), lane


def get_state(conn, name):
    row = conn.execute("SELECT payload FROM state WHERE name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else None


def set_state(conn, name, value):
    conn.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (name, json_text(value)))


def read_discovery(conn, discover, db, day, mode, root):
    existing = get_state(conn, "discovery")
    if existing is not None:
        return existing
    plan = get_state(conn,"seed_plan") or seed_plan(root,day)
    if get_state(conn, "started"):
        result = {"candidates":[], "sources":[], "note":"上一次发现中断，平台回执未知；同批未重复发送。"}
    else:
        with conn:
            set_state(conn, "started", now())
            set_state(conn, "seed_plan", plan)
        try:
            candidates, sources = discover(db, deep=(mode == "special"), seeds=plan["seeds"])
            result = {"candidates":unique_candidates(candidates, plan["seeds"]), "sources":sources}
        except Exception as exc:
            result = {"candidates":[], "sources":[], "note":"来源发现失败：" + type(exc).__name__}
    result.update(plan)
    with conn:
        set_state(conn, "discovery", result)
    return result


def inspect_record(candidate, inspect):
    try:
        detail = inspect(candidate)
        url = detail.get("url") or candidate.get("url", "")
        host = urlsplit(url)
        quote = (detail.get("excerpt") or "").strip()
        comments = [c for c in (detail.get("comments") or []) if isinstance(c,dict) and c.get("text","").strip()]
        if detail.get("status") == "ok" and (not (quote or comments) or host.scheme not in ("http","https") or not host.hostname):
            return {"status":"metadata_only", "note":"缺少可回查的原帖正文或评论。"}
        safe = {k:detail[k] for k in ("status","details_method","note","platform_blocked","observed_at",
                                     "metric","metric_name","published_at","updated_at","title",
                                     "attribution","license","license_url") if k in detail}
        return {**safe, "url":url, "excerpt":quote, "comments":comments}
    except Exception as exc:
        return {"status":"unavailable", "note":"读取失败：" + type(exc).__name__}


def read_samples(conn, candidates, seeds, target, inspect, day, ledger, recent):
    with conn:
        unknown = json_text({"status":"interrupted","note":"上次读取未取得确定回执，同批不重复请求。"})
        conn.execute("UPDATE samples SET result=? WHERE result IS NULL", (unknown,))
    indexed = {candidate_key(row):row for row in candidates}
    records = [(indexed[(p, i)], lane, json.loads(data)) for p,i,lane,data in
               conn.execute("SELECT platform,work_id,lane,result FROM samples ORDER BY rowid")]
    visited = {candidate_key(row) for row,_,_ in records}
    aliases = {key: post_keys(*key, row.get("url")) for key, row in indexed.items()}
    reserved = ledger.keys()
    skipped = {key for key in indexed if key not in visited and aliases[key] & reserved}
    blocked = {r["platform"] for r,_,d in records if d.get("platform_blocked") or d.get("status") == "rate_limited"}
    blocked.update(r["platform"] for r in candidates if r.get("discovery_blocked"))
    counts = Counter(r["platform"] for r,_,_ in records)
    # A resolved share link may reveal a duplicate that had distinct provisional IDs.
    confirmed = {d["url"] for _,_,d in records if d.get("status") == "ok"}
    offset = calendar_offset(day, target)
    while len(confirmed) < target and len(records) < 2 * target:
        pool = [r for r in candidates if r.get("can_inspect", True)
                and (r["platform"] not in blocked or (r["platform"] in ("dcloud","miniprogram_github","superuser","zhihu") and r.get("summary")))
                and candidate_key(r) not in visited and candidate_key(r) not in skipped and r["url"] not in confirmed]
        if not pool:
            break
        # Search results can contain old originals even when the query is new.
        # Spend the available reads on new candidates first; then allow cross-day follow-up.
        fresh = [r for r in pool if not aliases[candidate_key(r)] & recent]
        if fresh:
            pool = fresh
        row, lane = pick(pool, len(confirmed), counts, seeds, offset)
        key = candidate_key(row)
        if not ledger.reserve(*key, row["url"], lane):
            skipped.add(key)
            continue
        # After a GitHub rate limit, the list has already provided these issue bodies.
        # Suppress all further comment requests while preserving the observed bodies.
        request = {**row, "follow_comments":False,"follow_answers":False} if row["platform"] in blocked else row
        detail = inspect_record(request, inspect)
        if detail.get("status") == "ok":
            observed = aliases[key] | post_keys(*key, detail["url"])
            detail["recent_revisit"] = bool(observed & recent)
        ledger.finish(*key, detail)
        if detail.get("status") == "ok":
            confirmed.add(detail["url"])
        if detail.get("platform_blocked") or detail.get("status") == "rate_limited":
            blocked.add(row["platform"])
        records.append((row, lane, detail))
        visited.add(key)
        counts[row["platform"]] += 1
    return records, {"same_day_skipped":len(skipped),
                     "recent_revisits":sum(bool(d.get("recent_revisit")) for _,_,d in records if d["status"] == "ok")}


def previous_observation(root, day, mode, items, seeds):
    files = sorted((p for p in root.glob("????-??-??/" + mode + "/report.json")
                    if p.parents[1].name < day.isoformat()), reverse=True)
    for path in files:
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if old["status"] != "complete" or old.get("seeds") != seeds or old["planned"] != TARGET[mode]:
                continue
            old_ids = {candidate_key(r) for r in old["items"]}
            current_ids = {candidate_key(r) for r in items}
            return {"date":old["date"],"recurring":len(current_ids & old_ids),"first_in_comparison":len(current_ids - old_ids)}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def assemble(root, day, mode, started, discovery, records):
    items, issues = [], []
    if discovery.get("note"):
        issues.append({"platform":"all","status":"unavailable","message":discovery["note"]})
    for row, lane, detail in records:
        if detail.get("status") == "ok":
            items.append({**public_fields(row), **detail, "lane":lane})
        else:
            issues.append({"platform":row["platform"],"id":row["id"],"status":detail.get("status","unknown"),
                           "message":detail.get("note","没有可核对的正文或评论。")})
    candidates = discovery["candidates"]
    counts = Counter(r["platform"] for r in items)
    sources = [dict(s, inspected=counts[s["platform"]],
                    kind_counts=dict(Counter(r["kind"] for r in candidates if r["platform"] == s["platform"])))
               for s in discovery["sources"]]
    taken = {candidate_key(r) for r in items}
    leads, per_source = [], Counter()
    for row in candidates:
        p = row["platform"]
        if row["url"] and candidate_key(row) not in taken and per_source[p] < 5:
            leads.append(public_fields(row))
            per_source[p] += 1
    grouped = defaultdict(list)
    for item in items:
        grouped[item["scene"]].append(item)
    directions = sorted(({"scene":key, "posts":len(group), "platforms":sorted({r["platform"] for r in group})}
                        for key,group in grouped.items()), key=lambda d:-d["posts"])
    highlights = []
    for platform in counts:
        group = [r for r in items if r["platform"] == platform]
        best = max(group, key=lambda r:evidence_score(r["title"]+" "+r["excerpt"]+" "+" ".join(c["text"] for c in r["comments"])))
        # Use the post author's own excerpt when available, retaining their attribution.
        highlights.append({**public_fields(best),"quote":best["excerpt"] or best["comments"][0]["text"]})
    size, target = len(items), TARGET[mode]
    status = "complete" if size == target else ("partial" if size or candidates else "failed")
    comments = sum(len(r["comments"]) for r in items)
    return {"version":1,"date":day.isoformat(),"mode":mode,"status":status,"started_at":started,"finished_at":now(),
            "planned":target,"attempted":len(records),"inspected":size,"candidate_count":len(candidates),
            "seeds":discovery.get("seeds",seeds_for(day)),"focus_source":discovery.get("focus_source"),
            "sources":sources,"items":items,"leads":leads,"issues":issues,"directions":directions,
            "highlights":highlights,"lane_counts":dict(Counter(r["lane"] for r in items)),
            "depth_counts":{"with_comments":sum(bool(r["comments"]) for r in items),"comments":comments,
                            "body_only":sum(not r["comments"] for r in items)},
            "comparison":previous_observation(root, day, mode, items, discovery.get("seeds",seeds_for(day))) if size == target else None,
            "summary":f"发现 {len(candidates)} 个去重候选，实读 {size}/{target} 篇独立原帖，覆盖 {len(counts)} 个实读来源，"
                      f"取得 {comments} 条评论。平台榜单、场景检索、仓库近期更新与已知原帖回访各有取样范围。"
                      "采样时间表示本次看到的时间；具体内容的日期以原帖发布时间或更新时间为准。"}


def run_batch(root, day, mode, db, discover, inspect, render):
    out = Path(root)/day.isoformat()/mode
    out.mkdir(parents=True, exist_ok=True)
    with batch_lock(out):
        path = out/"report.json"
        if path.exists():
            report = json.loads(path.read_text(encoding="utf-8"))
        else:
            with closing(sqlite3.connect(out/"progress.sqlite3")) as conn:
                conn.executescript("""CREATE TABLE IF NOT EXISTS state(name TEXT PRIMARY KEY, payload TEXT);
                    CREATE TABLE IF NOT EXISTS samples(platform TEXT, work_id TEXT, lane TEXT, result TEXT,
                        PRIMARY KEY(platform,work_id));""")
                discovery = read_discovery(conn, discover, db, day, mode, root)
                ledger = DayReads(conn, out.parent, mode)
                records, dedup = read_samples(conn, discovery["candidates"], discovery.get("seeds",seeds_for(day)),
                                              TARGET[mode], inspect, day, ledger, recently_read(Path(root), day))
                report = assemble(Path(root), day, mode, get_state(conn,"started"), discovery, records)
                report["dedup"] = dedup
                report["summary"] += (f" 当日已有读取记录而跳过 {dedup['same_day_skipped']} 篇候选，"
                                      f"本批实读中有 {dedup['recent_revisits']} 篇属于近 7 天原帖回访。")
            tmp = out/"report.json.tmp"
            tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
            os.replace(tmp, path)
        render(report, out)
        return report


def main():
    parser = argparse.ArgumentParser(description="按北京时间采样并生成每日热点地图或30倍专项地图；同一批重复执行复用回执。")
    parser.add_argument("--mode", choices=TARGET, default="daily")
    parser.add_argument("--date", type=date.fromisoformat, default=datetime.now(BJ).date())
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--allow-network", action="store_true", help="允许本次批次联网读取已接入的数据源")
    args = parser.parse_args()
    saved = (args.out / args.date.isoformat() / args.mode / "report.json").is_file()
    if not saved and not args.allow_network:
        parser.error("新采集须显式传入 --allow-network。已有日报可通过 /radar 查看。")
    if args.date != datetime.now(BJ).date() and not saved:
        parser.error("不能将当前采样回填成其他日期，只能读取该日已生成的报告。")
    from hotspot_radar_sources import collect_candidates, inspect_candidate
    from hotspot_radar_map import render_report
    try:
        discover = partial(collect_candidates, cache_dir=args.out / args.date.isoformat())
        report = run_batch(args.out, args.date, args.mode, args.db, discover, inspect_candidate, render_report)
    except BatchBusy as exc:
        parser.exit(3, str(exc)+"\n")
    if sys.stdout is not None:
        print(json_text({key:report[key] for key in ("date","mode","status","planned","inspected","attempted","summary")}))
    return 2 if report["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Read-only calendar rollups over all recorded hotspot evidence."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from hotspot_radar_day import PostIdentities, archive_calendar, build_day, read_day


MAX_RANGE_DAYS = 366


def build_range(root, start: date, end: date, mode="all", local_reports=None):
    if mode not in ("all","daily","special"):
        raise ValueError("无效的归档模式。")
    if type(start) is not date or type(end) is not date:
        raise ValueError("请选择起止日期。")
    span = (end - start).days + 1
    if span < 1:
        raise ValueError("开始日期不能晚于结束日期。")
    if span > MAX_RANGE_DAYS:
        raise ValueError(f"请选择最多 {MAX_RANGE_DAYS} 天的区间。")

    root = Path(root).resolve()
    identities = PostIdentities()
    daily = []
    platforms = {}
    calendar = archive_calendar(root, mode)
    for offset in range(span):
        day = (start + timedelta(days=offset)).isoformat()
        report = read_day(root, day, mode, (local_reports or {}).get(day), calendar)
        if report is None:
            daily.append((day, "missing", {}, [], None))
            continue
        status = report["status"]
        sources = {s["platform"]:s for s in report["sources"]}
        comments = report["depth_counts"]["comments"]
        platforms.update(dict.fromkeys(sources))
        records = []
        for item in report["items"]:
            for alias in item["post_aliases"]:
                post_key = identities.register(alias["platform"], alias["id"], alias["url"])
            for scope in item["observation_scopes"]:
                records.append((scope["platform"], scope["scene"], post_key))
        daily.append((day, status, sources, records, comments))

    days = []
    unique_posts = set()
    cells = defaultdict(set)
    cell_days = defaultdict(list)
    cell_counts = Counter()
    scene_counts = Counter()
    report_days = observed_days = post_total = comment_total = 0
    known_comments = True
    # Resolve aliases after reading every day: a later returned URL can link two earlier IDs.
    for day, status, sources, records, comments in daily:
        by_source, by_scene, by_cell = defaultdict(set), defaultdict(set), defaultdict(set)
        seen = set()
        for platform, scene, alias in records:
            key = identities.root(alias)
            seen.add(key)
            by_source[platform].add(key)
            by_scene[scene].add(key)
            by_cell[platform, scene].add(key)
        has_count = status == "complete" or (
            status == "partial" and (bool(seen) or any(s["observed"] for s in sources.values())))
        if status in {"complete", "partial", "failed"}:
            report_days += 1
        if has_count:
            observed_days += 1
            post_total += len(seen)
            unique_posts.update(seen)
            if comments is None:
                known_comments = False
            else:
                comment_total += comments
            for cell, keys in by_cell.items():
                cells[cell].update(keys)
                cell_counts[cell] += len(keys)
                cell_days[cell].append(day)
                scene_counts[cell[1]] += len(keys)
        platform_counts = dict.fromkeys(platforms)
        if has_count:
            for p, source in sources.items():
                if by_source[p] or source["observed"]:
                    platform_counts[p] = len(by_source[p])
        days.append({"date": day, "status": status, "inspected": len(seen) if has_count else None,
                     "comments": comments if has_count else None, "platforms": platform_counts,
                     "source_status": {p: sources[p]["status"] if p in sources else "missing" for p in platforms},
                     "scenes": {scene: len(keys) for scene, keys in by_scene.items()} if has_count else {}})

    matrix = [{"platform": p, "scene": scene, "unique_posts": len(keys), "observations": cell_counts[p, scene],
               "dates": cell_days[p, scene]} for (p, scene), keys in cells.items()]
    return {"mode": mode, "start": start.isoformat(), "end": end.isoformat(), "days": days,
            "platforms": list(platforms), "scenes": [s for s, _ in scene_counts.most_common()], "matrix": matrix,
            "totals": {"calendar_days": span, "report_days": report_days, "observed_days": observed_days,
                       "unique_posts": len(unique_posts) if observed_days else None,
                       "post_observations": post_total if observed_days else None,
                       "comment_observations": comment_total if observed_days and known_comments else None}}

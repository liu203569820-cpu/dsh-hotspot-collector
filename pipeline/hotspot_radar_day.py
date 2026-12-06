"""Merge archived collection evidence for one Beijing reporting date without rewriting the archives."""
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


OBSERVABLE = {"ok", "empty", "metadata_only"}
READ_FAILURES = {"rate_limited", "unavailable", "auth_required", "access_denied", "interrupted", "failed", "skipped"}


def post_url(value):
    if not isinstance(value, str):
        raise ValueError("缺少原帖链接")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ValueError("原帖链接无效")
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None and parts.port != (443 if parts.scheme == "https" else 80):
        host += f":{parts.port}"
    fields = []
    for field in parts.query.split("&"):
        key = field.partition("=")[0].lower()
        if not key.startswith("utm_") and key not in {"fbclid", "gclid"}:
            fields.append(field)
    fragment = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    return urlunsplit((parts.scheme, host, parts.path or "/", "&".join(fields), fragment))


class PostIdentities:
    """Source IDs survive a changed URL. A shared canonical URL can join sources."""
    def __init__(self):
        self.parents = {}

    def root(self, key):
        while key in self.parents:
            parent = self.parents[key]
            if parent in self.parents:
                self.parents[key] = self.parents[parent]
            key = self.parents[key]
        return key

    def register(self, platform, work_id, url):
        original = self.root(("url", post_url(url)))
        if type(work_id) in (str, int) and str(work_id):
            alias = self.root(("id", platform, str(work_id)))
            if alias != original:
                self.parents[alias] = original
        return original


def checked_report(report, day, mode=None):
    if (not isinstance(report, dict) or report.get("date") != day
            or (mode is not None and report.get("mode") != mode)
            or report.get("status") not in {"complete", "partial", "failed"}):
        raise ValueError("报告归档不匹配")
    items, sources = report["items"], report["sources"]
    if not isinstance(items, list) or not isinstance(sources, list):
        raise ValueError("报告缺少观测记录")
    if "inspected" in report and (type(report["inspected"]) is not int or report["inspected"] != len(items)):
        raise ValueError("实读记录数无法核对")
    if report["status"] == "failed" and items:
        raise ValueError("失败报告包含实读记录")
    for source in sources:
        if not isinstance(source["platform"], str) or not source["platform"] or not isinstance(source["status"], str):
            raise ValueError("来源状态无效")
    for item in items:
        post_url(item["url"])
        if not isinstance(item["platform"], str) or not item["platform"] or not isinstance(item.get("scene") or "", str):
            raise ValueError("原帖缺少来源或场景")
        if isinstance(item.get("comments"), list) and any(not isinstance(c, (str, dict)) for c in item["comments"]):
            raise ValueError("评论记录无效")
    if not isinstance(report.get("issues", []), list) or any(not isinstance(i, dict) for i in report.get("issues", [])):
        raise ValueError("读取状态记录无效")
    return report


def _comment_key(comment, occurrences):
    identifier = comment.get("id", comment.get("comment_id"))
    if type(identifier) in (str, int) and str(identifier):
        # Keys are already scoped to a single original post. Two connectors
        # reading the same thread can return the same native reply ID.
        return ("id", str(identifier))
    if comment.get("url"):
        # The fragment can be the only identifier of the comment on the original page.
        return ("url", str(comment["url"]))
    # Legacy returns may have only excerpts. Preserve multiplicity within each
    # snapshot; a repeated identical snapshot must not add the same entries again.
    snapshot = json.dumps(comment, ensure_ascii=False, sort_keys=True)
    occurrences[snapshot] += 1
    return ("snapshot", snapshot, occurrences[snapshot])


def merge_items(items):
    identities = PostIdentities()
    groups = defaultdict(list)
    aliases = [identities.register(i["platform"], i.get("id"), i["url"]) for i in items]
    for alias, item in zip(aliases, items):
        groups[identities.root(alias)].append(item)

    merged = []
    for observations in groups.values():
        work = dict(observations[0])
        scopes, originals, keys, excerpts, comments = {}, {}, {}, {}, {}
        for item in observations:
            platform = item["platform"]
            scopes[platform, item.get("scene") or "开放发现"] = None
            originals[item["url"]] = None
            keys[platform, str(item.get("id") or ""), item["url"]] = None
            if item.get("excerpt"):
                excerpts[item["excerpt"]] = None
            for k, v in item.items():
                if not work.get(k) and v:
                    work[k] = v
            occurrences = Counter()
            for value in item.get("comments") or []:
                comment = value if isinstance(value, dict) else {"text": value}
                key = _comment_key(comment, occurrences)
                if key not in comments:
                    comments[key] = dict(comment)
                else:
                    for k, v in comment.items():
                        if not comments[key].get(k) and v:
                            comments[key][k] = v
        work.update(scene=next(iter(scopes))[1], comments=list(comments.values()),
                    original_urls=list(originals), excerpts=list(excerpts),
                    observation_scopes=[{"platform": p, "scene": s} for p,s in scopes],
                    post_aliases=[{"platform": p, "id": i, "url": u} for p,i,u in keys])
        merged.append(work)
    return merged, identities


def _source_rows(reports, items):
    rows, notes = {}, defaultdict(dict)
    statuses = defaultdict(set)
    for report in reports:
        read = {i["platform"] for i in report["items"]}
        states = {s["platform"]: s["status"] for s in report["sources"]}
        for p in read:
            states.setdefault(p, "ok")
        for issue in report.get("issues", []):
            p, state = issue.get("platform"), issue.get("status")
            if p in states and state in READ_FAILURES:
                states[p] = "partial" if p in read else state
        for source in report["sources"]:
            p = source["platform"]
            rows.setdefault(p, {"platform": p})
            note = source.get("note") or source.get("reason")
            if note:
                notes[p][str(note)] = None
        for platform, state in states.items():
            rows.setdefault(platform, {"platform": platform})
            statuses[platform].add(state)
    counts = Counter(p for item in items for p in {s["platform"] for s in item["observation_scopes"]})
    for platform, row in rows.items():
        states = statuses[platform]
        if len(states) == 1:
            chosen = next(iter(states))
        elif states <= OBSERVABLE:
            chosen = "ok" if counts[platform] or "ok" in states else "metadata_only" if "metadata_only" in states else "empty"
        else:
            chosen = "partial"
        row.update(status=chosen, inspected=counts[platform], note=" ".join(notes[platform]),
                   observed=bool(counts[platform]) or bool(states & OBSERVABLE))
    return list(rows.values())


def _combine(day, reports, invalid):
    items, identities = merge_items([item for report in reports for item in report["items"]])
    statuses = {r["status"] for r in reports}
    if not reports:
        status = "invalid"
    elif invalid or len(statuses) > 1:
        status = "partial"
    else:
        status = next(iter(statuses))
    sources = _source_rows(reports, items)
    comments = sum(len(i["comments"]) for i in items)
    incomplete = any(not isinstance(i.get("comments"), list) for r in reports for i in r["items"])
    if incomplete:
        count = reports[0].get("depth_counts", {}).get("comments") if len(reports) == 1 else None
        comments = count if type(count) is int and count >= comments else None
    # Only show candidate links that have not already become an inspected original.
    leads = []
    seen_leads = set()
    candidates = []
    for report in reports:
        for lead in report.get("leads", []):
            try:
                key = identities.register(lead["platform"], lead.get("id"), lead["url"])
            except (ValueError, TypeError, KeyError):
                continue
            candidates.append((key, lead))
    read_keys = {identities.root(("url", post_url(i["url"]))) for i in items}
    for key, lead in candidates:
        key = identities.root(key)
        if key not in read_keys and key not in seen_leads:
            leads.append(lead)
            seen_leads.add(key)
    issues = [i for r in reports for i in r.get("issues", [])]
    if invalid:
        issues.append({"platform":"all", "status":"invalid", "message":"部分归档无法读取，已保留能核对的观测。"})
    briefs = [{"agent_brief":r["agent_brief"], "evidence_reviews":r.get("evidence_reviews", {})}
              for r in reports if isinstance(r.get("agent_brief"), dict)]
    summary = "按北京时间汇总当天的采集记录。同一原帖在当天合并展示，可展开核对原话与评论。"
    audited = [r for r in reports if r.get("date") == day and isinstance(r.get("dedup"), dict)]
    stats = {}
    if audited:
        for key in ("same_day_skipped", "recent_revisits"):
            stats[key] = sum(r["dedup"].get(key, 0) for r in audited)
        summary += f" 有去重回执的批次合计跳过已读候选 {stats['same_day_skipped']} 篇次，跨日回访 {stats['recent_revisits']} 篇次。"
        searches = [s["discovery_requests"] for r in audited for s in r.get("sources", [])
                    if isinstance(s.get("discovery_requests"), dict)]
        if searches:
            stats["discovery"] = {k:sum(s.get(k,0) for s in searches)
                                  for k in ("dispatched", "reused", "suppressed", "failed")}
            summary += (f" 平台查询新发起 {stats['discovery']['dispatched']} 次，"
                        f"复用已有结果 {stats['discovery']['reused']} 次。")
    return {"version":1, "date":day, "mode":"all", "status":status, "inspected":len(items),
            "items":items, "sources":sources, "issues":issues, "leads":leads, "agent_briefs":briefs,
            "seeds":list(dict.fromkeys(s for r in reports for s in r.get("seeds", []))),
            "depth_counts":{"comments":comments, "with_comments":sum(bool(i["comments"]) for i in items)},
            "summary":summary, **({"dedup":stats} if audited else {})}


def _item_day(item, fallback):
    try:
        stamp = datetime.fromisoformat(item.get("observed_at"))
        if stamp.tzinfo:
            return stamp.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    except (TypeError, ValueError):
        pass
    return fallback


@lru_cache(maxsize=2048)
def _archive_days(path, mtime_ns, size):
    # Cache dates only. Changing a receipt invalidates this small index entry.
    fallback = path.parent.parent.name
    payload = checked_report(json.loads(path.read_text(encoding="utf-8")), fallback, path.parent.name)
    days = {fallback}
    for group in ("items", "leads"):
        days.update(_item_day(item, fallback) for item in payload.get(group, []) if isinstance(item, dict))
    return tuple(sorted(days))


def archive_calendar(root, mode="all"):
    index = defaultdict(list)
    for path in sorted(root.glob("*/*/report.json")):
        if mode != "all" and path.parent.name != mode:
            continue
        fallback = path.parent.parent.name
        try:
            if date.fromisoformat(fallback).isoformat() != fallback or not path.resolve().is_relative_to(root):
                continue
        except (ValueError, OSError):
            continue
        try:
            stat = path.stat()
            days = _archive_days(path, stat.st_mtime_ns, stat.st_size)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            days = (fallback,)
        for day in days:
            index[day].append(path)
    return index


def _on_date(payload, day):
    base = payload["date"]
    items = [i for i in payload["items"] if _item_day(i, base) == day]
    leads = [i for i in payload.get("leads", []) if isinstance(i, dict) and _item_day(i, base) == day]
    report = dict(payload, items=items, leads=leads)
    if len(items) != len(payload["items"]):
        report.pop("depth_counts", None)
    if base != day:
        # Only attribute actually observed sources to a spillover date.
        states = {i["platform"]:"metadata_only" for i in leads}
        states.update({i["platform"]:"ok" for i in items})
        report.update(issues=[], sources=[{"platform":p,"status":s} for p,s in states.items()])
    return report


def read_day(root, day, mode="all", local_report=None, calendar=None):
    """A damaged archive is reported alongside good archives without losing their evidence."""
    problems = (ValueError, TypeError, KeyError, AttributeError, OSError, RuntimeError)
    reports, invalid = [], False
    try:
        files = (archive_calendar(root, mode) if calendar is None else calendar).get(day, [])
        for path in files:
            try:
                if not path.resolve().is_relative_to(root):
                    raise ValueError("报告路径超出目录")
                payload = json.loads(path.read_text(encoding="utf-8"))
                reports.append(_on_date(checked_report(payload, path.parent.parent.name, path.parent.name), day))
            except FileNotFoundError:
                continue
            except problems:
                invalid = True
    except problems:
        invalid = True
    if mode == "all" and local_report is not None:
        try:
            reports.append(checked_report(local_report, day))
        except problems:
            invalid = True
    return _combine(day, reports, invalid) if reports or invalid else None


def build_day(root, day: date, local_report=None):
    if type(day) is not date:
        raise ValueError("请选择观察日期。")
    return read_day(Path(root).resolve(), day.isoformat(), local_report=local_report)

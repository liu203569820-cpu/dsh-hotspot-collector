"""把官方 CLI 的只读样本整理为微程线索，并复用管线已有的来源健康事件。"""

import json
from datetime import datetime, timezone


def search_terms(values):
    if not isinstance(values, (list, tuple)) or not all(isinstance(term, str) for term in values):
        raise ValueError("抖音关键词必须是字符串列表")
    terms = list(dict.fromkeys(" ".join(term.split()) for term in values))
    if not terms or any(not term for term in terms):
        raise ValueError("抖音关键词不能为空")
    return terms


def collect_discovery(source, keywords, collect, **options):
    terms = search_terms(keywords if keywords is not None else source.get("search_terms"))
    samples = []
    stop_reason = None
    for term in terms:
        if stop_reason:
            samples.append({"keyword": term, "state": "not_run", "works": [], "comments": [],
                            "checks": [{"operation": "search", "state": "not_run", "count": None, "code": stop_reason}]})
            continue
        result = collect(term, **options)
        samples.append(result)
        stop_reason = next((check["state"] for check in result["checks"]
            if check["state"] in {"auth_required", "rate_limited", "unavailable", "budget_exceeded"}), None)
    events, report = summarize_samples(samples, source)
    report.update(publish_time=options["publish_time"], sort_type=options["sort_type"], search_types=list(options["search_types"]))
    report["sampling"] = {key: options[key] for key in ("limit", "comment_limit", "reply_limit", "comment_pages", "reply_threads") if key in options}
    return events, report


def summarize_samples(samples, source):
    queries = []
    works = {}
    seen_comments = set()
    events = []
    for sample in samples:
        keyword = sample["keyword"]
        checks = [{key: check[key] for key in ("operation", "state", "count", "nontext_count", "code", "video_id", "parent_id", "page") if key in check}
                  for check in sample["checks"]]
        state = sample["state"]
        retrieved = sample["works"]
        known = bool(retrieved) or state in ("ok", "empty") or any(
            "search" in check["operation"] and check["state"] in ("ok", "empty") for check in checks
        )
        work_ids = list(dict.fromkeys(work["video_id"] for work in retrieved))
        queries.append({"keyword": keyword, "state": state, "work_count": len(work_ids) if known else None,
                        "distinct_commenters": sample.get("distinct_commenters"), "checks": checks})
        if "stops" in sample:
            queries[-1]["stops"] = sample["stops"]
        event = {"kind": "fetch", "id": f"{source['source_id']}/{keyword}", "source_tier": source["source_tier"]}
        if known:
            # 命中仅表示在关键词检索样本中出现，尚无需求强度或付费结论。
            items = [{"matches": True, "video_id": vid} for vid in work_ids]
            events.append(dict(event, status=200, body=json.dumps({"items": items})))
        elif state in ("not_run", "unsupported_filter"):
            events.append(dict(event, skipped=f"{state}: {checks[0]['code']}"))
        elif state != "partial":
            events.append(dict(event, error=state))
        if state == "partial":
            for check in checks:
                if check["state"] in ("ok", "empty"):
                    continue
                scope = "/".join(str(check[key]) for key in ("operation", "video_id", "parent_id", "page") if check.get(key))
                reason = {"skipped": check["state"]} if check["state"] == "unsupported_filter" else {"error": check["state"]}
                events.append(dict(event, id=f"{event['id']}/{scope}", **reason))

        for work in retrieved:
            vid = work["video_id"]
            if vid not in works:
                works[vid] = {key: work[key] for key in ("video_id", "kind", "title", "url")}
                works[vid].update(keywords=[], comments=[])
            if work.get("published_at"):
                works[vid]["published_at"] = work["published_at"]
            if work.get("origin") == "provided_url":
                works[vid]["origin"] = "provided_url"
            if keyword not in works[vid]["keywords"]:
                works[vid]["keywords"].append(keyword)
        for comment in sample["comments"]:
            key = (comment["video_id"], comment["comment_id"])
            if key in seen_comments or key[0] not in works:
                continue
            seen_comments.add(key)
            works[key[0]]["comments"].append({field: comment.get(field) for field in ("comment_id", "parent_id", "text")})

    return events, {"source_id": source["source_id"], "observed_at": datetime.now(timezone.utc).isoformat(),
                    "queries": queries, "works": list(works.values())}

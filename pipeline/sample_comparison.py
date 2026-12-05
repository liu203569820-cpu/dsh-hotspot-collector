"""Compare bounded search observations only when their collection settings match."""
from datetime import datetime


def _stamp(report):
    try:
        value = datetime.fromisoformat(report["observed_at"].replace("Z", "+00:00"))
        return value if value.utcoffset() is not None else None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _signature(report):
    sampling = report.get("sampling") or {}
    limits = tuple(sampling.get(key) for key in ("limit", "comment_limit", "reply_limit", "comment_pages"))
    queries = report.get("queries") or []
    kinds = tuple(report.get("search_types") or ())
    if not queries or not kinds or None in limits or not report.get("source_id"):
        return None
    return (report["source_id"], tuple(q.get("keyword") for q in queries), kinds,
            report.get("publish_time"), report.get("sort_type"), limits, sampling.get("reply_threads", 1))


def _complete(report):
    return bool(report.get("queries")) and all(
        q.get("state") in ("ok", "empty") and q.get("checks") and
        all(c.get("state") in ("ok", "empty") for c in q["checks"])
        for q in report["queries"]
    )


def _ids(report):
    works = set()
    comments = set()
    for work in report.get("works", []):
        vid = work["video_id"]
        works.add(vid)
        comments.update((vid, comment["comment_id"]) for comment in work.get("comments", []))
    return works, comments


def compare_samples(current_discovery, earlier_discoveries):
    if not _complete(current_discovery):
        return {"state": "partial"}
    signature = _signature(current_discovery)
    observed = _stamp(current_discovery)
    if signature is None or observed is None:
        return {"state": "no_baseline"}
    previous, previous_at = None, None
    for candidate in earlier_discoveries:
        if not _complete(candidate) or _signature(candidate) != signature:
            continue
        stamp = _stamp(candidate)
        if stamp is not None and stamp < observed and (previous_at is None or previous_at < stamp):
            previous, previous_at = candidate, stamp
    if previous is None:
        return {"state": "no_baseline"}
    works, comments = _ids(current_discovery)
    old_works, old_comments = _ids(previous)
    return {"state": "comparable", "previous_at": previous["observed_at"],
            "new_works": len(works - old_works), "recurring_works": len(works & old_works),
            "new_comments": len(comments - old_comments)}

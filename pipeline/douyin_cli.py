"""Bounded, read-only Douyin Open CLI sampling. The caller opts into network access."""
import itertools
import json
import math
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from douyin_evidence import PROMOTION, evidence_score, text_key


SEARCH_TYPES = ("video", "image-text")
SUCCESS = {"ok", "empty"}
STOP = {"auth_required", "rate_limited", "unavailable", "command_unavailable"}
# The 1.0.12 release dropped video get and both comment commands used by sampling.
PROJECT_CLI_RELEASE = "1.0.10"
_NON_TEXT_COMMENT = object()


def _executable():
    local = os.environ.get("LOCALAPPDATA")
    if local:
        root = Path(local) / "douyin-open-cli"
        pinned = root / "releases" / PROJECT_CLI_RELEASE / "unpacked" / "douyin-open-cli.exe"
        if pinned.is_file():
            return str(pinned)
        installed = root / "bin" / "douyin-open-cli.exe"
        if installed.is_file():
            return str(installed)
    return shutil.which("douyin-open-cli")


def _field(obj, *keys):
    return next((obj[k] for k in keys if obj.get(k) is not None), None)


def _identifier(value):
    if isinstance(value, (str, int)) and re.fullmatch(r"[1-9][0-9]{0,24}", str(value)):
        return str(value)
    return None


def parse_work_reference(value):
    """Accept a canonical Douyin work link or a supplied work ID, never dereference an arbitrary URL."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if re.fullmatch(r"[1-9][0-9]{14,19}", value):
        kind, vid = "video", value
    else:
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if url.scheme != "https" or url.netloc.lower() not in ("douyin.com", "www.douyin.com"):
            return None
        path = re.fullmatch(r"/(video|note)/([1-9][0-9]{14,19})/?", url.path)
        if not path:
            return None
        kind, vid = path.groups()
    return {"video_id": vid, "kind": "image-text" if kind == "note" else "video",
            "title": "指定原作品", "origin": "provided_url", "url": f"https://www.douyin.com/{kind}/{vid}"}


def _published_at(value):
    try:
        raw = str(value)
        if re.fullmatch(r"[0-9]{10}|[0-9]{13}", raw):
            seconds = int(raw) / (1000 if len(raw) == 13 else 1)
            if seconds <= 0:
                return None
            stamp = datetime.fromtimestamp(seconds, tz=timezone.utc)
        elif isinstance(value, str):
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
        else:
            return None
        return stamp.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _excerpt(value):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"https?://\S+|[\w.%-]+@[\w.-]+\.[a-zA-Z]{2,}|@[\w.-]+", "[已略]", value)
    value = re.sub(r"(?<!\d)(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}(?!\d)", "[已略]", value)
    value = re.sub(r"(?i)(?:微信(?:号)?|wechat|wxid|QQ号)\s*[:：=]\s*[a-z0-9_-]+", "[已略]", value)
    return " ".join(value.split())[:240]


def _envelopes(doc):
    # Inspect protocol envelopes only. User-generated content can contain arbitrary keys.
    queue = [doc]
    while queue:
        obj = queue.pop(0)
        yield obj
        for key in ("data", "result", "response", "body", "extra", "base_resp", "BaseResp", "error"):
            if isinstance(obj.get(key), dict):
                queue.append(obj[key])


def _failure(doc, exit_code):
    codes, messages = [], []
    failed = bool(exit_code)
    for obj in _envelopes(doc):
        if obj.get("ok") is False or obj.get("success") is False or obj.get("error"):
            failed = True
        for key in ("error_code", "err_no", "errcode", "status_code", "StatusCode", "code", "http_status"):
            val = obj.get(key)
            if val is None or str(val).lower() in {"0", "ok", "success", "200", ""}:
                continue
            failed = True
            codes.append(str(val))
        for key in ("message", "description", "error_description", "error_message", "status_msg", "StatusMessage", "detail"):
            if isinstance(obj.get(key), str):
                messages.append(obj[key])
    if not failed:
        return None
    diagnostic = " ".join(codes + messages).lower()
    if 'unknown command "' in diagnostic:
        state = "command_unavailable"
    elif "28001056" in codes:
        state = "api_retired"
    elif {"28003017", "28003018"}.intersection(codes) or re.search(r"rate.?limit|too many requests|频率|限流|\b429\b", diagnostic):
        state = "rate_limited"
    elif re.search(r"scope|forbidden|permission|access.denied|无权限|权限不足|\b403\b", diagnostic):
        state = "access_denied"
    elif re.search(r"auth_required|not.logged|unauthenticated|未登录|登录过期|\b401\b", diagnostic):
        state = "auth_required"
    elif re.search(r"timeout|unavailable|connect|network|\b50[234]\b", diagnostic):
        state = "unavailable"
    else:
        state = "error"
    # Opaque errors can contain credentials; persist numeric or conventional enum codes only.
    safe_code = next((s for s in codes if re.fullmatch(r"\d{1,10}|[A-Z][A-Z0-9_]{1,48}", s)), None)
    return state, safe_code or ("CLI_EXIT_" + str(exit_code) if exit_code else "REMOTE_ERROR")


def _fetch(executable, args, list_keys, timeout, *, paging=None):
    if not executable:
        return "unavailable", "CLI_NOT_FOUND", []
    try:
        result = subprocess.run([executable, *args], stdin=subprocess.DEVNULL, capture_output=True,
                                shell=False, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return "unavailable", "CLI_TIMEOUT", []
    except OSError:
        return "unavailable", "CLI_UNAVAILABLE", []
    try:
        # Successful results are on stdout; some failures only produce a JSON error on stderr.
        doc = json.loads(result.stdout or (result.stderr if result.returncode else b""))
    except (ValueError, UnicodeDecodeError):
        if result.returncode and b'unknown command "search"' in (result.stderr + result.stdout).lower():
            return "command_unavailable", "CLI_SEARCH_UNAVAILABLE", []
        return "invalid_response", "CLI_INVALID_JSON", []
    if not isinstance(doc, dict):
        return "invalid_response", "CLI_INVALID_ENVELOPE", []
    failure = _failure(doc, result.returncode)
    if failure:
        return *failure, []
    for obj in _envelopes(doc):
        for key in list_keys:
            rows = obj.get(key)
            if isinstance(rows, list):
                if paging is not None:
                    paging["more"] = str(_field(obj, "has_more", "HasMore")).lower()
                    token = _field(obj, "next_cursor", "cursor", "next_page_token", "NextCursor", "Cursor")
                    if token is not None and re.fullmatch(r"[0-9]{1,25}", str(token)):
                        paging["next"] = str(token)
                return ("ok" if rows else "empty"), None, rows
    return "invalid_response", "CLI_LIST_MISSING", []


def _work(item, kind):
    inner = _field(item, "aweme_info", "item_info", "video_info")
    if isinstance(inner, dict):
        item = inner
    video_id = _identifier(_field(item, "aweme_id", "item_id", "video_id", "id", "ItemId"))
    if video_id is None:
        return None
    path = "note" if kind == "image-text" else "video"
    work = {"video_id": video_id, "kind": kind, "url": f"https://www.douyin.com/{path}/{video_id}",
            "title": _excerpt(_field(item, "title", "desc", "item_title", "description", "Title"))}
    stamp = _published_at(_field(item, "create_time", "publish_time", "published_at", "CreateTime"))
    if stamp is not None:
        work["published_at"] = stamp
    return work


def _comment(item, work, parent_id):
    cid = _identifier(_field(item, "cid", "comment_id", "CommentId", "id"))
    if cid is None:
        return None
    text_keys = ("text", "Text", "content", "Content")
    raw = _field(item, *text_keys)
    if raw is not None and not isinstance(raw, str):
        return None
    body = _excerpt(raw)
    if not body:
        # Empty text and media-only rows occur in otherwise valid comment pages.
        if any(k in item for k in (*text_keys, "aweme_id", "image_list", "sticker")):
            return _NON_TEXT_COMMENT
        return None
    return {"video_id": work["video_id"], "comment_id": cid, "parent_id": parent_id,
            "text": body, "url": work["url"]}


def _reply_parent(roots):
    fallback = None
    for root, row in roots:
        n = _field(row, "reply_comment_total", "reply_count", "reply_total", "ReplyCount")
        inline = row.get("reply_comment")
        if isinstance(inline, list) and inline:
            return root["comment_id"]
        if str(n).isdecimal():
            if int(n) > 0:
                return root["comment_id"]
        elif fallback is None:
            # Real CLI rows can omit the total even when the separate reply query has data.
            fallback = root["comment_id"]
    return fallback


def _research_parents(roots, limit):
    candidates = []
    for comment, row in roots:
        text = comment["text"]
        total = _field(row, "reply_comment_total", "reply_count", "reply_total", "ReplyCount")
        known = str(total).isdecimal()
        positive = bool(row.get("reply_comment")) or (known and int(total) > 0)
        score = evidence_score(text)
        if PROMOTION.search(text) or (not positive and (known or not score)):
            continue
        candidates.append((score, positive, comment))
    selected, seen = [], set()
    for score, positive, comment in sorted(candidates, key=lambda item: item[:2], reverse=True):
        key = text_key(comment["text"])
        if not key or key in seen:
            continue
        selected.append(comment["comment_id"])
        seen.add(key)
        if len(selected) == limit:
            break
    return selected


def _count_arg(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")


def collect_douyin(keyword, *, limit=5, comment_limit=10, reply_limit=3, comment_pages=1, reply_threads=1,
                   search_types=SEARCH_TYPES, timeout=20.0, publish_time=None, sort_type=None):
    """Read one search page per kind and a bounded number of comment pages per work."""
    direct = parse_work_reference(keyword)
    if direct:
        keyword = direct["url"]
        if publish_time or not comment_limit:
            raise ValueError("原作品链接直接读取评论，请选择不限日期，一级评论上限须大于零")
    elif isinstance(keyword, str) and keyword.strip().lower().startswith(("http:", "https:")):
        raise ValueError("请提供抖音作品的 HTTPS 长链接或作品 ID")
    if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 128 or "\x00" in keyword:
        raise ValueError("keyword must be 1–128 characters")
    _count_arg(limit, "limit", 1, 20)
    _count_arg(comment_limit, "comment_limit", 0, 50)
    _count_arg(reply_limit, "reply_limit", 0, 50)
    _count_arg(comment_pages, "comment_pages", 1, 4)
    _count_arg(reply_threads, "reply_threads", 1, 3)
    research = reply_threads > 1 or comment_pages > 2
    kinds = tuple(dict.fromkeys(search_types))
    if not kinds or any(kind not in SEARCH_TYPES for kind in kinds):
        raise ValueError("unsupported search_types")
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ValueError("timeout must be within (0,120]")
    if publish_time is not None and (type(publish_time) is not int or publish_time not in (0, 1, 7, 180)):
        raise ValueError("publish_time must be 0, 1, 7, or 180")
    if sort_type is not None:
        _count_arg(sort_type, "sort_type", 0, 2)
    keyword = keyword.strip()
    binary = _executable()
    checks, works, comments, stops = [], {}, {}, []
    authors = set()
    author_coverage = 0

    def read(operation, flags, list_keys, formatter, cap, *, paging=None, **ids):
        state, code, raw = _fetch(binary, [*operation.split(), *flags], list_keys, timeout, paging=paging)
        parsed = []
        nontext = 0
        for row in raw[:cap]:
            if isinstance(row, dict):
                normalized = formatter(row)
                if normalized is _NON_TEXT_COMMENT:
                    nontext += 1
                elif normalized is not None:
                    parsed.append((normalized, row))
        if len(parsed) + nontext != min(len(raw), cap):
            state = "partial" if parsed or nontext else "invalid_response"
            code = "UNRECOGNIZED_ROWS"
        count = len(parsed) if state in SUCCESS or state == "partial" else None
        checks.append({"operation": operation, "state": state, "count": count, "code": code, **ids})
        if nontext:
            checks[-1]["nontext_count"] = nontext
        return parsed

    def stopped():
        return bool(checks and checks[-1]["state"] in STOP)

    results = []
    for kind in (() if direct else kinds):
        if kind == "image-text" and publish_time:
            checks.append({"operation": "search image-text", "state": "unsupported_filter",
                           "code": "IMAGE_TEXT_HAS_NO_PUBLISH_TIME", "count": None})
            continue
        flags = ["--keyword", keyword, "--count", str(limit)]
        if publish_time is not None and kind == "video":
            flags.extend(["--publish-time", str(publish_time)])
        if sort_type is not None:
            flags.extend(["--sort-type", str(sort_type)])
        keys = ("video_list",) if kind == "video" else ("data",)
        found = read("search " + kind, flags, keys,
                     lambda item: _work(item, kind), limit)
        results.append([work for work, _ in found])
        if stopped():
            break
    for group in itertools.zip_longest(*results):
        for work in group:
            if work and len(works) < limit:
                works.setdefault(work["video_id"], work)
    if direct:
        works[direct["video_id"]] = direct

    def register(comment, row):
        nonlocal author_coverage
        key = comment["video_id"], comment["comment_id"]
        if key in comments:
            return
        comments[key] = comment
        # Use one ID namespace only. No identifiers or profiles leave this function.
        user = row.get("user")
        if isinstance(user, dict) and (uid := _identifier(user.get("uid"))):
            authors.add(uid)
            author_coverage += 1

    for work in works.values():
        if not comment_limit or stopped():
            break
        vid = work["video_id"]
        flags = ["--video-id", vid, "--page-token", "0", "--page-size"]
        roots = {}
        seen_text, requested_cursors = set(), set()
        stop = {"video_id": vid, "root_stop": "page_budget", "reply_stop": "no_eligible_threads"}
        cursor = "0"
        for page in range(1, comment_pages + 1):
            paging = {}
            requested_cursors.add(cursor)
            batch = read("comment list", ["--video-id", vid, "--page-token", cursor, "--page-size", str(comment_limit)],
                         ("comments", "comment_list", "Comments", "CommentList"),
                         lambda item: _comment(item, work, None), comment_limit,
                         paging=paging, video_id=vid, page=page)
            before = len(seen_text)
            for comment, row in batch:
                if comment["comment_id"] not in roots:
                    roots[comment["comment_id"]] = (comment, row)
                    identity = text_key(comment["text"])
                    if identity:
                        seen_text.add(identity)
            if checks[-1]["state"] not in SUCCESS:
                stop["root_stop"] = checks[-1]["state"]
                break
            if paging.get("more") in ("0", "false"):
                stop["root_stop"] = "source_exhausted"
                break
            if research and page > 1 and before == len(seen_text):
                stop["root_stop"] = "no_new_text"
                break
            if page == comment_pages:
                break
            next_cursor = paging.get("next")
            if next_cursor is None or next_cursor in requested_cursors:
                stop["root_stop"] = "no_next_cursor"
                if paging.get("more") in ("1", "true"):
                    checks[-1].update(state="partial", code="PAGINATION_CURSOR_MISSING_OR_REPEATED")
                break
            cursor = next_cursor
        for comment, row in roots.values():
            register(comment, row)
        if research:
            stops.append(stop)
        skip_replies = stopped() or (research and checks[-1]["state"] in {"access_denied", "api_retired"})
        if not reply_limit or skip_replies:
            stop["reply_stop"] = checks[-1]["state"] if skip_replies else "disabled"
            continue
        if research:
            parents = _research_parents(roots.values(), reply_threads)
        else:
            parent = _reply_parent(roots.values())
            parents = [parent] if parent else []
        for parent in parents:
            replies = read("comment reply-list", flags + [str(reply_limit), "--comment-id", parent],
                           ("comments", "comment_list", "reply_list", "replies", "Comments", "ReplyList"),
                           lambda item: _comment(item, work, parent), reply_limit, video_id=vid, parent_id=parent)
            for reply, reply_row in replies:
                register(reply, reply_row)
            if checks[-1]["state"] not in SUCCESS:
                stop["reply_stop"] = checks[-1]["state"]
                if research or stopped():
                    break
            else:
                stop["reply_stop"] = "thread_budget" if len(parents) == reply_threads else "selected_threads_read"

    if direct and not any(c["state"] in SUCCESS or c.get("count") is not None for c in checks):
        # The caller supplied the ID. A failed lookup is not proof that the work was observed.
        works.clear()
    failures = [c["state"] for c in checks if c["state"] not in SUCCESS]
    if not failures:
        state = "ok" if works else "empty"
    elif works or any(c["state"] in SUCCESS for c in checks):
        state = "partial"
    else:
        state = failures[0]
    return {"keyword": keyword, "state": state, "works": list(works.values()),
            "comments": list(comments.values()), "sampled_comment_count": len(comments),
            "distinct_commenters": len(authors) if comments and author_coverage == len(comments) else None,
            "checks": checks, **({"stops": stops} if research else {})}

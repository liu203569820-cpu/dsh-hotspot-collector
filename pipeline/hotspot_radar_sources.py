"""Free, bounded source reads for the daily radar. Ranking and scheduling live elsewhere."""
import gzip
import html
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import hotspot_qq_source as qq
import hotspot_weibo_source as weibo
import hotspot_zhihu_source as zhihu
from hotspot_problem_store import public_excerpt
from hotspot_public_source import ENDPOINT, SOURCE_ID, V2EX_ID, fetch_rows, fetch_v2ex
from hotspot_radar_priority import PLATFORM_WEIGHTS
from hotspot_radar_requests import DiscoveryReceipts, DiscoveryStopped
from hotspot_radar_day import merge_items
from hotspot_radar_local import BEIJING, load_local_reports

MINI_REPOS = ("NervJS/taro", "Tencent/tdesign-miniprogram", "wechat-miniprogram/miniprogram-simulate")
STACK_API = "https://api.stackexchange.com/2.3/"
# Confirmed by a single official video-get diagnostic on 2026-12-05.
DOUYIN_RADAR_NOTE = ("此前适配时作品详情入口已下线，返回官方错误码 28001056，CLI 1.0.12 未提供评论列表或热榜命令；"
                     "日报复用本机当天已采样本，账号权限请在自己的环境中核实。")
DOUYIN_LOCAL = "本机当日已采抖音原帖"


def _public_json(url):
    req = Request(url, headers={"User-Agent": "Weicheng-Hotspot-Collector", "Accept": "application/json"})
    with urlopen(req, timeout=15) as response:
        body = response.read(5_000_001)
    if len(body) > 5_000_000:
        raise ValueError("public response too large")
    if body.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=BytesIO(body)) as zipped:
            body = zipped.read(5_000_001)
        if len(body) > 5_000_000:
            raise ValueError("public response too large")
    return json.loads(body)


def _github(repo, suffix):
    if repo == "dcloudio/uni-app":
        return fetch_rows(SOURCE_ID, ENDPOINT, suffix, "application/vnd.github+json")
    if repo not in MINI_REPOS:
        raise ValueError("unexpected repository")
    return _public_json(f"https://api.github.com/repos/{repo}/issues" + suffix)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _candidate(platform, post, kind, *, rank=None, seed="", inspect=True):
    metric = post.get("comments_count")
    return {
        "platform": platform, "id": str(post["id"]), "title": public_excerpt(post["title"]),
        "url": post.get("url", ""), "kind": kind, "rank": rank,
        "metric": metric if type(metric) is int and metric >= 0 else None,
        "metric_name": "回复数" if platform == "v2ex" else "评论数",
        "seed": seed, "can_inspect": inspect, "summary": public_excerpt(post.get("summary")),
        "published_at": post.get("published_at"), "updated_at": post.get("updated_at"),
        "observed_at": _now(),
    }


def _discovery(ledger, platform, operation, params, load):
    if ledger is None:
        data, _ = load()
        return data, _now()
    return ledger.fetch(platform, operation, params, load, _error)


def _repo_page(repo, query):
    rows = _github(repo, "?" + urlencode(query))
    if not isinstance(rows, list):
        raise ValueError("unexpected GitHub response")
    selected = []
    for raw in rows:
        if not isinstance(raw, dict) or "pull_request" in raw:
            continue
        item = {k: raw.get(k) for k in ("number", "html_url", "comments", "created_at", "updated_at", "state")}
        item.update(title=public_excerpt(raw.get("title")), body=public_excerpt(raw.get("body")))
        selected.append(item)
    return {"rows":selected, "page_count":len(rows)}, None


def _repo_posts(deep, repo="dcloudio/uni-app", ledger=None):
    # Same recency window in both modes. List responses contain the actual issue body.
    since = (ledger.anchor if ledger else datetime.now(timezone.utc)) - timedelta(days=30)
    platform = "dcloud" if repo == "dcloudio/uni-app" else "miniprogram_github"
    per_page = 100 if deep else 30
    seen = set()
    follow_count = 0
    for page in range(1, (4 if deep else 1) + 1):
        query = {"state": "all", "sort": "updated", "direction": "desc", "per_page": per_page,
                 "page": page, "since": since.isoformat(timespec="seconds")}
        result, observed = _discovery(ledger, platform, "issues", {"repo":repo, **query}, lambda: _repo_page(repo, query))
        for raw in result["rows"]:
            number = raw.get("number")
            url = f"https://github.com/{repo}/issues/{number}"
            if type(number) is not int or number <= 0 or str(raw.get("html_url", "")).casefold() != url.casefold() or not raw.get("title") or number in seen:
                continue
            stamp = raw.get("updated_at")
            if not isinstance(stamp, str) or datetime.fromisoformat(stamp.replace("Z", "+00:00")) < since:
                continue
            seen.add(number)
            item_id = number if platform == "dcloud" else f"{repo}#{number}"
            post = _candidate(platform, {"id": item_id, "title": raw["title"], "url": url,
                              "summary": raw.get("body"), "comments_count": raw.get("comments"),
                              "published_at": raw.get("created_at"), "updated_at": stamp}, "仓库近期更新")
            post.update(repository=repo, issue_number=number, issue_state=raw.get("state"), observed_at=observed)
            if post["metric"] and follow_count < (10 if deep else 2):
                post["follow_comments"] = True
                follow_count += 1
            post["can_inspect"] = bool(post["summary"] or post.get("follow_comments"))
            yield post
        if result["page_count"] < per_page:
            break
        if deep and page < 4:
            time.sleep(1)


def _mini_posts(deep, ledger=None):
    for repo in MINI_REPOS:
        yield from _repo_posts(deep, repo, ledger)


def _stamp(timestamp):
    if type(timestamp) is int and 0 < timestamp <= 253402300799:
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
    return None


def _stack_text(markup):
    value = html.unescape(re.sub(r"<[^>]*>", " ", markup)) if isinstance(markup, str) else ""
    return public_excerpt(value)


def _credit(raw):
    license_name = raw.get("content_license", "")
    match = re.fullmatch(r"CC BY-SA (2\.5|3\.0|4\.0)", license_name)
    return {"attribution": _stack_text((raw.get("owner") or {}).get("display_name")) or "Super User 用户（原帖署名见链接）",
            "license": license_name if match else "许可见原帖",
            "license_url": "https://creativecommons.org/licenses/by-sa/" + match[1] + "/" if match else "https://superuser.com/help/licensing"}


def _stack_page(path, params):
    response = _public_json(STACK_API + path + "?" + urlencode({"site": "superuser", "filter": "withbody", **params}))
    if not isinstance(response, dict) or not isinstance(response.get("items"), list):
        raise RuntimeError("Super User 官方 API 未返回可读数据。")
    # A server-requested delay can be arbitrarily long. Do not make another call in this run.
    halt = bool(response.get("backoff")) or response.get("quota_remaining") == 0
    return response["items"], halt


STACK_HALT = "Super User 官方 API 要求退避或本次额度已用尽，停止后续网络请求。"


def _public_stack_page(path, params):
    rows, halt = _stack_page(path, params)
    selected = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        item = {k: raw.get(k) for k in ("question_id", "post_id", "comment_id", "last_activity_date", "creation_date",
                                       "view_count", "link")}
        item.update(body=_stack_text(raw.get("body")), title=_stack_text(raw.get("title")), **_credit(raw))
        selected.append(item)
    return {"rows":selected, "halt":halt}, STACK_HALT if halt else None


def _superuser_posts(deep, ledger=None):
    since = (ledger.anchor if ledger else datetime.now(timezone.utc)) - timedelta(days=30)
    limit = 65 if deep else 12
    # A broad control group plus independently selected common tasks. Each named tag is a separate request.
    tags = ("", "pdf", "microsoft-excel", "file-transfer", "windows-11") if deep else ("", "pdf")
    unique = {}
    for num, tag in enumerate(tags):
        if num:
            time.sleep(1)
        params = {"sort": "activity", "order": "desc", "min": int(since.timestamp()), "pagesize": 100 if deep and not tag else limit}
        if tag:
            params["tagged"] = tag
        result, observed = _discovery(ledger, "superuser", "questions", params, lambda: _public_stack_page("questions", params))
        for raw in result["rows"]:
            qid = raw.get("question_id")
            if type(qid) is not int or qid <= 0 or qid in unique:
                continue
            url = raw.get("link", "")
            if not re.fullmatch(r"https://superuser\.com/questions/" + str(qid) + r"(?:/[a-zA-Z0-9_%~-]+)?/?", url):
                continue
            stamp = raw.get("last_activity_date")
            if type(stamp) is not int or stamp < int(since.timestamp()):
                continue
            item = _candidate("superuser", {"id": qid, "title": raw["title"], "url": url,
                              "summary": raw["body"], "published_at": _stamp(raw.get("creation_date")),
                              "updated_at": _stamp(stamp)}, "国际工具问答近期活跃", seed=tag)
            views = raw.get("view_count")
            item.update(metric=views if type(views) is int and views >= 0 else None, metric_name="累计浏览量",
                        can_inspect=bool(item["summary"]), observed_at=observed,
                        **{k:raw[k] for k in ("attribution", "license", "license_url")})
            unique[qid] = item
            yield item
        if result["halt"]:
            raise RuntimeError(STACK_HALT)
    # Attach actual public discussion on a small bounded subset in batches. All bodies are already local.
    ids = list(unique)[:80 if deep else 3]
    for offset in range(0, len(ids), 40):
        group = ids[offset:offset+40]
        time.sleep(1)
        path = "questions/" + ";".join(str(i) for i in group) + "/comments"
        params = {"pagesize": 80 if deep else 10, "order": "desc", "sort": "creation"}
        result, observed = _discovery(ledger, "superuser", path, params, lambda: _public_stack_page(path, params))
        for raw in result["rows"]:
            qid, cid = raw.get("post_id"), raw.get("comment_id")
            text = raw["body"]
            if qid not in group or type(cid) is not int or not text:
                continue
            item = unique[qid]
            comments = item.setdefault("related_comments", [])
            if len(comments) < 4:
                comments.append({"id": str(cid), "text": text, "url": f"https://superuser.com/questions/{qid}#comment{cid}_{qid}",
                                 "published_at": _stamp(raw.get("creation_date")),
                                 **{k:raw[k] for k in ("attribution", "license", "license_url")}})
                item["observed_at"] = max(item["observed_at"], observed)
        if result["halt"]:
            raise RuntimeError(STACK_HALT)


def _v2_posts(ledger=None):
    def load():
        return [_candidate("v2ex", {"id": row["url"].rsplit("/", 1)[-1], "title": row["title"],
                         "url": row["url"], "comments_count": row.get("comments"),
                         "updated_at": row.get("updated_at")}, "平台热榜", rank=row["rank"], inspect=False)
                for row in fetch_v2ex()], None
    posts, observed = _discovery(ledger, "v2ex", "hot_topics", {}, load)
    for row in posts:
        yield {**row, "observed_at":observed}


def _douyin_posts(db=None):
    if db is None:
        raise RuntimeError(DOUYIN_RADAR_NOTE)
    moment = datetime.fromisoformat(_now()).astimezone(BEIJING)
    day = moment.date()
    try:
        report = load_local_reports(db, day, day).get(day.isoformat(), {})
    except sqlite3.Error as exc:
        raise RuntimeError("本机抖音采集库读取失败。") from exc
    originals = []
    for item in report.get("items", []):
        if item["platform"] != "douyin":
            continue
        wid = str(item.get("id") or "")
        if (not re.fullmatch(r"[1-9][0-9]{0,24}", wid) or item.get("url") not in
                {f"https://www.douyin.com/{kind}/{wid}" for kind in ("note","video")}):
            continue
        observed = datetime.fromisoformat(item["observed_at"])
        if observed <= moment:
            originals.append(item)
    # Merge the primary DB, preview and repeated reads. Prefer the text and timestamp
    # of the latest observation of each original, even across mixed ISO offsets.
    originals.sort(key=lambda item:datetime.fromisoformat(item["observed_at"]), reverse=True)
    merged, _ = merge_items(originals)
    candidates = []
    for item in merged:
        comments = _comments(item["comments"])
        post = _candidate("douyin", {**item, "summary":item.get("excerpt")}, DOUYIN_LOCAL)
        if post["summary"] or comments:
            post.update(observed_at=item["observed_at"], related_comments=comments)
            candidates.append(post)
    if not candidates:
        raise RuntimeError("本机当日没有可回查的抖音正文或评论。" + DOUYIN_RADAR_NOTE)
    return candidates


def fetch_channel_page(ledger, platform, query, load):
    """Read one adapter's first page; share only public posts between manual and scheduled searches."""
    if platform not in ("qqchannel", "weibo", "zhihu"):
        raise ValueError("unsupported community search")
    keyword = query.strip()
    params = {"keyword":keyword, "page":1, "limit":20 if platform == "qqchannel" else 10}

    def load_public():
        rows = load()
        if not isinstance(rows, list):
            raise ValueError("invalid community search response")
        posts = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("id") or not isinstance(row.get("title"), str):
                raise ValueError("invalid community search post")
            post = {key:row[key] for key in ("id", "url", "rank", "comments_count", "kind", "can_read") if key in row}
            post["title"] = public_excerpt(row["title"])
            for key in ("summary", "refine_query"):
                if row.get(key):
                    post[key] = public_excerpt(row[key])
            posts.append(post)
        return posts, None

    return _discovery(ledger, platform, "search" if keyword else "rank", params, load_public)


def _channel_posts(platform, seeds, deep, ledger=None):
    provider = {"qqchannel": qq, "weibo": weibo, "zhihu": zhihu}[platform]
    searches = list(dict.fromkeys(s.strip() for s in seeds if s.strip()))[:8 if deep else 2]
    if platform in ("weibo", "zhihu"):
        searches.insert(0, "")
    for index, seed in enumerate(searches):
        def load():
            if index:
                time.sleep(1)
            return provider.search(seed)
        try:
            posts, observed = fetch_channel_page(ledger, platform, seed, load)
        except RuntimeError as exc:
            # An authenticated free Weibo account can have post search but not the rankings endpoint.
            if platform == "weibo" and not seed and "免费体验未开放热搜榜" in str(exc) and len(searches) > 1:
                continue
            raise
        for row in posts:
            result = _candidate(platform, row, "社区搜索" if seed else "平台热榜",
                                rank=None if seed else row.get("rank"), seed=seed,
                                inspect=(bool(row.get("summary")) if platform == "zhihu" else row.get("can_read") is not False))
            result["observed_at"] = observed
            yield result


def _error(exc):
    if isinstance(exc, DiscoveryStopped):
        return ("unavailable" if exc.kind == "pending" else exc.kind), str(exc)
    if isinstance(exc, HTTPError):
        rate = exc.code == 429 or exc.code == 403 and (exc.headers.get("X-RateLimit-Remaining") == "0" or exc.headers.get("Retry-After"))
        return ("rate_limited" if rate else "unavailable"), f"公开接口 HTTP {exc.code}，已停止本来源的后续网络请求。"
    if isinstance(exc, RuntimeError):
        # Existing CLI adapters raise curated diagnostics, not provider response bodies.
        msg = str(exc)
        return ("rate_limited" if any(word in msg for word in ("限流", "限制了本次查询", "退避")) else "unavailable"), msg
    return "unavailable", "来源网络、响应格式或本地数据不可用。"


def collect_candidates(db, *, deep, seeds, cache_dir=None):
    sources = []
    candidates = []
    ledger = DiscoveryReceipts(cache_dir) if cache_dir is not None else None
    def bind(reader, *args):
        return partial(reader, *args, ledger=ledger) if ledger else partial(reader, *args)
    plans = [
        ("v2ex", bind(_v2_posts), "官方社区当前热门榜，只记录榜位、回复数和回链。"),
        ("dcloud", bind(_repo_posts, deep), "uni-app 仓库过去 30 天更新的公开 Issue，含已关闭问题；更新时间可晚于发帖时间。"),
        ("qqchannel", bind(_channel_posts, "qqchannel", seeds, deep), "腾讯频道场景关键词搜索，部分分享链接需打开原帖后才能取得。"),
        ("weibo", bind(_channel_posts, "weibo", seeds, deep), "仅检查官方免费体验范围内的热词与场景博文。"),
        ("zhihu", bind(_channel_posts, "zhihu", seeds, deep), "每次请求核对剩余免费次数，只使用公开榜单与平台原文摘要。"),
        ("douyin", partial(_douyin_posts, db), "仅复用北京时间当日本机已采的原帖正文或评论，抖音热榜名次未知。"),
        ("miniprogram_github", bind(_mini_posts, deep), "国内小程序开源项目近 30 天更新的问题，覆盖 Taro、TDesign 和小程序模拟器；技术对照样本。"),
        ("superuser", bind(_superuser_posts, deep), "国际工具问答近 30 天活跃样本。浏览数是题目累计阅读量；创建与最近活跃日期分列，英文样本不代表国内用户。"),
    ]
    for name, generate, note in sorted(plans, key=lambda plan: -PLATFORM_WEIGHTS[plan[0]]):
        unique = {}
        state = "ok"
        try:
            for post in generate():
                unique.setdefault(post["id"], post)
            if not unique:
                state = "empty"
        except (RuntimeError, ValueError, OSError) as exc:
            failure, reason = _error(exc)
            state = "partial" if unique else failure
            note += " " + reason
            if failure == "rate_limited" or "授权未就绪" in reason or "账号状态未能确认" in reason:
                for post in unique.values():
                    post["discovery_blocked"] = True
        sources.append({"platform": name, "status": state, "note": note, "count": len(unique)})
        if ledger:
            sources[-1]["discovery_requests"] = ledger.stats(name)
        candidates.extend(unique.values())
    return candidates, sources


def _comments(rows):
    kept = []
    for row in rows[:20]:
        text = public_excerpt(row.get("text"))
        cid = str(row.get("id") or row.get("comment_id") or "")
        if text and cid:
            kept.append({"id": cid, "text": text, **({"parent_id": str(row["parent_id"])} if row.get("parent_id") else {})})
    return kept


def inspect_candidate(candidate):
    plat, pid = candidate["platform"], candidate["id"]
    result = {key: candidate.get(key) for key in ("platform", "id", "title", "url", "metric", "metric_name", "published_at", "updated_at")}
    result.update(observed_at=candidate.get("observed_at") or _now(), status="metadata_only",
                  details_method="榜单或搜索元数据", excerpt="", comments=[])
    if not candidate.get("can_inspect", True):
        return result
    missing_status = "empty"
    try:
        if plat in ("dcloud", "miniprogram_github"):
            result.update(details_method="GitHub 官方列表内的 Issue 正文", excerpt=candidate["summary"])
            repo = candidate.get("repository", "dcloudio/uni-app")
            number = str(candidate.get("issue_number", pid))
            if candidate.get("follow_comments") and re.fullmatch(r"[1-9]\d{0,11}", number):
                rows = _github(repo, f"/{number}/comments?per_page=8")
                if not isinstance(rows, list):
                    raise ValueError("invalid comments")
                comments = _comments([{"id": row["id"], "text": row.get("body")} for row in rows
                                      if isinstance(row, dict) and type(row.get("id")) is int and
                                      str(row.get("issue_url")).casefold() == f"https://api.github.com/repos/{repo}/issues/{number}".casefold()])
                result.update(comments=comments, details_method="GitHub 官方 Issue 正文与评论页", observed_at=_now())
        elif plat == "superuser":
            result.update(excerpt=candidate["summary"], comments=candidate.get("related_comments", []),
                          attribution=candidate["attribution"], license=candidate["license"], license_url=candidate["license_url"],
                          details_method="Super User 官方问题正文" + ("及批量实读评论" if candidate.get("related_comments") else ""))
        elif plat in ("qqchannel", "weibo"):
            read = (qq if plat == "qqchannel" else weibo).read(pid)
            post = read["post"]
            if post["id"] != pid or not post.get("url"):
                raise ValueError("post identity mismatch")
            result.update(url=post["url"], excerpt=public_excerpt(post.get("summary")), comments=_comments(read["comments"]), observed_at=_now(),
                          details_method="官方 CLI 原帖及评论页")
            if post.get("comments_count") is not None:
                result["metric"] = post["comments_count"]
            if read["status"] == "unavailable":
                result["note"] = "平台未返回可核对的评论正文。"
                missing_status = "unavailable"
        elif plat == "douyin":
            # Old (non-local or previous-day) checkpoints cannot yield a fresh read.
            if candidate.get("kind") == DOUYIN_LOCAL:
                observed = datetime.fromisoformat(candidate["observed_at"]).astimezone(BEIJING)
                moment = datetime.fromisoformat(_now()).astimezone(BEIJING)
                if observed.date() == moment.date() and observed <= moment:
                    comments = candidate.get("related_comments", [])
                    body = candidate.get("summary", "")
                    if comments or body:
                        return {**result, "status":"ok", "observed_at":candidate["observed_at"], "excerpt":body,
                                "comments":comments, "details_method":"本机当日已采原帖证据回查"}
            return {**result, "status":"unavailable", "platform_blocked":True, "note":DOUYIN_RADAR_NOTE}
        elif plat == "zhihu":
            result.update(excerpt=candidate["summary"], details_method="知乎官方搜索/热榜所附原文摘要")
        else:
            return result
        if not result["excerpt"] and result["comments"]:
            result["excerpt"] = result["comments"][0]["text"]
        result["status"] = "ok" if result["excerpt"] else missing_status
    except (ValueError, RuntimeError, OSError) as exc:
        failure, note = _error(exc)
        result.update(status="ok" if result["excerpt"] else failure, note=note,
                      platform_blocked=(failure == "rate_limited" or "授权未就绪" in note or "账号状态未能确认" in note))
    return result

"""Turn publicly indexed original posts into a small, auditable comment study."""
import json
import re
import threading
import time
import unicodedata
import uuid
from contextlib import closing
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from douyin_cli import _excerpt, parse_work_reference
from douyin_evidence import PROMOTION, evidence_score, text_key
from hotspot_discovery import normalized
from renderer import _lead_excerpt


class IndexedPost(BaseModel):
    url: str = Field(max_length=2048)
    title: str = Field(default="", max_length=1000)
    excerpt: str | None = Field(default=None, max_length=1500)
    published_at: str | None = Field(default=None, max_length=100)


class TopicRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    keyword: str = Field(min_length=2, max_length=80)
    request_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,96}$")
    provider: Literal["dsh_web_search","codex_web_search","public_web_index"]
    index_day: date | None = None
    index_state: Literal["complete", "partial"] | None = None
    query_count: int = Field(ge=0, le=8)
    cache_hit: bool = False
    queries: list[str] = Field(default_factory=list, max_length=8)
    source_count: int | None = Field(default=None, ge=0, le=1000)
    candidates: list[IndexedPost] = Field(max_length=40)


def stamp():
    return datetime.now(timezone.utc).isoformat()


# Keep punctuation, word order and synonyms distinct. Match only case, width and whitespace variations.
_KEY_TRANSLATION = {c: c - 0xfee0 for c in range(0xff01, 0xff5f)}
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def keyword_key(value):
    canonical = unicodedata.normalize("NFC", value).translate(_KEY_TRANSLATION).translate(_ASCII_LOWER)
    return " ".join(canonical.split())


def words(value):
    for token in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", normalized(value)):
        if re.fullmatch(r"[\u3400-\u9fff]+", token) and len(token) > 2:
            yield from (token[n:n+2] for n in range(len(token)-1))
        elif len(token) >= 2:
            yield token


def choose(keyword, hits, known, sampled=None):
    sampled = known if sampled is None else sampled
    terms = set(words(keyword))
    rows = {}
    for i, hit in enumerate(hits):
        ref = parse_work_reference(hit.url)
        if not ref or not hit.url.startswith("https://"):
            continue
        vid = ref["video_id"]
        if int(vid) > 2**63-1:
            continue
        title, excerpt = _excerpt(hit.title), _excerpt(hit.excerpt)
        matches = terms.intersection(words(title + " " + excerpt))
        promo = bool(re.search(r"点.{0,4}小雪花|下载无水印|限时优惠|全功能免费|私信我|一键生成.{0,12}通过", title + excerpt))
        diagnostic = bool(re.search(r"失败|不通过|模糊|过大|无[法声]|没有电脑|打不开|退回|被拒|怎么办|操作流程", title + excerpt))
        score = (len(matches) >= 2, min(len(matches), 8) + 2*diagnostic - 3*promo, not promo, -i)
        if vid not in rows or rows[vid][0] < score:
            row = dict(video_id=vid, url=ref["url"], title=title, excerpt=excerpt,
                       published_at=hit.published_at, seen_before=vid in known, previously_sampled=vid in sampled,
                       selected=False, matches=len(matches), reason="已采过" if vid in sampled else "列入候选", state="candidate")
            rows[vid] = (score, row, len(matches))
    ordered = sorted(rows.values(), key=lambda item: (not item[1]["seen_before"], item[0]), reverse=True)
    selected = 0
    for _, work, matches in ordered:
        if not work["previously_sampled"] and matches and selected < 2:
            work.update(selected=True, reason="与选题用词匹配，优先核对真实评论", state="queued")
            selected += 1
    return [work for _, work, _ in ordered]


_GENERIC = re.compile(r"怎么办|为什么|怎么样|可不可以|能不能|有没有|如何|怎么|哪里|是否|希望|需要|问题|麻烦|失败|不通过|不行|不对|不了|无法|不能|错误|报错|解决|困难|教程|方法|情况|操作|流程|的时候|这个|那个|以前|没有")
_TOPIC_ALIASES = (
    (("证件照", "照片", "图片"), ("照片", "原图", "像素", "分辨率", "底色", "白底", "一寸", "二寸", "jpg", "jpeg")),
    (("压缩", "文件大小"), ("压缩", "文件体积", "文件大小", "kb", "mb")),
    (("签名", "签字", "签署"), ("签名", "签字", "签署", "手写签")),
)
_FOLLOWUP = re.compile(r"换[个成用]|重[新装]|改[成回]|试[试了过]|弄好了|就[能行]|能用了|还是不|依然|不影响|星号|取决于|看地区")
EVIDENCE_VERSION = 2


def topic_anchors(keyword):
    cleaned = _GENERIC.sub(" ", normalized(keyword))
    anchors = {t for t in words(cleaned) if not t.isdigit()}
    for triggers, related in _TOPIC_ALIASES:
        if any(t in cleaned for t in triggers):
            anchors.update(related)
    return anchors


def focused_evidence(anchors, text, parent):
    if not text_key(text) or PROMOTION.search(text) or PROMOTION.search(parent):
        return False
    def anchored(value):
        value = re.sub(r"\[[^\]]{1,12}\]", "", normalized(value))
        return any(t in value for t in anchors)
    if anchored(text):
        return True
    return bool(parent and anchored(parent) and _FOLLOWUP.search(text))


def extracts(detail, url, run_id, keyword):
    found = []
    anchors = topic_anchors(keyword)
    for work in (detail.get("discovery") or {}).get("works", []):
        comments = work.get("comments", [])
        parents = {c["comment_id"]: c.get("text","") for c in comments if not c.get("parent_id")}
        for c in comments:
            txt = c.get("text", "")
            parent = parents.get(c.get("parent_id"), "")
            if not focused_evidence(anchors, txt, parent):
                continue
            score = evidence_score(txt) + int(bool(_lead_excerpt(txt))) * 3 + int(bool(parent and _lead_excerpt(parent))) * 2
            if parent and _FOLLOWUP.search(txt):
                score += 2
            if re.search(r"审核|报错|不通过|过不去|上传不|太大|不清晰|模糊|传不上|显示.{0,8}(?:错误|格式)|过了|试了|还是不|收[费钱]|要钱|付费", txt):
                score += 2
            if len(txt) < 4 or not score:
                continue
            found.append((score, dict(url=url, text=txt[:160], parent_text=parent[:100] or None,
                                      comment_id=c["comment_id"], run_id=run_id)))
    found.sort(key=lambda entry: -entry[0])
    unique = {}
    for _, row in found:
        unique.setdefault(row["text"], row)
    return list(unique.values())[:8]


def apply_metadata(data, snapshot):
    """Reserve deep reads for relevant, previously unread posts with a discussion."""
    data["metadata_state"] = snapshot.get("state")
    data["summary"]["metadata_calls"] = snapshot.get("request_count",1)
    if snapshot.get("state") not in {"ok","partial","empty"}:
        data["notes"].append("作品详情预检未返回完整统计；按相关性限量读评。")
    known = snapshot.get("works", {})
    for w in data["works"]:
        info = known.get(w["video_id"], {})
        if info.get("title"):
            w["title"] = _excerpt(info["title"])
        if info.get("published_at"):
            w.update(published_at=info["published_at"], date_source="douyin_work")
        count = info.get("comment_count")
        if type(count) is int and count >= 0:
            w["discussion_count"] = count
        w["matches"] = len(set(words(data["keyword"])).intersection(words(w["title"]+" "+w["excerpt"])))
        w["selected"] = False
        w["state"] = "candidate"
    def priority(work):
        count = work.get("discussion_count")
        return (not work.get("previously_sampled"), bool(work["matches"]), count is not None and count > 0,
                count is None, min(work["matches"], 6), min(count or 0, 100))
    data["works"].sort(key=priority, reverse=True)
    # Give one slot to a recently published relevant work when the official data makes this possible.
    dated = [w for w in data["works"][1:] if not w.get("previously_sampled") and w["matches"] >= 2
             and w.get("discussion_count") and w.get("date_source") == "douyin_work"]
    if dated:
        recent = max(dated, key=lambda w: w["published_at"])
        data["works"].remove(recent)
        data["works"].insert(1,recent)
    selected = 0
    for w in data["works"]:
        if w.get("previously_sampled") or not w["matches"]:
            continue
        if w.get("discussion_count") == 0:
            w["reason"] = "官方详情标记为零评论，保留原帖"
        elif selected < 2:
            w.update(selected=True, state="queued", reason="话题匹配，官方详情有评论" if w.get("discussion_count")
                     else "话题匹配，评论总量未知，限量抽样")
            selected += 1
    data["summary"]["selected"] = selected


class TopicStudies:
    def __init__(self, runs, make_request, metadata=None):
        self.runs, self.make_request, self.metadata = runs, make_request, metadata
        with closing(runs.connect()) as con, con:
            con.execute("""CREATE TABLE IF NOT EXISTS hotspot_topics
                (id TEXT PRIMARY KEY, req TEXT NOT NULL UNIQUE, data TEXT NOT NULL)""")
        self.locks = threading.Lock()
        self.workers = set()

    def save(self, data):
        with closing(self.runs.connect()) as con, con:
            con.execute("UPDATE hotspot_topics SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False),data["topic_id"]))

    def read(self, key=None, *, by_request=False):
        with closing(self.runs.connect()) as con:
            if key is None:
                row = con.execute("SELECT data FROM hotspot_topics ORDER BY rowid DESC LIMIT 1").fetchone()
            else:
                column = "req" if by_request else "id"
                row = con.execute(f"SELECT data FROM hotspot_topics WHERE {column}=?", (key,)).fetchone()
        if row is None and key is not None:
            raise HTTPException(404, "TOPIC_NOT_FOUND")
        return json.loads(row[0]) if row else None

    def display(self, data):
        # Older topics stored only top excerpts, which can hide a relevant reply.
        # Rebuild their view from the original local run snapshot, preserving it on disk.
        if not data or data.get("evidence_version") == EVIDENCE_VERSION:
            return data
        keyword = data["keyword"]
        anchors = topic_anchors(keyword)
        evidence = []
        with closing(self.runs.connect()) as con:
            for work in data["works"]:
                rid = work.get("run_id")
                if not rid:
                    continue
                raw = con.execute("SELECT report_json FROM douyin_discovery WHERE run_id=?", (rid,)).fetchone()
                if raw:
                    evidence.extend(extracts({"discovery": json.loads(raw[0])}, work["url"], rid, keyword))
                else:
                    evidence.extend(e for e in data.get("evidence", []) if e.get("run_id") == rid and
                                    focused_evidence(anchors, e["text"], e.get("parent_text") or ""))
        return {**data, "evidence": evidence, "evidence_version": EVIDENCE_VERSION}

    def submit(self, req: TopicRequest):
        with closing(self.runs.connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            prior = con.execute("SELECT data FROM hotspot_topics WHERE req=?", (req.request_id,)).fetchone()
            if prior:
                result = json.loads(prior[0])
                if keyword_key(result["keyword"]) != keyword_key(req.keyword):
                    raise HTTPException(409, "REQUEST_CONFLICT")
            else:
                active = con.execute("""SELECT id FROM hotspot_topics
                    WHERE json_extract(data,'$.state') IN ('queued','running') LIMIT 1""").fetchone()
                if active:
                    raise HTTPException(409, detail={"code":"TOPIC_BUSY","topic_id":active[0]})
                sampled = {w["video_id"] for report, _ in self.runs.archive.values() for w in report.get("works", [])}
                sampled.update(x[0] for x in con.execute("""SELECT DISTINCT json_extract(w.value,'$.video_id')
                    FROM douyin_discovery AS d,json_each(d.report_json,'$.works') AS w"""))
                known = set(sampled)
                for vid, selected in con.execute("""SELECT json_extract(w.value,'$.video_id'),json_extract(w.value,'$.selected')
                        FROM hotspot_topics AS t,json_each(t.data,'$.works') AS w"""):
                    known.add(vid)
                    if selected:
                        sampled.add(vid)
                works = choose(req.keyword, req.candidates, known, sampled)
                selected = sum(w["selected"] for w in works)
                result = dict(topic_id="topic_"+uuid.uuid4().hex, keyword=req.keyword, provider=req.provider,
                    observed_at=stamp(), query_count=req.query_count, cache_hit=req.cache_hit, source_count=req.source_count,
                    queries=[_excerpt(q) for q in req.queries],works=works,evidence=[],evidence_version=EVIDENCE_VERSION,
                    summary=dict(candidates=len(works),new_works=sum(not w["seen_before"] for w in works),
                                 selected=selected,root_comments=0,replies=0,comment_api_calls=0),
                    state="queued" if selected else "empty",
                    notes=["新作品按本机首次发现计。索引提供的日期可能是发布或收录时间。"] if selected else
                          ["公开索引未返回可选的新原作品。"])
                if req.index_day:
                    result["index_day"] = req.index_day.isoformat()
                if req.index_state:
                    result["index_state"] = req.index_state
                if req.index_state == "partial":
                    result["notes"].append("本次仅部分索引检索取得有效回执；同日重试复用已取得的候选。")
                    if not selected:
                        result["state"] = "partial"
                con.execute("INSERT INTO hotspot_topics VALUES (?,?,?)",(result["topic_id"], req.request_id,
                            json.dumps(result, ensure_ascii=False)))
        self.wake(result)
        return self.display(result)

    def wake(self, data):
        if not data or data["state"] not in ("queued","running"):
            return
        key = data["topic_id"]
        with self.locks:
            if key in self.workers:
                return
            self.workers.add(key)
        threading.Thread(target=self.process, args=(key,),daemon=True).start()

    def process(self, key):
        data = self.display(self.read(key))
        try:
            data["state"] = "running"
            self.save(data)
            if self.metadata and "metadata_state" not in data:
                # Record intent first. After a process restart, do not spend the preflight twice.
                data["metadata_state"] = "incomplete"
                self.save(data)
                ids = [w["video_id"] for w in data["works"] if not w.get("previously_sampled")][:20]
                if ids:
                    snapshot = self.metadata(ids)
                    apply_metadata(data,snapshot)
                    if snapshot["state"] in {"auth_required","rate_limited","access_denied","api_retired","budget_exceeded"}:
                        data["notes"].append("作品详情预检受限或已达今日预算上限，本批停止读评。")
                        for w in data["works"]:
                            if w["selected"]:
                                w.update(state="not_run",reason="详情接口受限，本批未读评")
                        data["state"] = "failed"
                        return
                self.save(data)
            for w in data["works"]:
                if (not w["selected"] and w["state"] == "candidate" and not w.get("previously_sampled")
                        and w.get("matches",0) and w.get("discussion_count") != 0):
                    selections = [item for item in data["works"] if item["selected"]]
                    if (len(selections) < 5 and all(item["state"] in ("ok","empty") for item in selections)
                            and len({e["url"] for e in data["evidence"]}) < 2):
                        w.update(selected=True, state="queued", reason="前面样本缺少贴合选题的评论，顺延核验候选")
                        data["summary"]["selected"] += 1
                if not w["selected"] or w["state"] not in ("queued","running"):
                    continue
                req = self.make_request(w["url"],key+":"+w["video_id"])
                end = time.monotonic()+1200
                while time.monotonic() < end:
                    try:
                        rid, _ = self.runs.start(req)
                        break
                    except Exception as exc:
                        code = getattr(exc, "payload", {}).get("error", {}).get("code")
                        if code not in ("BUSY","CAPABILITIES_PENDING"):
                            raise
                        time.sleep(2)
                else:
                    raise TimeoutError()
                w.update(run_id=rid, state="running")
                self.save(data)
                while time.monotonic() < end:
                    run = self.runs.detail(rid, summary_only=True)
                    if run["state"] not in ("running","queued"):
                        break
                    time.sleep(1)
                else:
                    raise TimeoutError()
                w.update(state=run["state"],comment_count=run["comment_count"],reply_count=run["reply_count"])
                data["summary"]["root_comments"] += w["comment_count"] or 0
                data["summary"]["replies"] += w["reply_count"] or 0
                detail = self.runs.detail(rid)
                research = detail.get("research") or {}
                w["request_counts"] = research.get("request_counts", {})
                w["stops"] = research.get("stops", [])
                data["summary"]["comment_api_calls"] = data["summary"].get("comment_api_calls", 0) + w["request_counts"].get("total",0)
                data["evidence"].extend(extracts(detail,w["url"],rid,data["keyword"]))
                self.save(data)
                checks = (check for query in (detail.get("discovery") or {}).get("queries", [])
                          for check in query.get("checks", []))
                if any(c["state"] in ("auth_required","rate_limited","access_denied","api_retired","command_unavailable","unavailable","budget_exceeded") for c in checks):
                    for pending in data["works"]:
                        if pending["state"] == "queued":
                            pending.update(state="not_run",reason="读评受限或已达今日预算上限，本次停止请求")
                    break
            states = [w["state"] for w in data["works"] if w["selected"]]
            data["state"] = ("empty" if not states else "ok" if all(s in ("ok","empty") for s in states) else
                             "failed" if all(s=="failed" for s in states) else "partial")
            if data.get("index_state") == "partial" and data["state"] in ("ok", "empty"):
                data["state"] = "partial"
        except Exception as exc:
            code = getattr(exc, "payload", {}).get("error", {}).get("code",type(exc).__name__)
            data["notes"].append("读评中断："+code)
            data["state"] = "partial" if any(w.get("comment_count") is not None for w in data["works"]) else "failed"
        finally:
            self.save(data)
            with self.locks:
                self.workers.discard(key)


def topics_router(runs, make_request, metadata=None):
    router = APIRouter()
    studies = TopicStudies(runs,make_request,metadata)
    def recover(data):
        studies.wake(data)
        return studies.display(data)
    router.add_api_route("/api/topics", studies.submit, methods=["POST"])
    @router.get("/api/topics/latest")
    def latest():
        return recover(studies.read())
    @router.get("/api/topics/index-cache")
    def index_cache(keyword: str, day: date | None = None):
        with closing(runs.connect()) as con:
            con.create_function("keyword_key", 1, keyword_key, deterministic=True)
            row = con.execute("""SELECT data FROM hotspot_topics WHERE keyword_key(json_extract(data,'$.keyword'))=?
                AND json_extract(data,'$.provider')='dsh_web_search'
                AND json_extract(data,'$.query_count')>0
                AND COALESCE(json_extract(data,'$.index_day'), date(json_extract(data,'$.observed_at'),'+8 hours'))
                    = COALESCE(?, date('now','+8 hours'))
                ORDER BY rowid DESC LIMIT 1""", (keyword_key(keyword), day.isoformat() if day else None)).fetchone()
        if not row:
            return None
        stored = json.loads(row[0])
        return dict(keyword=keyword, provider="dsh_web_search",query_count=0,cache_hit=True,
                    source_count=stored["source_count"],queries=stored["queries"],
                    **{k:stored[k] for k in ("index_state","index_day") if k in stored},
                    candidates=[{k:w.get(k) for k in ("url","title","excerpt","published_at")} for w in stored["works"]])
    @router.get("/api/topics/by-request/{request_id}")
    def by_request(request_id: str):
        return recover(studies.read(request_id,by_request=True))
    @router.get("/api/topics/{topic_id}")
    def detail(topic_id: str):
        return recover(studies.read(topic_id))
    return router

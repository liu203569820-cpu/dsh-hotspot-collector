"""Retrieve textual evidence from bounded, previously collected work samples."""
import re
import unicodedata
from datetime import datetime

from douyin_cli import parse_work_reference


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def query_words(query):
    terms = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", normalized(query))
    return list(dict.fromkeys(term for term in terms if len(term) >= 2))


def term_chunks(term):
    # Compound Chinese terms may contain intervening words: 不改尺寸 -> 不改文件图片尺寸.
    if len(term) < 4 or not re.fullmatch(r"[\u3400-\u9fff]+", term):
        return [term]
    chunks = [term[i:i + 2] for i in range(0, len(term) - 1, 2)]
    if len(term) % 2:
        chunks[-1] += term[-1]
    return chunks


def find_term(text, chunks):
    start = text.find(chunks[0])
    while start != -1:
        pos = start + len(chunks[0])
        for piece in chunks[1:]:
            found = text.find(piece, pos, pos + 24 + len(piece))
            if found == -1:
                break
            pos = found + len(piece)
        else:
            return start
        start = text.find(chunks[0], start + 1)
    return -1


def discover(samples, query, limit):
    terms = query_words(query)
    if not terms:
        raise ValueError("请至少输入一个两字中文词或两个字符的关键词。")
    patterns = [term_chunks(word) for word in terms]
    observed_until = None
    latest_ts = float("-inf")
    seen, hits = set(), {}
    # Two input terms require both; longer queries may show a clearly identified partial match.
    minimum = (2 * len(terms) + 2) // 3
    for run_id, report in samples:
        observed = report["observed_at"]
        stamp = datetime.fromisoformat(observed).timestamp()
        for work in report.get("works", []):
            reference = parse_work_reference(work.get("url"))
            if not reference:
                continue
            vid = reference["video_id"]
            seen.add(vid)
            if stamp > latest_ts:
                latest_ts, observed_until = stamp, observed
            fields = [("title", work.get("title") or "")]
            fields += [("keyword", s) for s in work.get("keywords", []) if not parse_work_reference(s)]
            fields += [("comment", c.get("text") or "") for c in work.get("comments", [])]
            covered, sources = set(), set()
            best_comment, best_score, best_start = "", 0, 0
            for field, value in fields:
                clean = normalized(value)
                matches = [(i, position) for i, p in enumerate(patterns) if (position := find_term(clean, p)) != -1]
                if not matches:
                    continue
                sources.add(field)
                covered.update(i for i, _ in matches)
                if field == "comment" and len(matches) > best_score:
                    best_score, best_comment = len(matches), value
                    best_start = max(0, min(position for _, position in matches) - 12)
            if len(covered) < minimum:
                continue
            rank = (len(covered), best_score, "title" in sources, stamp)
            if vid in hits and hits[vid][0] >= rank:
                continue
            excerpt = best_comment[best_start:best_start + 100]
            if best_start:
                excerpt = "…" + excerpt
            if best_start + 100 < len(best_comment):
                excerpt += "…"
            hits[vid] = (rank, {"video_id": vid, "url": reference["url"], "title": work.get("title") or "指定原作品",
                                "observed_at": observed, "run_id": run_id, "excerpt": excerpt,
                                "matched_fields": sorted(sources), "matched_terms": [terms[i] for i in sorted(covered)]})
    ranked = sorted(hits.values(), key=lambda item: item[0], reverse=True)
    return {"scope": "local_history", "query": query, "observed_until": observed_until,
            "scanned_runs": len(samples), "scanned_works": len(seen), "matched_works": len(ranked),
            "works": [item for _, item in ranked[:limit]]}

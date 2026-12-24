import json
import sys
from io import BytesIO
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotspot_baidu_source as source


SEARCH = "https://www.baidu.com/s?wd=PDF+%E7%AD%BE%E5%90%8D"
TOPIC = "https://tieba.baidu.com/hottopic/browse/hottopic?topic_id=42&topic_name=PDF"


def baidu_html(rows):
    card = {"typeName": "realtime", "updateTime": "1700000000", "content": rows}
    data = {"data": {"cards": [{"typeName": "other"}, card]}}
    return "<!--s-data:" + json.dumps(data) + "-->"


def topic_html(link=TOPIC, title="PDF"):
    return f"""<li class="topic-top-item">
        <a href="{link.replace('&', '&amp;')}" class="topic-text">{title}</a>
        <span class="topic-num">200.1W实时讨论</span>
        <p class="topic-top-item-desc">discard</p></li>"""


def thread_html(href="/p/123", content="手机上传失败，微信号：testuser", replies="566"):
    return f"""<li class="thread-item">
        <span class="reply-num">{replies}</span>
        <a class="title track-thread-title" href="{href}">签名&amp;上传</a>
        <p class="content">{content}</p>
        <p class="author-info">discard</p><span class="last-time">昨天</span>
        </li>"""


def test_baidu_excludes_pin_uses_source_ranks_and_keeps_board_time_separate():
    row = {"word": "PDF 签名", "index": 0, "hotScore": "7425660", "rawUrl": SEARCH,
           "url": SEARCH + "&sa=tracking", "desc": "discard"}
    rows = [dict(row, isTop=True, word="置顶"), row, dict(row, index=1),
            dict(row, rawUrl=SEARCH + "2", word="下一条", index=2, hotScore="unknown")]
    first, second = source.parse_baidu(baidu_html(rows))
    assert first == {"title": "PDF 签名", "id": first["id"], "url": SEARCH, "rank": 1,
                     "heat": "7425660", "comments": None, "kind": "topic", "can_read": False,
                     "updated_at": None, "board_updated_at": "2023-11-14T22:13:20+00:00"}
    assert second["rank"] == 3 and second["heat"] is None and second["id"] != first["id"]
    again, = source.parse_baidu(baidu_html([dict(row, index=4, rawUrl=None)]))
    assert again["id"] == first["id"] and again["url"] == SEARCH


def test_tieba_retains_distinct_ids_and_discussion_units_without_inventing_reply_counts():
    html = topic_html() + topic_html(TOPIC + "&from=test") + topic_html(TOPIC.replace("42", "43"))
    first, third = source.parse_tieba(html)
    assert first == {"id": "42", "title": "PDF", "url": TOPIC, "rank": 1, "heat": "200.1W",
                     "updated_at": None, "comments": None, "kind": "topic", "can_read": False}
    assert third["id"] == "43" and third["rank"] == 3


def test_tieba_keeps_only_redacted_thread_excerpt_and_exact_replies():
    page = topic_html() + thread_html() + thread_html() + thread_html(
        "https://tieba.baidu.com/p/124", "13800138000 " + "好" * 200, "2W")
    first, second = source.parse_tieba(page, threads=True)
    assert first == {"id": "123", "title": "签名&上传", "url": "https://tieba.baidu.com/p/123",
                     "replies": 566, "summary": "手机上传失败，[已略]"}
    assert second["replies"] is None and second["summary"].startswith("[已略]")
    assert len(second["summary"]) == 160
    assert len(source.parse_tieba("".join(thread_html(f"/p/{i}") for i in range(1, 30)), threads=True)) == 10


@pytest.mark.parametrize("platform,url", [
    ("tieba", SEARCH), ("baidu", TOPIC), ("unknown", TOPIC),
    ("baidu", SEARCH.replace("www.baidu.com", "www.baidu.com.evil.test")),
    ("baidu", SEARCH + "&wd=second"), ("baidu", SEARCH + "%0d"),
    ("tieba", TOPIC.replace("https:", "http:")), ("tieba", TOPIC + "#external"),
    ("tieba", TOPIC.replace("42", "0")), ("tieba", TOPIC + "&topic_id=13"),
    ("tieba", TOPIC.replace("tieba.", "example.org@tieba.")), ("tieba", TOPIC + "%ff"),
    ("tieba", TOPIC.replace("hottopic?", "hottopic/../f?")),
])
def test_invalid_or_ambiguous_targets_are_rejected(platform, url):
    assert source.normalize_board_url(platform, url) is None


def test_challenge_template_or_wrong_board_cannot_be_cached_as_a_successful_result():
    for parse in (source.parse_tieba, source.parse_baidu):
        with pytest.raises(ValueError):
            parse("<title>百度安全验证</title>")
    with pytest.raises(ValueError):
        source.parse_baidu(baidu_html([]))
    with pytest.raises(ValueError):
        source.parse_tieba(thread_html("https://example.org/p/123"), threads=True)
    with pytest.raises(ValueError):
        source.parse_tieba(topic_html(), threads=True)


def test_only_registered_endpoints_and_one_sanitized_topic_page(monkeypatch):
    sources = [{"source_id": source.TIEBA_ID, "enabled": True, "url": source.TIEBA_ENDPOINT},
               {"source_id": source.BAIDU_ID, "enabled": True, "url": source.BAIDU_ENDPOINT}]
    monkeypatch.setattr(source, "load_source_registry", lambda path: sources)
    bodies = [topic_html(), thread_html(), baidu_html([{"index": 0, "word": "PDF 签名", "url": SEARCH}]),
              "x" * (source.MAX_BYTES + 1)]
    calls = []

    class Opener:
        def __init__(self, handler):
            assert handler.redirect_request(None, None, 302, None, {}, "https://example.org") is None

        def open(self, request, timeout):
            assert request.get_method() == "GET" and timeout == 12
            assert {key.lower() for key, _ in request.header_items()} == {"user-agent", "accept"}
            calls.append(request.full_url)
            stream = BytesIO(bodies.pop(0).encode())
            stream.status = 200
            return stream

    monkeypatch.setattr(source, "build_opener", Opener)
    assert source.fetch_tieba()[0]["url"] == TOPIC
    assert source.fetch_tieba_threads(TOPIC + "&pn=2")[0]["id"] == "123"
    assert source.fetch_baidu()[0]["url"] == SEARCH
    with pytest.raises(ValueError, match="SOURCE_TOO_LARGE"):
        source.fetch_baidu()
    with pytest.raises(ValueError, match="INVALID_TOPIC_URL"):
        source.fetch_tieba_threads(SEARCH)
    sources[0]["enabled"] = False
    sources[1]["url"] = "https://example.org"
    for fetch in (source.fetch_tieba, source.fetch_baidu, lambda: source.fetch_tieba_threads(TOPIC)):
        with pytest.raises(ValueError, match="SOURCE_DISABLED"):
            fetch()
    assert calls == [source.TIEBA_ENDPOINT, TOPIC, source.BAIDU_ENDPOINT, source.BAIDU_ENDPOINT]

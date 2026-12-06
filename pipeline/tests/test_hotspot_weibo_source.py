import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotspot_weibo_source as weibo


def wire(monkeypatch, *values):
    calls, responses = [], iter(values)

    def fake(*args):
        calls.append(args)
        return next(responses)

    monkeypatch.setattr(weibo, "_run_cli", fake)
    return calls


TRIAL = {"service_status": {"kind": "trial_active"}}


def test_trial_search_preserves_large_ids_and_unique_works(monkeypatch):
    row = {"idstr": "10000000000000001", "id": 10000000000000000, "text": "如何<b>上传</b>",
           "comments_count": 3, "user": {"idstr": "42"}}
    calls = wire(monkeypatch, TRIAL, {"result": {"statuses": [row, row]}})
    assert weibo.search("考试报名") == [{"id": row["idstr"], "title": "如何上传", "summary": "如何上传",
                                      "url": "https://m.weibo.cn/detail/10000000000000001",
                                      "author_key": "42", "comments_count": 3}]
    assert calls == [("auth", "whoami"), ("search", "statuses/limited", "--q", "考试报名", "--type", "1", "--count", "10")]


@pytest.mark.parametrize("identity", [{}, {"service_status": {"kind": "formal_active"}},
                                      {"service_status": {"kind": "expired"}}])
def test_no_billable_search_without_verified_trial(monkeypatch, identity):
    calls = wire(monkeypatch, identity)
    with pytest.raises(RuntimeError):
        weibo.search("报名")
    assert calls == [("auth", "whoami")]


def test_comment_sample_keeps_parent_links(monkeypatch):
    root = {"idstr": "22", "text": "上传怎么办", "status": {"idstr": "99", "text": "报名"}}
    child = {"id": 23, "text_raw": "我换了电脑", "reply_comment": root}
    wire(monkeypatch, TRIAL, {"comments": [root, child, root]})
    result = weibo.read("99")
    assert result["status"] == "ok" and result["post"]["title"] == "报名"
    assert result["comments"] == [{"id": "22", "text": "上传怎么办", "parent_id": None},
                                   {"id": "23", "text": "我换了电脑", "parent_id": "22"}]


def test_trending_queries_available_catalog_before_business_read(monkeypatch):
    calls = wire(monkeypatch, TRIAL, {"commands": [{"action": "hot_word/biz"}]},
                 {"data": [{"word": ""}, {"word": "报名 照片", "id": "1"}, {"word": "报名 照片", "id": "2"}]})
    item, = weibo.search("")
    assert item["refine_query"] == "报名 照片" and item["rank"] == 2 and item["can_read"] is False
    assert item["id"].startswith("hot:") and item["url"].startswith("https://s.weibo.com/weibo?q=")
    assert calls[-1] == ("search", "hot_word/biz")
    with pytest.raises(RuntimeError, match="ID 无效"):
        weibo.read(item["id"])


def test_trial_catalog_without_trending_is_not_an_empty_trend_list(monkeypatch):
    calls = wire(monkeypatch, TRIAL, {"commands": [{"action": "statuses/limited"}]})
    with pytest.raises(RuntimeError, match="未开放热搜榜"):
        weibo.search("")
    assert len(calls) == 2


def test_query_cannot_be_interpreted_as_cli_option(monkeypatch):
    calls = wire(monkeypatch)
    with pytest.raises(RuntimeError, match="普通文本"):
        weibo.search("--help")
    assert not calls


def test_only_successfully_read_empty_list_counts_as_empty(monkeypatch):
    wire(monkeypatch, TRIAL, {"comments": []}, TRIAL, {"comments": [{"id": 22}]},
         TRIAL, {"error_code": 301, "comments": []}, TRIAL, {"comments": [{"status": {"id": 42}}]})
    assert weibo.read("99")["status"] == "empty"
    assert weibo.read("99")["status"] == "unavailable"
    with pytest.raises(RuntimeError):
        weibo.read("99")
    with pytest.raises(RuntimeError, match="ID 不一致"):
        weibo.read("99")

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotspot_zhihu_source as zhihu


def test_search_checks_free_quota_and_preserves_only_observed_post_metadata(monkeypatch):
    calls = []
    monkeypatch.setenv("ZHIHU_ACCESS_SECRET", "offline-only")

    def fetch(_, path, params):
        calls.append((path, params))
        if path == "quota":
            return [{"APIID": "zhihu_search", "RemainingQuota": 1}]
        return {"Items": [{"Url": "https://www.zhihu.com/question/100/answer/101?utm_source=test",
                           "Title": "报名资料", "ContentText": "回答摘要", "CommentCount": 8,
                           "AuthorName": "仅昵称", "CommentInfoList": [{"Content": "没有评论 ID"}]}]}

    monkeypatch.setattr(zhihu, "_get", fetch)
    item, = zhihu.search("报名")
    assert item == {"id": "a:100:101", "url": "https://www.zhihu.com/question/100/answer/101", "title": "报名资料",
                    "summary": "回答摘要", "comments_count": 8}
    assert calls == [("quota", {"APIIDs": "zhihu_search"}),
                     ("content/zhihu_search", {"Query": "报名", "Count": 10})]
    read = zhihu.read(item["id"])
    assert read["status"] == "unavailable" and not read["comments"] and read["post"]["url"] == item["url"]


def test_trending_only_request_and_origin_validation(monkeypatch):
    monkeypatch.setenv("ZHIHU_ACCESS_SECRET", "offline-only")
    calls = []

    def fetch(_, path, params):
        calls.append(path)
        if path == "quota":
            return [{"APIID": "hot_list", "RemainingQuota": 1}]
        return {"Items": [{"Url": "https://www.zhihu.com@elsewhere.example/question/42", "Title": "无效"},
                          {"Url": "https://zhuanlan.zhihu.com/p/5", "Title": "热榜"}]}

    monkeypatch.setattr(zhihu, "_get", fetch)
    item, = zhihu.search("")
    assert item["id"] == "p:5" and item["rank"] == 2 and calls == ["quota", "content/hot_list"]
    assert zhihu.read(item["id"])["post"]["url"] == item["url"]


def test_secret_and_quota_failures_do_not_consume_usage(monkeypatch):
    calls = []
    monkeypatch.setattr(zhihu, "_get", lambda *args: calls.append(args[1]) or [])
    monkeypatch.delenv("ZHIHU_ACCESS_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="ZHIHU_ACCESS_SECRET"):
        zhihu.search("报名")
    assert not calls
    monkeypatch.setenv("ZHIHU_ACCESS_SECRET", "offline-only")
    with pytest.raises(RuntimeError, match="免费次数"):
        zhihu.search("报名")
    assert calls == ["quota"]


@pytest.mark.parametrize("post_id", ["p:1:2", "a:1:x", "a:1/../../", "https://a.example/", "q:"])
def test_malformed_id_cannot_create_link(post_id):
    with pytest.raises(RuntimeError):
        zhihu.read(post_id)

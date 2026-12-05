import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotspot_qq_source as qq


def test_real_shape_search_only_requests_one_page_and_deduplicates(monkeypatch):
    calls = []
    def call(op, params):
        calls.append((op, params))
        return {"feeds": [{"feed_id": "B_test", "title": "同一个问题"}] * 2, "has_more": True}
    monkeypatch.setattr(qq, "_call", call)
    assert qq.search(" 考试报名 ") == [{"id": "B_test", "title": "同一个问题", "url": ""}]
    assert calls == [("search", {"scope": "feed", "keyword": "考试报名"})]


def _fixture(monkeypatch, data, *, url="https://pd.qq.com/s/qqExample", count=2):
    def call(op, params):
        if op == "detail":
            return {"feed": {"feed_id": "B_test", "title": "工具怎么用", "share_url": url,
                             "author_id": "12345678901111", "comment_count": count,
                             "guild_id": "123456", "channel_id": "7654"}}
        assert op == "comments"
        assert params == {"feed_id": "B_test", "guild_id": "123456", "channel_id": "7654",
                          "count": 10, "rank_type": 2, "reply_list_num": 3}
        return data
    monkeypatch.setattr(qq, "_call", call)


def test_post_root_and_reply_stay_linked_and_private_fields_drop(monkeypatch):
    root = {"comment_id": "c_alpha", "content": {"text": "没有第二台电脑"}, "author": "private name",
            "replies_preview": [{"reply_id": "r_beta", "content_text": "借电脑办成了", "target_user_id": "private"}]}
    _fixture(monkeypatch, {"comments": [root, root], "has_more": True})
    result = qq.read("B_test")
    assert result["status"] == "ok"
    assert result["post"]["url"] == "https://pd.qq.com/s/qqExample"
    assert result["comments"] == [{"id": "c_alpha", "text": "没有第二台电脑"},
                                  {"id": "r_beta", "text": "借电脑办成了", "parent_id": "c_alpha"}]
    assert len(result["post"]["author_key"]) == 32
    assert "private" not in json.dumps(result) and "12345678901111" not in json.dumps(result)


@pytest.mark.parametrize(("data", "count", "status"), [
    ({"has_more": False}, 0, "empty"), ({"has_more": False}, 3, "unavailable"),
    ({}, 0, "unavailable"), ({"comments": []}, 0, "empty"),
    ({"comments": [{"comment_id": "c_x", "content_text": "[动画表情]"}]}, 1, "unavailable"),
])
def test_unknown_is_separate_from_zero(monkeypatch, data, count, status):
    _fixture(monkeypatch, data, count=count)
    assert qq.read("B_test")["status"] == status


@pytest.mark.parametrize("url", ["https://pd.qq.com.example/s/foo", "http://pd.qq.com/s/foo", "https://pd.qq.com/s/key?token=secret"])
def test_requires_official_post_link(monkeypatch, url):
    _fixture(monkeypatch, {}, url=url)
    with pytest.raises(RuntimeError, match="官方分享链接"):
        qq.read("B_test")


def test_auth_error_is_classified_without_exposing_credentials(monkeypatch):
    output = json.dumps({"success": False, "error": {"message": "token expired secretXYZ"}}).encode()
    monkeypatch.setattr(qq, "_executable", lambda: "fixture.exe")
    monkeypatch.setattr(qq.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=output))
    with pytest.raises(RuntimeError) as err:
        qq.search("学校")
    assert "授权" in str(err.value) and "secretXYZ" not in str(err.value)

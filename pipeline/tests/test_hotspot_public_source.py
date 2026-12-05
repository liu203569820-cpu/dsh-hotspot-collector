from pathlib import Path
from urllib.error import URLError
import sqlite3
import sys
import pytest
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hotspot_public_source import PublicFeed, V2EX_ID, public_issues, public_topics


def test_issue_feed_filters_prs_and_serves_next_refresh_from_same_cache(tmp_path):
    rows = [{"pull_request": {}}, {"title": "PDF 保存失败", "html_url": "https://github.com/dcloudio/uni-app/issues/42",
                                 "user": {"login": "private"}, "body": "not persisted", "comments": 3}]
    called = []
    feed = PublicFeed(tmp_path / "test.db", lambda: called.append(1) or public_issues(rows))
    assert feed.read()["state"] == "not_run"
    result = feed.refresh()
    assert result["state"] == "ok" and not result["cached"]
    assert result["items"] == [{"title": "PDF 保存失败", "url": rows[1]["html_url"], "updated_at": None, "comments": 3}]
    assert feed.refresh()["cached"] and len(called) == 1


def test_remote_failure_preserves_old_result_and_marks_it_stale(tmp_path):
    path = tmp_path / "history.db"
    feed = PublicFeed(path, fetch=lambda: [])
    assert feed.refresh()["state"] == "empty"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE hotspot_public_feed SET retry_after=0")
    def fail():
        raise URLError("network unavailable")
    feed.fetch = fail
    result = feed.refresh()
    assert result["state"] == "stale" and result["observed_at"] and result["error"] == "URLError"


def test_v2ex_strips_accounts_bodies_fragments_and_caches_per_source(tmp_path):
    path = tmp_path / "both.db"
    rows = [{"id": 42, "url": "https://www.v2ex.com/t/42#reply6", "title": "手机上存文件",
             "last_touched": 1700000000, "replies": 6, "content": "discard", "member": {"username": "discard"}},
            {"id": 42, "url": "https://www.v2ex.com/t/42", "title": "duplicate"},
            {"id": 43, "url": "https://www.v2ex.com/t/43", "title": "另一个问题"}]
    calls = []
    v2 = PublicFeed(path, lambda: calls.append("v2") or public_topics(rows), V2EX_ID)
    dcloud = PublicFeed(path, lambda: calls.append("dc") or [])
    assert v2.read()["state"] == "not_run" and dcloud.read()["state"] == "not_run"
    result = v2.refresh()
    assert result["source_id"] == V2EX_ID and result["items"] == [
        {"title": "手机上存文件", "url": "https://www.v2ex.com/t/42", "updated_at": "2023-11-14T22:13:20+00:00",
         "comments": 6, "rank": 1},
        {"title": "另一个问题", "url": "https://www.v2ex.com/t/43", "updated_at": None, "comments": None, "rank": 3}]
    assert dcloud.read()["state"] == "not_run"
    assert dcloud.refresh()["state"] == "empty" and v2.refresh()["cached"] and calls == ["v2", "dc"]


@pytest.mark.parametrize("url", ["https://www.v2ex.com.evil.test/t/42", "https://www.v2ex.com/t/42?x=tracker",
                                 "https://www.v2ex.com/t/43", "http://www.v2ex.com/t/42", "https://www.v2ex.com/t/42#external"])
def test_v2ex_rejects_noncanonical_and_mismatched_topics(url):
    with pytest.raises(ValueError, match="INVALID_TOPIC"):
        public_topics([{"title": "标题", "id": 42, "url": url}])

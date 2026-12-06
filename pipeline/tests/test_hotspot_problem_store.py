from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hotspot_problem_store import connect, detail, ingest_external, init_schema, overview, sync_report


def sample(at, works, checks=()):
    return {"observed_at": at, "works": works, "queries": [{"checks": list(checks)}]}


def work(number, comments=(), author=None):
    vid = str(7600000000000000000 + number)
    row = {"video_id": vid, "title": f"作品 {number}", "url": f"https://www.douyin.com/video/{vid}",
           "comments": [{"comment_id": cid, "text": text, "parent_id": parent} for cid, text, parent in comments]}
    if author:
        row.update(author_key=author, author_source="fixture")
    return row


def assign_all(db, problem="p_a"):
    with closing(connect(db)) as conn, conn:
        conn.execute("INSERT INTO need_problem (problem_id,title) VALUES (?,?)", (problem, "上传失败"))
        conn.execute("""INSERT INTO need_assignment (evidence_id,problem_id,role,assigned_by)
                        SELECT evidence_id,?,'mention','human' FROM need_comment""", (problem,))


def test_distinct_comments_and_authors(tmp_path):
    db = tmp_path / "trial.sqlite3"
    init_schema(db)
    batch = sample("2026-12-04T14:00:00Z", [work(number, [("456", "照做后仍失败", None)], "a1")
                                                    for number in range(1, 6)])
    for number in range(3):
        sync_report(db, f"r{number}", batch, "live")
    assert sync_report(db, "r1", batch, "live")["state"] == "skipped"
    assign_all(db)
    result = overview(db, "all")
    issue = result["issues"][0]
    assert (issue["mention_count"], issue["work_count"], issue["known_author_count"]) == (5, 5, 1)
    assert result["coverage"]["distinct_comments"] == 5
    assign_all(db, problem="p_second")
    totals = overview(db, "all")
    assert len(totals["issues"]) == 2
    assert totals["coverage"]["by_platform"] == {"douyin":{"distinct_comments":5,"mentioned_comments":5}}


def test_same_run_replacement_preserves_human_and_parent_versions(tmp_path):
    db = tmp_path / "trial.sqlite3"
    init_schema(db)
    day = "2026-12-04T14:00:00Z"
    sync_report(db, "r", sample(day, [work(1, [("20", "换设备后办成", "10")])]), "live")
    assign_all(db)
    with closing(connect(db)) as conn:
        first = dict(conn.execute("SELECT * FROM need_comment WHERE comment_id='20'").fetchone())
    sync_report(db, "r", sample(day, [work(1, [("10", "上传后失败", None), ("20", "换设备后办成", "10")])]), "live")
    evidence = detail(db, "p_a", "all")["evidence"][0]
    assert evidence["version"] != first["version"]
    assert evidence["evidence_id"] == first["evidence_id"]
    assert evidence["assigned_by"] == "human"
    assert evidence["parent"]["text"] == "上传后失败"
    sync_report(db, "r", sample(day, [work(1, [("10", "上传后失败", None)])]), "live")
    assert overview(db, "all")["issues"] == []
    with closing(connect(db)) as conn:
        assert conn.execute("SELECT assigned_by FROM need_assignment").fetchone()[0] == "human"


def test_coverage_unknown_author_and_local_midnight(tmp_path):
    db = tmp_path / "trial.sqlite3"
    init_schema(db)
    one = work(1, [("123", "手机还是传不上去", None)])
    empty, failed = work(2), work(3)
    candidates = [
        {"operation": "comment list", "state": state, "video_id": row["video_id"]}
        for row, state in ((one, "ok"), (empty, "empty"), (failed, "auth_required"))
    ]
    sync_report(db, "older", sample("2026-11-28T15:59:59Z", [one]), "live")
    sync_report(db, "newer", sample("2026-11-28T16:00:01Z", [one, empty, failed], candidates), "live")
    assign_all(db)
    now = datetime(2026, 12, 5, 3, tzinfo=timezone.utc)
    result = overview(db, "7d", now)
    assert result["coverage"]["attempted_works"] == 3
    assert result["coverage"]["successful_works"] == 2
    assert result["coverage"]["text_works"] == 1
    assert result["issues"] == []
    issue = overview(db, "30d", now)["issues"][0]
    assert issue["known_author_count"] is None and issue["unknown_author_work_count"] == 1


def test_external_same_ids_do_not_mix_platforms_and_thread_context(tmp_path):
    db = tmp_path / "external.sqlite3"
    observed = "2026-12-04T00:00:00Z"
    init_schema(db)
    work_id = work(1)["video_id"]
    sync_report(db, "original", sample(observed, [work(1, [("10", "抖音原文", None)], "author1")]), "live")
    posts = {"qqchannel": "https://pd.qq.com/s/Q1sample", "weibo": f"https://m.weibo.cn/detail/{work_id}"}
    for platform, url in posts.items():
        post = {"id": work_id, "url": url, "title": "原帖标题绝不计入提及", "author_key": "author1"}
        comments = [{"id": "10", "text": platform + " 一级评论"}, {"id": "20", "parent_id": "10", "text": "已解决"}]
        first = ingest_external(db, platform, post, comments, observed_at=observed)
        retry = ingest_external(db, platform, post, comments + comments, observed_at=observed)
        assert first["run_id"] == retry["run_id"] and retry["state"] == "skipped" and retry["accepted"] == 2
        revisit = ingest_external(db, platform, post, comments, observed_at="2026-12-05T00:00:00Z")
        assert [result["new_comments"] for result in (first, retry, revisit)] == [2, 0, 0]
    assign_all(db)
    data = detail(db, "p_a", "all")
    assert (data["mention_count"], data["work_count"], data["known_author_count"]) == (5, 3, 3)
    assert {row["work_url"] for row in data["evidence"] if row["platform"] in posts} == set(posts.values())
    for row in data["evidence"]:
        if row["parent_id"]:
            assert row["parent"]["text"] == row["platform"] + " 一级评论"
        elif row["platform"] == "douyin":
            assert row["replies"] == []
    with closing(connect(db)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(("platform", "wid", "url"), [
    ("unknown", "1", "https://www.v2ex.com/t/1"),
    ("qqchannel", "B_1", "https://pd.qq.com.evil.example/s/A"),
    ("qqchannel", "B_1", "https://pd.qq.com/s/A?token=secret"),
    ("weibo", "111", "https://m.weibo.cn/detail/222"),
    ("zhihu", "a:1:2", "https://www.zhihu.com/question/1/answer/22"),
])
def test_unverifiable_external_work_rejected_before_database_open(tmp_path, platform, wid, url):
    db = tmp_path / "untouched.sqlite3"
    with pytest.raises(ValueError):
        ingest_external(db, platform, {"id": wid, "url": url}, [{"id": "1", "text": "内容"}])
    assert not db.exists()


def test_empty_external_read_adds_coverage_only_and_missing_text_is_unknown(tmp_path):
    db = tmp_path / "empty.sqlite3"
    post = {"id": "a:1:2", "title": "回答标题", "summary": "搜索摘要", "comments_count": 555,
            "url": "https://www.zhihu.com/question/1/answer/2"}
    with pytest.raises(ValueError):
        ingest_external(db, "zhihu", post, [{"id": "20", "summary": "只返回摘要"}, {"text": "没有编号"}])
    assert not db.exists()
    result = ingest_external(db, "zhihu", post, [], observed_at="2026-12-05T00:00:00Z")
    assert result["accepted"] == 0
    view = overview(db, "all")
    assert view["coverage"]["successful_works"] == 1 and view["coverage"]["distinct_comments"] == 0
    assert view["issues"] == []

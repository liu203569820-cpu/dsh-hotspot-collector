import json
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hotspot_problem_review import ReviewError, apply_change, review_batch
from hotspot_problem_store import connect, detail, ingest_external, init_schema, overview


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "review.sqlite3"
    init_schema(path)
    with closing(connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO need_work(platform,work_id,work_url,title) VALUES (?,?,?,?)",
            ("douyin", "123", "https://www.douyin.com/note/123", "报名"),
        )
        conn.execute(
            """INSERT INTO need_comment
                (evidence_id,platform,work_id,comment_id,parent_id,text,first_seen,last_seen,version)
                VALUES (?,?,?,?,?,?,?,?,?)""",
            ("c1", "douyin", "123", "1", None, "传了之后不知道有没有成功",
             "2026-12-04T00:00:00+00:00", "2026-12-04T00:00:00+00:00", "v1"),
        )
        conn.execute("INSERT INTO need_run (run_id,origin,observed_at,report_hash) VALUES (?,?,?,?)",
                     ("r1", "live", "2026-12-04T00:00:00+00:00", "hash"))
        conn.execute("INSERT INTO need_comment_seen (run_id,evidence_id,text) VALUES (?,?,?)",
                     ("r1", "c1", "传了之后不知道有没有成功"))
    return path


def human(db, request_id, action, **kwargs):
    return apply_change(db, dict(request_id=request_id, action=action, **kwargs), "human")


def suggest(db, row, request_id, **kwargs):
    return apply_change(db, dict(request_id=request_id, evidence_id=row["evidence_id"],
                                 version=row["version"], batch_ref=row["batch_ref"],
                                 **kwargs), "ai")


def test_human_split_sticks_through_ai_reprocessing(db):
    original = human(db, "create", "create", title="删不掉旧材料")
    row = review_batch(db)["items"][0]
    assigned = suggest(db, row, "set", problem_id=original["problem_id"], role="mention",
                       quote="不知道有没有成功")
    new = human(db, "split", "split", problem_id=assigned["problem_id"],
                expected_version=assigned["version"], new_problem={"title": "提交状态不明"},
                evidence_ids=["c1"])
    with closing(connect(db)) as conn:
        rows = {r["problem_id"]: (r["role"], r["assigned_by"])
                for r in conn.execute("SELECT * FROM need_assignment")}
    assert rows == {original["problem_id"]: ("excluded", "human"), new["problem_id"]: ("mention", "human")}
    assert review_batch(db, reprocess=True)["items"] == []
    with pytest.raises(ReviewError) as error:
        suggest(db, row, "late", problem_id=original["problem_id"], role="mention", quote="不知道")
    assert error.value.status == 409
    assert suggest(db, row, "set", problem_id=original["problem_id"], role="mention",
                   quote="不知道有没有成功") == assigned


def test_merge_dedup_and_keep_old_id_and_reject_conflicts(db):
    first = human(db, "p1", "create", title="旧组")
    second = human(db, "p2", "create", title="新组")
    one = human(db, "one", "assign", problem_id=first["problem_id"], expected_version=1,
                evidence_id="c1", role="mention")
    two = human(db, "two", "assign", problem_id=second["problem_id"], expected_version=1,
                evidence_id="c1", role="excluded")
    params = dict(problem_id=first["problem_id"], expected_version=one["version"],
                  target_id=second["problem_id"], target_version=two["version"])
    with pytest.raises(ReviewError) as error:
        human(db, "merge", "merge", **params)
    assert error.value.code == "MERGE_CONFLICT"
    result = human(db, "merge", "merge", confirm_conflicts=True, **params)
    assert result == human(db, "merge", "merge", confirm_conflicts=True, **params)
    with closing(connect(db)) as conn:
        assert conn.execute("SELECT merged_into FROM need_problem WHERE problem_id=?",
                            (first["problem_id"],)).fetchone()[0] == second["problem_id"]
        rows = conn.execute("SELECT role FROM need_assignment WHERE evidence_id='c1'").fetchall()
        assert sorted(r[0] for r in rows) == ["excluded", "excluded"]
        audit = json.loads(conn.execute("SELECT change_json FROM need_change WHERE request_id='merge'").fetchone()[0])
        assert audit["command"]["target_id"] == second["problem_id"]


def test_batch_proof_quote_redaction_stale_version_and_ai_replacement(db):
    with closing(connect(db)) as conn, conn:
        conn.execute("UPDATE need_comment SET text=text || ' 99000000000000000X' WHERE evidence_id='c1'")
    row = review_batch(db)["items"][0]
    assert "99000000000000000X" not in row["text"]
    p1 = suggest(db, row, "new1", role="mention", quote="传了之后", new_problem={"title": "一个困难"})
    assert review_batch(db)["items"] == []
    row = review_batch(db, reprocess=True)["items"][0]
    with pytest.raises(ReviewError):
        suggest(db, row, "bad_quote", role="context", quote="没说过的话", problem_id=p1["problem_id"])
    with closing(connect(db)) as conn, conn:
        conn.execute("UPDATE need_comment SET version='v2' WHERE evidence_id='c1'")
    with pytest.raises(ReviewError) as error:
        suggest(db, row, "stale", role="no_issue")
    assert error.value.status == 409
    row = review_batch(db, reprocess=True)["items"][0]
    p2 = suggest(db, row, "new2", role="mention", quote="不知道", new_problem={"title": "另一个困难"})
    with closing(connect(db)) as conn:
        ids = [r[0] for r in conn.execute("SELECT problem_id FROM need_assignment")]
    assert ids == [p2["problem_id"]]


def test_create_and_assign_are_atomic_and_dismiss_beats_stale_model(db):
    with pytest.raises(ReviewError):
        human(db, "bad", "create", title="不能留下空问题", evidence_id="missing")
    with closing(connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM need_problem").fetchone()[0] == 0
    row = review_batch(db)["items"][0]
    assert human(db, "dismiss", "dismiss", evidence_id="c1", version="v1")["state"] == "human_no_issue"
    assert review_batch(db)["items"] == []
    with pytest.raises(ReviewError):
        suggest(db, row, "stale_review", role="mention", quote="传了之后", new_problem={"title": "已忽略"})
    created = human(db, "good", "create", title="重新归组", evidence_id="c1", role="mention")
    with closing(connect(db)) as conn:
        record = conn.execute("SELECT problem_id,role,assigned_by FROM need_assignment").fetchone()
    assert tuple(record) == (created["problem_id"], "mention", "human")


def test_stale_reprocess_offer_cannot_overwrite_another_model_result(db):
    row = review_batch(db)["items"][0]
    suggest(db, row, "initial", role="no_issue")
    first = review_batch(db, reprocess=True)["items"][0]
    second = review_batch(db, reprocess=True)["items"][0]
    suggest(db, first, "new_result", role="no_issue")
    with pytest.raises(ReviewError) as error:
        suggest(db, second, "late_result", role="mention", quote="传了之后", new_problem={"title": "旧判断"})
    assert error.value.status == 409


def test_merge_alias_preserves_distinct_evidence_total(db):
    first = human(db, "p1", "create", title="旧组", evidence_id="c1")
    second = human(db, "p2", "create", title="新组", evidence_id="c1")
    merged = human(db, "m", "merge", problem_id=first["problem_id"], expected_version=1,
                   target_id=second["problem_id"], target_version=1)
    result = overview(db, window="all")
    assert [(row["id"], row["mention_count"]) for row in result["issues"]] == [(merged["problem_id"], 1)]
    old_route = detail(db, first["problem_id"], window="all")
    assert (old_route["id"], old_route["requested_id"], len(old_route["evidence"])) == (
        second["problem_id"], first["problem_id"], 1,
    )


def test_external_review_filter_and_human_corrections_survive_refresh(db):
    post = {"id": "B_sample", "url": "https://pd.qq.com/s/Sample", "title": "报名提问"}
    body = [{"id": "1", "text": "重报还是改不了去年的材料"}]
    ingest_external(db, "qqchannel", post, body, observed_at="2026-12-04T10:00:00Z")
    model_items = review_batch(db, platform="qqchannel")["items"]
    assert [row["platform"] for row in model_items] == ["qqchannel"]
    assert "work_url" not in model_items[0]
    row = review_batch(db, platform="qqchannel", for_model=False)["items"][0]
    assert row["work_url"] == post["url"] and row["comment_id"] == "1"
    issue = human(db, "qq_human", "create", title="材料替换", evidence_id=row["evidence_id"])
    ingest_external(db, "qqchannel", post, body + [{"id": "2", "text": "找到入口了", "parent_id": "1"}],
                    observed_at="2026-12-04T11:00:00Z")
    assert [row["evidence_id"] for row in review_batch(db, platform="douyin")["items"]] == ["c1"]
    assert review_batch(db, reprocess=True, platform="qqchannel")["items"] == []
    assert [row["text"] for row in review_batch(db, platform="qqchannel")["items"]] == ["找到入口了"]
    found = detail(db, issue["problem_id"], "all")
    assert found["mention_count"] == 1 and found["known_author_count"] is None
    assert found["evidence"][0]["assigned_by"] == "human" and found["evidence"][0]["replies"][0]["text"] == "找到入口了"

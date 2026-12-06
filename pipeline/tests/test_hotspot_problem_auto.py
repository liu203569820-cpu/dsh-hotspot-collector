from contextlib import closing
import json

from test_hotspot_service import client
from hotspot_problem_auto import classify, group_unreviewed
from hotspot_problem_review import apply_change
from hotspot_problem_radar import sync_radar_evidence
from hotspot_problem_store import connect, detail, ingest_external, init_schema, overview


def test_open_questions_complaints_and_suggestions_keep_the_actual_subject():
    photo = "照片怎么改大小kb？照片压缩"
    signing = "职场小技能！超好用的签字软件"
    cases = [
        ("只想压缩图片的文件大小，不改文件图片尺寸有方法吗", photo),
        ("不行，图片变模糊了[捂脸]", photo),
        ("手机那个方式只能一张一张还是可以多张一起？", photo),
        ("可以多人签订吗", signing),
        ("一个月38元你怎么说免费", signing),
        ("我想成为赛事主理人，为什么填不了信息，不能登陆腾讯文档", "全民电竞人才计划"),
        ("陪诊预约能提前改时间吗", "社区服务"),
        ("希望以后能支持多选导出账单", "账单报表"),
        ("新版本上传发票后一直转圈", "报销"),
        ("求演示用的示例文件", "培训资料"),
        ("我想知道追风杯与星辰杯的区别", "裁判招募"),
        ("I can't switch between my monitors after the update.", "Desktop setup"),
        ("Is there a way to batch print these labels?", "Workplace"),
        ("My laptop keeps freezing halfway through a call.", "Remote work"),
        ("I’m struggling to separate the two instrument tracks.", "Recording"),
        ("When I unlock again all my programs are closed.", "Daily desktop issue"),
    ]
    labels = [classify(text, title) for text, title in cases]
    assert all(labels)
    assert len(set(label[0] for label in labels)) == len(cases)
    assert classify("图片压完就糊了", photo) == labels[1]
    assert classify("求图片", "这是我自己的手机桌面壁纸") == classify("求壁纸", "壁纸")
    assert classify("求图片", "旅行随记") != classify("求壁纸", "壁纸")
    assert classify("有粉色顺字的图纸吗？", "谁有这些拼豆图纸") == classify("有篮色顺字的图纸吗", "谁有这些拼豆图纸") == ("pattern","寻找拼豆图纸")
    assert classify("怎么领取呀","社区身份申领") == classify("怎么领取","社区身份申领")
    assert classify("怎么领取","社区身份申领") != classify("怎么领取","比赛纪念品")
    assert classify("老师是什么软件","拼豆图纸分享") == classify("这个是什么软件？","拼豆图纸分享")


def test_ordinary_conversation_and_solutions_do_not_count_as_demand():
    for text, title in [
        ("我是老鼠吗", "睡不着来玩恐怖海龟汤"),
        ("有办法打开窗户吗？", "海龟汤猜谜：房间里的线索"),
        ("谢谢，按照教程已经可以了", "下载"),
        ("不用重装，换台电脑就好了", "电脑问题"),
        ("你不能先看教程吗？这不是写得很清楚吗？", "电脑问题"),
        ("求关注，扫码进群下载资料", "福利领取"),
        ("有没有人觉得这也太可爱了", "今天的画"),
        ("打不开的话可以更换浏览器试试", "报名入口"),
        ("Have you checked the drivers?", "Monitor help"),
        ("How can I help? Please post the logs.", "Monitor help"),
        ("I couldn't find anything like that near the settings.", "A diagnostic reply"),
        ('"I want a tool that can check all formats" – identical files have identical bytes.', "Duplicate files"),
        ("If I want to record at 4k I should be using the higher bitrate.", "Screen recording"),
    ]:
        assert classify(text, title) is None, text


def test_explicit_requests_and_unsuccessful_inference():
    assert classify("蹲无偿！","约画") == ("art","想领取无偿绘稿")
    assert classify("谢谢，我已经做好了","求配队") is None
    assert classify("蹲蹲","新闻讨论") is None
    assert classify("怎么说这个帖子里也在聊这个事","") is None
    assert classify("为什么我不在化院","") is None
    assert classify("月底发布蒸汽模式版本组件库","uniappx 组件") is None
    assert classify("怎么备份新设备的音色库？","新主题")[1] == "怎么备份新设备的音色库"
    assert classify("How can I restore my local voice library?","")[1] == "How can I restore my local voice library"
    assert classify("Have you tried reinstalling the program?","") is None


def test_live_group_counts_and_edits_survive_reimport(tmp_path):
    api = client(tmp_path)
    db = tmp_path / "db.sqlite3"
    post = {"id":"q1", "url":"https://pd.qq.com/s/x1", "title":"约画与互绘"}
    ingest_external(db,"qqchannel",post,[{"id":"a","text":"蹲无偿！"},{"id":"b","text":"求笔刷"}])
    # Raw ingest can still feed the existing review API before opening the map.
    assert len(api.get("/api/problems/review/batch").json()["items"]) == 2
    state = api.get("/api/problems?window=all").json()
    assert state["summary"]["leader_count"] == 2 and state["summary"]["mentioned_comments"] == 2
    assert len(api.get("/api/problems/review/batch?reprocess=true").json()["items"]) == 2
    brush = next(item for item in state["issues"] if item["id"] == "local_brush")
    ev = api.get("/api/problems/local_brush?window=all").json()["evidence"][0]
    assert ev["assignment_method"] == "rule" and ev["work_url"] == post["url"]
    apply_change(db,{"request_id":"human-exclude","action":"assign","role":"excluded","problem_id":brush["id"],
                     "expected_version":brush["version"],"evidence_id":ev["evidence_id"]},"human")
    ingest_external(db,"qqchannel",post,[{"id":"b","text":"求笔刷"}])
    assert group_unreviewed(db) == 0
    assert overview(db,"all")["summary"]["mentioned_comments"] == 1


def test_archived_radar_is_indexed_once_and_keeps_comment_credit(tmp_path):
    db = tmp_path / "map.sqlite3"
    init_schema(db)
    day = "2026-12-04"
    item = {"id":"73","platform":"superuser","url":"https://superuser.com/questions/73/edit",
            "title":"讨论","observed_at":"2026-12-04T12:00:00Z",
            "comments":[{"id":"28","text":"如何备份设备的音色库？","url":"https://superuser.com/questions/73#comment28_73",
                         "license":"CC BY-SA 4.0","license_url":"https://creativecommons.org/licenses/by-sa/4.0/",
                         "attribution":"Example"}]}
    for mode in ("daily","special"):
        path = tmp_path / day / mode
        path.mkdir(parents=True)
        (path / "report.json").write_text(json.dumps({"date":day,"mode":mode,"status":"complete","sources":[],
                                         "items":[item]}),encoding="utf-8")
    sync_radar_evidence(db,tmp_path)
    assert group_unreviewed(db) == 1
    sync_radar_evidence(db,tmp_path)
    state = overview(db,"all")
    assert state["coverage"]["distinct_comments"] == 1 and state["summary"]["leading_mentions"] == 1
    evidence = detail(db,state["issues"][0]["id"],"all")["evidence"][0]
    assert evidence["attribution"] == "Example" and evidence["comment_url"].endswith("#comment28_73")
    with closing(connect(db)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_changed_comment_loses_stale_automatic_label(tmp_path):
    db = tmp_path / "map.sqlite3"
    post = {"id":"q1","url":"https://pd.qq.com/s/s1","title":"约画"}
    ingest_external(db,"qqchannel",post,[{"id":"1","text":"求笔刷"}],observed_at="2026-12-01T00:00:00Z")
    group_unreviewed(db)
    assert overview(db,"all")["summary"]["leading_mentions"] == 1
    # A fingerprint that changes after upgrading the rules still invalidates
    # v1's previous automatic claim.
    with closing(connect(db)) as con, con:
        con.execute("UPDATE need_review SET model_version='local-demand-rules-v1'")
    ingest_external(db,"qqchannel",post,[{"id":"1","text":"谢谢"}],observed_at="2026-12-02T00:00:00Z")
    group_unreviewed(db)
    assert overview(db,"all")["issues"] == []

import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hotspot_radar_map import radar_router, render_report


def report(mode="special"):
    return {"date": "2026-12-05", "mode": mode, "status": "partial", "planned": 180,
            "inspected": 1, "attempted": 2, "candidate_count": 4, "seeds": ["报名"],
            "sources": [{"platform": "dcloud", "status": "ok", "count": 4, "inspected": 1},
                        {"platform": "douyin", "status": "unavailable", "count": 0, "note": "授权待恢复"}],
            "items": [{"platform": "dcloud", "id": "42", "title": "<script>bad()</script>",
                       "status": "ok", "url": "https://github.com/dcloudio/uni-app/issues/42",
                       "lane": "scene", "scene": "报名", "kind": "仓库近期更新", "metric": 9,
                       "metric_name": "回复数", "updated_at": "2026-12-04",
                       "excerpt": "报名时点提交后闪退", "comments": [{"id": "7", "text": "换设备后成功"}]}],
            "leads": [], "summary": "部分来源有实读原帖。"}


def test_static_map_and_host_route(tmp_path):
    app = FastAPI()
    app.include_router(radar_router(tmp_path))
    client = TestClient(app)
    assert "尚无" in client.get("/radar").text
    data = report()
    directory = tmp_path / data["date"] / data["mode"]
    directory.mkdir(parents=True)
    (directory / "report.json").write_text(json.dumps(data), encoding="utf-8")
    render_report(data, directory)
    offline = (directory / "map.html").read_text(encoding="utf-8")
    for text in (offline, client.get("/radar").text):
        assert "热点流量地图" in text and "换设备后成功" in text and "授权待恢复" in text
        assert "<script>bad()" not in text and "&lt;script&gt;" in text
    assert client.get("/radar?date=1990-01-01&mode=special").status_code == 404
    assert client.get("/radar?mode=../secrets").status_code == 422
    assert "换设备后成功" in client.get("/radar?mode=daily").text
    assert client.get("/api/radar/report").json()["inspected"] == 1
    assert client.get("/api/radar/report?mode=special").json() == data
    assert client.get("/api/radar/report?mode=special&date=2026-01-01").status_code == 404


def test_range_navigation_and_api_use_the_same_calendar(tmp_path):
    app = FastAPI()
    app.include_router(radar_router(tmp_path))
    client = TestClient(app)
    data = report("daily")
    directory = tmp_path / data["date"] / data["mode"]
    directory.mkdir(parents=True)
    (directory / "report.json").write_text(json.dumps(data), encoding="utf-8")
    query = "view=range&mode=daily&start=2026-12-03&end=2026-12-05"
    result = client.get("/api/radar/report?" + query).json()
    assert [day["inspected"] for day in result["days"]] == [None, None, 1]
    page = client.get("/radar?" + query)
    assert page.status_code == 200 and "跨日去重原帖" in page.text
    assert "2026-12-05" in page.text and 'name="mode"' not in page.text
    assert "scope=\"col\"" in page.text and "range_start=2026-12-03" in page.text
    day = client.get("/radar?date=2026-12-05&mode=daily&range_start=2026-12-03&range_end=2026-12-05")
    assert "返回所选区间" in day.text and "start=2026-12-03" in day.text
    assert client.get("/api/radar/report?" + query.replace("daily", "special")).json() == result
    for path in ["/radar", "/api/radar/report"]:
        assert client.get(path + "?view=range&start=2026-12-05").status_code == 422
        assert client.get(path + "?view=range&start=2026-12-05&end=2026-12-04").status_code == 422
        assert client.get(path + "?view=range&date=2026-12-05").status_code == 422


def test_same_day_keeps_comments_from_both_batches_and_raw_receipt(tmp_path):
    app = FastAPI()
    app.include_router(radar_router(tmp_path))
    client = TestClient(app)
    for mode in ("daily", "special"):
        data = report(mode)
        if mode == "special":
            data["items"][0]["scene"] = "复访"
            data["items"][0]["comments"].append({"id": "8", "text": "后来用手机也成功了"})
        directory = tmp_path / data["date"] / mode
        directory.mkdir(parents=True)
        (directory / "report.json").write_text(json.dumps(data), encoding="utf-8")
    window = "view=range&start=2026-12-05&end=2026-12-05"
    day = client.get("/api/radar/report?date=2026-12-05").json()
    assert day["inspected"] == 1 and day["depth_counts"]["comments"] == 2
    totals = client.get("/api/radar/report?" + window).json()["totals"]
    assert totals["unique_posts"] == totals["post_observations"] == 1
    assert totals["comment_observations"] == 2
    for query in ("date=2026-12-05", "date=2026-12-05&mode=daily", "mode=special"):
        html = client.get("/radar?" + query).text
        assert "后来用手机也成功了" in html and "换设备后成功" in html
        assert "最新专项" not in html and "报告类型" not in html
        assert 'aria-label="DCloud · 复访 · 1 篇"' in html
    assert len(client.get("/api/radar/report?mode=daily").json()["items"][0]["comments"]) == 1


def test_local_collection_without_a_radar_archive_is_navigable(tmp_path, monkeypatch):
    import hotspot_radar_local
    data = report()
    data.update(mode="local", date="2026-12-04")
    db = tmp_path / "workflow.sqlite3"
    def local_days(source, archive):
        assert source == db
        return {data["date"]}
    def local_reports(source, start, end, archive):
        assert source == db
        return {data["date"]: data} if start.isoformat() <= data["date"] <= end.isoformat() else {}
    monkeypatch.setattr(hotspot_radar_local, "list_local_days", local_days)
    monkeypatch.setattr(hotspot_radar_local, "load_local_reports", local_reports)
    app = FastAPI()
    app.include_router(radar_router(tmp_path, db=db))
    client = TestClient(app)
    assert client.get("/api/radar/report").json()["date"] == "2026-12-04"
    page = client.get("/radar").text
    assert "2026-12-04" in page and "换设备后成功" in page
    query = "view=range&start=2026-12-03&end=2026-12-05"
    rows = client.get("/api/radar/report?" + query).json()["days"]
    assert [r["inspected"] for r in rows] == [None, 1, None]


def test_saved_hot_list_uses_beijing_observation_date_and_keeps_official_links():
    import sqlite3
    from datetime import date
    from hotspot_radar_feed import feed_observations
    from hotspot_public_source import V2EX_ID
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE hotspot_public_feed(source_id, observed_at, payload)")
    rows = [{"title":"话题", "url":"https://www.v2ex.com/t/35", "comments":90, "updated_at":"2021-01-01"},
            {"title":"外部地址","url":"https://example.org/t/1"}]
    conn.execute("INSERT INTO hotspot_public_feed VALUES (?,?,?)",
                 (V2EX_ID, "2026-12-04T16:01:00+00:00", json.dumps(rows)))
    assert list(feed_observations(conn, date(2026,12,4), date(2026,12,4))) == []
    (day, platform, leads), = feed_observations(conn, date(2026,12,5), date(2026,12,5))
    assert (day, platform, len(leads)) == ("2026-12-05", "v2ex", 1)
    assert leads[0]["metric"] == 90 and "comments" not in leads[0]
    conn.close()


def test_batch_crossing_beijing_midnight_splits_at_observation_time(tmp_path):
    app = FastAPI()
    app.include_router(radar_router(tmp_path))
    client = TestClient(app)
    data = report()
    first = data["items"][0]
    first["observed_at"] = "2026-12-05T15:59:00Z"
    second = dict(first, id="43", url=first["url"] + "3", observed_at="2026-12-05T16:00:00Z")
    data.update(inspected=2, items=[first,second])
    directory = tmp_path / data["date"] / data["mode"]
    directory.mkdir(parents=True)
    (directory / "report.json").write_text(json.dumps(data), encoding="utf-8")
    span = client.get("/api/radar/report?start=2026-12-05&end=2026-12-06").json()
    assert [r["inspected"] for r in span["days"]] == [1, 1]
    assert client.get("/api/radar/report").json()["items"][0]["url"] == second["url"]
    assert "2026-12-06" in client.get("/radar").text


def test_manual_evidence_and_repeated_collections_use_actual_daily_comment_versions(tmp_path):
    from datetime import date
    from hotspot_problem_store import ingest_external
    from hotspot_radar_local import list_local_days, load_local_reports
    from hotspot_radar_range import build_range
    db = tmp_path / "workflow.sqlite3"
    post = {"id":"post1","url":"https://pd.qq.com/s/abc","title":"图片"}
    old = {"id":"7","text":"第一次遇到"}
    new = {"id":"7","text":"已经解决"}
    for stamp, version in (("2026-12-04T15:00:00Z",old), ("2026-12-04T15:59:00Z",old),
                           ("2026-12-04T16:00:00Z",new)):
        ingest_external(db, "qqchannel", post, [version], observed_at=stamp)
    start,end = date(2026,12,4),date(2026,12,5)
    assert list_local_days(db) == {"2026-12-04", "2026-12-05"}
    local = load_local_reports(db,start,end)
    assert local["2026-12-04"]["items"][0]["comments"][0]["text"] == old["text"]
    assert local["2026-12-05"]["items"][0]["comments"][0]["text"] == new["text"]
    totals = build_range(tmp_path,start,end,local_reports=local)["totals"]
    assert totals["unique_posts"] == 1 and totals["post_observations"] == totals["comment_observations"] == 2


def test_real_browser_selects_platform_scene_and_reads_post(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    render_report(report(), tmp_path)
    with pw.sync_playwright() as session:
        browser = session.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((tmp_path / "map.html").as_uri())
        cell = page.get_by_role("button", name="DCloud · 报名 · 1 篇")
        cell.click()
        assert cell.get_attribute("aria-pressed") == "true"
        details = page.locator(".evidence details").first
        details.locator("summary").click()
        pw.expect(details).to_contain_text("换设备后成功")
        assert details.get_by_role("link", name="打开原帖").get_attribute("href").endswith("issues/42")
        page.get_by_role("button", name="全部原帖").click()
        assert cell.get_attribute("aria-pressed") == "false"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        browser.close()


def test_agent_judgment_and_followup_are_linked_to_originals(tmp_path):
    data = report()
    post = data["items"][0]["url"]
    data["focus_source"] = {"date": "2026-12-04", "scene": "旧材料", "evidence_url": post}
    data["agent_brief"] = {
        "source": "DSH", "findings": [
            {"finding": "报名提交后怎样恢复", "evidence_urls": [post]},
            {"finding": "未采到的推断", "evidence_urls": ["https://example.com/unobserved"]},
        ], "next_focus": {"scene": "报名", "evidence_url": post},
    }
    document = render_report(data, tmp_path).read_text(encoding="utf-8")
    assert "报名提交后怎样恢复" in document and "未采到的推断" not in document
    assert "次日优先跟踪 · 报名" in document and "上批依据" in document


def test_public_qa_keeps_attribution_dates_and_platform_metric(tmp_path):
    data = report()
    url = "https://superuser.com/questions/42"
    license_url = "https://creativecommons.org/licenses/by-sa/4.0/"
    data["sources"] = [{"platform": "superuser", "status": "ok", "count": 1}]
    data["items"] = [{"platform": "superuser", "title": "存储问题", "url": url, "excerpt": "问题正文",
                      "attribution": "提问者甲", "license": "CC BY-SA 4.0", "license_url": license_url,
                      "published_at": "2022-01-01", "updated_at": "2026-12-04", "metric": 95,
                      "metric_name": "累计浏览量", "comments": [{"text": "回到旧版本", "url": url + "#comment7_42",
                      "attribution": "回复者乙", "license": "CC BY-SA 4.0", "license_url": license_url}]}]
    document = render_report(data, tmp_path).read_text(encoding="utf-8")
    for visible in ("提问者甲", "回复者乙", "CC BY-SA 4.0", "#comment7_42", "累计浏览量 95",
                    "原帖发布 2022-01-01", "最近活跃 2026-12-04"):
        assert visible in document


def test_review_shows_checked_evidence_and_preserves_draft(tmp_path):
    data = report()
    post = data["items"][0]["url"]
    other_post = post + "9"
    data["items"].append({**data["items"][0], "id": "429", "url": other_post})
    finding = {"finding": "初稿声称两例根因相同", "evidence_urls": [post, other_post]}
    review = {"reviewer": "Codex", "finding": "仅一例报告该症状", "evidence_urls": [post]}
    data["evidence_reviews"] = {finding["finding"]: review}
    data["agent_brief"] = {"source": "DSH", "findings": [finding]}
    html = render_report(data, tmp_path).read_text(encoding="utf-8")
    card = html.split("DSH 研判</h2>")[1].split("</section>")[0]
    primary, draft = card.split("<details")
    assert "仅一例报告该症状" in primary and "Codex" in primary
    assert post in primary and other_post not in primary
    assert "DSH 初稿" in draft and "初稿声称两例根因相同" in draft and other_post in draft
    for changes in ({"reviewer": " "}, {"evidence_urls": []},
                    {"evidence_urls": [post, "https://example.com/unobserved"]}):
        data["evidence_reviews"][finding["finding"]] = {**review, **changes}
        html = render_report(data, tmp_path).read_text(encoding="utf-8")
        card = html.split("DSH 研判</h2>")[1].split("</section>")[0]
        assert "初稿声称两例根因相同" in card and "仅一例报告该症状" not in card
        assert "<details" not in card

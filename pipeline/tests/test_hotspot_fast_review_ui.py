"""Exercise the manual Fast control in a browser with all HTTP responses mocked."""
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pw = pytest.importorskip("playwright.sync_api")
UI = Path(__file__).resolve().parents[1] / "hotspot_ui"
TOPIC = "topic_" + "a" * 32
ORIGINAL = "https://www.douyin.com/video/1000000000000000301"


def test_review_requires_host_and_click_and_tracks_selected_report():
    with pw.sync_playwright() as session:
        try:
            browser = session.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except pw.Error as error:
            if "not found" in str(error) or "doesn't exist" in str(error):
                pytest.skip("Test browser is not installed")
            raise
        page = browser.new_page()
        page.set_default_timeout(3000)
        requests = []
        checks = []
        policy = {"offPeak": True, "model": "deepseek-flash", "manual": True, "routeVerified": True}
        held = []
        runs = [dict(run_id=key, keywords=[ORIGINAL], state="partial") for key in ("hot_a", "hot_b")]
        quote = {"url": ORIGINAL, "text": "换设备后完成了", "comment_id": "11"}
        topic = {"topic_id": TOPIC, "state": "ok", "evidence": [quote]}

        def stub(route):
            path = urlsplit(route.request.url).path
            if path.endswith("/"):
                route.fulfill(path=UI / "index.html")
            elif "/static/" in path:
                route.fulfill(path=UI / path.rsplit("/", 1)[1])
            elif path.endswith("/fast-review/status"):
                checks.append(route.request.method)
                route.fulfill(json=policy, status=200 if policy else 404)
            elif path.endswith("/fast-review"):
                assert route.request.method == "POST"
                requests.append(route.request.post_data_json)
                held.append(route)
            elif path.endswith("/topics/latest"):
                route.fulfill(json=topic)
            elif path.endswith("/runs"):
                route.fulfill(json={"runs": runs})
            elif "/runs/" in path:
                run = next(r for r in runs if path.endswith("/" + r["run_id"]))
                route.fulfill(json={"run": run, "discovery": {"works": [{"url": ORIGINAL, "comments": [quote]}]}})
            else:
                route.abort()

        page.route("**/*", stub)
        page.goto("http://local.test/api/hotspot-collector/")
        select = page.locator("#topic-report").get_by_role("button", name="Fast 深读", exact=True)
        single = page.locator("#detail").get_by_role("button", name="Fast 深读", exact=True)
        pw.expect(select).to_be_enabled()
        pw.expect(single).to_be_enabled()
        pw.expect(page.locator("#topic-fast-review")).to_contain_text("当前处于官方闲时")
        assert checks == ["GET"]
        page.locator("#tab-works").click()
        page.locator("#refresh").click()
        assert requests == []
        select.click()
        pw.expect(select).to_be_disabled()
        assert requests == [{"topic_id": TOPIC}]
        held.pop().fulfill(json={"state": "skipped", "reason": "当前不在官方闲时"})
        pw.expect(page.locator("#topic-report")).to_contain_text("当前不在官方闲时")
        single.click()
        pw.expect(single).to_be_disabled()
        assert requests[-1] == {"run_id": "hot_a"}
        page.locator('[data-run="hot_b"]').click()
        pw.expect(single).to_be_enabled()
        held.pop().fulfill(json={"state": "done", "text": "<b>仅第一批的推断</b>", "refs": [quote]})
        pw.expect(page.locator("#detail")).not_to_contain_text("仅第一批的推断")
        page.locator('[data-run="hot_a"]').click()
        pw.expect(page.locator("#detail")).to_contain_text("<b>仅第一批的推断</b>")
        refs = page.locator("#detail").get_by_text("本次依据", exact=False).first
        refs.click()
        pw.expect(page.locator("#detail details[open]")).to_contain_text(quote["text"])
        assert len(requests) == 2
        page.goto("http://local.test/")
        pw.expect(page.locator("#topic-report")).to_be_visible()
        pw.expect(select).to_be_hidden()
        pw.expect(single).to_be_hidden()
        assert checks == ["GET"]
        policy["offPeak"] = False
        page.goto("http://local.test/api/hotspot-collector/")
        pw.expect(page.locator("#topic-fast-review")).to_contain_text("当前处于非闲时")
        pw.expect(select).to_be_disabled()
        assert checks == ["GET", "GET"]
        policy.update(offPeak=True, routeVerified=False)
        page.reload()
        pw.expect(page.locator("#topic-fast-review")).to_contain_text("选择官方来源")
        pw.expect(select).to_be_disabled()
        del policy["routeVerified"]
        page.reload()
        pw.expect(page.locator("#topic-fast-review")).to_contain_text("选择官方来源")
        pw.expect(select).to_be_disabled()
        policy.clear()
        page.reload()
        pw.expect(page.locator("#topic-fast-review")).to_contain_text("未取得 DSH 闲时状态")
        pw.expect(select).to_be_disabled()
        topic["state"] = "running"
        runs[0]["state"] = "failed"
        page.goto("http://local.test/api/hotspot-collector/")
        pw.expect(page.locator("#topic-state")).to_have_text("采集中")
        pw.expect(page.locator("#run-state")).to_have_text("采集失败")
        pw.expect(select).to_be_hidden()
        pw.expect(single).to_be_hidden()
        topic.update(state="ok", evidence=[])
        page.reload()
        pw.expect(page.locator("#topic-state")).to_have_text("已完成")
        pw.expect(select).to_be_hidden()
        assert len(requests) == 2
        browser.close()

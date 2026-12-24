"""Read the guide from either panel without starting a collection or a model call."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pw = pytest.importorskip("playwright.sync_api")
UI = Path(__file__).resolve().parents[1] / "hotspot_ui"


def test_creation_first_shows_active_ideas_and_withholds_unverified_cards():
    today = datetime.now(timezone(timedelta(hours=8))).date()
    base = "/api/hotspot-collector/"
    lead = dict(platform="douyin", title="原型挑战", priority="首选", idea="演示原型", benefit="择优扶持",
                requirement="发布前先复核", url="https://forum.trae.cn/t/topic/123", window="长期")
    platforms = [dict(id=key, name=name, state=state, checked=today.isoformat(), hint="本地说明")
                 for key, name, state in [("douyin","抖音","公开"), ("bilibili","B 站","公开"),
                                           ("xiaohongshu","小红书","离线")]]
    flow = dict(id="platform-opportunities", checked=today.isoformat(), platforms=platforms, cards=[
        dict(lead, platform="bilibili", title="互动演示",url="https://www.bilibili.com/opus/111"),
        dict(lead, platform="xiaohongshu", title="应被离线保护拦下"),
        lead, dict(lead, title="旧项目", priority="备选", window=f"截止 {today - timedelta(days=1)}"),
        dict(lead, title="今日征集", priority="备选", window=f"截止 {today}"),
        dict(lead, title="等待公告", priority="待核", window="预告"),
        dict(lead, title="无效链接", priority="备选", url="javascript:void(0)")])
    changes = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if route.request.method != "GET" or not path.startswith(base):
            changes.append(path)
            return route.abort()
        if path == base:
            return route.fulfill(path=UI / "index.html")
        if path.startswith(base + "static/"):
            return route.fulfill(path=UI / Path(path).name)
        if path == base + "api/usage":
            return route.fulfill(json={"workflows":[flow]})
        return route.fulfill(json={})

    with pw.sync_playwright() as session:
        browser = session.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        page = browser.new_page(viewport={"width":390, "height":844}, color_scheme="dark")
        page.route("**/*", serve)
        page.goto("http://local.test" + base)
        region = page.get_by_role("region", name="官方活动与扶持")
        pw.expect(region).to_contain_text("今日截止")
        pw.expect(region).not_to_contain_text("应被离线保护拦下")
        region.get_by_role("button", name="小红书").click()
        pw.expect(region).to_contain_text("仅离线选题")
        pw.expect(region.locator("#opp-toggle")).to_be_hidden()
        region.get_by_role("button", name="抖音").click()
        pw.expect(region.locator("#opp-pick")).to_contain_text("演示原型")
        region.get_by_role("button", name="展开 3 项").click()
        pw.expect(region.get_by_role("article")).to_have_count(3)
        pw.expect(region).not_to_contain_text("旧项目")
        pw.expect(region.get_by_role("button", name="复制选题")).to_have_count(2)
        assert region.evaluate("el => el.scrollWidth <= el.clientWidth")
        platforms[0]["checked"] = str(today - timedelta(days=5))
        region.get_by_role("button", name="刷新").click()
        pw.expect(region).to_contain_text("清单待复核")
        pw.expect(region.get_by_role("button", name="复制选题")).to_have_count(0)
        pw.expect(region.locator("#opp-next")).to_be_hidden()
        region.get_by_role("button", name="B 站").click()
        pw.expect(region.get_by_role("button",name="复制选题")).to_have_count(1)
        assert not changes
        browser.close()


@pytest.mark.parametrize(("prefix", "path"), [("/", ""), ("/api/hotspot-collector/", "problems")])
def test_usage_is_discoverable_and_read_only(prefix, path):
    catalog = {
        "title": "热点采集器", "version": 1, "start": "先查本机样本。",
        "workflows": [{"title": "已有样本", "steps": ["读原帖和父评论。"]}],
        "rules": ["仅手动在官方闲时使用 Fast。"],
        "tools": {
            "hotspot_find": {"summary": "查本机作品", "effect": "只读", "example": {"keyword": "报名"},
                             "next": "回查原帖", "http": "GET /api/discover"},
            "hotspot_collect": {"summary": "读取原作品", "effect": "联网", "example": {"keyword": "<原帖>"},
                                "next": "保存 run_id"},
        },
    }
    calls = []
    with pw.sync_playwright() as session:
        try:
            browser = session.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        except pw.Error as exc:
            if "not found" in str(exc) or "doesn't exist" in str(exc):
                pytest.skip("Test browser is not installed")
            raise
        page = browser.new_page(viewport={"width": 390 if path else 1280, "height": 800})
        page.set_default_timeout(3000)

        def serve(route):
            endpoint = urlsplit(route.request.url).path
            calls.append((route.request.method, endpoint))
            if endpoint == prefix + path:
                route.fulfill(path=UI / ("problems.html" if path else "index.html"))
            elif "/static/" in endpoint:
                route.fulfill(path=UI / endpoint.rsplit("/", 1)[-1])
            elif endpoint == prefix + "api/usage":
                # The collector loads the public activity summary on entry. Keep the
                # guide's independent failure and retry test on both routes.
                count = sum(url == endpoint for _, url in calls)
                success = count != (1 if path else 2)
                route.fulfill(json=catalog if success else {}, status=200 if success else 503)
            elif endpoint.endswith("/runs"):
                route.fulfill(json={"runs": []})
            elif endpoint.endswith("/problems"):
                route.fulfill(json={"problems": [], "coverage": {}, "queue": []})
            else:
                route.fulfill(json={})

        page.route("**/*", serve)
        page.goto("http://local.test" + prefix + path)
        entry = page.get_by_role("link", name="使用方法", exact=True)
        pw.expect(entry).to_be_visible()
        if not path:
            pw.expect(page.locator("#opp-checked")).to_have_text("本地清单读取失败")
        assert calls.count(("GET", prefix + "api/usage")) == (0 if path else 1)
        entry.click()
        dialog = page.get_by_role("dialog", name="使用方法")
        dialog.get_by_role("button", name="重试").click()
        pw.expect(dialog).to_contain_text(catalog["start"])
        select = dialog.get_by_label("选择工具")
        select.select_option("hotspot_collect")
        pw.expect(dialog).to_contain_text("<原帖>")
        pw.expect(dialog).to_contain_text("保存 run_id")
        pw.expect(dialog).to_contain_text("联网")
        dialog.get_by_text("已有样本", exact=True).click()
        pw.expect(dialog.get_by_text("读原帖和父评论。")).to_be_visible()
        pw.expect(dialog.get_by_role("link", name="机器可读 JSON")).to_have_attribute("href", "./api/usage")
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        page.keyboard.press("Escape")
        pw.expect(dialog).to_be_hidden()
        pw.expect(entry).to_be_focused()
        entry.click()
        pw.expect(dialog).to_be_visible()
        assert calls.count(("GET", prefix + "api/usage")) == (2 if path else 3)
        assert all(method == "GET" for method, _ in calls)
        browser.close()

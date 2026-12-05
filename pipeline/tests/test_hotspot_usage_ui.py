"""Read the guide from either panel without starting a collection or a model call."""
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pw = pytest.importorskip("playwright.sync_api")
UI = Path(__file__).resolve().parents[1] / "hotspot_ui"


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
                success = sum(url == endpoint for _, url in calls) > 1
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
        assert ("GET", prefix + "api/usage") not in calls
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
        assert calls.count(("GET", prefix + "api/usage")) == 2
        assert all(method == "GET" for method, _ in calls)
        browser.close()

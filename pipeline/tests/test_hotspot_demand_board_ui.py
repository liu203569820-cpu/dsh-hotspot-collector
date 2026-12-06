"""Check the collector's visible demand shares and evidence link with offline data."""
import sys
from itertools import combinations
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pw = pytest.importorskip("playwright.sync_api")
UI = Path(__file__).resolve().parents[1] / "hotspot_ui"
BASE = "/api/hotspot-collector/"
ORIGINAL = "https://www.douyin.com/video/7710000000000000100"
QUOTE = "演示：更换材料后，预览仍显示旧文件。"


def test_home_board_tiles_fill_area_by_mentions_and_open_evidence():
    issues = [{"id": key, "title": title, "mention_count": count, "status": "unverified", "work_count": 1}
              for key, title, count in (("replace", "替换旧材料", 5), ("save", "保存草稿", 1), ("print", "打印材料", 1))]

    def stub(route):
        path = urlsplit(route.request.url).path.removeprefix(BASE)
        if path in ("", "problems"):
            route.fulfill(path=UI / ("index.html" if not path else "problems.html"))
        elif path.startswith("static/"):
            route.fulfill(path=UI / Path(path).name)
        elif path == "api/problems":
            route.fulfill(json={"issues": issues, "summary": {"mentioned_comments": 7}})
        elif path == "api/problems/replace":
            route.fulfill(json={**issues[0], "evidence": [{"text": QUOTE, "work_url": ORIGINAL}]})
        else:
            route.abort()

    with pw.sync_playwright() as session:
        browser = session.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.route("**/*", stub)
        page.goto("http://local.test" + BASE)
        frame = page.frame_locator("#needs-preview-board")
        board = frame.locator("#demand-board")
        tiles = board.locator(".treemap-cell")
        pw.expect(tiles).to_have_count(3)
        for width in (1280, 390, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            board.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            surface = board.bounding_box()
            assert 0 <= surface["y"] < 900 and surface["height"] > 100
            total_area = surface["width"] * surface["height"]
            bounds = []
            for issue in issues:
                tile = board.locator(f'.treemap-cell[data-problem-id="{issue["id"]}"]')
                rect = tile.bounding_box()
                share = rect["width"] * rect["height"] / total_area
                assert share == pytest.approx(issue["mention_count"] / 7, abs=.001)
                bounds.append((rect["x"], rect["x"] + rect["width"], rect["y"], rect["y"] + rect["height"]))
            for (x1, x2, y1, y2), (u1, u2, v1, v2) in combinations(bounds, 2):
                assert min(x2, u2) - max(x1, u1) < 1 or min(y2, v2) - max(y1, v1) < 1
        board.get_by_role("link", name="替换旧材料", exact=False).click()
        dialog = page.get_by_role("dialog")
        pw.expect(dialog.get_by_role("heading", name="替换旧材料")).to_be_visible()
        pw.expect(dialog.get_by_text(QUOTE, exact=True)).to_be_visible()
        pw.expect(dialog.get_by_role("link", name="打开抖音原帖", exact=False)).to_have_attribute("href", ORIGINAL)
        browser.close()

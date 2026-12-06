"""Render saved hotspot observations by Beijing calendar day."""
from math import ceil, sqrt
from urllib.parse import urlencode

from hotspot_radar_map import STATES, document, esc, platform_name


RANGE_STYLE = """
.range-table{width:max-content;min-width:100%;font-variant-numeric:tabular-nums}
.range-table th,.range-table td{white-space:nowrap}
.range-table .numeric{color:#254e3b;padding-inline:10px}
.range-table a.tile{display:block;min-width:42px;padding:8px 6px;border-radius:5px;font-weight:700;text-decoration:none}
.range-table a.tile:hover{text-decoration:underline}.range-table .heat4,.range-table .heat5{color:white}
.range-table :is(td,th):first-child{position:sticky;left:0;z-index:1;background:white}
.range-table th .day-status{display:block;font-size:11px;font-weight:400;color:#58695e}
.range-table .date-cell{font-weight:600;font-size:14px}
.range-window{max-height:36rem;overflow:auto;isolation:isolate}
.range-window thead th{position:sticky;top:0;z-index:2;background:white}
.range-window thead th:first-child{z-index:3}
.range-dates{display:none;background:#f5f8f3;padding:12px 16px;margin-top:14px;border-radius:8px;scroll-margin:18px}
.range-dates:target{display:block}.range-dates ul{display:flex;gap:5px 18px;flex-wrap:wrap;list-style:none;margin:8px 0;padding:0}
.range-counts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr))}
.range-counts div{margin:0;padding:4px 12px}
@media(max-width:650px){.range-counts{grid-template-columns:repeat(2,minmax(0,1fr));row-gap:8px}
.range-counts div:nth-child(even){border:0}.range-table th{min-width:auto}.range-table .date-cell{min-width:90px}}
"""

DAY_STATUS = {"complete": "已完成", "partial": "部分完成", "failed": "采集失败",
              "invalid": "采集记录异常", "missing": "无采集记录"}


def day_link(report, date, platform=None, scene=None):
    query = {"date": date, "range_start": report["start"], "range_end": report["end"]}
    if platform:
        query["platform"] = platform
    if scene:
        query["scene"] = scene
    return esc("./radar?" + urlencode(query) + ("#evidence" if platform else ""))


def count_text(value):
    return "—" if value is None else str(value)


def tile(count, largest, label, url=None):
    if count is None:
        return f'<span class="zero missing" aria-label="{esc(label)}" title="{esc(label)}">—</span>'
    if not count:
        return f'<span class="zero" aria-label="{esc(label)}">0</span>'
    level = ceil(5 * sqrt(count / largest))
    return (f'<a class="tile heat{level}" href="{url}" aria-label="{esc(label)}" '
            f'title="{esc(label)}">{count}</a>')


def day_matrix(report):
    days = report["days"]
    platforms = report["platforms"]
    largest = max((n for day in days for n in day["platforms"].values() if n), default=1)
    headings = ["采集日期", "实读原帖", "实读评论", *(platform_name(p) for p in platforms)]
    headers = "".join(f'<th scope="col">{esc(title)}</th>' for title in headings)
    rows = []
    for day in days:
        date = day["date"]
        status = DAY_STATUS[day["status"]]
        date_label = esc(date)
        if day["status"] in {"complete", "partial", "failed"}:
            date_label = f'<a href="{day_link(report, date)}" aria-label="打开 {esc(date)} 当日地图">{esc(date)}</a>'
        cells = [
            f'<th class="date-cell" scope="row">{date_label}<small class="day-status">{status}</small></th>',
            f'<td class="numeric">{count_text(day["inspected"])}</td>',
            f'<td class="numeric">{count_text(day["comments"])}</td>',
        ]
        for platform in platforms:
            count = day["platforms"].get(platform)
            source_status = day["source_status"].get(platform)
            status_text = (STATES.get(source_status, "未观测") if day["status"] in {"complete", "partial"}
                           else status)
            value = status_text if count is None else f"实读 {count} 篇"
            link = day_link(report, date, platform) if count else None
            cells.append("<td>" + tile(count, largest, f"{date} · {platform_name(platform)} · {value}", link) + "</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return (f'<div class="scroll range-window" tabindex="0" role="region" aria-label="按天查看各平台实读量">'
            f'<table class="matrix range-table" aria-label="每日采集与各平台实读量">'
            f'<thead><tr>{headers}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def direction_matrix(report):
    if not report["matrix"]:
        return '<p class="note">所选日期内尚无可归入方向的实读原帖。</p>'
    cells = {(c["platform"], c["scene"]): c for c in report["matrix"]}
    largest = max(c["unique_posts"] for c in cells.values())
    available = {p for d in report["days"] for p, n in d["platforms"].items() if n is not None}
    headers = "".join(f'<th scope="col">{esc(s)}</th>' for s in report["scenes"])
    rows, dates_panels = [], []
    for i, platform in enumerate(report["platforms"]):
        name = platform_name(platform)
        row = [f'<th scope="row">{esc(name)}</th>']
        for j, scene in enumerate(report["scenes"]):
            cell = cells.get((platform, scene))
            if cell and cell["unique_posts"]:
                unique = cell["unique_posts"]
                panel = f"range-dates-{i}-{j}"
                label = f"{name} · {scene} · {unique} 篇独立原帖，查看观察日期"
                row.append("<td>" + tile(unique, largest, label, "#" + panel) + "</td>")
                links = "".join(f'<li><a href="{day_link(report, day, platform, scene)}">{esc(day)}</a></li>'
                                for day in cell["dates"])
                dates_panels.append(
                    f'<section class="range-dates" id="{panel}" tabindex="-1">'
                    f'<h3>{esc(name)} · {esc(scene)}</h3>'
                    f'<p>{unique} 篇独立原帖 · 合计实读 {cell["observations"]} 篇次</p>'
                    f'<ul aria-label="进入当日原帖与评论">{links}</ul>'
                    '<a href="#range-directions">收起观察日期</a></section>')
            else:
                count = 0 if platform in available else None
                value = "实读 0 篇" if count == 0 else "未观测"
                row.append("<td>" + tile(count, largest, f"{name} · {scene} · {value}") + "</td>")
        rows.append("<tr>" + "".join(row) + "</tr>")
    return (f'<div class="scroll" tabindex="0" role="region" aria-label="按平台和方向查看独立原帖">'
            f'<table class="matrix range-table" aria-label="区间各方向的独立原帖数量">'
            f'<thead><tr><th scope="col">来源</th>{headers}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            + "".join(dates_panels))


def build_range_report(report, nav=""):
    totals = report["totals"]
    start, end = report["start"], report["end"]
    stat_values = [
        (f'{totals["observed_days"]} / {totals["calendar_days"]}', "有观测天数 / 区间天数"),
        (count_text(totals["unique_posts"]), "跨日去重原帖"),
        (count_text(totals["post_observations"]), "累计实读篇次"),
        (count_text(totals["comment_observations"]), "累计评论条次"),
    ]
    stats = "".join(f'<div><b>{value}</b>{label}</div>' for value, label in stat_values)
    content = (
        f'{nav}<header><div><p class="kicker">{esc(start)} 至 {esc(end)} · 北京时间</p>'
        '<h1>热点流量地图 · 区间</h1></div></header>'
        f'<div class="statbar range-counts">{stats}</div>'
        '<section class="card"><h2>每日采集</h2>'
        '<p class="muted">每天汇总当天全部采集，同一原帖在当天只计一次。点日期查看当日地图，点平台数字查看原帖和评论。'
        '0 表示实读零篇，— 表示缺少观测。</p>'
        + day_matrix(report) + '</section>'
        '<section class="card" id="range-directions"><h2>区间平台与方向</h2>'
        '<p class="muted">同一原帖多天出现，在同一格内计一次。点数字选择观察日期，查看当时保存的证据。</p>'
        + direction_matrix(report)
        + '<p class="note">累计篇次和评论条次按天相加，包含跨日复查。同一篇原帖可随归类出现在多个方向。'
          '格内数字反映采样覆盖，平台曝光量需另行核实。</p></section>')
    return document(f'{start} 至 {end} · 热点流量地图', content, extra_style=RANGE_STYLE)

"""Readable, portable radar reports. The chart counts inspected original posts."""
import html
import json
import os
import re
import tempfile
from collections import Counter
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from hotspot_radar_day import archive_calendar, build_day
from hotspot_radar_range import MAX_RANGE_DAYS, build_range


RADAR_OUTPUT = Path(__file__).resolve().parents[1] / "outputs" / "hotspot-radar"
PLATFORMS = {"douyin": "抖音", "qqchannel": "QQ 频道", "weibo": "微博", "zhihu": "知乎",
             "dcloud": "DCloud", "v2ex": "V2EX", "miniprogram_github": "小程序开源项目",
             "superuser": "Super User · 国际工具问答"}
MODES = {"daily": "热点日报", "special": "30 倍专项"}
STATES = {"ok": "已取得样本", "complete": "已完成", "partial": "部分完成", "failed": "未完成",
          "empty": "本次未命中", "unavailable": "来源不可用", "rate_limited": "受限流",
          "metadata_only": "仅有线索", "auth_required": "待授权", "skipped": "已跳过"}
STYLE = """
:root{color-scheme:light;font:15px/1.55 Inter,"Microsoft YaHei UI","Microsoft YaHei",sans-serif;color:#20332a;background:#f3f5ef}
*{box-sizing:border-box}body{margin:0}main{max-width:1180px;margin:auto;padding:clamp(16px,4vw,48px)}
h1,h2,h3,p,ol,ul{margin:0}h1{font-size:clamp(29px,5vw,48px);line-height:1.2;letter-spacing:-.035em;margin:.2em 0}
h2{font-size:20px;letter-spacing:-.02em}h3{font-size:15px}button,select{font:inherit}a{color:#176547;text-underline-offset:3px}
:focus-visible{outline:3px solid #287c60;outline-offset:2px}header,.head,.statbar,.controls,nav{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header,.head{justify-content:space-between}nav{margin-bottom:20px}.archive{max-width:100%;padding:8px;border:1px solid #c4d1c6;border-radius:7px;background:#fff}
.kicker,.muted,small{color:#50645a;font-size:13px}.kicker{font-weight:600}.summary{max-width:85ch;margin:10px 0}
.statbar{gap:0;border-block:1px solid #c8d3c9;margin:20px 0 26px;padding:12px 0}
.statbar div{padding:2px 25px 2px 0;margin-right:25px;border-right:1px solid #ced8cf}.statbar div:last-child{border:0}
.statbar b{display:block;color:#134e3d;font-size:22px}.card{background:white;border:1px solid #d2ded4;border-radius:12px;padding:clamp(14px,2.2vw,26px);margin:16px 0}
.scroll{overflow-x:auto;margin-top:14px}.matrix{border-collapse:separate;border-spacing:4px;width:100%;font-variant-numeric:tabular-nums}
.matrix th{font-size:13px;font-weight:600;text-align:center;padding:3px 6px}.matrix th:first-child{text-align:left;white-space:nowrap}
.matrix td{text-align:center}.matrix button,.zero{width:100%;min-width:42px;border:0;border-radius:5px;color:#194c3c;display:block;padding:9px 6px}
.matrix button{cursor:pointer;font-weight:700}.matrix button[aria-pressed=true]{outline:3px solid #142e25;outline-offset:1px}
.heat1{background:#dceade}.heat2{background:#c5dec5}.heat3{background:#96c39f}.matrix .heat4{background:#397e62;color:white}.matrix .heat5{background:#16593f;color:white}
.zero{background:#f0f3ef;color:#6a786e}.missing{color:#846d4c;background:#f5f2eb}
.sources{list-style:none;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(225px,100%),1fr));gap:9px;margin-top:12px}
.sources li{border:1px solid #dae4db;border-radius:7px;padding:10px;overflow-wrap:anywhere}.sources p{font-size:13px;color:#54645a}
.evidence details{border-top:1px solid #dbe3dc;padding:10px 0}.evidence summary{cursor:pointer;overflow-wrap:anywhere}
.meta{font-size:12px;color:#5d7065}.evidence summary strong{display:block;margin:2px 0 2px 16px}.body{margin:8px 0 2px 16px}
blockquote{margin:7px 0;padding:4px 10px;border-left:3px solid #85b19a;color:#304b40;white-space:pre-line;overflow-wrap:anywhere}
.controls{margin:10px 0}button.reset{border:1px solid #bdcfc2;background:#fff;color:#185539;border-radius:7px;padding:6px 12px;cursor:pointer}
.rawlinks{margin:10px 0 0 20px;padding:0;overflow-wrap:anywhere}.rawlinks li{padding:3px 0}.note{margin-top:12px;color:#5e695d;font-size:13px}.issues{margin-top:12px}
.highlights{padding:0;list-style:none;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:10px;margin-top:12px}
.highlights li{padding:10px 13px;border-left:3px solid #9ab6a2;background:#f4f7f2;overflow-wrap:anywhere}.highlights span{display:block}
.range-controls{display:flex;align-items:end;gap:10px 14px;flex-wrap:wrap;margin:0 0 20px;padding:14px 16px;background:#fff;border:1px solid #d2ded4;border-radius:10px}
.range-controls label{font-size:13px;color:#50645a;display:grid;gap:4px}.range-controls input,.range-controls select{min-width:0;max-width:100%;font:inherit;color:#20332a;background:#fff;border:1px solid #b6c7bb;border-radius:6px;padding:7px 9px}
.range-controls button{border:1px solid #175a43;border-radius:6px;background:#175a43;color:white;font:inherit;cursor:pointer;padding:7px 15px}
.range-shortcuts{align-self:center;display:flex;gap:12px;flex-wrap:wrap}.range-shortcuts a[aria-current=true]{font-weight:bold;text-decoration-thickness:2px}
.range-controls p{width:100%}.range-error{color:#8a341d}
[hidden]{display:none!important}@media(max-width:600px){.statbar{display:grid;grid-template-columns:repeat(3,1fr)}
.statbar div{padding:0 7px;margin:0}.statbar b{font-size:19px}.card{padding:13px}.matrix th{min-width:64px}.matrix{width:auto;min-width:100%}}
"""
SCRIPT = """
const cells = [...document.querySelectorAll('button[data-platform]')];
const records = [...document.querySelectorAll('.evidence details')];
function selectEvidence(button, platform, scene, label) {
  cells.forEach(cell => cell.setAttribute('aria-pressed',String(cell === button)));
  let shown = 0;
  for (const row of records) {
    const scopes = JSON.parse(row.dataset.scopes);
    row.hidden = !scopes.some(s => (!platform || s.platform === platform) && (!scene || s.scene === scene));
    if (!row.hidden) shown++;
  }
  document.getElementById('selection').textContent = label + '，显示 ' + shown + ' 篇';
}
function selectCell(button) {
  selectEvidence(button, button?.dataset.platform, button?.dataset.scene, button?.getAttribute('aria-label') || '全部原帖');
}
cells.forEach(cell => cell.addEventListener('click',() => {
  selectCell(cell.getAttribute('aria-pressed') === 'true' ? null : cell);
  document.getElementById('evidence').scrollIntoView({block:'start'});
}));
document.getElementById('reset')?.addEventListener('click',() => selectCell(null));
document.getElementById('archive')?.addEventListener('change',event => location.assign(event.target.value));
if (document.getElementById('selection')) {
  const query = new URLSearchParams(location.search);
  const platform = query.get('platform'), scene = query.get('scene');
  if (platform || scene) {
    const cell = cells.find(el => el.dataset.platform === platform && el.dataset.scene === scene);
    const source = cells.find(el => el.dataset.platform === platform)?.closest('tr')?.querySelector('th')?.textContent || platform;
    selectEvidence(cell, platform, scene, [source, scene].filter(Boolean).join(' · '));
  }
}
"""


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def platform_name(value):
    return PLATFORMS.get(value, value)


def anchor(url, label):
    try:
        parts = urlsplit(url or "")
        if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password:
            return f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(label)}</a>'
    except ValueError:
        pass
    return esc(label)


def scope(item):
    return str(item["platform"]), str(item.get("scene") or "开放发现")


def scopes(item):
    return {(s["platform"], s["scene"]) for s in item.get("observation_scopes", [])} or {scope(item)}


def indicators(item):
    parts = [item.get("kind")]
    if item.get("rank") is not None and "榜" in (item.get("kind") or ""):
        parts.append(f'原榜第 {item["rank"]} 名')
    if item.get("metric") is not None and item.get("metric_name"):
        parts.append(f'{item["metric_name"]} {item["metric"]}')
    if item.get("published_at"):
        parts.append("原帖发布 " + str(item["published_at"]))
    if item.get("updated_at"):
        parts.append("最近活跃 " + str(item["updated_at"]))
    return " · ".join(esc(v) for v in parts if v)


def credit(item):
    labels = []
    if item.get("attribution"):
        labels.append("署名 " + esc(item["attribution"]))
    if item.get("license"):
        labels.append(anchor(item.get("license_url"), item["license"]))
    return '<small>' + ' · '.join(labels) + '</small>' if labels else ''


def matrix(items, sources):
    counts = Counter(key for item in items for key in sorted(scopes(item)))
    scenes = [s for s, _ in Counter(scene for item in items for scene in sorted({s for _, s in scopes(item)})).most_common()]
    if not scenes:
        return '<p class="note">本次尚无实读原帖。来源状态见下方。</p>'
    largest = max(counts.values())
    rows = []
    for source in sources:
        platform = source["platform"]
        label = platform_name(platform)
        cells = []
        for scene in scenes:
            count = counts[platform, scene]
            if count:
                shade = max(1, (5 * count + largest - 1) // largest)
                tile = (f'<button class="heat{shade}" data-platform="{esc(platform)}" data-scene="{esc(scene)}" '
                        f'aria-pressed="false" aria-label="{esc(label)} · {esc(scene)} · {count} 篇">{count}</button>')
            elif source.get("observed") is False or source.get("status") in {"unavailable", "rate_limited", "auth_required", "access_denied", "interrupted", "failed", "skipped"}:
                tile = '<span class="zero missing" aria-label="来源本次未能观测">—</span>'
            else:
                tile = '<span class="zero">0</span>'
            cells.append(f'<td>{tile}</td>')
        rows.append(f'<tr><th scope="row">{esc(label)}</th>{"".join(cells)}</tr>')
    columns = "".join(f'<th scope="col">{esc(scene)}</th>' for scene in scenes)
    return (f'<div class="scroll"><table class="matrix" aria-label="平台与方向的实读原帖数量">'
            f'<thead><tr><th scope="col">来源</th>{columns}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def source_rows(sources, platform_counts):
    rows = []
    for source in sources:
        key = source["platform"]
        state = STATES.get(source.get("status"), source.get("status", "未知"))
        candidates = source.get("count")
        prefix = f'候选 {esc(candidates)} 篇 · ' if candidates is not None else ''
        evidence = "实读量未知" if source.get("observed") is False else f"实读 {platform_counts[key]} 篇"
        rows.append(f'<li><strong>{esc(platform_name(key))}</strong> · {esc(state)}'
                    f'<p>{prefix}{evidence}</p>'
                    f'<p>{esc(source.get("note") or source.get("reason"))}</p></li>')
    return '<ul class="sources">' + "".join(rows) + '</ul>'


def evidence_row(item):
    platform, scene = scope(item)
    row_scopes = [{"platform": p, "scene": s} for p, s in sorted(scopes(item))]
    comments = item.get("comments") or item.get("quotes") or []
    excerpts = item.get("excerpts") or [item.get("excerpt")]
    body = "".join(f'<blockquote>{esc(excerpt)}</blockquote>' for excerpt in excerpts if excerpt)
    originals = [url for url in item.get("original_urls", []) if url != item.get("url")]
    links = [anchor(item.get("url"), "打开原帖"), *(anchor(url, "其他原帖链接") for url in originals)]
    quotes = []
    for comment in comments:
        quote = comment.get("text") if isinstance(comment, dict) else comment
        if quote:
            citation = credit(comment) if isinstance(comment, dict) else ''
            if isinstance(comment, dict) and comment.get("url"):
                citation += ' ' + anchor(comment["url"], "原回复")
            quotes.append(f'<blockquote>{esc(quote)}</blockquote>{citation}')
    method = item.get("details_method") or ""
    return (f'<details data-platform="{esc(platform)}" data-scene="{esc(scene)}" data-scopes="{esc(json.dumps(row_scopes, ensure_ascii=False))}"><summary>'
            f'<span class="meta">{esc(platform_name(platform))} · {esc(scene)} · '
            f'{"开放发现" if item.get("lane") == "open" else "场景追查"}</span>'
            f'<strong>{esc(item.get("title"))}</strong></summary><div class="body">'
            f'<p class="meta">{indicators(item)}</p>'
            + (f'<p class="meta">取证方式 · {esc(method)}</p>' if method else '')
            + (f'<h3>原帖摘录</h3>{body}{credit(item)}' if body else '')
            + (f'<h3>评论摘录</h3>{"".join(quotes)}' if quotes else '')
            + " · ".join(links) + '</div></details>')


def document(title, content, *, extra_style=""):
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)}</title>'
            f'<style>{STYLE}{extra_style}</style></head><body><main>{content}</main><script>{SCRIPT}</script></body></html>')


def finding_text(record, eligible_urls):
    if not isinstance(record, dict):
        return ""
    body = record.get("finding")
    urls = record.get("evidence_urls")
    if not isinstance(body, str) or not body.strip() or not isinstance(urls, list) or not urls:
        return ""
    if not all(isinstance(url, str) and url in eligible_urls for url in urls):
        return ""
    links = " · ".join(anchor(url, f"原帖 {index}") for index, url in enumerate(urls, 1))
    return f'{esc(body)} · {links}'


def build_report(report, nav=""):
    items = report.get("items", [])
    sources = report.get("sources", [])
    platform_counts = Counter(p for item in items for p in {key[0] for key in scopes(item)})
    merged = report["mode"] == "all"
    label = "当日采集" if merged else MODES[report["mode"]]
    date = report["date"]
    total = int(report["inspected"])
    if merged:
        comments = report.get("depth_counts", {}).get("comments")
        observed = total > 0 or report["status"] == "complete" or any(s.get("observed") for s in sources)
        stats = (f'<div><b>{total if observed else "—"}</b>当日去重原帖</div>'
                 f'<div><b>{comments if observed and comments is not None else "—"}</b>采到的评论及回复</div>')
    else:
        stats = (f'<div><b>{total} / {int(report["planned"])}</b>实读 / 计划原帖</div>'
                 f'<div><b>{esc(report.get("candidate_count", 0))}</b>发现候选</div>')
    source_groups = {}
    for item in items:
        source_groups.setdefault(item["platform"], item)
    picks = report.get("highlights") or list(source_groups.values())
    highlights = []
    for item in picks:
        excerpt = item.get("quote") or item.get("excerpt") or ""
        original = source_groups.get(item["platform"], {})
        if item["platform"] == "superuser":
            original = next((row for row in items if row.get("url") == item.get("url")), original)
            excerpt = original.get("excerpt", "")
        highlights.append(f'<li><span class="meta">{esc(platform_name(item["platform"]))} · {esc(item.get("scene"))}</span>'
                          f'{anchor(item.get("url"), item.get("title"))}'
                          + (f'<blockquote>{esc(excerpt[:210])}</blockquote>{credit(original) if item["platform"] == "superuser" else ""}' if excerpt else '') + '</li>')
    scene_counts = Counter(s for item in items for s in sorted({key[1] for key in scopes(item)}))
    directions = []
    for scene, count in scene_counts.most_common(3):
        platforms = sorted({platform_name(p) for item in items for p, s in scopes(item) if s == scene})
        directions.append(f'{esc(scene)}（{count} 篇，{esc("、".join(platforms))}）')
    focus = '<p class="summary">本次样本较集中的方向为 ' + '、'.join(directions) + '。</p>' if directions else ''
    comparison = report.get("comparison")
    comparison_text = (f'<p class="note">与 {esc(comparison["date"])} 的同条件样本比较，本次重见 '
                       f'{esc(comparison["recurring"])} 篇，另有 {esc(comparison["first_in_comparison"])} 篇本次首次见到。</p>'
                       if comparison else '<p class="note">跨日变化待同条件样本验证。</p>')
    leads = "".join(f'<li>{esc(platform_name(item.get("platform")))} · {anchor(item.get("url"), item.get("title"))}'
                    f' <small>{indicators(item)}</small></li>' for item in report.get("leads", []))
    reasons = dict.fromkeys((str(x.get("platform", "")), str(x.get("message") or x.get("note") or ""))
                            for x in report.get("issues", []) if isinstance(x, dict))
    notes = "".join(f'<li>{esc(platform_name(p))} · {esc(reason)}</li>' for p, reason in reasons if reason)
    seeds = "、".join(report.get("seeds", []))
    eligible_urls = {url for item in items for url in [item.get("url"), *item.get("original_urls", [])] if url}
    findings = []
    focus_notes = []
    for entry in report.get("agent_briefs", [report]):
        brief = entry.get("agent_brief") or {}
        reviews = entry.get("evidence_reviews") or {}
        if brief.get("source") != "DSH":
            continue
        for finding in (brief.get("findings") or [])[:3]:
            draft = finding_text(finding, eligible_urls)
            if not draft:
                continue
            review = reviews.get(finding["finding"]) if isinstance(reviews, dict) else None
            checked = finding_text(review, eligible_urls)
            reviewer = review.get("reviewer") if checked else None
            if isinstance(reviewer, str) and reviewer.strip():
                findings.append(f'<li>{checked} <small class="meta">（{esc(reviewer)} 核对）</small>'
                                f'<details><summary>查看 DSH 初稿与引用</summary><p>{draft}</p></details></li>')
            else:
                findings.append(f'<li>{draft}</li>')
        next_focus = brief.get("next_focus") or {}
        if next_focus.get("scene") and next_focus.get("evidence_url") in eligible_urls:
            focus_notes.append(f'<p class="note">次日优先跟踪 · {esc(next_focus["scene"])} · '
                               + anchor(next_focus["evidence_url"], "依据原帖") + '</p>')
    prior_focus = report.get("focus_source") or {}
    if prior_focus.get("scene") and prior_focus.get("evidence_url"):
        focus += (f'<p class="note">本批沿用 {esc(prior_focus.get("date"))} 的追查方向 · '
                  f'{esc(prior_focus["scene"])} · ' + anchor(prior_focus["evidence_url"], "上批依据") + '</p>')
    brief_card = (f'<section class="card"><h2>DSH 研判</h2><ol class="rawlinks">{"".join(dict.fromkeys(findings))}</ol>{"".join(dict.fromkeys(focus_notes))}</section>'
                  if findings else "")
    content = (f'{nav}<header><div><p class="kicker">{esc(date)} · 北京时间 · {esc(label)}</p>'
               f'<h1>热点流量地图</h1></div><span>{esc(STATES.get(report["status"],report["status"]))}</span></header>'
               f'<p class="summary">{esc(report.get("summary"))}</p>{focus}'
               f'<div class="statbar">{stats}'
               f'<div><b>{len(platform_counts)} / {len(sources)}</b>有实读 / 纳入来源</div></div>{brief_card}'
               f'<section class="card"><h2>平台与方向</h2><p class="muted">格内数字是实读独立原帖数。颜色越深，样本越多。点格子查看原帖。破折号表示该来源未能观测。</p>'
               f'{matrix(items,sources)}<p class="note">场景词 · {esc(seeds) or "开放发现"}。榜位与回复数以原平台口径展示；本图无法估算曝光量或平台总流量。</p></section>'
               + (f'<section class="card"><h2>各平台值得回看的原帖</h2><ul class="highlights">{"".join(highlights)}</ul></section>'
                  if highlights else "")
               + f'<section class="card"><h2>采样覆盖</h2>{source_rows(sources,platform_counts)}{comparison_text}'
               + (f'<details class="issues"><summary>本次读取限制</summary><ul class="rawlinks">{notes}</ul></details>' if notes else "")
               + f'</section><section class="card evidence" id="evidence"><div class="head"><h2>原帖与证据</h2>'
               f'<button id="reset" class="reset" type="button">全部原帖</button></div>'
               f'<p class="controls muted" id="selection" aria-live="polite">全部原帖，显示 {len(items)} 篇</p>'
               + "".join(evidence_row(item) for item in items) + '</section>'
               + (f'<section class="card"><details><summary>仅发现的候选线索 · {len(report.get("leads", []))} 篇</summary>'
                  f'<ul class="rawlinks">{leads}</ul></details></section>' if leads else ''))
    return document(f'{date} · {label} · 热点流量地图', content)


def render_report(report, output_dir):
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    rendered = build_report(report)
    path = directory / "map.html"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(rendered)
        except BaseException:
            handle.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def range_controls(start, end, today):
    shortcuts = []
    for length in (7, 30):
        first = today - timedelta(days=length - 1)
        href = './radar?' + urlencode({'view':'range','start':first,'end':today})
        current = ' aria-current="true"' if (first, today) == (start, end) else ''
        shortcuts.append(f'<a href="{esc(href)}"{current}>近 {length} 天</a>')
    return ('<form class="range-controls" aria-label="日期区间" action="./radar" method="get">'
            '<input type="hidden" name="view" value="range">'
            f'<label>起始日期<input type="date" name="start" value="{start.isoformat()}" required></label>'
            f'<label>结束日期<input type="date" name="end" value="{end.isoformat()}" required></label>'
            '<button type="submit">查看区间</button>'
            f'<span class="range-shortcuts">{"".join(shortcuts)}</span></form>')


def radar_router(output=RADAR_OUTPUT, db=None, archive=None):
    from hotspot_radar_local import list_local_days, load_local_reports
    from hotspot_radar_range_view import build_range_report

    router = APIRouter()
    root = Path(output).resolve()

    def reports():
        available = {}
        for path in root.glob("*/*/report.json"):
            key = (path.parent.parent.name, path.parent.name)
            if (re.fullmatch(r"\d{4}-\d{2}-\d{2}", key[0])
                    and path.resolve().is_relative_to(root) and path.is_file()):
                try:
                    Date.fromisoformat(key[0])
                except ValueError:
                    continue
                available[key] = path
        return available

    def archived_days():
        days = set(archive_calendar(root))
        if db is not None:
            days.update(list_local_days(db, archive))
        return sorted(days, reverse=True)

    def day_report(day):
        local = load_local_reports(db, day, day, archive).get(day.isoformat()) if db is not None else None
        return build_day(root, day, local_report=local)

    def range_report(first, last):
        if first > last:
            raise ValueError("开始日期不能晚于结束日期。")
        if (last - first).days >= MAX_RANGE_DAYS:
            raise ValueError(f"请选择最多 {MAX_RANGE_DAYS} 天的区间。")
        local = load_local_reports(db, first, last, archive) if db is not None else None
        return build_range(root, first, last, local_reports=local)

    def window(start, end):
        today = datetime.now(timezone(timedelta(hours=8))).date()
        if start is None and end is None:
            return today - timedelta(days=6), today, today
        if start is None or end is None:
            raise HTTPException(422, "请同时提供起始日期和结束日期。")
        return start, end, today

    @router.get("/api/radar/report", summary="按采集日期汇总原帖与评论，显式指定批次可读原始回执")
    def read_report(mode: Literal["all", "daily", "special"] | None = None, date: Date | None = None,
                    view: Literal["range"] | None = None, start: Date | None = None, end: Date | None = None):
        if view or start or end:
            if date is not None:
                raise HTTPException(422, "单日 date 和区间不能同时指定。")
            first, last, _ = window(start, end)
            try:
                return range_report(first, last)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        if mode in MODES:
            available = reports()
            matches = [key for key in available if key[1] == mode and (date is None or key[0] == date.isoformat())]
            if not matches:
                raise HTTPException(404, "尚无该批采集回执")
            return json.loads(available[max(matches)].read_text(encoding="utf-8"))
        if date is None:
            days = archived_days()
            date = Date.fromisoformat(days[0]) if days else None
        report = day_report(date) if date else None
        if report is None:
            raise HTTPException(404, "尚无当天采集记录")
        return report

    @router.get("/radar", response_class=HTMLResponse, summary="查看单日与区间热点流量地图")
    def radar(mode: Literal["all", "daily", "special"] | None = None, date: Date | None = None,
              view: Literal["range"] | None = None, start: Date | None = None, end: Date | None = None,
              range_start: Date | None = None, range_end: Date | None = None):
        home = '<a href="./">← 热点采集器</a><a href="./problems">查看高频需求排行</a>'
        latest = '<a href="./radar">最近采集日</a>'
        if view or start or end:
            if date is not None:
                raise HTTPException(422, "单日 date 和区间不能同时指定。")
            first, last, today = window(start, end)
            nav = f'<nav aria-label="日期导航">{home}{latest}</nav>' + range_controls(first, last, today)
            try:
                data = range_report(first, last)
            except ValueError as error:
                return HTMLResponse(document("日期区间", nav + f'<p class="range-error" role="alert">{esc(error)}</p>'), status_code=422)
            return HTMLResponse(build_range_report(data, nav))
        days = archived_days()
        selected = date.isoformat() if date else (days[0] if days else None)
        query = {"view":"range"}
        return_window = {}
        back_label = "按日期区间查看"
        if range_start and range_end:
            query.update(start=range_start, end=range_end)
            return_window.update(range_start=range_start, range_end=range_end)
            back_label = "返回所选区间"
        options = []
        for day in days:
            value = "./radar?" + urlencode({"date":day, **return_window})
            options.append(f'<option value="{esc(value)}" {"selected" if day == selected else ""}>{esc(day)}</option>')
        if options and selected not in days:
            options.insert(0, '<option value="" selected disabled>选择日期</option>')
        picker = f'<label>采集日期 <select class="archive" id="archive">{"".join(options)}</select></label>' if options else ""
        range_link = f'<a href="./radar?{esc(urlencode(query))}">{back_label}</a>'
        nav = f'<nav aria-label="日期导航">{home}{range_link}{latest}{picker}</nav>'
        report = day_report(Date.fromisoformat(selected)) if selected in days else None
        if report is None:
            return HTMLResponse(document("热点流量地图", nav + '<h1>热点流量地图</h1><p>尚无当天采集记录。</p>'),
                                status_code=404 if date else 200)
        if report["status"] == "invalid":
            return HTMLResponse(document("热点流量地图", nav + '<h1>热点流量地图</h1><p>当天采集记录无法读取。</p>'), status_code=503)
        return HTMLResponse(build_report(report, nav))

    return router

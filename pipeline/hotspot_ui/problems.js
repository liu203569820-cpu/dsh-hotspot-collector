"use strict";

const get = id => document.getElementById(id);
const dialog = get("detail-dialog");
const detailBody = get("detail-body");
const svgNamespace = "http://www.w3.org/2000/svg";
const number = new Intl.NumberFormat("zh-CN");
const sampleTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
});
const states = {
  unverified: "未核验", inquiry: "待查", guide_only: "说明已足够",
  official_only: "仅官方能处理", execution_friction: "执行遇阻", candidate: "工具候选",
};
const entry = new URLSearchParams(location.search);
const boardPreview = entry.get("embed") === "board" && window.parent !== window;
document.documentElement.classList.toggle("board-preview", boardPreview);
let windowKey = ["7d", "30d", "all"].includes(entry.get("window")) ? entry.get("window") : "all";
let chartView = "all";
let overview;
let focusedBy;
let currentProblem = null;
let requestVersion = 0;
let detailVersion = 0;
let overviewLoading = false;
const pendingOperations = new Map();

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = String(text);
  return node;
}

function svg(tag, attributes, text) {
  const node = document.createElementNS(svgNamespace, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text != null) node.textContent = String(text);
  return node;
}

async function api(path, body) {
  const options = {cache: "no-store"};
  if (body) {
    options.method = "POST";
    options.headers = {"Content-Type": "application/json"};
    if (!location.pathname.split("/").includes("hotspot-collector") &&
        /^problems\/sources\/(?:xiaohongshu|twitter|reddit)\/(?:search|read)$/.test(path)) {
      if (!window.confirm("使用 TikHub 采集可能产生费用，实际费用以服务商账单为准。确认本次采集？"))
        throw Error("已取消，未提交本次请求。");
      options.headers["x-hotspot-cost"] = "confirmed";
    }
    options.body = JSON.stringify(body);
    if (new TextEncoder().encode(options.body).length > 4096) throw Error("提交超过 4 KB，请缩短说明或减少所选评论。");
  }
  const response = await fetch("./api/" + path, options);
  const result = await response.json().catch(() => null);
  if (response.ok && result) return result;
  const detail = result?.error ?? result?.detail;
  const message = detail?.message ?? (typeof detail === "string" && /[\u3400-\u9fff]/u.test(detail) ? detail : "");
  const error = Error(message || (response.status === 409 ? "记录有更新，请刷新后重试。" : "本机服务返回 HTTP " + response.status + "。"));
  error.code = detail?.code;
  throw error;
}

function message(id, text, error = false) {
  const box = get(id);
  box.textContent = text;
  box.hidden = !text;
  box.classList.toggle("error", error);
}

function localTime(stamp) {
  if (!stamp) return "未知";
  const date = new Date(stamp);
  return Number.isNaN(date.valueOf()) ? "未知" : sampleTime.format(date);
}

function isClosed(issue) {
  return ["guide_only", "official_only"].includes(issue.status);
}

function setIssueState(node, issue) {
  node.dataset.status = issue.status;
  node.classList.toggle("closed-grey", get("grey-closed").checked && isClosed(issue));
}

function statusLabel(issue) {
  const badge = element("span", "badge", states[issue.status] || "待核验");
  badge.dataset.status = issue.status;
  return badge;
}

function authorLabel(issue) {
  if (issue.known_author_count == null) return "待核";
  return issue.unknown_author_work_count > 0
    ? "至少 " + issue.known_author_count + " 位，另有 " + issue.unknown_author_work_count + " 篇待核"
    : issue.known_author_count + " 位";
}

function titleButton(issue, className = "issue-title") {
  const button = element("button", className, issue.title);
  button.type = "button";
  button.addEventListener("click", () => showIssue(issue.id, button));
  return button;
}

function hash(value) {
  let state = 2166136261;
  for (const char of String(value ?? "")) state = Math.imul(state ^ char.codePointAt(0), 16777619);
  return state >>> 0;
}

function initialAngle(issue) {
  const categoryAngle = hash(issue.category) % 12;
  const spread = (hash(issue.id) % 91) - 45;
  return (categoryAngle * 30 + spread) * Math.PI / 180;
}

function bubbleRadius(issue, scale) {
  return scale * Math.pow(issue.mention_count, 0.25);
}

const shareFormat = new Intl.NumberFormat("zh-CN", {style: "percent", maximumFractionDigits: 2});
let boardTiles = [];

// Split the longest side in proportion to the mentions on either side of the cut.
// Cell coordinates share exactly the same edges even when the board changes shape.
function layoutDemandBoard() {
  const board = get("demand-board");
  const width = board.clientWidth;
  const height = board.clientHeight;
  if (!width || !height || !boardTiles.length) return;
  function partition(start, end, x, y, w, h) {
    if (end === start + 1) {
      const cell = boardTiles[start].button;
      cell.style.left = (x / width * 100) + "%";
      cell.style.top = (y / height * 100) + "%";
      cell.style.width = (w / width * 100) + "%";
      cell.style.height = (h / height * 100) + "%";
      cell.dataset.size = w < 65 || h < 38 ? "tiny" : w < 105 || h < 57 ? "small"
        : w < 155 || h < 85 ? "medium" : "large";
      return;
    }
    const base = start ? boardTiles[start - 1].cumulative : 0;
    const total = boardTiles[end - 1].cumulative - base;
    let split = start + 1;
    while (split + 1 < end && Math.abs(boardTiles[split].cumulative - base - total / 2) <
           Math.abs(boardTiles[split - 1].cumulative - base - total / 2)) split++;
    const fraction = (boardTiles[split - 1].cumulative - base) / total;
    if (w >= h) {
      const cut = w * fraction;
      partition(start, split, x, y, cut, h);
      partition(split, end, x + cut, y, w - cut, h);
    } else {
      const cut = h * fraction;
      partition(start, split, x, y, w, cut);
      partition(split, end, x, y + cut, w, h - cut);
    }
  }
  partition(0, boardTiles.length, 0, 0, width, height);
}

function drawDemandBoard(issues) {
  const board = get("demand-board");
  const summary = get("demand-board-summary");
  const total = issues.reduce((sum, issue) => sum + issue.mention_count, 0);
  board.hidden = !total;
  summary.hidden = !total;
  summary.textContent = number.format(issues.length) + " 项需求 · 共 " + number.format(total) + " 次提及";
  // The overview is ranked by descending per-issue distinct comment count.
  const highest = issues[0]?.mention_count || 0;
  let cumulative = 0;
  boardTiles = issues.map(issue => {
    const weight = issue.mention_count;
    cumulative += weight;
    const share = shareFormat.format(weight / total);
    const button = boardPreview ? element("a", "treemap-cell") : titleButton(issue, "treemap-cell");
    if (boardPreview) {
      button.href = "./problems?" + new URLSearchParams({window: windowKey, issue: issue.id});
      button.target = "_parent";
    }
    button.dataset.problemId = issue.id;
    button.dataset.weight = weight;
    button.dataset.level = weight <= 1 && issues.length > 1 ? "base" : weight === highest ? "lead"
      : weight >= highest * 0.65 ? "high" : "mid";
    setIssueState(button, issue);
    button.title = issue.title + " · " + number.format(weight) + " 次提及 · " + share;
    button.setAttribute("aria-label", button.title + "，查看原话和原帖");
    button.replaceChildren(element("strong", "treemap-label", issue.title),
      element("span", "treemap-value", number.format(weight) + " 次 · " + share));
    return {button, cumulative};
  });
  board.replaceChildren(...boardTiles.map(tile => tile.button));
  layoutDemandBoard();
}

new ResizeObserver(layoutDemandBoard).observe(get("demand-board"));

function drawRanking(issues) {
  const list = get("rank-list");
  const heading = get("summary-lead");
  const caption = get("summary-caption");
  const scope = get("summary-scope");
  const empty = get("rank-empty");
  const more = get("rank-more");
  const comments = overview.coverage?.distinct_comments || 0;
  const matched = overview.summary?.mentioned_comments;
  const fmt = value => number.format(value);
  const ranked = issues; // The API sorts by distinct comment count, including tied results.
  list.replaceChildren();
  scope.replaceChildren();
  scope.append(element("span", "", "已采评论及回复 " + fmt(comments) + " 条"));
  if (Number.isInteger(matched)) scope.append(element("span", "", fmt(matched) + " 条提及 " + fmt(ranked.length) + " 项需求"));
  if (Number.isInteger(overview.unassigned_count)) scope.append(element("span", "", "待判读 " + fmt(overview.unassigned_count) + " 条"));
  const platforms = Object.entries(overview.coverage?.by_platform || {}).sort((a,b) => b[1].distinct_comments - a[1].distinct_comments);
  get("coverage-sources").hidden = !platforms.length;
  const breakdown = get("coverage-platforms");
  breakdown.replaceChildren();
  for (const [key, counts] of platforms) {
    breakdown.append(element("li", "", (sourceLabels[key] || key) + " · 已采 " + fmt(counts.distinct_comments) +
      " 条，其中 " + fmt(counts.mentioned_comments) + " 条已计入需求"));
  }
  empty.hidden = ranked.length > 0;
  const limit = 5;
  more.hidden = ranked.length <= limit;
  more.textContent = "查看全部 " + fmt(ranked.length) + " 项需求 ↓";
  if (!ranked.length) {
    heading.textContent = comments ? "尚未识别出具体需求" : "此时段暂无评论样本";
    caption.textContent = comments ? "现有样本尚未归入具体需求，暂无可比较的提及数。" : "采到可归组的评论后，这里会自动显示需求和提及数。";
    empty.textContent = "暂无可排列的需求。";
    return;
  }
  const first = ranked[0];
  const leaders = ranked.filter(issue => issue.mention_count === first.mention_count);
  if (leaders.length === 1) {
    heading.textContent = first.title;
    caption.textContent = "当前提及最多，共 " + fmt(first.mention_count) + " 条评论，来自 " + fmt(first.work_count) + " 篇原帖。" +
      (first.mention_count === 1 ? "目前只有这一次提及。" : "");
  } else if (first.mention_count === 1) {
    heading.textContent = "各项需求均只有 1 条提及";
    caption.textContent = "已发现 " + fmt(leaders.length) + " 项需求，目前没有一项在多条评论中重复出现。";
  } else {
    heading.textContent = leaders.length <= 2 ? leaders.map(issue => issue.title).join("、") : fmt(leaders.length) + " 项需求并列第一";
    caption.textContent = (leaders.length > 2 ? "包括“" + first.title + "”等，" : "两项并列第一，") +
      "各有 " + fmt(first.mention_count) + " 条评论提及。";
  }
  let rank = 0;
  for (const [index, issue] of ranked.slice(0, limit).entries()) {
    if (index === 0 || issue.mention_count !== ranked[index - 1].mention_count) rank = index + 1;
    const tied = issue.mention_count === ranked[index - 1]?.mention_count || issue.mention_count === ranked[index + 1]?.mention_count;
    const row = element("li");
    const button = element("button", "rank-row");
    button.type = "button";
    button.dataset.problemId = issue.id;
    setIssueState(button, issue);
    const position = element("span", "rank-position", String(rank).padStart(2, "0"));
    if (rank === 1) position.classList.add("leading");
    const data = element("span", "rank-data");
    const line = element("span", "rank-line");
    line.append(element("strong", "rank-name", issue.title));
    const count = element("span", "rank-count", fmt(issue.mention_count));
    line.append(count);
    const track = element("span", "rank-track");
    track.setAttribute("aria-hidden", "true");
    const bar = element("span", "rank-fill");
    bar.style.width = (issue.mention_count / first.mention_count * 100) + "%";
    track.append(bar);
    data.append(line, track);
    button.append(position, data);
    button.setAttribute("aria-label", (tied ? "并列" : "") + "第 " + rank + "，" + issue.title + "，" + issue.mention_count + " 条评论，查看原话");
    button.addEventListener("click", () => showIssue(issue.id, button));
    row.append(button);
    list.append(row);
  }
}

function plotChart(issues) {
  const canvas = get("author-chart");
  canvas.replaceChildren();
  const compare = chartView === "authors";
  get("chart-title").textContent = compare ? "跨作者复现" : "需求占比画板";
  get("chart-circle").hidden = !compare || !issues.length;
  get("bubble-empty").hidden = issues.length > 0;
  get("chart-note").hidden = true;
  get("chart-description").textContent = compare
    ? "越靠中心，涉及的已知原帖作者越多。气泡大小表示提及数，作者待核的需求另列。"
    : "每块代表一项需求。提及越多，占地越大。点开可看评论原话和原帖。";
  if (!compare) {
    get("unknown-lane").hidden = true;
    get("unknown-bubbles").replaceChildren();
    drawDemandBoard(issues);
    return;
  }
  get("demand-board").hidden = true;
  get("demand-board-summary").hidden = true;
  const center = {x: 320, y: 192};
  const outer = 154;
  for (const count of [1, 2, 5, 10]) {
    canvas.append(svg("circle", {cx: center.x, cy: center.y, r: outer / Math.sqrt(count), class: "radial-grid"}));
  }
  canvas.append(svg("line", {x1: center.x - outer - 4, x2: center.x + outer + 4, y1: center.y, y2: center.y, class: "radial-axis"}));
  canvas.append(svg("line", {x1: center.x, x2: center.x, y1: center.y - outer - 4, y2: center.y + outer + 4, class: "radial-axis"}));
  const known = issues.filter(issue => issue.known_author_count > 0);
  const unknown = issues.filter(issue => !issue.known_author_count);
  const scale = 16;
  const placed = [];
  let collapsed = 0;
  get("chart-circle").dataset.empty = String(known.length === 0);
  get("no-known").hidden = known.length > 0;
  if (known.length > 0) canvas.append(svg("text", {x: 15, y: 29, class: "radial-text"}, "原帖作者复现"));
  for (const issue of known) {
    const distance = outer / Math.sqrt(issue.known_author_count);
    const radius = bubbleRadius(issue, scale);
    const angle = initialAngle(issue);
    let position;
    for (let step = 0; step < 24; step++) {
      const direction = step % 2 ? 1 : -1;
      const adjusted = angle + Math.ceil(step / 2) * direction * Math.PI / 12;
      const x = center.x + distance * Math.cos(adjusted);
      const y = center.y + distance * Math.sin(adjusted);
      if (placed.every(other => Math.hypot(other.x - x, other.y - y) >= radius + other.radius + 7)) {
        position = {x, y, radius};
        break;
      }
    }
    if (!position) {
      collapsed += 1;
      continue;
    }
    placed.push(position);
    const label = issue.title + "，" + issue.mention_count + " 条评论，原帖作者" + authorLabel(issue);
    const bubble = svg("g", {
      class: "bubble", tabindex: 0, role: "button", "aria-label": label,
      transform: "translate(" + position.x + " " + position.y + ")", "data-problem-id": issue.id,
    });
    setIssueState(bubble, issue);
    bubble.append(svg("title", {}, label), svg("circle", {r: radius, class: "bubble-circle"}),
      svg("text", {"text-anchor": "middle", "dominant-baseline": "central"}, issue.mention_count));
    const abbreviated = Array.from(issue.title).slice(0, 10).join("");
    bubble.append(svg("text", {x: 0, y: radius + 14, "text-anchor": "middle", class: "bubble-label"},
      abbreviated + (abbreviated === issue.title ? "" : "…")));
    bubble.addEventListener("click", () => showIssue(issue.id, bubble));
    bubble.addEventListener("keydown", event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      showIssue(issue.id, bubble);
    });
    canvas.append(bubble);
  }
  const lane = get("unknown-bubbles");
  lane.replaceChildren();
  get("unknown-lane").hidden = !unknown.length;
  get("bubble-group-label").textContent = "原帖作者待核 · " + number.format(unknown.length) + " 项";
  for (const issue of unknown) {
    const button = titleButton(issue, "unknown-bubble");
    button.dataset.problemId = issue.id;
    button.setAttribute("aria-label", issue.title + "，" + issue.mention_count + " 条评论，原帖作者" + authorLabel(issue));
    setIssueState(button, issue);
    const bubble = element("span", "unknown-symbol", issue.mention_count);
    bubble.style.setProperty("--bubble-size", 2 * bubbleRadius(issue, scale) + "px");
    const slot = element("span", "symbol-slot");
    slot.append(bubble);
    const label = element("small", "", issue.work_count + " 篇原帖 · " + (states[issue.status] || "待核验"));
    button.replaceChildren(slot, element("strong", "", issue.title), label);
    lane.append(button);
  }
  const note = get("chart-note");
  note.hidden = collapsed === 0;
  note.textContent = "图上空间有限，另有 " + collapsed + " 个同环问题可在下方问题排序中打开。";
}

function draw() {
  const issues = overview.issues || [];
  const mentions = issues.filter(issue => issue.mention_count > 0);
  const issueIndex = new Map(issues.map(issue => [issue.id, issue]));
  get("preview").hidden = overview.preview !== true || overview.live_map === true;
  for (const [label, key] of [["attempted", "attempted_works"], ["successful", "successful_works"], ["text", "text_works"]]) {
    get(label + "-works").textContent = number.format(overview.coverage?.[key] || 0);
  }
  get("unassigned-count").textContent = number.format(overview.unassigned_count || 0);
  get("no-known").textContent = issues.length ? "暂无已核实的原帖作者" : "此时间段暂无问题气泡";
  drawRanking(mentions);
  plotChart(mentions);
  const table = get("problem-table");
  table.replaceChildren();
  for (const issue of issues) {
    const row = element("tr", "issue-row");
    row.dataset.problemId = issue.id;
    setIssueState(row, issue);
    const name = element("td");
    name.append(titleButton(issue));
    const badge = element("td");
    badge.append(statusLabel(issue));
    row.append(name, element("td", "", issue.mention_count), element("td", "", issue.work_count),
      element("td", "", authorLabel(issue)), badge);
    table.append(row);
  }
  const empty = get("table-empty");
  empty.hidden = issues.length > 0;
  empty.textContent = overview.unassigned_count > 0
    ? "已有评论等候归组。可从“整理待归组评论”开始。"
    : overview.coverage?.sample_days > 0 ? "此时间段暂无归入问题的评论。" : "此时间段没有本机采样记录。";
  const queue = get("queue");
  queue.replaceChildren();
  for (const item of overview.queue || []) {
    const issue = issueIndex.get(item.id) || item;
    const row = element("li");
    const title = element("h3");
    title.append(titleButton(issue));
    row.append(title, element("p", "", item.reason || "下一步待确认"));
    queue.append(row);
  }
  get("queue-empty").hidden = queue.childElementCount > 0;
}

async function loadOverview(quiet = false) {
  const revision = ++requestVersion;
  overviewLoading = true;
  if (!quiet) {
    get("demand-overview").setAttribute("aria-busy", "true");
    message("map-message", "正在更新需求统计…");
  }
  try {
    const result = await api("problems?window=" + windowKey);
    if (revision !== requestVersion) return;
    const same = quiet && overview && overview.window === result.window &&
      overview.snapshot_revision === result.snapshot_revision && overview.start_at === result.start_at &&
      JSON.stringify([overview.summary, overview.issues, overview.coverage, overview.unassigned_count]) ===
      JSON.stringify([result.summary, result.issues, result.coverage, result.unassigned_count]);
    overview = result;
    if (!same) {
      if (boardPreview) plotChart(result.issues.filter(issue => issue.mention_count > 0));
      else draw();
    }
    if (boardPreview && location.origin !== "null") window.parent.postMessage({
      type: "dsh-demand-board-overview", summary: result.summary, coverage: result.coverage,
      issues: result.issues.slice(0, 3), issueCount: result.issues.length, unassignedCount: result.unassigned_count,
    }, location.origin);
    for (const node of document.querySelectorAll(".chart-card, .queue-card, .table-card, .coverage")) node.hidden = false;
    get("sample-stamp").textContent = "北京时间 " + localTime(result.as_of) + " 汇总";
    message("map-message", "");
  } catch (error) {
    if (revision !== requestVersion) return;
    if (!overview || overview.window !== windowKey) {
      overview = null;
      for (const node of document.querySelectorAll(".chart-card, .queue-card, .table-card, .coverage")) node.hidden = true;
      get("summary-lead").textContent = "需求统计暂未载入";
      get("summary-caption").textContent = "";
      get("summary-scope").replaceChildren();
      get("rank-list").replaceChildren();
      get("rank-more").hidden = get("rank-empty").hidden = true;
      get("sample-stamp").textContent = "";
    }
    message("map-message", error.message, true);
    if (boardPreview && location.origin !== "null") window.parent.postMessage({type: "dsh-demand-board-error"}, location.origin);
  } finally {
    if (revision === requestVersion) {
      overviewLoading = false;
      get("demand-overview").setAttribute("aria-busy", "false");
    }
  }
}

const sourceLabels = {
  douyin:"抖音", qqchannel:"腾讯频道", weibo:"微博", zhihu:"知乎", dcloud:"DCloud · GitHub", v2ex:"V2EX",
  miniprogram_github:"小程序 GitHub", superuser:"Super User",
  bilibili:"B站", xiaohongshu:"小红书", twitter:"X / Twitter", reddit:"Reddit",
};
const originalPatterns = {
  douyin: /^https:\/\/www\.douyin\.com\/(?:video|note)\/[0-9]+\/?$/,
  qqchannel: /^https:\/\/pd\.qq\.com\/s\/[\w-]+\/?$/,
  weibo: /^https:\/\/m\.weibo\.cn\/detail\/[0-9]+\/?$/,
  zhihu: /^https:\/\/(?:www\.zhihu\.com\/(?:question\/[0-9]+(?:\/answer\/[0-9]+)?|answer\/[0-9]+)|zhuanlan\.zhihu\.com\/p\/[0-9]+)\/?$/,
  dcloud: /^https:\/\/github\.com\/dcloudio\/uni-app\/issues\/[0-9]+\/?$/,
  miniprogram_github: /^https:\/\/github\.com\/(?:NervJS\/taro|Tencent\/tdesign-miniprogram|wechat-miniprogram\/miniprogram-simulate)\/issues\/[0-9]+\/?$/i,
  superuser: /^https:\/\/superuser\.com\/questions\/[0-9]+(?:\/[a-zA-Z0-9_%~-]+)?\/?$/,
  v2ex: /^https:\/\/www\.v2ex\.com\/t\/[0-9]+\/?$/,
  bilibili: /^https:\/\/www\.bilibili\.com\/video\/BV[A-Za-z0-9]{10}\/?$/,
  xiaohongshu: /^https:\/\/www\.xiaohongshu\.com\/explore\/[A-Za-z0-9_-]{8,64}\/?$/,
  twitter: /^https:\/\/x\.com\/i\/status\/[1-9][0-9]{0,24}\/?$/,
  reddit: /^https:\/\/www\.reddit\.com\/comments\/[a-z0-9]{4,16}\/?$/,
};
function originalLink(raw, platform = "douyin") {
  try {
    if (!originalPatterns[platform]?.test(raw)) return null;
    const link = element("a", "", "打开" + sourceLabels[platform] + "原帖 ↗");
    link.href = raw;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch {
    return null;
  }
}

function evidenceCard(item) {
  const card = element("article", "evidence-card");
  const header = element("div", "evidence-head");
  const link = originalLink(item.work_url, item.platform);
  if (link) header.append(link);
  header.append(element("span", "micro", item.parent_id ? "楼中楼回复" : "一级评论"));
  card.append(header);
  if (item.work_title && item.work_title !== "指定原作品") card.append(element("p", "micro", item.work_title));
  const parent = item.parent?.text ?? item.parent_text;
  if (parent) card.append(element("blockquote", "quote context", "父评 · " + parent));
  card.append(element("blockquote", "quote", item.text || "未保存可读短摘。"));
  for (const reply of item.replies || []) {
    card.append(element("blockquote", "quote context", "后续回复 · " + reply.text));
  }
  const meta = [];
  if (item.first_seen) meta.push("首次观察 " + localTime(item.first_seen));
  if (item.comment_id) meta.push("评论 " + item.comment_id);
  if (item.parent_id) meta.push("父评 " + item.parent_id);
  if (item.run_id) meta.push("采样批次 " + item.run_id);
  const classifiedBy = item.assignment_method === "rule" ? "规则" : item.assigned_by === "human" ? "人工" : "AI";
  if (item.assigned_by) meta.push(classifiedBy + "归组");
  if (item.role === "context") meta.push("仅作上下文");
  if (meta.length) card.append(element("p", "evidence-meta", meta.join(" · ")));
  if (item.platform === "superuser" && item.attribution) {
    const credit = element("p", "evidence-meta", "原评论署名：" + item.attribution + " · ");
    if (/^https:\/\/creativecommons\.org\/licenses\/by-sa\/(?:2\.5|3\.0|4\.0)\/$/.test(item.license_url)) {
      const license = element("a", "", item.license || "查看许可");
      Object.assign(license, {href:item.license_url, target:"_blank", rel:"noopener noreferrer"});
      credit.append(license);
    } else {
      credit.append(document.createTextNode(item.license || "许可见原帖"));
    }
    if (/^https:\/\/superuser\.com\/questions\/[0-9]+#comment[0-9]+_[0-9]+$/.test(item.comment_url)) {
      const original = element("a", "", "查看原评论 ↗");
      Object.assign(original, {href:item.comment_url, target:"_blank", rel:"noopener noreferrer"});
      credit.append(document.createTextNode(" · "), original);
    }
    card.append(credit);
  }
  if (item.quote && item.quote !== item.text) card.append(element("p", "micro", "归组依据 · " + item.quote));
  if (item.fields && Object.values(item.fields).some(Boolean)) {
    const findings = element("dl", "evidence-findings");
    const labels = {goal: "用户想做", blocker: "卡点", attempt: "尝试", outcome: "结果", workaround: "替代办法及代价"};
    for (const [key, label] of Object.entries(labels)) {
      findings.append(element("dt", "", label), element("dd", "", item.fields[key] || "未知"));
    }
    card.append(element("p", "micro", classifiedBy + "归纳"), findings);
  }
  return card;
}

function field(form, label, type, options = {}) {
  const wrapper = element("label", options.className);
  const input = element(["select", "textarea"].includes(type) ? type : "input");
  if (input.tagName === "INPUT") input.type = type;
  if (options.value != null) input.value = options.value;
  if (options.required) input.required = true;
  if (options.max) input.maxLength = options.max;
  if (type === "number") {
    input.min = "1";
    input.step = "1";
  }
  wrapper.append(element("span", "", label), input);
  form.append(wrapper);
  return input;
}

function addChoice(select, value, label) {
  const option = element("option", "", label);
  option.value = value;
  select.append(option);
}

function editPanel(label) {
  const panel = element("details", "edit-panel");
  panel.append(element("summary", "", label));
  const form = element("form", "edit-form");
  panel.append(form);
  return {panel, form};
}

function onEdit(form, buttonText, handler) {
  const save = element("button", "button", buttonText);
  save.type = "submit";
  form.append(save);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    save.disabled = true;
    message("detail-message", "正在保存…");
    try {
      await handler();
    } catch (error) {
      message("detail-message", error.message, true);
    } finally {
      save.disabled = false;
    }
  });
}

async function postOperation(path, command) {
  const key = path + JSON.stringify(command);
  const id = pendingOperations.get(key) || Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
  pendingOperations.set(key, id);
  while (pendingOperations.size > 40) pendingOperations.delete(pendingOperations.keys().next().value);
  const result = await api(path, {...command, request_id: id});
  pendingOperations.delete(key);
  return result;
}

const edit = command => postOperation("problems/review/edit", command);
const checkedIssue = async id => api("problems/" + encodeURIComponent(id) + "?window=all");

function addIssueActions(out, issue) {
  const fields = editPanel("编辑问题、状态与待查顺序");
  const title = field(fields.form, "问题名称", "text", {value: issue.title, required: true, max: 80});
  const exclusion = field(fields.form, "归组边界", "textarea", {value: issue.exclusion, max: 160});
  const status = field(fields.form, "核验状态", "select");
  for (const [key, label] of Object.entries(states)) addChoice(status, key, label);
  status.value = states[issue.status] ? issue.status : "unverified";
  const note = field(fields.form, "核验依据", "textarea", {value: issue.status_note, max: 240});
  const position = field(fields.form, "待查顺序（留空移出）", "number", {value: issue.queue_position});
  position.max = "9999";
  const reason = field(fields.form, "下一步或待查理由", "textarea", {value: issue.queue_reason, max: 240});
  onEdit(fields.form, "保存问题", async () => {
    await edit({action: "update", problem_id: issue.id, expected_version: issue.version, title: title.value.trim(),
      exclusion: exclusion.value.trim(), status: status.value, status_note: note.value.trim(),
      queue_position: position.value ? Number(position.value) : null, queue_reason: reason.value.trim()});
    await reloadIssue(issue.id);
  });
  out.append(fields.panel);
  const merge = editPanel("合并到另一问题");
  const target = field(merge.form, "合并目标", "select", {required: true});
  const confirm = field(merge.form, "若有归属冲突，保留人工排除", "checkbox", {className: "edit-check"});
  for (const other of overview?.issues || []) if (other.id !== issue.id) addChoice(target, other.id, other.title);
  if (!target.options.length) merge.form.replaceChildren(element("p", "micro", "当前窗口没有可合并的问题。"));
  else onEdit(merge.form, "确认合并", async () => {
    const destination = await checkedIssue(target.value);
    const result = await edit({action: "merge", problem_id: issue.id, expected_version: issue.version,
      target_id: destination.id, target_version: destination.version, confirm_conflicts: confirm.checked});
    await reloadIssue(result.problem_id || destination.id);
  });
  out.append(merge.panel);
}

function addEvidenceActions(card, issue, item) {
  const editItem = editPanel("纠正这条评论的归属");
  const change = field(editItem.form, "操作", "select");
  for (const [key, name] of [["mention", "计为该问题的提及"], ["context", "归为上下文"], ["excluded", "移出该问题"]]) {
    addChoice(change, key, name);
  }
  if (item.role === "mention") addChoice(change, "split", "拆到新的问题");
  change.value = item.role === "context" ? "context" : "mention";
  const newTitle = field(editItem.form, "新问题名称", "text", {max: 80});
  newTitle.parentElement.hidden = true;
  change.addEventListener("change", () => {
    newTitle.parentElement.hidden = change.value !== "split";
    newTitle.required = change.value === "split";
  });
  onEdit(editItem.form, "保存归属", async () => {
    const base = {problem_id: issue.id, expected_version: issue.version};
    if (change.value === "split") {
      const result = await edit({...base, action: "split", new_problem: {title: newTitle.value.trim()}, evidence_ids: [item.evidence_id]});
      await reloadIssue(result.problem_id || issue.id);
    } else {
      await edit({...base, action: "assign", evidence_id: item.evidence_id, role: change.value});
      await reloadIssue(issue.id);
    }
  });
  card.append(editItem.panel);
}

function renderDetail(issue, append = false) {
  if (!append) {
    detailBody.replaceChildren();
    get("detail-title").textContent = issue.title;
    const facts = element("div", "facts");
    facts.append(element("p", "", issue.mention_count + " 条提及 · " + issue.work_count + " 篇原帖 · 作者" + authorLabel(issue)), statusLabel(issue));
    if (issue.description) facts.append(element("p", "micro", issue.description));
    if (issue.status_note) facts.append(element("p", "micro", "核验依据 · " + issue.status_note));
    detailBody.append(facts);
    addIssueActions(detailBody, issue);
    if (!(issue.evidence || []).length) detailBody.append(element("p", "panel-empty", "该时间段暂无这组的可读评论。"));
  }
  detailBody.querySelector("[data-load-more]")?.remove();
  for (const item of issue.evidence || []) {
    const card = evidenceCard(item);
    addEvidenceActions(card, issue, item);
    detailBody.append(card);
  }
  if (issue.next_cursor != null) {
    const more = element("button", "button secondary", "查看更多评论");
    more.dataset.loadMore = "";
    more.type = "button";
    more.addEventListener("click", () => showIssue(issue.id, undefined, issue.next_cursor));
    detailBody.append(more);
  }
}

function openDialog(mode, opener) {
  get("detail-mode").textContent = mode;
  if (opener) focusedBy = opener;
  if (!dialog.open) dialog.showModal();
}

async function showIssue(id, opener, cursor) {
  const revision = ++detailVersion;
  openDialog("问题证据", opener);
  currentProblem = id;
  if (cursor == null) {
    detailBody.replaceChildren();
    get("detail-title").textContent = "正在读取…";
  }
  message("detail-message", "");
  try {
    const query = new URLSearchParams({window: windowKey});
    if (cursor != null) query.set("cursor", cursor);
    const issue = await api("problems/" + encodeURIComponent(id) + "?" + query);
    if (revision !== detailVersion) return;
    renderDetail(issue, cursor != null);
    if (cursor == null) get("detail-title").focus();
  } catch (error) {
    if (revision === detailVersion) message("detail-message", error.message, true);
  }
}

async function reloadIssue(id) {
  await loadOverview();
  if (dialog.open) await showIssue(id);
}

async function showPending(opener, platform) {
  const revision = ++detailVersion;
  openDialog("人工归组", opener);
  currentProblem = null;
  get("detail-title").textContent = (sourceLabels[platform] || "") + "待归组评论";
  detailBody.replaceChildren(element("p", "panel-empty", "正在读取待归组评论…"));
  message("detail-message", "");
  try {
    const batch = await api("problems/review/batch?limit=5&for_model=false" + (platform ? "&platform=" + encodeURIComponent(platform) : ""));
    if (revision !== detailVersion) return;
    detailBody.replaceChildren();
    if (!batch.items?.length) detailBody.append(element("p", "panel-empty", "暂无可整理的评论。"));
    for (const item of batch.items || []) {
      const card = evidenceCard(item);
      const controls = editPanel("归组");
      const target = field(controls.form, "选择问题", "select", {required: true});
      addChoice(target, "new", "新建问题");
      for (const candidate of batch.candidates || []) addChoice(target, candidate.id, candidate.title);
      const title = field(controls.form, "新问题名称", "text", {required: true, max: 80});
      target.addEventListener("change", () => {
        title.parentElement.hidden = target.value !== "new";
        title.required = target.value === "new";
      });
      onEdit(controls.form, "保存归组", async () => {
        if (target.value === "new") {
          await edit({action: "create", title: title.value.trim(), evidence_id: item.evidence_id, version: item.version, role: "mention"});
        } else {
          const issue = await checkedIssue(target.value);
          await edit({action: "assign", problem_id: issue.id, expected_version: issue.version, evidence_id: item.evidence_id, role: "mention"});
        }
        await loadOverview();
        if (dialog.open) await showPending(undefined, platform);
      });
      card.append(controls.panel);
      const dismiss = element("button", "button secondary", "这条没有具体问题");
      dismiss.type = "button";
      dismiss.addEventListener("click", async () => {
        dismiss.disabled = true;
        try {
          await edit({action: "dismiss", evidence_id: item.evidence_id, version: item.version});
          await loadOverview();
          if (dialog.open) await showPending(undefined, platform);
        } catch (error) {
          message("detail-message", error.message, true);
          dismiss.disabled = false;
        }
      });
      card.append(dismiss);
      detailBody.append(card);
    }
    get("detail-title").focus();
  } catch (error) {
    if (revision === detailVersion) message("detail-message", error.message, true);
  }
}

get("close-detail").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => {
  detailVersion += 1;
  currentProblem = null;
  if (focusedBy?.isConnected) focusedBy.focus();
  else {
    const id = focusedBy?.closest("[data-problem-id]")?.dataset.problemId;
    const replacement = Array.from(document.querySelectorAll("g[data-problem-id], button[data-problem-id]"))
      .find(node => node.dataset.problemId === id);
    (replacement || get("review-samples")).focus();
  }
  focusedBy = null;
});
get("review-samples").addEventListener("click", event => showPending(event.currentTarget));
const sourceHelp = {
  qqchannel:"跨频道搜索公开帖子。选中原帖后采样一级评论和楼中楼。",
  weibo:"通过微博官方 CLI 搜索博文或留空查看热搜。使用已授权账号的免费体验额度。",
  zhihu:"通过知乎开放平台搜索，留空查看热榜。可打开原问答，第三方评论正文的权限待核。",
  dcloud:"列出 uni-app 仓库近期更新的公开问题，可用关键词筛选列表。选定 Issue 后读取前 20 条评论。",
  v2ex:"列出社区热榜，可用关键词筛选当前榜单。打开原帖查看回复。",
  bilibili:"直连 B站免费公开只读接口（零 API 费）：留空看综合热门榜，输入关键词搜视频，选中后采样热评与楼中楼。",
  xiaohongshu:"经 TikHub 小红书 App-V2 精简白名单搜笔记（留空看创作者热点灵感）并采样一二级评论，与抖音共用每日 ¥0.50 上限。",
  twitter:"经 TikHub Twitter-Web 精简白名单搜推文（留空看美国区热门趋势）并采样评论，与抖音共用每日 ¥0.50 上限。",
  reddit:"经 TikHub Reddit-App 精简白名单搜帖（留空看当日热门榜）并采样评论，与抖音共用每日 ¥0.50 上限。",
};
const sourcePlatform = get("source-platform"), sourceQuery = get("source-query");
const sourceList = get("source-results");
const douyinMode = get("douyin-mode");
let searchSerial = 0;
function selectSource() {
  searchSerial++;
  sourceList.replaceChildren();
  const isDouyin = sourcePlatform.value === "douyin";
  const byWork = isDouyin && douyinMode.value === "work";
  get("douyin-mode-label").hidden = !isDouyin;
  get("source-query-label").textContent = byWork ? "抖音作品链接或 ID" : "场景关键词";
  sourceQuery.maxLength = byWork ? 2048 : 80;
  sourceQuery.placeholder = byWork ? "粘贴完整视频、图文链接或作品 ID" : "例如：考试报名";
  const douyinHelp = {
    discover:"在 DSH 工作台按选题联网发现抖音原帖，再用抖音官方 CLI 抽样读取评论。",
    local:"按关键词检索本机保存的抖音作品和评论线索。",
    work:"在工作台选择采样深度，可读指定视频或图文的一级评论和楼中楼。",
  };
  get("source-help").textContent = isDouyin ? douyinHelp[douyinMode.value] : sourceHelp[sourcePlatform.value];
  const setup = get("source-setup");
  setup.hidden = !["weibo", "zhihu"].includes(sourcePlatform.value);
  setup.open = false;
  get("weibo-setup").hidden = sourcePlatform.value !== "weibo";
  get("zhihu-setup").hidden = sourcePlatform.value !== "zhihu";
  get("source-pending").hidden = ["v2ex","zhihu"].includes(sourcePlatform.value);
  sourceQuery.required = sourcePlatform.value === "qqchannel" || (isDouyin && douyinMode.value === "local");
  get("source-submit").textContent = isDouyin ? (douyinMode.value === "local" ? "查已有样本" : "前往抖音工作台") : "查找原帖";
  get("source-submit").disabled = false;
  message("source-status", "");
}
function sourceRow(platform, item) {
  const row = element("li"), link = originalLink(item.url, platform);
  row.append(element("strong", "", item.title));
  if (link) row.append(link);
  if (item.summary && item.summary !== item.title) row.append(element("p", "micro", item.summary));
  if (item.refine_query) {
    const refine = element("button", "button secondary", "搜索这个热词");
    refine.type = "button";
    refine.addEventListener("click", () => {
      sourceQuery.value = item.refine_query;
      get("source-search").requestSubmit();
    });
    row.append(refine);
  }
  if (["v2ex","zhihu"].includes(platform) || item.can_read === false || !item.id) return row;
  const button = element("button", "button secondary", "采样评论");
  button.type = "button";
  row.append(button);
  const status = element("p", "micro");
  status.setAttribute("role","status");
  row.append(status);
  button.addEventListener("click", async () => {
    button.disabled = true;
    status.textContent = "正在读取原帖与评论…";
    try {
      const data = await postOperation("problems/sources/" + platform + "/read", {post_id: item.id});
      if (!link && !row.querySelector("a")) {
        const resolved = originalLink(data.post?.url, platform);
        if (resolved) row.insertBefore(resolved, button);
      }
      const receipt = data.receipt;
      status.textContent = data.status === "unavailable" ? (data.note || "这次未取得可核对的评论，条数未知。") :
        (data.cached ? "上次采样" : "本次采样") + "读到 " + (receipt?.accepted ?? 0) + " 条文字评论" +
        (data.cached ? "，已复用本机结果。" : "，新增 " + (receipt?.new_comments ?? 0) + " 条。");
      if (receipt?.accepted) status.textContent += " 点“整理本来源评论”可查看原话并归组。";
      await loadOverview();
    } catch (error) { status.textContent = error.message; }
    finally { button.disabled = false; }
  });
  return row;
}
sourcePlatform.addEventListener("change", selectSource);
douyinMode.addEventListener("change", selectSource);
get("source-pending").addEventListener("click", event => showPending(event.currentTarget, sourcePlatform.value));
get("source-search").addEventListener("submit", async event => {
  event.preventDefault();
  const serial = ++searchSerial, platform = sourcePlatform.value, button = get("source-submit");
  if (platform === "douyin") {
    const target = new URL("./", location.href);
    if (["127.0.0.1","localhost"].includes(target.hostname) && target.pathname === "/" && ["18792","18795"].includes(target.port)) {
      target.port = "18791";
    }
    target.hash = new URLSearchParams({douyin:douyinMode.value, q:sourceQuery.value.trim()}).toString();
    location.assign(target.href);
    return;
  }
  button.disabled = true;
  sourceList.replaceChildren();
  message("source-status","正在查询" + sourceLabels[platform] + "…");
  try {
    const data = await postOperation("problems/sources/" + platform + "/search", {query:sourceQuery.value.trim()});
    if (serial !== searchSerial) return;
    for (const item of data.items) sourceList.append(sourceRow(platform,item));
    message("source-status",(data.cached ? "本机缓存 · " : "") + "找到 " + data.items.length + " 条线索。");
  } catch (error) {
    if (serial === searchSerial) {
      message("source-status",error.message,true);
      if (!get("source-setup").hidden) get("source-setup").open = true;
    }
  }
  finally { if (serial === searchSerial) button.disabled = false; }
});
selectSource();
if (location.hash === "#sources") get("sources").open = true;
get("grey-closed").addEventListener("change", () => {
  for (const node of document.querySelectorAll("[data-problem-id]")) {
    node.classList.toggle("closed-grey", get("grey-closed").checked && ["guide_only", "official_only"].includes(node.dataset.status));
  }
});
for (const button of document.querySelectorAll("[data-chart]")) {
  button.addEventListener("click", () => {
    chartView = button.dataset.chart;
    for (const view of document.querySelectorAll("[data-chart]")) {
      view.setAttribute("aria-pressed", String(view === button));
    }
    if (overview) plotChart(overview.issues.filter(issue => issue.mention_count > 0));
  });
}
for (const button of document.querySelectorAll("[data-window]")) {
  button.setAttribute("aria-pressed", String(button.dataset.window === windowKey));
  button.addEventListener("click", async () => {
    if (button.dataset.window === windowKey) return;
    windowKey = button.dataset.window;
    for (const peer of document.querySelectorAll("[data-window]")) peer.setAttribute("aria-pressed", String(peer === button));
    await loadOverview();
    if (dialog.open && currentProblem) await showIssue(currentProblem);
  });
}
get("sync-samples").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  message("map-message", "正在同步本机缓存…");
  try {
    const result = await postOperation("problems/sync", {});
    await loadOverview();
    if (result.failed > 0) message("map-message", "同步完成，有 " + result.failed + " 批待复核。", true);
  } catch (error) {
    message("map-message", error.message, true);
  } finally {
    button.disabled = false;
  }
});
async function openMap() {
  await loadOverview();
  const id = entry.get("issue");
  if (location.hash === "#sources") get("sources").scrollIntoView();
  else if (id && id.length <= 256) await showIssue(id,
    Array.from(document.querySelectorAll(".treemap-cell")).find(cell => cell.dataset.problemId === id));
}

function refreshVisible() {
  if (document.visibilityState !== "visible" || overviewLoading || dialog.open ||
      document.querySelector("dialog[open]") || document.activeElement?.matches("input, textarea, select")) return;
  loadOverview(true);
}
document.addEventListener("visibilitychange", refreshVisible);
window.setInterval(refreshVisible, 60_000);
openMap();

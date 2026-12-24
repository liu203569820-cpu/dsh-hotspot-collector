"use strict";

const byId = id => document.getElementById(id);
const inDsh = location.pathname.split("/").includes("hotspot-collector");
const topicIdPattern = /^topic_[0-9a-f]{32}$/;
const initialTopic = new URL(location.href).searchParams.get("topic");
let pinnedTopic = initialTopic && topicIdPattern.test(initialTopic) ? initialTopic : null;
const tabs = [...document.querySelectorAll("[data-tab]")];
const names = {
  running: "采集中", queued: "等待采集", candidate:"候选", ok: "已完成", partial: "部分取得", empty: "返回为空",
  failed: "采集失败", error: "请求失败", unavailable: "暂不可用", auth_required: "需要授权",
  rate_limited: "触发限流", access_denied: "无权读取", invalid_response: "返回异常",
  interrupted: "已中断", not_run: "未执行", unsupported_filter: "不支持此筛选", FETCH_OK_MATCHED: "有匹配",
  FETCH_OK_EMPTY: "返回为空", FETCH_FAILED: "采集失败", api_retired: "接口下线", budget_exceeded: "已达日预算上限"
};
const operations = {
  "search video": "搜索视频", "search image-text": "搜索图文", "comment list": "读取一级评论",
  "comment reply-list": "读取楼中楼", search: "检索"
};
const clock = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false
});
let selected = new URL(location.href).searchParams.get("run") || "";
let active = null, current = null, tab = "leads", pending = null, sending = false, searching = false, lastDiscovery = null;
let liveKeywordSearch = false;
let paidProvider = false;
let revision = 0, refreshing = false, listSignature = "", selectedSignature = "", tracking = "", lastPoll = 0;
let priorDays = "0";
let lookingOnline = false, topicRequest = null, topicReport = null, topicRevision = 0;
let topicPollTimer = null, topicSignature = "";

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}
function level(state) {
  if (["ok", "FETCH_OK_MATCHED"].includes(state)) return "good";
  if (["partial", "running", "queued", "rate_limited", "not_run", "unsupported_filter"].includes(state)) return "warn";
  if (["empty", "FETCH_OK_EMPTY"].includes(state)) return "";
  return "bad";
}
function badge(state) { return element("span", "badge " + level(state), names[state] || state || "未知"); }
function time(value) {
  if (!value || !Number.isFinite(Date.parse(value))) return "时间未知";
  return clock.format(new Date(value));
}
function directWork(text) {
  if (typeof text !== "string") return null;
  const s = text.trim();
  if (/^[1-9][0-9]{14,19}$/.test(s)) return {kind:"video",id:s,url:"https://www.douyin.com/video/" + s};
  if (!/^(?:https?:\/\/)?(?:www\.)?douyin\.com\//i.test(s)) return null;
  try {
    const u = new URL(/^https?:\/\//i.test(s) ? s : "https://" + s);
    const m = /^\/(video|note)\/([1-9][0-9]{14,19})\/?$/.exec(u.pathname);
    if (!m || u.username || u.password || u.port || !["www.douyin.com","douyin.com"].includes(u.hostname)) return null;
    return {kind:m[1], id:m[2], url:"https://www.douyin.com/" + m[1] + "/" + m[2]};
  } catch { return null; }
}
function labelFor(value) {
  const target = directWork(value);
  return target ? (target.kind === "note" ? "图文" : "视频") + " · " + target.id : value;
}
function reportedTitle(work) {
  return work?.title && work.title !== "指定原作品" ? work.title : "";
}
function title(run) { return (Array.isArray(run.keywords) && run.keywords.filter(Boolean).map(labelFor).join(" · ")) || labelFor(run.keyword) || run.run_id; }
function number(value) { return Number.isInteger(value) && value >= 0 ? String(value) : "未知"; }
function notice(text, warn = false) {
  const el = byId("notice");
  el.hidden = !text; el.textContent = text; el.className = warn ? "notice warn" : "notice";
}
function health(online) {
  byId("health").textContent = online ? "本地服务在线" : "连接中断";
  byId("health").className = "health " + (online ? "good" : "bad");
}
function syncButton() {
  const button = byId("collect");
  const direct = Boolean(directWork(byId("keyword").value));
  button.disabled = direct ? sending || Boolean(active) : searching;
  button.textContent = direct ? (sending ? "正在提交…" : active ? "采集中…" : "读最新评论") : (searching ? "正在查找…" : "查已有样本");
  button.className = direct || !inDsh ? "primary" : "secondary";
  const online = byId("find-topic");
  online.hidden = direct; online.disabled = direct || lookingOnline || topicBusy(topicReport) || (!inDsh && liveKeywordSearch && (sending || Boolean(active)));
  online.className = inDsh || liveKeywordSearch ? "primary" : "secondary";
  online.textContent = lookingOnline ? "正在发现…" : topicBusy(topicReport) ? "正在研究…" : inDsh ? "发现新作品" : liveKeywordSearch ? "联网直搜" : "在 DSH 内发现";
}
async function api(path, options = {}) {
  if (!inDsh && paidProvider && path === "runs" && options.method === "POST") {
    if (!window.confirm("使用 TikHub 采集可能产生费用，实际费用以服务商账单为准。确认本次采集？"))
      throw Error("已取消，未提交本次请求。");
    options.headers = {...options.headers, "x-hotspot-cost": "confirmed"};
  }
  const result = await fetch("./api/" + path, {cache: "no-store", signal:AbortSignal.timeout(18000), ...options});
  let data;
  try { data = await result.json(); } catch { throw new Error("服务没有返回可用数据"); }
  if (!result.ok) {
    const err = new Error(data?.error?.message || (typeof data?.error === "string" ? data.error : "") || ("请求失败，HTTP " + result.status));
    err.status = result.status; err.data = data; throw err;
  }
  if (data && typeof data === "object" && result.headers.get("x-dsh-tool") === "hotspot_evidence")
    data.hostEvidence = "DSH / hotspot_evidence";
  return data;
}
function workLink(value, label = "查看原作品 ↗") {
  try {
    const u = new URL(value);
    if (u.origin !== "https://www.douyin.com" || !/^\/(video|note)\/[0-9]+\/?$/.test(u.pathname)) return null;
    const a = element("a", "", label);
    a.href = u.origin + u.pathname; a.target = "_blank"; a.rel = "noopener noreferrer";
    return a;
  } catch { return null; }
}
function topicBusy(report) { return ["queued","running"].includes(report?.state); }
let fastPriceState = "loading", fastRouteVerified = false, fastRouteReason = "", nextPriceCheck = 0;
const priceListeners = [];
async function checkFastPrice() {
  if (!inDsh || document.hidden || Date.now() < nextPriceCheck ||
      (byId("topic-fast-review").hidden && byId("run-fast-review").hidden)) return;
  nextPriceCheck = Date.now() + 60000;
  try {
    const info = await api("fast-review/status");
    if (info?.model !== "deepseek-flash" || info.manual !== true || typeof info.offPeak !== "boolean")
      throw Error("无可验证的闲时状态");
    fastPriceState = info.offPeak ? "offPeak" : "peak";
    fastRouteVerified = info.routeVerified === true;
    fastRouteReason = typeof info.routeReason === "string" ? info.routeReason : "";
  } catch { fastPriceState = "unknown"; fastRouteVerified = false; fastRouteReason = ""; }
  for (const update of priceListeners) update();
}
function bindFastReview(containerId, field) {
  const panel = byId(containerId);
  panel.append(byId("fast-review-template").content.cloneNode(true));
  const button = panel.querySelector("button"), output = panel.querySelector(".review-result");
  const refs = panel.querySelector("details"), list = refs.querySelector("ol");
  const hint = panel.querySelector(".review-hint");
  button.hidden = !inDsh;
  const reports = new Map();
  let selectedId = null;
  function updateEligibility() {
    const hints = {loading:"正在核对 DSH 官方闲时状态…", offPeak:"当前处于官方闲时。点击将使用 DSH Fast 模型额度分析已采评论。",
      peak:"当前处于非闲时，Fast 深读暂停。", unknown:"未取得 DSH 闲时状态，Fast 深读暂停。"};
    const routeNeedsCheck = !fastRouteVerified && ["offPeak","peak"].includes(fastPriceState);
    hint.textContent = !inDsh ? "在 DSH 的热点采集器内可手动使用 Fast 深读。" : routeNeedsCheck
      ? (fastPriceState === "offPeak" ? "当前处于官方闲时。" : "当前处于非闲时。") + (fastRouteReason || "当前 DSH 模型来源未确认为官方直连，请在 DSH 选择官方来源。")
      : hints[fastPriceState];
    button.disabled = !inDsh || fastPriceState !== "offPeak" || !fastRouteVerified || !selectedId ||
      ["pending","done"].includes(reports.get(selectedId)?.state);
  }
  priceListeners.push(updateEligibility);
  function render() {
    panel.hidden = !selectedId;
    const result = reports.get(selectedId);
    updateEligibility();
    output.hidden = !result;
    output.textContent = result?.state === "pending" ? "正在核对闲时条件并请求深读…" :
      result?.state === "done" ? (result.cached ? "已保存的模型推断" : "模型推断") + "\n" + result.text :
      result?.state === "skipped" ? "已跳过深读 · " + result.reason : result?.reason || "";
    refs.hidden = true;
    refs.open = false;
    list.replaceChildren();
    for (const row of result?.refs || []) {
      const link = workLink(row?.url);
      if (!link || !row.text) continue;
      const item = element("li");
      if (row.parent_text) item.append(element("p","micro","父评论 · " + row.parent_text));
      item.append(document.createTextNode(row.text + " "), link);
      list.append(item);
    }
    if (list.children.length) {
      refs.querySelector("summary").textContent = "本次依据（" + list.children.length + " 条）";
      refs.hidden = false;
    }
  }
  button.addEventListener("click", async () => {
    const id = selectedId;
    if (!id || !inDsh || button.disabled) return;
    reports.set(id, {state:"pending"});
    render();
    try {
      const result = await api("fast-review", {method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({[field]:id}), signal:AbortSignal.timeout(120000)});
      if (result?.state === "done" && typeof result.text === "string" && result.text.trim())
        reports.set(id, {...result, refs:Array.isArray(result.refs) ? result.refs : []});
      else if (result?.state === "skipped") reports.set(id, {state:"skipped", reason:result.reason || "本次不满足调用条件。"});
      else throw Error("服务未返回可展示的深读结果。");
    } catch (err) {
      reports.set(id, {state:"error", reason:"深读未确认 · " + err.message});
    }
    if (selectedId === id) render();
  });
  return id => {
    if (id === selectedId) return;
    selectedId = id;
    render();
    if (id) checkFastPrice();
  };
}
const setTopicReview = bindFastReview("topic-fast-review","topic_id");
const setRunReview = bindFastReview("run-fast-review","run_id");
function showTopic(report) {
  if (!report?.topic_id) return;
  const signature = JSON.stringify(report);
  if (topicSignature === signature) return;
  topicSignature = signature;
  topicReport = report; syncButton();
  const hasQuote = report.evidence?.some(row => row?.text?.trim() && row.url);
  setTopicReview(["ok","partial"].includes(report.state) && hasQuote ? report.topic_id : null);
  byId("topic-report").hidden = false;
  byId("topic-heading").textContent = report.keyword || "选题采样";
  const share = byId("topic-link");
  share.hidden = !topicIdPattern.test(report.topic_id);
  if (!share.hidden) share.href = "http://127.0.0.1:18791/?topic=" + report.topic_id;
  const state = byId("topic-state");
  state.className = "badge " + level(report.state); state.textContent = names[report.state] || report.state;
  const summary = report.summary || {}, works = report.works || [];
  const preselection = topicBusy(report) && (!report.metadata_state || report.metadata_state === "incomplete");
  const stats = [];
  const providers = {dsh_web_search:"DSH 联网",codex_web_search:"Codex 公开索引",public_web_index:"公开索引"};
  if (report.provider) stats.push("发现来源 · " + (providers[report.provider] || report.provider));
  if (report.observed_at) stats.push(time(report.observed_at) + " 采样");
  if (summary.cache_hit === true || report.cache_hit === true) stats.push("命中索引缓存");
  else if (Number.isInteger(report.query_count)) stats.push(report.query_count + " 次索引查询");
  if (Number.isInteger(summary.metadata_calls)) stats.push(summary.metadata_calls + " 次作品详情查询");
  for (const [key, label] of [["candidates","个候选"],["new_works","部首次发现"],["selected",preselection ? "部预选" : "部入选"],["root_comments","条一级评论"],["replies","条回复"],["comment_api_calls","次读评请求"]]) {
    if (Number.isInteger(summary[key])) stats.push(summary[key] + " " + label);
  }
  byId("topic-meta").textContent = stats.join(" · ");
  const notes = (report.notes || []).filter(n => typeof n === "string");
  byId("topic-notes").hidden = !notes.length; byId("topic-notes").textContent = notes.join(" ");
  const evidence = byId("topic-evidence"); evidence.replaceChildren();
  const more = element("details","topic-more"), countsByWork = new Map();
  let extraCount = 0;
  for (const item of report.evidence || []) {
    if (!item.text) continue;
    const block = element("article","lead");
    if (item.parent_text) block.append(element("p","micro","原评论 · " + item.parent_text));
    const quote = element("p");
    quote.append(element("span","tag",item.parent_text ? "回复" : "评论"), document.createTextNode(item.text));
    block.append(quote);
    const a = workLink(item.url,"查看这条评论的原作品 ↗"); if (a) block.append(a);
    const priorCount = countsByWork.get(item.url) || 0;
    countsByWork.set(item.url,priorCount+1);
    if (priorCount < 2) evidence.append(block);
    else { more.append(block); extraCount++; }
  }
  if (extraCount) {
    more.prepend(element("summary","","展开其余 " + extraCount + " 条评论线索")); evidence.append(more);
  }
  if (!evidence.childElementCount) {
    let hint = "这次采样暂无可引用的评论。";
    if (topicBusy(report)) hint = "正在发现作品或读取入选作品的评论，结果会自动更新。";
    else if (report.state === "empty") hint = "这次未找到符合条件的新作品。可调整选题后再查。";
    else if (report.state === "failed" || report.state === "interrupted") hint = "本次选题研究未完成。";
    evidence.append(element("p","empty",hint));
  }
  byId("topic-works").hidden = !works.length;
  byId("topic-works-summary").textContent = "候选作品与采样依据（" + works.length + "）";
  const list = byId("topic-works-list"); list.replaceChildren();
  for (const work of works) {
    const row = element("article","topic-work");
    row.append(element("h3","",work.title || labelFor(work.url) || work.video_id));
    const details = [];
    if (work.seen_before === true) details.push(work.previously_sampled ? "此前已采样" : "此前已发现");
    else if (work.seen_before === false) details.push("本地首次发现");
    if (work.selected) details.push(preselection ? "预选，待核对评论量" : "入选深读");
    if (work.reason) details.push(work.reason);
    if (work.published_at) details.push((work.date_source === "douyin_work" ? "抖音发布 " : "检索来源标注 ") + time(work.published_at));
    if (Number.isInteger(work.discussion_count)) details.push("官方详情 " + number(work.discussion_count) + " 条评论");
    if (Number.isInteger(work.comment_count)) details.push("实读 " + number(work.comment_count) + " 条一级评论");
    if (Number.isInteger(work.reply_count)) details.push("实读 " + number(work.reply_count) + " 条回复");
    if (work.state) details.push(names[work.state] || work.state);
    row.append(element("p","micro",details.join(" · ")));
    if (work.excerpt) row.append(element("p","topic-excerpt","检索摘要 · " + work.excerpt));
    const actions = element("div","work-actions");
    const link = workLink(work.url); if (link) actions.append(link);
    if (work.run_id) {
      const button = element("button","textbutton","打开采集明细"); button.type="button";
      button.addEventListener("click", async () => {
        await selectRun(work.run_id); byId("detail").scrollIntoView({block:"start"});
      });
      actions.append(button);
    }
    row.append(actions); list.append(row);
  }
}
function scheduleTopicPoll(delay = 4000) {
  clearTimeout(topicPollTimer);
  if (!topicBusy(topicReport)) return;
  topicPollTimer = setTimeout(() => {
    if (document.hidden) { scheduleTopicPoll(6000); return; }
    loadTopic(topicReport.topic_id);
  }, delay);
}
async function loadTopic(id) {
  const revision = ++topicRevision;
  try {
    const result = await api("topics/" + (id ? encodeURIComponent(id) : "latest"));
    if (revision !== topicRevision) return;
    showTopic(result);
  } catch (err) {
    if (revision !== topicRevision) return;
    if (id) notice("选题进度读取失败，请稍后刷新。",true);
  }
  scheduleTopicPoll();
}
async function searchTopic(keyword) {
  if (lookingOnline || topicBusy(topicReport)) return;
  if (!topicRequest || topicRequest.keyword !== keyword) topicRequest = {keyword,request_id:crypto.randomUUID()};
  lookingOnline = true; ++topicRevision; syncButton(); byId("discover").hidden = true;
  notice("正在联网发现原作品，随后自动挑选并深读评论。");
  try {
    const report = await api("topic-search", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(topicRequest), signal:AbortSignal.timeout(135000)});
    if (!report?.topic_id) throw new Error("服务没有返回选题编号");
    topicRequest = null;
    if (pinnedTopic && topicIdPattern.test(report.topic_id)) {
      pinnedTopic = report.topic_id;
      const url = new URL(location.href); url.searchParams.set("topic",pinnedTopic);
      try { history.replaceState(null,"",url); } catch {}
    }
    showTopic(report); scheduleTopicPoll(); notice("");
  } catch (err) {
    if (err.status && err.status < 500) topicRequest = null;
    const busyId = err.data?.detail?.topic_id || err.data?.error?.topic_id;
    if (err.status === 409 && busyId) { notice("已有选题正在采集，下面显示它的进度。"); await loadTopic(busyId); return; }
    notice(err.status === 404 ? "当前入口未接入联网发现，可在 DSH 侧栏的热点采集器中发起。" :
      "联网发现未确认（" + err.message + "）。可用同一选题重试。",true);
  } finally { lookingOnline = false; syncButton(); }
}
function showDiscovery(result) {
  lastDiscovery = result;
  const term = result.query || "", works = result.works || [];
  const days = byId("days").disabled ? Number(priorDays) : Number(byId("days").value);
  const cutoff = Date.now() - days * 86400000;
  const visible = days ? works.filter(w => Date.parse(w.observed_at) >= cutoff) : works;
  byId("discover").hidden = false;
  byId("discover-title").textContent = "已有样本 · " + term;
  const m = ["已查 " + number(result.scanned_works) + " 个本地作品","命中 " + number(result.matched_works) + " 个"];
  if (result.history_truncated) m.push("历史检索限最近 " + number(result.recent_run_limit) + " 个批次及已归档样本");
  if (days) m.push("本页近 " + days + " 天采样 " + visible.length + " 个");
  else if (works.length < result.matched_works) m.push("本页显示 " + works.length + " 个");
  byId("discover-meta").textContent = m.join(" · ");
  byId("platform-search").href = "https://www.douyin.com/search/" + encodeURIComponent(term);
  const list = byId("matches"); list.replaceChildren();
  if (!visible.length) {
    const text = works.length && days ? "本页命中作品没有在所选时间内采样。可改为不限时间，或去抖音查找新作品。" :
      "本地尚无匹配样本。点“发现新作品”联网查找此选题。";
    list.append(element("p","empty",text));
  }
  for (const work of visible) {
    const item = element("article","match");
    const canonical = directWork(work.url);
    item.append(element("h3","",reportedTitle(work) || labelFor(work.url) || work.video_id));
    if (canonical) {
      const use = element("button","textbutton","读最新评论"); use.type="button";
      use.addEventListener("click", () => {
        byId("keyword").value = canonical.url; syncInput();
        notice("已填入原作品链接。确认采集深度后，点输入框旁的“读最新评论”。");
        byId("collector").scrollIntoView({block:"nearest"}); byId("mode").focus();
      });
      item.append(use);
    }
    if (work.excerpt) item.append(element("p","",work.excerpt));
    const locations = (work.matched_fields || []).map(field => ({title:"作品标题",comment:"评论正文",keyword:"历史检索词"}[field])).filter(Boolean);
    const row = element("p","micro",(locations.length ? "匹配于" + locations.join("、") + " · " : "") + "采样 " + time(work.observed_at) + "  ");
    const link = workLink(work.url); if (link) row.append(link);
    item.append(row); list.append(item);
  }
}
function renderRuns(runs) {
  const list = byId("runs");
  list.replaceChildren();
  if (!runs.length) { list.append(element("p", "empty", "还没有采集批次。")); return; }
  for (const run of runs) {
    const button = element("button", "run");
    button.type = "button"; button.dataset.run = run.run_id;
    if (run.run_id === selected) button.setAttribute("aria-current", "true");
    button.append(element("strong", "", title(run)));
    const row = element("span", "rowtop");
    row.append(element("small", "", time(run.observed_at || run.started_at)), badge(run.state));
    button.append(row);
    button.addEventListener("click", () => selectRun(run.run_id));
    list.append(button);
  }
}
function emptyDetail(heading, description) {
  setRunReview(null);
  byId("detail").setAttribute("aria-busy", "false");
  byId("origin").textContent = "批次详情";
  byId("run-title").textContent = heading; byId("meta").textContent = "";
  byId("comparison").hidden = true;
  byId("source-warning").hidden = true;
  byId("run-state").hidden = true; byId("metrics").replaceChildren(); byId("tabs").hidden = true;
  byId("tab-content").replaceChildren(element("p", "empty", description));
}
function renderMetrics(run) {
  const fragment = new DocumentFragment();
  for (const [label, value] of [["采样作品", run.work_count], ["已读一级评论", run.comment_count], ["已读楼中楼", run.reply_count]]) {
    const m = element("div", "metric"); m.append(element("span", "", label), element("b", "", number(value))); fragment.append(m);
  }
  byId("metrics").replaceChildren(fragment);
}
function renderDetail() {
  if (!current || !current.run) return;
  const run = current.run, d = current.discovery || {};
  byId("detail").setAttribute("aria-busy", "false");
  byId("origin").textContent = run.origin === "history" ? "历史采样" : "本机采样";
  const direct = (run.keywords || [run.keyword]).map(directWork).find(Boolean);
  const singleWork = d.works?.length === 1 && d.works[0];
  const hasQuote = singleWork?.url && singleWork.comments?.some(row => row?.text?.trim());
  setRunReview(["ok","partial"].includes(run.state) && hasQuote ? run.run_id : null);
  const suppliedTitle = direct && reportedTitle(d.works?.find(w => w.video_id === direct.id));
  byId("run-title").textContent = suppliedTitle || title(run);
  const s = byId("run-state"); s.hidden = false; s.className = "badge " + level(run.state); s.textContent = names[run.state] || run.state;
  const at = run.observed_at || run.started_at;
  const meta = [time(at) + (at ? "（北京时间）" : "")];
  if (direct) meta.push("原作品直读" + (!suppliedTitle && d.works?.length ? " · 未返回标题" : ""));
  const days = d.publish_time ?? run.days;
  if (!direct && Number.isInteger(days)) meta.push(days ? "近 " + days + " 天发布" : "不限发布时间");
  if (run.mode === "deep") meta.push("深入评论区");
  if (run.mode === "research") meta.push("选题深读 · 多页评论与多个回复串");
  if (run.mode === "sample") meta.push("快速抽样");
  byId("meta").textContent = meta.join(" · ");
  const retired = (d.queries || []).some(q => (q.checks || []).some(c => String(c.code) === "28001056" && String(c.operation).startsWith("search")));
  byId("source-warning").hidden = !retired;
  const comparison = current.comparison || {}, hint = byId("comparison");
  hint.hidden = false;
  if (comparison.state === "comparable") {
    hint.textContent = "与 " + time(comparison.previous_at) + " 同条件样本比较：新见作品 " + number(comparison.new_works)
      + "，两次均出现 " + number(comparison.recurring_works) + "，新见评论 " + number(comparison.new_comments) + "。";
  } else if (run.state === "partial" || comparison.state === "partial") {
    hint.textContent = "本批采样不完整。上方仅计已读记录，批次比较暂缺。";
  } else if (["running","queued","failed"].includes(run.state)) {
    hint.hidden = true;
  } else {
    hint.textContent = "等待可比批次 · 需相同关键词、筛选条件和采样范围。";
  }
  renderMetrics(run); byId("tabs").hidden = false; renderTab();
}
function renderLeads(out) {
  if (["running","queued"].includes(current.run.state)) {
    out.append(element("p", "empty", "正在读取作品与评论，完成后自动显示线索。"));
    return;
  }
  if (current.research?.short_threads?.length) {
    for (const thread of current.research.short_threads) {
      const box = element("article","lead");
      box.append(commentRow(thread.parent));
      for (const reply of thread.replies) box.append(commentRow({...reply,parent_id:thread.parent.comment_id}));
      const link = workLink(thread.url); if (link) box.append(link);
      out.append(box);
    }
    return;
  }
  const report = current.leads;
  if (typeof report !== "string" || !report.trim()) {
    const state = current.run.state;
    const text = ["running", "queued"].includes(state) ? "采集完成后可查看评论线索。" :
      state === "failed" ? "采集失败，可到采集记录查看原因。" : "本批暂无可展示的评论线索。";
    out.append(element("p", "empty", text)); return;
  }
  for (const line of report.split(/\r?\n/).map(s => s.trim()).filter(Boolean)) {
    if (!byId("source-warning").hidden && line.includes("28001056")) continue;
    const match = /^-\s*(评论|回复)「(.*)」\s+(https:\/\/\S+)$/.exec(line);
    if (!match) { out.append(element("p", line.startsWith("采集缺口") ? "warning" : "empty", line)); continue; }
    const card = element("article", "lead"); const body = element("p");
    body.append(element("span", "tag", match[1]), document.createTextNode(match[2]));
    card.append(body);
    const a = workLink(match[3]); if (a) card.append(a);
    out.append(card);
  }
}
function commentRow(comment) {
  const row = element("p", "comment" + (comment.parent_id ? " reply" : ""));
  row.append(element("span", "tag", comment.parent_id ? "回复" : "评论"), document.createTextNode(comment.text || ""));
  return row;
}
function workChecks(id) {
  return (current.discovery?.queries || []).flatMap(q => q.checks || []).filter(c => c.video_id === id);
}
function renderWorks(out) {
  const works = current.discovery?.works || [];
  if (!works.length) { out.append(element("p", "empty", "本批暂无可查看的作品。")); return; }
  for (const work of works) {
    const rows = Array.isArray(work.comments) ? work.comments : [];
    const box = element("details", "work");
    const summary = element("summary", "", reportedTitle(work) || labelFor(work.url) || work.video_id);
    box.append(summary);
    const meta = element("div", "work-actions");
    const kind = work.kind === "image-text" ? "图文" : work.kind === "video" ? "视频" : "作品";
    meta.append(element("span", "micro", kind + (work.published_at ? " · " + time(work.published_at) + " 发布" : "")));
    const a = workLink(work.url); if (a) meta.append(a); box.append(meta);
    if (!rows.length) {
      const c = workChecks(work.video_id).filter(check => check.operation === "comment list");
      const text = c.length && c.every(check => check.state === "empty") ? "已读评论页返回为空。" :
        c.length && c.some(check => !["ok", "empty"].includes(check.state)) ? "本次评论读取不完整，条数未知。" :
        "本次未保存有正文的评论。";
      box.append(element("p", "micro", text));
    }
    const replies = new Map(), roots = rows.filter(c => !c.parent_id);
    for (const row of rows.filter(c => c.parent_id)) {
      if (!replies.has(row.parent_id)) replies.set(row.parent_id, []);
      replies.get(row.parent_id).push(row);
    }
    for (const root of roots) {
      box.append(commentRow(root));
      for (const child of replies.get(root.comment_id) || []) box.append(commentRow(child));
      replies.delete(root.comment_id);
    }
    for (const group of replies.values()) for (const child of group) box.append(commentRow(child));
    out.append(box);
  }
}
function renderLog(out) {
  out.append(element("p", "micro", "批次 ID · " + current.run.run_id));
  if (current.hostEvidence) out.append(element("p", "micro", "宿主读取 · " + current.hostEvidence));
  if (current.research) {
    const counts = current.research.request_counts;
    out.append(element("p","micro","实际发起 " + number(counts.total) + " 次读评请求 · 一级评论 " +
      number(counts.root_pages) + " 页 · 下探 " + number(counts.reply_threads) + " 个回复串"));
    const stopNames = {source_exhausted:"到达来源末页",page_budget:"已达页数上限",no_new_text:"本页没有新增文本",
      no_next_cursor:"无可用翻页游标",thread_budget:"已达回复串上限",selected_threads_read:"已读完所选回复串",
      no_eligible_threads:"没有可下探的回复串",disabled:"未启用",budget_exceeded:"已达今日预算上限"};
    for (const stop of current.research.stops || []) {
      const label = reason => stopNames[reason] || names[reason] || reason || "未知";
      out.append(element("p","micro","一级评论结束原因 · " + label(stop.root_stop) + "。回复结束原因 · " + label(stop.reply_stop)));
    }
  }
  const fail = current.run.error || (current.run.state === "failed" ? current.run.message : "");
  if (fail) out.append(element("p", "warning", typeof fail === "string" ? fail : fail.message || fail.code || "本次执行失败"));
  const queries = current.discovery?.queries || [];
  if (current.source_health?.length) {
    out.append(element("h3", "group-title", "来源状态"));
    for (const source of current.source_health) {
      const row = element("div", "check");
      row.append(element("span", "", source.source_id), badge(source.fetch_status));
      if (source.diagnostic_note) row.append(element("small", "", source.diagnostic_note));
      out.append(row);
    }
  }
  for (const query of queries) {
    out.append(element("h3", "group-title", labelFor(query.keyword)));
    for (const check of query.checks || []) {
      const row = element("div", "check");
      row.append(element("span", "", operations[check.operation] || check.operation), badge(check.state));
      const notes = [];
      if (Number.isInteger(check.page)) notes.push("第 " + check.page + " 页");
      if (check.video_id) notes.push("作品 " + check.video_id);
      if (check.parent_id) notes.push("父评论 " + check.parent_id);
      if ("count" in check) notes.push("返回 " + number(check.count));
      if (check.nontext_count) notes.push("无正文 " + check.nontext_count);
      if (check.code) notes.push(check.code);
      row.append(element("small", "", notes.join(" · "))); out.append(row);
    }
  }
  if (!queries.length && !fail) out.append(element("p", "empty", "本批暂无接口调用记录。"));
}
function renderTab() {
  for (const button of tabs) {
    const on = button.dataset.tab === tab;
    button.setAttribute("aria-selected", String(on)); button.tabIndex = on ? 0 : -1;
  }
  const out = byId("tab-content");
  out.setAttribute("aria-labelledby", "tab-" + tab); out.replaceChildren();
  if (tab === "leads") renderLeads(out);
  else if (tab === "works") renderWorks(out);
  else renderLog(out);
}
async function selectRun(id, resetTab = true) {
  if (!id) return;
  const seq = ++revision, changed = selected !== id;
  selected = id;
  if (changed && resetTab) tab = "leads";
  if (changed) { current = null; emptyDetail("正在读取…", "正在读取所选批次。"); }
  for (const b of byId("runs").querySelectorAll("button"))
    b.dataset.run === id ? b.setAttribute("aria-current", "true") : b.removeAttribute("aria-current");
  byId("detail").setAttribute("aria-busy", "true");
  try {
    const next = await api("runs/" + encodeURIComponent(id));
    if (seq !== revision) return;
    current = next; renderDetail();
    const url = new URL(location.href); url.searchParams.set("run", id);
    // An embedded host can sandbox the document's history API.
    try { history.replaceState(null, "", url); } catch {}
  } catch (err) {
    if (seq !== revision) return;
    current = null; selectedSignature = "";
    emptyDetail("批次读取失败", err.message);
  }
}
const needsBoard = byId("needs-preview-board");
window.addEventListener("message", event => {
  if (event.source !== needsBoard.contentWindow || event.origin !== location.origin) return;
  const report = event.data;
  const caption = byId("needs-preview-summary");
  if (report?.type === "dsh-demand-board-error") {
    caption.textContent = "需求统计暂未更新，可打开完整地图重试。";
    return;
  }
  if (report?.type !== "dsh-demand-board-overview") return;
  const {leader_count: leaders, leading_mentions: count, ranked_issues: issues} = report.summary;
  const lead = leaders === 1 ? "「" + report.issues[0].title + "」提及最多，共 " + count + " 次。" :
    leaders > 1 ? leaders + " 项需求并列最多，各 " + count + " 次。" : "本期尚未识别出需求。";
  caption.textContent = lead + " 已采 " + report.coverage.distinct_comments + " 条评论及回复，识别出 " + issues +
    " 项需求，" + report.unassignedCount + " 条评论待判读。";
});
needsBoard.src = "./problems?window=7d&embed=board";
async function refresh(force = false) {
  if (refreshing) return;
  refreshing = true;
  lastPoll = Date.now();
  try {
    const [result, healthInfo] = await Promise.all([api("runs"), api("health").catch(() => null)]);
    const runs = result.runs || [];
    if (healthInfo?.capabilities) {
      paidProvider = healthInfo.capabilities.douyin_provider === "tikhub";
      liveKeywordSearch = Boolean(healthInfo.capabilities.live_keyword_search);
    }
    health(true); active = result.active_run_id || null; syncButton();
    const sig = JSON.stringify(runs);
    if (sig !== listSignature) { renderRuns(runs); listSignature = sig; }
    if (!runs.length) {
      selected = ""; current = null; ++revision;
      emptyDetail("尚无采集记录", "输入一个关键词，开始第一次采集。"); return;
    }
    const wanted = runs.find(x => x.run_id === selected) || runs[0];
    const trackedResult = tracking && runs.find(x => x.run_id === tracking && !["running","queued"].includes(x.state));
    if (trackedResult) {
      notice("采集已结束 · " + (names[trackedResult.state] || trackedResult.state), !["ok","empty"].includes(trackedResult.state));
      tracking = "";
    }
    const nextKey = JSON.stringify(wanted);
    if (force || selected !== wanted.run_id || selectedSignature !== nextKey || !current) {
      selectedSignature = nextKey; await selectRun(wanted.run_id, false);
    }
  } catch (err) {
    health(false);
    if (!current) emptyDetail("无法读取本地服务", err.message);
  } finally { refreshing = false; }
}
for (let i = 0; i < tabs.length; i++) {
  tabs[i].addEventListener("click", () => { tab = tabs[i].dataset.tab; if (current) renderTab(); });
  tabs[i].addEventListener("keydown", e => {
    const pos = {ArrowRight:(i+1)%tabs.length, ArrowLeft:(i+tabs.length-1)%tabs.length, Home:0, End:tabs.length-1}[e.key];
    if (pos === undefined) return;
    e.preventDefault(); tabs[pos].focus(); tabs[pos].click();
  });
}
byId("refresh").addEventListener("click", () => refresh(true));
byId("focus-input").addEventListener("click", () => { byId("keyword").focus(); byId("keyword").select(); });
function syncInput() {
  const input = byId("keyword"), days = byId("days"), target = directWork(input.value);
  input.setCustomValidity("");
  if (target && !days.disabled) {
    priorDays = days.value; days.value = "0"; days.disabled = true;
  } else if (!target && days.disabled) {
    days.disabled = false; days.value = priorDays;
  }
  byId("days-label").textContent = target ? "原作品时间" : "已有样本采集时间";
  byId("mode").disabled = !target;
  byId("input-hint").textContent = target ? "原作品直读 · 直接读取此作品的评论和回复，时间筛选仅适用于本地关键词检索。" :
    inDsh ? "联网发现优先深读两部有评论的作品，文本不足时最多尝试五部。查已有样本只读本机记录。" :
    "在 DSH 左侧的热点采集器发起联网发现，结果会同步到这里。此页可直接检索已有样本。";
  syncButton();
}
byId("keyword").addEventListener("input", syncInput);
byId("days").addEventListener("change", () => { if (lastDiscovery && !byId("discover").hidden) showDiscovery(lastDiscovery); });
byId("close-discover").addEventListener("click", () => { byId("discover").hidden=true; byId("keyword").focus(); });
const sourceKinds = {
  dcloud: {item:"Issue", count:"评论", action:"刷新来源", isOriginal:u =>
    u.origin === "https://github.com" && /^\/dcloudio\/uni-app\/issues\/[0-9]+\/?$/i.test(u.pathname)},
  v2ex: {item:"主题", count:"回复", action:"刷新热榜", isOriginal:u =>
    ["https://www.v2ex.com","https://v2ex.com"].includes(u.origin) && /^\/t\/[0-9]+\/?$/.test(u.pathname)}
};
function sourceLink(item, spec) {
  try {
    const u = new URL(item.url);
    if (!spec.isOriginal(u)) return null;
    const a = element("a","",item.title || "查看原帖"); a.href = u.origin + u.pathname;
    a.target = "_blank"; a.rel = "noopener noreferrer"; return a;
  } catch { return null; }
}
async function loadSource(key, refreshWeb) {
  const spec=sourceKinds[key], panel=byId(key), button=panel.querySelector(".refresh-source"),
    area=panel.querySelector(".source-items"), stamp=panel.querySelector(".source-time");
  if (button.disabled) return;
  button.disabled = true; button.textContent = refreshWeb ? "正在刷新…" : "读取中…";
  try {
    const data = refreshWeb ? await api("sources/" + key + "/refresh", {method:"POST",headers:{"Content-Type":"application/json"},body:"{}"}) :
      await api("sources/" + key);
    const items = Array.isArray(data.items) ? data.items : [];
    stamp.textContent = data.observed_at ? "采样 " + time(data.observed_at) : "";
    area.replaceChildren();
    if (data.state === "stale") area.append(element("p","warning","当前显示上次采样，本次更新未完成。"));
    else if (data.state === "unavailable") area.append(element("p","warning","来源暂不可用，本次条数未知。"));
    else if (data.state === "not_run") area.append(element("p","empty","尚无采样，点“" + spec.action + "”获取公开" + spec.item + "。"));
    else if (!items.length) area.append(element("p","empty","本次采样未返回" + spec.item + "。"));
    for (const item of items) {
      const entry = element("article","issue"), link = sourceLink(item,spec);
      if (key === "v2ex" && Number.isInteger(item.rank) && item.rank > 0)
        entry.append(element("span","issue-rank","第 " + item.rank + " 名"));
      entry.append(link || element("span","",item.title || "未知标题"));
      entry.append(element("small","","更新 " + time(item.updated_at) + " · " + spec.count + " " + number(item.comments)));
      area.append(entry);
    }
  } catch (err) {
    stamp.textContent = "读取失败";
    area.replaceChildren(element("p","warning","未取得来源回执：" + err.message));
  } finally { button.disabled = false; button.textContent = spec.action; }
}
for (const key of Object.keys(sourceKinds)) {
  const panel = byId(key);
  panel.addEventListener("toggle", () => { if (panel.open) loadSource(key,false); });
  panel.querySelector(".refresh-source").addEventListener("click", () => loadSource(key,true));
}
byId("collector").addEventListener("submit", async event => {
  event.preventDefault();
  const input = byId("keyword"), value = input.value.trim(), target = directWork(value);
  if (!value) { input.focus(); return; }
  if (!target && (/^(https?:\/\/|(?:www\.|v\.)?douyin\.com\/)/i.test(value) || value.length > 80)) {
    input.setCustomValidity("请输入不超过 80 字的关键词，或 douyin.com/video/、/note/ 下的完整作品链接。");
    input.reportValidity(); return;
  }
  if (!target) {
    if (event.submitter !== byId("collect") && inDsh) { await searchTopic(value); return; }
    if (event.submitter === byId("find-topic") && !inDsh) {
      if (!liveKeywordSearch) {
        notice("在 DSH 左侧打开“热点采集器”，输入选题后点“发现新作品”。结果会同步到本页。"); return;
      }
      if (sending || active) return;
      const spec = {keyword:value, days:Number(byId("days").value) || 0, mode:byId("mode").value};
      const signature = JSON.stringify(spec);
      if (!pending || pending.signature !== signature) pending = {signature, id: crypto.randomUUID()};
      sending = true; syncButton(); notice("正在提交抖音关键词检索…");
      try {
        const data = await api("runs", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({...spec, request_id:pending.id})});
        const id = data.run?.run_id;
        if (!id) throw new Error("服务未返回批次 ID");
        pending = null; current = null; tab = "leads"; tracking = id;
        byId("discover").hidden = true;
        active = ["queued","running"].includes(data.run.state) ? id : active;
        notice(data.reused ? "已找到该请求对应的批次。" : "已提交抖音关键词检索与读评，将自动显示结果。");
        await selectRun(id); await refresh();
      } catch (err) {
        if (err.status && err.status < 500) pending = null;
        notice("提交未确认：" + err.message, true);
      } finally { sending = false; syncButton(); }
      return;
    }
    if (searching) return;
    searching = true; syncButton(); notice(""); byId("discover").hidden = true;
    try {
      const result = await api("discover?" + new URLSearchParams({q:value}).toString());
      showDiscovery(result);
    } catch (err) { notice("本地样本检索失败：" + err.message, true); }
    finally { searching = false; syncButton(); }
    return;
  }
  if (sending || active) return;
  const spec = {keyword:target.url, days:0, mode:byId("mode").value};
  const signature = JSON.stringify(spec);
  if (!pending || pending.signature !== signature) pending = {signature, id: crypto.randomUUID()};
  sending = true; syncButton(); notice("正在提交采集请求…");
  try {
    const data = await api("runs", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({...spec, request_id:pending.id})});
    const id = data.run?.run_id;
    if (!id) throw new Error("服务未返回批次 ID");
    pending = null; current = null; tab = "leads"; tracking = id;
    byId("discover").hidden = true;
    active = ["queued","running"].includes(data.run.state) ? id : active;
    notice(data.reused ? "已找到该请求对应的批次。" : "采集已提交，将自动显示结果。");
    await selectRun(id); await refresh();
  } catch (err) {
    if (err.status === 409 && err.data?.active_run_id) {
      pending = null; active = err.data.active_run_id; tab = "leads";
      notice("已有采集正在进行，已打开该批次。", true);
      await selectRun(active); await refresh();
    } else {
      if (err.status && err.status < 500) pending = null;
      notice("提交未确认：" + err.message + "。可刷新查看，也可重试同一请求。", true);
    }
  } finally { sending = false; syncButton(); }
});
async function monitor() {
  checkFastPrice();
  if (!document.hidden && Date.now() - lastPoll >= (active ? 1500 : 13000)) await refresh();
  window.setTimeout(monitor, 2200);
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    refresh();
    if (!lookingOnline) loadTopic(pinnedTopic);
  }
});
function openDouyinQuery() {
  const params = new URLSearchParams(location.hash.slice(1));
  const mode = params.get("douyin");
  if (!["local", "discover", "work"].includes(mode)) { syncInput(); return; }
  const input = byId("keyword");
  const query = (params.get("q") || "").trim();
  input.value = query;
  syncInput();
  if (mode === "local" && query && query.length <= 80 && !directWork(query) && !/^(https?:\/\/|(?:www\.|v\.)?douyin\.com\/)/i.test(query)) {
    byId("collector").requestSubmit(byId("collect"));
  } else if (mode === "work" && !directWork(query)) {
    notice("输入完整的抖音视频、图文链接或作品 ID，选择深度后点“读最新评论”。");
    input.focus();
  } else if (!query || mode === "local" || (mode === "discover" && directWork(query))) {
    input.focus();
  } else {
    byId(mode === "work" ? "collect" : "find-topic").focus();
  }
}
openDouyinQuery();
loadTopic(pinnedTopic);
monitor();

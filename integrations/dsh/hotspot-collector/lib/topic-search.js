import {DatabaseSync} from "node:sqlite";
import {mkdirSync} from "node:fs";
import {dirname} from "node:path";
import {topicSearchQueryUnits} from "./radar-budget.js";

const searchDeadline = 60000;

function keywordKey(value) {
  return value.normalize("NFC").replace(/[！-～]/gu, char => String.fromCharCode(char.charCodeAt(0) - 0xfee0))
    .replace(/[A-Z]/g, char => char.toLowerCase()).replace(/\s+/gu," ").trim();
}

function openLedger(path) {
  if (path !== ":memory:") mkdirSync(dirname(path),{recursive:true});
  const db = new DatabaseSync(path);
  db.exec(`PRAGMA busy_timeout=5000;
    CREATE TABLE IF NOT EXISTS search_requests(id TEXT PRIMARY KEY, day TEXT NOT NULL, keyword TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS search_days(day TEXT NOT NULL, keyword TEXT NOT NULL, state TEXT NOT NULL,
      result TEXT, PRIMARY KEY(day,keyword));`);
  return db;
}

function reserve(db, id, day, keyword) {
  db.exec("BEGIN IMMEDIATE");
  try {
    if (id) {
      db.prepare("INSERT OR IGNORE INTO search_requests VALUES (?,?,?)").run(id,day,keyword);
      const prior = db.prepare("SELECT day,keyword FROM search_requests WHERE id=?").get(id);
      if (prior.keyword !== keyword) throw invalid(409,"REQUEST_CONFLICT","同一请求号已用于其他选题。");
      day = prior.day;
    }
    const prior = db.prepare("SELECT state,result FROM search_days WHERE day=? AND keyword=?").get(day,keyword);
    if (!prior) db.prepare("INSERT INTO search_days VALUES (?,?,'pending',NULL)").run(day,keyword);
    db.exec("COMMIT");
    return {day, prior};
  } catch (error) {
    db.exec("ROLLBACK");
    throw error;
  }
}

function invalid(status, code, message) {
  return Object.assign(Error(message), {status, payload:{error:{code,message}}});
}

function brief(value, length) {
  return typeof value === "string" ? value.replace(/\s+/gu, " ").trim().slice(0, length) : "";
}

// Accept only actual work URLs from the structured search citations. Aggregation pages
// and URLs in generated prose offer no reliable mapping to an individual work.
export function douyinCandidate(source) {
  let url;
  try { url = new URL(source.url); } catch { return null; }
  if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
  const published = brief(source.publishedAt, 40);
  let work;
  if (url.hostname === "www.douyin.com" || url.hostname === "douyin.com") {
    work = /^\/(video|note)\/(\d{15,20})\/?$/.exec(url.pathname);
    const modalId = url.searchParams.get("modal_id");
    if (!work && /^\/(jingxuan|discover|search(?:\/[^/]+)?)\/?$/.test(url.pathname) && /^\d{15,20}$/.test(modalId ?? "")) {
      work = [null,"video",modalId];
    }
  } else if (url.hostname === "www.iesdouyin.com") {
    work = /^\/share\/(video|note)\/(\d{15,20})\/?$/.exec(url.pathname);
  }
  if (!work) return null;
  return {url:`https://www.douyin.com/${work[1]}/${work[2]}`, title:brief(source.title,180),
    excerpt:brief(source.snippet || source.summary,300),
    ...(published && !Number.isNaN(Date.parse(published)) ? {published_at:published} : {})};
}

export function makeTopicSearch(getWeb, sidecar, {ledgerFile=":memory:", budget=null, now=Date.now}={}) {
  let memoryLedger;
  const searching = new Map();
  const submitting = new Map();

  async function find(keyword, onDispatch) {
    const web = getWeb();
    if (!web?.search) throw invalid(503,"DSH_SEARCH_UNAVAILABLE","当前 DSH 未装载联网搜索。");
    const route = "deepseek-account";
    if (web.searchReady && !(await web.searchReady(route))) {
      throw invalid(503,"DSH_SEARCH_CREDENTIAL","当前 DSH 联网检索没有可用的搜索授权。");
    }
    const queries = [];
    const candidates = new Map();
    let sourceCount = 0;
    let successes = 0;
    let reason;
    for (const query of [`site:douyin.com/video/ ${keyword}`, `site:douyin.com/note/ ${keyword} 怎么办`]) {
      let chargeId = null;
      if (budget) {
        try {
          chargeId = budget.reserveOther({kind: "topic_search", time: now(), estimate: topicSearchQueryUnits});
        } catch (error) {
          if (error?.code === "OTHER_DAILY_BUDGET_EXCEEDED") {
            if (!successes) throw invalid(429, "OTHER_DAILY_BUDGET_EXCEEDED", error.message);
            break;
          }
          throw error;
        }
      }
      queries.push(query);
      let result;
      onDispatch();
      try { result = await web.search({query,maxResults:15,llmProvider:route},AbortSignal.timeout(searchDeadline)); }
      catch (error) { reason=error; break; }
      finally {
        if (budget && chargeId !== null) budget.settleOther(chargeId, topicSearchQueryUnits);
      }
      if (!Array.isArray(result?.sources)) continue;
      successes++;
      sourceCount += result.sources.length;
      for (const source of result.sources) {
        const item = source && douyinCandidate(source);
        if (item && !candidates.has(item.url)) candidates.set(item.url,item);
      }
      if (candidates.size >= 5) break;
    }
    if (!successes) {
      const safeCode = typeof reason?.code === "string" && /^\w{1,60}$/.test(reason.code) ? reason.code : "provider_error";
      throw invalid(503,"DSH_SEARCH_FAILED",`DSH 联网检索失败（${safeCode}），请检查宿主的搜索来源和授权。`);
    }
    return {keyword,provider:"dsh_web_search",candidates:[...candidates.values()],queries,
      query_count:queries.length, source_count:sourceCount,
      index_state:successes === queries.length ? "complete" : "partial"};
  }

  async function cachedFind(keyword, requestId) {
    const key = keywordKey(keyword);
    const today = new Date(now()+8*3600000).toISOString().slice(0,10);
    const db = ledgerFile === ":memory:" ? (memoryLedger ??= openLedger(ledgerFile)) : openLedger(ledgerFile);
    const cached = value => ({...value, keyword, query_count:0, cache_hit:true});
    try {
      const {day,prior} = reserve(db,requestId,today,key);
      const pendingKey = day + ":" + key;
      if (prior?.state === "complete") return cached(JSON.parse(prior.result));
      if (prior) {
        const task = searching.get(pendingKey);
        if (task) return cached(await task);
        throw invalid(409,"SEARCH_ALREADY_DISPATCHED",day + " 的这个检索已登记，仍在进行或结果未知。为避免重复扣费，将保留原回执。");
      }
      let dispatched = false;
      const task = (async () => {
        try {
          const stored = await sidecar("/api/topics/index-cache?keyword="+encodeURIComponent(keyword)+"&day="+day);
          const value = stored ?? {...await find(keyword,()=>{dispatched=true;}), index_day:day};
          db.prepare("UPDATE search_days SET state='complete',result=? WHERE day=? AND keyword=?")
            .run(JSON.stringify(value),day,key);
          return value;
        } catch (error) {
          // Only release before any provider request. A timeout or process crash may already be billed.
          if (!dispatched) {
            db.exec("BEGIN IMMEDIATE");
            try {
              db.prepare("DELETE FROM search_requests WHERE day=? AND keyword=?").run(day,key);
              db.prepare("DELETE FROM search_days WHERE day=? AND keyword=?").run(day,key);
              db.exec("COMMIT");
            } catch (dbError) { db.exec("ROLLBACK"); throw dbError; }
          }
          throw error;
        }
      })();
      searching.set(pendingKey,task);
      try { return await task; }
      finally { searching.delete(pendingKey); }
    } finally { if (db !== memoryLedger) db.close(); }
  }

  async function submit(args) {
    const keyword = brief(args?.keyword,81);
    const requestId = args?.request_id;
    if (keyword.length < 2 || keyword.length > 80 || typeof requestId !== "string" || !/^[A-Za-z0-9._:-]{1,96}$/.test(requestId)) {
      throw invalid(422,"INVALID_REQUEST","关键词限 2–80 字，须提供有效的请求号。");
    }
    const previous = await sidecar("/api/topics/by-request/"+encodeURIComponent(requestId));
    if (previous) {
      if (keywordKey(previous.keyword) !== keywordKey(keyword)) throw invalid(409,"REQUEST_CONFLICT","同一请求号已用于其他选题。");
      return previous;
    }
    const running = submitting.get(requestId);
    if (running) {
      if (keywordKey(running.keyword) !== keywordKey(keyword)) throw invalid(409,"REQUEST_CONFLICT","同一请求号已用于其他选题。");
      return running.task;
    }
    const task = (async()=>{
      const data = await cachedFind(keyword,requestId);
      return sidecar("/api/topics",{...data,request_id:requestId});
    })().finally(()=>submitting.delete(requestId));
    submitting.set(requestId,{keyword,task});
    return task;
  }
  return {submit,find:cachedFind};
}

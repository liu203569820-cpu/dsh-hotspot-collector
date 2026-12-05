const maxCacheItems = 48;
const hour = 3600000;
const searchDeadline = 60000;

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

export function makeTopicSearch(getWeb, sidecar) {
  const cache = new Map();
  const searching = new Map();
  const submitting = new Map();

  async function find(keyword) {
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
      queries.push(query);
      let result;
      try { result = await web.search({query,maxResults:15,llmProvider:route},AbortSignal.timeout(searchDeadline)); }
      catch (error) { reason=error; break; }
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
      query_count:queries.length, source_count:sourceCount};
  }

  async function cachedFind(keyword) {
    const old = cache.get(keyword);
    if (old && old.expires > Date.now()) return {...old.value,query_count:0,cache_hit:true};
    const pending = searching.get(keyword);
    if (pending) return {...await pending,query_count:0,cache_hit:true};
    const task = find(keyword).then(value=>{
      cache.delete(keyword);
      if (cache.size >= maxCacheItems) cache.delete(cache.keys().next().value);
      cache.set(keyword,{value,expires:Date.now()+hour});
      return value;
    }).finally(()=>searching.delete(keyword));
    searching.set(keyword,task);
    return task;
  }

  async function submit(args) {
    const keyword = brief(args?.keyword,81);
    const requestId = args?.request_id;
    if (keyword.length < 2 || keyword.length > 80 || typeof requestId !== "string" || !/^[A-Za-z0-9._:-]{1,96}$/.test(requestId)) {
      throw invalid(422,"INVALID_REQUEST","关键词限 2–80 字，须提供有效的请求号。");
    }
    const previous = await sidecar("/api/topics/by-request/"+encodeURIComponent(requestId));
    if (previous) {
      if (previous.keyword !== keyword) throw invalid(409,"REQUEST_CONFLICT","同一请求号已用于其他选题。");
      return previous;
    }
    const running = submitting.get(requestId);
    if (running) {
      if (running.keyword !== keyword) throw invalid(409,"REQUEST_CONFLICT","同一请求号已用于其他选题。");
      return running.task;
    }
    const task = (async()=>{
      const stored = await sidecar("/api/topics/index-cache?keyword="+encodeURIComponent(keyword));
      const data = stored ?? await cachedFind(keyword);
      return sidecar("/api/topics",{...data,request_id:requestId});
    })().finally(()=>submitting.delete(requestId));
    submitting.set(requestId,{keyword,task});
    return task;
  }
  return {submit,find:cachedFind};
}

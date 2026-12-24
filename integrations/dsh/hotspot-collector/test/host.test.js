import assert from "node:assert/strict";
import test from "node:test";
import {apply, fastEvidence, makeHandler, mapService, topicBrief} from "../lib/index.js";
import {douyinCandidate, makeTopicSearch} from "../lib/topic-search.js";

function response() {
  return {
    setHeader(key, value) { this.headers = {...this.headers,[key]:value}; },
    writeHead(status, headers) { this.status = status; this.headers = {...this.headers,...headers}; },
    end(raw) { this.body = JSON.parse(raw); }
  };
}

test("host registers the shared discovery and evidence tools and cleans up the panel", () => {
  const definitions = new Map();
  let route;
  let cleanup;
  apply({
    tools: {register(definition) { definitions.set(definition.name, definition); }},
    effect(register) { cleanup = register(); },
    webServer: {register(value) { route = value; return () => {route = null;}; }}
  });
  assert.deepEqual([...definitions.keys()].sort(), ["hotspot_budget","hotspot_collect","hotspot_dcloud","hotspot_evidence","hotspot_find","hotspot_help","hotspot_leads","hotspot_problem_batch","hotspot_problem_suggest","hotspot_radar_collect","hotspot_radar_publish","hotspot_radar_read","hotspot_runs","hotspot_search","hotspot_source_read","hotspot_source_search","hotspot_topic_read","hotspot_topic_search","hotspot_v2ex","huashu_help","huashu_prepare","huashu_sticker_feedback","huashu_sticker_import","huashu_sticker_learn","huashu_sticker_search","huashu_sticker_trends","huashu_trends"]);
  assert.equal(route.path, "/api/hotspot-collector");
  assert.deepEqual(definitions.get("hotspot_find").parameters.required, ["keyword"]);
  const search = definitions.get("hotspot_topic_search");
  const value = {topic_id:"topic_one",state:"ok",summary:{selected:2},works:["omit"],evidence:["omit"]};
  const rendered = JSON.parse(search.output.render({},value)[0].text);
  assert.equal(rendered.topic_id,value.topic_id);
  assert.deepEqual(rendered.summary,value.summary);
  assert.match(rendered.next,/hotspot_topic_read/);
  assert.equal(rendered.evidence,undefined);
  assert.equal(rendered.works,undefined);
  cleanup();
  assert.equal(route, null);
});

test("Harness can discover and call help for every registered tool without any upstream service", async t => {
  const fetch = t.mock.method(globalThis, "fetch", () => assert.fail("local help reached the network"));
  const definitions = new Map();
  const tools = {register(definition) { definitions.set(definition.name, definition); }, get() { assert.fail("no host root"); }};
  apply({tools, effect() {}, get() { assert.fail("help reached a host service"); }});
  const help = definitions.get("hotspot_help");
  assert.ok(help);
  const overview = await help.execute({});
  const names = [...definitions.keys()].filter(name => name !== help.name);
  assert.deepEqual(overview.tools.slice().sort(), names.slice().sort());
  assert.ok(overview.workflows.length);
  assert.equal(overview.workflows[0].id, "platform-opportunities");
  assert.ok(Array.isArray(overview.workflows[0].cards));
  assert.match(overview.workflows[0].steps.join(" "), /官方公告/);
  for (const name of names) {
    const definition = definitions.get(name);
    const detail = await help.execute({tool:name});
    assert.deepEqual(detail.parameters, definition.parameters);
    assert.ok(detail.effect && detail.next && detail.summary);
    for (const key of definition.parameters.required) assert.ok(Object.hasOwn(detail.example,key), name + " example lacks " + key);
    for (const key of Object.keys(detail.example)) assert.ok(Object.hasOwn(definition.parameters.properties,key), name + " example has unknown key " + key);
    assert.match(definition.description, /hotspot_help/);
  }
  const invalid = await help.execute({tool:"constructor"});
  assert.deepEqual(invalid.tools,overview.tools);
  assert.ok(invalid.error);
  const info = {works:[]};
  const result = definitions.get("hotspot_find").output.render({},info);
  assert.deepEqual(JSON.parse(result[0].text), info);
  assert.match(result[1].text, /hotspot_help.*hotspot_find/);
  await assert.rejects(definitions.get("hotspot_evidence").execute({run_id:"bad/id"}), /hotspot_help.*hotspot_evidence/);
  assert.equal(fetch.mock.callCount(), 0);
});

test("rc.5 requires a live owner peer and still enforces legacy rejection, origin and cost checks", async t => {
  const unexpected = () => assert.fail("no tool, service or network expected");
  t.mock.method(globalThis, "fetch", unexpected);
  const app = makeHandler(() => ({}), unexpected);
  const request = {method:"GET", url:"/api/hotspot-collector/api/usage"};
  const live = {principal:{kind:"owner"}, signal:new AbortController().signal};
  for (const [peer, status] of [
    [undefined,503], [null,503], [{},401], [{principal:live.principal,signal:{}},401],
    [{...live,signal:AbortSignal.abort()},401], [{signal:live.signal},403],
    [{...live,principal:{kind:"guest"}},403], [live,200]
  ]) {
    const res = response();
    await app({...request, peer:live}, res, peer);
    assert.equal(res.status, status);
  }
  for (const denial of [401,403]) {
    const res = response();
    await makeHandler(() => ({requestRejection:() => denial}), unexpected)(request, res, live);
    assert.equal(res.status, denial);
  }
  for (const [site,status] of [["cross-site",403],["same-origin",428]]) {
    const res = response();
    await app({method:"POST",url:"/api/hotspot-collector/api/topic-search",
      headers:{"sec-fetch-site":site,"content-type":"application/json"},
      async *[Symbol.asyncIterator]() { yield Buffer.from("{}"); }}, res, live);
    assert.equal(res.status, status);
  }
  const controller = new AbortController();
  const aborted = response();
  await app({method:"POST",url:"/api/hotspot-collector/api/topic-search",
    headers:{"content-type":"application/json","x-hotspot-cost":"confirmed"},
    async *[Symbol.asyncIterator]() { yield Buffer.from("{}"); controller.abort(); }},
    aborted, {...live,signal:controller.signal});
  assert.equal(aborted.status,401);
});

test("panel and help share plugin registrations without a root or with only PTC run_code visible", async t => {
  const fetch = t.mock.method(globalThis, "fetch", () => assert.fail("unexpected network access"));
  for (const mode of ["no-root","ptc"]) {
    const definitions = new Map();
    const cleanups = [];
    let route;
    const get = t.mock.fn(name => {
      if (mode === "no-root") throw Error("ToolRegistryUnavailableError");
      if (name === "run_code") return {name};
    });
    apply({
      tools:{register(definition) { definitions.set(definition.name, definition); }, get},
      effect(fn) { cleanups.push(fn()); },
      get(name) { assert.equal(name, "connection"); return {}; },
      webServer:{register(value) { route = value; return () => {route = null;}; }}
    });
    try {
      assert.equal(route.auth ?? "required", "required");
      const peer = {principal:{kind:"owner"},signal:new AbortController().signal};
      const help = definitions.get("hotspot_help");
      for (const [name,path,args] of [
        ["hotspot_evidence","runs/sample_01",{run_id:"sample_01"}],
        ["huashu_trends","writing/trends?days=3&lane=needs",{days:3,lane:"needs"}]
      ]) {
        const definition = definitions.get(name);
        assert.deepEqual((await help.execute({tool:name})).parameters, definition.parameters);
        const mock = t.mock.method(definition, "execute", async input => ({name,input}));
        const res = response();
        await route.handler({method:"GET",url:"/api/hotspot-collector/api/"+path}, res, peer);
        assert.equal(res.status,200);
        assert.deepEqual(res.body,{name,input:args});
        assert.equal(mock.mock.callCount(),1);
        mock.mock.restore();
      }
      assert.ok((await help.execute({tool:"run_code"})).error);
      const denied = response();
      await route.handler({method:"GET",url:"/api/hotspot-collector/api/run_code"}, denied, peer);
      assert.equal(denied.status,404);
      assert.equal(get.mock.callCount(),0);
    } finally {
      for (const cleanup of cleanups.reverse()) cleanup?.();
    }
  }
  assert.equal(fetch.mock.callCount(),0);
});

test("authenticated usage route serves the packaged guide without a sidecar or tool dispatch",async t=>{
  const fetch = t.mock.method(globalThis, "fetch", () => assert.fail("usage reached the network"));
  const url = "/api/hotspot-collector/api/usage";
  for (const [method,rejection,status] of [["GET",undefined,200],["POST",undefined,404],["GET",401,401]]) {
    const res = response();
    const app = makeHandler(() => ({requestRejection:() => rejection}),() => assert.fail("usage executed a tool"));
    await app({method,url},res);
    assert.equal(res.status,status);
    if (status === 200) {
      assert.ok(res.body.tools.hotspot_find.example.keyword);
      assert.ok(res.body.workflows.length);
    }
    if (rejection === undefined) assert.equal(res.headers.link,'</api/hotspot-collector/api/usage>; rel="help"');
  }
  assert.equal(fetch.mock.callCount(), 0);
});

test("only map routes reach a service explicitly running on the trial database", async t => {
  const visited = [];
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    visited.push([url, opts?.method]);
    const data = url.endsWith("/health")
      ? {ok:true,service:"hotspot-collector",version:1,capabilities:{problem_map:url.includes(":18792")},problem_map_preview:url.includes(":18792")}
      : {issues:[]};
    return new Response(JSON.stringify(data), {headers:{"content-type":"application/json"}});
  });
  const handler = makeHandler(() => ({requestRejection() {}}), () => new Map(), () => mapService({path:"preview database already running",port:18792}));
  const accepted = response();
  await handler({method:"GET",url:"/api/hotspot-collector/api/problems?window=7d"}, accepted);
  assert.equal(accepted.status, 200);
  assert.deepEqual(visited.map(([url]) => url), ["http://127.0.0.1:18792/api/health", "http://127.0.0.1:18792/api/problems?window=7d"]);
  const denied = response();
  await handler({method:"GET",url:"/api/hotspot-collector/api/problems/unexpected/path"}, denied);
  assert.equal(denied.status, 404);
  assert.equal(visited.length, 2);
  visited.length = 0;
  assert.equal(await mapService(null), "http://127.0.0.1:18791");
  assert.deepEqual(visited.map(([url]) => url), ["http://127.0.0.1:18791/api/health"]);
});

test("model brief rotates between works, retains replies with context, and caps evidence at five",()=>{
  const a="https://www.douyin.com/note/1000000000000000101";
  const b="https://www.douyin.com/note/1000000000000000102";
  const first=Array.from({length:8},(_,i)=>({url:a,text:"原评"+i,comment_id:"a"+i,run_id:"omit"}));
  const reply={url:b,text:"换个电脑就行了",comment_id:"b",parent_text:"上传后闪退怎么办"};
  const seed={topic_id:"topic_demo",keyword:"报名",state:"ok",summary:{root_comments:9},
    provider:"dsh_web_search",works:[{url:a},{url:b}],evidence:[...first,reply]};
  const brief=topicBrief(seed);
  assert.equal(brief.evidence.length,5);
  assert.deepEqual(brief.evidence.map(row=>row.comment_id),["a0","b","a1","a2","a3"]);
  assert.deepEqual(brief.evidence[1],reply);
  assert.equal(brief.works,undefined);
  assert.equal(brief.evidence[0].run_id,undefined);
  assert.equal(brief.provider,seed.provider);
  assert.deepEqual(topicBrief({...seed,evidence:[]}).evidence,[]);
});

test("external comment sampling uses the active map copy and only named operations", async t => {
  const calls = [];
  t.mock.method(globalThis,"fetch", async (url, opts) => {
    calls.push([url,opts.method,JSON.parse(opts.body)]);
    return Response.json({status:"ok",comments_read:2});
  });
  const handler = makeHandler(()=>({requestRejection(){}}),()=>new Map(),async()=>"http://127.0.0.1:18795");
  const payload = {request_id:"one",post_id:"p1"};
  const request = (path) => ({method:"POST",url:"/api/hotspot-collector/api/problems/sources/"+path,
    headers:{"host":"local.test","origin":"http://local.test","content-type":"application/json"},
    async *[Symbol.asyncIterator](){yield Buffer.from(JSON.stringify(payload));}});
  const receipt = response();
  await handler(request("qqchannel/read"),receipt);
  assert.equal(receipt.status,200);
  assert.deepEqual(calls,[["http://127.0.0.1:18795/api/problems/sources/qqchannel/read","POST",payload]]);
  const invalid = response();
  await handler(request("qqchannel/publish"),invalid);
  assert.equal(invalid.status,404);
  assert.equal(calls.length,1);
});

test("public-index discovery reads structured sources only, normalizes and reuses the search",async()=>{
  const url="https://www.douyin.com/video/1000000000000000201";
  assert.equal(douyinCandidate({url:url.replace("/video/","/shipin/")}),null);
  assert.equal(douyinCandidate({url:url.replace(".com/",".com.evil.test/")}),null);
  const receipts=new Map();
  let searches=0,saves=0;
  const service=makeTopicSearch(()=>({search:async({query})=>{
    searches++;
    return {sources:[{url:url+"?tracking=1",title:query}, {url:"https://example.com",snippet:url}],
      content:"https://www.douyin.com/video/1111111111111111"};
  }}),async(path,payload)=>{
    if(!payload)return receipts.get(path.split("/").at(-1));
    saves++;
    if (payload.request_id === "test2") {assert.equal(payload.query_count,0);assert.equal(payload.cache_hit,true);}
    assert.equal(payload.provider,"dsh_web_search");assert.equal(payload.candidates.length,1);
    assert.equal(payload.source_count,4);assert.equal(payload.candidates[0].url,url);
    const result={topic_id:"topic1",keyword:payload.keyword};
    receipts.set(payload.request_id,result);return result;
  });
  const input={keyword:"手机证件照",request_id:"test1"};
  const [a,b]=await Promise.all([service.submit(input),service.submit(input)]);
  assert.deepEqual(a,b);assert.equal(searches,2);assert.equal(saves,1);
  await service.submit(input);assert.equal(searches,2);assert.equal(saves,1);
  await service.submit({...input,request_id:"test2"});assert.equal(searches,2);assert.equal(saves,2);
  await assert.rejects(service.submit({...input,keyword:"其他"}),e=>e.status===409);
});

test("the authenticated panel reads a run through the registered evidence tool", async () => {
  const res = response();
  let invoked;
  const registry = {get(name) {return {async execute(args) {invoked = [name,args]; return {run:{run_id:"real_123"}};}};}};
  const app = makeHandler(()=>({requestRejection() {}}),()=>registry);
  await app({method:"GET", url:"/api/hotspot-collector/api/runs/real_123"}, res);
  assert.deepEqual(invoked, ["hotspot_evidence",{run_id:"real_123"}]);
  assert.equal(res.headers["x-dsh-tool"], "hotspot_evidence");
  assert.equal(res.body.run.run_id, "real_123");
});

test("five direct works in the first result avoid a second provider call", async () => {
  let queries=0;
  const hits=Array.from({length:5},(_,i)=>({url:"https://www.douyin.com/video/100000000000000020"+i}));
  const search=makeTopicSearch(()=>({search:async()=>{queries++;return {sources:hits};}}),async()=>null);
  const result=await search.find("上传失败");
  assert.equal(result.query_count,1);
  assert.equal(result.source_count,5);
  assert.equal(result.candidates.length,5);
  assert.equal(queries,1);
  assert.equal(douyinCandidate({url:"https://www.douyin.com/jingxuan?modal_id=1000000000000000201"}).url,
    "https://www.douyin.com/video/1000000000000000201");
});

test("a fresh host reuses the persisted index without another search", async () => {
  const keyword = "报名证件照";
  const requestId = "new-research";
  const paths = [];
  const cached = {keyword, provider:"dsh_web_search", query_count:0, cache_hit:true,
    queries:["previous query"], source_count:1,
    candidates:[{url:"https://www.douyin.com/note/1000000000000000201"}]};
  const search = makeTopicSearch(() => assert.fail("cache hit reached search provider"), async (path, payload) => {
    paths.push(path);
    if (path.includes("/by-request/")) return null;
    if (path.includes("/index-cache?")) return cached;
    assert.deepEqual(payload, {...cached,request_id:requestId});
    return {topic_id:"new-topic"};
  }, {now:()=>Date.parse("2026-12-05T16:05:00Z")});
  assert.deepEqual(await search.submit({keyword,request_id:requestId}), {topic_id:"new-topic"});
  assert.deepEqual(paths, ["/api/topics/by-request/"+requestId,
    "/api/topics/index-cache?keyword="+encodeURIComponent(keyword)+"&day=2026-12-06", "/api/topics"]);
});

test("the same-origin find tool preserves URL-encoded keyword text", async () => {
  const res = response();
  let received;
  const registry = {get(name) {assert.equal(name, "hotspot_find");return {execute(args) {received = args;return {works:[]};}};}};
  const app = makeHandler(()=>({requestRejection() {}}),()=>registry);
  await app({method:"GET", url:"/api/hotspot-collector/api/discover?q=%E7%85%A7%E7%89%87%3F&limit=5"},res);
  assert.deepEqual(received, {keyword:"照片?",limit:"5"});
  assert.equal(res.status, 200);
});

test("the native topic route delegates to the registered research tool and returns its receipt",async()=>{
  const args={keyword:"证件照大小",request_id:"desktop:run.1"};
  let called;
  const registry={get(name){assert.equal(name,"hotspot_topic_search");return {execute(data) {
    called=data;return {topic_id:"topic_one",state:"running"};
  }};}};
  const req={method:"POST",url:"/api/hotspot-collector/api/topic-search",
    headers:{"x-hotspot-cost":"confirmed","content-type":"application/json","sec-fetch-site":"same-origin"},
    async *[Symbol.asyncIterator](){yield Buffer.from(JSON.stringify(args));}};
  const res=response();
  await makeHandler(()=>({requestRejection(){}}),()=>registry)(req,res);
  assert.deepEqual(called,{...args,allow_paid:true});assert.equal(res.status,202);
  assert.equal(res.headers["x-dsh-tool"],"hotspot_topic_search");assert.equal(res.body.topic_id,"topic_one");
});

test("Fast review can only start with an authenticated manual POST to the panel",async()=>{
  let calls = 0;
  const handler = makeHandler(()=>({requestRejection(){}}),()=>assert.fail("the model must not be registered as an automatic tool"),
    undefined,async args=>{ calls++; assert.deepEqual(args,{topic_id:"topic_demo"}); return {state:"done",text:"一个已尝试的办法"}; },
    ()=>({verified:true,reason:""}));
  function request(method,site,content) {
    return {method,url:"/api/hotspot-collector/api/fast-review",
      headers:{"x-hotspot-cost":"confirmed","sec-fetch-site":site,"content-type":"application/json"},
      async *[Symbol.asyncIterator](){ yield Buffer.from(content); }};
  }
  for (const [method,site,body,status] of [["GET","same-origin","",404],["POST","cross-site","{}",403],
    ["POST","same-origin","{",422],["POST","same-origin",'{"topic_id":"topic_demo"}',200]]) {
    const res=response(); await handler(request(method,site,body),res); assert.equal(res.status,status);
  }
  assert.equal(calls,1);
  const status = response();
  await handler({method:"GET",url:"/api/hotspot-collector/api/fast-review/status"},status);
  assert.equal(status.status,200);
  assert.equal(typeof status.body.offPeak,"boolean");
  assert.equal(status.body.routeVerified,true);
  assert.equal(status.body.routeReason,"");
  assert.deepEqual([status.body.model,status.body.manual,calls],["deepseek-flash",true,1]);
});

test("Fast review uses saved evidence with parent context for a finished work or topic",async()=>{
  const url="https://www.douyin.com/note/1000000000000000102";
  const parent={comment_id:"c1",text:"上传后闪退怎么办"}, reply={comment_id:"c2",parent_id:"c1",text:"换台电脑好了"};
  let state="ok";
  const fromDisk=async path=>{
    if (path==="/api/topics/topic_demo") return {state,evidence:[{url,...reply,parent_text:parent.text}]};
    assert.equal(path,"/api/runs/hot_demo");
    return {run:{state},discovery:{works:[{url,comments:[parent,reply]}]}};
  };
  for (const args of [{topic_id:"topic_demo"},{run_id:"hot_demo"}]) {
    const evidence=await fastEvidence(args,fromDisk);
    assert.ok(evidence.some(e=>e.url===url && e.text===reply.text && e.parent_text===parent.text));
  }
  state="running";
  assert.deepEqual(await fastEvidence({run_id:"hot_demo"},fromDisk),[]);
});

test("unknown paths, missing host identity and cross-site writes stop before any upstream call", async () => {
  for (const [req,guard,status] of [
    [{method:"GET",url:"/api/hotspot-collector/api/admin"}, {requestRejection() {}},404],
    [{method:"GET",url:"/api/hotspot-collector/"},undefined,503],
    [{method:"GET",url:"/api/hotspot-collector/"},{requestRejection() {return 401;}},401],
    [{method:"POST",url:"/api/hotspot-collector/api/runs",headers:{"sec-fetch-site":"cross-site"}},{requestRejection() {}},403],
    [{method:"POST",url:"/api/hotspot-collector/api/topic-search",headers:{"sec-fetch-site":"cross-site"}},{requestRejection() {}},403],
    [{method:"POST",url:"/api/hotspot-collector/api/sources/dcloud/refresh",headers:{"sec-fetch-site":"cross-site"}},{requestRejection() {}},403],
    [{method:"POST",url:"/api/hotspot-collector/api/sources/v2ex/refresh",headers:{"sec-fetch-site":"cross-site"}},{requestRejection() {}},403],
    [{method:"POST",url:"/api/hotspot-collector/api/sources/arbitrary/refresh",headers:{}},{requestRejection() {}},404]
  ]) {
    const res = response();
    await makeHandler(()=>guard,()=>assert.fail())(req,res);
    assert.equal(res.status, status);
  }
});

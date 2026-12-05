import test from "node:test";
import assert from "node:assert/strict";
import {makeFastCompletion, fastRouteVerified, fastRouteStatus} from "../lib/fast-provider.js";

const provider = "deepseek-official", model = "deepseek-flash", ns = "llm-deepseek-api-key";
const input = {
  messages: [{role:"system", content:"按证据回答"}, {role:"user", content:"报名卡在哪里？"}],
  maxTokens: 300, checkWindow: () => true
};
function host(route = provider, section = route === "deepseek-account" ? "llm-deepseek-account" : ns) {
  const calls = [], routes = [{provider:route, settingsNs:section, settingsPath:[]}];
  const config = {}, models = [{provider:route, id:model}];
  const services = {
    agentDefaultModel:{currentSelection:() => ({provider:route,model})},
    llm: {
      listConfigurableProviders: () => routes,
      listModels: async () => models,
      prepareCall: async (config) => ({
        config,
        async *stream(request) {
          calls.push(request);
          yield {type:"block-end", index:0, block:{type:"text", text:"需要替换旧材料"}};
          yield {type:"finish", reason:{kind:"stop"}};
        }
      }),
    },
    settings:{describe(options) { assert.deepEqual(options,{redactSecrets:true}); return [{ns:section, value:config}]; }},
    launchEnvironment:{get:key => { assert.equal(key,"DEEPSEEK_BASE_URL"); return undefined; }}
  };
  return {ctx:{get:key => services[key]}, services, config, models, calls, routes};
}
test("uses one prepared official Flash call with no tools, thinking or additional turns", async () => {
  const h = host();
  assert.equal(await makeFastCompletion(h.ctx)(input),"需要替换旧材料");
  assert.equal(h.calls.length, 1);
  const call = h.calls[0];
  assert.equal(call.provider, provider);
  assert.equal(call.model, model);
  assert.equal(call.maxTokens, 300);
  assert.equal(call.reasoningEffort, "off");
  assert.equal(call.system, input.messages[0].content);
  assert.deepEqual(call.messages,[{role:"user",content:[{type:"text",text:input.messages[1].content}]}]);
  assert.deepEqual(call.tools ?? [], []);
});
test("uses the signed-in official account without requesting an API key", async () => {
  const h = host("deepseek-account");
  assert.equal(await makeFastCompletion(h.ctx)(input),"需要替换旧材料");
  assert.equal(h.calls[0].provider, "deepseek-account");
});
test("accepts the llm-deepseek entry ID used by the shipped desktop and SDK profiles", async () => {
  const h = host(provider,"llm-deepseek");
  assert.equal(fastRouteVerified(h.ctx),true);
  assert.equal(await makeFastCompletion(h.ctx)(input),"需要替换旧材料");
  assert.equal(h.calls.length,1);
  h.config.baseURL = "https://proxy.invalid/anthropic";
  assert.equal(fastRouteVerified(h.ctx),false);
});
test("local route check is synchronous and does not request accounts, model catalog or completion", () => {
  const h = host();
  h.services.llm.listModels = h.services.llm.prepareCall = () => assert.fail("network side effect");
  assert.equal(fastRouteVerified(h.ctx), true);
  h.config.baseURL = "https://example.org";
  assert.equal(fastRouteVerified(h.ctx), false);
  assert.equal(fastRouteVerified({get() { throw new Error("service unavailable"); }}), false);
});
test("local route diagnostics distinguish setup failures without serializing configuration or exceptions", () => {
  const cases = [
    [h => {delete h.services.llm;}, /模型服务/],
    [h => {delete h.services.agentDefaultModel;}, /默认模型服务/],
    [h => {h.services.agentDefaultModel.currentSelection = () => ({});}, /尚未取得/],
    [h => {h.services.agentDefaultModel.currentSelection = () => ({provider:"private-routing-name"});}, /所选通道/],
    [h => {h.routes.length = 0;}, /未登记/],
    [h => {h.routes[0].settingsNs = "private-routing-name";}, /设置来源/],
    [h => {delete h.services.settings;}, /设置服务/],
    [h => {h.services.settings.describe = () => [];}, /未注册/],
    [h => {h.services.settings.describe = () => {throw Error("private-routing-name");};}, /读取/],
    [h => {h.config.baseURL = "https://private-routing-name.example/";}, /地址/],
  ];
  for (const [alter, reason] of cases) {
    const h = host(); alter(h);
    const result = fastRouteStatus(h.ctx);
    assert.equal(result.verified,false);
    assert.match(result.reason,reason);
    assert.doesNotMatch(JSON.stringify(result),/private-routing-name/);
  }
  assert.equal(fastRouteStatus(host().ctx).verified,true);
});
test("skips unknown tariff, endpoint overrides, missing Flash and unavailable host services", async () => {
  for (const alter of [
    h => { h.routes[0].provider = "deepseek-account"; },
    h => { h.services.agentDefaultModel.currentSelection = () => ({provider:"some-proxy", model}); },
    h => { h.config.baseURL = "https://gateway.example/anthropic"; },
    h => { h.services.launchEnvironment.get = () => ({value:"https://gateway.example/anthropic"}); },
    h => { h.models[0].id = "deepseek-v4-pro"; },
    h => { h.services.settings = undefined; },
    h => { h.services.llm = undefined; },
  ]) {
    const h = host(); alter(h);
    assert.equal((await makeFastCompletion(h.ctx)(input)).state, "skipped");
    assert.equal(h.calls.length, 0);
  }
});
test("checks the price after preparing the route and before dispatch", async () => {
  const h = host(); let offpeak = true;
  const prepare = h.services.llm.prepareCall;
  h.services.llm.prepareCall = async options => { offpeak = false; return prepare(options); };
  const result = await makeFastCompletion(h.ctx)({...input, checkWindow:() => offpeak});
  assert.deepEqual(result, {state:"skipped",reason:"已进入高峰时段，本次跳过。"});
  assert.equal(h.calls.length, 0);
});
test("rejects inflated output, partial responses and upstream errors without retrying or leaking diagnostics", async () => {
  let h = host();
  assert.equal((await makeFastCompletion(h.ctx)({...input, maxTokens:100000})).state, "skipped");
  assert.equal(h.calls.length, 0);
  for (const kind of ["max-tokens","error","aborted","tool-calls"]) {
    h = host(); let issued = 0;
    h.services.llm.prepareCall = async config => ({
      config,
      async *stream() { issued++; yield {type:"block-end",index:0,block:{type:"text",text:"partial"}}; yield {type:"finish",reason:{kind, failure:{message:"sensitive fake error"}}}; }
    });
    await assert.rejects(makeFastCompletion(h.ctx)(input), error => !error.message.includes("sensitive"));
    assert.equal(issued, 1);
  }
});

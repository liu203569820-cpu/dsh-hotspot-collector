const FLASH = "deepseek-flash";
const ROUTES = new Map([
  ["deepseek-account", ["llm-deepseek-account"]],
  // The base and minimal profiles mount the API-key package as llm-deepseek.
  ["deepseek-official", ["llm-deepseek", "llm-deepseek-api-key"]],
]);
const UNVERIFIED = "未确认 DSH 使用官方直连 Flash 平价通道，本次跳过。";
const PEAK = "已进入高峰时段，本次跳过。";
const skip = reason => ({state:"skipped", reason});

function inspectRoute(ctx) {
  const llm = ctx.get("llm");
  if (typeof llm?.listConfigurableProviders !== "function") return {reason:"DSH 模型服务尚不可用。"};
  const defaults = ctx.get("agentDefaultModel");
  if (typeof defaults?.currentSelection !== "function") return {reason:"DSH 默认模型服务尚不可用。"};
  const provider = defaults.currentSelection()?.provider;
  if (!provider) return {reason:"尚未取得 DSH 当前默认模型通道。"};
  const namespaces = ROUTES.get(provider);
  if (!namespaces) return {reason:"DSH 所选通道不在官方直连通道名单中。"};
  const entry = llm.listConfigurableProviders().find(row => row.provider === provider);
  if (!entry) return {reason:"所选模型通道尚未登记到 DSH 模型目录。"};
  if (!namespaces.includes(entry.settingsNs) || entry.settingsPath?.length !== 0) return {reason:"当前通道的设置来源尚未核实。"};
  const settings = ctx.get("settings");
  if (typeof settings?.describe !== "function") return {reason:"DSH 设置服务尚不可用。"};
  const config = settings.describe({redactSecrets:true}).find(row => row.ns === entry.settingsNs)?.value;
  if (!config || typeof config !== "object") return {reason:"DSH 官方模型通道的设置尚未注册。"};
  // Match the built-in Messages adapter's config → launch environment → default.
  const environment = ctx.get("launchEnvironment");
  const base = config.baseURL ?? (environment ? environment.get("DEEPSEEK_BASE_URL")?.value : process.env.DEEPSEEK_BASE_URL)
    ?? "https://api.deepseek.com/anthropic";
  return /^https:\/\/api\.deepseek\.com\/anthropic\/?$/.test(base)
    ? {provider,reason:"已核实 DSH 官方直连地址。"}
    : {reason:"DSH 当前模型地址未通过官方直连校验。"};
}

// No catalog lookup or credential check: this describes the local route only.
export function fastRouteStatus(ctx) {
  try {
    const {provider,reason} = inspectRoute(ctx);
    return {verified:Boolean(provider),reason};
  } catch {
    return {verified:false,reason:"读取 DSH 模型通道设置失败。"};
  }
}
export function fastRouteVerified(ctx) {
  return fastRouteStatus(ctx).verified;
}

export function makeFastCompletion(ctx) {
  return async ({messages, maxTokens, checkWindow, onUsage}) => {
    if (typeof checkWindow !== "function" || checkWindow() !== true) return skip(PEAK);
    if (!Number.isInteger(maxTokens) || maxTokens < 1 || maxTokens > 512) {
      return skip("未确认输出上限，本次跳过。");
    }
    if (!Array.isArray(messages) || !messages.length || messages.some(m =>
      !m || !["user","system"].includes(m.role) || typeof m.content !== "string")) {
      return skip("缺少可供分析的文本。");
    }
    const userMessages = messages.filter(m => m.role === "user")
      .map(m => ({role:"user", content:[{type:"text", text:m.content}]}));
    if (!userMessages.length) return skip("缺少可供分析的文本。");
    const system = messages.filter(m => m.role === "system").map(m => m.content).join("\n\n");
    let prepared;
    const signal = AbortSignal.timeout(30000);
    try {
      const llm = ctx.get("llm");
      const provider = inspectRoute(ctx).provider;
      if (!provider) return skip(UNVERIFIED);
      const available = await llm.listModels(provider);
      if (!available.some(m => m.provider === provider && m.id === FLASH)) {
        return skip("当前 DSH 账号或 API 通道没有可用的官方 Flash 模型。");
      }
      if (inspectRoute(ctx).provider !== provider) return skip(UNVERIFIED);
      if (checkWindow() !== true) return skip(PEAK);
      prepared = await llm.prepareCall({provider,model:FLASH,reasoningEffort:"off",maxTokens}, signal);
      if (prepared.config.provider !== provider || prepared.config.model !== FLASH ||
          prepared.config.reasoningEffort !== "off" || prepared.config.maxTokens !== maxTokens ||
          inspectRoute(ctx).provider !== provider || signal.aborted) return skip(UNVERIFIED);
    } catch {
      return skip("DSH 尚未就绪，未能核实官方模型与计费通道。");
    }
    if (checkWindow() !== true) return skip(PEAK);
    try {
      // A single prepared SDK call, outside the Agent loop (no tools or retry turns).
      const options = {...prepared.config, system, messages:userMessages, signal};
      const blocks = [];
      let complete = false;
      let usage;
      for await (const chunk of prepared.stream(options)) {
        if (chunk.type === "usage") usage = chunk.usage;
        if (chunk.type === "block-end" && chunk.block.type === "text") blocks.push(chunk.block.text);
        if (chunk.type === "finish") complete = chunk.reason.kind === "stop";
      }
      if (usage && typeof onUsage === "function") {
        try { onUsage(usage); } catch { /* 记账回调失败不影响主流程 */ }
      }
      const output = blocks.join("").trim();
      if (complete && output) return output;
    } catch { /* Provider diagnostics can contain the source text or request details. */ }
    throw new Error("DSH 未返回完整分析，本次不会重试。");
  };
}

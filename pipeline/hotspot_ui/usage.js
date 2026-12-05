(() => {
  "use strict";
  const entry = document.querySelector(".usage-entry");
  const dialog = document.createElement("dialog");
  dialog.className = "usage-dialog";
  dialog.setAttribute("aria-labelledby", "usage-title");
  // The template is static. All guide content, including examples, is inserted as text.
  dialog.innerHTML = `
    <header class="usage-header">
      <h2 id="usage-title" tabindex="-1">使用方法</h2>
      <button type="button" class="button secondary" data-close>关闭</button>
    </header>
    <div class="usage-body">
      <div role="status" aria-live="polite" class="usage-status"></div>
      <button type="button" class="button secondary" data-retry hidden>重试</button>
      <div class="usage-content" hidden>
        <p data-start></p>
        <section><h3>操作流程</h3><div data-flows></div></section>
        <section><h3>调用工具</h3>
          <p>在 Harness 工具列表中调用 <code>hotspot_help({})</code> 获取概览，也可以直接读取<a href="./api/usage" target="_blank" rel="noopener">机器可读 JSON</a>。</p>
          <label>选择工具<select data-tools></select></label>
          <div class="usage-tool" aria-live="polite"></div>
        </section>
        <section><h3>调用约定</h3><ul data-rules></ul></section>
      </div>
    </div>`;
  document.body.append(dialog);
  const find = selector => dialog.querySelector(selector);
  const select = find("[data-tools]");
  const retry = find("[data-retry]");
  const status = find(".usage-status");
  let guide, loading = false;

  function node(tag, text) {
    const el = document.createElement(tag);
    el.textContent = text;
    return el;
  }

  function showTool() {
    const tool = guide.tools[select.value];
    const fields = node("dl", "");
    function field(label, value) {
      fields.append(node("dt", label), node("dd", value));
    }
    field("调用影响", tool.effect);
    if (tool.http) field("HTTP 接口", tool.http);
    field("下一步", tool.next);
    find(".usage-tool").replaceChildren(node("p", tool.summary), fields, node("h4", "参数示例"),
      node("pre", JSON.stringify(tool.example, null, 2)));
  }

  async function load() {
    if (guide || loading) return;
    loading = true;
    status.textContent = "正在读取使用方法…";
    retry.hidden = true;
    try {
      const response = await fetch("./api/usage", {cache: "no-store", signal: AbortSignal.timeout(10000)});
      if (!response.ok) throw Error();
      const data = await response.json();
      const tools = Object.keys(data.tools);
      if (!tools.length || !Array.isArray(data.workflows) || !Array.isArray(data.rules)) throw Error();
      const flows = data.workflows.map(flow => {
        const details = document.createElement("details");
        const steps = document.createElement("ol");
        steps.append(...flow.steps.map(step => node("li", step)));
        details.append(node("summary", flow.title), steps);
        return details;
      });
      find("[data-start]").textContent = data.start;
      find("[data-flows]").replaceChildren(...flows);
      find("[data-rules]").replaceChildren(...data.rules.map(rule => node("li", rule)));
      select.replaceChildren(...tools.map(name => new Option(name, name)));
      select.value = tools.includes("hotspot_find") ? "hotspot_find" : tools[0];
      guide = data;
      showTool();
      find(".usage-content").hidden = false;
      status.textContent = "";
    } catch {
      guide = undefined;
      status.textContent = "使用方法暂未载入，请重试。";
      retry.hidden = false;
    } finally {
      loading = false;
    }
  }

  function openGuide() {
    dialog.showModal();
    find("#usage-title").focus();
    load();
  }
  entry.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openGuide();
  });
  select.addEventListener("change", showTool);
  find("[data-close]").addEventListener("click", () => dialog.close());
  retry.addEventListener("click", load);
  if (location.hash === "#usage") openGuide();
})();

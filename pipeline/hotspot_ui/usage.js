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

  let pendingGuide;
  function readGuide() {
    if (!pendingGuide) {
      pendingGuide = fetch("./api/usage", {cache: "no-store", signal: AbortSignal.timeout(10000)})
        .then(response => {
          if (!response.ok) throw Error();
          return response.json();
        }).finally(() => { pendingGuide = null; });
    }
    return pendingGuide;
  }

  // The homepage and hotspot_help read the same public snapshot. No collection is started.
  const opportunities = document.getElementById("opportunities");
  if (opportunities) {
    const part = key => opportunities.querySelector("#opp-" + key);
    const pick = part("pick"), next = part("next"), checked = part("checked");
    const list = part("list"), more = part("toggle"), reload = part("reload");
    const filters = part("filters");
    const today = () => new Intl.DateTimeFormat("sv-SE", {timeZone:"Asia/Shanghai"}).format(new Date());
    const short = iso => Number(iso.slice(5,7)) + " 月 " + Number(iso.slice(8)) + " 日";
    const days = (a,b) => (Date.parse(a) - Date.parse(b)) / 86400000;
    let rows = [], fetched = 0, renderedDay = "", last = "", selected = "all";

    function expand(open) {
      more.setAttribute("aria-expanded", String(open));
      more.textContent = open ? "收起清单" : "展开 " + rows.length + " 项";
      list.hidden = !open;
    }
    more.addEventListener("click", () => expand(list.hidden));

    function row(card) {
      const el = node("article", "");
      el.className = "opp-row";
      const info = node("div", ""), title = node("h3", card.title);
      const waiting = card.pending;
      const label = node("span", waiting && card.window !== "预告" ? "待核 · " + card.label : card.label);
      label.className = "badge " + (waiting || card.left <= 4 ? "warn" : "good");
      const source = node("span", card.channel.name);
      source.className = "opp-source";
      title.prepend(source, label);
      const idea = node("p", card.idea);
      idea.className = "opp-idea";
      info.append(title, idea, node("p", card.benefit + "。 " + card.requirement));
      const actions = node("div", "");
      actions.className = "opp-actions";
      const link = node("a", card.report ? "查看报道 ↗" : "查看原文 ↗");
      link.href = card.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      actions.append(link);
      if (!waiting) {
        const copy = node("button", "复制选题");
        copy.type = "button";
        copy.addEventListener("click", async () => {
          if (today() !== renderedDay) return refreshCards();
          const brief = [card.channel.name + " · " + card.title + "（" + card.window + "）", card.idea,
            card.benefit, card.requirement, card.url, "先复核原文、日期与资格，仅作策划。"].join("\n");
          try {
            await navigator.clipboard.writeText(brief);
            copy.textContent = "已复制";
            setTimeout(() => { copy.textContent = "复制选题"; }, 1800);
          } catch {
            const text = el.querySelector("textarea") || document.createElement("textarea");
            text.readOnly = true;
            text.rows = 4;
            text.setAttribute("aria-label","选题摘要，按 Ctrl+C 复制");
            text.value = brief;
            el.append(text);
            text.select();
            copy.textContent = "请手动复制";
          }
        });
        actions.append(copy);
      }
      el.append(info, actions);
      return el;
    }

    function render(snapshot) {
      const day = today();
      const channels = new Map();
      for (const p of snapshot.platforms) {
        const age = days(day, p.checked);
        const stale = !Number.isInteger(age) || age < 0 || age > 4;
        channels.set(p.id, {...p, stale, pending: stale || p.state !== "公开" || p.needs_recheck});
      }
      // A new installation has no operator-curated campaigns.
      opportunities.hidden = !channels.size && !snapshot.cards.length;
      if (opportunities.hidden) return;
      if (!channels.size) throw Error();
      if (!channels.has(selected)) selected = "all";
      const all = snapshot.cards.flatMap(card => {
        const channel = channels.get(card.platform);
        if (!channel || channel.state === "离线") return [];
        if (!/^https:\/\/(?:[\w-]+\.)*(?:douyin\.com|open-douyin\.com|trae\.cn|bilibili\.com|kuaishou\.com|toutiao\.com|weixin\.qq\.com|weixin\.com|news\.dayoo\.com|www\.ithome\.com)\//.test(card.url)) return [];
        const due = /^截止 (\d{4}-\d\d-\d\d)$/.exec(card.window)?.[1];
        if (!due && !["长期","预告","入口","规则"].includes(card.window)) return [];
        const left = due ? days(due,day) : Infinity;
        if (!(left >= 0)) return [];
        const label = !due ? card.window : left === 0 ? "今日截止，核对时刻" : short(due) + "截止";
        const pending = channel.pending || card.report || !["首选","备选"].includes(card.priority)
          || ["预告","入口"].includes(card.window);
        return [{...card,channel,left,label,pending}];
      }).sort((a,b) => Number(a.pending) - Number(b.pending));

      function select(id) {
        selected = id;
        for (const button of filters.children) button.setAttribute("aria-pressed",String(button.dataset.platform === id));
        const platform = channels.get(id);
        const offline = platform?.state === "离线";
        const stamp = platform ? platform.checked : snapshot.checked;
        checked.textContent = (offline ? "仅本地资料" : stamp ? stamp + (platform ? " 核对" : " 最近核对") : "待核对")
          + " · 本地清单";
        rows = platform ? all.filter(c => c.platform === id) : all;
        const active = rows.filter(c => !c.pending);
        const lead = active.find(c => c.priority === "首选") || active[0];
        const soon = active.filter(c => c.left < Infinity).sort((a,b) => a.left-b.left)[0];
        const summary = (heading, detail) => pick.replaceChildren(node("strong",heading),node("p",detail));
        if (offline) summary(platform.name + " · 仅离线选题",platform.hint);
        else if (platform?.stale) summary("清单待复核，暂不推荐","该平台的公告需重新核对。");
        else if (!platform && active.length) {
          const priority = active.filter(c => c.priority === "首选");
          const highlights = (priority.length ? priority : active).slice(0,3);
          summary("先核对首发和独家，再定发布顺序",
            highlights.map(c => c.title.replaceAll(" ","").startsWith(c.channel.name.replaceAll(" ",""))
              ? c.title : c.channel.name + " · " + c.title).join("　/　"));
        } else if (lead) summary(lead.idea,lead.title + " · " + lead.benefit + "。" + platform.hint);
        else if (platform) summary(platform.name + (platform.pending ? " · 待核实" : " · 暂无优先推荐"),platform.hint);
        else summary("暂无已核实的推荐，按原选题继续创作","请按平台查看核对情况。");
        next.hidden = !soon;
        if (soon) next.replaceChildren(node("strong",soon.channel.name + " · " + soon.label),node("p",soon.title));
        more.hidden = !rows.length;
        list.replaceChildren(...rows.map(row));
        expand(!list.hidden && !!rows.length);
      }
      function chip(id, name, amount) {
        const button = node("button", name);
        button.type = "button";
        button.dataset.platform = id;
        button.append(node("small", String(amount)));
        button.addEventListener("click", () => select(id));
        return button;
      }
      part("count").textContent = channels.size + " 个平台";
      filters.replaceChildren(chip("all","全部",all.length));
      for (const p of channels.values()) {
        const total = all.filter(c => c.platform === p.id).length;
        filters.append(chip(p.id,p.name,p.state === "离线" ? "离线" : p.pending ? (total || "") + " 待核" : total));
      }
      select(selected);
      renderedDay = day;
    }
    async function refreshCards() {
      if (reload.disabled) return;
      reload.disabled = true;
      try {
        const data = await readGuide();
        const snapshot = data.workflows.find(flow => flow.id === "platform-opportunities");
        const fingerprint = JSON.stringify(snapshot);
        if (!snapshot || !Array.isArray(snapshot.cards)) throw Error();
        if (fingerprint !== last || today() !== renderedDay) {
          render(snapshot);
          last = fingerprint;
          guide = undefined;
        }
        fetched = Date.now();
      } catch {
        checked.textContent = "本地清单读取失败";
        filters.replaceChildren();
        part("count").textContent = "平台清单";
        pick.replaceChildren(node("p", "请刷新重试，或检查插件的使用说明。"));
        next.hidden = more.hidden = list.hidden = true;
        list.replaceChildren();
        last = "";
        fetched = Date.now();
        renderedDay = today();
      } finally {
        reload.disabled = false;
      }
    }
    reload.addEventListener("click", refreshCards);
    const onReturn = () => {
      if (!document.hidden && (today() !== renderedDay || Date.now() - fetched > 600000)) refreshCards();
    };
    document.addEventListener("visibilitychange", onReturn);
    window.addEventListener("focus", onReturn);
    setInterval(onReturn, 60000);
    refreshCards();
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
      const data = await readGuide();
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

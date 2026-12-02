// Enhance the existing Karakeep search field and leave its navigation intact.
(() => {
  const field = "header input[cmdk-input]";
  let current;
  let lastURL = location.href;
  const initialQuery = new URL(location.href).searchParams.get("q");

  function isQuestion(query) {
    return query && !/^(?:is:|tag:|list:|https?:)/i.test(query) &&
      (/[\u3400-\u9fff?？]/.test(query) || query.split(/\s+/).length >= 3);
  }
  function node(tag, text) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    return el;
  }
  function clear() {
    if (!current) return;
    current.controller.abort();
    current.panel.remove();
    current = null;
  }
  function mount() {
    const main = document.querySelector("main");
    if (main && current && main.firstElementChild !== current.panel) {
      main.prepend(current.panel);
      main.scrollTop = 0;
    }
  }
  function addAnswer(container, result) {
    const body = node("p", (result.summary || result.answer).replace(/\*\*([^*]+)\*\*/g, "$1"));
    body.className = "nb-answer";
    container.append(body);
    if (Array.isArray(result.projects)) {
      for (const project of result.projects) {
        const item = node("div");
        item.className = "nb-project";
        const name = node("a", project.title);
        if (/^https?:\/\//i.test(project.url)) {
          name.href = project.url;
          name.target = "_blank";
          name.rel = "noopener noreferrer";
        }
        item.append(name, node("p", project.reason));
        container.append(item);
      }
      return;
    }
    const citations = [...result.answer.matchAll(/\[(\d+)\]/g)].map(m => Number(m[1]));
    result.sources.forEach((source, index) => {
      if (citations.length && !citations.includes(index + 1)) return;
      if (!/^https?:\/\//i.test(source.url)) return;
      const link = node("a", "[" + (index + 1) + "] " + source.title);
      link.href = source.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      container.append(link);
    });
  }
  async function start(query, retry = false) {
    if (!isQuestion(query)) return clear();
    if (!retry && current?.query === query) { mount(); return; }
    clear();
    const panel = node("section");
    panel.id = "notebook-answer";
    panel.setAttribute("aria-label", "Magpie 收藏问答");
    const controller = new AbortController();
    current = { query, panel, controller };
    const status = node("span", "已收到问题");
    status.setAttribute("role", "status");
    const head = node("div");
    head.className = "nb-head";
    head.append(node("strong", "Magpie"), status);
    const details = node("details");
    details.open = true;
    const summary = node("summary", "处理过程");
    const steps = node("ol");
    details.append(summary, steps);
    const content = node("div");
    const toggle = node("button", "显示普通搜索结果");
    toggle.className = "nb-native-toggle";
    toggle.setAttribute("aria-expanded", "false");
    toggle.onclick = () => {
      const visible = panel.toggleAttribute("data-show-native");
      toggle.textContent = visible ? "收起普通搜索结果" : "显示普通搜索结果";
      toggle.setAttribute("aria-expanded", String(visible));
    };
    panel.append(head, node("h2", query), details, content, toggle);
    mount();
    function onEvent(event) {
      if (event.step) {
        steps.append(node("li", event.step));
        status.textContent = event.step;
      }
      if (event.error) throw new Error(event.error);
      if (event.result) {
        addAnswer(content, event.result);
        status.textContent = "回答完成";
        details.open = false;
        panel.dataset.state = "done";
      }
    }
    try {
      if (query.length > 500) throw new Error("问题最多支持 500 个字。");
      const response = await fetch("/_notebook/answer", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query }), signal: controller.signal
      });
      if (!response.ok) throw new Error(response.status === 403
        ? "请登录收藏库后重试。" : "收藏服务暂时无法连接。");
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        pending += value;
        const lines = pending.split("\n");
        pending = lines.pop();
        for (const line of lines) if (line) onEvent(JSON.parse(line));
      }
      if (!panel.dataset.state) throw new Error("连接已中断。");
    } catch (err) {
      if (controller.signal.aborted) return;
      panel.dataset.state = "error";
      details.open = true;
      status.textContent = "未能完成";
      content.append(node("p", err.message));
      const button = node("button", "重新提问");
      button.onclick = () => start(query, true);
      content.append(button);
    }
  }
  document.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.repeat && !event.isComposing && event.keyCode !== 229 &&
        event.target.matches?.(field)) start(event.target.value.trim());
  }, true);
  function reconcile() {
    if (location.href !== lastURL) {
      lastURL = location.href;
      const url = new URL(lastURL);
      if (url.pathname !== "/dashboard/search" || url.searchParams.get("q") !== current?.query) clear();
    }
    mount();
  }
  new MutationObserver(reconcile).observe(document.body, { childList: true, subtree: true });
  window.addEventListener("popstate", reconcile);
  if (location.pathname === "/dashboard/search" && initialQuery) start(initialQuery);
})();

// History is local to this browser. Karakeep 0.35 reads it on component mount.
(() => {
  const key = "karakeep_search_history";
  const focusKey = "notebook-refocus-history";
  function action(label, visibleText, remove) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "nb-history-action";
    button.textContent = visibleText;
    button.title = label;
    button.setAttribute("aria-label", label);
    button.onpointerdown = button.onmousedown = e => {
      e.preventDefault();
      e.stopPropagation();
    };
    button.onkeydown = e => e.stopPropagation();
    button.onclick = e => {
      e.preventDefault();
      e.stopPropagation();
      remove();
      sessionStorage.setItem(focusKey, "1");
      location.reload();
    };
    return button;
  }
  function decorate() {
    const input = document.querySelector("header input[cmdk-input]");
    if (input && sessionStorage.getItem(focusKey)) {
      sessionStorage.removeItem(focusKey);
      input.focus();
    }
    for (const group of document.querySelectorAll("[cmdk-group]")) {
      const rows = [...group.querySelectorAll("[cmdk-item]")];
      if (!rows.some(row => row.querySelector(":scope > span") && !row.querySelector(":scope > div"))) continue;
      const history = JSON.parse(localStorage.getItem(key) || "[]");
      const matches = rows.filter(row => history.includes(row.dataset.value) && row.querySelector(":scope > span"));
      if (!matches.length) continue;
      const heading = group.querySelector("[cmdk-group-heading]");
      if (heading && !heading.querySelector("button")) {
        heading.append(action("清空搜索历史", "清空", () => localStorage.removeItem(key)));
      }
      for (const row of matches) {
        if (row.querySelector(".nb-history-action")) continue;
        const term = row.dataset.value;
        row.append(action("删除搜索记录「" + term + "」", "×", () => {
          const latest = JSON.parse(localStorage.getItem(key) || "[]");
          localStorage.setItem(key, JSON.stringify(latest.filter(item => item !== term)));
        }));
      }
    }
  }
  new MutationObserver(decorate).observe(document.body, {childList: true, subtree: true});
  decorate();
})();

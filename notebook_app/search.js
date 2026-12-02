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
    const body = node("p", result.answer.replace(/\*\*([^*]+)\*\*/g, "$1"));
    body.className = "nb-answer";
    container.append(body);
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

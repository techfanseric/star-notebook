const byId = (id) => document.getElementById(id);
const sample = "SQLite 数据库的在线备份方法";
let state = { personal: false, demo: false, accounts: [], job: null };
let scope = "demo";
let readSequence = 0;
let magpieContext = null;
let autoAnswer = false;
const modelStore = "star-notebook.magpie-model";
let preferredModel = "";
let pollTimer = null;
const sessionStore = "star-notebook.personal-session";
let session = "";
try {
  session = localStorage.getItem(sessionStore) || "";
  preferredModel = localStorage.getItem(modelStore) || "";
} catch { /* Private browsing can disable web storage. */ }

function rememberSession(value) {
  session = value;
  try {
    if (value) localStorage.setItem(sessionStore, value);
    else localStorage.removeItem(sessionStore);
  } catch { /* The current page can still use the session in memory. */ }
}

async function api(route, payload) {
  const options = { credentials: "omit", cache: "no-store", redirect: "error", headers: {} };
  if (session) options.headers.Authorization = "Bearer " + session;
  if (payload !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(payload);
  }
  let response;
  try {
    response = await fetch("/api/" + route, options);
  } catch {
    throw new Error("暂时连不上本机收藏服务，请稍后重试。");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || "收藏服务未能完成操作，请稍后重试。");
  }
  return data;
}

function message(id, text, error = false) {
  const target = byId(id);
  target.textContent = text;
  target.dataset.error = String(error);
}

function applyState(nextState) {
  const wasPersonal = state.personal;
  state = nextState;
  if (!state.personal && session) rememberSession("");
  byId("accounts").textContent = state.personal && state.accounts?.length
    ? "每小时同步的账号：" + state.accounts.join("、")
    : "";
  if (wasPersonal && !state.personal && scope === "personal") showScope("personal");
  clearTimeout(pollTimer);
  const job = state.personal && state.job;
  byId("sync-form").querySelector("button").disabled = job?.status === "running";
  if (!job) return;
  if (job.status === "running") {
    message("sync-status", "正在同步 " + job.account + " 的公开 Stars，可以继续使用收藏库。");
    pollTimer = setTimeout(pollSync, 2000);
  } else if (job.status === "done") {
    message("sync-status", "已同步 " + job.account + " 的 " + job.count + " 个公开 Stars。");
  } else if (job.status === "error") {
    message("sync-status", job.error || "同步失败，请重新尝试。", true);
  }
}

async function pollSync() {
  try {
    applyState(await api("state"));
  } catch (error) {
    message("sync-status", error.message + " 正在重新连接。", true);
    pollTimer = setTimeout(pollSync, 4000);
  }
}

function showScope(nextScope) {
  scope = nextScope;
  readSequence += 1;
  setMagpieContext(null);
  const personalView = scope === "personal";
  const locked = personalView && !state.personal;
  const available = personalView ? state.personal : state.demo;
  byId("demo-tab").disabled = false;
  byId("personal-tab").disabled = false;
  byId("demo-tab").setAttribute("aria-pressed", String(!personalView));
  byId("personal-tab").setAttribute("aria-pressed", String(personalView));
  byId("locked").hidden = !locked;
  byId("return-demo").hidden = !state.demo;
  byId("workspace").hidden = !available;
  byId("results").hidden = true;
  byId("watch").hidden = true;
  byId("items").replaceChildren();
  byId("related").open = false;
  byId("personal-actions").hidden = !personalView || locked;
  byId("workspace-title").textContent = personalView ? "我的收藏" : "搜一搜演示收藏";
  byId("intro").textContent = personalView
    ? "用一句话找回收藏，也可以在下方添加网页或同步 Stars。"
    : "试试用中文找回一篇英文资料，也可以换成自己的问题。";
  byId("query").value = personalView ? "" : sample;
  byId("search-button").textContent = personalView ? "查找并回答" : "试搜并回答";
  byId("search-button").disabled = false;
  byId("show-digest").disabled = false;
  message("notice", !available && !locked ? "这台电脑暂时没有演示收藏。点击“我的收藏”开始使用个人资料库。" : "");
}

function sourceTitle(item, label) {
  let url;
  try {
    const candidate = new URL(item.url);
    if (["http:", "https:"].includes(candidate.protocol)) url = candidate;
  } catch { /* A note can have no source URL. */ }
  const title = document.createElement(url ? "a" : "span");
  title.className = "result-title";
  title.textContent = label || item.title || url?.hostname || "收藏";
  if (url) {
    title.href = url.href;
    title.target = "_blank";
    title.rel = "noopener noreferrer";
  }
  return title;
}

function renderItems(items) {
  const list = byId("items");
  list.replaceChildren();
  byId("related-count").textContent = items.length ? `（显示前 ${Math.min(items.length, 5)} 条）` : "";
  for (const item of items.slice(0, 5)) {
    const row = document.createElement("li");
    const title = sourceTitle(item);
    row.append(title);
    if (item.excerpt) {
      const excerpt = document.createElement("p");
      excerpt.className = "excerpt";
      excerpt.textContent = item.excerpt;
      row.append(excerpt);
    }
    if (title.hostname) {
      const host = document.createElement("span");
      host.className = "domain";
      host.textContent = title.hostname;
      row.append(host);
    }
    list.append(row);
  }
}

function setMagpieContext(context) {
  magpieContext = context;
  byId("magpie").hidden = !context;
  byId("magpie-reply").hidden = true;
  byId("magpie-text").textContent = "";
  byId("magpie-sources").replaceChildren();
  if (!context) {
    autoAnswer = false;
    return;
  }
  const isSearch = context.kind === "search";
  byId("ask-magpie").textContent = "重新生成";
  byId("magpie-hint").textContent = isSearch
    ? "答案只使用当前收藏中的相关摘录，并附可回看的仓库链接。"
    : "摘要只使用当前项目更新中的相关摘录，并附原文链接。";
  autoAnswer = true;
  loadModels();
}

async function loadModels() {
  const context = magpieContext;
  if (!context) return;
  const select = byId("magpie-model");
  byId("magpie-retry").hidden = true;
  byId("ask-magpie").disabled = true;
  select.disabled = true;
  select.replaceChildren();
  message("magpie-status", "正在连接本机 Magpie…");
  try {
    const catalog = await api("magpie/models");
    if (magpieContext !== context) return;
    if (!catalog.models?.length) throw new Error("Magpie 还没有可用模型，请先在 Magpie 中启用一个模型。");
    for (const model of catalog.models) {
      select.add(new Option(model.label || model.id, model.id));
    }
    select.value = catalog.models.some((model) => model.id === preferredModel) ? preferredModel : catalog.default;
    if (!select.value) select.selectedIndex = 0;
    select.disabled = false;
    byId("ask-magpie").disabled = false;
    message("magpie-status", "");
    if (autoAnswer && magpieContext === context) {
      autoAnswer = false;
      byId("ask-magpie").click();
    }
  } catch (error) {
    if (magpieContext !== context) return;
    message("magpie-status", error.message, true);
    byId("magpie-retry").hidden = false;
  }
}

byId("magpie-retry").addEventListener("click", loadModels);
byId("magpie-model").addEventListener("change", () => {
  preferredModel = byId("magpie-model").value;
  try {
    localStorage.setItem(modelStore, preferredModel);
  } catch { /* Keep the selection in memory if web storage is disabled. */ }
});

function renderMagpieReply(reply) {
  byId("magpie-hint").textContent = "答案只使用当前收藏中的相关摘录，并附可回看的仓库链接。";
  const text = byId("magpie-text");
  text.replaceChildren();
  const cited = new Set();
  let position = 0;
  for (const match of reply.answer.matchAll(/\[([1-9]\d*)\]/g)) {
    const number = Number(match[1]);
    const source = reply.sources[number - 1];
    if (!source) continue;
    text.append(reply.answer.slice(position, match.index), sourceTitle(source, match[0]));
    position = match.index + match[0].length;
    cited.add(number);
  }
  text.append(reply.answer.slice(position));
  const list = byId("magpie-sources");
  list.replaceChildren();
  reply.sources.forEach((source, index) => {
    const number = index + 1;
    if (cited.size && !cited.has(number)) return;
    const row = document.createElement("li");
    row.value = number;
    row.append(sourceTitle(source));
    list.append(row);
  });
  const heading = byId("magpie-sources-title");
  heading.textContent = cited.size ? "回答引用的资料" : "本次提供的资料";
  heading.hidden = !reply.sources.length;
  byId("magpie-author").textContent = reply.model ? "回答模型 · " + reply.model : "";
  byId("magpie-reply").hidden = false;
}

byId("ask-magpie").addEventListener("click", async () => {
  const context = magpieContext;
  const button = byId("ask-magpie");
  const select = byId("magpie-model");
  if (!context || button.disabled || !select.value) return;
  const model = select.value;
  button.disabled = true;
  select.disabled = true;
  byId("magpie-reply").hidden = true;
  byId("magpie-retry").hidden = true;
  message("magpie-status", "Magpie 正在阅读摘录…");
  try {
    const reply = await api("magpie/answer", { ...context, model });
    if (magpieContext !== context) return;
    renderMagpieReply(reply);
    message("magpie-status", "回答已生成。");
  } catch (error) {
    if (magpieContext !== context) return;
    message("magpie-status", error.message, true);
    byId("magpie-retry").hidden = false;
  } finally {
    if (magpieContext === context) {
      button.disabled = false;
      select.disabled = false;
    }
  }
});

async function read(kind) {
  const query = byId("query").value.trim();
  if (kind === "search" && !query) {
    byId("query").focus();
    return;
  }
  const sequence = ++readSequence;
  setMagpieContext(null);
  const isSearch = kind === "search";
  byId("search-button").disabled = true;
  byId("show-digest").disabled = !isSearch;
  byId("results-heading").textContent = isSearch ? "查找结果" : "项目更新摘要";
  byId("results").hidden = false;
  byId("watch").hidden = isSearch || scope !== "personal";
  byId("watch").open = false;
  message("watch-status", "");
  byId("items").replaceChildren();
  message("read-status", isSearch ? "正在检索收藏…" : "正在读取更新…");
  try {
    const reply = await api(kind, isSearch ? { scope, query } : { scope });
    if (readSequence !== sequence) return;
    renderItems(reply.items);
    if (reply.items.length) setMagpieContext({ scope, kind, query: isSearch ? query : "" });
    const empty = isSearch
      ? "没有找到匹配的收藏，可以试试项目名或原文中的关键词。"
      : scope === "personal" ? "还没有项目更新，关注一个 GitHub 项目即可开始。" : "这里还没有项目更新。";
    message("read-status", reply.items.length ? "已找到 " + reply.items.length + " 条收藏" : empty);
    if (!isSearch && scope === "personal") byId("watch").open = !reply.items.length;
  } catch (error) {
    if (readSequence === sequence) message("read-status", error.message, true);
  } finally {
    if (readSequence === sequence) {
      byId("search-button").disabled = false;
      byId("show-digest").disabled = false;
    }
  }
}

byId("demo-tab").addEventListener("click", () => showScope("demo"));
byId("return-demo").addEventListener("click", () => showScope("demo"));
byId("personal-tab").addEventListener("click", () => showScope("personal"));
byId("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  read("search");
});
byId("show-digest").addEventListener("click", () => read("digest"));

byId("watch-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = byId("project");
  const project = input.value.trim();
  if (!project) {
    input.focus();
    return;
  }
  const button = byId("watch-form").querySelector("button");
  const sequence = readSequence;
  button.disabled = true;
  message("watch-status", "正在读取项目更新…");
  try {
    const reply = await api("watch", { project });
    if (sequence !== readSequence) return;
    if (input.value.trim() === project) input.value = "";
    renderItems(reply.items);
    setMagpieContext(reply.items.length ? { scope, kind: "digest", query: "" } : null);
    message("read-status", reply.items.length ? "共 " + reply.items.length + " 条" : "");
    message("watch-status", "已关注。新的发行或 README 变更会显示在这里。");
  } catch (error) {
    if (sequence === readSequence) message("watch-status", error.message, true);
  } finally {
    button.disabled = false;
  }
});

byId("sync-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = byId("sync-form").querySelector("button");
  const username = byId("username").value.trim();
  if (!username) {
    byId("username").focus();
    return;
  }
  button.disabled = true;
  message("sync-status", "正在连接 GitHub…");
  try {
    const { job } = await api("sync", { username });
    applyState({ ...state, job });
    if (job.status !== "running") await pollSync();
  } catch (error) {
    button.disabled = false;
    message("sync-status", error.message, true);
  }
});

byId("clip-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = byId("url");
  const button = byId("clip-form").querySelector("button");
  const url = input.value.trim();
  if (!/^https?:\/\//i.test(url)) {
    message("clip-status", "请输入以 https:// 或 http:// 开头的网页链接。", true);
    input.focus();
    return;
  }
  button.disabled = true;
  message("clip-status", "正在保存网页…");
  try {
    await api("clip", { url });
    if (input.value.trim() === url) input.value = "";
    message("clip-status", "网页已存入我的收藏，稍后可以搜索。");
  } catch (error) {
    message("clip-status", error.message, true);
  } finally {
    button.disabled = false;
  }
});

async function start() {
  const key = new URLSearchParams(location.hash.slice(1)).get("key");
  if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  byId("retry").hidden = true;
  let unlockError = "";
  if (key) {
    try {
      const reply = await api("unlock", { key });
      rememberSession(reply.session);
    } catch (error) {
      unlockError = error.message;
    }
  }
  try {
    applyState(await api("state"));
    const view = new URLSearchParams(location.search);
    const openPersonal = key || view.get("personal") === "1" || (state.personal && view.get("demo") !== "1");
    showScope(openPersonal ? "personal" : "demo");
    if (unlockError) message("notice", unlockError, true);
  } catch (error) {
    message("notice", error.message, true);
    byId("retry").hidden = false;
  }
}

window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#key=")) start();
});
byId("retry").addEventListener("click", start);
start();

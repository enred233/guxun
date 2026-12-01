"use strict";

const base = document.documentElement.dataset.base || "";
const byId = id => document.getElementById(id);
const requestOptions = {cache: "no-store", credentials: "omit", redirect: "error"};
byId("origin").textContent = location.origin + base;

async function checkHealth() {
  const indicator = byId("health");
  let ok = false;
  try {
    const response = await fetch(base + "/v1/health", {...requestOptions, signal: AbortSignal.timeout(10000)});
    ok = response.ok && (await response.json()).status === "ok";
  } catch { /* Leave the indicator in the unavailable state. */ }
  indicator.textContent = ok ? "服务正常" : "无法确认服务状态";
  indicator.dataset.state = ok ? "ok" : "down";
}
checkHealth();
setInterval(() => { if (!document.hidden) checkHealth(); }, 60000);

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

const providers = new Map([
  ["openai", "OpenAI"], ["heuristic", "启发式"], ["codex", "Codex"], ["kimi", "Kimi"],
]);
const sourceFamilies = new Set([
  "财联社电报", "东方财富全球快讯", "新浪全球快讯", "东方财富个股新闻", "东方财富公告",
  "CNBC Top News", "CNBC Technology", "CNBC Earnings", "WSJ Markets", "Yahoo Finance",
  "Google News", "Google News 港股", "Google News 传闻", "Finnhub", "V2EX 投资社区",
  "Hacker News 科技投资社区", "Elite Trader 交易社区", "tencent_quotes", "sina_quotes",
  "eastmoney_quotes", "yahoo_quotes", "finnhub_quotes", "tencent_daily_closes", "yahoo_daily_closes",
]);
const states = ["ok", "degraded", "down", "cooling"];
function sourceTable(health) {
  const groups = new Map();
  for (const [key, source] of Object.entries(health)) {
    const state = states.indexOf(source?.status);
    if (state < 0) continue;
    const [family] = key.split(":", 1);
    let label = "其他来源";
    if (sourceFamilies.has(family)) label = family;
    if (family === "custom_rss") label = "自定义 RSS";
    if (!groups.has(label)) groups.set(label, [0, 0, 0, 0]);
    groups.get(label)[state]++;
  }
  if (!groups.size) return element("p", "暂无数据源健康记录。");
  const table = document.createElement("table");
  const header = table.createTHead().insertRow();
  for (const title of ["来源", "正常", "降级", "离线", "冷却"]) header.append(element("th", title));
  const body = table.createTBody();
  for (const [label, counts] of groups) {
    const row = body.insertRow();
    row.append(element("th", label));
    for (const count of counts) row.append(element("td", count));
  }
  return table;
}

const numeric = value => Number.isFinite(value) && value >= 0;
const number = value => numeric(value) ? value.toLocaleString() : "—";
const money = value => numeric(value) ? "$" + value.toFixed(4) : "—";
const configured = value => value === true ? "已设置" : value === false ? "未设置" : "—";
function renderDiagnostics({scorer, sources, storage}) {
  const results = document.createDocumentFragment();
  results.append(element("h3", "评分器"), element("p", [
    "当前 " + (providers.get(scorer.active_provider) ?? "未知"),
    "首选 " + (providers.get(scorer.preferred_provider) ?? "未知"),
    "冷却 " + number(scorer.cooldown_remaining_seconds) + " 秒",
  ].join(" · ")));
  results.append(element("p", "OpenAI 密钥 " + configured(scorer.api_key_configured) +
    " · 自定义 API 地址 " + configured(scorer.base_url_configured)));
  results.append(element("p", "本月用量 " + money(scorer.monthly_usage_usd) +
    " / 预算 " + money(scorer.monthly_budget_usd) + "（美元）"));
  results.append(element("h3", "新闻与行情来源"), sourceTable(sources.health));
  results.append(element("h3", "SQLite 存储"), element("p", [
    "数据库 " + number(storage.db_size_bytes) + " B", "WAL " + number(storage.wal_size_bytes) + " B",
    "SHM " + number(storage.shm_size_bytes) + " B",
  ].join(" · ")), element("p", [
    "新闻 " + number(storage.news_count), "待评分 " + number(storage.unscored_news_count),
    "自选 " + number(storage.watchlist_count),
  ].join(" · ")));
  byId("results").replaceChildren(results);
}

const form = byId("diagnostics");
const submit = form.querySelector("button");
form.addEventListener("submit", async event => {
  event.preventDefault();
  if (submit.disabled) return;
  const input = byId("token");
  const token = input.value;
  input.value = "";
  submit.disabled = true;
  byId("results").replaceChildren();
  const message = byId("message");
  message.textContent = "读取诊断中…";
  try {
    const response = await fetch(base + "/v1/diagnostics", {
      ...requestOptions, headers: {"X-Api-Token": token}, signal: AbortSignal.timeout(15000),
    });
    if (response.status === 401) message.textContent = "验证失败，请核对服务端配置的令牌。";
    else if (response.status === 429) message.textContent = "请求过于频繁，请稍后再试。";
    else if (!response.ok) message.textContent = "服务端暂时无法提供诊断。";
    else {
      try {
        renderDiagnostics(await response.json());
        message.textContent = "诊断已更新。";
      } catch {
        message.textContent = "服务端返回了无法读取的诊断数据。";
      }
    }
  } catch {
    message.textContent = "无法连接服务，请检查网络后重试。";
  } finally {
    submit.disabled = false;
  }
});
submit.disabled = false;

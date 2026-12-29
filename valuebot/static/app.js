"use strict";
const $ = (s) => document.querySelector(s);
const usd = (x) => x == null ? "–" : x.toLocaleString("en-US", { style: "currency", currency: "USD" });
const TONE = { "Underpriced": "good", "Possibly underpriced": "good", "Overpriced": "bad", "Cheap for a reason": "bad" };
let timer, toastTimer;

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null));
  return node;
}
const small = (text, extra = "") => el("span", { className: `small ${extra}`, textContent: text });

async function call(method, path, body) {
  let r;
  try {
    r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
  } catch {
    throw new Error("Can't reach the app. Check that its container is running.");
  }
  const data = (r.headers.get("Content-Type") || "").includes("json") ? await r.json() : null;
  if (!r.ok) throw Object.assign(new Error(data?.error || `The app answered with error ${r.status}.`), { status: r.status });
  return data;
}

function valueBar(r) {
  const top = Math.max(r.high, r.price || 0) * 1.02, at = (x) => `${(100 * x) / top}%`;
  const track = el("div", { className: "track" });
  track.setAttribute("aria-hidden", "true");
  const band = el("i", { className: "band" }), tick = el("i", { className: "tick" });
  band.style.left = at(r.low);
  band.style.width = at(r.high - r.low);
  tick.style.left = at(r.mid);
  track.append(band, tick);
  if (r.price) {
    const dot = el("i", { className: "dot" });
    dot.style.left = at(r.price);
    track.append(dot);
  }
  return track;
}

function distance(r) {
  if (!r.price || !r.buy_below) return null;
  const move = r.buy_below / r.price - 1;
  return small(move >= 0 ? "already there" : `needs to fall ${Math.round(-move * 100)}%`);
}

const usesSavedPrice = (item) => item.result && item.error?.startsWith("Using the last saved price");

function row(item) {
  const r = item.result;
  const name = el("td", { className: "company" },
    r ? el("a", { className: "ticker", href: `/company/${item.ticker}`, textContent: item.ticker })
      : el("strong", { textContent: item.ticker }),
    r && small(r.name),
    item.error && !usesSavedPrice(item) ? small(item.error, "problem") : null);
  const remove = el("button", { className: "remove", type: "button", textContent: "×", title: `Remove ${item.ticker}` });
  remove.setAttribute("aria-label", `Remove ${item.ticker}`);
  remove.onclick = () => removeItem(item.ticker);
  const action = el("td", { className: "action" }, remove);
  if (!r) {
    const wait = el("td", { colSpan: 4, className: "verdict-cell" }, small(item.checking ? "Reading its filings…" : "No result yet. It will be tried again within an hour."));
    return el("tr", {}, name, wait, action);
  }
  const price = el("td", { className: "num" }, usd(r.price), r.price_date && small(r.price_date));
  price.dataset.label = "Price";
  const buy = el("td", { className: "num" }, usd(r.buy_below), r.quality_passed === false ? small("fails quality") : distance(r));
  buy.dataset.label = "Underpriced at";
  const value = el("td", { className: "value" });
  if (r.mid != null) value.append(valueBar(r), small(`${usd(r.low)} to ${usd(r.high)}, middle ${usd(r.mid)}`));
  else value.append(small(r.reason));
  return el("tr", {}, name,
    el("td", { className: "verdict-cell" }, el("span", { className: `verdict v-${TONE[r.verdict] || "ok"}`, textContent: r.verdict }),
      r.mid != null && r.confidence ? small(`${r.confidence} confidence`) : null),
    price, buy, value, action);
}

function show({ items, any_ticker, prices }) {
  const busy = items.filter((i) => i.checking).length;
  const checked = Math.max(0, ...items.map((i) => i.checked || 0));
  const count = `${items.length} ${items.length === 1 ? "company" : "companies"}`;
  $("#status").textContent = busy ? `${count}, checking ${busy}…`
    : checked ? `${count}, closest to underpriced first. Last checked ${new Date(checked * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}.` : count;
  const focused = document.activeElement?.closest("#list tr")?.dataset.ticker;
  const cls = document.activeElement?.className;
  $("#list tbody").replaceChildren(...items.map((i) => { const tr = row(i); tr.dataset.ticker = i.ticker; return tr; }));
  if (focused && cls) $(`#list tr[data-ticker="${focused}"] .${cls}`)?.focus();
  $("#list").hidden = $("#key").hidden = !items.length;
  $("#empty").hidden = !!items.length;
  $("#recheck").disabled = !!busy || !items.length;
  const notes = [];
  if (!any_ticker) notes.push("Only a short built-in list of tickers can be added. Set SEC_CONTACT to your name and email to add any US company.");
  if (!prices) notes.push("There are no prices because TIINGO_API_KEY is not set.");
  const saved = items.filter(usesSavedPrice).length;
  if (saved) notes.push(`Tiingo's free request limit has been reached, so ${saved} of ${items.length} companies use their last saved price. They will be checked again within an hour.`);
  $("#setup").replaceChildren(...notes.map((n) => el("p", { className: "notice", textContent: n })));
  return busy;
}

async function load() {
  clearTimeout(timer);
  let busy = 0;
  try {
    busy = show(await call("GET", "/api/watchlist"));
  } catch (e) {
    $("#status").textContent = e.message;
  }
  clearTimeout(timer);
  timer = setTimeout(load, busy ? 2000 : 60000);
}

async function addTicker(ticker) {
  $("#add-error").hidden = true;
  try {
    await call("POST", "/api/watchlist", { ticker });
    return true;
  } catch (e) {
    $("#add-error").textContent = e.message;
    $("#add-error").hidden = false;
    return false;
  } finally {
    await load();
  }
}

async function removeItem(ticker) {
  try {
    await call("DELETE", `/api/watchlist/${ticker}`);
  } catch (e) {
    if (e.status !== 404) return toast(e.message);
  }
  toast(`${ticker} removed`, () => addTicker(ticker));
  await load();
}

function toast(text, undo) {
  clearTimeout(toastTimer);
  $("#toast span").textContent = text;
  const button = $("#toast button");
  button.hidden = !undo;
  button.onclick = () => { $("#toast").hidden = true; undo(); };
  $("#toast").hidden = false;
  toastTimer = setTimeout(() => { $("#toast").hidden = true; }, 8000);
}

$("#add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#ticker"), button = $("#add button");
  button.disabled = true;
  if (await addTicker(input.value)) input.value = "";
  button.disabled = false;
  input.focus();
});
$("#recheck").addEventListener("click", async () => {
  try { await call("POST", "/api/recheck", {}); } catch (e) { toast(e.message); }
  load();
});
load();

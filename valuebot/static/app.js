"use strict";
const $ = (s) => document.querySelector(s);
const money = (x) => x == null ? "–" : x.toLocaleString("en-US", { style: "currency", currency: "USD" });
const size = (x) => x == null ? "size unknown" : x >= 1e12 ? `$${(x / 1e12).toFixed(1)}T` : x >= 1e9 ? `$${(x / 1e9).toFixed(1)}B` : `$${Math.round(x / 1e6)}M`;
const pct = (x) => x == null ? "–" : `${Math.round(x * 100)}%`;
const SAVED = "Its price loads within the hour";
const FACES = ["#5c9c99", "#9c5cb4", "#a39a5a", "#3f9e4a", "#3b7fc4", "#b4685c"];
const ICONS = {
  chart: "M4 27h24M7 22v-6M13 22V11M19 22v-8M25 22V6",
  rise: "M4 25l8-8 5 5L28 9M20 9h8v8",
};
let watch = null, growth = null, timer, toastTimer, chosenSize = "all", open = new Set();

function el(tag, props = {}, ...children) {
  const { data, ...rest } = props;
  const node = Object.assign(document.createElement(tag), rest);
  Object.assign(node.dataset, data);
  node.append(...children.flat().filter((c) => c != null && c !== false));
  return node;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"), path = document.createElementNS(svg.namespaceURI, "path");
  svg.setAttribute("viewBox", "0 0 32 32");
  svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}
const face = (t) => { const f = el("span", { className: "face", textContent: t[0] }); f.style.background = FACES[t.charCodeAt(0) % FACES.length]; return f; };
const stats = (pairs) => el("dl", { className: "stats" }, pairs.map(([k, v, cls]) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v, className: cls || "" }))));
const block = (title, note, rows) => el("section", { className: "block" }, el("h2", {}, title, note && el("small", { textContent: note })), rows);
const facts = (pairs) => el("dl", {}, pairs.map(([k, v]) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v }))));
const score = (g) => ["Growth score", g ? `${g.points}/${g.possible}` : "–", g && g.points >= 10 ? "good" : ""];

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

function details(g) {
  return el("ul", { className: "more" }, g.tests.map(([name, points, why]) =>
    el("li", {}, el("span", { textContent: points == null ? "–" : `${points}/2`, className: points === 2 ? "good" : points === 0 ? "poor" : "" }),
      el("span", {}, el("b", { textContent: `${name}: ` }), why))));
}
function toggler(ticker, label, hasDetails) {
  if (!hasDetails) return label;
  const b = el("button", { type: "button", textContent: label, data: { key: `open-${ticker}` } });
  b.setAttribute("aria-expanded", open.has(ticker));
  b.onclick = () => { open.has(ticker) ? open.delete(ticker) : open.add(ticker); draw(); };
  return b;
}

function verdict(r) {
  if (!r) return null;
  const name = { "Can't value": "Fair value: can't estimate", "No price": "Fair value: no price yet" }[r.verdict] || r.verdict;
  const tone = /nderpriced/.test(r.verdict) ? "good" : r.verdict === "Overpriced" ? "poor" : "";
  const why = r.mid == null ? r.reason.replace(/^Outside scope: /, "") : `Worth ${money(r.low)} to ${money(r.high)}`;
  return [el("b", { textContent: name, className: tone }), why];
}

function watchRow(item) {
  const { ticker, result: r, growth: g } = item, hot = g && !g.misses.length;
  const title = el("h3", { className: "name" }, r ? el("a", { href: `/company/${ticker}`, textContent: `${ticker} · ${tidy(r.name)}`, data: { key: `name-${ticker}` } }) : ticker);
  const fit = !g ? "No growth figures found" : hot ? "Meets all your growth rules" : `Misses: ${g.misses.slice(0, 2).join(", ")}${g.misses.length > 2 ? `, ${g.misses.length - 2} more` : ""}`;
  const x = el("button", { type: "button", className: "x", textContent: "×", title: `Remove ${ticker}`, data: { key: `x-${ticker}` } });
  x.setAttribute("aria-label", `Remove ${ticker}`);
  x.onclick = () => removeItem(ticker);
  const last = el("div", { className: "last" });
  if (r) last.append(...verdict(r));
  else last.append(item.checking ? "Reading its filings…" : "No result yet. It will be tried again within the hour.");
  if (item.error && !item.error.startsWith(SAVED)) last.append(el("b", { className: "poor", textContent: item.error }));
  return el("div", { className: `row ${hot ? "hot" : ""}` }, icon("chart"),
    el("div", {}, title, el("p", { className: `desc ${hot ? "warm" : ""}` }, fit, g && " · ", g && more(ticker))),
    stats([["Price", money(r?.price ?? g?.price)], ["Sales growth", pct(g?.growth_1y)], score(g)]), last,
    el("div", { className: "act" }, x), open.has(ticker) && g && details(g));
}
function more(ticker) {
  const a = el("a", { href: "#", textContent: open.has(ticker) ? "hide scores" : "show scores", data: { key: `more-${ticker}` } });
  a.setAttribute("role", "button");
  a.onclick = (e) => { e.preventDefault(); open.has(ticker) ? open.delete(ticker) : open.add(ticker); draw(); };
  return a;
}
const tidy = (name) => {
  const plain = name.replace(/\s*\/[A-Z]{2,3}\/?$/, "");
  return plain === plain.toUpperCase() ? plain.toLowerCase().replace(/(^|[\s.&-])[a-z]/g, (c) => c.toUpperCase()) : plain;
};

function findRow(g, watching) {
  const on = watching.includes(g.ticker);
  const b = el("button", { type: "button", className: "watch", textContent: on ? "Watching" : "Watch", disabled: on, data: { key: `watch-${g.ticker}` } });
  b.setAttribute("aria-label", on ? `${g.ticker} is on your watchlist` : `Add ${g.ticker} to your watchlist`);
  b.onclick = async () => { b.disabled = true; if (await addTicker(g.ticker)) toast(`${g.ticker} added to your watchlist`); };
  return el("div", { className: `row ${g.points >= 10 ? "hot" : ""}` }, icon("rise"),
    el("div", {}, el("h3", { className: "name" }, toggler(g.ticker, `${g.ticker} · ${tidy(g.name)}`, true)),
      el("p", { className: "desc", textContent: `${g.sector} · ${size(g.market_value)}${g.market_value_from === "filing" ? " (old figure)" : ""}` })),
    stats([["Last year", pct(g.growth_1y)], ["3 years", pct(g.growth_3y)], ["Quarter", pct(g.growth_quarter)], score(g)]),
    el("div", { className: "last" }, el("b", { textContent: g.price ? `${money(g.price)} a share` : "No current price" }),
      `Profit margin ${pct(g.margin)}`, g.caution && el("b", { className: "warm", textContent: g.caution })),
    el("div", { className: "act" }, b), open.has(g.ticker) && details(g));
}

function drawWatchlist() {
  const items = watch.items, fits = items.filter((i) => i.growth && !i.growth.misses.length), rest = items.filter((i) => !fits.includes(i));
  const blocks = [];
  if (fits.length) blocks.push(block("Fits your growth rules", `${fits.length}`, fits.map(watchRow)));
  if (rest.length) blocks.push(block(fits.length ? "Everything else" : "Doesn't fit your growth rules", `${rest.length}`, rest.map(watchRow)));
  if (!items.length) blocks.push(block("Your watchlist", "", el("p", { className: "empty" }, "Nothing here yet. Add a ticker at the top, or ", el("a", { href: "#find", textContent: "find growth stocks" }), ".")));
  const finds = (growth?.items || []).filter((g) => !items.some((i) => i.ticker === g.ticker)).slice(0, 5);
  const side = [];
  if (finds.length) side.push(block("Top growth scores", "", el("ul", {}, finds.map((g) => el("li", {}, face(g.ticker),
    el("span", {}, el("a", { href: "#find", textContent: `${g.ticker} · ${tidy(g.name)}` }), `${g.points}/${g.possible} · sales up ${pct(g.growth_1y)}`))))));
  side.push(block("Watchlist statistics", "", facts([["Companies", items.length], ["Fit your rules", fits.length],
    ["Underpriced", items.filter((i) => i.result?.verdict === "Underpriced").length], ["Can't be valued", items.filter((i) => i.result?.verdict === "Can't value").length]])));
  side.push(block("Two different views", "", el("p", { textContent: "The growth score looks at how fast and how well a company is growing. Fair value uses the stricter Buffett-style method, which can't value many young companies." })));
  return [blocks, side];
}

function drawFinds() {
  if (!growth?.items) return [[block("Growth stocks", "", el("p", { className: "empty", textContent: growth?.error ? `The search failed and will be tried again: ${growth.error}` : "Searching the market. This takes about a minute the first time." }))], []];
  const items = growth.items.filter((g) => chosenSize === "all" || (g.market_value < 2e9) === (chosenSize === "small"));
  const strong = items.filter((g) => g.points >= 10), other = items.filter((g) => g.points < 10);
  const rows = (list) => list.map((g) => findRow(g, growth.watching));
  const blocks = [];
  if (strong.length) blocks.push(block("Highest scores", "10 points or more", rows(strong)));
  if (other.length) blocks.push(block("Also meet every rule", "", rows(other)));
  if (!blocks.length) blocks.push(block("Growth stocks", "", el("p", { className: "empty", textContent: "No companies of this size meet every rule right now." })));
  const c = growth.rules;
  const side = [
    block("Search statistics", "", facts([["Companies screened", growth.screened.toLocaleString()], ["Meet every rule", growth.passed], ["Checked", new Date(growth.checked * 1000).toLocaleDateString([], { month: "short", day: "numeric" })]])),
    block("Rules to get listed", "", facts([["Company size", `${size(c.min_market_value)}–${size(c.max_market_value)}`], ["Sales", `over ${size(c.min_revenue)}`], ["Growth last year", `${pct(c.min_sales_growth)}+`],
      ["Growth over 3 years", `${pct(c.min_sales_growth_3y)}+ a year`], ["Latest quarter", `${pct(c.min_quarter_growth)}+`], ["Operating profit", "above zero"], ["New shares", `under ${pct(c.max_share_growth)}`]])),
    block("Before you buy", "", el("p", { textContent: "This list is a starting point for research, not a set of recommendations. Smaller companies can fall fast, and past growth often slows. These rules have not been tested on past data." }))];
  return [blocks, side];
}

function draw() {
  const view = location.hash === "#find" ? "find" : "watchlist", finding = view === "find";
  document.querySelectorAll("nav a").forEach((a) => a.dataset.view === view ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  $("#title").textContent = finding ? "Growth stocks" : "Watchlist";
  $("#hero").hidden = finding;
  $("#sizes").hidden = !finding || !growth?.items;
  $(".tools").hidden = finding;
  if (!watch) return;
  const busy = watch.items.filter((i) => i.checking).length, checked = Math.max(0, ...watch.items.map((i) => i.checked || 0));
  const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  $("#status").textContent = finding ? "US companies under $10 billion with fast, profitable sales growth"
    : busy ? `Checking ${busy} of ${watch.items.length}…` : checked ? `Last checked ${when(checked)}` : "Not checked yet";
  $("#recheck").disabled = !!busy || !watch.items.length;
  $("#clear").disabled = !watch.items.length;
  const notes = [], waiting = watch.items.filter((i) => i.error?.startsWith(SAVED)).length;
  if (!watch.prices) notes.push("There are no prices because TIINGO_API_KEY is not set.");
  if (!finding && waiting) notes.push(`${waiting} of ${watch.items.length} companies are waiting for price history, because Tiingo's free limit was reached. They fill in within the hour. Until then, their estimates could be off if the shares split recently.`);
  if (finding && growth?.note) notes.push(growth.note);
  $("#notices").replaceChildren(...notes.map((n) => el("p", { className: "notice", textContent: n })));
  const key = document.activeElement?.dataset?.key;
  const [blocks, side] = finding ? drawFinds() : drawWatchlist();
  $("#list").replaceChildren(...blocks);
  $("#side").replaceChildren(...side);
  if (key) document.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus();
}

async function load() {
  clearTimeout(timer);
  try {
    [watch, growth] = await Promise.all([call("GET", "/api/watchlist"), call("GET", "/api/growth")]);
    draw();
  } catch (e) {
    $("#status").textContent = e.message;
  }
  clearTimeout(timer);
  timer = setTimeout(load, watch?.items.some((i) => i.checking) || growth?.busy ? 2500 : 60000);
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
  toastTimer = setTimeout(() => { $("#toast").hidden = true; }, undo ? 10000 : 4000);
}

$("#add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#ticker"), button = $("#add button"), ticker = input.value;
  button.disabled = true;
  if (await addTicker(ticker)) { input.value = ""; toast(`${ticker.toUpperCase()} added to your watchlist`); }
  button.disabled = false;
  input.focus();
});
$("#recheck").addEventListener("click", async () => {
  try { await call("POST", "/api/recheck", {}); } catch (e) { toast(e.message); }
  load();
});
$("#clear").addEventListener("click", async () => {
  try {
    const { removed } = await call("DELETE", "/api/watchlist");
    toast(`Removed ${removed.length} companies`, async () => { for (const t of removed) await call("POST", "/api/watchlist", { ticker: t }).catch(() => {}); load(); });
  } catch (e) { toast(e.message); }
  load();
});
$("#sizes").addEventListener("click", (e) => {
  if (!e.target.dataset.size) return;
  chosenSize = e.target.dataset.size;
  document.querySelectorAll("#sizes button").forEach((b) => b.setAttribute("aria-pressed", b === e.target));
  draw();
});
addEventListener("hashchange", () => { $("#add-error").hidden = true; draw(); scrollTo(0, 0); });
draw();
load();

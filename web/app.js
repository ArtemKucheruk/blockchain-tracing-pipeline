const COLORS = {
  series: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
  surface: "#ffffff", ink: "#0f2138", muted: "#52627a", line: "#dfe6ee", ramp: ["#cce3fd", "#0e3d7e"],
};
const lessMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

const usd = v => "$" + Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(v);
const count = v => Intl.NumberFormat("en").format(v);
const short = a => a.slice(0, 6) + "…" + a.slice(-4);
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const REMOVED = {
  C1_no_value_moved: "No value moved", C4_duplicates: "Duplicates", C5_failed: "Failed",
  C6_scam_token: "Scam or other token", C6_zero_value_spam: "Zero-value spam", C7_absurd_amount: "Impossible amount",
};

async function get(path) {
  const response = await fetch(window.API_URL + path);
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
  return response.json();
}

function showError(error) {
  const box = document.getElementById("error");
  box.hidden = false;
  box.textContent = `Could not load data from the API (${error.message}). Is the EC2 instance running?`;
}

/* Wallet addresses link to a public block explorer. */
function linkOrText(value) {
  const text = String(value);
  const explorer = /^0x[0-9a-f]{40}$/i.test(text) ? "https://etherscan.io/address/"
    : /^(bc1[a-z0-9]{20,87}|[13][A-Za-z0-9]{25,34})$/.test(text) ? "https://mempool.space/address/" : null;
  if (!explorer) return document.createTextNode(text);
  return Object.assign(document.createElement("a"), { href: explorer + text, target: "_blank", rel: "noopener", textContent: text });
}

/* Cells are text, numbers or ready-made elements such as a button. */
function makeTable(headers, rows) {
  const table = Object.assign(document.createElement("table"), { className: "table table-hover align-middle" });
  const addRow = (section, tag, cells) => {
    const row = section.insertRow();
    cells.forEach(c => row.appendChild(document.createElement(tag)).append(c instanceof Node ? c : linkOrText(c)));
  };
  addRow(table.createTHead(), "th", headers);
  const body = table.createTBody();
  rows.forEach(cells => addRow(body, "td", cells));
  return table;
}
const note = text => Object.assign(document.createElement("p"), { className: "text-secondary", textContent: text });

/* Draw a chart and the same data as a table below it. */
const charts = {};
function draw(id, build, headers, rows) {
  const element = document.getElementById(id);
  element.classList.remove("loading");
  const c = COLORS;
  const chart = charts[id] ??= echarts.init(element);
  chart.setOption({
    textStyle: { color: c.muted, fontFamily: "IBM Plex Sans, system-ui, sans-serif" },
    animation: !lessMotion, animationDuration: 1400, animationEasing: "cubicOut",
    tooltip: { backgroundColor: c.surface, borderColor: c.line, textStyle: { color: c.ink } },
    ...build(c),
  }, true);

  element.parentNode.querySelector("details")?.remove();
  const details = document.createElement("details");
  details.append(Object.assign(document.createElement("summary"), { textContent: "Show as table" }));
  const box = details.appendChild(Object.assign(document.createElement("div"), { className: "scroll mt-2" }));
  box.append(makeTable(headers, rows));
  element.after(details);
  return chart;
}
addEventListener("resize", () => Object.values(charts).forEach(chart => chart.resize()));

const grid = { left: 8, right: 16, top: 32, bottom: 8, containLabel: true };
const valueAxis = (c, format) => ({ type: "value", axisLabel: { formatter: format, color: c.muted }, splitLine: { lineStyle: { color: c.line } } });
const categoryAxis = (c, data) => ({ type: "category", data, axisTick: { show: false }, axisLabel: { color: c.muted }, axisLine: { lineStyle: { color: c.line } } });

/* Count up to the final value; the final text is always the exact one. */
function countUp(element, value, format) {
  element.textContent = format(value);
  if (lessMotion) return;
  const begin = performance.now();
  const step = now => {
    const t = Math.min(1, (now - begin) / 1400);
    element.textContent = format(t < 1 ? Math.round(value * (1 - (1 - t) ** 3)) : value);
    if (t < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

function drawSummary(s) {
  const items = [["Left the FBI wallets", s.seed_outflow_usd, usd], ["Reached an end point", s.exit_usd, usd],
    ["Wallets followed", s.wallets_followed, count], ["Hops", s.max_hop, count], ["Bitcoin addresses found", s.btc_addresses, count]];
  const list = document.getElementById("summary");
  list.classList.remove("loading");
  list.replaceChildren(...items.map(([label, value, format]) => {
    const item = document.createElement("div");
    const number = document.createElement("dd");
    item.append(Object.assign(document.createElement("dt"), { textContent: label }), number);
    countUp(number, value, format);
    return item;
  }));
}

function drawSankey(data) {
  draw("sankey", c => ({
    tooltip: { trigger: "item", valueFormatter: usd, backgroundColor: c.surface, borderColor: c.line, textStyle: { color: c.ink } },
    series: [{ type: "sankey", left: 8, right: 130, top: 8, bottom: 8, nodeWidth: 12, nodeGap: 14,
      data: data.nodes.map(n => ({ ...n, itemStyle: { color: /^(FBI|Hop)/.test(n.name) ? c.series[0] : c.series[1] } })),
      links: data.links, label: { color: c.ink }, lineStyle: { color: "source", opacity: 0.25 } }],
  }), ["From", "To", "USD"], data.links.map(l => [l.source, l.target, usd(l.value)]));
}

function drawOutflow(rows) {
  draw("outflow", c => ({
    grid, tooltip: { trigger: "axis", valueFormatter: usd, backgroundColor: c.surface, borderColor: c.line, textStyle: { color: c.ink } },
    xAxis: categoryAxis(c, rows.map(r => r.date)), yAxis: valueAxis(c, usd),
    series: [{ name: "Total sent", type: "line", showSymbol: false, lineStyle: { width: 2 }, color: c.series[0],
      areaStyle: { opacity: 0.1 }, data: rows.map(r => r.cumulative_usd) }],
  }), ["Date", "USD that day", "USD total"], rows.map(r => [r.date, usd(r.usd), usd(r.cumulative_usd)]));
}

/* The same service has the same color in both exit charts. The eighth color is for everything after the largest seven. */
function exitGroups(exits) {
  const top = exits.slice(0, exits.length > 8 ? 7 : 8).map(e => e.service).sort();
  const groupOf = name => top.includes(name) ? name : "Smaller services";
  const names = exits.length > 8 ? [...top, "Smaller services"] : top;
  return { names, groupOf };
}

function drawShare(exits) {
  const { names, groupOf } = exitGroups(exits);
  const sums = names.map(n => exits.filter(e => groupOf(e.service) === n).reduce((s, e) => s + e.usd, 0));
  draw("share", c => ({
    series: [{ type: "pie", radius: ["45%", "70%"], itemStyle: { borderColor: c.surface, borderWidth: 2 },
      label: { color: c.ink, formatter: "{b}\n{d}%" }, tooltip: { valueFormatter: usd },
      data: names.map((name, i) => ({ name, value: sums[i], itemStyle: { color: c.series[i] } })) }],
  }), ["End point", "Type", "Transfers", "USD"], exits.map(e => [e.service, e.type, count(e.transfers), usd(e.usd)]));
}

function drawDaily(rows, exits) {
  const { names, groupOf } = exitGroups(exits);
  const dates = [...new Set(rows.map(r => r.date))].sort();
  const total = (date, name) => rows.filter(r => r.date === date && groupOf(r.service) === name).reduce((s, r) => s + r.usd, 0);
  draw("daily", c => ({
    grid, legend: { top: 0, left: 0, icon: "roundRect", textStyle: { color: c.muted } },
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, valueFormatter: usd, backgroundColor: c.surface, borderColor: c.line, textStyle: { color: c.ink } },
    xAxis: categoryAxis(c, dates), yAxis: valueAxis(c, usd),
    series: names.map((name, i) => ({ name, type: "bar", stack: "exits", barMaxWidth: 24, color: c.series[i],
      itemStyle: { borderColor: c.surface, borderWidth: 1 }, data: dates.map(d => total(d, name)) })),
  }), ["Date", "End point", "USD"], rows.map(r => [r.date, r.service, usd(r.usd)]));
}

function drawActivity(rows) {
  draw("activity", c => ({
    grid: { ...grid, top: 8, bottom: 56 },
    tooltip: { formatter: p => `${WEEKDAYS[p.value[1]]} ${p.value[0]}:00<br><b>${count(p.value[2])}</b> transfers`, backgroundColor: c.surface, borderColor: c.line, textStyle: { color: c.ink } },
    xAxis: categoryAxis(c, [...Array(24).keys()]), yAxis: { ...categoryAxis(c, WEEKDAYS), inverse: true },
    visualMap: { min: 0, max: Math.max(1, ...rows.map(r => r.transfers)), orient: "horizontal", left: 0, bottom: 0,
      text: [count(Math.max(1, ...rows.map(r => r.transfers))) + " transfers", "0"], inRange: { color: c.ramp }, textStyle: { color: c.muted } },
    series: [{ type: "heatmap", itemStyle: { borderColor: c.surface, borderWidth: 2 }, data: rows.map(r => [r.hour, r.weekday, r.transfers]) }],
  }), ["Weekday", "Hour (UTC)", "Transfers"], rows.map(r => [WEEKDAYS[r.weekday], r.hour, count(r.transfers)]));
}

function drawQuality(stats) {
  const rows = Object.entries(REMOVED).map(([key, label]) => [label, stats[key] ?? 0]).sort((a, b) => a[1] - b[1]);
  draw("quality", c => ({
    grid: { ...grid, top: 8, right: 64 }, xAxis: valueAxis(c, v => Intl.NumberFormat("en", { notation: "compact" }).format(v)),
    yAxis: categoryAxis(c, rows.map(r => r[0])),
    series: [{ name: "Rows removed", type: "bar", barMaxWidth: 20, color: c.series[0], itemStyle: { borderRadius: [0, 4, 4, 0] },
      label: { show: true, position: "right", color: c.ink, formatter: p => count(p.value) }, data: rows.map(r => r[1]) }],
  }), ["Rule", "Rows"], [["Raw rows", count(stats.rows_raw)], ...rows.toReversed().map(r => [r[0], count(r[1])]), ["Clean rows", count(stats.rows_clean)]]);
}

const GROUPS = ["FBI wallet", "Other wallet", "Service or contract"];
function drawGraph(data) {
  document.getElementById("graph-note").textContent = data.links.length
    ? `Payments that started from ${short(data.root)}.` : `${short(data.root)} sent no further payments in this data.`;
  const group = n => n.is_seed ? 0 : n.service || n.is_contract ? 2 : 1;
  const largest = Math.max(1, ...data.links.map(l => l.usd));
  const chart = draw("graph", c => ({
    legend: { data: GROUPS, top: 0, left: 0, textStyle: { color: c.muted } }, color: c.series,
    series: [{ type: "graph", layout: "force", roam: true, draggable: true, force: { repulsion: 120, edgeLength: [40, 140] },
      categories: GROUPS.map(name => ({ name })), edgeSymbol: ["none", "arrow"], edgeSymbolSize: 6,
      label: { show: true, position: "right", color: c.ink, formatter: p => p.data.shown }, labelLayout: { hideOverlap: true },
      data: data.nodes.map(n => ({ id: n.address, name: n.service ? `${n.service} ${n.address}` : n.address,
        shown: n.service ?? (n.address === data.root ? short(n.address) : ""), category: group(n), symbolSize: n.address === data.root ? 28 : 12,
        itemStyle: { borderColor: c.surface, borderWidth: 2 } })),
      links: data.links.map(l => ({ source: l.source, target: l.target, value: l.usd,
        tooltip: { formatter: `${short(l.source)} to ${short(l.target)}<br><b>${usd(l.usd)}</b>` },
        lineStyle: { width: 1 + 5 * Math.sqrt(l.usd / largest), curveness: 0.1 } })) }],
  }), ["From", "To", "USD"], data.links.map(l => [l.source, l.target, usd(l.usd)]));
  chart.off("click");
  chart.on("click", p => p.dataType === "node" && trace(p.data.id));
}

function drawTrail(data) {
  const box = document.getElementById("trail");
  box.classList.remove("loading");
  if (!data) return box.replaceChildren(note("No route from an FBI wallet to this address in the data. Check the address, or try one from the Patterns page."));
  if (data.is_seed) return box.replaceChildren(note("This is one of the 51 FBI wallets, so the route starts here."));
  const list = Object.assign(document.createElement("ol"), { className: "route" });
  const add = (className, ...content) => {
    const item = Object.assign(document.createElement("li"), { className });
    item.style.setProperty("--i", list.children.length);  // the steps appear one after another
    item.append(...content);
    list.append(item);
  };
  add("", linkOrText(data.steps[0].source), " (FBI wallet)");
  data.steps.forEach((s, i) => {
    const days = s.first === s.last ? `on ${s.first}` : `from ${s.first} to ${s.last}`;
    add("step", `${usd(s.usd)} in ${count(s.transfers)} payment${s.transfers === 1 ? "" : "s"}, ${days}`);
    add("", linkOrText(s.target), i === data.steps.length - 1 && data.service ? ` (${data.service})` : "");
  });
  box.replaceChildren(list);
}

/* Route and network for one address. The address is kept in the page's URL, so a trace can be shared. */
const ADDRESS = /^0x[0-9a-f]{40}$/i;
const orNull = promise => promise.catch(error => {
  if (error.message.endsWith(" 404")) return null;
  throw error;
});
let latestTrace = 0;
async function trace(address) {
  const turn = ++latestTrace;
  const input = document.getElementById("trace-form").elements.address;
  const depth = document.getElementById("graph-form").elements.depth.value;
  try {
    const trail = await orNull(get("/api/trail" + (address ? `?address=${address}` : "")));
    // Without an address the example is an end point, which sends nothing on: show the start of its route instead.
    const root = address || trail?.steps[0]?.source;
    const graph = await orNull(get(`/api/graph?depth=${depth}` + (root ? `&address=${root}` : "")));
    if (turn !== latestTrace) return;  // a newer trace was started meanwhile
    input.value = address || trail?.address || "";
    history.replaceState(null, "", address ? `?address=${address}` : location.pathname);
    drawTrail(trail);
    if (graph) return drawGraph(graph);
    // Do not leave the network of the previous address on the page.
    charts.graph?.dispose();
    delete charts.graph;
    document.getElementById("graph").classList.remove("loading");
    document.getElementById("graph").parentNode.querySelector("details")?.remove();
    document.getElementById("graph-note").textContent = "This address is not in the data.";
  } catch (error) {
    for (const id of ["trail", "graph"]) document.getElementById(id).classList.remove("loading");
    showError(error);
  }
}

function startTrace() {
  const current = () => new URLSearchParams(location.search).get("address") ?? "";
  document.getElementById("trace-form").addEventListener("submit", event => {
    event.preventDefault();
    trace(event.target.elements.address.value.trim());
  });
  document.getElementById("graph-form").addEventListener("change", () => trace(current()));
  trace(ADDRESS.test(current()) ? current() : "");
}

function drawBitcoin(rows) {
  const showNext = r => {
    const box = Object.assign(document.createElement("div"), { className: "swap" });
    const text = note("");
    text.append(linkOrText(r.address), ` received ${count(Math.round(r.eth))} ETH worth of bitcoin in ${r.swaps} swap${r.swaps === 1 ? "" : "s"}, starting ${r.first}.`);
    text.classList.add("text-break");
    const table = Object.assign(document.createElement("div"), { className: "table-responsive" });
    table.append(r.next.length ? makeTable(["Bitcoin address", "BTC"], r.next.map(n => [n.address, n.btc.toFixed(4)]))
                               : note("No payments from this address in the data."));
    box.append(text, table);
    document.getElementById("bitcoin-next").replaceChildren(box);
  };
  if (!rows.length) {
    document.getElementById("bitcoin").classList.remove("loading");
    return document.getElementById("bitcoin-next").replaceChildren(note("No swaps to Bitcoin found."));
  }
  const chart = draw("bitcoin", c => ({
    grid: { ...grid, top: 8 }, xAxis: valueAxis(c, count),
    yAxis: { ...categoryAxis(c, rows.map(r => r.address)), inverse: true, axisLabel: { color: c.muted, formatter: short } },
    series: [{ name: "ETH swapped", type: "bar", barMaxWidth: 16, color: c.series[0], itemStyle: { borderRadius: [0, 4, 4, 0] },
      data: rows.map(r => r.eth) }],
  }), ["Bitcoin address", "ETH swapped", "Swaps", "First swap"], rows.map(r => [r.address, count(Math.round(r.eth)), r.swaps, r.first]));
  chart.off("click");
  chart.on("click", p => showNext(rows[p.dataIndex]));
  showNext(rows[0]);
}

function traceLink(address) {
  const link = Object.assign(document.createElement("a"), { href: `trace.html?address=${address}`, textContent: "Trace", className: "btn btn-sm btn-outline-primary" });
  link.setAttribute("aria-label", `Trace ${address}`);
  return link;
}
function drawPatterns(p) {
  const show = (id, headers, rows) => {
    const box = document.getElementById(id);
    box.classList.remove("loading");
    box.replaceChildren(rows.length ? makeTable(headers, rows) : note("None found."));
  };
  show("consolidation", ["Wallet", "Hop", "Senders", "USD received", ""],
    p.consolidation.map(r => [r.address, r.hop ?? "–", count(r.senders), usd(r.usd), traceLink(r.address)]));
  show("peel_chains", ["Wallet", "Received", "Sent on", "After", ""],
    p.peel_chains.map(r => [r.address, `${r.amount_in.toFixed(2)} ${r.asset}`, `${r.amount_out.toFixed(2)} ${r.asset}`,
      `${count(Math.round(r.minutes))} min`, traceLink(r.address)]));
  show("pagerank", ["Address", "Kind", "Hop", "Score", ""],
    p.pagerank.map(r => [r.address, r.is_contract ? "Contract" : "Wallet", r.hop ?? "–", r.score.toFixed(2), traceLink(r.address)]));
}

/* Resolves when the element scrolls into view, so that animations are seen. */
const inView = element => new Promise(resolve => {
  if (lessMotion || !window.IntersectionObserver) return resolve();
  const observer = new IntersectionObserver(entries => {
    if (!entries.some(e => e.isIntersecting)) return;
    observer.disconnect();
    resolve();
  }, { threshold: 0.15 });
  observer.observe(element);
});

/* Draw what is on this page. Each part loads on its own, so one failing request does not empty the page. */
function load(id, paths, show) {
  const element = document.getElementById(id);
  if (!element) return;
  Promise.all([...paths.map(get), inView(element)]).then(results => show(...results)).catch(error => {
    element.classList.remove("loading");
    showError(error);
  });
}

function startMap() {
  const map = document.getElementById("map");
  const button = document.getElementById("pause");
  if (lessMotion) return map.pauseAnimations?.();
  button.addEventListener("click", () => {
    const paused = map.animationsPaused();
    paused ? map.unpauseAnimations() : map.pauseAnimations();
    button.textContent = paused ? "Pause animation" : "Play animation";
  });
}

async function start() {
  if (document.getElementById("map")) startMap();
  // Drawings animate when their file loads; load them again under another name once they are visible.
  if (!lessMotion) document.querySelectorAll("main img").forEach(img => inView(img).then(() => { img.src = `${img.getAttribute("src")}?play`; }));
  load("summary", ["/api/summary"], drawSummary);
  load("consolidation", ["/api/patterns"], drawPatterns);
  await document.fonts?.load("16px 'IBM Plex Sans'").catch(() => {});  // charts are drawn once, so the font must be there
  load("sankey", ["/api/sankey"], drawSankey);
  load("share", ["/api/exits"], drawShare);
  load("outflow", ["/api/outflow/daily"], drawOutflow);
  load("daily", ["/api/exits/daily", "/api/exits"], drawDaily);
  load("activity", ["/api/activity"], drawActivity);
  load("quality", ["/api/quality"], drawQuality);
  load("bitcoin", ["/api/bitcoin"], drawBitcoin);
  if (document.getElementById("trace-form")) startTrace();
}
start();

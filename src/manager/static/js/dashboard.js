// The Dashboard page. What is drawn comes from src/manager/dashboard.yaml (through
// /api/dashboard); this file only knows how to draw a tile and a panel of line charts.

const runPick = document.getElementById("run");
const fromBox = document.getElementById("from");
const toBox = document.getElementById("to");
const tip = document.getElementById("tip");
const SVG = "http://www.w3.org/2000/svg";
let layout = { tiles: [], panels: [] };
let tables = {};
let drawn = [];            // the panels on the page, for hovering and for drawing again when the window changes

function svg(tag, attributes) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes || {})) node.setAttribute(name, value);
  return node;
}

function shown(value, decimals) {
  if (value === null || value === undefined || Number.isNaN(value)) return "–";
  if (typeof value !== "number") return String(value);
  return value.toLocaleString(undefined, { minimumFractionDigits: decimals || 0, maximumFractionDigits: decimals || 0 });
}

// Names such as "one_trick:bolt" and "one_trick:ram" lose the part they all share.
function shortNames(names) {
  const cut = names.map((name) => String(name).indexOf(":"));
  const prefix = cut[0] >= 0 ? String(names[0]).slice(0, cut[0] + 1) : "";
  const shared = prefix && names.every((name) => String(name).startsWith(prefix));
  return names.map((name) => (shared ? String(name).slice(prefix.length) : String(name)));
}

function smoothed(values, span) {
  if (!span || span <= 1) return values;
  const out = [];
  let sum = 0;
  for (let i = 0; i < values.length; i += 1) {
    sum += values[i];
    if (i >= span) sum -= values[i - span];
    out.push(sum / Math.min(i + 1, span));
  }
  return out;
}

// The rows of a table a panel uses, as one or more lines: [{name, x: [], y: []}].
function linesOf(panel) {
  const table = tables[panel.table];
  if (!table || !table[panel.x] || !table[panel.y]) return null;
  const from = fromBox.value === "" ? -Infinity : Number(fromBox.value);
  const to = toBox.value === "" ? Infinity : Number(toBox.value);
  const groups = new Map();
  for (let i = 0; i < table[panel.x].length; i += 1) {
    const x = table[panel.x][i];
    const y = table[panel.y][i];
    if (typeof x !== "number" || typeof y !== "number" || x < from || x > to) continue;
    if (panel.require && !table[panel.require][i]) continue;          // e.g. a report from before any match had ended
    const key = panel.split ? table[panel.split][i] : panel.title;
    if (!groups.has(key)) groups.set(key, { x: [], y: [] });
    groups.get(key).x.push(x);
    groups.get(key).y.push(y);
  }
  const names = shortNames([...groups.keys()]);
  return [...groups.values()].map((group, k) => ({ name: names[k], x: group.x, y: smoothed(group.y, panel.smooth) }));
}

function drawFacet(facet, panel, lines, scale) {
  const { plot, line } = facet;
  const width = Math.max(160, plot.clientWidth || 240);
  const height = plot.clientHeight || 110;
  const pad = { left: 34, right: 8, top: 6, bottom: 16 };
  const xAt = (x) => pad.left + (scale.x1 === scale.x0 ? 0.5 : (x - scale.x0) / (scale.x1 - scale.x0)) * (width - pad.left - pad.right);
  const yAt = (y) => height - pad.bottom - (scale.y1 === scale.y0 ? 0.5 : (y - scale.y0) / (scale.y1 - scale.y0)) * (height - pad.top - pad.bottom);
  plot.setAttribute("viewBox", `0 0 ${width} ${height}`);
  plot.replaceChildren();
  for (const y of [scale.y0, scale.y1]) {
    plot.append(svg("line", { class: "grid", x1: pad.left, x2: width - pad.right, y1: yAt(y), y2: yAt(y) }));
    const label = svg("text", { x: pad.left - 5, y: yAt(y) + 3, "text-anchor": "end" });
    label.textContent = shown(y, panel.decimals);
    plot.append(label);
  }
  if (typeof panel.line === "number" && panel.line > scale.y0 && panel.line < scale.y1) {
    plot.append(svg("line", { class: "level", x1: pad.left, x2: width - pad.right, y1: yAt(panel.line), y2: yAt(panel.line) }));
  }
  for (const [x, anchor] of [[scale.x0, "start"], [scale.x1, "end"]]) {
    const label = svg("text", { x: xAt(x), y: height - 3, "text-anchor": anchor });
    label.textContent = shown(x);
    plot.append(label);
  }
  const step = Math.max(1, Math.floor(line.x.length / 600));         // more points than pixels adds nothing
  let path = "";
  for (let i = 0; i < line.x.length; i += step) path += `${path ? "L" : "M"}${xAt(line.x[i]).toFixed(1)},${yAt(line.y[i]).toFixed(1)}`;
  plot.append(svg("path", { class: "series", d: path }));
  facet.cross = svg("line", { class: "cross", y1: pad.top, y2: height - pad.bottom, visibility: "hidden" });
  facet.dot = svg("circle", { class: "dot", r: 4, visibility: "hidden" });
  const catcher = svg("rect", { class: "catch", x: pad.left, y: 0, width: width - pad.left - pad.right, height });
  plot.append(facet.cross, facet.dot, catcher);
  facet.xAt = xAt;
  facet.yAt = yAt;
  facet.xOf = (pixel) => scale.x0 + ((pixel - pad.left) / (width - pad.left - pad.right)) * (scale.x1 - scale.x0);
  catcher.addEventListener("pointermove", (event) => hover(facet.panel, facet, event));
  catcher.addEventListener("pointerleave", () => leave(facet.panel));
}

function nearest(xs, x) {
  let low = 0;
  let high = xs.length - 1;
  while (high - low > 1) {
    const mid = (low + high) >> 1;
    if (xs[mid] < x) low = mid; else high = mid;
  }
  return Math.abs(xs[low] - x) <= Math.abs(xs[high] - x) ? low : high;
}

// Pointing at one small chart marks the same moment on every chart of its panel.
function hover(state, facet, event) {
  const box = facet.plot.getBoundingClientRect();
  const x = facet.xOf((event.clientX - box.left) * (facet.plot.viewBox.baseVal.width / box.width));
  for (const other of state.facets) {
    if (!other.line.x.length) continue;
    const i = nearest(other.line.x, x);
    const px = other.xAt(other.line.x[i]);
    other.cross.setAttribute("x1", px);
    other.cross.setAttribute("x2", px);
    other.cross.setAttribute("visibility", "visible");
    other.dot.setAttribute("cx", px);
    other.dot.setAttribute("cy", other.yAt(other.line.y[i]));
    other.dot.setAttribute("visibility", "visible");
    other.now.textContent = shown(other.line.y[i], state.panel.decimals);
    if (other === facet) {
      tip.textContent = `${state.panel.x} ${shown(other.line.x[i])}: ${shown(other.line.y[i], state.panel.decimals)}`;
    }
  }
  tip.hidden = false;
  tip.style.left = `${event.clientX + 14}px`;
  tip.style.top = `${event.clientY + 14}px`;
}

function leave(state) {
  tip.hidden = true;
  for (const facet of state.facets) {
    facet.cross.setAttribute("visibility", "hidden");
    facet.dot.setAttribute("visibility", "hidden");
    facet.now.textContent = shown(facet.line.y[facet.line.y.length - 1], state.panel.decimals);
  }
}

function valuesTable(panel, lines) {
  const table = el("table", { class: "values" });
  table.append(el("tr", {}, el("th", { text: panel.split || "" }), el("th", { text: "latest" }), el("th", { text: "lowest" }), el("th", { text: "highest" })));
  for (const line of lines) {
    table.append(el("tr", {}, el("td", { text: line.name }), el("td", { text: shown(line.y[line.y.length - 1], panel.decimals) }),
      el("td", { text: shown(Math.min(...line.y), panel.decimals) }), el("td", { text: shown(Math.max(...line.y), panel.decimals) })));
  }
  return table;
}

function drawPanel(state) {
  const { panel, body } = state;
  const lines = linesOf(panel);
  state.facets = [];
  if (!lines || !lines.length) {
    body.replaceChildren(el("p", { class: "note", text: `Nothing to draw: ${panel.table}.csv has no ${panel.y} (or no rows in this range).` }));
    return;
  }
  if (state.asTable) { body.replaceChildren(valuesTable(panel, lines)); return; }
  const all = lines.flatMap((line) => line.y);
  const xs = lines.flatMap((line) => [line.x[0], line.x[line.x.length - 1]]);
  let [y0, y1] = panel.range || [Math.min(...all), Math.max(...all)];
  if (!panel.range) {
    const room = (y1 - y0) * 0.06 || Math.abs(y1) * 0.06 || 1;
    y0 -= room;
    y1 += room;
  }
  const scale = { x0: Math.min(...xs), x1: Math.max(...xs), y0, y1 };
  const grid = el("div", { class: "facets" + (lines.length === 1 ? " single" : "") });
  body.replaceChildren(grid);
  for (const line of lines) {
    const now = el("span", { class: "now", text: shown(line.y[line.y.length - 1], panel.decimals) });
    const plot = svg("svg", { class: "plot", role: "img", "aria-label": `${panel.title}: ${line.name}` });
    const head = el("div", { class: "facet-head" }, el("span", { class: "name", text: lines.length === 1 ? panel.y : line.name, title: line.name }), now);
    grid.append(el("div", { class: "facet" }, head, plot));
    state.facets.push({ panel: state, line, plot, now });
  }
  for (const facet of state.facets) drawFacet(facet, panel, lines, scale);
}

function drawTiles() {
  const holder = document.getElementById("tiles");
  holder.replaceChildren();
  for (const tile of layout.tiles || []) {
    const column = (tables[tile.table] || {})[tile.column];
    const last = column && column.length ? column[column.length - 1] : null;
    const value = typeof last === "number" ? last * (tile.scale || 1) : last;
    const number = el("div", { class: "value", text: shown(value, tile.decimals) });
    if (tile.unit) number.append(el("span", { class: "unit", text: tile.unit }));
    holder.append(el("div", { class: "tile" }, el("div", { class: "label", text: tile.label || tile.column }), number));
  }
}

function drawAll() {
  drawTiles();
  const holder = document.getElementById("panels");
  holder.replaceChildren();
  drawn = [];
  for (const panel of layout.panels || []) {
    const body = el("div", {});
    const toggle = el("button", { text: "Table", title: "Show the numbers instead of the charts" });
    const head = el("div", { class: "panel-head" }, el("h2", { text: panel.title }), el("span", { class: "note", text: panel.note || "" }), toggle);
    holder.append(el("section", { class: "card" }, head, body));
    const state = { panel, body, facets: [], asTable: false };
    toggle.addEventListener("click", () => {
      state.asTable = !state.asTable;
      toggle.textContent = state.asTable ? "Charts" : "Table";
      drawPanel(state);
    });
    drawn.push(state);
    drawPanel(state);
  }
}

async function load() {
  const run = runPick.value;
  if (!run) return;
  try {
    layout = await api("/api/dashboard");
    const wanted = [...new Set([...(layout.tiles || []), ...(layout.panels || [])].map((item) => item.table))];
    const got = await Promise.all(wanted.map((name) => api(`/api/tables/${encodeURIComponent(run)}/${name}`).catch(() => ({ columns: null }))));
    tables = Object.fromEntries(wanted.map((name, k) => [name, got[k].columns]));
    drawAll();
    document.getElementById("loaded").textContent = `read from the bucket at ${new Date().toLocaleTimeString()}`;
    say("");
  } catch (problem) { say(problem.message, true); }
}

runPick.addEventListener("change", () => { localStorage.setItem("run", runPick.value); load(); });
fromBox.addEventListener("change", drawAll);
toBox.addEventListener("change", drawAll);
document.getElementById("refresh").addEventListener("click", load);
setInterval(() => { if (document.getElementById("auto").checked && !document.hidden) load(); }, 60000);
let resizing = null;
window.addEventListener("resize", () => { clearTimeout(resizing); resizing = setTimeout(() => drawn.forEach(drawPanel), 150); });

(async () => {
  try {
    await loadRuns(runPick, localStorage.getItem("run"));
    await load();
  } catch (problem) { say(problem.message, true); }
})();

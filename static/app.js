"use strict";

const $ = (sel) => document.querySelector(sel);
const TIER_RANK = {
  platinum: 5, gold: 4, silver: 3, bronze: 2, borked: 1,
  pending: 0, unknown: 0, null: 0,
};
const CONCURRENCY = 6;
const RESULTS_KEY = "scc_results_v2";

let GAMES = []; // {appid, name, row, crossover, protondb, native}
let CREDS = null;

// ---- credential persistence ------------------------------------------------
window.addEventListener("DOMContentLoaded", () => {
  const saved = JSON.parse(localStorage.getItem("scc_creds") || "null");
  if (saved) {
    $("#api_key").value = saved.api_key || "";
    $("#steamid").value = saved.steamid || "";
    $("#remember").checked = true;
  }
  restoreResults();
});

$("#cfg-form").addEventListener("submit", (e) => {
  e.preventDefault();
  loadLibrary(false);
});
$("#refresh-btn").addEventListener("click", () => loadLibrary(true));

async function loadLibrary(refresh) {
  const api_key = $("#api_key").value.trim();
  const steamid = $("#steamid").value.trim();
  if (!api_key || !steamid) return;
  CREDS = { api_key, steamid };

  if ($("#remember").checked) {
    localStorage.setItem("scc_creds", JSON.stringify(CREDS));
  } else {
    localStorage.removeItem("scc_creds");
  }

  setStatus(refresh ? "Refreshing library…" : "Loading library…", false);
  $("#load-btn").disabled = true;
  $("#refresh-btn").disabled = true;
  try {
    const res = await fetch("/api/owned", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key, steamid, refresh }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Request failed");
    const note = data.cached ? " (from cache)" : "";
    setStatus(`Found ${data.games.length} games${note}. Checking compatibility…`, false);
    buildTable(data.games);
    await checkAll();
    saveResults();
    setStatus(`Done — ${data.games.length} games checked.`, false);
  } catch (err) {
    setStatus(err.message, true);
  } finally {
    $("#load-btn").disabled = false;
    $("#refresh-btn").disabled = false;
  }
}

function setStatus(msg, isError) {
  const el = $("#status");
  el.textContent = msg;
  el.classList.toggle("error", !!isError);
}

// ---- results cache (localStorage) -----------------------------------------
function saveResults() {
  const slim = GAMES.map((g) => ({
    appid: g.appid, name: g.name,
    crossover: g.crossover, protondb: g.protondb, native: g.native,
  }));
  localStorage.setItem(RESULTS_KEY, JSON.stringify({ ts: Date.now(), games: slim }));
}

function restoreResults() {
  const saved = JSON.parse(localStorage.getItem(RESULTS_KEY) || "null");
  if (!saved || !saved.games || !saved.games.length) return;
  buildTable(saved.games);
  GAMES.forEach((g, i) => {
    g.crossover = saved.games[i].crossover;
    g.protondb = saved.games[i].protondb;
    g.native = saved.games[i].native;
    renderCrossover(g); renderProton(g); renderNative(g);
  });
  const ago = Math.round((Date.now() - saved.ts) / 60000);
  setStatus(`Showing ${GAMES.length} cached results (${ago} min old). Submit to refresh.`, false);
  renderStats();
}

// ---- stats dashboard -------------------------------------------------------
function renderStats() {
  const el = $("#stats");
  if (!GAMES.length) { el.innerHTML = ""; return; }
  const total = GAMES.length;
  const stars = { 5: 0, 4: 0, 3: 0, 2: 0, 1: 0 };
  let notFound = 0, mac = 0, win = 0, linux = 0;
  let lowNoMac = 0, runnableMac = 0, tested = 0;

  GAMES.forEach((g) => {
    const r = rating(g);
    if (r >= 1) { stars[r]++; tested++; } else notFound++;
    const n = g.native;
    const hasMac = n && n.mac;
    if (hasMac) mac++;
    if (n && n.windows) win++;
    if (n && n.linux) linux++;
    if (!hasMac && (r === 1 || r === 2)) lowNoMac++;
    if (hasMac || r >= 4) runnableMac++;
  });

  const cards = [
    card("Total games", total, "0", "Whole library"),
    card("5★ CrossOver", stars[5], "5", "Exactly 5 stars"),
    card("4★", stars[4], "4", "Exactly 4 stars"),
    card("3★", stars[3], "3", "Exactly 3 stars"),
    card("2★", stars[2], "2", "Exactly 2 stars"),
    card("1★", stars[1], "1", "Exactly 1 star"),
    card("Not in CrossOver", notFound, "unrated", "No usable rating found"),
    card("🍎 Native Mac", mac, "0", "Have a Mac build", "mac"),
    card("✅ Mac-runnable", runnableMac, "0",
         "Native Mac or CrossOver 4★+", "runnable"),
    card("⚠️ Poor + no Mac", lowNoMac, "lowNoMac",
         "1–2★ CrossOver and no Mac build — least playable on Mac"),
    card("🪟 Native Win", win, "0", "", "windows"),
    card("🐧 Native Linux", linux, "0", "", "linux"),
  ].join("");
  el.innerHTML = cards;

  el.querySelectorAll(".stat.clickable").forEach((c) => {
    c.addEventListener("click", () => {
      $("#cx-filter").value = c.dataset.cf || "0";
      if ($("#plat-filter")) $("#plat-filter").value = c.dataset.pf || "any";
      applyFilter();
    });
  });
}

function card(label, value, cf, title, pf) {
  const click = cf || pf;
  const data = (cf ? ` data-cf="${cf}"` : "") + (pf ? ` data-pf="${pf}"` : "");
  return `<div class="stat${click ? " clickable" : ""}"${data}
            title="${title}"><div class="stat-num">${value}</div>
            <div class="stat-lbl">${label}</div></div>`;
}

// ---- table -----------------------------------------------------------------
function buildTable(games) {
  $("#results-card").classList.remove("hidden");
  const tbody = $("#games tbody");
  tbody.innerHTML = "";
  GAMES = games.map((g) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><a href="https://store.steampowered.com/app/${g.appid}"
             target="_blank" rel="noopener">${escapeHtml(g.name)}</a></td>
      <td class="cx"><span class="spin">…</span></td>
      <td class="pd"><span class="spin">…</span></td>
      <td class="nv"><span class="spin">…</span></td>`;
    tbody.appendChild(tr);
    return { ...g, row: tr, crossover: null, protondb: undefined, native: undefined };
  });
}

function renderCrossover(item) {
  const td = item.row.querySelector(".cx");
  const cx = item.crossover;
  if (!cx || !cx.rating) {
    td.innerHTML = `<span class="muted">— not found</span>`;
    return;
  }
  let stars = "";
  for (let i = 1; i <= 5; i++)
    stars += i <= cx.rating ? "★" : `<span class="off">★</span>`;
  const weak = cx.score < 0.6
    ? ` <span class="match-warn" title="Fuzzy match: ${escapeHtml(cx.matched_name)} (${Math.round(cx.score*100)}%)">≈</span>`
    : "";
  const link = cx.url
    ? `<a href="${cx.url}" target="_blank" rel="noopener">${stars}</a>`
    : stars;
  td.innerHTML = `<span class="stars">${link}</span>${weak}`;
}

function renderProton(item) {
  const td = item.row.querySelector(".pd");
  const t = item.protondb;
  if (t === undefined) { td.innerHTML = `<span class="spin">…</span>`; return; }
  if (!t) { td.innerHTML = `<span class="muted">— no reports</span>`; return; }
  const cls = "tier-" + t.toLowerCase();
  td.innerHTML = `<a href="https://www.protondb.com/app/${item.appid}"
      target="_blank" rel="noopener"><span class="tier ${cls}">${t}</span></a>`;
}

function renderNative(item) {
  const td = item.row.querySelector(".nv");
  const n = item.native;
  if (n === undefined) { td.innerHTML = `<span class="spin">…</span>`; return; }
  if (!n) { td.innerHTML = `<span class="muted">—</span>`; return; }
  const tags = [];
  if (n.windows) tags.push(`<span class="plat on">🪟 Win</span>`);
  if (n.mac) tags.push(`<span class="plat on">🍎 Mac</span>`);
  if (n.linux) tags.push(`<span class="plat on">🐧 Linux</span>`);
  td.innerHTML = tags.join("") || `<span class="muted">—</span>`;
}

// ---- compatibility fetch (bounded concurrency) -----------------------------
async function checkAll() {
  let done = 0;
  const queue = GAMES.slice();
  const total = queue.length;
  updateProgress(0, total);

  async function worker() {
    while (queue.length) {
      const item = queue.shift();
      try {
        const r = await fetch(
          `/api/compat?appid=${item.appid}&name=${encodeURIComponent(item.name)}`
        );
        const d = await r.json();
        item.crossover = d.crossover;
        item.protondb = d.protondb || null;
        item.native = d.native || null;
      } catch {
        item.crossover = null; item.protondb = null; item.native = null;
      }
      renderCrossover(item); renderProton(item); renderNative(item);
      updateProgress(++done, total);
    }
  }
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, total) }, worker));
  applyFilter();
  renderStats();
}

function updateProgress(done, total) {
  $("#progress").textContent = done < total ? `Checking ${done}/${total}…` : `${total} checked`;
}

// ---- filter + sort ---------------------------------------------------------
$("#filter").addEventListener("input", applyFilter);
$("#cx-filter").addEventListener("change", applyFilter);
if ($("#plat-filter")) $("#plat-filter").addEventListener("change", applyFilter);
$("#sort").addEventListener("change", applySort);

function applyFilter() {
  const q = $("#filter").value.toLowerCase();
  const cf = $("#cx-filter").value;
  const pfEl = $("#plat-filter");
  const pf = pfEl ? pfEl.value : "any";
  GAMES.forEach((g) => {
    const r = rating(g);
    let pass = g.name.toLowerCase().includes(q);
    if (pass && cf === "rated") pass = r >= 1;
    else if (pass && cf === "unrated") pass = r < 1;
    else if (pass && cf === "lowNoMac")
      pass = (r === 1 || r === 2) && !(g.native && g.native.mac);
    else if (pass && cf !== "0") pass = r === parseInt(cf, 10);
    if (pass && pf !== "any") {
      const n = g.native;
      if (pf === "mac") pass = !!(n && n.mac);
      else if (pf === "linux") pass = !!(n && n.linux);
      else if (pf === "windows") pass = !!(n && n.windows);
      else if (pf === "nomac") pass = !(n && n.mac);
      else if (pf === "runnable") pass = !!(n && n.mac) || r >= 4;
    }
    g.row.style.display = pass ? "" : "none";
  });
}

function applySort() {
  const mode = $("#sort").value;
  const sorted = GAMES.slice().sort((a, b) => {
    if (mode === "crossover")
      return (rating(b) - rating(a)) || a.name.localeCompare(b.name);
    if (mode === "protondb")
      return (tierRank(b) - tierRank(a)) || a.name.localeCompare(b.name);
    return a.name.localeCompare(b.name);
  });
  const tbody = $("#games tbody");
  sorted.forEach((g) => tbody.appendChild(g.row));
}

const rating = (g) =>
  g.crossover && g.crossover.rating != null ? g.crossover.rating : -1;
const tierRank = (g) =>
  g.protondb ? (TIER_RANK[g.protondb.toLowerCase()] ?? 0) : -1;

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );
}

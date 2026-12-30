const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const api = async (path, opts={}) => {
  const r = await fetch(path, {headers:{"Content-Type":"application/json"}, ...opts});
  const text = await r.text();
  try {
    const data = text ? JSON.parse(text) : {};
    if (r.ok === false && !data.error) data.error = "error " + r.status;
    return data;
  }
  catch (e) { return {error: text || ("error " + r.status)}; }
};
const ago = ts => {
  if (!ts) return "";
  const s = Math.round(Date.now()/1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return Math.round(s/60) + " min ago";
  if (s < 86400) return Math.round(s/3600) + " h ago";
  return new Date(ts*1000).toLocaleDateString();
};

let lastStatus = null;
let dismissed = null;
let updateState = null;
let updateTimer = null;
let containerTimer = null;

function showPage(name) {
  if (document.documentElement.classList.contains("no-jellyfin") && document.querySelector('a.jf-only[data-page="' + name + '"]')) name = "overview";
  document.querySelectorAll(".page").forEach(p => p.classList.toggle("hidden", p.id !== "page-" + name));
  document.querySelectorAll(".rail a, .rail-sheet-nav a").forEach(a => a.classList.toggle("on", a.dataset.page === name));
  const more = $("#railMore");
  if (more) more.classList.toggle("on", !!document.querySelector('.rail-extra[data-page="' + name + '"]'));
  closeRailMore();
  if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
  if (name === "updates") { loadUpdates(); loadContainers(); }
  if (name === "watchlist") loadWatchlist();
  if (name === "discovery") loadDiscovery();
  if (name === "household") loadHousehold();
  if (name === "manage") loadManage();
  if (name === "requests") loadPendingRequests();
  if (name === "settings") {
    const box = $("#updater-settings");
    if (box) box.scrollIntoView({block: "nearest"});
  }
}
function pageFromHash() {
  const name = (location.hash || "#overview").slice(1);
  return document.getElementById("page-" + name) ? name : "overview";
}
document.querySelectorAll("[data-page]").forEach(a => a.addEventListener("click", e => {
  e.preventDefault();
  showPage(a.dataset.page);
}));
window.addEventListener("hashchange", () => showPage(pageFromHash()));

// Only an explicit "not configured" hides anything; a failed request leaves the tabs alone.
async function hideJellyfinTabs() {
  const st = await api("/api/tv/watchlist/status").catch(() => null);
  if (!st || st.jellyfin_configured !== false) return;
  document.documentElement.classList.add("no-jellyfin");
  showPage(pageFromHash());
  loadPendingRequests();
}

function closeRailMore() {
  const sheet = $("#railSheet");
  const more = $("#railMore");
  if (sheet) {
    sheet.classList.add("hidden");
    sheet.hidden = true;
  }
  if (more) more.setAttribute("aria-expanded", "false");
}
function openRailMore() {
  const sheet = $("#railSheet");
  const more = $("#railMore");
  if (!sheet) return;
  sheet.classList.remove("hidden");
  sheet.hidden = false;
  if (more) more.setAttribute("aria-expanded", "true");
}
const railOrder = [...(document.querySelector(".rail") ? document.querySelector(".rail").children : [])];
function placeRail() {
  const rail = document.querySelector(".rail");
  const sheetNav = $("#railSheetNav");
  const more = $("#railMore");
  if (!rail || !sheetNav || !more) return;
  const mobile = typeof window.matchMedia === "function" && window.matchMedia("(max-width: 759px)").matches;
  if (mobile) {
    document.querySelectorAll(".rail-extra").forEach(link => sheetNav.appendChild(link));
  } else {
    railOrder.forEach(node => rail.appendChild(node));
    closeRailMore();
  }
}
placeRail();
window.addEventListener("resize", placeRail);
if ($("#railMore")) $("#railMore").onclick = () => {
  const sheet = $("#railSheet");
  if (sheet && !sheet.hidden) closeRailMore();
  else openRailMore();
};
if ($("#railMoreClose")) $("#railMoreClose").onclick = closeRailMore;
if ($("#railSheet")) $("#railSheet").addEventListener("click", e => {
  if (e.target.id === "railSheet") closeRailMore();
});
if ($("#railSheetNav")) $("#railSheetNav").addEventListener("click", e => {
  if (e.target.closest("a")) closeRailMore();
});

function renderStatus(st) {
  lastStatus = st;
  if (st.version) $("#ver").textContent = "v" + st.version;
  const hero = $("#heroTitle");
  const lead = $("#heroStatus");
  if (st.running) { hero.textContent = "Syncing now"; lead.textContent = "A sync is in progress."; }
  else if (st.problem) { hero.textContent = "Setup needed"; lead.textContent = st.problem; }
  else if (st.dry_run) { hero.textContent = "Dry run"; lead.textContent = "Syncing every " + st.interval_min + " min. Nothing is added yet."; }
  else { hero.textContent = "Syncing every " + st.interval_min + " min"; lead.textContent = "Watchlists are going to Sonarr and Radarr."; }

  const b = $("#banner");
  // A setup problem is already the headline; the banner is for dry run.
  if (st.dry_run && !st.problem) { b.classList.remove("hidden"); b.innerHTML = "<strong>Dry run is on.</strong> Nothing is being added yet. Check the list, then untick Dry run in Settings."; }
  else b.classList.add("hidden");

  const ac = st.action, box = $("#actionBox");
  if (ac && !(ac.state === "done" && dismissed === ac.user + ac.deleted.length)) {
    box.classList.remove("hidden");
    const verb = st.dry_run ? "Would delete" : "Deleted";
    box.innerHTML = ac.state === "running"
      ? `<strong>Excluding ${esc(ac.user)}…</strong> ${ac.total ? `deleting ${ac.deleted.length + ac.errors.length} of ${ac.total}` : ""}`
      : `<strong>${esc(ac.user)} is excluded.</strong> ${ac.deleted.length ? `${verb} ${ac.deleted.length}: ${ac.deleted.map(esc).join(", ")}.` : "Nothing was deleted."}
         ${ac.untagged.length ? `<div class="small muted">Kept for other users: ${ac.untagged.map(esc).join(", ")}</div>` : ""}
         ${ac.errors.map(e => `<div class="err">${esc(e)}</div>`).join("")}
         <div class="hero-row tight"><button class="link" id="dismissAct" type="button">Dismiss</button></div>`;
    const d = $("#dismissAct"); if (d) d.onclick = () => { dismissed = ac.user + ac.deleted.length; box.classList.add("hidden"); };
  } else box.classList.add("hidden");

  const a = st.account;
  $("#syncBtn").disabled = !a || !!st.running;
  $("#acctBox").innerHTML = a
    ? `<div class="acct">${a.thumb ? `<img src="${esc(a.thumb)}" alt="">` : ""}<div><div><strong>${esc(a.username)}</strong></div>
       <div class="small muted">Signed in. Reading your watchlist and your friends'.</div></div></div>
       <div class="hero-row tight"><button id="logoutBtn" class="ghost" type="button">Sign out</button></div>`
    : `<p class="small muted">Sign in with the Plex account that owns the server. Plex opens in a new window.</p>
       <button class="primary" id="loginBtn" type="button">Sign in with Plex</button><div id="loginMsg" class="small muted"></div>`;
  if (a) $("#logoutBtn").onclick = logout; else $("#loginBtn").onclick = login;

  const r = st.last_run || {};
  if (r.skipped) $("#runBox").innerHTML = r.skipped === st.problem ? "" : `<span class="muted">${esc(r.skipped)}</span>`;
  else if (r.started) {
    const verb = r.dry_run ? "Would add" : "Added";
    const list = [...(r.added_series||[]), ...(r.added_movies||[])];
    $("#runBox").innerHTML = `
      <div class="stats">
        <div class="stat"><div class="n">${r.shows ?? 0}</div><div class="l">shows watchlisted</div></div>
        <div class="stat"><div class="n">${r.movies ?? 0}</div><div class="l">movies watchlisted</div></div>
        <div class="stat"><div class="n">${list.length}</div><div class="l">${esc(verb.toLowerCase())}</div></div>
      </div>
      <div class="small muted">${ago(r.started)} · took ${r.duration_s ?? "?"}s</div>
      ${list.length ? `<div class="small">${verb}: ${list.map(esc).join(", ")}</div>` : ""}
      ${(r.errors||[]).map(e => `<div class="err">${esc(e)}</div>`).join("")}`;
  }

  const recent = (st.recent || []).filter(x => x.result === "added" || x.result === "auto-requested").slice(0, 8);
  $("#recentBox").innerHTML = recent.length
    ? recent.map(x => `<div class="poster">${x.poster
        ? `<div class="art"><img src="${esc(x.poster)}" alt=""></div><div class="name">${esc(x.title)}</div>`
        : `<div class="art"><span>${esc(x.title)}</span></div>`}</div>`).join("")
    : `<span class="muted small">Nothing yet.</span>`;

  const up = st.updates || {};
  const card = $("#ovUpdate");
  const latestVer = up.latest || "";
  const onTv = up.installed || "unknown";
  card.innerHTML = up.check_error
    ? `<div class="err">${esc(up.check_error)}</div>`
    : `<div>On the TV <strong>${esc(onTv)}</strong></div><div class="small muted">Latest ${esc(latestVer || "not checked")}</div>`;
  const ib = $("#ovInstall");
  // Install only when there is something new and a TV to send it to.
  ib.classList.toggle("hidden", !up.busy && !up.update_available);
  ib.disabled = !latestVer || up.busy || !up.tv_ip;
  ib.textContent = up.busy ? "Installing…" : "Install " + latestVer;
  if (!up.check_error && latestVer && !up.update_available && !up.busy) card.innerHTML += `<div class="small ok">Up to date</div>`;
  else if (!up.check_error && up.update_available && !up.tv_ip) card.innerHTML += `<div class="small muted">Set the TV address in Settings to install.</div>`;

  if (st.users && st.users.length) {
    const note = {ok:"", private:"Watchlist is private. They need to set Watchlist visibility to Friends in their Plex privacy settings", excluded:"Excluded in settings"};
    $("#usersBox").innerHTML = `<div class="list"><div class="rowitem head"><span>User</span><span class="hide-sm">Role</span><span>Watchlist</span><span></span></div>${
      st.users.map(u => `<div class="rowitem"><div><strong>${esc(u.name)}</strong>
        <div class="small muted">${esc(u.role)}</div>
        <span class="chip ${esc(u.status)}">${u.status === "ok" ? "readable" : esc(u.status)}</span>
        ${note[u.status] ? `<div class="small muted">${esc(note[u.status])}</div>` : ""}</div>
        <div class="hide-sm muted">${esc(u.role)}</div>
        <div>${esc(u.items ?? "—")}</div>
        <div>${u.status === "excluded"
          ? `<button class="link" type="button" data-include="${esc(u.name)}">Include again</button>`
          : `<button class="link" type="button" data-exclude="${esc(u.name)}">Exclude…</button>`}</div></div>`).join("")}</div>`;
    $("#usersBox").querySelectorAll("[data-exclude]").forEach(b => b.onclick = () => openExclude(b.dataset.exclude));
    $("#usersBox").querySelectorAll("[data-include]").forEach(b => b.onclick = () => includeUser(b.dataset.include));
  }

  const f = $("#userFilter"), cur = f.value;
  const names = [...new Set((st.recent||[]).flatMap(x => x.users ? x.users.split(",") : []))].sort();
  f.innerHTML = `<option value="">Everyone</option>` + names.map(n => `<option value="${esc(n)}" ${n===cur?"selected":""}>${esc(n)}</option>`).join("");
  renderRequests();
}

async function loadPendingRequests() {
  const box = $("#pendingBox");
  if (!box) return;
  const data = await api("/api/requests/pending");
  if (!data || data.error) {
    box.innerHTML = `<span class="muted small">${esc((data && data.error) || "Could not load pending requests.")}</span>`;
    return;
  }
  const rows = data.items || [];
  const card = $("#pendingCard");
  if (card) {
    const hide = document.documentElement.classList.contains("no-jellyfin") && !rows.length;
    card.classList.toggle("hidden", hide);
  }
  box.innerHTML = rows.length ? rows.map(item =>
    `<div class="rowitem"><div><strong>${esc(item.title || "Untitled")}</strong>
      <div class="small muted">${esc(item.name || "Profile")} · ${esc(item.kind)}</div></div>
      <div class="wl-actions"><button class="primary" type="button" data-approve="${item.id}">Approve</button>
      <button class="ghost" type="button" data-deny="${item.id}">Deny</button></div></div>`
  ).join("") : `<span class="muted small">No requests waiting.</span>`;
}

function renderRequests() {
  const st = lastStatus; if (!st) return;
  loadPendingRequests();
  const who = $("#userFilter").value;
  const rows = (st.recent||[]).filter(x => !who || (x.users||"").split(",").includes(who));
  $("#reqBox").innerHTML = rows.length
    ? `<div class="rowitem head"><span>Title</span><span class="hide-sm">Where</span><span>Who</span><span>Result</span></div>` +
      rows.map(x => `<div class="rowitem"><div><strong>${esc(x.title)}</strong><div class="small muted">${ago(x.ts)}</div></div>
        <div class="hide-sm muted">${x.service === "sonarr" ? "Sonarr" : "Radarr"}</div>
        <div>${esc((x.users||"").split(",").join(", "))}</div>
        <div><span class="chip ${x.result === "added" || x.result === "auto-requested" ? "ok" : ""}">${({added:"added", requested:"requested", "auto-requested":"auto-requested", deleted:"deleted"})[x.result] || "already there"}</span></div></div>`).join("")
    : `<span class="muted small">Nothing yet.</span>`;
}

function renderTvErrors(data) {
  if (!data) return;
  const logs = data.logs || [];
  $("#tvErrBox").innerHTML = logs.length
    ? logs.map(x => `<div class="rowitem">
        <div><span class="chip ${x.level === "error" ? "bad" : "warn"}">${esc(x.level)}</span>
          <div class="small">${esc(x.message)}</div></div>
        <div class="small">${esc(x.where || "—")}</div>
        <div class="muted small">${esc(x.device || "—")}${x.version ? ` (${esc(x.version)})` : ""}</div>
        <div class="muted small">${ago(x.ts)} · ${esc(x.ip || "—")}</div></div>`).join("")
    : `<span class="muted small">No TV errors recorded.</span>`;

  const perf = data.perf || [];
  $("#tvPerfBox").innerHTML = perf.length
    ? perf.map(x => `<div class="rowitem">
        <div class="small">${esc(x.message)}</div>
        <div class="small">${esc(x.where || "—")}</div>
        <div class="muted small">${esc(x.device || "—")}</div>
        <div class="muted small">${ago(x.ts)} · ${esc(x.ip || "—")}</div></div>`).join("")
    : `<span class="muted small">No TV performance entries recorded.</span>`;

  const af = data.auto_fetches || [];
  $("#autoFetchBox").innerHTML = af.length
    ? af.map(x => `<div class="rowitem">
        <div>${esc(x.tmdb)}</div>
        <div class="muted small">${esc(x.trigger)}</div>
        <div><span class="chip ${x.status === "added" ? "ok" : (["low-space", "quota-reached", "unavailable", "space-unavailable", "trigger-conflict"].includes(x.status) ? "bad" : "")}">${esc(x.status)}</span></div>
        <div class="muted small">${ago(x.ts || x.time)}</div></div>`).join("")
    : `<span class="muted small">No auto-fetch decisions recorded.</span>`;
}

function sizeOf(n) {
  n = Number(n) || 0;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : Math.round(n)) + " " + units[i];
}

function renderCleanup(data) {
  if (!data) return;
  const note = $("#cleanupNote");
  const bits = [];
  if (data.watch_note) bits.push(data.watch_note);
  const sum = data.summary || {};
  if (sum.at) {
    const verb = sum.dry_run ? "Would free" : "Freed";
    bits.push(`${verb} ${sizeOf(sum.freed)}` + (sum.deleted && sum.deleted.length ? ": " + sum.deleted.join(", ") : "") + " · " + ago(sum.at));
  }
  note.textContent = bits.join(" ") || (data.enabled ? "Nothing is queued for deletion." : "Cleanup is off. Turn a rule on under Settings.");
  const rows = data.pending || [];
  $("#cleanupBox").innerHTML = rows.length
    ? rows.map(x => `<div class="rowitem"><div><strong>${esc(x.title)}</strong><div class="small muted">${esc(x.why)}</div></div>
        <div class="muted">${sizeOf(x.size)}</div>
        <div class="muted small">${x.last_watched ? ago(x.last_watched) : "—"}</div>
        <div><button class="link" type="button" data-keep="${esc(x.service)}:${esc(x.id)}:${x.season == null ? -1 : esc(x.season)}">Keep</button></div></div>`).join("")
    : `<span class="muted small">Nothing is queued for deletion.</span>`;
  $("#cleanupBox").querySelectorAll("[data-keep]").forEach(b => b.onclick = () => keepTitle(b.dataset.keep, true));
  const kept = data.kept || [];
  $("#cleanupKept").innerHTML = kept.length
    ? `<div class="small muted">Kept</div>` + kept.map(x => `<div class="rowitem"><div>${esc(x.title || (x.service + " " + x.id))}${x.season == null ? "" : " S" + String(x.season).padStart(2, "0")}</div>
        <div></div><div></div>
        <div><button class="link" type="button" data-unkeep="${esc(x.service)}:${esc(x.id)}:${x.season == null ? -1 : esc(x.season)}">Remove</button></div></div>`).join("")
    : "";
  $("#cleanupKept").querySelectorAll("[data-unkeep]").forEach(b => b.onclick = () => keepTitle(b.dataset.unkeep, false));
}

async function keepTitle(key, keep) {
  const [service, id, season] = key.split(":");
  await api(keep ? "/api/cleanup/keep" : "/api/cleanup/unkeep", {method:"POST", body: JSON.stringify({
    service, id: Number(id), season: Number(season)})});
  try { renderCleanup(await api("/api/cleanup")); } catch (e) {}
}

function paintUpdates(s) {
  updateState = s;
  if (!s) return;
  $("#upInstalled").textContent = s.installed || "unknown";
  $("#upLatest").textContent = s.latest ? s.latest.version : "—";
  $("#upNotes").textContent = s.latest && s.latest.notes ? s.latest.notes : "";
  const b = $("#upInstall");
  b.disabled = s.busy || !s.latest || !s.tv_ip;
  b.textContent = s.busy ? "Installing…" : s.latest ? (s.update_available ? "Install " + s.latest.version : "Reinstall " + s.latest.version) : "Install";
  const m = $("#upMsg");
  if (s.busy) { m.className = "small"; m.textContent = "Working. The app on the TV will close and reopen."; }
  else if (s.last) { m.className = "small " + (s.last.ok ? "ok" : "bad"); m.textContent = s.last.message; }
  else if (s.check_error) { m.className = "small bad"; m.textContent = s.check_error; }
  else m.textContent = s.tv_ip ? "" : "Set the TV address under Settings before installing.";
  $("#upLog").textContent = (s.log || []).slice().reverse().join("\n");
  const cert = s.certificate || {};
  $("#certText").textContent = cert.detail || (cert.present ? "Certificate saved." : "No certificate uploaded.");
  $("#certText").className = "small " + (cert.covers_tv ? "ok" : "muted");
  if (s.busy && !updateTimer) updateTimer = setInterval(loadUpdates, 2000);
  if (!s.busy && updateTimer) { clearInterval(updateTimer); updateTimer = null; }
}

async function loadUpdates() {
  try { paintUpdates(await api("/api/updates/status")); } catch (e) { $("#upMsg").textContent = e.message; }
}

function fmtBytes(n) {
  if (n == null || n === "" || isNaN(n)) return "—";
  const u = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0;
  n = Number(n);
  while (Math.abs(n) >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  const digits = i === 0 ? 0 : (n < 10 ? 1 : 0);
  return n.toFixed(digits) + " " + u[i];
}

function meter(pct) {
  // A <progress> because the page's CSP blocks inline styles.
  const n = Math.max(0, Math.min(100, Number(pct) || 0));
  return `<progress class="meter" max="100" value="${n}" aria-hidden="true"></progress>`;
}

function renderDash(data) {
  const host = $("#statusHost");
  const list = $("#statusServices");
  const msg = $("#statusMsg");
  if (!host || !list || !msg) return;
  if (!data || data.error) {
    msg.textContent = (data && data.error) || "Status is unavailable.";
    return;
  }
  msg.textContent = "";
  const cpu = data.cpu || {};
  const mem = data.memory || {};
  const load = Array.isArray(cpu.load) ? cpu.load : null;
  const memPct = mem.total ? Math.round((mem.used / mem.total) * 100) : null;
  const disks = Array.isArray(data.disks) ? data.disks : [];
  const diskCards = disks.map(d => {
    if (d.error) {
      return `<div class="status-card"><div class="name">${esc(d.path || "Disk")}</div>
        <div class="state">Unavailable</div>
        <div class="small muted">${esc(d.error)}</div></div>`;
    }
    const used = (d.total || 0) - (d.free || 0);
    const pct = d.total ? Math.round((used / d.total) * 100) : 0;
    return `<div class="status-card"><div class="name">${esc(d.path || "Disk")}</div>
      <div class="n">${esc(fmtBytes(d.free))}</div>
      <div class="small muted">free of ${esc(fmtBytes(d.total))}</div>
      ${meter(pct)}</div>`;
  }).join("");
  host.innerHTML = `
    <div class="status-card"><div class="name">CPU load</div>
      <div class="n">${load ? esc(load[0]) : "—"}</div>
      <div class="small muted">${load ? esc(load.join(" · ")) + " · 1 / 5 / 15 min" : esc(cpu.error || "Unavailable")}</div></div>
    <div class="status-card"><div class="name">Memory used</div>
      <div class="n">${mem.used == null ? "—" : esc(fmtBytes(mem.used))}</div>
      <div class="small muted">${mem.total == null ? esc(mem.error || "Unavailable") : esc(fmtBytes(mem.used)) + " of " + esc(fmtBytes(mem.total))}</div>
      ${memPct == null ? "" : meter(memPct)}</div>
    ${diskCards || `<div class="status-card"><div class="name">Disk</div><div class="small muted">No disk path is configured.</div></div>`}`;
  const services = Array.isArray(data.services) ? data.services : [];
  list.innerHTML = services.map(s => {
    const up = !!s.up;
    const label = up ? "Up" : "Down";
    const latency = up && s.latency_ms != null ? `${esc(s.latency_ms)} ms` : (up ? "Responding" : "No reply");
    return `<li class="status-card ${up ? "up" : "down"}">
      <div class="name">${esc(s.name)}</div>
      <div class="state">${label}</div>
      <div class="small muted">${latency}</div>
    </li>`;
  }).join("");
}

function paintContainers(s) {
  const off = $("#cuOff");
  const on = $("#cuOn");
  if (!off || !on) return;
  if (!s || s.present === false) {
    clearInterval(containerTimer);
    containerTimer = null;
    off.classList.remove("hidden");
    on.classList.add("hidden");
    return;
  }
  off.classList.add("hidden");
  on.classList.remove("hidden");
  const status = $("#cuStatus");
  if (s.check_error) status.textContent = s.check_error;
  else if (s.checking) status.textContent = "Checking…";
  else status.textContent = s.checked ? ("Checked " + ago(s.checked)) : "No check yet.";
  const list = $("#cuList");
  list.textContent = "";
  const items = s.items || [];
  if (!items.length) {
    const empty = document.createElement("span");
    empty.className = "muted small";
    empty.textContent = "No containers reported.";
    list.appendChild(empty);
  } else {
    items.forEach(it => {
      const row = document.createElement("div");
      row.className = "cu-row";
      const left = document.createElement("div");
      const name = document.createElement("strong");
      name.textContent = it.name || "";
      const image = document.createElement("div");
      image.className = "small muted";
      image.textContent = it.image || "";
      left.appendChild(name);
      left.appendChild(image);
      const mid = document.createElement("div");
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = it.message || it.state || "unknown";
      mid.appendChild(chip);
      row.appendChild(left);
      row.appendChild(mid);
      list.appendChild(row);
    });
  }
  const busy = !!s.checking;
  if (busy && !containerTimer) containerTimer = setInterval(loadContainers, 2000);
  if (!busy && containerTimer) { clearInterval(containerTimer); containerTimer = null; }
}

async function loadContainers() {
  try {
    const s = await api("/api/containers");
    if (s && s.error && s.present === undefined) {
      paintContainers({present: false});
      const off = $("#cuOff");
      if (off) off.textContent = s.error;
      return;
    }
    paintContainers(s);
  } catch (e) {
    const off = $("#cuOff");
    if (off) off.textContent = e.message || "Could not read container checks.";
  }
}

if ($("#cuCheck")) $("#cuCheck").onclick = () => loadContainers();

async function refresh() {
  try { renderStatus(await api("/api/status")); } catch (e) {}
  try { renderTvErrors(await api("/api/tv-errors")); } catch (e) {}
  try { renderCleanup(await api("/api/cleanup")); } catch (e) {}
  loadDash();
}

let dashBusy = false;
async function loadDash() {
  if (dashBusy) return;
  dashBusy = true;
  try { renderDash(await api("/api/dash")); } catch (e) { renderDash({error: "Status is unavailable."}); }
  dashBusy = false;
}

async function login() {
  const win = window.open("about:blank", "plexauth", "width=600,height=720");
  const msg = $("#loginMsg");
  msg.textContent = "Opening Plex…";
  const pin = await api("/api/plex/pin", {method:"POST"});
  if (pin.error) { msg.textContent = pin.error; if (win) win.close(); return; }
  if (win) win.location = pin.url; else window.open(pin.url, "_blank");
  msg.textContent = "Waiting for you to sign in to Plex…";
  const until = Date.now() + 10*60*1000;
  while (Date.now() < until) {
    await new Promise(r => setTimeout(r, 2000));
    const res = await api("/api/plex/pin/" + pin.id, {method:"POST"});
    if (res.done) { if (win && !win.closed) win.close(); refresh(); return; }
    if (res.error) { msg.textContent = res.error; return; }
  }
  msg.textContent = "Timed out. Try again.";
}

const dlg = $("#exDlg");
let exUser = null;
async function openExclude(name) {
  exUser = name;
  const plan = await api("/api/users/" + encodeURIComponent(name) + "/plan");
  const li = arr => arr.map(x => `<li>${esc(x.title)} <span class="muted small">· ${x.service === "sonarr" ? "Sonarr" : "Radarr"}</span></li>`).join("");
  const n = (plan.delete || []).length;
  $("#exBody").innerHTML = `
    <h3>Exclude ${esc(name)}?</h3>
    <p class="small muted">Their watchlist will stop syncing. You can include them again later.</p>
    ${n ? `<label class="optbox"><input type="checkbox" id="exDelete" checked>
             <span><strong>Also delete ${n} title${n > 1 ? "s" : ""} they requested</strong>, including the downloaded files${plan.dry_run ? " (dry run is on, so nothing will actually be deleted)" : ""}.</span></label>
           <ul>${li(plan.delete)}</ul>`
        : `<p class="small">Nothing to delete. No titles were added only because of ${esc(name)}.</p>`}
    ${plan.keep && plan.keep.length ? `<div class="small muted">Kept because someone else wants them too:</div>
           <ul class="small">${plan.keep.map(x => `<li>${esc(x.title)} <span class="muted">· ${x.others.map(esc).join(", ")}</span></li>`).join("")}</ul>` : ""}
    <p class="small muted">Only titles watchlist-sync added are ever deleted. Anything that was already in your library stays.</p>`;
  const go = $("#exGo");
  const sync = () => { const c = $("#exDelete"); go.textContent = c && c.checked ? `Exclude and delete ${n}` : "Exclude only"; };
  sync(); const c = $("#exDelete"); if (c) c.onchange = sync;
  dlg.showModal();
}
$("#exCancel").onclick = () => dlg.close();
$("#exGo").onclick = async () => {
  const c = $("#exDelete");
  dlg.close();
  const res = await api("/api/users/" + encodeURIComponent(exUser) + "/exclude", {method:"POST", body: JSON.stringify({delete: !!(c && c.checked)})});
  if (res.error) alert(res.error);
  dismissed = null; refresh(); loadSettings();
};
async function includeUser(name) {
  await api("/api/users/" + encodeURIComponent(name) + "/include", {method:"POST", body:"{}"});
  refresh(); loadSettings();
}
async function logout() {
  if (!confirm("Sign out of Plex? Syncing stops until you sign in again.")) return;
  await api("/api/plex/logout", {method:"POST"}); refresh();
}

const form = $("#settings");
function fillSelect(name, options, current, placeholder) {
  const sel = form.elements[name];
  const opts = options.slice();
  if (current && !opts.some(o => o.value === current)) opts.unshift({value: current, label: current});
  sel.innerHTML = `<option value="">${esc(placeholder)}</option>` + opts.map(o =>
    `<option value="${esc(o.value)}" ${o.value === current ? "selected" : ""}>${esc(o.label)}</option>`).join("");
}
let settings = {};
let settingsLoaded = false;
async function loadSettings() {
  settings = await api("/api/settings");
  if (settings.error) return;
  for (const el of form.elements) {
    if (!el.name) continue;
    if (el.type === "checkbox") el.checked = !!settings[el.name];
    else if (el.type === "password") el.placeholder = settings[el.name + "_set"] ? "Saved. Leave blank to keep it." : el.placeholder;
    else if (el.tagName !== "SELECT" || el.options.length) el.value = settings[el.name] ?? "";
  }
  for (const svc of ["sonarr","radarr"]) {
    fillSelect(svc + "_quality_profile", [], settings[svc + "_quality_profile"], "First profile (press Test to choose)");
    fillSelect(svc + "_root_folder", [], settings[svc + "_root_folder"], "First root folder (press Test to choose)");
  }
  fillSelect("sonarr_anime_root_folder", [], settings.sonarr_anime_root_folder, "Off: anime is added like any show");
  fillSelect("sonarr_anime_quality_profile", [], settings.sonarr_anime_quality_profile, "Same profile as other shows");
  form.elements.sonarr_monitor.value = settings.sonarr_monitor;
  form.elements.sonarr_series_type.value = settings.sonarr_series_type;
  form.elements.radarr_min_availability.value = settings.radarr_min_availability;
  settingsLoaded = true;
}

form.querySelectorAll("[data-test]").forEach(btn => btn.onclick = async () => {
  const svc = btn.dataset.test, out = $("#test-" + svc);
  out.className = "testline muted"; out.textContent = "Testing…";
  if (svc === "ntfy" || svc === "discord") {
    const res = await api("/api/test/notify", {method:"POST", body: JSON.stringify({
      channel: svc,
      ntfy_url: form.elements.ntfy_url.value,
      ntfy_token: form.elements.ntfy_token.value,
      discord_webhook: form.elements.discord_webhook.value,
    })});
    out.className = "testline " + (res.ok ? "ok" : "bad");
    out.textContent = res.ok ? "Sent" : (res.error || "Failed");
    return;
  }
  const res = await api("/api/test/" + svc, {method:"POST", body: JSON.stringify({
    url: form.elements[svc + "_url"].value, api_key: form.elements[svc + "_api_key"].value})});
  if (!res.ok) { out.className = "testline bad"; out.textContent = res.error || "Failed"; return; }
  out.className = "testline ok"; out.textContent = "Connected" + (res.version ? " · v" + res.version : "");
  if (res.profiles) {
    const curP = form.elements[svc + "_quality_profile"].value, curR = form.elements[svc + "_root_folder"].value;
    fillSelect(svc + "_quality_profile", res.profiles.map(p => ({value:p.name, label:p.name})), curP, "First profile");
    fillSelect(svc + "_root_folder", res.roots.map(p => ({value:p, label:p})), curR, "First root folder");
    if (svc === "sonarr") {
      fillSelect("sonarr_anime_root_folder", res.roots.map(p => ({value:p, label:p})),
                 form.elements.sonarr_anime_root_folder.value, "Off: anime is added like any show");
      fillSelect("sonarr_anime_quality_profile", res.profiles.map(p => ({value:p.name, label:p.name})),
                 form.elements.sonarr_anime_quality_profile.value, "Same profile as other shows");
    }
  }
});

form.onsubmit = async e => {
  e.preventDefault();
  // Posting an unfilled form would overwrite every stored setting with blanks.
  if (!settingsLoaded) {
    $("#saveMsg").textContent = "Settings did not load. Loading them again, then save.";
    await loadSettings();
    return;
  }
  const data = {};
  for (const el of form.elements) {
    if (!el.name) continue;
    data[el.name] = el.type === "checkbox" ? el.checked : el.value;
  }
  const msg = $("#saveMsg"); msg.textContent = "Saving…";
  const res = await api("/api/settings", {method:"POST", body: JSON.stringify(data)});
  if (res.error) { msg.textContent = res.error; return; }
  form.querySelectorAll("input[type=password]").forEach(i => i.value = "");
  await loadSettings();
  msg.textContent = "Saved. Syncing now.";
  setTimeout(() => msg.textContent = "", 4000);
  refresh();
};

async function startInstall() {
  const version = updateState && updateState.latest ? updateState.latest.version : undefined;
  const res = await api("/api/updates/install", {method:"POST", body: JSON.stringify(version ? {version} : {})});
  if (res.error) $("#upMsg").textContent = res.error;
  loadUpdates();
}
$("#syncBtn").onclick = async () => { await api("/api/sync", {method:"POST"}); setTimeout(refresh, 800); };
$("#ovInstall").onclick = () => { showPage("updates"); startInstall(); };
$("#upInstall").onclick = startInstall;
$("#upCheck").onclick = async () => {
  $("#upMsg").textContent = "Checking…";
  try { paintUpdates(await api("/api/updates/check", {method:"POST", body:"{}"})); }
  catch (e) { $("#upMsg").textContent = e.message; }
};
$("#userFilter").onchange = renderRequests;
$("#certFile").onchange = async () => {
  const file = $("#certFile").files[0];
  if (!file) return;
  $("#certText").textContent = "Uploading…";
  const r = await fetch("/api/updates/certificate", {method:"POST", headers:{"Content-Type":"application/zip"}, body: await file.arrayBuffer()});
  const res = await r.json().catch(() => ({}));
  $("#certText").textContent = res.error || (res.ok ? "Certificate saved." : "Upload failed.");
  $("#certFile").value = "";
  loadUpdates();
};
$("#certCheck").onclick = async () => {
  $("#certText").textContent = "Checking the TV…";
  const res = await api("/api/updates/certificate/check", {method:"POST", body:"{}"});
  $("#certText").textContent = res.detail || res.error || "No answer.";
  $("#certText").className = "small " + (res.covers_tv ? "ok" : "bad");
};

let wlToken = "";
let wlProfile = null;
let wlLookup = false;

// Discard replies for an earlier profile, including late search and restore responses.
let wlGeneration = 0;
async function wlApi(path, opts={}) {
  const generation = wlGeneration;
  const keepForbidden = opts.keepForbidden === true;
  const fetchOpts = Object.assign({}, opts);
  delete fetchOpts.keepForbidden;
  const headers = {"Content-Type": "application/json"};
  if (wlToken && (path.startsWith("/api/tv/watchlist") || path.startsWith("/api/tv/household") || path.startsWith("/api/tv/upcoming") || path.startsWith("/api/tv/calendar") || path.startsWith("/api/tv/manage"))) headers["X-Emby-Token"] = wlToken;
  try {
    const r = await fetch(path, {...fetchOpts, headers});
    const data = await r.json().catch(() => ({error: "Unexpected server response (" + r.status + ")"}));
    if (generation !== wlGeneration) return null;
    if (wlToken && r.status === 401) {
      wlClearAuth();
      $("#wlLoginMsg").textContent = data.error || "Please sign in again.";
      return null;
    }
    if (wlToken && r.status === 403) {
      if (keepForbidden) return {error: data.error || "Request failed (403)", status: 403};
      wlClearAuth();
      $("#wlLoginMsg").textContent = data.error || "Please sign in again.";
      return null;
    }
    return r.ok ? data : {error: data.error || "Request failed (" + r.status + ")"};
  } catch {
    return generation === wlGeneration ? {error: "Could not reach Orama Server. Try again."} : null;
  }
}
let wlImportBusy = false;
let wlImportHold = null;
let wlGreekSeq = 0;
let wlGreekOpen = null;

function wlProfileId() {
  return wlProfile && wlProfile.id ? String(wlProfile.id) : "";
}
function wlGreekAlive(seq, generation, profileId) {
  return seq === wlGreekSeq && generation === wlGeneration && !!wlToken && wlProfileId() === profileId;
}
function wlClearGreek() {
  wlGreekSeq++;
  wlGreekOpen = null;
  document.querySelectorAll("[data-wl-greek-panel]").forEach(panel => {
    panel.classList.add("hidden");
    panel.innerHTML = "";
  });
  document.querySelectorAll("[data-wl-subs]").forEach(btn => btn.setAttribute("aria-expanded", "false"));
}
function wlClearImportHold() {
  wlImportHold = null;
  wlImportBusy = false;
  const cont = $("#wlImportContinue");
  if (cont) cont.classList.add("hidden");
}
function wlClearAuth() {
  wlGeneration++;
  wlToken = "";
  wlProfile = null;
  wlClearImportHold();
  wlClearGreek();
  $("#wlLogin").reset();
  for (const id of ["wlQuery", "wlManualId", "wlManualTitle", "wlRestore"]) $("#"+id).value = "";
  for (const id of ["wlSearchBox", "wlLoginMsg", "wlFindMsg", "wlIoMsg", "wlWho", "wlImportMsg"]) $("#"+id).textContent = "";
  const importCard = $("#wlImportCard");
  if (importCard) importCard.classList.add("hidden");
  renderWatchlistAuth();
  renderWatchlistItems([]);
  wlOpenList = 0;
  if ($("#wlListsBox")) $("#wlListsBox").innerHTML = `<span class="muted small">No custom lists yet.</span>`;
  if ($("#wlListItems")) $("#wlListItems").innerHTML = "";
  if ($("#wlListsMsg")) $("#wlListsMsg").textContent = "";
  if ($("#wlAvailMsg")) $("#wlAvailMsg").textContent = "";
  if ($("#mgDiagList")) $("#mgDiagList").innerHTML = "";
  if ($("#mgLibList")) $("#mgLibList").innerHTML = "";
  if ($("#mgLibMsg")) $("#mgLibMsg").textContent = "";
  if (typeof clearDiscoveryState === "function") clearDiscoveryState();
  else if (typeof renderDiscoveryGate === "function") renderDiscoveryGate();
  if (typeof clearHouseholdState === "function") clearHouseholdState();
  else if (typeof renderHouseholdGate === "function") renderHouseholdGate();
}
function renderWatchlistGate(st) {
  const gate = $("#wlGate"), appBox = $("#wlApp");
  if (!st.password_set) {
    gate.classList.remove("hidden");
    appBox.classList.add("hidden");
    gate.innerHTML = `<strong>Password required.</strong> Set <span class="chip">UI_PASSWORD</span> to use the Jellyfin watchlist.`;
    return false;
  }
  if (!st.jellyfin_configured) {
    gate.classList.remove("hidden");
    appBox.classList.add("hidden");
    gate.innerHTML = `<strong>Jellyfin is not configured.</strong> Set <span class="chip">JELLYFIN_URL</span> on the server.`;
    return false;
  }
  gate.classList.add("hidden");
  appBox.classList.remove("hidden");
  wlLookup = !!st.lookup;
  $("#wlSearch").disabled = !wlLookup;
  $("#wlQuery").placeholder = wlLookup ? "Search movies or shows" : "Lookup is unavailable; save by id";
  return true;
}
function renderWatchlistAuth() {
  const signedIn = !!wlToken && !!wlProfile;
  $("#wlSignedOut").classList.toggle("hidden", signedIn);
  $("#wlSignedIn").classList.toggle("hidden", !signedIn);
  $("#wlFindCard").classList.toggle("hidden", !signedIn);
  $("#wlListCard").classList.toggle("hidden", !signedIn);
  if ($("#wlListsCard")) $("#wlListsCard").classList.toggle("hidden", !signedIn);
  if (!signedIn) $("#wlImportCard").classList.add("hidden");
  if (signedIn) {
    $("#wlWho").textContent = wlProfile.name || "Signed in";
    $("#wlWhoNote").textContent = "This list belongs to the verified Jellyfin profile.";
  }
}
function greekLabel(code) {
  return {
    full: "Greek subtitles",
    forced: "Forced Greek only",
    none: "No Greek subtitles",
    unknown: "Greek status unknown",
  }[code] || "Greek status unknown";
}
function greekChip(code) {
  if (code === "full") return "ok";
  if (code === "forced") return "warn";
  return "";
}
function watchLabel(watch) {
  if (!watch || !watch.status) return "";
  const attempts = Number(watch.attempts || 0);
  const max = Number(watch.max_attempts || 0);
  if (watch.status === "searching" || watch.status === "pending") {
    return max ? `Searching (${attempts}/${max})` : "Searching";
  }
  if (watch.status === "ready") return "Ready";
  if (watch.status === "forced") return "Forced only";
  if (watch.status === "unavailable") return "Unavailable";
  return watch.status;
}
function watchChip(status) {
  if (status === "ready") return "ok";
  if (status === "forced" || status === "searching" || status === "pending") return "warn";
  return "";
}
function greekNeedsRetry(res) {
  const watch = res && res.watch;
  if (watch && (watch.status === "forced" || watch.status === "unavailable")) return true;
  const versions = Array.isArray(res && res.versions) ? res.versions : [];
  if (versions.length) return versions.some(v => v.greek === "none" || v.greek === "forced");
  const code = (res && res.greek) || "";
  return code === "none" || code === "forced" || code === "unavailable";
}
function wlGreekWatch(res, retryAttrs) {
  const watch = res && res.watch;
  const label = watchLabel(watch);
  const retry = greekNeedsRetry(res)
    ? `<button class="link" type="button" data-wl-retry="${esc(retryAttrs)}">Retry Greek subtitles</button>`
    : "";
  if (!label && !retry) return "";
  return `<div class="wl-greek-watch">${label ? `<span class="chip ${watchChip(watch.status)}">${esc(label)}</span>` : ""}${retry}</div>`;
}
function wlWatchlistTitle(kind, id) {
  const item = document.querySelector(`[data-wl-item="${kind}:${id}"]`);
  const strong = item && item.querySelector("strong");
  return strong ? String(strong.textContent || "").trim() : "";
}
function wlBindRetry(panel, payload, refresh) {
  const btn = panel && panel.querySelector("[data-wl-retry]");
  if (!btn) return;
  btn.onclick = async () => {
    const seq = wlGreekSeq;
    const generation = wlGeneration;
    const profileId = wlProfileId();
    btn.disabled = true;
    const res = await wlApi("/api/tv/watchlist/subtitles/retry", {method: "POST", body: JSON.stringify(payload)});
    if (!wlGreekAlive(seq, generation, profileId) || !panel.isConnected) return;
    btn.disabled = false;
    if (!res) return;
    if (res.error) {
      const live = panel.querySelector(".wl-greek-result") || panel;
      const err = live.querySelector(".wl-greek-retry-msg");
      if (err) err.innerHTML = `<span class="err">${esc(res.error)}</span>`;
      else live.insertAdjacentHTML("beforeend", `<div class="err wl-greek-retry-msg">${esc(res.error)}</div>`);
      return;
    }
    if (refresh) await refresh();
  };
}
function wlImportSummary(res, totals) {
  const added = totals ? totals.added : (res.added || 0);
  const skipped = totals ? totals.skipped : (res.skipped || 0);
  const unmatched = totals ? totals.unmatched : (res.unmatched || 0);
  const errors = totals ? totals.errors : (res.errors || 0);
  let text = `Imported ${added}, skipped ${skipped}, unmatched ${unmatched}, errors ${errors}`;
  if (res.truncated) text += ". More titles remain. Continue to import the next batch.";
  else text += ".";
  return text;
}
function wlPaintImport() {
  const card = $("#wlImportCard");
  const btn = $("#wlImport");
  const cont = $("#wlImportContinue");
  const msg = $("#wlImportMsg");
  if (!card || !btn || !cont || !msg) return;
  if (!wlToken || !wlProfile) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  const hold = wlImportHold && wlImportHold.profileId === wlProfileId() ? wlImportHold : null;
  const available = hold ? hold.available : false;
  btn.disabled = wlImportBusy || !available;
  const canContinue = !!(hold && hold.truncated && typeof hold.nextOffset === "number" && available && !wlImportBusy);
  cont.classList.toggle("hidden", !(hold && hold.truncated && typeof hold.nextOffset === "number"));
  cont.disabled = !canContinue;
  if (wlImportBusy) {
    msg.textContent = "Importing…";
    return;
  }
  if (hold && hold.totals && hold.text) {
    msg.textContent = hold.available ? hold.text : (hold.text + " " + (hold.reason || "Import is unavailable."));
    return;
  }
  if (hold && !hold.available) {
    msg.textContent = hold.reason || hold.text || "Import is unavailable.";
    return;
  }
  if (hold && hold.text) {
    msg.textContent = hold.text;
    return;
  }
  msg.textContent = "";
}
async function wlShowImport() {
  const card = $("#wlImportCard");
  if (!wlToken || !wlProfile) {
    card.classList.add("hidden");
    return;
  }
  const generation = wlGeneration;
  const profileId = wlProfileId();
  const st = await wlApi("/api/tv/watchlist/import");
  if (!st || generation !== wlGeneration || wlProfileId() !== profileId) return;
  const available = !!st.available;
  const reason = st.available
    ? ""
    : (st.reason || st.error || (st.admin === false
      ? "Only a Jellyfin administrator can import a Plex watchlist"
      : (st.plex_sync_configured
        ? "Turn off Plex watchlist sync before importing. Import is blocked while Plex sync is configured."
        : "Import is unavailable.")));
  if (wlImportHold && wlImportHold.profileId === profileId) {
    wlImportHold.available = available;
    wlImportHold.reason = reason;
  } else {
    wlImportHold = {
      profileId,
      available,
      reason,
      text: available ? "Ready. Import saves titles into this list only." : reason,
      truncated: false,
      nextOffset: null,
      totals: null,
    };
  }
  if (!wlImportBusy) wlPaintImport();
  else {
    card.classList.remove("hidden");
  }
}
function wlGreekPanel(kind, id) {
  return document.querySelector(`[data-wl-greek-panel="${kind}:${id}"]`);
}
function wlGreekVersions(res) {
  const versions = Array.isArray(res.versions) ? res.versions : [];
  if (!versions.length) {
    const code = res.greek || "unknown";
    return `<div class="wl-greek-ver"><span class="chip ${greekChip(code)}">${esc(greekLabel(code))}</span></div>`;
  }
  return `<div class="wl-greek-versions">${versions.map(v => {
    const code = v.greek || "unknown";
    return `<div class="wl-greek-ver"><span class="muted">${esc(v.label || ("Version " + (v.index || "")))}</span>
      <span class="chip ${greekChip(code)}">${esc(greekLabel(code))}</span></div>`;
  }).join("")}</div>`;
}
function wlGreekSet(panel, html) {
  if (!panel || !panel.isConnected) return false;
  panel.innerHTML = html;
  return true;
}
function wlGreekEpisodeControls(tvdb, episodes, season, episode) {
  const seasons = [...new Set(episodes.map(ep => Number(ep.season)))].sort((a, b) => a - b);
  const currentSeason = seasons.includes(Number(season)) ? Number(season) : seasons[0];
  const seasonEps = episodes.filter(ep => Number(ep.season) === currentSeason);
  const currentEpisode = seasonEps.some(ep => Number(ep.episode) === Number(episode))
    ? Number(episode)
    : (seasonEps[0] ? Number(seasonEps[0].episode) : "");
  const sid = "wlSeason-" + tvdb;
  const eid = "wlEpisode-" + tvdb;
  return `<div class="wl-greek-picks">
      <label for="${sid}">Season</label>
      <select id="${sid}" data-wl-season="${esc(tvdb)}">${seasons.map(s =>
        `<option value="${esc(s)}" ${s === currentSeason ? "selected" : ""}>${s === 0 ? "Specials" : "Season " + esc(s)}</option>`).join("")}</select>
      <label for="${eid}">Episode</label>
      <select id="${eid}" data-wl-episode="${esc(tvdb)}">${seasonEps.map(ep =>
        `<option value="${esc(ep.episode)}" ${Number(ep.episode) === currentEpisode ? "selected" : ""}>E${esc(ep.episode)}${ep.title ? " · " + esc(ep.title) : ""}</option>`).join("")}</select>
    </div>`;
}
function wlBindEpisodePicks(panel, tvdb, episodes) {
  const seasonSel = panel.querySelector("[data-wl-season]");
  const episodeSel = panel.querySelector("[data-wl-episode]");
  if (!seasonSel || !episodeSel) return;
  seasonSel.onchange = () => {
    const season = Number(seasonSel.value);
    const first = episodes.find(ep => Number(ep.season) === season);
    wlGreekShow(tvdb, episodes, season, first ? first.episode : 1, true);
  };
  episodeSel.onchange = () => {
    wlGreekEpisode(tvdb, seasonSel.value, episodeSel.value, episodes);
  };
}
async function wlGreek(kind, id) {
  const panel = wlGreekPanel(kind, id);
  if (!panel) return;
  const seq = ++wlGreekSeq;
  const generation = wlGeneration;
  const profileId = wlProfileId();
  wlGreekOpen = {kind, id: String(id), profileId};
  document.querySelectorAll("[data-wl-greek-panel]").forEach(other => {
    if (other !== panel) {
      other.classList.add("hidden");
      other.innerHTML = "";
    }
  });
  document.querySelectorAll("[data-wl-subs]").forEach(btn => {
    btn.setAttribute("aria-expanded", btn.dataset.wlSubs === kind + ":" + id ? "true" : "false");
  });
  panel.classList.remove("hidden");
  panel.setAttribute("aria-busy", "true");
  wlGreekSet(panel, `<div class="small muted">Checking Greek subtitles…</div>`);
  const q = kind === "movie"
    ? "/api/tv/watchlist/subtitles?kind=movie&tmdb=" + encodeURIComponent(id)
    : "/api/tv/watchlist/subtitles?kind=show&tvdb=" + encodeURIComponent(id);
  const res = await wlApi(q);
  if (!wlGreekAlive(seq, generation, profileId) || !panel.isConnected) return;
  panel.setAttribute("aria-busy", "false");
  if (!res) return;
  if (res.error) { wlGreekSet(panel, `<div class="err">${esc(res.error)}</div>`); return; }
  if (kind === "show") {
    const eps = res.episodes || [];
    if (!res.found) { wlGreekSet(panel, `<div class="small">This show is not in the Jellyfin library.</div>`); return; }
    if (!eps.length) { wlGreekSet(panel, `<div class="small">No episodes found for this show.</div>`); return; }
    const first = eps[0];
    wlGreekShow(id, eps, first.season, first.episode, true);
    return;
  }
  if (!res.found) { wlGreekSet(panel, `<div class="small">This movie is not in the Jellyfin library.</div>`); return; }
  wlGreekSet(panel, wlGreekVersions(res) + wlGreekWatch(res, "movie:" + id));
  wlBindRetry(panel, {kind: "movie", tmdb: Number(id), title: res.title || ""}, () => wlGreek("movie", id));
}
async function wlGreekShow(tvdb, episodes, season, episode, fetchNow) {
  const panel = wlGreekPanel("show", tvdb);
  if (!panel || !panel.isConnected) { wlClearGreek(); return; }
  const controls = wlGreekEpisodeControls(tvdb, episodes, season, episode);
  wlGreekSet(panel, controls + `<div class="wl-greek-result small muted" role="status">Choose a season and episode.</div>`);
  wlBindEpisodePicks(panel, tvdb, episodes);
  if (fetchNow) await wlGreekEpisode(tvdb, season, episode, episodes);
}
async function wlGreekEpisode(tvdb, season, episode, episodes) {
  const panel = wlGreekPanel("show", tvdb);
  if (!panel || !panel.isConnected) { wlClearGreek(); return; }
  const seq = ++wlGreekSeq;
  const generation = wlGeneration;
  const profileId = wlProfileId();
  const result = panel.querySelector(".wl-greek-result") || panel;
  panel.setAttribute("aria-busy", "true");
  result.innerHTML = `<span class="muted">Checking Greek subtitles…</span>`;
  const res = await wlApi("/api/tv/watchlist/subtitles?kind=episode&tvdb=" + encodeURIComponent(tvdb)
    + "&season=" + encodeURIComponent(season) + "&episode=" + encodeURIComponent(episode));
  if (!wlGreekAlive(seq, generation, profileId) || !panel.isConnected) return;
  panel.setAttribute("aria-busy", "false");
  if (!res) return;
  const live = panel.querySelector(".wl-greek-result") || panel;
  if (res.error) { live.innerHTML = `<span class="err">${esc(res.error)}</span>`; return; }
  if (!res.found) { live.innerHTML = `<span>That episode is not in the Jellyfin library.</span>`; return; }
  const title = res.title ? esc(res.title) + " · " : "";
  live.innerHTML = `<div class="small">${title}S${esc(season)}E${esc(episode)}</div>` + wlGreekVersions(res)
    + wlGreekWatch(res, "episode:" + tvdb + ":" + season + ":" + episode);
  wlBindRetry(panel, {kind: "episode", tvdb: Number(tvdb), season: Number(season), episode: Number(episode),
    title: wlWatchlistTitle("show", tvdb) || ""}, () => wlGreekEpisode(tvdb, season, episode, episodes));
  if (episodes) wlBindEpisodePicks(panel, tvdb, episodes);
}
function renderWatchlistItems(items) {
  wlClearGreek();
  const rows = items || [];
  $("#wlList").innerHTML = rows.length
    ? `<div class="rowitem head wl-row"><span>Title</span><span class="hide-sm">Kind</span><span class="hide-sm">Id</span><span></span></div>` +
      rows.map(x => {
        const id = x.kind === "movie" ? x.tmdb : x.tvdb;
        const key = x.kind + ":" + id;
        const title = x.title || ((x.kind === "movie" ? "TMDB " : "TVDB ") + id);
        const req = wlProfile && wlProfile.can_request
          ? `<button class="link" type="button" data-wl-req="${esc(key)}">Request</button>`
          : "";
        return `<div class="wl-item" data-wl-item="${esc(key)}">
          <div class="rowitem wl-row"><div><strong>${esc(title)}</strong>
          <div class="small muted">${x.year ? esc(x.year) : ""}</div>
          <div class="small muted wl-avail"></div></div>
          <div class="hide-sm muted">${x.kind === "show" ? "Show" : "Movie"}</div>
          <div class="hide-sm muted">${esc(id)}</div>
          <div class="wl-actions">${req}<button class="link" type="button" data-wl-subs="${esc(key)}" aria-expanded="false" aria-controls="wl-greek-${esc(x.kind)}-${esc(id)}">Greek</button>
            <button class="link" type="button" data-add-list="${esc(key)}" data-title="${esc(title)}">Add to list</button>
            <button class="link" type="button" data-wl-del="${esc(key)}">Remove</button>
            <div class="small muted" role="status"></div></div></div>
          <div class="wl-greek hidden" id="wl-greek-${esc(x.kind)}-${esc(id)}" data-wl-greek-panel="${esc(key)}" role="region" aria-live="polite" aria-label="Greek subtitles for ${esc(title)}"></div>
        </div>`;
      }).join("")
    : `<span class="muted small">Nothing saved yet.</span>`;
  $("#wlList").querySelectorAll("[data-wl-del],[data-wl-req]").forEach(b => {
    b.onclick = () => wlListAction(b);
  });
  $("#wlList").querySelectorAll("[data-wl-subs]").forEach(b => {
    b.onclick = () => {
      const [kind, id] = b.dataset.wlSubs.split(":");
      wlGreek(kind, id);
    };
  });
}
let wlLoad = 0;
async function loadWatchlist() {
  const load = ++wlLoad;
  const st = await wlApi("/api/tv/watchlist/status");
  if (!st || load !== wlLoad) return;
  if (st.error) {
    $("#wlGate").classList.remove("hidden");
    $("#wlGate").textContent = st.error;
    return;
  }
  if (!renderWatchlistGate(st)) return;
  renderWatchlistAuth();
  if (!wlToken) return;
  const data = await wlApi("/api/tv/watchlist");
  if (!data || load !== wlLoad) return;
  if (data.error) {
    $("#wlIoMsg").textContent = data.error;
    $("#wlLoginMsg").textContent = data.error;
    return;
  }
  wlProfile = data.profile || wlProfile;
  renderWatchlistAuth();
  renderWatchlistItems(data.items);
  wlShowImport();
  if (typeof loadAvailability === "function") loadAvailability();
  if (typeof loadCustomLists === "function") loadCustomLists();
  if (typeof loadHousehold === "function") loadHousehold();
}

function availLabel(status) {
  return {
    in_library: "In library",
    requested: "Requested",
    waiting: "Waiting for release",
    available: "Available to request",
    unknown: "Availability unknown",
  }[status] || "";
}

async function loadAvailability(force) {
  if (!wlToken) return;
  const path = force ? "/api/tv/watchlist/availability/check" : "/api/tv/watchlist/availability";
  const data = await wlApi(path, force ? {method: "POST", body: "{}"} : undefined);
  if (!data || data.error) {
    if ($("#wlAvailMsg")) $("#wlAvailMsg").textContent = (data && data.error) || "";
    return;
  }
  const byKey = {};
  (data.items || []).forEach(item => {
    byKey[item.kind + ":" + (item.kind === "show" ? item.tvdb : item.tmdb)] = item;
  });
  document.querySelectorAll("[data-wl-item]").forEach(row => {
    const item = byKey[row.dataset.wlItem];
    const note = row.querySelector(".wl-avail");
    if (!note) return;
    note.textContent = item ? (availLabel(item.status) + (item.detail && item.status === "waiting" ? " · " + item.detail : "")) : "";
  });
  const waiting = (data.items || []).filter(item => item.status === "waiting").length;
  const ready = (data.items || []).filter(item => item.status === "available").length;
  if ($("#wlAvailMsg")) {
    $("#wlAvailMsg").textContent = ready || waiting
      ? ready + " available to request, " + waiting + " waiting for release"
      : "Availability checked.";
  }
}

const wlAvailBtn = $("#wlAvailBtn");
if (wlAvailBtn) wlAvailBtn.onclick = () => loadAvailability(true);

let wlOpenList = 0;
async function loadCustomLists() {
  const box = $("#wlListsBox");
  if (!box || !wlToken) return;
  const data = await wlApi("/api/tv/watchlist/lists");
  if (!data) return;
  if (data.error) {
    $("#wlListsMsg").textContent = data.error;
    return;
  }
  const rows = data.lists || [];
  box.innerHTML = rows.length ? rows.map(item =>
    `<div class="rowitem"><div><strong>${esc(item.name)}</strong><div class="small muted">${item.count} title${item.count === 1 ? "" : "s"}</div></div>
     <div class="wl-actions"><button class="ghost" type="button" data-open-list="${item.id}">Open</button>
     <button class="ghost" type="button" data-del-list="${item.id}">Delete</button></div></div>`
  ).join("") : `<span class="muted small">No custom lists yet.</span>`;
  if (wlOpenList) openCustomList(wlOpenList);
}

async function openCustomList(listId) {
  wlOpenList = Number(listId) || 0;
  const data = await wlApi("/api/tv/watchlist/lists/items?id=" + wlOpenList);
  if (!data || data.error) {
    $("#wlListsMsg").textContent = (data && data.error) || "Could not open that list.";
    return;
  }
  const items = data.items || [];
  $("#wlListItems").innerHTML = `<h3>${esc((data.list && data.list.name) || "List")}</h3>` + (items.length
    ? items.map(item => `<div class="rowitem"><div><strong>${esc(item.title)}</strong><div class="small muted">${esc(item.kind)}</div></div>
        <button class="ghost" type="button" data-unlist="${esc(item.kind)}:${item.kind === "show" ? item.tvdb : item.tmdb}">Remove</button></div>`).join("")
    : `<span class="muted small">Nothing on this list yet. Save a title, then add it here from Saved titles.</span>`);
}

const wlListForm = $("#wlListForm");
if (wlListForm) wlListForm.onsubmit = async e => {
  e.preventDefault();
  const name = $("#wlListName").value.trim();
  const res = await wlApi("/api/tv/watchlist/lists", {method: "POST", body: JSON.stringify({name})});
  $("#wlListsMsg").textContent = res && !res.error ? "List created." : ((res && res.error) || "Could not create that list.");
  if (res && !res.error) {
    $("#wlListName").value = "";
    loadCustomLists();
  }
};

document.addEventListener("click", async e => {
  const open = e.target.closest("[data-open-list]");
  const del = e.target.closest("[data-del-list]");
  const add = e.target.closest("[data-add-list]");
  const unlist = e.target.closest("[data-unlist]");
  if (open) openCustomList(open.dataset.openList);
  if (del) {
    const res = await wlApi("/api/tv/watchlist/lists/delete", {method: "POST", body: JSON.stringify({id: Number(del.dataset.delList)})});
    if (wlOpenList === Number(del.dataset.delList)) {
      wlOpenList = 0;
      $("#wlListItems").innerHTML = "";
    }
    $("#wlListsMsg").textContent = res && !res.error ? "List deleted." : ((res && res.error) || "Could not delete that list.");
    loadCustomLists();
  }
  if (add && !wlOpenList) {
    $("#wlListsMsg").textContent = "Open a custom list first, then add the title.";
  }
  if (add && wlOpenList) {
    const [kind, id] = add.dataset.addList.split(":");
    const body = {id: wlOpenList, kind, title: add.dataset.title || ""};
    if (kind === "show") body.tvdb = Number(id); else body.tmdb = Number(id);
    const res = await wlApi("/api/tv/watchlist/lists/add", {method: "POST", body: JSON.stringify(body)});
    $("#wlListsMsg").textContent = res && !res.error ? "Added to the list." : ((res && res.error) || "Could not add that title.");
    loadCustomLists();
  }
  if (unlist && wlOpenList) {
    const [kind, id] = unlist.dataset.unlist.split(":");
    const body = {id: wlOpenList, kind};
    if (kind === "show") body.tvdb = Number(id); else body.tmdb = Number(id);
    await wlApi("/api/tv/watchlist/lists/remove", {method: "POST", body: JSON.stringify(body)});
    openCustomList(wlOpenList);
    loadCustomLists();
  }
});
async function wlSave(kind, extId, title, year) {
  const body = {kind, title: title || "", year};
  if (kind === "movie") body.tmdb = Number(extId); else body.tvdb = Number(extId);
  const res = await wlApi("/api/tv/watchlist", {method: "POST", body: JSON.stringify(body)});
  if (!res) return;
  $("#wlFindMsg").textContent = res.error || (res.item && res.item.created === false ? "Already on this list." : "Saved.");
  if (!res.error) loadWatchlist();
}
async function wlListAction(button) {
  const remove = !!button.dataset.wlDel;
  const [kind, id] = (button.dataset.wlDel || button.dataset.wlReq).split(":");
  const body = {kind, [kind === "movie" ? "tmdb" : "tvdb"]: Number(id)};
  const buttons = button.parentElement.querySelectorAll("button");
  const message = button.parentElement.querySelector('[role="status"]');
  buttons.forEach(b => b.disabled = true);
  message.textContent = remove ? "Removing…" : "Requesting…";
  const path = "/api/tv/watchlist/" + (remove ? "remove" : "request");
  const res = await wlApi(path, {method: "POST", body: JSON.stringify(body)});
  buttons.forEach(b => b.disabled = false);
  if (!res) return;
  if (res.error) message.textContent = res.error;
  else if (remove) {
    message.textContent = "Removed.";
    loadWatchlist();
  } else {
    message.textContent = res.status === "dry-run" ? "Dry run. Nothing added." : (res.status || "Requested");
  }
}
$("#wlLogin").onsubmit = async e => {
  e.preventDefault();
  const msg = $("#wlLoginMsg");
  msg.textContent = "Signing in…";
  const username = $("#wlUser").value;
  const password = $("#wlPass").value;
  const submit = $("#wlLogin button");
  if (submit.disabled) return;
  submit.disabled = true;
  $("#wlPass").value = "";
  const res = await wlApi("/api/tv/watchlist/login", {method: "POST", body: JSON.stringify({username, password})});
  submit.disabled = false;
  if (!res) return;
  if (res.error || !res.token) { msg.textContent = res.error || "Sign-in failed."; return; }
  wlGeneration++;
  wlToken = res.token;
  wlProfile = res.profile || null;
  msg.textContent = "";
  loadWatchlist();
  if (pageFromHash() === "manage") loadManage();
};
$("#wlLogout").onclick = wlClearAuth;
async function wlRunImport(offset) {
  if (wlImportBusy || !wlToken || !wlProfile) return;
  const start = !(typeof offset === "number" && offset > 0);
  const next = start ? 0 : offset;
  wlImportBusy = true;
  wlPaintImport();
  const generation = wlGeneration;
  const profileId = wlProfileId();
  const res = await wlApi("/api/tv/watchlist/import", {method: "POST", body: JSON.stringify({offset: next})});
  if (generation !== wlGeneration || wlProfileId() !== profileId) {
    return;
  }
  if (!res || res.error) {
    const error = (res && res.error) || "Could not reach Orama Server. Try again.";
    const prev = (!start && wlImportHold && wlImportHold.profileId === profileId) ? wlImportHold : null;
    wlImportHold = {
      profileId,
      available: prev ? prev.available : true,
      reason: prev ? (prev.reason || "") : "",
      text: error,
      truncated: start ? false : !!(prev && prev.truncated),
      nextOffset: start ? null : (prev && typeof prev.nextOffset === "number" ? prev.nextOffset : null),
      totals: start ? null : (prev && prev.totals ? prev.totals : null),
    };
    wlImportBusy = false;
    wlPaintImport();
    return;
  }
  const prev = (!start && wlImportHold && wlImportHold.profileId === profileId && wlImportHold.totals)
    ? wlImportHold.totals
    : {added: 0, skipped: 0, unmatched: 0, errors: 0};
  const totals = {
    added: prev.added + (res.added || 0),
    skipped: prev.skipped + (res.skipped || 0),
    unmatched: prev.unmatched + (res.unmatched || 0),
    errors: prev.errors + (res.errors || 0),
  };
  const truncated = !!res.truncated && typeof res.next_offset === "number";
  wlImportHold = {
    profileId,
    available: true,
    reason: "",
    text: wlImportSummary({truncated}, totals),
    truncated,
    nextOffset: truncated ? res.next_offset : null,
    totals,
  };
  await loadWatchlist();
  if (generation !== wlGeneration || wlProfileId() !== profileId) {
    return;
  }
  wlImportBusy = false;
  wlPaintImport();
}
$("#wlImport").onclick = () => { wlRunImport(0); };
$("#wlImportContinue").onclick = () => {
  if (!wlImportHold || typeof wlImportHold.nextOffset !== "number") return;
  wlRunImport(wlImportHold.nextOffset);
};
$("#wlSearch").onclick = async () => {
  const kind = $("#wlKind").value, q = $("#wlQuery").value.trim();
  if (!wlLookup) { $("#wlFindMsg").textContent = "Lookup is unavailable. Save by TMDB or TVDB id."; return; }
  if (!q) { $("#wlFindMsg").textContent = "Type a title to search."; return; }
  $("#wlFindMsg").textContent = "Searching…";
  const res = await wlApi("/api/tv/lookup?kind=" + encodeURIComponent(kind) + "&q=" + encodeURIComponent(q));
  if (!res) return;
  if (res.error) { $("#wlFindMsg").textContent = res.error; return; }
  const items = res.items || [];
  $("#wlSearchBox").innerHTML = items.length
    ? items.map((x, index) => {
        const id = kind === "movie" ? x.tmdb : x.tvdb;
        return `<div class="rowitem"><div><strong>${esc(x.title)}</strong><div class="small muted">${esc(x.year || "")}</div></div>
          <div class="hide-sm muted">${esc(x.status || "")}</div>
          <div class="muted">${esc(id)}</div>
          <div><button class="link" type="button" data-wl-save="${index}">Save</button></div></div>`;
      }).join("")
    : `<span class="muted small">No matches. Save by id if you already know it.</span>`;
  $("#wlSearchBox").querySelectorAll("[data-wl-save]").forEach(b => b.onclick = () => {
    const x = items[Number(b.dataset.wlSave)];
    wlSave(kind, kind === "movie" ? x.tmdb : x.tvdb, x.title, x.year);
  });
  $("#wlFindMsg").textContent = "";
};
$("#wlManualSave").onclick = () => {
  const kind = $("#wlKind").value;
  const id = $("#wlManualId").value;
  const title = $("#wlManualTitle").value.trim();
  if (!id) { $("#wlFindMsg").textContent = "Enter a TMDB or TVDB id."; return; }
  wlSave(kind, id, title);
};
$("#wlExport").onclick = async () => {
  const res = await wlApi("/api/tv/watchlist/export");
  if (!res) return;
  if (res.error) { $("#wlIoMsg").textContent = res.error; return; }
  const blob = new Blob([JSON.stringify(res, null, 2)], {type: "application/json"});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "orama-watchlist.json";
  a.click();
  URL.revokeObjectURL(a.href);
  $("#wlIoMsg").textContent = "Exported this profile.";
};
$("#wlRestore").onchange = async () => {
  const file = $("#wlRestore").files[0];
  $("#wlRestore").value = "";
  if (!file) return;
  const generation = wlGeneration;
  try {
    const data = JSON.parse(await file.text());
    if (generation !== wlGeneration) return;
    if (data?.kind !== "orama-watchlist" || data.version !== 1 || !Array.isArray(data.items)) {
      $("#wlIoMsg").textContent = "Choose an Orama watchlist backup.";
      return;
    }
    const counts = {added: 0, skipped: 0, invalid: 0};
    // Keep each request within the API limit, even for long, multilingual lists.
    for (let i = 0; i < data.items.length; i += 500) {
      const body = JSON.stringify({items: data.items.slice(i, i + 500)});
      const res = await wlApi("/api/tv/watchlist/restore", {method:"POST", body});
      if (!res) return;
      if (res.error) {
        $("#wlIoMsg").textContent = `Restored ${counts.added} before the error. ${res.error}`;
        loadWatchlist();
        return;
      }
      for (const key of Object.keys(counts)) counts[key] += res[key] || 0;
    }
    $("#wlIoMsg").textContent = `Restored ${counts.added}, skipped ${counts.skipped}, invalid ${counts.invalid}.`;
    loadWatchlist();
  } catch (e) {
    $("#wlIoMsg").textContent = "That file is not valid JSON.";
  }
};

let discFollowSeq = 0;
let discFranchiseSeq = 0;
let discCalendarSeq = 0;
let discSharedSeq = 0;

function renderDiscoveryGate() {
  const gate = $("#discGate");
  if (!gate) return;
  if (wlToken && wlProfile) {
    gate.classList.add("hidden");
    gate.textContent = "";
  } else {
    gate.classList.remove("hidden");
    gate.innerHTML = `<span class="muted small">Sign in on the Watchlist page to follow people and check franchises.</span>`;
  }
}

function clearDiscoveryState() {
  discFollowSeq++;
  discFranchiseSeq++;
  discCalendarSeq++;
  discSharedSeq++;
  const followName = $("#discFollowName");
  if (followName) followName.value = "";
  for (const id of ["discFollowMsg", "discFranchiseMsg", "discSharedMsg", "discCalendarMsg"]) {
    const el = $("#" + id);
    if (el) el.textContent = "";
  }
  const followList = $("#discFollowList");
  if (followList) followList.innerHTML = `<span class="muted small">Sign in on the Watchlist page to follow people.</span>`;
  const franchiseList = $("#discFranchiseList");
  if (franchiseList) franchiseList.innerHTML = `<span class="muted small">Sign in on the Watchlist page to check franchises.</span>`;
  const sharedList = $("#discSharedList");
  if (sharedList) sharedList.innerHTML = `<span class="muted small">Compare two people to list titles they share.</span>`;
  const calendarList = $("#discCalendarList");
  if (calendarList) calendarList.innerHTML = `<span class="muted small">Upcoming episodes and movie dates for the next 30 days.</span>`;
  renderDiscoveryGate();
}

function discAir(value) {
  const text = String(value || "");
  return text ? text.slice(0, 10) : "";
}

async function loadDiscoveryFollows() {
  const box = $("#discFollowList");
  if (!box) return;
  const seq = ++discFollowSeq;
  const generation = wlGeneration;
  if (!wlToken) {
    box.innerHTML = `<span class="muted small">Sign in on the Watchlist page to follow people.</span>`;
    return;
  }
  const data = await wlApi("/api/tv/watchlist/follows");
  if (seq !== discFollowSeq || generation !== wlGeneration) return;
  if (!data) {
    $("#discFollowMsg").textContent = "";
    return;
  }
  if (data.error) {
    $("#discFollowMsg").textContent = data.error;
    return;
  }
  const items = data.items || [];
  box.innerHTML = items.length
    ? items.map(x => `<div class="disc-row">
        <div>${x.thumb ? `<img class="disc-thumb" src="${esc(x.thumb)}" alt="">` : ""}<strong>${esc(x.name)}</strong>
          <div class="small muted">Followed ${esc(ago(x.added_at) || "just now")}</div></div>
        <div><button class="ghost" type="button" data-disc-unfollow="${esc(x.person_id)}">Unfollow</button></div>
      </div>`).join("")
    : `<span class="muted small">Nobody followed yet.</span>`;
  box.querySelectorAll("[data-disc-unfollow]").forEach(btn => {
    btn.onclick = async () => {
      const res = await wlApi("/api/tv/watchlist/follows/remove", {
        method: "POST", body: JSON.stringify({person_id: Number(btn.dataset.discUnfollow)}),
      });
      if (!res) return;
      $("#discFollowMsg").textContent = res.error || (res.removed ? "Unfollowed." : "That person was not followed.");
      if (!res.error) loadDiscoveryFollows();
    };
  });
}

async function loadDiscoveryFranchises() {
  const box = $("#discFranchiseList");
  if (!box) return;
  const seq = ++discFranchiseSeq;
  const generation = wlGeneration;
  if (!wlToken) {
    box.innerHTML = `<span class="muted small">Sign in on the Watchlist page to check franchises.</span>`;
    $("#discFranchiseMsg").textContent = "";
    return;
  }
  $("#discFranchiseMsg").textContent = "Checking saved movies…";
  const data = await wlApi("/api/tv/watchlist/franchises");
  if (seq !== discFranchiseSeq || generation !== wlGeneration) return;
  if (!data) {
    $("#discFranchiseMsg").textContent = "";
    return;
  }
  if (data.error) {
    $("#discFranchiseMsg").textContent = data.error;
    return;
  }
  $("#discFranchiseMsg").textContent = "";
  const items = data.items || [];
  box.innerHTML = items.length
    ? items.map(x => {
        const missing = (x.movies || []).filter(m => !m.hasFile);
        return `<div class="disc-block">
          <div><strong>${esc(x.title)}</strong>
            <div class="small muted">${esc(x.owned_count)} / ${esc(x.total_count)} owned${x.complete ? " · complete" : ""}</div></div>
          ${missing.length ? `<div class="small">Missing: ${missing.map(m => esc(m.title) + (m.year ? " (" + esc(m.year) + ")" : "")).join(", ")}</div>` : ""}
        </div>`;
      }).join("")
    : `<span class="muted small">No collections found for saved movies.</span>`;
}

async function loadDiscoveryCalendar() {
  const box = $("#discCalendarList");
  if (!box) return;
  const seq = ++discCalendarSeq;
  const generation = wlGeneration;
  const signedIn = !!wlToken;
  $("#discCalendarMsg").textContent = "Loading calendar…";
  const path = "/api/tv/calendar?days=30";
  const data = signedIn ? await wlApi(path) : await api(path);
  if (seq !== discCalendarSeq || generation !== wlGeneration) return;
  if (!data) {
    $("#discCalendarMsg").textContent = "";
    return;
  }
  if (data.error) {
    $("#discCalendarMsg").textContent = data.error;
    return;
  }
  $("#discCalendarMsg").textContent = "";
  const items = data.items || [];
  box.innerHTML = items.length
    ? items.map(x => {
        const title = x.kind === "episode"
          ? `${esc(x.show || x.title)} · S${esc(x.season)}E${esc(x.episode)} ${esc(x.title || "")}`
          : esc(x.title);
        const extra = x.release_type === "followed" && (x.followed_by || []).length
          ? " · " + x.followed_by.map(esc).join(", ")
          : (x.release_type ? " · " + esc(x.release_type) : "");
        return `<div class="disc-row"><div><strong>${title}</strong>
          <div class="small muted">${esc(discAir(x.air))}${extra}</div></div></div>`;
      }).join("")
    : `<span class="muted small">Nothing upcoming in the next 30 days.</span>`;
}

async function loadDiscovery() {
  renderDiscoveryGate();
  await loadDiscoveryFollows();
  await loadDiscoveryFranchises();
  await loadDiscoveryCalendar();
}

const discFollowForm = $("#discFollowForm");
if (discFollowForm) discFollowForm.onsubmit = async e => {
  e.preventDefault();
  const name = ($("#discFollowName").value || "").trim();
  if (!name) { $("#discFollowMsg").textContent = "Enter a name."; return; }
  if (!wlToken) { $("#discFollowMsg").textContent = "Sign in on the Watchlist page first."; return; }
  const res = await wlApi("/api/tv/watchlist/follows", {method: "POST", body: JSON.stringify({name})});
  if (!res) return;
  $("#discFollowMsg").textContent = res.error || ("Following " + ((res.item && res.item.name) || name) + ".");
  if (!res.error) {
    $("#discFollowName").value = "";
    loadDiscoveryFollows();
  }
};

const discSharedForm = $("#discSharedForm");
if (discSharedForm) discSharedForm.onsubmit = async e => {
  e.preventDefault();
  const a = ($("#discPersonA").value || "").trim();
  const b = ($("#discPersonB").value || "").trim();
  if (!a || !b) { $("#discSharedMsg").textContent = "Enter two names."; return; }
  const seq = ++discSharedSeq;
  $("#discSharedMsg").textContent = "Comparing…";
  const data = await api("/api/tv/person/shared?q_a=" + encodeURIComponent(a) + "&q_b=" + encodeURIComponent(b));
  if (seq !== discSharedSeq) return;
  if (data.error) {
    $("#discSharedMsg").textContent = data.error;
    $("#discSharedList").innerHTML = `<span class="muted small">No shared titles to show.</span>`;
    return;
  }
  const people = data.people || [];
  $("#discSharedMsg").textContent = people.length === 2
    ? (people[0].name + " and " + people[1].name)
    : "";
  const shared = data.shared || [];
  $("#discSharedList").innerHTML = shared.length
    ? shared.map(x => `<div class="disc-row"><div><strong>${esc(x.title)}</strong>
        <div class="small muted">${esc(x.kind)}${x.year ? " · " + esc(x.year) : ""}</div></div></div>`).join("")
    : `<span class="muted small">No shared movies or shows in the loaded credits.</span>`;
};

const discFranchiseBtn = $("#discFranchiseBtn");
if (discFranchiseBtn) discFranchiseBtn.onclick = () => loadDiscoveryFranchises();
const discCalendarBtn = $("#discCalendarBtn");
if (discCalendarBtn) discCalendarBtn.onclick = () => loadDiscoveryCalendar();

let hhProfilesSeq = 0;
let hhListSeq = 0;
let hhNightSeq = 0;
let hhShareSeq = 0;
let hhShared = false;
let hhNightMatches = [];
let hhNightItems = [];

function hhSignedIn() {
  return !!(wlToken && wlProfile);
}

function renderHouseholdGate() {
  const gate = $("#hhGate");
  const appBox = $("#hhApp");
  if (!gate) return;
  if (hhSignedIn()) {
    gate.classList.add("hidden");
    gate.textContent = "";
    if (appBox) appBox.classList.remove("hidden");
  } else {
    gate.classList.remove("hidden");
    gate.innerHTML = `<span class="muted small">Sign in on the Watchlist page to share lists and plan Movie Night.</span>`;
    if (appBox) appBox.classList.add("hidden");
  }
}

function hhKindLabel(kind) {
  return kind === "show" ? "Show" : "Movie";
}

function hhTitleLine(item) {
  const year = item && item.year ? " (" + esc(item.year) + ")" : "";
  return `<strong>${esc((item && item.title) || "Untitled")}</strong>${year}`;
}

function renderHouseholdShare() {
  const status = $("#hhShareStatus");
  const btn = $("#hhShareToggle");
  if (status) {
    status.textContent = hhShared
      ? "Your list is shared with the household."
      : "Your list is private until you share it.";
  }
  if (btn) btn.textContent = hhShared ? "Stop sharing" : "Share my list";
}

function clearHouseholdState() {
  hhProfilesSeq++;
  hhListSeq++;
  hhNightSeq++;
  hhShareSeq++;
  hhShared = false;
  hhNightMatches = [];
  hhNightItems = [];
  const playable = $("#hhNightPlayable");
  if (playable) playable.checked = false;
  const kind = $("#hhNightKind");
  if (kind) kind.value = "all";
  for (const id of ["hhShareMsg", "hhMemberMsg", "hhSharedMsg", "hhNightMsg", "hhShareStatus"]) {
    const el = $("#" + id);
    if (el) el.textContent = "";
  }
  const members = $("#hhMemberList");
  if (members) members.innerHTML = `<span class="muted small">Sign in on the Watchlist page to see household members.</span>`;
  const shared = $("#hhSharedList");
  if (shared) shared.innerHTML = `<span class="muted small">Sign in on the Watchlist page to see the shared list.</span>`;
  const profiles = $("#hhNightProfiles");
  if (profiles) profiles.innerHTML = "";
  const matches = $("#hhNightMatches");
  if (matches) matches.innerHTML = `<span class="muted small">Sign in on the Watchlist page to plan Movie Night.</span>`;
  const list = $("#hhNightList");
  if (list) list.innerHTML = `<span class="muted small">Sign in on the Watchlist page to plan Movie Night.</span>`;
  renderHouseholdShare();
  renderHouseholdGate();
}

function renderHouseholdMembers(profiles) {
  const box = $("#hhMemberList");
  if (!box) return;
  const items = Array.isArray(profiles) ? profiles : [];
  box.innerHTML = items.length
    ? items.map(x => `<div class="hh-row">
        <div><strong>${esc(x.name || "Member")}</strong>
          <div class="small muted">${x.is_me ? "You" : "Shared"} · ${esc(x.saved_count || 0)} saved</div></div>
        <div class="small muted">${x.shared ? "Shared" : "Private"}</div>
      </div>`).join("")
    : `<span class="muted small">Nobody has shared a list yet.</span>`;
}

function renderHouseholdShared(items) {
  const box = $("#hhSharedList");
  if (!box) return;
  const rows = Array.isArray(items) ? items : [];
  box.innerHTML = rows.length
    ? rows.map(x => `<div class="hh-row">
        <div>${hhTitleLine(x)}
          <div class="small muted">${esc(hhKindLabel(x.kind))} · saved by ${esc((x.saved_by || []).join(", ") || "household")}${x.in_my_list ? " · on your list" : ""}</div></div>
        <div class="small muted">${esc(x.saved_count || 0)}</div>
      </div>`).join("")
    : `<span class="muted small">Shared titles appear here after someone opts in.</span>`;
}

function renderNightProfiles(profiles) {
  const box = $("#hhNightProfiles");
  if (!box) return;
  const items = Array.isArray(profiles) ? profiles : [];
  const previous = new Set([...box.querySelectorAll("input[type=checkbox]")].filter(el => el.checked).map(el => el.value));
  box.innerHTML = items.length
    ? items.map(x => {
        const id = String(x.profile || "");
        const checked = previous.size ? previous.has(id) : true;
        return `<label><input type="checkbox" value="${esc(id)}"${checked ? " checked" : ""}> ${esc(x.name || "Member")}${x.is_me ? " (you)" : ""}</label>`;
      }).join("")
    : `<span class="muted small">No household members to pick yet.</span>`;
}

function hhNightMeta(item) {
  const bits = [hhKindLabel(item.kind)];
  if (item.match_count) bits.push(item.match_count + " want");
  if (item.playable) bits.push("Playable");
  if (item.ready_status) bits.push(item.ready_status);
  if ((item.saved_by || []).length) bits.push((item.saved_by || []).join(", "));
  return bits.map(esc).join(" · ");
}

function renderNightRows(box, items, emptyText) {
  if (!box) return;
  const rows = Array.isArray(items) ? items : [];
  box.innerHTML = rows.length
    ? rows.map(x => `<div class="hh-row">
        <div>${hhTitleLine(x)}
          <div class="small muted">${hhNightMeta(x)}</div></div>
      </div>`).join("")
    : `<span class="muted small">${esc(emptyText)}</span>`;
}

function selectedNightProfiles() {
  const box = $("#hhNightProfiles");
  if (!box) return [];
  return [...box.querySelectorAll("input[type=checkbox]")].filter(el => el.checked).map(el => el.value).filter(Boolean);
}

async function loadHouseholdProfiles() {
  const box = $("#hhMemberList");
  if (!box) return [];
  const seq = ++hhProfilesSeq;
  const generation = wlGeneration;
  if (!hhSignedIn()) {
    box.innerHTML = `<span class="muted small">Sign in on the Watchlist page to see household members.</span>`;
    return [];
  }
  const data = await wlApi("/api/tv/household/profiles");
  if (seq !== hhProfilesSeq || generation !== wlGeneration) return [];
  if (!data) {
    $("#hhMemberMsg").textContent = "";
    return [];
  }
  if (data.error) {
    $("#hhMemberMsg").textContent = data.error;
    return [];
  }
  $("#hhMemberMsg").textContent = "";
  hhShared = !!(data.me && data.me.shared);
  renderHouseholdShare();
  renderHouseholdMembers(data.profiles || []);
  renderNightProfiles(data.profiles || []);
  return data.profiles || [];
}

async function loadHouseholdList() {
  const box = $("#hhSharedList");
  if (!box) return;
  const seq = ++hhListSeq;
  const generation = wlGeneration;
  if (!hhSignedIn()) {
    box.innerHTML = `<span class="muted small">Sign in on the Watchlist page to see the shared list.</span>`;
    return;
  }
  $("#hhSharedMsg").textContent = "Loading shared titles…";
  const data = await wlApi("/api/tv/household/list?kind=all");
  if (seq !== hhListSeq || generation !== wlGeneration) return;
  if (!data) {
    $("#hhSharedMsg").textContent = "";
    return;
  }
  if (data.error) {
    $("#hhSharedMsg").textContent = data.error;
    return;
  }
  $("#hhSharedMsg").textContent = "";
  renderHouseholdShared(data.items || []);
}

async function loadHousehold() {
  renderHouseholdGate();
  if (!hhSignedIn()) {
    const members = $("#hhMemberList");
    if (members) members.innerHTML = `<span class="muted small">Sign in on the Watchlist page to see household members.</span>`;
    const shared = $("#hhSharedList");
    if (shared) shared.innerHTML = `<span class="muted small">Sign in on the Watchlist page to see the shared list.</span>`;
    return;
  }
  await loadHouseholdProfiles();
  await loadHouseholdList();
}

async function runMovieNight() {
  const seq = ++hhNightSeq;
  const generation = wlGeneration;
  if (!hhSignedIn()) {
    $("#hhNightMsg").textContent = "Sign in on the Watchlist page first.";
    return;
  }
  const picked = selectedNightProfiles();
  if (!picked.length) {
    $("#hhNightMsg").textContent = "Pick at least one member.";
    return;
  }
  const kind = ($("#hhNightKind") && $("#hhNightKind").value) || "all";
  const playable = $("#hhNightPlayable") && $("#hhNightPlayable").checked ? "1" : "0";
  $("#hhNightMsg").textContent = "Finding picks…";
  const path = "/api/tv/household/movie-night?profiles=" + encodeURIComponent(picked.join(","))
    + "&kind=" + encodeURIComponent(kind) + "&playable=" + playable;
  const data = await wlApi(path, {keepForbidden: true});
  if (seq !== hhNightSeq || generation !== wlGeneration) return;
  if (!data) {
    $("#hhNightMsg").textContent = "";
    return;
  }
  if (data.status === 403) {
    const session = await wlApi("/api/tv/watchlist/session");
    if (seq !== hhNightSeq) return;
    if (!session) {
      $("#hhNightMsg").textContent = "";
      return;
    }
    if (session.error) {
      $("#hhNightMsg").textContent = session.error;
      return;
    }
    $("#hhNightMsg").textContent = data.error || "That profile is not available for Movie Night";
    hhNightMatches = [];
    hhNightItems = [];
    renderNightRows($("#hhNightMatches"), [], "No overlapping picks.");
    renderNightRows($("#hhNightList"), [], "No picks for the selected members.");
    await loadHousehold();
    if (seq !== hhNightSeq || !hhSignedIn()) return;
    $("#hhNightMsg").textContent = data.error || "That profile is not available for Movie Night";
    return;
  }
  if (data.error) {
    $("#hhNightMsg").textContent = data.error;
    hhNightMatches = [];
    hhNightItems = [];
    renderNightRows($("#hhNightMatches"), [], "No overlapping picks.");
    renderNightRows($("#hhNightList"), [], "No picks for the selected members.");
    return;
  }
  hhNightMatches = data.matches || [];
  hhNightItems = data.items || [];
  $("#hhNightMsg").textContent = hhNightItems.length
    ? (hhNightMatches.length + " overlapping · " + hhNightItems.length + " picks")
    : "No picks for the selected members.";
  renderNightRows($("#hhNightMatches"), hhNightMatches, "No titles wanted by two or more members.");
  renderNightRows($("#hhNightList"), hhNightItems, "No picks for the selected members.");
}

function pickMovieNight() {
  const pool = hhNightMatches.length ? hhNightMatches : hhNightItems;
  if (!pool.length) {
    $("#hhNightMsg").textContent = "Find picks first.";
    return;
  }
  const top = pool[0].match_count || 0;
  const best = pool.filter(x => (x.match_count || 0) === top);
  const choice = best[Math.floor(Math.random() * best.length)] || pool[0];
  const year = choice.year ? " (" + choice.year + ")" : "";
  $("#hhNightMsg").textContent = "Tonight: " + (choice.title || "Untitled") + year;
}

const hhShareToggle = $("#hhShareToggle");
if (hhShareToggle) hhShareToggle.onclick = async () => {
  if (!hhSignedIn()) {
    $("#hhShareMsg").textContent = "Sign in on the Watchlist page first.";
    return;
  }
  const seq = ++hhShareSeq;
  const generation = wlGeneration;
  const next = !hhShared;
  hhShareToggle.disabled = true;
  $("#hhShareMsg").textContent = next ? "Sharing…" : "Updating…";
  const res = await wlApi("/api/tv/household/sharing", {method: "POST", body: JSON.stringify({shared: next})});
  hhShareToggle.disabled = false;
  if (seq !== hhShareSeq || generation !== wlGeneration) return;
  if (!res) {
    $("#hhShareMsg").textContent = "";
    return;
  }
  if (res.error) {
    $("#hhShareMsg").textContent = res.error;
    return;
  }
  hhShared = !!res.shared;
  renderHouseholdShare();
  $("#hhShareMsg").textContent = hhShared ? "Your list is now shared." : "Your list is private again.";
  loadHousehold();
};

const hhNightRunBtn = $("#hhNightRunBtn");
if (hhNightRunBtn) hhNightRunBtn.onclick = () => runMovieNight();
const hhNightPickBtn = $("#hhNightPickBtn");
if (hhNightPickBtn) hhNightPickBtn.onclick = () => pickMovieNight();
const hhNightKind = $("#hhNightKind");
if (hhNightKind) hhNightKind.onchange = () => {
  if (hhNightItems.length || hhNightMatches.length) runMovieNight();
};
const hhNightPlayable = $("#hhNightPlayable");
if (hhNightPlayable) hhNightPlayable.onchange = () => {
  if (hhNightItems.length || hhNightMatches.length) runMovieNight();
};

async function loadManage() {
  const signedIn = !!(wlToken && wlProfile);
  $("#mgGate").classList.toggle("hidden", signedIn);
  $("#mgApp").classList.toggle("hidden", !signedIn);
  if (!signedIn) return;
  const prefs = await wlApi("/api/tv/manage/prefs");
  if (!prefs) return;
  if (prefs.error) {
    $("#mgPrefsMsg").textContent = prefs.error;
    return;
  }
  $("#mgAudio").value = prefs.audio_lang || "auto";
  $("#mgSubs").value = prefs.subtitle_lang || "ell";
  $("#mgQuality").value = prefs.quality || "auto";
}

const mgPrefsForm = $("#mgPrefsForm");
if (mgPrefsForm) mgPrefsForm.onsubmit = async e => {
  e.preventDefault();
  $("#mgPrefsMsg").textContent = "Saving…";
  const saved = await wlApi("/api/tv/manage/prefs", {method: "POST", body: JSON.stringify({
    audio_lang: $("#mgAudio").value,
    subtitle_lang: $("#mgSubs").value,
    quality: $("#mgQuality").value,
  })});
  $("#mgPrefsMsg").textContent = saved && !saved.error ? "Preferences saved for this profile."
    : ((saved && saved.error) || "Could not save preferences.");
};

const mgDiagBtn = $("#mgDiagBtn");
if (mgDiagBtn) mgDiagBtn.onclick = async () => {
  $("#mgDiagMsg").textContent = "Refreshing…";
  try {
    const data = await wlApi("/api/tv/manage/diagnostics");
    if (!data) return;
    if (data.error) {
      $("#mgDiagMsg").textContent = data.error;
      return;
    }
    const sessions = data.sessions || [];
    const errors = data.errors || [];
    const rows = [];
    rows.push(`<div class="rowitem"><div><strong>${sessions.length} session${sessions.length === 1 ? "" : "s"}</strong><div class="small muted">${data.playing || 0} playing now</div></div></div>`);
    sessions.forEach(session => {
      rows.push(`<div class="rowitem"><div><strong>${esc(session.device)}</strong><div class="small muted">${esc(session.client || "")}${session.now_playing ? " · " + esc(session.now_playing) : " · Idle"}</div></div></div>`);
    });
    errors.slice(0, 8).forEach(entry => {
      rows.push(`<div class="rowitem"><div><span class="chip ${entry.level === "error" ? "bad" : "warn"}">${esc(entry.level || "error")}</span> <span class="small">${esc(entry.message || "")}</span></div></div>`);
    });
    $("#mgDiagList").innerHTML = rows.join("") || `<span class="muted small">No sessions or TV errors yet.</span>`;
    $("#mgDiagMsg").textContent = "";
  } catch (err) {
    $("#mgDiagMsg").textContent = err.message || "Could not load diagnostics.";
  }
};

const mgLibBtn = $("#mgLibBtn");
if (mgLibBtn) mgLibBtn.onclick = async () => {
  $("#mgLibMsg").textContent = "Scanning…";
  try {
    const data = await wlApi("/api/tv/manage/library");
    if (!data) return;
    if (data.error) {
      $("#mgLibMsg").textContent = data.error;
      return;
    }
    const rows = [];
    rows.push(`<div class="rowitem"><div><strong>${data.movies || 0} movies · ${data.shows || 0} shows</strong><div class="small muted">${data.greek_checked || 0} movies checked for Greek tracks</div></div></div>`);
    (data.duplicates || []).forEach(item => {
      rows.push(`<div class="rowitem"><div><strong>${esc(item.title)}</strong><div class="small muted">Duplicate ${esc(item.kind)} · ${item.count} copies</div></div></div>`);
    });
    (data.missing_greek || []).forEach(item => {
      rows.push(`<div class="rowitem"><div><strong>${esc(item.title)}</strong><div class="small muted">Greek ${esc(item.greek)}</div></div></div>`);
    });
    (data.empty_shows || []).forEach(item => {
      rows.push(`<div class="rowitem"><div><strong>${esc(item.title)}</strong><div class="small muted">Show has no episodes in Jellyfin</div></div></div>`);
    });
    (data.missing_watchlist || []).forEach(item => {
      rows.push(`<div class="rowitem"><div><strong>${esc(item.title)}</strong><div class="small muted">On the watchlist, not in the library</div></div></div>`);
    });
    $("#mgLibList").innerHTML = rows.join("");
    $("#mgLibMsg").textContent = data.truncated
      ? "Scan finished. The library is larger than this scan, so missing watchlist titles were skipped."
      : "Scan finished. Nothing was changed.";
  } catch (err) {
    $("#mgLibMsg").textContent = err.message || "Could not scan the library.";
  }
};

document.addEventListener("click", async e => {
  const approve = e.target.closest("[data-approve]");
  const deny = e.target.closest("[data-deny]");
  if (!approve && !deny) return;
  const id = Number((approve || deny).dataset[approve ? "approve" : "deny"]);
  const res = await api("/api/requests/decide", {method: "POST", body: JSON.stringify({id, action: approve ? "approve" : "deny"})});
  if (res && res.error) alert(res.error);
  loadPendingRequests();
  refresh();
});

loadSettings();
refresh();
showPage(pageFromHash());
hideJellyfinTabs();
setInterval(refresh, 5000);

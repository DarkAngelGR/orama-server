import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import {fileURLToPath} from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const VOID = new Set(["area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"]);

function decode(s) {
  return String(s).replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
}

class ClassList {
  constructor(el) { this.el = el; }
  _set() { return new Set(String(this.el.className || "").split(/\s+/).filter(Boolean)); }
  _write(set) { this.el.className = [...set].join(" "); }
  add(...names) { const s = this._set(); names.forEach(n => s.add(n)); this._write(s); }
  remove(...names) { const s = this._set(); names.forEach(n => s.delete(n)); this._write(s); }
  contains(name) { return this._set().has(name); }
  toggle(name, force) {
    const s = this._set();
    const on = force === undefined ? !s.has(name) : !!force;
    if (on) s.add(name); else s.delete(name);
    this._write(s);
    return on;
  }
}

class El {
  constructor(tag, doc) {
    this.tagName = String(tag || "div").toUpperCase();
    this.ownerDocument = doc;
    this.parentNode = null;
    this.childNodes = [];
    this.attrs = {};
    this.className = "";
    this.style = {};
    this.dataset = {};
    this._listeners = {};
    this._value = "";
    this.disabled = false;
    this.checked = false;
    this.selected = false;
    this.onclick = null;
    this.onchange = null;
    this.onsubmit = null;
    this.classList = new ClassList(this);
  }
  get children() { return this.childNodes.filter(n => n instanceof El); }
  get isConnected() {
    let n = this;
    while (n) {
      if (n === this.ownerDocument) return true;
      n = n.parentNode;
    }
    return false;
  }
  get parentElement() { return this.parentNode instanceof El ? this.parentNode : null; }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.setAttribute("id", v); }
  get hidden() { return this.classList.contains("hidden"); }
  get value() {
    if (this.tagName === "SELECT") {
      const opt = this.children.find(c => c.tagName === "OPTION" && c.selected) || this.children.find(c => c.tagName === "OPTION");
      return opt ? opt.value : "";
    }
    return this._value;
  }
  set value(v) {
    if (this.tagName === "SELECT") {
      const want = String(v);
      this.children.forEach(c => { if (c.tagName === "OPTION") c.selected = c.value === want; });
      return;
    }
    this._value = String(v ?? "");
  }
  get options() { return this.children.filter(c => c.tagName === "OPTION"); }
  get elements() {
    const named = [];
    const walk = n => {
      n.children.forEach(c => {
        if (c.attrs.name) named.push(c);
        walk(c);
      });
    };
    walk(this);
    named.forEach((el, i) => { named[el.attrs.name] = el; named[i] = el; });
    return named;
  }
  setAttribute(name, value) {
    const v = String(value);
    this.attrs[name] = v;
    if (name === "class") this.className = v;
    if (name === "id") this.attrs.id = v;
    if (name.startsWith("data-")) {
      const key = name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      this.dataset[key] = v;
    }
    if (name === "disabled") this.disabled = true;
    if (name === "checked") this.checked = true;
    if (name === "selected") this.selected = true;
    if (name === "value") this._value = v;
    if (name === "type") this.type = v;
    if (name === "name") this.name = v;
  }
  getAttribute(name) { return this.attrs[name] ?? null; }
  appendChild(child) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    this.childNodes.push(child);
    return child;
  }
  removeChild(child) {
    this.childNodes = this.childNodes.filter(n => n !== child);
    child.parentNode = null;
    return child;
  }
  get textContent() {
    return this.childNodes.map(n => n instanceof El ? n.textContent : String(n)).join("");
  }
  set textContent(v) {
    this.childNodes.forEach(n => { if (n instanceof El) n.parentNode = null; });
    this.childNodes = [];
    if (v != null && v !== "") this.childNodes.push(String(v));
  }
  get innerHTML() { return this.childNodes.map(n => n instanceof El ? n.outerHTML : String(n)).join(""); }
  set innerHTML(html) {
    this.childNodes.forEach(n => { if (n instanceof El) n.parentNode = null; });
    this.childNodes = [];
    parseFragment(String(html ?? ""), this, this.ownerDocument);
    if (this.tagName === "SELECT") {
      const selected = this.children.find(c => c.tagName === "OPTION" && (c.selected || c.attrs.selected != null));
      if (selected) this.value = selected.value;
    }
  }
  get outerHTML() {
    const attrs = Object.entries(this.attrs).map(([k, v]) => ` ${k}="${v}"`).join("");
    if (VOID.has(this.tagName.toLowerCase())) return `<${this.tagName.toLowerCase()}${attrs}>`;
    return `<${this.tagName.toLowerCase()}${attrs}>${this.innerHTML}</${this.tagName.toLowerCase()}>`;
  }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  dispatch(type, event = {}) {
    const ev = {preventDefault() {}, target: this, ...event};
    if (type === "click" && typeof this.onclick === "function") this.onclick(ev);
    if (type === "change" && typeof this.onchange === "function") this.onchange(ev);
    if (type === "submit" && typeof this.onsubmit === "function") this.onsubmit(ev);
    (this._listeners[type] || []).forEach(fn => fn(ev));
  }
  click() { if (!this.disabled) this.dispatch("click"); }
  reset() {
    const walk = n => n.children.forEach(c => {
      if (c.tagName === "INPUT" || c.tagName === "SELECT" || c.tagName === "TEXTAREA") c.value = c.attrs.value || "";
      walk(c);
    });
    walk(this);
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [];
    const parts = String(sel).split(",").map(s => s.trim()).filter(Boolean);
    const walk = n => {
      n.children.forEach(c => {
        if (parts.some(p => matchSelector(c, p, this))) out.push(c);
        walk(c);
      });
    };
    walk(this);
    return out;
  }
  closest(sel) {
    let n = this;
    while (n && n instanceof El) {
      if (matchSelector(n, sel, n.parentNode || n.ownerDocument)) return n;
      n = n.parentNode;
    }
    return null;
  }
  focus() {}
  scrollIntoView() {}
  insertAdjacentHTML(position, html) {
    const holder = new El("div", this.ownerDocument);
    parseFragment(String(html ?? ""), holder, this.ownerDocument);
    const nodes = [...holder.childNodes];
    if (position === "afterbegin") {
      nodes.reverse().forEach(n => {
        if (n instanceof El && n.parentNode) n.parentNode.removeChild(n);
        if (n instanceof El) n.parentNode = this;
        this.childNodes.unshift(n);
      });
      return;
    }
    nodes.forEach(n => {
      if (n instanceof El) this.appendChild(n);
      else this.childNodes.push(n);
    });
  }
}

function matchSimple(el, simple) {
  if (!simple || simple === "*") return true;
  const re = /([#.]?[\w-]+|\[[^\]]+\])/g;
  const tokens = simple.match(re) || [];
  return tokens.every(tok => {
    if (tok.startsWith("#")) return el.id === tok.slice(1);
    if (tok.startsWith(".")) return el.classList.contains(tok.slice(1));
    if (tok.startsWith("[")) {
      const m = tok.match(/^\[([^\]=\s]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]+)))?\]$/);
      if (!m) return false;
      const name = m[1];
      const want = m[2] ?? m[3] ?? m[4];
      const got = name.startsWith("data-")
        ? el.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())]
        : (name === "type" ? (el.type || el.attrs.type) : el.getAttribute(name));
      return want == null ? got != null && got !== "" || el.attrs[name] != null : String(got) === want;
    }
    return el.tagName === tok.toUpperCase();
  });
}

function matchSelector(el, selector, root) {
  const steps = selector.trim().split(/\s+/);
  if (!matchSimple(el, steps[steps.length - 1])) return false;
  let node = el.parentNode;
  for (let i = steps.length - 2; i >= 0; i--) {
    let found = false;
    while (node && node !== root.parentNode) {
      if (node instanceof El && matchSimple(node, steps[i])) { found = true; node = node.parentNode; break; }
      node = node.parentNode;
    }
    if (!found) return false;
  }
  return true;
}

function parseFragment(html, parent, doc) {
  const re = /<!--[\s\S]*?-->|<\/?([A-Za-z][\w:-]*)([^>]*)>|([^<]+)/g;
  const stack = [parent];
  let m;
  while ((m = re.exec(html))) {
    if (m[0].startsWith("<!--")) continue;
    if (m[3] != null) {
      stack[stack.length - 1].childNodes.push(decode(m[3]));
      continue;
    }
    const tag = m[1];
    const closing = m[0].startsWith("</");
    if (closing) {
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tagName === tag.toUpperCase()) { stack.length = i; break; }
      }
      continue;
    }
    const el = new El(tag, doc);
    const attrRe = /([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
    let a;
    const raw = m[2] || "";
    while ((a = attrRe.exec(raw))) {
      if (!a[1] || a[1] === "/") continue;
      el.setAttribute(a[1], decode(a[2] ?? a[3] ?? a[4] ?? ""));
    }
    if (el.attrs.class) el.className = el.attrs.class;
    stack[stack.length - 1].appendChild(el);
    const selfClose = /\/\s*$/.test(raw) || VOID.has(tag.toLowerCase());
    if (!selfClose) stack.push(el);
  }
}

function makeDocument(html) {
  const doc = new El("document", null);
  doc.ownerDocument = doc;
  doc.documentElement = doc;
  parseFragment(html.replace(/<!doctype html>/i, ""), doc, doc);
  doc.querySelector = sel => El.prototype.querySelector.call(doc, sel);
  doc.querySelectorAll = sel => El.prototype.querySelectorAll.call(doc, sel);
  doc.getElementById = id => doc.querySelector("#" + id);
  doc.createElement = tag => new El(tag, doc);
  return doc;
}

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

function wait(ms) { return new Promise(r => setTimeout(r, ms)); }
async function flush() { for (let i = 0; i < 12; i++) await wait(0); }

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

const html = fs.readFileSync(path.join(HERE, "ui.html"), "utf8");
const js = fs.readFileSync(path.join(HERE, "ui.js"), "utf8");
const css = fs.readFileSync(path.join(HERE, "ui.css"), "utf8");

assert(html.includes("wlImportContinue"), "Continue import control is missing");
assert(html.includes('id="wlImportMsg"'), "Import status is missing");
assert(!html.includes("wlGreekBox"), "Greek results should sit beside the clicked title");
assert(css.includes(".wl-actions"), "Watchlist actions need a wrapping layout");
assert(js.includes('JSON.stringify({offset:'), "Import must POST an offset");
assert(js.includes("Forced Greek only") && js.includes("Greek subtitles"), "Greek labels missing");
assert(js.includes("Greek status unknown") && js.includes("No Greek subtitles"), "none/unknown labels missing");
assert(html.includes('name="notify_ready"') && html.includes('name="subtitle_retries"'), "Ready settings missing");
assert(html.includes('name="notify_discovery"'), "Discovery notification setting missing");
assert(html.includes('id="wlAvailBtn"') && html.includes('name="watchlist_auto_request"') && js.includes("/api/tv/watchlist/availability"), "Availability UI missing");
assert(html.includes('id="pendingBox"') && html.includes('name="request_approval"') && js.includes("/api/requests/pending"), "Request approval UI missing");
assert(html.includes('id="page-discovery"') && html.includes('id="discFollowForm"'), "Discovery page missing");
assert(html.includes('id="page-household"') && html.includes('data-page="household"'), "Household page missing");
assert(html.includes('href="/companion"'), "Companion link missing");
assert(html.includes('id="page-manage"') && html.includes('data-page="manage"'), "Manage page missing");
assert(html.includes('id="railMore"') && html.includes('id="railSheet"') && js.includes("placeRail"), "Mobile More menu missing");
assert(js.includes("/api/tv/manage/prefs") && js.includes("/api/tv/manage/library"), "Manage API calls missing");
assert(html.includes('id="wlListsCard"') && js.includes("/api/tv/watchlist/lists"), "Custom lists missing");
{
  const companion = fs.readFileSync(path.join(HERE, "companion.html"), "utf8");
  const companionJs = fs.readFileSync(path.join(HERE, "companion.js"), "utf8");
  assert(companion.includes('id="newListForm"') && companionJs.includes("/api/tv/watchlist/lists"), "Companion lists missing");
  assert(companionJs.includes("/api/tv/watchlist/availability"), "Companion availability missing");
}
assert(html.includes('id="hhGate"') && html.includes('id="hhShareToggle"') && html.includes('id="hhMemberList"'),
  "Household sharing controls missing");
assert(html.includes('id="hhSharedList"') && html.includes('id="hhNightProfiles"') && html.includes('id="hhNightRunBtn"'),
  "Household Movie Night controls missing");
assert(html.includes('id="hhNightPickBtn"') && html.includes('id="hhNightMatches"') && html.includes('id="hhNightList"'),
  "Household Movie Night results missing");
assert(js.includes("/api/tv/household/profiles") && js.includes("/api/tv/household/sharing"), "Household API calls missing");
assert(js.includes("/api/tv/household/movie-night") && js.includes("/api/tv/household/list"), "Household list calls missing");
assert(html.includes("Shared filmography") && html.includes("Franchise completion") && html.includes("Release calendar"),
  "Discovery cards missing");
assert(!html.includes('card jf-only" id="discSharedCard"') && html.includes('id="discSharedCard"'),
  "Shared filmography must stay available without Jellyfin");
assert(html.includes('card jf-only" id="discFollowCard"') && html.includes('card jf-only" id="discFranchiseCard"'),
  "Followed people and franchises stay Jellyfin-only");
assert(html.includes('fieldset class="jf-only"') && html.includes('name="jellyfin_api_key"'),
  "Jellyfin API key fieldset must hide without Jellyfin");
assert(html.includes('label class="jf-only"><input type="checkbox" name="request_approval"')
  && html.includes('label class="jf-only">Daily request limit')
  && html.includes('label class="jf-only">Weekly request limit'),
  "Per-profile approval and limits must hide without Jellyfin");
assert(js.includes("/api/tv/watchlist/follows") && js.includes("/api/tv/person/shared"), "Discovery API calls missing");
assert(js.includes("/api/tv/watchlist/franchises") && js.includes("/api/tv/calendar?days=30"), "Franchise/calendar calls missing");
assert(html.includes('name="subtitle_retry_max"') && html.includes('name="subtitle_min_score"'), "Retry limits missing");
assert(html.includes('name="jellyfin_api_key"'), "Jellyfin API key field missing");
assert(html.includes('id="statusCards"') && html.includes('id="statusHost"') && html.includes('id="statusServices"'),
  "Overview status cards missing");
assert(html.includes('name="status_services"') && html.includes('for="status_services"'),
  "Extra status services setting missing");
assert(js.includes("/api/dash") && js.includes("esc(s.name)") && js.includes('up ? "Up" : "Down"'),
  "Status cards must fetch /api/dash, escape names, and label up/down in text");
assert(css.includes(".status-services") && css.includes(".status-host"), "Status card layout missing");
assert(js.includes("Retry Greek subtitles") && js.includes("Searching ("), "Watch status labels missing");
assert(!js.includes("localStorage") && !js.includes("sessionStorage"), "Dashboard must not persist tokens in web storage");
assert(html.includes('id="containerUpdatesCard"') && html.includes('id="cuCheck"'),
  "Container update checks section missing");
assert(js.includes("/api/containers") && !js.includes("/api/containers/update"), "Container check API calls missing");
assert(!js.includes("/api/updates/containers"), "Container checks must not use the TV /api/updates prefix");
assert(html.includes("orama-updater") && !html.includes("UPDATE_PASSWORD"), "Off-by-default enable instructions missing");
assert(html.includes("does not change containers"), "UI must not imply Orama will perform the update");
assert(html.includes("the way you normally do"), "UI must tell the owner to update the usual way");
assert(!js.includes("Copy command") && !css.includes(".cu-cmd"), "Update command UI must be gone");
assert(js.includes("textContent") && js.includes("createElement"), "Container rows must render with textContent");
assert(!html.includes("compose folder"), "UI must not ask to mount compose folders");

const intervals = [];
const timeouts = [];
const document = makeDocument(html);
const fetchLog = [];
let fetchImpl = async () => jsonResponse({});

const sandbox = {
  document,
  window: null,
  location: {hash: "#watchlist"},
  history: {replaceState() {}},
  fetch: (...args) => fetchImpl(...args),
  setInterval: (fn, ms) => { const id = intervals.length + 1; intervals.push(id); return id; },
  clearInterval: () => {},
  setTimeout: (fn, ms) => { const id = setTimeout(fn, ms); timeouts.push(id); return id; },
  clearTimeout,
  confirm: () => true,
  alert: () => {},
  Blob: class { constructor() {} },
  URL: {createObjectURL: () => "blob:x", revokeObjectURL() {}},
  console,
  navigator: {clipboard: {writeText: async () => {}}},
};
sandbox.window = sandbox;
sandbox.window.open = () => null;
sandbox.window.addEventListener = () => {};
vm.createContext(sandbox);
vm.runInContext(js, sandbox);

const $ = sel => document.querySelector(sel);
const profile = {id: "srv:ada", name: "Ada", admin: true, can_request: true};
const items = [
  {kind: "movie", tmdb: 27205, title: "Inception", year: 2010},
  {kind: "show", tvdb: 81189, title: "Breaking Bad", year: 2008},
];

function defaultFetch(handlers) {
  return async (url, opts = {}) => {
    const pathName = String(url);
    const method = (opts.method || "GET").toUpperCase();
    const body = opts.body ? JSON.parse(opts.body) : null;
    fetchLog.push({path: pathName, method, body});
    if (handlers) {
      const hit = await handlers(pathName, method, body, opts);
      if (hit) return hit;
    }
    if (pathName === "/api/status") return jsonResponse({interval_min: 30, recent: [], updates: {}});
    if (pathName === "/api/dash") return jsonResponse({
      cpu: {load: [0.42, 0.3, 0.2]},
      memory: {used: 4 * 1024 ** 3, total: 8 * 1024 ** 3},
      disks: [{path: "/data", free: 10 * 1024 ** 3, total: 40 * 1024 ** 3}],
      services: [
        {name: "Plex", up: true, latency_ms: 12},
        {name: "Sonarr", up: false, latency_ms: null},
      ],
    });
    if (pathName === "/api/tv-errors") return jsonResponse({logs: [], perf: [], auto_fetches: []});
    if (pathName === "/api/cleanup") return jsonResponse({pending: [], kept: []});
    if (pathName === "/api/settings") return jsonResponse({});
    if (pathName === "/api/tv/watchlist/status") return jsonResponse({password_set: true, jellyfin_configured: true, lookup: true});
    if (pathName === "/api/tv/watchlist/login" && method === "POST") {
      return jsonResponse({token: "tok-ada", profile});
    }
    if (pathName === "/api/tv/watchlist") return jsonResponse({profile, items});
    if (pathName === "/api/tv/watchlist/import" && method === "GET") {
      return jsonResponse({available: true, admin: true, plex_sync_configured: false, reason: ""});
    }
    if (pathName === "/api/tv/household/profiles") {
      return jsonResponse({ok: true, me: {profile: profile.id, name: profile.name, shared: false, saved_count: 2},
        profiles: [{profile: profile.id, name: profile.name, shared: false, is_me: true, saved_count: 2}],
        shared_count: 0});
    }
    if (pathName.startsWith("/api/tv/household/list")) {
      return jsonResponse({ok: true, me: {profile: profile.id, name: profile.name, shared: false, saved_count: 2},
        shared_profiles: [], items: []});
    }
    if (pathName.startsWith("/api/tv/household/movie-night")) {
      return jsonResponse({ok: true, selected_profiles: [{profile: profile.id, name: profile.name, is_me: true}],
        matches: [], items: []});
    }
    if (pathName === "/api/tv/household/sharing" && method === "POST") {
      return jsonResponse({ok: true, shared: !!(body && body.shared), profile: profile.id, name: profile.name});
    }
    return jsonResponse({});
  };
}

async function signIn() {
  $("#wlUser").value = "ada";
  $("#wlPass").value = "pw";
  $("#wlLogin").dispatch("submit");
  await flush();
  await wait(20);
}

fetchImpl = defaultFetch();
await flush();
await wait(20);
await vm.runInContext("refresh()", sandbox);
await flush();
assert($("#statusHost").textContent.includes("CPU load") && $("#statusHost").textContent.includes("Memory used"),
  "Overview must show host status cards");
assert($("#statusServices").textContent.includes("Plex") && $("#statusServices").textContent.includes("Up"),
  "A reachable service must be labelled Up");
assert($("#statusServices").textContent.includes("Sonarr") && $("#statusServices").textContent.includes("Down"),
  "An unreachable service must be labelled Down");
assert(fetchLog.some(x => x.path === "/api/dash"), "Overview must load /api/dash");
await signIn();
assert($("#wlWho").textContent.includes("Ada"), "Sign-in should show the profile");
assert($("#wlList").textContent.includes("Inception"), "Watchlist should render saved titles");
assert($("#wlList").querySelector("[data-wl-req]"), "Request action should remain");
assert($("#wlList").querySelector("[data-wl-del]"), "Remove action should remain");
assert($("#wlExport"), "Backup export should remain");

// Import paging, persisted summary, unmatched-only continue, duplicate click block.
let importCalls = 0;
fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName === "/api/tv/watchlist/import" && method === "POST") {
    importCalls++;
    await wait(30);
    if (body.offset === 0) {
      return jsonResponse({added: 0, skipped: 0, unmatched: 1, errors: 0, truncated: true, next_offset: 1, items});
    }
    assert(body.offset === 1, "Continue must send next_offset from the previous batch");
    return jsonResponse({added: 1, skipped: 0, unmatched: 0, errors: 0, truncated: false, next_offset: null, items});
  }
});
$("#wlImport").click();
$("#wlImport").click();
await wait(10);
assert(importCalls === 1, "Duplicate import clicks must be blocked");
await wait(80);
await flush();
assert(fetchLog.some(x => x.method === "POST" && x.path === "/api/tv/watchlist/import" && x.body && x.body.offset === 0),
  "First import must POST offset 0");
assert($("#wlImportMsg").textContent.includes("unmatched 1"), "Import summary must survive the watchlist refresh");
assert(!$("#wlImportContinue").classList.contains("hidden"), "Continue must appear when more titles remain");
$("#wlImportContinue").click();
await wait(80);
await flush();
assert($("#wlImportMsg").textContent.includes("Imported 1"), "Continue should accumulate imported titles");
assert($("#wlImportMsg").textContent.includes("unmatched 1"), "Unmatched titles from the first batch must stay in the summary");

// Refresh must not wipe a finished summary.
await vm.runInContext("loadWatchlist()", sandbox);
await flush();
assert($("#wlImportMsg").textContent.includes("Imported 1"), "Later refresh must keep the import summary");

// Continue (offset > 0) failure must keep the batch retryable and accumulate prior totals.
let continueFailOnce = true;
const continueOffsets = [];
fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName === "/api/tv/watchlist/import" && method === "POST") {
    continueOffsets.push(body.offset);
    if (body.offset === 0) {
      return jsonResponse({added: 2, skipped: 0, unmatched: 1, errors: 0, truncated: true, next_offset: 1, items});
    }
    assert(body.offset === 1, "Continue must send next_offset from the previous batch");
    if (continueFailOnce) {
      continueFailOnce = false;
      return jsonResponse({error: "Plex import failed"}, 502);
    }
    return jsonResponse({added: 3, skipped: 0, unmatched: 0, errors: 0, truncated: false, next_offset: null, items});
  }
});
$("#wlImport").click();
await wait(40);
await flush();
assert($("#wlImportMsg").textContent.includes("Imported 2"), "First batch summary must be visible before Continue");
assert($("#wlImportMsg").textContent.includes("unmatched 1"), "First batch unmatched titles must be in the summary");
assert(!$("#wlImportContinue").classList.contains("hidden"), "Continue must appear after a truncated first batch");
$("#wlImportContinue").click();
await wait(40);
await flush();
assert($("#wlImportMsg").textContent.includes("Plex import failed"), "A failed Continue must show the error text");
assert(!$("#wlImportMsg").textContent.includes("Imported 2"), "A failed Continue must not keep the prior summary");
assert(!$("#wlImportContinue").classList.contains("hidden"), "Continue must stay visible after a failed next batch");
assert(!$("#wlImportContinue").disabled, "Continue must stay enabled so the user can retry");
$("#wlImportContinue").click();
await wait(40);
await flush();
assert(continueOffsets.filter(offset => offset === 1).length === 2, "Retrying Continue must send offset 1 again");
assert($("#wlImportMsg").textContent.includes("Imported 5"), "Retrying Continue must accumulate the first batch totals");
assert($("#wlImportMsg").textContent.includes("unmatched 1"), "Retrying Continue must keep unmatched titles from the first batch");

// Failed fresh import after a truncated batch must hide Continue.
let truncatedReady = false;
fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName === "/api/tv/watchlist/import" && method === "POST") {
    if (!truncatedReady && body.offset === 0) {
      truncatedReady = true;
      return jsonResponse({added: 0, skipped: 0, unmatched: 1, errors: 0, truncated: true, next_offset: 1, items});
    }
    return jsonResponse({error: "Plex import failed"}, 502);
  }
});
$("#wlImport").click();
await wait(40);
await flush();
assert(!$("#wlImportContinue").classList.contains("hidden"), "Truncated batch must show Continue before the retry");
$("#wlImport").click();
await wait(40);
await flush();
assert($("#wlImportMsg").textContent.includes("Plex import failed"), "A failed fresh import must show the error");
assert($("#wlImportContinue").classList.contains("hidden"), "A failed fresh import must hide Continue");
assert($("#wlImportContinue").disabled, "A failed fresh import must disable Continue");

// Late wlShowImport must not replace an import error with Ready.
fetchImpl = defaultFetch(async (pathName, method) => {
  if (pathName === "/api/tv/watchlist/import" && method === "POST") {
    return jsonResponse({error: "Could not read the Plex watchlist. Retry this batch."}, 502);
  }
});
$("#wlImport").click();
await wait(40);
await flush();
assert($("#wlImportMsg").textContent.includes("Could not read the Plex watchlist"), "Import error must be visible");
await vm.runInContext("loadWatchlist()", sandbox);
await flush();
await wait(20);
assert($("#wlImportMsg").textContent.includes("Could not read the Plex watchlist"),
  "A late import status refresh must not overwrite the error with Ready");
assert(!$("#wlImportMsg").textContent.includes("Ready"), "Ready must not replace the import error");

// Stale import after logout + re-login must not clear the newer session's busy flag.
let releaseStale, releaseFresh;
let importWave = 0;
fetchImpl = defaultFetch(async (pathName, method) => {
  if (pathName === "/api/tv/watchlist/import" && method === "POST") {
    importWave++;
    if (importWave === 1) {
      await new Promise(r => { releaseStale = r; });
      return jsonResponse({added: 1, skipped: 0, unmatched: 0, errors: 0, truncated: false, next_offset: null, items});
    }
    await new Promise(r => { releaseFresh = r; });
    return jsonResponse({added: 2, skipped: 0, unmatched: 0, errors: 0, truncated: false, next_offset: null, items});
  }
});
$("#wlImport").click();
await wait(10);
assert(typeof releaseStale === "function", "The first import must still be in flight");
vm.runInContext("wlClearAuth()", sandbox);
await signIn();
$("#wlImport").click();
await wait(10);
assert(typeof releaseFresh === "function", "The newer session must start its own import");
assert(vm.runInContext("wlImportBusy", sandbox) === true, "The newer import must mark the dashboard busy");
releaseStale();
await wait(30);
await flush();
assert(vm.runInContext("wlImportBusy", sandbox) === true,
  "A stale import after logout and re-login must not clear busy for the newer import");
releaseFresh();
await wait(40);
await flush();
assert(vm.runInContext("wlImportBusy", sandbox) === false, "The newer import must clear busy when it finishes");

// Admin-only and sync-disabled status.
fetchImpl = defaultFetch(async (pathName, method) => {
  if (pathName === "/api/tv/watchlist/import" && method === "GET") {
    return jsonResponse({available: false, admin: false, reason: "Only a Jellyfin administrator can import a Plex watchlist"});
  }
});
vm.runInContext("wlImportHold.totals = null; wlImportHold.text = '';", sandbox);
await vm.runInContext("wlShowImport()", sandbox);
assert($("#wlImportMsg").textContent.includes("administrator"), "Non-admin profiles need an import status");
assert($("#wlImport").disabled, "Import stays blocked for non-admin profiles");

fetchImpl = defaultFetch(async (pathName, method) => {
  if (pathName === "/api/tv/watchlist/import" && method === "GET") {
    return jsonResponse({
      available: false, admin: true, plex_sync_configured: true,
      reason: "Turn off Plex watchlist sync before importing. Import is blocked while Plex sync is configured.",
    });
  }
});
await vm.runInContext("wlShowImport()", sandbox);
assert($("#wlImportMsg").textContent.toLowerCase().includes("sync"), "Sync-disabled import status must be shown");

// Slow movie must not overwrite a newer episode result.
let releaseMovie;
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName.includes("kind=movie")) {
    await new Promise(r => { releaseMovie = r; });
    return jsonResponse({found: true, versions: [{label: "Version 1 (mkv)", greek: "full"}]});
  }
  if (pathName.includes("kind=show")) {
    return jsonResponse({
      found: true,
      episodes: [
        {season: 1, episode: 1, title: "Pilot"},
        {season: 1, episode: 2, title: "Cat's in the Bag"},
        {season: 2, episode: 1, title: "Seven Thirty-Seven"},
      ],
    });
  }
  if (pathName.includes("kind=episode") && pathName.includes("episode=1") && pathName.includes("season=1")) {
    return jsonResponse({found: true, title: "Pilot", versions: [{label: "Version 1 (mkv)", greek: "forced"}]});
  }
  if (pathName.includes("kind=episode")) {
    return jsonResponse({found: true, title: "Other", versions: [
      {label: "Version 1 (mkv)", greek: "none"},
      {label: "Version 2 (mp4)", greek: "unknown"},
    ]});
  }
});
const movieBtn = $("#wlList").querySelector('[data-wl-subs="movie:27205"]');
const showBtn = $("#wlList").querySelector('[data-wl-subs="show:81189"]');
movieBtn.click();
await wait(5);
showBtn.click();
await wait(30);
await flush();
const showPanel = $("#wlList").querySelector('[data-wl-greek-panel="show:81189"]');
assert(showPanel && !showPanel.classList.contains("hidden"), "Greek results must open beside the clicked show");
assert(showPanel.querySelector("[data-wl-season]") && showPanel.querySelector("[data-wl-episode]"),
  "Large shows need season and episode selects");
assert(showPanel.textContent.includes("Forced Greek only"), "Forced-only tracks must be labeled");
assert(showPanel.textContent.includes("Retry Greek subtitles"), "Forced-only episodes need a retry button");
releaseMovie();
await wait(20);
await flush();
assert(showPanel.textContent.includes("Forced Greek only"), "A slow movie reply must not overwrite the episode status");
assert(!showPanel.textContent.includes("Greek subtitles") || showPanel.textContent.includes("Forced Greek only"),
  "Episode status should remain after the late movie reply");

const episodeSel = showPanel.querySelector("[data-wl-episode]");
episodeSel.value = "2";
episodeSel.dispatch("change");
await wait(20);
await flush();
assert(showPanel.textContent.includes("No Greek subtitles"), "Episode changes must refresh Greek status");
assert(showPanel.textContent.includes("Version 2 (mp4)"), "Each installed version must stay distinct");
assert(showPanel.textContent.includes("Greek status unknown"), "Unknown must stay distinct from none");

let releaseLate;
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName.includes("/api/tv/watchlist/subtitles")) {
    await new Promise(r => { releaseLate = r; });
    return jsonResponse({found: true, versions: [{label: "Version 1 (mkv)", greek: "full"}]});
  }
});
await vm.runInContext("loadWatchlist()", sandbox);
await flush();
$("#wlList").querySelector('[data-wl-subs="movie:27205"]').click();
await wait(5);
vm.runInContext("wlClearAuth()", sandbox);
releaseLate();
await wait(20);
await flush();
assert(!$("#wlList").textContent.includes("Greek subtitles"), "A late reply after logout must not restore Greek results");
assert(!$("#wlImportMsg").textContent, "Logout must clear the import summary");
assert(!$("#wlList").querySelector("[data-wl-greek-panel]:not(.hidden)"), "Logout must clear Greek results");

fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName.includes("/api/tv/watchlist/subtitles/retry") && method === "POST") {
    assert(body.kind === "movie" && body.tmdb === 27205, "Retry must send the selected movie");
    return jsonResponse({ok: true, found: true, downloaded: true, versions: [{label: "Version 1 (mkv)", greek: "full"}],
      watch: {status: "ready", attempts: 1, max_attempts: 4}});
  }
  if (pathName.includes("kind=movie")) {
    return jsonResponse({found: true, title: "Inception", versions: [{label: "Version 1 (mkv)", greek: "none"}],
      watch: {status: "searching", attempts: 1, max_attempts: 4}});
  }
});
await vm.runInContext("loadWatchlist()", sandbox);
await flush();
await signIn();
$("#wlList").querySelector('[data-wl-subs="movie:27205"]').click();
await wait(20);
await flush();
const moviePanel = $("#wlList").querySelector('[data-wl-greek-panel="movie:27205"]');
assert(moviePanel && moviePanel.textContent.includes("Searching (1/4)"), "Watch searching status must render");
assert(moviePanel.textContent.includes("Retry Greek subtitles"), "Missing Greek needs a retry button");
moviePanel.querySelector("[data-wl-retry]").click();
await wait(20);
await flush();
assert(fetchLog.some(x => x.method === "POST" && x.path === "/api/tv/watchlist/subtitles/retry"),
  "Retry button must POST the watchlist retry endpoint");

// Show retry must keep the series title, and changing episode must clear the retry error.
let showRetryTitle = null;
fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName.includes("/api/tv/watchlist/subtitles/retry") && method === "POST") {
    showRetryTitle = body && body.title;
    assert(body.kind === "episode" && body.tvdb === 81189, "Show retry must send the selected episode");
    return jsonResponse({error: "Bazarr isn't set up in watchlist-sync"}, 409);
  }
  if (pathName.includes("kind=show")) {
    return jsonResponse({
      found: true,
      episodes: [
        {season: 1, episode: 1, title: "Pilot"},
        {season: 1, episode: 2, title: "Cat's in the Bag"},
      ],
    });
  }
  if (pathName.includes("kind=episode") && pathName.includes("episode=1")) {
    return jsonResponse({found: true, title: "Pilot", versions: [{label: "Version 1 (mkv)", greek: "forced"}]});
  }
  if (pathName.includes("kind=episode")) {
    return jsonResponse({found: true, title: "Cat's in the Bag", versions: [{label: "Version 1 (mkv)", greek: "none"}]});
  }
});
$("#wlList").querySelector('[data-wl-subs="show:81189"]').click();
await wait(20);
await flush();
const retryShowPanel = $("#wlList").querySelector('[data-wl-greek-panel="show:81189"]');
assert(retryShowPanel && retryShowPanel.textContent.includes("Retry Greek subtitles"),
  "Forced-only show episode needs a retry button");
retryShowPanel.querySelector("[data-wl-retry]").click();
await wait(20);
await flush();
assert(showRetryTitle === "Breaking Bad", "Episode retry must send the show title, not the episode name");
assert(retryShowPanel.textContent.includes("Bazarr isn't set up in watchlist-sync"),
  "Show retry error must be visible");
const retryLive = retryShowPanel.querySelector(".wl-greek-result");
assert(retryLive && retryLive.querySelector(".wl-greek-retry-msg"),
  "Show retry error must render inside the live episode result");
const retryEpisodeSel = retryShowPanel.querySelector("[data-wl-episode]");
retryEpisodeSel.value = "2";
retryEpisodeSel.dispatch("change");
await wait(20);
await flush();
assert(!retryShowPanel.textContent.includes("Bazarr isn't set up in watchlist-sync"),
  "Changing episode must clear the previous retry error");
assert(retryShowPanel.textContent.includes("No Greek subtitles"),
  "Episode change after a retry error must still refresh Greek status");

fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName === "/api/tv/watchlist/follows" && method === "GET") {
    return jsonResponse({ok: true, items: [{person_id: 31, name: "Tom Hanks", thumb: "", added_at: 1, last_checked_at: 0}]});
  }
  if (pathName === "/api/tv/watchlist/follows" && method === "POST") {
    assert(body.name === "Meg Ryan", "Follow must send the typed name");
    return jsonResponse({ok: true, item: {person_id: 5344, name: "Meg Ryan", thumb: "", added_at: 2, last_checked_at: 0}});
  }
  if (pathName === "/api/tv/watchlist/follows/remove" && method === "POST") {
    assert(body.person_id === 31, "Unfollow must send the person id");
    return jsonResponse({ok: true, removed: true});
  }
  if (pathName.startsWith("/api/tv/person/shared")) {
    return jsonResponse({ok: true, people: [{name: "Tom Hanks"}, {name: "Meg Ryan"}],
      shared: [{kind: "movie", title: "Shared Hit", year: 2026}]});
  }
  if (pathName === "/api/tv/watchlist/franchises") {
    return jsonResponse({ok: true, items: [{
      tmdb: 77, title: "Saga", owned_count: 1, total_count: 2, missing_count: 1, complete: false,
      movies: [{title: "One", year: 2001, hasFile: true}, {title: "Two", year: 2003, hasFile: false}],
    }]});
  }
  if (pathName.startsWith("/api/tv/calendar")) {
    return jsonResponse({ok: true, items: [
      {kind: "episode", release_type: "air", show: "New Show", season: 1, episode: 1, title: "Sooner", air: "2026-12-26T01:00:00Z"},
      {kind: "movie", release_type: "cinemas", title: "Cinema Night", air: "2026-12-28T00:00:00Z"},
    ]});
  }
});
vm.runInContext('showPage("discovery")', sandbox);
await flush();
await wait(20);
assert($("#page-discovery") && !$("#page-discovery").classList.contains("hidden"), "Discovery page must open");
assert($("#discFollowList").textContent.includes("Tom Hanks"), "Followed people must render");
assert($("#discFranchiseList").textContent.includes("1 / 2 owned"), "Franchise counts must render");
assert($("#discFranchiseList").textContent.includes("Two"), "Missing franchise parts must render");
assert($("#discCalendarList").textContent.includes("New Show"), "Calendar episodes must render");
assert($("#discCalendarList").textContent.includes("Cinema Night"), "Calendar movies must render");
$("#discFollowName").value = "Meg Ryan";
$("#discFollowForm").dispatch("submit");
await wait(20);
await flush();
assert(fetchLog.some(x => x.method === "POST" && x.path === "/api/tv/watchlist/follows" && x.body && x.body.name === "Meg Ryan"),
  "Follow form must POST the person name");
$("#discFollowList").querySelector("[data-disc-unfollow]").click();
await wait(20);
await flush();
assert(fetchLog.some(x => x.method === "POST" && x.path === "/api/tv/watchlist/follows/remove"),
  "Unfollow must POST the remove endpoint");
$("#discPersonA").value = "Tom Hanks";
$("#discPersonB").value = "Meg Ryan";
$("#discSharedForm").dispatch("submit");
await wait(20);
await flush();
assert($("#discSharedList").textContent.includes("Shared Hit"), "Shared filmography must render compared titles");
$("#discFranchiseBtn").click();
await wait(20);
await flush();
assert(fetchLog.some(x => x.path === "/api/tv/watchlist/franchises"), "Franchise refresh must call the franchises endpoint");
assert(!js.includes("localStorage") && !js.includes("sessionStorage"), "Discovery must keep the Jellyfin token in memory");

$("#discFollowName").value = "Keep Me";
$("#discFollowMsg").textContent = "Following someone.";
$("#discFranchiseMsg").textContent = "Checking saved movies…";
$("#discSharedMsg").textContent = "Compare failed.";
$("#discCalendarMsg").textContent = "Calendar failed.";
vm.runInContext("wlClearAuth()", sandbox);
assert(!$("#discFollowList").textContent.includes("Tom Hanks"), "Logout must clear the followed people list");
assert(!$("#discFranchiseList").textContent.includes("Saga"), "Logout must clear franchise results");
assert(!$("#discFollowMsg").textContent, "Logout must clear the follow message");
assert(!$("#discFranchiseMsg").textContent, "Logout must clear the franchise message");
assert(!$("#discFollowName").value, "Logout must clear the follow name field");
assert(!$("#discSharedMsg").textContent && !$("#discCalendarMsg").textContent,
  "Logout must clear shared and calendar messages");
assert($("#discFollowList").textContent.includes("Sign in"), "Logout must restore the signed-out follow prompt");

await signIn();
fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName === "/api/tv/watchlist/follows" && method === "GET") {
    return jsonResponse({ok: true, items: [{person_id: 31, name: "Tom Hanks", thumb: "", added_at: 1, last_checked_at: 0}]});
  }
  if (pathName === "/api/tv/watchlist/franchises") {
    return jsonResponse({ok: true, items: [{
      tmdb: 77, title: "Saga", owned_count: 1, total_count: 2, missing_count: 1, complete: false,
      movies: [{title: "One", year: 2001, hasFile: true}, {title: "Two", year: 2003, hasFile: false}],
    }]});
  }
  if (pathName.startsWith("/api/tv/calendar")) {
    return jsonResponse({ok: true, items: [
      {kind: "movie", release_type: "cinemas", title: "Cinema Night", air: "2026-12-28T00:00:00Z"},
    ]});
  }
});
await vm.runInContext("loadDiscovery()", sandbox);
await flush();
await wait(20);
assert($("#discFollowList").textContent.includes("Tom Hanks"), "Discovery must reload after signing back in");

fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/tv/watchlist/franchises") {
    return jsonResponse({error: "Please sign in again."}, 401);
  }
});
$("#discFranchiseBtn").click();
await wait(20);
await flush();
assert(!$("#discFranchiseMsg").textContent.includes("Checking saved movies"),
  "A 401 franchise load must not stay stuck on Checking saved movies");
assert(!vm.runInContext("wlToken", sandbox), "A 401 must sign the dashboard out");

await signIn();
fetchImpl = defaultFetch(async (pathName, method) => {
  if (pathName === "/api/tv/watchlist/follows" && method === "GET") {
    return jsonResponse({ok: true, items: [{person_id: 31, name: "Tom Hanks", thumb: "", added_at: 1, last_checked_at: 0}]});
  }
  if (pathName === "/api/tv/watchlist/franchises") {
    return jsonResponse({ok: true, items: []});
  }
  if (pathName.startsWith("/api/tv/calendar")) {
    return jsonResponse({ok: true, items: [
      {kind: "movie", release_type: "cinemas", title: "Cinema Night", air: "2026-12-28T00:00:00Z"},
    ]});
  }
});
await vm.runInContext("loadDiscovery()", sandbox);
await flush();

let releaseSharedFirst, releaseSharedSecond;
let sharedWave = 0;
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName.startsWith("/api/tv/person/shared")) {
    sharedWave++;
    const wave = sharedWave;
    if (wave === 1) {
      await new Promise(r => { releaseSharedFirst = r; });
      return jsonResponse({ok: true, people: [{name: "Old A"}, {name: "Old B"}],
        shared: [{kind: "movie", title: "Stale Title", year: 1990}]});
    }
    await new Promise(r => { releaseSharedSecond = r; });
    return jsonResponse({ok: true, people: [{name: "Tom Hanks"}, {name: "Meg Ryan"}],
      shared: [{kind: "movie", title: "Shared Hit", year: 2026}]});
  }
});
$("#discPersonA").value = "Old A";
$("#discPersonB").value = "Old B";
$("#discSharedForm").dispatch("submit");
await wait(10);
assert(typeof releaseSharedFirst === "function", "The first compare must still be in flight");
$("#discPersonA").value = "Tom Hanks";
$("#discPersonB").value = "Meg Ryan";
$("#discSharedForm").dispatch("submit");
await wait(10);
assert(typeof releaseSharedSecond === "function", "The newer compare must start immediately");
releaseSharedSecond();
await wait(20);
await flush();
assert($("#discSharedList").textContent.includes("Shared Hit"), "The newer compare must render");
releaseSharedFirst();
await wait(20);
await flush();
assert($("#discSharedList").textContent.includes("Shared Hit"),
  "An older compare must not overwrite the newer shared results");
assert(!$("#discSharedList").textContent.includes("Stale Title"),
  "Out-of-order compare results must be ignored");

vm.runInContext("wlClearAuth()", sandbox);
let releaseStaleCalendar;
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName.startsWith("/api/tv/calendar")) {
    await new Promise(r => { releaseStaleCalendar = r; });
    return jsonResponse({ok: true, items: [
      {kind: "movie", release_type: "cinemas", title: "Stale Public Film", air: "2026-12-25T00:00:00Z"},
    ]});
  }
});
const staleCalendar = vm.runInContext("loadDiscoveryCalendar()", sandbox);
await wait(10);
assert(typeof releaseStaleCalendar === "function", "The signed-out calendar load must still be in flight");
fetchImpl = defaultFetch(async (pathName, method) => {
  if (pathName === "/api/tv/watchlist/follows" && method === "GET") {
    return jsonResponse({ok: true, items: []});
  }
  if (pathName === "/api/tv/watchlist/franchises") {
    return jsonResponse({ok: true, items: []});
  }
  if (pathName.startsWith("/api/tv/calendar")) {
    return jsonResponse({ok: true, items: [
      {kind: "show", release_type: "followed", title: "Signed Calendar Show", air: "2026-12-29T00:00:00Z",
        followed_by: ["Tom Hanks"]},
    ]});
  }
});
await signIn();
await vm.runInContext("loadDiscovery()", sandbox);
await flush();
await wait(20);
assert($("#discCalendarList").textContent.includes("Signed Calendar Show"),
  "Signed-in calendar must render followed releases");
releaseStaleCalendar();
await staleCalendar;
await wait(20);
await flush();
assert($("#discCalendarList").textContent.includes("Signed Calendar Show"),
  "A stale signed-out calendar must not overwrite the signed-in calendar");
assert(!$("#discCalendarList").textContent.includes("Stale Public Film"),
  "An unauthenticated in-flight calendar must not replace newer signed-in state");

vm.runInContext("wlClearAuth()", sandbox);
vm.runInContext('showPage("household")', sandbox);
await flush();
await wait(20);
assert($("#page-household") && !$("#page-household").classList.contains("hidden"), "Household page must open");
assert(!$("#hhGate").classList.contains("hidden"), "Household must stay gated while signed out");
assert($("#hhApp").classList.contains("hidden"), "Household app must stay hidden while signed out");
assert($("#hhMemberList").textContent.includes("Sign in"), "Signed-out household must prompt for Watchlist sign-in");

const hhMembers = [
  {profile: "srv:ada", name: "Ada", shared: true, is_me: true, saved_count: 2},
  {profile: "srv:bea", name: "Bea", shared: true, is_me: false, saved_count: 1},
];
fetchImpl = defaultFetch(async (pathName, method, body) => {
  if (pathName === "/api/tv/household/profiles") {
    return jsonResponse({ok: true, me: {profile: "srv:ada", name: "Ada", shared: true, saved_count: 2},
      profiles: hhMembers, shared_count: 2});
  }
  if (pathName.startsWith("/api/tv/household/list")) {
    return jsonResponse({ok: true, items: [
      {kind: "movie", tmdb: 27205, title: "Inception", year: 2010, saved_by: ["Ada", "Bea"], saved_count: 2, in_my_list: true},
      {kind: "movie", tmdb: 1, title: "<img src=x onerror=alert(1)>", year: 1999, saved_by: ["Bea"], saved_count: 1, in_my_list: false},
    ]});
  }
  if (pathName === "/api/tv/household/sharing" && method === "POST") {
    assert(body && typeof body.shared === "boolean", "Sharing toggle must POST a boolean");
    return jsonResponse({ok: true, shared: body.shared, profile: "srv:ada", name: "Ada"});
  }
  if (pathName.startsWith("/api/tv/household/movie-night")) {
    const playable = pathName.includes("playable=1");
    const moviesOnly = pathName.includes("kind=movie");
    const items = [
      {kind: "movie", tmdb: 27205, title: "Inception", year: 2010, match_count: 2, saved_by: ["Ada", "Bea"],
        playable: true, ready_status: "ready"},
      {kind: "show", tvdb: 81189, title: "Breaking Bad", year: 2008, match_count: 1, saved_by: ["Ada"],
        playable: false, ready_status: ""},
    ].filter(x => (!moviesOnly || x.kind === "movie") && (!playable || x.playable));
    return jsonResponse({ok: true, selected_profiles: hhMembers, matches: items.filter(x => x.match_count >= 2), items});
  }
});
await signIn();
vm.runInContext('showPage("household")', sandbox);
await flush();
await wait(20);
assert($("#hhGate").classList.contains("hidden"), "Household gate must hide after sign-in");
assert(!$("#hhApp").classList.contains("hidden"), "Household app must show after sign-in");
assert($("#hhMemberList").textContent.includes("Bea"), "Household members must render shared peers");
assert($("#hhSharedList").textContent.includes("Inception"), "Shared list must render overlapping titles");
assert(!$("#hhSharedList").querySelector("img"), "Shared titles must be escaped");
assert($("#hhSharedList").textContent.includes("<img src=x onerror=alert(1)>"),
  "Escaped shared titles must remain visible as text");
assert($("#hhShareToggle").textContent.includes("Stop sharing"), "Shared state must show the stop-sharing action");
$("#hhShareToggle").click();
await wait(20);
await flush();
assert(fetchLog.some(x => x.method === "POST" && x.path === "/api/tv/household/sharing" && x.body && x.body.shared === false),
  "Sharing toggle must POST the next boolean state");

assert($("#hhNightProfiles").querySelector("input[value='srv:bea']"), "Movie Night must list member checkboxes");
$("#hhNightRunBtn").click();
await wait(20);
await flush();
assert($("#hhNightMatches").textContent.includes("Inception"), "Movie Night matches must render overlapping titles");
assert($("#hhNightList").textContent.includes("Breaking Bad"), "Movie Night list must render all picks");
$("#hhNightKind").value = "movie";
$("#hhNightKind").dispatch("change");
await wait(20);
await flush();
assert(fetchLog.some(x => x.path.includes("/api/tv/household/movie-night") && x.path.includes("kind=movie")),
  "Movie Night kind filter must request movies");
assert(!$("#hhNightList").textContent.includes("Breaking Bad"), "Movie filter must hide shows");
$("#hhNightPlayable").checked = true;
$("#hhNightPlayable").dispatch("change");
await wait(20);
await flush();
assert(fetchLog.some(x => x.path.includes("/api/tv/household/movie-night") && x.path.includes("playable=1")),
  "Playable-only must request playable=1");
$("#hhNightPickBtn").click();
assert($("#hhNightMsg").textContent.includes("Tonight:"), "Pick one must choose a Movie Night title");

$("#hhShareMsg").textContent = "Sharing…";
$("#hhMemberMsg").textContent = "Loading members…";
$("#hhSharedMsg").textContent = "Loading shared titles…";
$("#hhNightMsg").textContent = "Finding picks…";
vm.runInContext("wlClearAuth()", sandbox);
assert(!$("#hhMemberList").textContent.includes("Bea"), "Logout must clear household members");
assert(!$("#hhSharedList").textContent.includes("Inception"), "Logout must clear the shared list");
assert(!$("#hhNightMatches").textContent.includes("Inception"), "Logout must clear Movie Night matches");
assert(!$("#hhShareMsg").textContent && !$("#hhNightMsg").textContent, "Logout must clear household messages");
assert($("#hhGate") && !$("#hhGate").classList.contains("hidden"), "Logout must restore the household gate");
assert(!$("#hhNightProfiles").querySelector("input"), "Logout must clear Movie Night member checkboxes");

await signIn();
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/tv/household/profiles") {
    return jsonResponse({error: "Please sign in again."}, 401);
  }
});
vm.runInContext('showPage("household")', sandbox);
await wait(20);
await flush();
assert(!vm.runInContext("wlToken", sandbox), "A 401 household load must sign the dashboard out");
assert(!$("#hhMemberMsg").textContent.includes("Loading"), "A 401 household load must not stay stuck loading");
assert(!$("#hhSharedMsg").textContent.includes("Loading shared titles"),
  "A 401 shared-list load must not stay stuck on Loading shared titles");

fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/tv/household/profiles") {
    return jsonResponse({ok: true, me: {profile: "srv:ada", name: "Ada", shared: true, saved_count: 2},
      profiles: hhMembers, shared_count: 2});
  }
  if (pathName.startsWith("/api/tv/household/list")) {
    return jsonResponse({ok: true, items: [
      {kind: "movie", tmdb: 27205, title: "Inception", year: 2010, saved_by: ["Ada", "Bea"], saved_count: 2, in_my_list: true},
    ]});
  }
});
await signIn();
await vm.runInContext("loadHousehold()", sandbox);
await flush();
await wait(20);
assert($("#hhMemberList").textContent.includes("Bea"), "Household must reload after signing back in");

let releaseNightFirst, releaseNightSecond;
let nightWave = 0;
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/tv/household/profiles") {
    return jsonResponse({ok: true, me: {profile: "srv:ada", name: "Ada", shared: true, saved_count: 2},
      profiles: hhMembers, shared_count: 2});
  }
  if (pathName.startsWith("/api/tv/household/list")) {
    return jsonResponse({ok: true, items: []});
  }
  if (pathName.startsWith("/api/tv/household/movie-night")) {
    nightWave++;
    const wave = nightWave;
    if (wave === 1) {
      await new Promise(r => { releaseNightFirst = r; });
      return jsonResponse({ok: true, matches: [], items: [
        {kind: "movie", title: "Stale Night", year: 1990, match_count: 1, saved_by: ["Ada"], playable: false},
      ]});
    }
    await new Promise(r => { releaseNightSecond = r; });
    return jsonResponse({ok: true, matches: [
      {kind: "movie", title: "Inception", year: 2010, match_count: 2, saved_by: ["Ada", "Bea"], playable: true},
    ], items: [
      {kind: "movie", title: "Inception", year: 2010, match_count: 2, saved_by: ["Ada", "Bea"], playable: true},
    ]});
  }
});
$("#hhNightRunBtn").click();
await wait(10);
assert(typeof releaseNightFirst === "function", "The first Movie Night run must still be in flight");
$("#hhNightRunBtn").click();
await wait(10);
assert(typeof releaseNightSecond === "function", "The newer Movie Night run must start immediately");
releaseNightSecond();
await wait(20);
await flush();
assert($("#hhNightList").textContent.includes("Inception"), "The newer Movie Night run must render");
releaseNightFirst();
await wait(20);
await flush();
assert($("#hhNightList").textContent.includes("Inception"),
  "An older Movie Night run must not overwrite the newer picks");
assert(!$("#hhNightList").textContent.includes("Stale Night"),
  "Out-of-order Movie Night results must be ignored");

let stalePeerProfiles = hhMembers.slice();
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/tv/watchlist/session") {
    return jsonResponse({ok: true, profile});
  }
  if (pathName === "/api/tv/household/profiles") {
    return jsonResponse({ok: true, me: {profile: "srv:ada", name: "Ada", shared: true, saved_count: 2},
      profiles: stalePeerProfiles, shared_count: stalePeerProfiles.length});
  }
  if (pathName.startsWith("/api/tv/household/list")) {
    return jsonResponse({ok: true, items: []});
  }
  if (pathName.startsWith("/api/tv/household/movie-night")) {
    return jsonResponse({error: "That profile is not shared with the household"}, 403);
  }
});
await vm.runInContext("loadHousehold()", sandbox);
await flush();
await wait(20);
assert($("#hhNightProfiles").querySelector("input[value='srv:bea']"),
  "Movie Night must still show the previously shared peer before the stale run");
$("#hhNightProfiles").querySelector("input[value='srv:bea']").checked = true;
stalePeerProfiles = [{profile: "srv:ada", name: "Ada", shared: true, is_me: true, saved_count: 2}];
$("#hhNightRunBtn").click();
await wait(30);
await flush();
assert(vm.runInContext("wlToken", sandbox) === "tok-ada",
  "A Movie Night 403 for an unshared peer must not clear a still-valid session");
assert($("#hhNightMsg").textContent.includes("not shared"),
  "A stale-peer Movie Night 403 must show in the Movie Night message");
assert(!$("#hhNightProfiles").querySelector("input[value='srv:bea']"),
  "Refreshing Household members after a stale-peer 403 must drop the unshared checkbox");
assert($("#hhGate").classList.contains("hidden"),
  "A stale-peer Movie Night 403 must leave the signed-in Household page open");
assert(fetchLog.some(x => x.path === "/api/tv/watchlist/session"),
  "A Movie Night 403 must confirm the Jellyfin session before keeping the dashboard signed in");

assert(js.includes('api("/api/plex/pin/" + pin.id, {method:"POST"})'),
  "Plex PIN completion must be a POST so a foreign page cannot finish sign-in with GET");

fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/containers") return jsonResponse({present: false, enabled: false, items: []});
  if (pathName === "/api/updates/status") return jsonResponse({installed: "1.0.0", latest: null, log: []});
});
await vm.runInContext("showPage('updates')", sandbox);
await flush();
await wait(20);
assert(!$("#cuOff").classList.contains("hidden"), "Absent updater must explain how to enable container updates");
assert($("#cuOn").classList.contains("hidden"), "Container list stays hidden while the updater is absent");

fetchImpl = defaultFetch(async (pathName, method) => {
  if (pathName === "/api/containers") {
    return jsonResponse({
      present: true, checking: false, checked: Date.now() / 1000,
      items: [{name: "<img src=x onerror=alert(1)>", image: "linuxserver/sonarr:latest",
        state: "available", message: "The registry tag points to a different image"}],
    });
  }
  if (pathName === "/api/updates/status") return jsonResponse({installed: "1.0.0", latest: null, log: []});
});
await vm.runInContext("loadContainers()", sandbox);
await flush();
await wait(20);
assert($("#cuOn").classList.contains("hidden") === false, "Present updater must show the container list");
assert($("#cuList").textContent.includes("<img src=x onerror=alert(1)>"), "Discovered container must be listed as text");
assert(!$("#cuList").querySelector("img"), "A container name must not become HTML");
assert($("#cuList").textContent.includes("linuxserver/sonarr:latest"), "Container image must be listed");
assert($("#cuList").textContent.includes("The registry tag points to a different image"),
  "Available updates must show the check result");
assert(!$("#cuList").textContent.includes("docker compose"), "The dashboard must not show an update command");
assert(!$("#cuList").querySelector(".cu-cmd") && !$("#cuList").querySelector("button"),
  "The dashboard must not offer a copy-command control");
assert(!fetchLog.some(x => x.method === "POST" && String(x.path).includes("/api/containers")),
  "The dashboard must not POST a container update");

intervals.forEach(id => clearInterval(id));
timeouts.forEach(id => clearTimeout(id));
// Without JELLYFIN_URL the Jellyfin tabs are hidden and their links land on Overview.
fetchImpl = async () => jsonResponse({jellyfin_configured: false});
sandbox.location.hash = "#watchlist";
await vm.runInContext("hideJellyfinTabs()", sandbox);
assert(document.documentElement.classList.contains("no-jellyfin"), "Jellyfin tabs must be hidden");
vm.runInContext('showPage("household")', sandbox);
assert($("#page-household").classList.contains("hidden") && !$("#page-overview").classList.contains("hidden"),
  "A hidden tab must fall back to Overview");
assert(css.includes(".no-jellyfin .jf-only"), "Hide rule missing");
assert(!$("#discSharedCard").classList.contains("jf-only"), "Shared filmography must not be Jellyfin-only");
assert(!$("#discSharedForm") || typeof $("#discSharedForm").onsubmit === "function",
  "Shared filmography form must work without a Jellyfin session");
vm.runInContext("wlClearAuth()", sandbox);
fetchImpl = async (url, opts = {}) => {
  const pathName = String(url);
  fetchLog.push({path: pathName, method: (opts.method || "GET").toUpperCase()});
  if (pathName.startsWith("/api/tv/person/shared")) return jsonResponse({
    ok: true, people: [{name: "Tom Hanks"}, {name: "Meg Ryan"}],
    shared: [{title: "Shared Hit", kind: "movie", year: 2026}],
  });
  if (pathName === "/api/requests/pending") return jsonResponse({ok: true, items: [
    {id: 9, title: "Held Movie", name: "Ada", kind: "movie"},
  ]});
  return jsonResponse({jellyfin_configured: false});
};
$("#discPersonA").value = "Tom Hanks";
$("#discPersonB").value = "Meg Ryan";
fetchLog.length = 0;
$("#discSharedForm").dispatch("submit");
await wait(20);
await flush();
assert(fetchLog.some(x => String(x.path || "").startsWith("/api/tv/person/shared")),
  "Shared filmography must compare without a Jellyfin session");
assert($("#discSharedList").textContent.includes("Shared Hit"),
  "Shared filmography must render without a Jellyfin session");
assert($("#pendingCard") && !$("#pendingCard").classList.contains("jf-only"),
  "Pending approvals must be able to stay visible without Jellyfin");
await vm.runInContext("loadPendingRequests()", sandbox);
assert(!$("#pendingCard").classList.contains("hidden") && $("#pendingBox").textContent.includes("Held Movie"),
  "Pending approval controls must stay visible when items remain");
fetchImpl = async (url) => {
  if (String(url) === "/api/requests/pending") return jsonResponse({ok: true, items: []});
  return jsonResponse({jellyfin_configured: false});
};
await vm.runInContext("loadPendingRequests()", sandbox);
assert($("#pendingCard").classList.contains("hidden"),
  "Empty pending approvals may hide when Jellyfin is not configured");

// A failed settings load must never let Save overwrite stored settings.
vm.runInContext("settingsLoaded = false", sandbox);
fetchImpl = async (url, opts = {}) => {
  fetchLog.push({path: String(url), method: (opts.method || "GET").toUpperCase()});
  return {ok: false, status: 503, text: async () => ""};
};
fetchLog.length = 0;
await vm.runInContext("loadSettings()", sandbox);
await vm.runInContext("form.onsubmit({preventDefault() {}})", sandbox);
assert(!vm.runInContext("settingsLoaded", sandbox), "An empty 503 must not count as loaded");
assert(!fetchLog.some(x => x.method === "POST"), "Save must not post before settings load");

vm.runInContext("settingsLoaded = true", sandbox);
fetchImpl = async () => ({ok: false, status: 400, text: async () => '{"error":"Enter the API key again"}'});
await vm.runInContext("form.onsubmit({preventDefault() {}})", sandbox);
assert($("#saveMsg").textContent === "Enter the API key again", "A rejected save must show its error");

const heroBefore = $("#heroTitle").textContent;
const recentBefore = $("#recentBox").textContent;
fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/dash") return jsonResponse({
    cpu: {load: [1.1, 1.0, 0.9]},
    memory: {used: 1024, total: 2048},
    disks: [{path: "/data", free: 100, total: 200}],
    services: [{name: "<img src=x onerror=alert(1)>", up: true, latency_ms: 9}],
  });
});
await vm.runInContext("refresh()", sandbox);
await flush();
assert($("#statusServices").textContent.includes("<img src=x onerror=alert(1)>"),
  "User-provided service names must be shown as text");
assert(!$("#statusServices").querySelector("img"),
  "A service name must not become HTML");
assert($("#statusServices").textContent.includes("Up"),
  "Escaped names must still show the Up label");
assert(js.includes("esc(s.name)"), "Status card names must go through esc()");

fetchImpl = defaultFetch(async (pathName) => {
  if (pathName === "/api/status") return jsonResponse({
    interval_min: 15, recent: [{title: "Keep Me", result: "added"}], updates: {},
  });
  if (pathName === "/api/dash") return {ok: false, status: 500, text: async () => "nope"};
});
await vm.runInContext("refresh()", sandbox);
await flush();
assert($("#heroTitle").textContent, "A failed status call must leave the Overview headline");
assert($("#recentBox").textContent.includes("Keep Me"),
  "A failed status call must not break the rest of Overview");
assert($("#statusMsg").textContent, "A failed status call must say that status is unavailable");
assert(heroBefore !== undefined && recentBefore !== undefined, "Overview nodes must still exist");

console.log("dashboard tests OK");

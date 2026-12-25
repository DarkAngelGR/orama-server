const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

let token = "";
let profile = null;
let lastPlayable = [];

function headers(extra) {
  const out = {"Content-Type": "application/json"};
  if (token) out["X-Emby-Token"] = token;
  return Object.assign(out, extra || {});
}

async function api(path, opts) {
  const r = await fetch(path, Object.assign({credentials: "same-origin", headers: headers()}, opts || {}));
  const text = await r.text();
  let body = {};
  try { body = text ? JSON.parse(text) : {}; }
  catch (e) { body = {error: text || ("error " + r.status)}; }
  if (!r.ok) {
    const err = new Error(body.error || ("HTTP " + r.status));
    err.status = r.status;
    throw err;
  }
  return body;
}

function showView(name) {
  ["search", "list", "night", "tv"].forEach(id => {
    $("#view-" + id).classList.toggle("hidden", id !== name);
  });
  document.querySelectorAll("#tabs button").forEach(btn => {
    btn.classList.toggle("on", btn.dataset.view === name);
  });
  if (name === "list") loadList();
  if (name === "night") loadNight();
  if (name === "tv") {
    loadSessions();
    loadPrefs();
  }
}

function setSignedIn(on) {
  $("#gate").classList.toggle("hidden", on);
  $("#app").classList.toggle("hidden", !on);
  $("#tabs").classList.toggle("hidden", !on);
  $("#who").textContent = on && profile ? profile.name : "Sign in with Jellyfin";
}

function card(title, meta, actions) {
  return '<article class="card"><h2>' + esc(title) + '</h2><p class="meta">' + esc(meta) +
    '</p><div class="actions">' + actions + "</div></article>";
}

function extOf(item) {
  return item.kind === "show" ? item.tvdb : item.tmdb;
}

async function restoreSession() {
  try {
    await api("/api/status");
    const session = await api("/api/tv/watchlist/session");
    if (session && session.ok && session.profile) {
      profile = session.profile;
      setSignedIn(true);
      showView("search");
    }
  } catch (e) {
    setSignedIn(false);
  }
}

$("#login").addEventListener("submit", async e => {
  e.preventDefault();
  $("#loginMsg").textContent = "Signing in…";
  try {
    const res = await api("/api/tv/watchlist/login", {
      method: "POST",
      body: JSON.stringify({username: $("#user").value, password: $("#pass").value}),
    });
    token = res.token || "";
    profile = res.profile || null;
    $("#pass").value = "";
    $("#loginMsg").textContent = "";
    setSignedIn(true);
    showView("search");
  } catch (err) {
    $("#loginMsg").textContent = err.message;
    $("#loginMsg").className = "status bad";
  }
});

$("#searchForm").addEventListener("submit", async e => {
  e.preventDefault();
  const kind = $("#kind").value;
  const q = $("#query").value.trim();
  $("#searchMsg").textContent = "Searching…";
  $("#searchList").innerHTML = "";
  try {
    const params = new URLSearchParams({kind});
    if (/^\d+$/.test(q)) params.set("id", q);
    else params.set("q", q);
    const res = await api("/api/tv/lookup?" + params.toString());
    const items = res.items || res.results || [];
    $("#searchMsg").textContent = items.length ? items.length + " matches" : "No matches.";
    $("#searchList").innerHTML = items.map(item => {
      const id = kind === "show" ? (item.tvdb || item.id) : (item.tmdb || item.id);
      const title = item.title || item.name || "Untitled";
      const year = item.year ? " · " + item.year : "";
      const status = {have: "In library", requested: "Requested"}[item.status] || "";
      return card(title, (kind === "show" ? "Show" : "Movie") + year + (status ? " · " + status : ""),
        '<button type="button" data-save="' + esc(kind) + ":" + esc(id) + '" data-title="' + esc(title) +
        '" data-year="' + esc(item.year || "") + '">Save</button>' +
        '<button type="button" class="primary" data-request="' + esc(kind) + ":" + esc(id) +
        '" data-title="' + esc(title) + '">Request</button>');
    }).join("");
  } catch (err) {
    $("#searchMsg").textContent = err.message;
    $("#searchMsg").className = "status bad";
  }
});

$("#searchList").addEventListener("click", async e => {
  const save = e.target.closest("[data-save]");
  const req = e.target.closest("[data-request]");
  const raw = save || req;
  if (!raw) return;
  const [kind, id] = (save ? save.dataset.save : req.dataset.request).split(":");
  const body = {kind, title: raw.dataset.title};
  if (kind === "show") body.tvdb = Number(id);
  else body.tmdb = Number(id);
  if (raw.dataset.year) body.year = Number(raw.dataset.year);
  try {
    if (save) await api("/api/tv/watchlist", {method: "POST", body: JSON.stringify(body)});
    else {
      const asked = await api("/api/tv/watchlist/request", {method: "POST", body: JSON.stringify(body)});
      $("#searchMsg").textContent = asked.status === "pending" ? "Waiting for approval." : "Requested.";
      $("#searchMsg").className = "status ok";
      return;
    }
    $("#searchMsg").textContent = "Saved.";
    $("#searchMsg").className = "status ok";
  } catch (err) {
    $("#searchMsg").textContent = err.message;
    $("#searchMsg").className = "status bad";
  }
});

let openList = 0;

async function loadList() {
  $("#listMsg").textContent = "Loading…";
  try {
    const [res, lists, ready, avail] = await Promise.all([
      api(openList ? "/api/tv/watchlist/lists/items?id=" + openList : "/api/tv/watchlist"),
      api("/api/tv/watchlist/lists"),
      api("/api/tv/watchlist/ready").catch(() => ({items: []})),
      api("/api/tv/watchlist/availability").catch(() => ({items: []})),
    ]);
    const availBy = {};
    (avail.items || []).forEach(item => {
      availBy[item.kind + ":" + (item.kind === "show" ? item.tvdb : item.tmdb)] = item;
    });
    const items = res.items || [];
    const readyItems = (ready.items || []).filter(item => item.status === "ready");
    $("#listPick").innerHTML = '<button type="button" data-pick-list="0"' + (openList ? "" : ' class="primary"') + '>All saved</button>' +
      (lists.lists || []).map(item => '<button type="button" data-pick-list="' + item.id + '"' +
        (openList === item.id ? ' class="primary"' : "") + ">" + esc(item.name) + "</button>").join("");
    $("#readyBox").innerHTML = readyItems.length
      ? readyItems.slice(0, 5).map(item => card(item.title || "Ready", item.detail || item.status || "Ready to watch", "")).join("")
      : "";
    $("#listMsg").textContent = items.length ? items.length + (openList ? " on this list" : " saved") : "Nothing saved yet.";
    $("#savedList").innerHTML = items.map(item => {
      const id = extOf(item);
      let actions = '<button type="button" data-request="' + esc(item.kind) + ":" + esc(id) + '" data-title="' +
        esc(item.title || "") + '">Request</button>';
      if (openList) {
        actions += '<button type="button" data-unlist="' + esc(item.kind) + ":" + esc(id) + '">Remove from list</button>';
      } else {
        actions += '<button type="button" data-remove="' + esc(item.kind) + ":" + esc(id) + '">Remove</button>';
        (lists.lists || []).forEach(list => {
          actions += '<button type="button" data-addlist="' + list.id + '" data-kind="' + esc(item.kind) +
            '" data-ext="' + esc(id) + '" data-title="' + esc(item.title || "") + '">Add to ' + esc(list.name) + "</button>";
        });
      }
      const info = availBy[item.kind + ":" + id];
      const availText = info ? ({
        in_library: "In library", requested: "Requested", waiting: "Waiting for release",
        available: "Available to request", unknown: "",
      }[info.status] || "") : "";
      return card(item.title || "Untitled", (item.kind === "show" ? "Show" : "Movie") +
        (item.year ? " · " + item.year : "") + (availText ? " · " + availText : ""), actions);
    }).join("");
  } catch (err) {
    $("#listMsg").textContent = err.message;
    $("#listMsg").className = "status bad";
  }
}

$("#newListForm").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    await api("/api/tv/watchlist/lists", {method: "POST", body: JSON.stringify({name: $("#newListName").value})});
    $("#newListName").value = "";
    await loadList();
  } catch (err) {
    $("#listMsg").textContent = err.message;
    $("#listMsg").className = "status bad";
  }
});

$("#listPick").addEventListener("click", e => {
  const btn = e.target.closest("[data-pick-list]");
  if (!btn) return;
  openList = Number(btn.dataset.pickList) || 0;
  loadList();
});

$("#savedList").addEventListener("click", async e => {
  const req = e.target.closest("[data-request]");
  const rem = e.target.closest("[data-remove]");
  const add = e.target.closest("[data-addlist]");
  const unlist = e.target.closest("[data-unlist]");
  try {
    if (add) {
      const body = {id: Number(add.dataset.addlist), kind: add.dataset.kind, title: add.dataset.title};
      if (add.dataset.kind === "show") body.tvdb = Number(add.dataset.ext);
      else body.tmdb = Number(add.dataset.ext);
      await api("/api/tv/watchlist/lists/add", {method: "POST", body: JSON.stringify(body)});
      $("#listMsg").textContent = "Added to the list.";
    }
    if (unlist) {
      const [kind, id] = unlist.dataset.unlist.split(":");
      const body = {id: openList, kind};
      if (kind === "show") body.tvdb = Number(id);
      else body.tmdb = Number(id);
      await api("/api/tv/watchlist/lists/remove", {method: "POST", body: JSON.stringify(body)});
      await loadList();
    }
    if (req) {
      const [kind, id] = req.dataset.request.split(":");
      const body = {kind, title: req.dataset.title};
      if (kind === "show") body.tvdb = Number(id);
      else body.tmdb = Number(id);
      const asked = await api("/api/tv/watchlist/request", {method: "POST", body: JSON.stringify(body)});
      $("#listMsg").textContent = asked.status === "pending" ? "Waiting for approval." : "Requested.";
    }
    if (rem) {
      const [kind, id] = rem.dataset.remove.split(":");
      const body = {kind};
      if (kind === "show") body.tvdb = Number(id);
      else body.tmdb = Number(id);
      await api("/api/tv/watchlist/remove", {method: "POST", body: JSON.stringify(body)});
      await loadList();
    }
  } catch (err) {
    $("#listMsg").textContent = err.message;
    $("#listMsg").className = "status bad";
  }
});

async function loadNight() {
  $("#nightMsg").textContent = "Loading household…";
  try {
    const profiles = await api("/api/tv/household/profiles");
    const shared = !!(profiles.me && profiles.me.shared);
    $("#shareBtn").textContent = shared ? "Stop sharing" : "Share my list";
    $("#shareBtn").dataset.shared = shared ? "1" : "0";
  } catch (err) {
    $("#nightMsg").textContent = err.message;
  }
}

$("#shareBtn").addEventListener("click", async () => {
  const next = $("#shareBtn").dataset.shared !== "1";
  try {
    await api("/api/tv/household/sharing", {method: "POST", body: JSON.stringify({shared: next})});
    await loadNight();
    $("#nightMsg").textContent = next ? "Your list is shared." : "Your list is private.";
  } catch (err) {
    $("#nightMsg").textContent = err.message;
    $("#nightMsg").className = "status bad";
  }
});

$("#nightBtn").addEventListener("click", async () => {
  $("#nightMsg").textContent = "Finding picks…";
  try {
    const [night, votes] = await Promise.all([
      api("/api/tv/household/movie-night"),
      api("/api/tv/companion/votes"),
    ]);
    const voteMap = {};
    (votes.items || []).forEach(v => { voteMap[v.kind + ":" + v.ext_id] = v; });
    const items = night.items || [];
    lastPlayable = items.filter(item => item.playable && item.jellyfin_id);
    $("#nightMsg").textContent = items.length + " picks";
    $("#nightList").innerHTML = items.map(item => {
      const id = extOf(item);
      const tally = voteMap[item.kind + ":" + id] || {votes: 0, voted: false};
      const meta = [
        item.kind === "show" ? "Show" : "Movie",
        item.match_count ? item.match_count + " want" : "",
        item.playable ? "Playable" : "",
        tally.votes ? tally.votes + " vote" + (tally.votes === 1 ? "" : "s") : "No votes yet",
      ].filter(Boolean).join(" · ");
      let actions = '<button type="button" data-vote="' + esc(item.kind) + ":" + esc(id) +
        '" data-title="' + esc(item.title || "") + '" data-voted="' + (tally.voted ? "1" : "0") + '">' +
        (tally.voted ? "Remove vote" : "Vote") + "</button>";
      if (item.playable && item.jellyfin_id) {
        actions += '<button type="button" class="primary" data-send="' + esc(item.jellyfin_id) +
          '" data-title="' + esc(item.title || "") + '">Send to TV</button>';
      }
      return card(item.title || "Untitled", meta, actions);
    }).join("");
  } catch (err) {
    $("#nightMsg").textContent = err.message;
    $("#nightMsg").className = "status bad";
  }
});

$("#nightList").addEventListener("click", async e => {
  const vote = e.target.closest("[data-vote]");
  const send = e.target.closest("[data-send]");
  try {
    if (vote) {
      const [kind, id] = vote.dataset.vote.split(":");
      const body = {kind, title: vote.dataset.title, vote: vote.dataset.voted !== "1"};
      if (kind === "show") body.tvdb = Number(id);
      else body.tmdb = Number(id);
      await api("/api/tv/companion/vote", {method: "POST", body: JSON.stringify(body)});
      $("#nightBtn").click();
    }
    if (send) {
      showView("tv");
      $("#tvMsg").textContent = "Choose a session for " + send.dataset.title;
      $("#tvMsg").dataset.item = send.dataset.send;
    }
  } catch (err) {
    $("#nightMsg").textContent = err.message;
    $("#nightMsg").className = "status bad";
  }
});

async function loadSessions() {
  $("#tvMsg").textContent = "Looking for your sessions…";
  try {
    const res = await api("/api/tv/companion/sessions");
    const sessions = res.sessions || [];
    const pending = $("#tvMsg").dataset.item || "";
    if (pending) {
      $("#tvMsg").textContent = "Choose a session for the selected title.";
    } else {
      $("#tvMsg").textContent = sessions.length ? sessions.length + " session" + (sessions.length === 1 ? "" : "s")
        : "No signed-in Jellyfin session is open for this profile.";
    }
    $("#sessionList").innerHTML = sessions.map(session => {
      const meta = [session.client, session.now_playing || "Idle", session.paused ? "Paused" : ""]
        .filter(Boolean).join(" · ");
      let actions = '<button type="button" data-cmd="playpause" data-session="' + esc(session.id) + '">Play / pause</button>' +
        '<button type="button" data-cmd="stop" data-session="' + esc(session.id) + '">Stop</button>';
      if (pending) {
        actions = '<button type="button" class="primary" data-play="' + esc(session.id) +
          '" data-item="' + esc(pending) + '">Play here</button>' + actions;
      } else if (lastPlayable[0]) {
        actions = '<button type="button" class="primary" data-play="' + esc(session.id) +
          '" data-item="' + esc(lastPlayable[0].jellyfin_id) + '">Play last pick</button>' + actions;
      }
      return card(session.device, meta, actions);
    }).join("");
  } catch (err) {
    $("#tvMsg").textContent = err.message;
    $("#tvMsg").className = "status bad";
  }
}

async function loadPrefs() {
  try {
    const prefs = await api("/api/tv/manage/prefs");
    $("#prefAudio").value = prefs.audio_lang || "auto";
    $("#prefSubs").value = prefs.subtitle_lang || "ell";
    $("#prefQuality").value = prefs.quality || "auto";
  } catch (err) {
    $("#prefsMsg").textContent = err.message;
    $("#prefsMsg").className = "status bad";
  }
}

$("#prefsForm").addEventListener("submit", async e => {
  e.preventDefault();
  $("#prefsMsg").textContent = "Saving…";
  try {
    await api("/api/tv/manage/prefs", {
      method: "POST",
      body: JSON.stringify({
        audio_lang: $("#prefAudio").value,
        subtitle_lang: $("#prefSubs").value,
        quality: $("#prefQuality").value,
      }),
    });
    $("#prefsMsg").textContent = "Preferences saved.";
    $("#prefsMsg").className = "status ok";
  } catch (err) {
    $("#prefsMsg").textContent = err.message;
    $("#prefsMsg").className = "status bad";
  }
});

$("#refreshTv").addEventListener("click", loadSessions);
$("#sessionList").addEventListener("click", async e => {
  const play = e.target.closest("[data-play]");
  const cmd = e.target.closest("[data-cmd]");
  try {
    if (play) {
      await api("/api/tv/companion/play", {
        method: "POST",
        body: JSON.stringify({session_id: play.dataset.play, item_id: play.dataset.item}),
      });
      $("#tvMsg").textContent = "Sent to the TV.";
      $("#tvMsg").className = "status ok";
      $("#tvMsg").dataset.item = "";
    }
    if (cmd) {
      await api("/api/tv/companion/command", {
        method: "POST",
        body: JSON.stringify({session_id: cmd.dataset.session, command: cmd.dataset.cmd}),
      });
      await loadSessions();
    }
  } catch (err) {
    $("#tvMsg").textContent = err.message;
    $("#tvMsg").className = "status bad";
  }
});

document.querySelectorAll("#tabs button").forEach(btn => {
  btn.addEventListener("click", () => showView(btn.dataset.view));
});

restoreSession();

"""Phone companion: Jellyfin sessions, send-to-TV, remote keys, Movie Night votes.

Imported by app.py. Playback commands go only to sessions owned by the
verified Jellyfin profile. Voting never adds titles to Radarr or Sonarr.
"""
import re
import time

import household
import watchlist

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
ITEM_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,80}$")
COMMANDS = {
    "pause": "Pause",
    "unpause": "Unpause",
    "playpause": "PlayPause",
    "stop": "Stop",
}
VOTE_CAP = 200


class CompanionError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS companion_votes ("
        "server_id TEXT NOT NULL, profile TEXT NOT NULL, kind TEXT NOT NULL, "
        "ext_id INTEGER NOT NULL, title TEXT, voted_at INTEGER NOT NULL, "
        "PRIMARY KEY (server_id, profile, kind, ext_id))"
    )


def _now():
    return int(time.time())


def _session_id(raw):
    value = str(raw or "").strip()
    if not SESSION_ID_RE.fullmatch(value):
        raise CompanionError(400, "session id needed")
    return value


def _item_id(raw):
    value = str(raw or "").strip()
    if not ITEM_ID_RE.fullmatch(value):
        raise CompanionError(400, "Jellyfin item id needed")
    return value


def _ext_id(kind, body):
    key = "tvdb" if kind == "show" else "tmdb"
    raw = body.get(key)
    if isinstance(raw, bool) or raw in (None, ""):
        raise CompanionError(400, "TMDB (movie) or TVDB (show) id needed")
    try:
        ext_id = int(raw)
    except (TypeError, ValueError):
        ext_id = 0
    if ext_id <= 0 or ext_id > watchlist.ID_MAX:
        raise CompanionError(400, "TMDB (movie) or TVDB (show) id needed")
    return ext_id


def _owned_sessions(token, profile, version):
    raw = watchlist.jellyfin_call("GET", "/Sessions", token=token, version=version)
    if not isinstance(raw, list):
        raise CompanionError(502, "Jellyfin sessions were not a list")
    user_id = str(profile.get("user_id") or "")
    out = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        if str(row.get("UserId") or "") != user_id:
            continue
        sid = str(row.get("Id") or "").strip()
        if not SESSION_ID_RE.fullmatch(sid):
            continue
        now = row.get("NowPlayingItem") if isinstance(row.get("NowPlayingItem"), dict) else {}
        caps = row.get("Capabilities") if isinstance(row.get("Capabilities"), dict) else {}
        out.append({
            "id": sid,
            "device": str(row.get("DeviceName") or row.get("Client") or "Device")[:80],
            "client": str(row.get("Client") or "")[:80],
            "user": str(row.get("UserName") or profile.get("name") or "")[:80],
            "now_playing": str(now.get("Name") or "")[:200],
            "now_playing_id": str(now.get("Id") or "")[:80],
            "paused": bool((row.get("PlayState") or {}).get("IsPaused")) if isinstance(row.get("PlayState"), dict) else False,
            "supports_remote": bool(row.get("SupportsRemoteControl") or caps.get("SupportsMediaControl")),
            "active": bool(row.get("IsActive")),
            "last_activity": str(row.get("LastActivityDate") or "")[:40],
        })
    skip = {"orama-test", "oramatest", "orama server"}
    usable = [row for row in out if row["client"].strip().lower() not in skip]
    live = [row for row in usable if row["supports_remote"] or row["now_playing"] or row["active"]]
    chosen = live or usable or out
    chosen.sort(key=lambda row: (not row["now_playing"], not row["supports_remote"], row["device"].lower()))
    return chosen[:12]


def list_sessions(token, profile, version):
    return {"ok": True, "sessions": _owned_sessions(token, profile, version)}


def _require_session(token, profile, session_id, version):
    wanted = _session_id(session_id)
    for row in _owned_sessions(token, profile, version):
        if row["id"] == wanted:
            return row
    raise CompanionError(404, "That playback session is not on this profile")


def play_on_session(token, profile, body, version):
    session = _require_session(token, profile, body.get("session_id"), version)
    item_id = _item_id(body.get("item_id") or body.get("jellyfin_id"))
    watchlist.jellyfin_call(
        "POST",
        "/Sessions/" + session["id"] + "/Playing",
        token=token,
        version=version,
        params={"playCommand": "PlayNow", "itemIds": item_id},
    )
    return {"ok": True, "session_id": session["id"], "item_id": item_id, "device": session["device"]}


def command_session(token, profile, body, version):
    session = _require_session(token, profile, body.get("session_id"), version)
    command = str(body.get("command") or "").strip().lower()
    jelly = COMMANDS.get(command)
    if not jelly:
        raise CompanionError(400, "command must be pause, unpause, playpause, or stop")
    watchlist.jellyfin_call(
        "POST",
        "/Sessions/" + session["id"] + "/Playing/" + jelly,
        token=token,
        version=version,
    )
    return {"ok": True, "session_id": session["id"], "command": command, "device": session["device"]}


def _vote_rows(state, server_id):
    with state.lock:
        return state.db.execute(
            "SELECT profile, kind, ext_id, title, voted_at FROM companion_votes "
            "WHERE server_id=? ORDER BY voted_at DESC LIMIT ?",
            (server_id, VOTE_CAP),
        ).fetchall()


def list_votes(state, profile):
    server_id = str(profile.get("server_id") or "")
    tallies = {}
    mine = set()
    for row in _vote_rows(state, server_id):
        key = (row[1], int(row[2]))
        item = tallies.get(key)
        if item is None:
            item = {"kind": row[1], "ext_id": int(row[2]), "title": row[3] or "", "votes": 0, "voters": []}
            tallies[key] = item
        item["votes"] += 1
        with state.lock:
            name_row = household._profile_row(state, row[0])
        item["voters"].append((name_row[3] if name_row else "") or "Member")
        if row[0] == profile["id"]:
            mine.add(key)
    items = list(tallies.values())
    for item in items:
        item["voted"] = (item["kind"], item["ext_id"]) in mine
        if item["kind"] == "show":
            item["tvdb"] = item["ext_id"]
        else:
            item["tmdb"] = item["ext_id"]
    items.sort(key=lambda x: (-x["votes"], (x["title"] or "").lower(), x["kind"]))
    return {"ok": True, "items": items}


def set_vote(state, profile, body):
    kind = str(body.get("kind") or "").strip()
    if kind not in ("movie", "show"):
        raise CompanionError(400, "kind must be movie or show")
    ext_id = _ext_id(kind, body)
    vote = body.get("vote")
    if vote is not True and vote is not False:
        raise CompanionError(400, "vote must be true or false")
    title = str(body.get("title") or "").strip()[:200]
    server_id = str(profile.get("server_id") or "")
    with state.lock, state.db:
        if vote:
            state.db.execute(
                "INSERT INTO companion_votes (server_id, profile, kind, ext_id, title, voted_at) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(server_id, profile, kind, ext_id) DO UPDATE SET "
                "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE companion_votes.title END, "
                "voted_at=excluded.voted_at",
                (server_id, profile["id"], kind, ext_id, title, _now()),
            )
        else:
            state.db.execute(
                "DELETE FROM companion_votes WHERE server_id=? AND profile=? AND kind=? AND ext_id=?",
                (server_id, profile["id"], kind, ext_id),
            )
    return list_votes(state, profile)

"""Household: opt-in shared watchlists and Movie Night picks.

Imported by app.py. Sharing a list never adds titles to Radarr or Sonarr.
Jellyfin library lookups are read-only and fail per title, not per request.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

import ready
import watchlist

NIGHT_PROFILE_MAX = 12
NIGHT_ITEM_CAP = 120
NIGHT_LOOKUP_WORKERS = 4
NIGHT_LOOKUP_BUDGET_S = 20
PROFILE_ID_MAX = 161
NAME_MAX = 128
KINDS = ("all", "movie", "show")
_DEFAULT_FIND_LIBRARY_TITLE = watchlist.find_library_title


class HouseholdError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS household_profiles ("
        "profile TEXT PRIMARY KEY, server_id TEXT NOT NULL, user_id TEXT NOT NULL, "
        "name TEXT NOT NULL, shared INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL)"
    )


def _now():
    return int(time.time())


def _app():
    import app
    return app


def touch_profile(state, profile):
    """Remember a verified unrestricted profile without changing its shared bit."""
    if not isinstance(profile, dict):
        return
    profile_id = str(profile.get("id") or "").strip()
    server_id = str(profile.get("server_id") or "").strip()
    user_id = str(profile.get("user_id") or "").strip()
    if not profile_id or not server_id or not user_id:
        return
    name = str(profile.get("name") or "").strip()[:NAME_MAX]
    now = _now()
    with state.lock, state.db:
        state.db.execute(
            "INSERT INTO household_profiles (profile, server_id, user_id, name, shared, updated_at) "
            "VALUES (?,?,?,?,0,?) "
            "ON CONFLICT(profile) DO UPDATE SET "
            "server_id=excluded.server_id, user_id=excluded.user_id, "
            "name=CASE WHEN excluded.name!='' THEN excluded.name ELSE household_profiles.name END, "
            "updated_at=excluded.updated_at",
            (profile_id, server_id, user_id, name, now),
        )


def _saved_count(state, profile_id):
    row = state.db.execute(
        "SELECT COUNT(*) FROM native_watchlist WHERE profile=?",
        (profile_id,),
    ).fetchone()
    return int(row[0] if row else 0)


def _profile_row(state, profile_id):
    return state.db.execute(
        "SELECT profile, server_id, user_id, name, shared, updated_at "
        "FROM household_profiles WHERE profile=?",
        (profile_id,),
    ).fetchone()


def _me_payload(state, profile):
    row = _profile_row(state, profile["id"])
    shared = bool(row[4]) if row else False
    name = (row[3] if row and row[3] else profile.get("name") or "")
    return {
        "profile": profile["id"],
        "name": name,
        "shared": shared,
        "saved_count": _saved_count(state, profile["id"]),
    }


def _visible_profiles(state, profile):
    rows = state.db.execute(
        "SELECT profile, name, shared FROM household_profiles "
        "WHERE server_id=? AND (profile=? OR shared=1)",
        (profile["server_id"], profile["id"]),
    ).fetchall()
    items = []
    for row in rows:
        items.append({
            "profile": row[0],
            "name": row[1] or "",
            "shared": bool(row[2]),
            "is_me": row[0] == profile["id"],
            "saved_count": _saved_count(state, row[0]),
        })
    items.sort(key=lambda x: (0 if x["is_me"] else 1, (x["name"] or "").lower(), x["profile"]))
    return items


def _shared_count(state, server_id):
    row = state.db.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT DISTINCT nw.kind, nw.ext_id FROM native_watchlist nw "
        "JOIN household_profiles hp ON hp.profile = nw.profile "
        "WHERE hp.server_id=? AND hp.shared=1)",
        (server_id,),
    ).fetchone()
    return int(row[0] if row else 0)


def list_profiles(state, profile):
    with state.lock:
        me = _me_payload(state, profile)
        profiles = _visible_profiles(state, profile)
        shared_count = _shared_count(state, profile["server_id"])
    return {"ok": True, "me": me, "profiles": profiles, "shared_count": shared_count}


def set_sharing(state, profile, body):
    if not isinstance(body, dict):
        raise HouseholdError(400, "expected a JSON object")
    if "shared" not in body:
        raise HouseholdError(400, "shared must be true or false")
    val = body["shared"]
    if not isinstance(val, bool):
        raise HouseholdError(400, "shared must be true or false")
    now = _now()
    with state.lock, state.db:
        state.db.execute(
            "UPDATE household_profiles SET shared=?, updated_at=? WHERE profile=?",
            (1 if val else 0, now, profile["id"]),
        )
    return {
        "ok": True,
        "shared": bool(val),
        "profile": profile["id"],
        "name": profile.get("name") or "",
    }


def parse_kind(raw, default="all"):
    kind = default if raw in (None, "") else str(raw)
    if kind not in KINDS:
        raise HouseholdError(400, "kind must be all, movie, or show")
    return kind


def parse_playable(raw):
    text = "" if raw is None else str(raw)
    if text not in ("", "0", "1"):
        raise HouseholdError(400, "playable must be 0 or 1")
    return text == "1"


def _item_ids(kind, ext_id):
    if kind == "movie":
        return {"tmdb": ext_id, "tvdb": None}
    return {"tmdb": None, "tvdb": ext_id}


def _group_rows(rows, my_keys):
    grouped = {}
    for kind, ext_id, title, year, added_at, name, owner in rows:
        key = (kind, int(ext_id))
        slot = grouped.get(key)
        stamp = int(added_at or 0)
        clean_title = str(title or "")
        if slot is None:
            grouped[key] = {
                "kind": kind,
                "ext_id": int(ext_id),
                "title": clean_title,
                "year": year,
                "added_at": stamp,
                "names": [],
                "owners": set(),
            }
            slot = grouped[key]
        elif stamp > slot["added_at"]:
            slot["added_at"] = stamp
            if clean_title:
                slot["title"] = clean_title
            if year is not None:
                slot["year"] = year
        elif not slot["title"] and clean_title:
            slot["title"] = clean_title
        if slot["year"] is None and year is not None:
            slot["year"] = year
        if owner not in slot["owners"]:
            slot["owners"].add(owner)
            slot["names"].append(str(name or ""))
    items = []
    for slot in grouped.values():
        names = sorted(slot["names"], key=lambda n: n.lower())
        item = {
            "kind": slot["kind"],
            "title": slot["title"],
            "year": slot["year"],
            "added_at": slot["added_at"],
            "saved_by": names,
            "saved_count": len(slot["owners"]),
            "in_my_list": (slot["kind"], slot["ext_id"]) in my_keys,
        }
        item.update(_item_ids(slot["kind"], slot["ext_id"]))
        items.append(item)
    items.sort(key=lambda x: (-x["saved_count"], -x["added_at"], (x["title"] or "").lower(), x["kind"]))
    return items


def _my_keys(state, profile_id):
    rows = state.db.execute(
        "SELECT kind, ext_id FROM native_watchlist WHERE profile=?",
        (profile_id,),
    ).fetchall()
    return {(row[0], int(row[1])) for row in rows}


def shared_list(state, profile, kind="all"):
    kind = parse_kind(kind)
    with state.lock:
        me = _me_payload(state, profile)
        shared_profiles = [
            {"profile": p["profile"], "name": p["name"], "saved_count": p["saved_count"], "is_me": p["is_me"]}
            for p in _visible_profiles(state, profile) if p["shared"]
        ]
        sql = (
            "SELECT nw.kind, nw.ext_id, nw.title, nw.year, nw.added_at, hp.name, hp.profile "
            "FROM native_watchlist nw "
            "JOIN household_profiles hp ON hp.profile = nw.profile "
            "WHERE hp.server_id=? AND hp.shared=1"
        )
        args = [profile["server_id"]]
        if kind != "all":
            sql += " AND nw.kind=?"
            args.append(kind)
        rows = state.db.execute(sql, args).fetchall()
        my_keys = _my_keys(state, profile["id"])
    return {
        "ok": True,
        "me": me,
        "shared_profiles": shared_profiles,
        "items": _group_rows(rows, my_keys),
    }


def _default_night_ids(state, profile):
    rows = state.db.execute(
        "SELECT profile FROM household_profiles WHERE server_id=? AND shared=1",
        (profile["server_id"],),
    ).fetchall()
    ids = [profile["id"]]
    for row in rows:
        if row[0] not in ids:
            ids.append(row[0])
    return ids


def parse_night_profiles(state, profile, raw):
    if raw in (None, ""):
        with state.lock:
            return _default_night_ids(state, profile)
    parts = [p.strip() for p in str(raw).split(",")]
    ids = []
    seen = set()
    for part in parts:
        if not part:
            continue
        if len(part) > PROFILE_ID_MAX or ":" not in part:
            raise HouseholdError(400, "bad profile id")
        if part in seen:
            continue
        seen.add(part)
        ids.append(part)
    if not ids:
        raise HouseholdError(400, "profiles needed")
    if len(ids) > NIGHT_PROFILE_MAX:
        raise HouseholdError(400, "too many profiles")
    with state.lock:
        for pid in ids:
            row = _profile_row(state, pid)
            if not row or row[1] != profile["server_id"]:
                raise HouseholdError(403, "That profile is not available for Movie Night")
            if pid != profile["id"] and not row[4]:
                raise HouseholdError(403, "That profile is not shared with the household")
    return ids


def _selected_payload(state, profile, ids):
    out = []
    for pid in ids:
        row = _profile_row(state, pid)
        name = row[3] if row else ""
        if pid == profile["id"] and profile.get("name"):
            name = profile["name"]
        out.append({"profile": pid, "name": name or "", "is_me": pid == profile["id"]})
    return out


def _night_union(state, profile, ids, kind):
    placeholders = ",".join("?" for _ in ids)
    sql = (
        "SELECT nw.kind, nw.ext_id, nw.title, nw.year, nw.added_at, hp.name, nw.profile "
        "FROM native_watchlist nw "
        "LEFT JOIN household_profiles hp ON hp.profile = nw.profile "
        f"WHERE nw.profile IN ({placeholders})"
    )
    args = list(ids)
    if kind != "all":
        sql += " AND nw.kind=?"
        args.append(kind)
    rows = state.db.execute(sql, args).fetchall()
    my_keys = _my_keys(state, profile["id"])
    items = _group_rows(rows, my_keys)
    for item in items:
        item["match_count"] = item["saved_count"]
        item["matched_profiles"] = list(item.get("saved_by") or [])
    items.sort(key=lambda x: (-x["match_count"], -x["added_at"], (x["title"] or "").lower(), x["kind"]))
    return items[:NIGHT_ITEM_CAP]


def _ready_for(state, kind, ext_id):
    try:
        row = ready.get_watch(state, kind, ext_id, -1, -1)
    except Exception:
        return "", ""
    if not row:
        return "", ""
    return str(row.get("status") or ""), str(row.get("detail") or "")


def _lookup_library(token, user_id, kind, ext_id, version):
    try:
        found = watchlist.find_library_title(token, user_id, kind, ext_id, version)
    except watchlist.WatchlistError:
        return None
    except Exception:
        return None
    return found if isinstance(found, dict) else None


def _item_ext_id(item):
    return item["tvdb"] if item["kind"] == "show" else item["tmdb"]


def _apply_library(state, item, jellyfin_id):
    ready_status, ready_detail = _ready_for(state, item["kind"], _item_ext_id(item))
    out = dict(item)
    jid = str(jellyfin_id or "")[:80]
    out["playable"] = bool(jid)
    out["jellyfin_id"] = jid
    out["ready_status"] = ready_status
    out["ready_detail"] = ready_detail
    out["matched_profiles"] = list(item.get("matched_profiles") or item.get("saved_by") or [])
    return out


def _enrich_item(state, token, profile, item, version):
    found = _lookup_library(token, profile["user_id"], item["kind"], _item_ext_id(item), version)
    jellyfin_id = str(found.get("Id") or "")[:80] if found else ""
    return _apply_library(state, item, jellyfin_id)


def _fallback_item(state, item):
    return _apply_library(state, item, "")


def _find_library_title_overridden():
    return watchlist.find_library_title is not _DEFAULT_FIND_LIBRARY_TITLE


def _scan_kind_index(token, user_id, kind, version, deadline, index, lock):
    include = "Movie" if kind == "movie" else "Series"
    key = "Tmdb" if kind == "movie" else "Tvdb"
    try:
        for row in watchlist._scan_library(token, user_id, include, version):
            if time.time() >= deadline:
                return
            if not isinstance(row, dict):
                continue
            ext = watchlist._provider_id(row, key)
            jid = str(row.get("Id") or "").strip()[:80]
            if ext and jid:
                with lock:
                    if ext not in index:
                        index[ext] = jid
    except Exception:
        return


def _scan_kind_bounded(token, user_id, kind, version, deadline):
    index = {}
    lock = threading.Lock()
    remaining = deadline - time.time()
    if remaining <= 0:
        return index
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(_scan_kind_index, token, user_id, kind, version, deadline, index, lock)
        wait([fut], timeout=remaining)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    with lock:
        return dict(index)


def _enrich_from_scans(state, token, profile, items, version, deadline):
    needed = []
    for kind in ("movie", "show"):
        if any(item.get("kind") == kind for item in items):
            needed.append(kind)
    indexes = {}
    for kind in needed:
        indexes[kind] = _scan_kind_bounded(token, profile["user_id"], kind, version, deadline)
    filled = []
    for item in items:
        kind = item.get("kind")
        ext = str(_item_ext_id(item) or "")
        jellyfin_id = (indexes.get(kind) or {}).get(ext) or ""
        filled.append(_apply_library(state, item, jellyfin_id))
    return filled


def _enrich_from_lookups(state, token, profile, items, version, deadline):
    out = [None] * len(items)

    def work(index_item):
        index, item = index_item
        return index, _enrich_item(state, token, profile, item, version)

    workers = min(NIGHT_LOOKUP_WORKERS, len(items))
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(work, (i, item)) for i, item in enumerate(items)]
        remaining = deadline - time.time()
        done, _pending = wait(futures, timeout=max(0.0, remaining))
        for fut in done:
            try:
                index, enriched = fut.result()
                out[index] = enriched
            except Exception:
                pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    filled = []
    for i, item in enumerate(items):
        filled.append(out[i] if out[i] is not None else _fallback_item(state, item))
    return filled


def _enrich_items(state, token, profile, items, version):
    if not items:
        return []
    deadline = time.time() + NIGHT_LOOKUP_BUDGET_S
    if _find_library_title_overridden():
        return _enrich_from_lookups(state, token, profile, items, version, deadline)
    return _enrich_from_scans(state, token, profile, items, version, deadline)


def movie_night(state, profile, token, query, version=None):
    query = query if isinstance(query, dict) else {}
    kind = parse_kind((query.get("kind") or ["all"])[0] if isinstance(query.get("kind"), list) else query.get("kind"))
    playable_raw = query.get("playable")
    if isinstance(playable_raw, list):
        playable_raw = playable_raw[0] if playable_raw else ""
    playable_only = parse_playable(playable_raw)
    profiles_raw = query.get("profiles")
    if isinstance(profiles_raw, list):
        profiles_raw = profiles_raw[0] if profiles_raw else ""
    ids = parse_night_profiles(state, profile, profiles_raw)
    version = version or _app().VERSION
    with state.lock:
        selected = _selected_payload(state, profile, ids)
        union = _night_union(state, profile, ids, kind)
    items = _enrich_items(state, token, profile, union, version)
    if playable_only:
        items = [item for item in items if item.get("playable") is True]
    matches = [item for item in items if item.get("match_count", 0) >= 2] if len(ids) >= 2 else []
    return {
        "ok": True,
        "selected_profiles": selected,
        "matches": matches,
        "items": items,
    }

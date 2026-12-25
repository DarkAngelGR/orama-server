"""Watch saved titles until they can be requested.

A saved title that is not released yet stays on the watchlist. When Radarr or
Sonarr later reports it as available, Orama can notify once. Auto-request is
off unless the admin turns it on, and dry-run still blocks Arr writes.
"""
import time
from datetime import date, datetime, timezone

CHECK_CAP = 40
PROFILE_CAP = 20
AUTO_CAP = 3
STALE = 6 * 3600
STATUSES = ("in_library", "requested", "waiting", "available", "unknown")


class AvailError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS watchlist_avail ("
        "profile TEXT NOT NULL, kind TEXT NOT NULL, ext_id INTEGER NOT NULL, "
        "title TEXT, year INTEGER, status TEXT NOT NULL, release TEXT, "
        "detail TEXT, notified INTEGER NOT NULL, checked_at INTEGER NOT NULL, "
        "seen_waiting INTEGER NOT NULL DEFAULT 0, auto_done INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (profile, kind, ext_id))"
    )
    cols = {row[1] for row in db.execute("PRAGMA table_info(watchlist_avail)")}
    if "seen_waiting" not in cols:
        db.execute("ALTER TABLE watchlist_avail ADD COLUMN seen_waiting INTEGER NOT NULL DEFAULT 0")
    if "auto_done" not in cols:
        db.execute("ALTER TABLE watchlist_avail ADD COLUMN auto_done INTEGER NOT NULL DEFAULT 0")


def _now():
    return int(time.time())


def _today():
    return datetime.now(timezone.utc).date()


def _parse_day(raw):
    text = str(raw or "").strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _release_label(item):
    for key in ("digital", "physical", "cinema", "first_aired"):
        day = _parse_day(item.get(key))
        if day:
            return day.isoformat()
    return ""


def classify(item, today=None):
    today = today or _today()
    lib = str(item.get("status") or "none")
    if lib == "have":
        return "in_library", "Already in the library"
    if lib == "requested":
        return "requested", "Already requested"
    kind = item.get("kind")
    if kind == "movie":
        if item.get("available") is True:
            return "available", "Available to request"
        arr_status = str(item.get("arr_status") or "").lower()
        if arr_status == "released":
            return "available", "Available to request"
        for key in ("digital", "physical"):
            day = _parse_day(item.get(key))
            if day and day <= today:
                return "available", "Available to request"
        cinema = _parse_day(item.get("cinema"))
        digital = _parse_day(item.get("digital"))
        if digital and digital > today:
            return "waiting", "Digital release " + digital.isoformat()
        if cinema and cinema > today:
            return "waiting", "In cinemas " + cinema.isoformat()
        if arr_status in ("tba", "announced", "incinemas"):
            return "waiting", "Not released yet"
        return "available", "Available to request"
    first = _parse_day(item.get("first_aired"))
    arr_status = str(item.get("arr_status") or "").lower()
    if arr_status in ("upcoming", "announced"):
        return "waiting", "Not aired yet"
    if first and first > today:
        return "waiting", "First aired " + first.isoformat()
    return "available", "Available to request"


def _row(row):
    return {
        "kind": row[1],
        "ext_id": row[2],
        "title": row[3] or "",
        "year": row[4],
        "status": row[5],
        "release": row[6] or "",
        "detail": row[7] or "",
        "notified": bool(row[8]),
        "checked_at": row[9],
        "tmdb": row[2] if row[1] == "movie" else None,
        "tvdb": row[2] if row[1] == "show" else None,
    }


def _read(state, sql, args=()):
    with state.lock:
        return state.db.execute(sql, args).fetchall()


def _read_one(state, sql, args=()):
    with state.lock:
        return state.db.execute(sql, args).fetchone()


def _safe_detail(syncer, err, limit):
    text = str(err)
    secrets = syncer.all_secrets() if hasattr(syncer, "all_secrets") else []
    for secret in secrets or []:
        if secret:
            text = text.replace(str(secret), "[redacted]")
    return text[:limit]


def _dry_run(syncer):
    cfg = getattr(syncer, "cfg", None)
    if cfg is not None:
        return bool(getattr(cfg, "dry_run", False))
    settings = syncer.settings.all() if getattr(syncer, "settings", None) else {}
    return bool(settings.get("dry_run"))


def list_profile(state, profile_id):
    rows = _read(
        state,
        "SELECT profile, kind, ext_id, title, year, status, release, detail, notified, checked_at "
        "FROM watchlist_avail WHERE profile=? ORDER BY "
        "CASE status WHEN 'available' THEN 0 WHEN 'waiting' THEN 1 WHEN 'requested' THEN 2 "
        "WHEN 'in_library' THEN 3 ELSE 4 END, title COLLATE NOCASE",
        (profile_id,),
    )
    return {"ok": True, "items": [_row(row) for row in rows]}


def _saved(state, profile_id=None):
    if profile_id:
        return _read(
            state,
            "SELECT profile, kind, ext_id, title, year FROM native_watchlist WHERE profile=? "
            "ORDER BY added_at DESC",
            (profile_id,),
        )
    return _read(
        state,
        "SELECT profile, kind, ext_id, title, year FROM native_watchlist ORDER BY added_at DESC",
    )


def _lookup(syncer, kind, ext_id, lookup_fn=None):
    if lookup_fn:
        return lookup_fn(kind, ext_id)
    found = syncer.tv_lookup(kind, ext_id=ext_id)
    items = found.get("items") if isinstance(found, dict) else None
    if not items:
        raise LookupError("title not found")
    return items[0]


def _store(state, profile_id, kind, ext_id, title, year, status, release, detail, notified, now,
           seen_waiting=0, auto_done=0):
    with state.lock, state.db:
        state.db.execute(
            "INSERT INTO watchlist_avail (profile, kind, ext_id, title, year, status, release, "
            "detail, notified, checked_at, seen_waiting, auto_done) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(profile, kind, ext_id) DO UPDATE SET "
            "title=excluded.title, year=excluded.year, status=excluded.status, "
            "release=excluded.release, detail=excluded.detail, notified=excluded.notified, "
            "checked_at=excluded.checked_at, seen_waiting=excluded.seen_waiting, "
            "auto_done=excluded.auto_done",
            (profile_id, kind, ext_id, title or "", year, status, release, detail, int(notified), now,
             int(seen_waiting), int(auto_done)),
        )


def _prev(state, profile_id, kind, ext_id):
    return _read_one(
        state,
        "SELECT status, notified, seen_waiting, auto_done FROM watchlist_avail "
        "WHERE profile=? AND kind=? AND ext_id=?",
        (profile_id, kind, ext_id),
    )


def check_rows(syncer, rows, *, lookup_fn=None, now=None, auto_request=False, notify=True, finalize=True):
    now = int(time.time() if now is None else now)
    checked = 0
    became = []
    requested = []
    cfg = getattr(syncer, "cfg", None)
    auto_on = bool(auto_request if auto_request is not None else (cfg and getattr(cfg, "watchlist_auto_request", False)))
    dry = _dry_run(syncer)
    for profile_id, kind, ext_id, title, year in rows:
        prev = _prev(syncer.state, profile_id, kind, ext_id)
        try:
            item = _lookup(syncer, kind, ext_id, lookup_fn=lookup_fn)
            status, detail = classify(item)
            release = _release_label(item)
            title = item.get("title") or title
            year = item.get("year") if item.get("year") is not None else year
        except Exception as e:
            status, detail, release = "unknown", _safe_detail(syncer, e, 180), ""
        notified = int(prev[1]) if prev else 0
        seen_waiting = int(prev[2]) if prev and len(prev) > 2 else 0
        auto_done = int(prev[3]) if prev and len(prev) > 3 else 0
        if status == "waiting" or (prev and prev[0] == "waiting"):
            seen_waiting = 1
        pending = status == "available" and seen_waiting and (not notified or (auto_on and not auto_done))
        if pending:
            became.append({"profile": profile_id, "kind": kind, "ext_id": ext_id, "title": title, "year": year, "detail": detail})
            if finalize and notify and not notified and hasattr(syncer, "notify"):
                syncer.notify(
                    "available",
                    title or "Untitled",
                    year=year,
                    detail=detail,
                    dedupe=f"available:{profile_id}:{kind}:{ext_id}",
                )
                if not dry:
                    notified = 1
            if finalize and auto_on and not auto_done and len(requested) < AUTO_CAP and hasattr(syncer, "tv_request"):
                try:
                    result = syncer.tv_request(kind, ext_id, "", jellyfin=True)
                    requested.append({"kind": kind, "ext_id": ext_id, "result": result})
                    if isinstance(result, dict) and result.get("status") in ("added", "already-there", "dry-run"):
                        status = "requested" if result.get("status") != "dry-run" else status
                        detail = "Dry-run request" if result.get("status") == "dry-run" else "Requested automatically"
                    if not dry:
                        auto_done = 1
                except Exception as e:
                    detail = "Available, auto-request failed: " + _safe_detail(syncer, e, 120)
        _store(syncer.state, profile_id, kind, ext_id, title, year, status, release, detail, notified, now,
               seen_waiting, auto_done)
        checked += 1
    return {"ok": True, "checked": checked, "became_available": became, "auto_requested": requested}


def check_profile(syncer, profile_id, *, force=False, lookup_fn=None, now=None):
    now = int(time.time() if now is None else now)
    saved = _saved(syncer.state, profile_id)
    due = []
    for row in saved:
        prev = _read_one(
            syncer.state,
            "SELECT checked_at FROM watchlist_avail WHERE profile=? AND kind=? AND ext_id=?",
            (row[0], row[1], row[2]),
        )
        if force or not prev or now - int(prev[0] or 0) >= STALE:
            due.append(row)
        if len(due) >= PROFILE_CAP:
            break
    if due:
        check_rows(syncer, due, lookup_fn=lookup_fn, now=now, auto_request=False, notify=False, finalize=False)
    # Drop availability rows for titles no longer saved.
    keep = {(row[1], row[2]) for row in saved}
    existing = _read(
        syncer.state,
        "SELECT kind, ext_id FROM watchlist_avail WHERE profile=?",
        (profile_id,),
    )
    with syncer.state.lock, syncer.state.db:
        for kind, ext_id in existing:
            if (kind, ext_id) not in keep:
                syncer.state.db.execute(
                    "DELETE FROM watchlist_avail WHERE profile=? AND kind=? AND ext_id=?",
                    (profile_id, kind, ext_id),
                )
    return list_profile(syncer.state, profile_id)


def run_checks(syncer, now=None):
    now = int(time.time() if now is None else now)
    saved = _saved(syncer.state)
    due = []
    settings = syncer.settings.all() if getattr(syncer, "settings", None) else {}
    auto = bool(settings.get("watchlist_auto_request", getattr(getattr(syncer, "cfg", None), "watchlist_auto_request", False)))
    for row in saved:
        prev = _read_one(
            syncer.state,
            "SELECT checked_at, status, notified, seen_waiting, auto_done FROM watchlist_avail "
            "WHERE profile=? AND kind=? AND ext_id=?",
            (row[0], row[1], row[2]),
        )
        pending = bool(prev and prev[1] == "available" and prev[3] and (not prev[2] or (auto and not prev[4])))
        if not prev or pending or now - int(prev[0] or 0) >= STALE:
            due.append(row)
        if len(due) >= CHECK_CAP:
            break
    if not due:
        return {"ok": True, "checked": 0, "became_available": [], "auto_requested": []}
    return check_rows(syncer, due, now=now, auto_request=auto)

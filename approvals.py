"""Request approval and per-profile limits for Jellyfin watchlist requests.

Approval and limits stay off until the admin turns them on. Dry-run still
blocks Arr writes when a request is sent or approved.
"""
import time

DAY = 86400
WEEK = 7 * DAY
LIMIT_MAX = 100


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS request_queue ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, profile TEXT NOT NULL, name TEXT, "
        "kind TEXT NOT NULL, ext_id INTEGER NOT NULL, title TEXT, year INTEGER, "
        "status TEXT NOT NULL, created_at INTEGER NOT NULL, decided_at INTEGER, "
        "decided_by TEXT)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS auto_fetch_quota ("
        "trigger TEXT PRIMARY KEY, profile TEXT NOT NULL, req_id INTEGER NOT NULL)"
    )


def clamp_limit(value, default=0):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(0, min(LIMIT_MAX, n))


def _now():
    return int(time.time())


def _row(row):
    return {
        "id": row[0],
        "profile": row[1],
        "name": row[2] or "",
        "kind": row[3],
        "ext_id": row[4],
        "title": row[5] or "",
        "year": row[6],
        "status": row[7],
        "created_at": row[8],
        "decided_at": row[9],
        "decided_by": row[10] or "",
        "tmdb": row[4] if row[3] == "movie" else None,
        "tvdb": row[4] if row[3] == "show" else None,
    }


def _count(state, profile_id, since):
    with state.lock:
        row = state.db.execute(
            "SELECT COUNT(*) FROM request_queue WHERE profile=? AND created_at>=? "
            "AND status IN ('pending','approved','sent','sending','approving')",
            (profile_id, since),
        ).fetchone()
    return int(row[0] if row else 0)


def _settings(syncer):
    if getattr(syncer, "settings", None):
        return syncer.settings.all()
    cfg = getattr(syncer, "cfg", None)
    return {
        "request_approval": bool(getattr(cfg, "request_approval", False)),
        "request_limit_day": getattr(cfg, "request_limit_day", 0),
        "request_limit_week": getattr(cfg, "request_limit_week", 0),
    }


def _count_locked(state, profile_id, since):
    row = state.db.execute(
        "SELECT COUNT(*) FROM request_queue WHERE profile=? AND created_at>=? "
        "AND status IN ('pending','approved','sent','sending','approving')",
        (profile_id, since),
    ).fetchone()
    return int(row[0] if row else 0)


def check_limit(state, profile_id, day_limit, week_limit, now=None):
    now = int(time.time() if now is None else now)
    day_limit = clamp_limit(day_limit)
    week_limit = clamp_limit(week_limit)
    with state.lock:
        if day_limit and _count_locked(state, profile_id, now - DAY) >= day_limit:
            raise RequestError(429, "Daily request limit reached")
        if week_limit and _count_locked(state, profile_id, now - WEEK) >= week_limit:
            raise RequestError(429, "Weekly request limit reached")


def _insert_locked(state, profile, item, status, now):
    cur = state.db.execute(
        "INSERT INTO request_queue (profile, name, kind, ext_id, title, year, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (profile["id"], profile.get("name") or "", item["kind"], item["ext_id"],
         item.get("title") or "", item.get("year"), status, now),
    )
    return cur.lastrowid


def _reserve_locked(syncer, profile, item, status, now, day_limit, week_limit):
    day_limit = clamp_limit(day_limit)
    week_limit = clamp_limit(week_limit)
    if day_limit and _count_locked(syncer.state, profile["id"], now - DAY) >= day_limit:
        raise RequestError(429, "Daily request limit reached")
    if week_limit and _count_locked(syncer.state, profile["id"], now - WEEK) >= week_limit:
        raise RequestError(429, "Weekly request limit reached")
    return _insert_locked(syncer.state, profile, item, status, now)


def _reserve(syncer, profile, item, status, now, day_limit, week_limit):
    with syncer.state.lock, syncer.state.db:
        return _reserve_locked(syncer, profile, item, status, now, day_limit, week_limit)


_ACTIVE = ("pending", "approved", "sent", "sending", "approving")


def reserve_auto(syncer, profile, item, trigger, status="sending"):
    """Take one quota slot for this Jellyfin auto-fetch trigger, or reuse it."""
    settings = _settings(syncer)
    now = _now()
    day_limit = settings.get("request_limit_day", 0)
    week_limit = settings.get("request_limit_week", 0)
    title = item.get("title") or ""
    ext_id = item.get("ext_id")
    with syncer.state.lock, syncer.state.db:
        row = syncer.state.db.execute(
            "SELECT req_id, profile FROM auto_fetch_quota WHERE trigger=?", (trigger,)
        ).fetchone()
        if row:
            existing = syncer.state.db.execute(
                "SELECT status, profile, ext_id, title FROM request_queue WHERE id=?", (row[0],)
            ).fetchone()
            if existing and existing[0] in _ACTIVE:
                same = (row[1] == profile["id"] and existing[1] == profile["id"]
                        and existing[2] == ext_id and (existing[3] or "") == title)
                if same:
                    return row[0]
                raise RequestError(409, "This auto-fetch trigger is already in use")
        req_id = _reserve_locked(syncer, profile, item, status, now, day_limit, week_limit)
        syncer.state.db.execute(
            "INSERT OR REPLACE INTO auto_fetch_quota (trigger, profile, req_id) VALUES (?,?,?)",
            (trigger, profile["id"], req_id),
        )
        return req_id


def finish_auto(syncer, req_id, ok):
    """Finalize or release only the reservation this request acquired."""
    if not req_id:
        return
    with syncer.state.lock, syncer.state.db:
        if ok:
            # A sibling failure may have marked this sending row failed first.
            mapped = syncer.state.db.execute(
                "SELECT 1 FROM auto_fetch_quota WHERE req_id=?", (req_id,)
            ).fetchone()
            allowed = ("sending", "failed") if mapped else ("sending",)
            syncer.state.db.execute(
                "UPDATE request_queue SET status='sent' WHERE id=? AND status IN (?,?)"
                if mapped else
                "UPDATE request_queue SET status='sent' WHERE id=? AND status=?",
                (req_id, *allowed),
            )
            return
        # Keep the trigger mapping so a concurrent identical success can still finish it.
        # A late failure must not forget a reservation an identical request already completed.
        syncer.state.db.execute(
            "UPDATE request_queue SET status=? WHERE id=? AND status='sending'",
            ("failed", req_id),
        )


def auto_fetch_hold(state, trigger, ext_id):
    """Approval-held auto-fetch result for this trigger, or None."""
    with state.lock:
        row = state.db.execute(
            "SELECT r.id, r.status, r.ext_id FROM auto_fetch_quota q "
            "JOIN request_queue r ON r.id=q.req_id WHERE q.trigger=?",
            (trigger,),
        ).fetchone()
    if not row:
        return None
    req_id, status, queued_id = row
    if queued_id != ext_id:
        return {"status": "trigger-conflict"}
    if status in ("pending", "approving"):
        return {"status": "pending", "id": req_id}
    if status == "denied":
        return {"status": "denied", "id": req_id}
    if status == "approved":
        return {"status": "added", "id": req_id}
    return None


def _set_status(state, req_id, status, decided_by="", now=None):
    with state.lock, state.db:
        state.db.execute(
            "UPDATE request_queue SET status=?, decided_at=?, decided_by=? WHERE id=?",
            (status, now, decided_by, req_id),
        )


def list_pending(state):
    with state.lock:
        rows = state.db.execute(
            "SELECT id, profile, name, kind, ext_id, title, year, status, created_at, decided_at, decided_by "
            "FROM request_queue WHERE status='pending' ORDER BY created_at, id"
        ).fetchall()
    return {"ok": True, "items": [_row(row) for row in rows]}


def list_profile(state, profile_id):
    with state.lock:
        rows = state.db.execute(
            "SELECT id, profile, name, kind, ext_id, title, year, status, created_at, decided_at, decided_by "
            "FROM request_queue WHERE profile=? ORDER BY created_at DESC, id DESC LIMIT 40",
            (profile_id,),
        ).fetchall()
    return {"ok": True, "items": [_row(row) for row in rows]}


def submit(syncer, profile, item, user=""):
    settings = _settings(syncer)
    now = _now()
    approval = bool(settings.get("request_approval"))
    admin = bool(profile.get("admin"))
    day_limit = settings.get("request_limit_day", 0)
    week_limit = settings.get("request_limit_week", 0)
    if approval and not admin:
        req_id = _reserve(syncer, profile, item, "pending", now, day_limit, week_limit)
        return {"ok": True, "status": "pending", "id": req_id, "title": item.get("title") or ""}
    req_id = _reserve(syncer, profile, item, "sending", now, day_limit, week_limit)
    try:
        result = syncer.tv_request(item["kind"], item["ext_id"], user, jellyfin=True)
    except Exception:
        _set_status(syncer.state, req_id, "failed")
        raise
    _set_status(syncer.state, req_id, "sent")
    if isinstance(result, dict):
        result = dict(result)
        result["approval"] = "not-needed" if not approval else "admin"
    return result


def decide(syncer, body, decided_by="admin"):
    raw_id = body.get("id")
    if isinstance(raw_id, bool):
        raise RequestError(400, "request id needed")
    try:
        req_id = int(raw_id)
    except (TypeError, ValueError):
        req_id = 0
    action = str(body.get("action") or "").strip().lower()
    if req_id <= 0:
        raise RequestError(400, "request id needed")
    if action not in ("approve", "deny"):
        raise RequestError(400, "action must be approve or deny")
    now = _now()
    claim = "denied" if action == "deny" else "approving"
    with syncer.state.lock, syncer.state.db:
        row = syncer.state.db.execute(
            "SELECT id, profile, name, kind, ext_id, title, year, status, created_at, decided_at, decided_by "
            "FROM request_queue WHERE id=?",
            (req_id,),
        ).fetchone()
        if not row:
            raise RequestError(404, "request not found")
        cur = syncer.state.db.execute(
            "UPDATE request_queue SET status=?, decided_at=?, decided_by=? WHERE id=? AND status='pending'",
            (claim, now, decided_by, req_id),
        )
        if cur.rowcount != 1:
            raise RequestError(409, "that request is already decided")
    if action == "deny":
        return {"ok": True, "status": "denied", "id": req_id}
    user = "".join(ch for ch in (row[2] or "") if ch.isalnum() or ch in " .@-")[:40].strip()
    try:
        result = syncer.tv_request(row[3], row[4], user, jellyfin=True)
    except Exception:
        with syncer.state.lock, syncer.state.db:
            syncer.state.db.execute(
                "UPDATE request_queue SET status='pending', decided_at=NULL, decided_by=NULL "
                "WHERE id=? AND status='approving'",
                (req_id,),
            )
        raise
    with syncer.state.lock, syncer.state.db:
        syncer.state.db.execute(
            "UPDATE request_queue SET status='approved', decided_at=?, decided_by=? "
            "WHERE id=? AND status='approving'",
            (now, decided_by, req_id),
        )
    out = {"ok": True, "status": "approved", "id": req_id}
    if isinstance(result, dict):
        out["result"] = result
    return out

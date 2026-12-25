"""Named personal lists on top of the native watchlist.

Creating a list or adding a title never contacts Sonarr or Radarr.
A title added to a list is also saved on the profile watchlist.
"""
import time

LIST_CAP = 20
ITEM_CAP = 200
NAME_MAX = 40


class ListsError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS custom_lists ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, profile TEXT NOT NULL, "
        "name TEXT NOT NULL, created_at INTEGER NOT NULL, "
        "UNIQUE(profile, name))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS custom_list_items ("
        "list_id INTEGER NOT NULL, kind TEXT NOT NULL, ext_id INTEGER NOT NULL, "
        "title TEXT, year INTEGER, added_at INTEGER NOT NULL, "
        "PRIMARY KEY (list_id, kind, ext_id))"
    )


def _now():
    return int(time.time())


def _name(raw):
    name = " ".join(str(raw or "").split())
    if not name:
        raise ListsError(400, "list name needed")
    if len(name) > NAME_MAX:
        raise ListsError(400, "list name is too long")
    return name


def _list_id(raw):
    try:
        list_id = int(raw)
    except (TypeError, ValueError):
        list_id = 0
    if list_id <= 0:
        raise ListsError(400, "list id needed")
    return list_id


def _read(state, sql, args=()):
    with state.lock:
        return state.db.execute(sql, args).fetchall()


def _read_one(state, sql, args=()):
    with state.lock:
        return state.db.execute(sql, args).fetchone()


def _owned(state, profile_id, list_id):
    row = _read_one(
        state,
        "SELECT id, name, created_at FROM custom_lists WHERE id=? AND profile=?",
        (list_id, profile_id),
    )
    if not row:
        raise ListsError(404, "list not found")
    return row


def _item_row(row):
    kind, ext_id, title, year, added_at = row
    item = {"kind": kind, "title": title or "", "year": year, "added_at": added_at}
    if kind == "movie":
        item["tmdb"] = ext_id
    else:
        item["tvdb"] = ext_id
    return item


def list_lists(state, profile_id):
    rows = _read(
        state,
        "SELECT l.id, l.name, l.created_at, COUNT(i.ext_id) "
        "FROM custom_lists l LEFT JOIN custom_list_items i ON i.list_id=l.id "
        "WHERE l.profile=? GROUP BY l.id ORDER BY l.name COLLATE NOCASE, l.id",
        (profile_id,),
    )
    return {
        "ok": True,
        "lists": [{"id": row[0], "name": row[1], "created_at": row[2], "count": int(row[3] or 0)} for row in rows],
    }


def create_list(state, profile_id, body):
    name = _name(body.get("name"))
    try:
        with state.lock, state.db:
            count = state.db.execute(
                "SELECT COUNT(*) FROM custom_lists WHERE profile=?", (profile_id,)
            ).fetchone()[0]
            if count >= LIST_CAP:
                raise ListsError(400, "list limit reached")
            cur = state.db.execute(
                "INSERT INTO custom_lists (profile, name, created_at) VALUES (?,?,?)",
                (profile_id, name, _now()),
            )
            list_id = cur.lastrowid
    except ListsError:
        raise
    except Exception:
        raise ListsError(409, "a list with that name already exists")
    return {"ok": True, "list": {"id": list_id, "name": name, "count": 0}}


def delete_list(state, profile_id, body):
    list_id = _list_id(body.get("id"))
    _owned(state, profile_id, list_id)
    with state.lock, state.db:
        state.db.execute("DELETE FROM custom_list_items WHERE list_id=?", (list_id,))
        state.db.execute("DELETE FROM custom_lists WHERE id=? AND profile=?", (list_id, profile_id))
    return {"ok": True, "deleted": True}


def list_items(state, profile_id, list_id):
    list_id = _list_id(list_id)
    row = _owned(state, profile_id, list_id)
    items = _read(
        state,
        "SELECT kind, ext_id, title, year, added_at FROM custom_list_items "
        "WHERE list_id=? ORDER BY added_at DESC, kind, ext_id",
        (list_id,),
    )
    return {"ok": True, "list": {"id": row[0], "name": row[1]}, "items": [_item_row(item) for item in items]}


def add_item(state, profile_id, body, parse_item, save_item):
    list_id = _list_id(body.get("id"))
    _owned(state, profile_id, list_id)
    item = parse_item(body)
    save_item(state, profile_id, item)
    with state.lock, state.db:
        count = state.db.execute(
            "SELECT COUNT(*) FROM custom_list_items WHERE list_id=?", (list_id,)
        ).fetchone()[0]
        existing = state.db.execute(
            "SELECT 1 FROM custom_list_items WHERE list_id=? AND kind=? AND ext_id=?",
            (list_id, item["kind"], item["ext_id"]),
        ).fetchone()
        if not existing and count >= ITEM_CAP:
            raise ListsError(400, "this list is full")
        state.db.execute(
            "INSERT INTO custom_list_items (list_id, kind, ext_id, title, year, added_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(list_id, kind, ext_id) DO UPDATE SET "
            "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE custom_list_items.title END, "
            "year=COALESCE(excluded.year, custom_list_items.year)",
            (list_id, item["kind"], item["ext_id"], item.get("title") or "", item.get("year"), _now()),
        )
    return list_items(state, profile_id, list_id)


def remove_item(state, profile_id, body, parse_item):
    list_id = _list_id(body.get("id"))
    _owned(state, profile_id, list_id)
    item = parse_item(body)
    with state.lock, state.db:
        state.db.execute(
            "DELETE FROM custom_list_items WHERE list_id=? AND kind=? AND ext_id=?",
            (list_id, item["kind"], item["ext_id"]),
        )
    return list_items(state, profile_id, list_id)

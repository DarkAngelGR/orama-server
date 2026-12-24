"""Discovery: followed people, shared filmography, franchise completion, calendar.

Imported by app.py. Follows never add titles to Radarr or Sonarr. Release checks
only notify about new recent or upcoming credits.
"""
import json
import logging
import time
from datetime import datetime, timezone

import requests

import watchlist

log = logging.getLogger("orama-server")

FOLLOW_CHECK_S = 12 * 3600
FRANCHISE_MOVIE_CAP = 25
CALENDAR_DAYS_MAX = 60
NAME_MAX = 120
THUMB_MAX = 400
ID_MAX = 2147483647
RECENT_DAYS = 90
ANNOUNCE_DAYS = 365
DISCOVERY_PERSON_TTL = 15 * 60
DISCOVERY_PERSON_CACHE_MAX = 200


class DiscoveryError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS followed_people ("
        "profile TEXT NOT NULL, person_id INTEGER NOT NULL, name TEXT, thumb TEXT, "
        "known_credits TEXT, added_at INTEGER NOT NULL, last_checked_at INTEGER NOT NULL, "
        "PRIMARY KEY (profile, person_id))"
    )


def _app():
    import app
    return app


def _now():
    return int(time.time())


def _clean_name(name, *, required=False):
    text = str(name or "").strip()[:NAME_MAX]
    if required and not text:
        raise DiscoveryError(400, "name needed")
    if text and any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise DiscoveryError(400, "bad name")
    return text


def _clean_thumb(thumb):
    text = str(thumb or "").strip()[:THUMB_MAX]
    if not text:
        return ""
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise DiscoveryError(400, "bad thumb")
    lower = text.lower()
    if not (lower.startswith("http://") or lower.startswith("https://")):
        raise DiscoveryError(400, "bad thumb")
    return text


def _positive_id(value, label="person_id"):
    if isinstance(value, bool):
        raise DiscoveryError(400, "bad " + label)
    if value in (None, "", 0, "0"):
        return 0
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise DiscoveryError(400, "bad " + label)
    if n < 0 or n > ID_MAX:
        raise DiscoveryError(400, "bad " + label)
    return n


def _year(value):
    if isinstance(value, bool):
        raise DiscoveryError(400, "bad year")
    if value in (None, "", 0, "0"):
        return 0
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise DiscoveryError(400, "bad year")
    if n < 0:
        raise DiscoveryError(400, "bad year")
    return n


def _credit_key(kind, tmdb):
    return f"{kind}:{int(tmdb)}"


def _parse_known(raw):
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out = []
    seen = set()
    for item in data:
        key = str(item or "").strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _dump_known(keys):
    seen, out = set(), []
    for key in keys:
        text = str(key or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return json.dumps(out)


def _public_follow(row):
    return {
        "person_id": int(row[0]),
        "name": row[1] or "",
        "thumb": row[2] or "",
        "added_at": int(row[3] or 0),
        "last_checked_at": int(row[4] or 0),
    }


def list_follows(state, profile_id):
    with state.lock:
        rows = state.db.execute(
            "SELECT person_id, name, thumb, added_at, last_checked_at FROM followed_people "
            "WHERE profile=? ORDER BY added_at DESC, person_id",
            (profile_id,),
        ).fetchall()
    return {"ok": True, "items": [_public_follow(r) for r in rows]}


def _cfg(syncer):
    app = _app()
    return app.Config(syncer.settings.all())


def _safe_err(syncer, e):
    secrets = syncer.all_secrets() if syncer is not None else None
    return _app().safe_err(e, secrets)


def _discovery_cache_get(syncer, cache_key):
    lock = getattr(syncer, "cache_lock", None)
    cache = syncer.__dict__.setdefault("_discovery_person_cache", {})
    now = time.time()
    if lock:
        with lock:
            hit = cache.get(cache_key)
            if hit and now - hit[0] < DISCOVERY_PERSON_TTL:
                return hit[1]
        return None
    hit = cache.get(cache_key)
    if hit and now - hit[0] < DISCOVERY_PERSON_TTL:
        return hit[1]
    return None


def _discovery_cache_put(syncer, cache_key, result, pid=0):
    lock = getattr(syncer, "cache_lock", None)
    cache = syncer.__dict__.setdefault("_discovery_person_cache", {})
    now = time.time()

    def store():
        for k in [k for k, (at, _) in list(cache.items()) if now - at >= DISCOVERY_PERSON_TTL]:
            cache.pop(k, None)
        cache[cache_key] = (now, result)
        if pid:
            cache[("id", int(pid))] = (now, result)
        extra = len(cache) - DISCOVERY_PERSON_CACHE_MAX
        if extra > 0:
            for k in sorted(cache, key=lambda k: cache[k][0])[:extra]:
                cache.pop(k, None)

    if lock:
        with lock:
            store()
    else:
        store()


def _tmdb_person_credits(syncer, tmdb=0, name="", title="", year=0):
    """Full TMDB combined_credits without the 40-credit cap or TVDB lookups."""
    cfg = _cfg(syncer)
    key = cfg.tmdb_key
    if not key:
        raise LookupError("TMDB isn't set up")
    year = int(year) if year else 0
    tmdb = int(tmdb) if tmdb else 0
    cache_key = ("id", tmdb) if tmdb else ("name", (name or "").lower(), (title or "").lower(), year)
    hit = _discovery_cache_get(syncer, cache_key)
    if hit is not None:
        return hit
    pid = tmdb
    if not pid:
        pick = syncer._pick_person(key, name, title, year) if name else None
        pid = int(pick["id"]) if pick and pick.get("id") else 0
        if not pid:
            result = {"name": name, "biography": "", "birthday": "", "deathday": "",
                      "birthplace": "", "tmdb": 0, "credits": []}
            _discovery_cache_put(syncer, cache_key, result)
            return result
    try:
        raw = syncer._tmdb(key, "/person/" + str(pid), append_to_response="combined_credits")
    except requests.HTTPError as e:
        resp = getattr(e, "response", None)
        if tmdb and name and resp is not None and getattr(resp, "status_code", 0) == 404:
            return _tmdb_person_credits(syncer, 0, name, title, year)
        raise
    if not isinstance(raw, dict):
        raw = {}
    credits = raw.get("combined_credits") if isinstance(raw.get("combined_credits"), dict) else {}
    rows, seen = [], set()
    app = _app()
    for group in (credits.get("cast") or [], credits.get("crew") or []):
        for x in app.dicts(group):
            media = x.get("media_type")
            if media not in ("movie", "tv") or x.get("adult"):
                continue
            cid = x.get("id")
            if not cid:
                continue
            kind = "movie" if media == "movie" else "show"
            mark = kind + ":" + str(cid)
            if mark in seen:
                continue
            seen.add(mark)
            date = (x.get("release_date") if media == "movie" else x.get("first_air_date")) or ""
            credit_year = int(date[:4]) if len(date) >= 4 and date[:4].isdigit() else None
            rows.append({
                "kind": kind,
                "title": (x.get("title") if kind == "movie" else x.get("name")) or "?",
                "year": credit_year,
                "tmdb": int(cid),
                "poster": syncer.TMDB_IMG + "w342" + x["poster_path"] if x.get("poster_path") else "",
                "popularity": float(x.get("popularity") or 0),
                "overview": x.get("overview") or "",
                "air": _parse_air(date),
            })
    rows.sort(key=lambda r: (r.get("air") or "", r.get("popularity") or 0), reverse=True)
    result = {
        "name": raw.get("name") or name,
        "biography": raw.get("biography") or "",
        "birthday": (raw.get("birthday") or "")[:10],
        "deathday": (raw.get("deathday") or "")[:10],
        "birthplace": raw.get("place_of_birth") or "",
        "tmdb": pid,
        "credits": rows,
    }
    _discovery_cache_put(syncer, cache_key, result, pid)
    return result


def _credit_far_future(credit, now):
    date = str(credit.get("air") or "")[:10]
    if date:
        try:
            ts = datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()
        except Exception:
            ts = 0
        return bool(ts and ts > now + ANNOUNCE_DAYS * 86400)
    year = credit.get("year") or 0
    if year:
        return int(year) > time.gmtime(now).tm_year + 1
    return False


def _remember_keys(credits, now):
    keys = []
    for credit in credits or []:
        if not isinstance(credit, dict):
            continue
        kind, tmdb = credit.get("kind"), credit.get("tmdb")
        if kind in ("movie", "show") and tmdb and not _credit_far_future(credit, now):
            keys.append(_credit_key(kind, tmdb))
    return keys


def _seed_credits(syncer, person_id, name=""):
    cfg = _cfg(syncer)
    if not cfg.tmdb_key or not person_id:
        return []
    try:
        person = _tmdb_person_credits(syncer, person_id, name)
    except Exception as e:
        log.debug("Follow credit seed skipped: %s", _safe_err(syncer, e))
        return []
    return _remember_keys(person.get("credits") or [], _now())


def follow_person(syncer, profile_id, body):
    if not isinstance(body, dict):
        raise DiscoveryError(400, "expected a JSON object")
    name = _clean_name(body.get("name"), required=False)
    thumb = _clean_thumb(body.get("thumb"))
    title = str(body.get("title") or "").strip()[:200]
    year = _year(body.get("year"))
    person_id = _positive_id(body.get("person_id"))
    cfg = _cfg(syncer)
    if not person_id:
        if not cfg.tmdb_key:
            raise DiscoveryError(409, "TMDB isn't set up")
        if not name:
            raise DiscoveryError(400, "person_id or name needed")
        try:
            pick = syncer._pick_person(cfg.tmdb_key, name, title, year)
        except requests.RequestException:
            raise DiscoveryError(502, "TMDB lookup failed")
        person_id = int(pick["id"]) if pick and pick.get("id") else 0
        if pick and pick.get("name") and not name:
            name = str(pick.get("name") or "")[:NAME_MAX]
        if pick and pick.get("profile_path") and not thumb:
            thumb = syncer.TMDB_IMG + "w185" + pick["profile_path"]
    if person_id <= 0:
        raise DiscoveryError(400, "invalid person_id")
    if not name:
        name = "Person " + str(person_id)
    known = _seed_credits(syncer, person_id, name)
    now = _now()
    with syncer.state.lock, syncer.state.db:
        existing = syncer.state.db.execute(
            "SELECT name, thumb, known_credits, added_at FROM followed_people "
            "WHERE profile=? AND person_id=?",
            (profile_id, person_id),
        ).fetchone()
        if existing:
            name = name or existing[0] or ""
            thumb = thumb or existing[1] or ""
            keep_known = existing[2] if existing[2] else _dump_known(known)
            syncer.state.db.execute(
                "UPDATE followed_people SET name=?, thumb=?, known_credits=? "
                "WHERE profile=? AND person_id=?",
                (name, thumb, keep_known, profile_id, person_id),
            )
            added_at = existing[3]
            row = syncer.state.db.execute(
                "SELECT last_checked_at FROM followed_people WHERE profile=? AND person_id=?",
                (profile_id, person_id),
            ).fetchone()
            last_checked = int(row[0] or 0) if row else 0
        else:
            syncer.state.db.execute(
                "INSERT INTO followed_people (profile, person_id, name, thumb, known_credits, "
                "added_at, last_checked_at) VALUES (?,?,?,?,?,?,?)",
                (profile_id, person_id, name, thumb, _dump_known(known), now, 0),
            )
            added_at, last_checked = now, 0
    return {
        "ok": True,
        "item": {
            "person_id": person_id,
            "name": name,
            "thumb": thumb,
            "added_at": added_at,
            "last_checked_at": last_checked,
        },
    }


def unfollow_person(state, profile_id, body):
    if not isinstance(body, dict):
        raise DiscoveryError(400, "expected a JSON object")
    person_id = _positive_id(body.get("person_id")) if "person_id" in body else 0
    name = _clean_name(body.get("name")) if body.get("name") else ""
    if not person_id and not name:
        raise DiscoveryError(400, "person_id or name needed")
    with state.lock, state.db:
        if person_id:
            cur = state.db.execute(
                "DELETE FROM followed_people WHERE profile=? AND person_id=?",
                (profile_id, person_id),
            )
        else:
            cur = state.db.execute(
                "DELETE FROM followed_people WHERE profile=? AND lower(name)=?",
                (profile_id, name.lower()),
            )
        removed = cur.rowcount > 0
    return {"ok": True, "removed": removed}


def _person_query(qs, suffix):
    q = lambda k, d="": (qs.get(k) or [d])[0]
    try:
        tmdb = int(q("tmdb_" + suffix, "0") or 0)
        if tmdb < 0:
            raise ValueError
    except ValueError:
        raise DiscoveryError(400, "bad tmdb id")
    name = str(q("q_" + suffix) or "").strip()[:NAME_MAX]
    title = str(q("title_" + suffix) or "").strip()[:200]
    try:
        year = int(q("year_" + suffix, "0") or 0)
        if year < 0:
            raise ValueError
    except ValueError:
        raise DiscoveryError(400, "bad year")
    if name and any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise DiscoveryError(400, "bad name")
    if not tmdb and not name:
        raise DiscoveryError(400, "tmdb or q needed")
    return tmdb, name, title, year


def _public_person(person):
    return {
        "name": person.get("name") or "",
        "tmdb": int(person.get("tmdb") or 0),
        "biography": person.get("biography") or "",
        "birthday": person.get("birthday") or "",
        "deathday": person.get("deathday") or "",
        "birthplace": person.get("birthplace") or "",
    }


def _credit_match_key(credit):
    kind = credit.get("kind")
    tmdb = credit.get("tmdb")
    if kind and tmdb:
        return ("id", kind, int(tmdb))
    title = str(credit.get("title") or "").strip().lower()
    year = credit.get("year") or 0
    return ("ty", kind, title, year)


def shared_filmography(syncer, qs):
    cfg = _cfg(syncer)
    if not cfg.tmdb_key:
        raise LookupError("TMDB isn't set up")
    a = _person_query(qs, "a")
    b = _person_query(qs, "b")
    person_a = _tmdb_person_credits(syncer, *a)
    person_b = _tmdb_person_credits(syncer, *b)
    if not person_a.get("tmdb") or not person_b.get("tmdb"):
        raise DiscoveryError(400, "person missing")
    if int(person_a["tmdb"]) == int(person_b["tmdb"]):
        raise DiscoveryError(400, "same person")
    index_b = {}
    for credit in person_b.get("credits") or []:
        if isinstance(credit, dict):
            index_b[_credit_match_key(credit)] = credit
            # Fallback key when one side lacks a TMDB id.
            title_key = ("ty", credit.get("kind"), str(credit.get("title") or "").strip().lower(),
                         credit.get("year") or 0)
            index_b.setdefault(title_key, credit)
    shared = []
    seen = set()
    for credit in person_a.get("credits") or []:
        if not isinstance(credit, dict):
            continue
        hit = index_b.get(_credit_match_key(credit))
        if not hit:
            hit = index_b.get(("ty", credit.get("kind"), str(credit.get("title") or "").strip().lower(),
                               credit.get("year") or 0))
        if not hit:
            continue
        mark = (credit.get("kind"), credit.get("tmdb") or hit.get("tmdb"),
                str(credit.get("title") or "").lower(), credit.get("year") or 0)
        if mark in seen:
            continue
        seen.add(mark)
        row = dict(credit)
        row.pop("_date", None)
        shared.append(row)
    shared.sort(key=lambda r: (r.get("year") or 0, float(r.get("popularity") or 0)), reverse=True)
    return {
        "ok": True,
        "people": [_public_person(person_a), _public_person(person_b)],
        "shared": shared,
    }


def collection_counts(movies):
    parts = [m for m in (movies or []) if isinstance(m, dict)]
    total = len(parts)
    owned = sum(1 for m in parts if m.get("hasFile"))
    missing = max(0, total - owned)
    return {
        "owned_count": owned,
        "total_count": total,
        "missing_count": missing,
        "complete": missing == 0,
    }


def sort_collection_movies(movies):
    def key(item):
        date = str(item.get("release_date") or "")
        year = item.get("year") or 9999
        stamp = date if date else f"{int(year):04d}-00-00"
        return (stamp, item.get("title") or "")
    return sorted(movies, key=key)


def enhance_collection(result):
    if not isinstance(result, dict):
        return result
    coll = result.get("collection")
    if not isinstance(coll, dict):
        return result
    movies = sort_collection_movies(list(coll.get("movies") or []))
    counts = collection_counts(movies)
    coll = dict(coll)
    coll["movies"] = movies
    coll.update(counts)
    out = dict(result)
    out["collection"] = coll
    out.update(counts)
    return out


def _watchlist_movies(state, profile_id):
    items = watchlist.list_items(state, profile_id)
    movies = [x for x in items if x.get("kind") == "movie" and x.get("tmdb")]
    return movies[:FRANCHISE_MOVIE_CAP]


def list_franchises(syncer, profile_id):
    seen = {}
    for movie in _watchlist_movies(syncer.state, profile_id):
        tmdb = int(movie.get("tmdb") or 0)
        if tmdb <= 0:
            continue
        try:
            raw = syncer.tv_collection(tmdb)
        except Exception as e:
            log.debug("Franchise lookup skipped for %s: %s", tmdb, _safe_err(syncer, e))
            continue
        enhanced = enhance_collection(raw) if raw.get("owned_count") is None else raw
        coll = enhanced.get("collection") if isinstance(enhanced, dict) else None
        if not isinstance(coll, dict) or not coll.get("tmdb"):
            continue
        cid = int(coll["tmdb"])
        if cid in seen:
            continue
        counts = collection_counts(coll.get("movies"))
        seen[cid] = {
            "tmdb": cid,
            "title": coll.get("title") or movie.get("title") or "?",
            "owned_count": enhanced.get("owned_count", counts["owned_count"]),
            "total_count": enhanced.get("total_count", counts["total_count"]),
            "missing_count": enhanced.get("missing_count", counts["missing_count"]),
            "complete": enhanced.get("complete", counts["complete"]),
            "movies": coll.get("movies") or [],
        }
    items = sorted(seen.values(), key=lambda x: (bool(x["complete"]), str(x["title"]).lower()))
    return {"ok": True, "items": items}


def clamp_calendar_days(days, default=30):
    try:
        n = int(days)
    except (TypeError, ValueError):
        n = default
    return max(1, min(CALENDAR_DAYS_MAX, n))


def _parse_air(value):
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text + "T00:00:00Z"
    return text


def _in_window(air, start_ts, end_ts):
    text = str(air or "").strip()
    if not text:
        return False
    try:
        if text.endswith("Z"):
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        elif "T" in text:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = datetime.fromisoformat(text[:10]).replace(tzinfo=timezone.utc)
        ts = dt.timestamp()
    except Exception:
        return False
    return start_ts <= ts <= end_ts


def _sonarr_episodes(syncer, days):
    app = _app()
    cfg = _cfg(syncer)
    if not cfg.sonarr.enabled:
        return []
    arr = app.Arr("Sonarr", cfg.sonarr)
    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 6 * 3600))
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + days * 86400))
    try:
        eps = arr.get("/calendar", start=start, end=end, includeSeries="true", unmonitored="false")
    except Exception as e:
        log.debug("Sonarr calendar skipped: %s", _safe_err(syncer, e))
        return []
    items = []
    for e in app.dicts(eps):
        se = e.get("series") if isinstance(e.get("series"), dict) else {}
        if e.get("hasFile"):
            continue
        items.append({
            "kind": "episode",
            "release_type": "air",
            "show": se.get("title") or "?",
            "year": se.get("year"),
            "tvdb": se.get("tvdbId"),
            "imdb": se.get("imdbId") or "",
            "season": e.get("seasonNumber"),
            "episode": e.get("episodeNumber"),
            "title": e.get("title") or "",
            "overview": e.get("overview") or "",
            "air": e.get("airDateUtc") or "",
            "poster": syncer._poster(se),
            "fanart": syncer._image(se, "fanart"),
        })
    return items


def _radarr_movies(syncer, days):
    app = _app()
    cfg = _cfg(syncer)
    if not cfg.radarr.enabled:
        return []
    arr = app.Arr("Radarr", cfg.radarr)
    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 6 * 3600))
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + days * 86400))
    try:
        movies = arr.get("/calendar", start=start, end=end, unmonitored="false")
    except Exception as e:
        log.debug("Radarr calendar skipped: %s", _safe_err(syncer, e))
        return []
    start_ts = time.time() - 6 * 3600
    end_ts = time.time() + days * 86400
    items = []
    date_fields = (
        ("digitalRelease", "digital"),
        ("inCinemas", "cinemas"),
        ("physicalRelease", "physical"),
    )
    for m in app.dicts(movies):
        chosen = None
        for field, release_type in date_fields:
            air = _parse_air(m.get(field) or "")
            if air and _in_window(air, start_ts, end_ts):
                chosen = (air, release_type)
                break
        if not chosen:
            # Keep a movie Radarr already placed on this calendar.
            air = _parse_air(m.get("digitalRelease") or m.get("inCinemas") or m.get("physicalRelease") or "")
            if not air:
                continue
            release_type = "digital" if m.get("digitalRelease") else ("cinemas" if m.get("inCinemas") else "physical")
            chosen = (air, release_type)
        air, release_type = chosen
        items.append({
            "kind": "movie",
            "release_type": release_type,
            "tmdb": m.get("tmdbId"),
            "imdb": m.get("imdbId") or "",
            "title": m.get("title") or "?",
            "year": m.get("year"),
            "overview": m.get("overview") or "",
            "air": air,
            "poster": syncer._poster(m),
            "fanart": syncer._image(m, "fanart"),
            "hasFile": bool(m.get("hasFile")),
            "monitored": bool(m.get("monitored", True)),
        })
    return items


def _followed_upcoming(syncer, days, profile_id):
    cfg = _cfg(syncer)
    if not cfg.tmdb_key or not profile_id:
        return []
    with syncer.state.lock:
        rows = syncer.state.db.execute(
            "SELECT person_id, name FROM followed_people WHERE profile=?",
            (profile_id,),
        ).fetchall()
    if not rows:
        return []
    start_ts = time.time() - 6 * 3600
    end_ts = time.time() + days * 86400
    merged = {}
    for person_id, name in rows:
        try:
            credits = _dated_credits(syncer, int(person_id))
        except Exception as e:
            log.debug("Followed calendar skipped for %s: %s", person_id, _safe_err(syncer, e))
            continue
        for credit in credits:
            air = credit.get("air") or ""
            if not _in_window(air, start_ts, end_ts):
                continue
            mark = (credit["kind"], credit["tmdb"])
            item = merged.get(mark)
            if not item:
                item = {
                    "kind": credit["kind"] if credit["kind"] != "show" else "show",
                    "release_type": "followed",
                    "tmdb": credit["tmdb"],
                    "title": credit["title"],
                    "year": credit.get("year"),
                    "overview": credit.get("overview") or "",
                    "air": air,
                    "poster": credit.get("poster") or "",
                    "followed_by": [],
                }
                merged[mark] = item
            label = name or ("Person " + str(person_id))
            if label not in item["followed_by"]:
                item["followed_by"].append(label)
    return list(merged.values())


def _dated_credits(syncer, person_id):
    cfg = _cfg(syncer)
    if not cfg.tmdb_key or not person_id:
        return []
    person = _tmdb_person_credits(syncer, person_id)
    return list(person.get("credits") or [])


def calendar(syncer, days=30, profile_id=None):
    days = clamp_calendar_days(days)
    items = _sonarr_episodes(syncer, days) + _radarr_movies(syncer, days)
    if profile_id:
        try:
            items += _followed_upcoming(syncer, days, profile_id)
        except Exception as e:
            log.debug("Followed calendar merge skipped: %s", _safe_err(syncer, e))
    items.sort(key=lambda x: x.get("air") or "")
    return {"ok": True, "items": items, "days": days}


def _credit_recent(credit, now):
    date = str(credit.get("air") or "")[:10]
    year = credit.get("year") or 0
    current_year = time.gmtime(now).tm_year
    if date:
        try:
            ts = datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()
        except Exception:
            ts = 0
        if ts and (now - RECENT_DAYS * 86400) <= ts <= (now + ANNOUNCE_DAYS * 86400):
            return True
        return False
    return bool(year and int(year) >= current_year - 1)


def check_followed_releases(syncer, now=None):
    """Notify about new recent/upcoming credits. Never writes to Radarr or Sonarr."""
    now = int(now or _now())
    cfg = _cfg(syncer)
    if not cfg.tmdb_key:
        return {"checked": 0, "notified": 0}
    with syncer.state.lock:
        rows = syncer.state.db.execute(
            "SELECT profile, person_id, name, known_credits, last_checked_at FROM followed_people"
        ).fetchall()
    checked = notified = 0
    seen_people = {}
    for profile, person_id, name, known_raw, last_checked in rows:
        person_id = int(person_id)
        last_checked = int(last_checked or 0)
        if last_checked and now - last_checked < FOLLOW_CHECK_S:
            continue
        if person_id in seen_people:
            credits, keys = seen_people[person_id]
        else:
            try:
                credits = _dated_credits(syncer, person_id)
            except Exception as e:
                log.debug("Followed release check failed for %s: %s", person_id, _safe_err(syncer, e))
                continue
            keys = _remember_keys(credits, now)
            seen_people[person_id] = (credits, keys)
        known = set(_parse_known(known_raw))
        fresh = []
        for credit in credits:
            key = _credit_key(credit["kind"], credit["tmdb"])
            if key in known:
                continue
            if _credit_recent(credit, now):
                fresh.append(credit)
        for credit in fresh:
            if cfg.notify_discovery:
                who = name or ("Person " + str(person_id))
                syncer.notify(
                    "discovery",
                    credit.get("title") or "Untitled",
                    year=credit.get("year"),
                    who=who,
                    poster=credit.get("poster") or "",
                    dedupe=f"person:{person_id}:{credit['kind']}:{credit['tmdb']}",
                )
                notified += 1
        merged = list(known) + keys
        with syncer.state.lock, syncer.state.db:
            syncer.state.db.execute(
                "UPDATE followed_people SET known_credits=?, last_checked_at=? "
                "WHERE profile=? AND person_id=?",
                (_dump_known(merged), now, profile, person_id),
            )
        checked += 1
    return {"checked": checked, "notified": notified}


def optional_profile(handler):
    """Best-effort Jellyfin profile for calendar extras. Auth failures stay silent."""
    token = watchlist.token_from_headers(handler.headers)
    if not token:
        return None
    try:
        handler._watchlist_ready()
        return watchlist.verify_session(token, version=_app().VERSION)
    except watchlist.WatchlistError:
        return None

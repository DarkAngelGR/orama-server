"""3.5 advanced management: device preferences, playback diagnostics, library insights.

Read-only library scans never write to Radarr, Sonarr, or Jellyfin.
Preferences stay on this server, keyed by the verified Jellyfin profile.
"""
import time

import companion
import watchlist

AUDIO_LANGS = ("auto", "ell", "eng", "und")
SUB_LANGS = ("auto", "ell", "eng", "off")
QUALITIES = ("auto", "original", "1080p", "720p")
SCAN_CAP = 240
GREEK_CHECK_CAP = 40
INSIGHT_CAP = 40


class ManageError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS manage_prefs ("
        "profile TEXT PRIMARY KEY, audio_lang TEXT NOT NULL, subtitle_lang TEXT NOT NULL, "
        "quality TEXT NOT NULL, updated_at INTEGER NOT NULL)"
    )


def _now():
    return int(time.time())


def _choice(value, allowed, fallback):
    text = str(value or fallback).strip().lower()
    if text not in allowed:
        raise ManageError(400, "unsupported preference value")
    return text


def get_prefs(state, profile):
    with state.lock:
        row = state.db.execute(
            "SELECT audio_lang, subtitle_lang, quality, updated_at FROM manage_prefs WHERE profile=?",
            (profile["id"],),
        ).fetchone()
    if not row:
        return {
            "ok": True,
            "audio_lang": "auto",
            "subtitle_lang": "ell",
            "quality": "auto",
            "updated_at": 0,
        }
    return {
        "ok": True,
        "audio_lang": row[0],
        "subtitle_lang": row[1],
        "quality": row[2],
        "updated_at": int(row[3] or 0),
    }


def set_prefs(state, profile, body):
    current = get_prefs(state, profile)
    audio = _choice(body.get("audio_lang", current["audio_lang"]), AUDIO_LANGS, "auto")
    subs = _choice(body.get("subtitle_lang", current["subtitle_lang"]), SUB_LANGS, "ell")
    quality = _choice(body.get("quality", current["quality"]), QUALITIES, "auto")
    now = _now()
    with state.lock, state.db:
        state.db.execute(
            "INSERT INTO manage_prefs (profile, audio_lang, subtitle_lang, quality, updated_at) "
            "VALUES (?,?,?,?,?) "
            "ON CONFLICT(profile) DO UPDATE SET "
            "audio_lang=excluded.audio_lang, subtitle_lang=excluded.subtitle_lang, "
            "quality=excluded.quality, updated_at=excluded.updated_at",
            (profile["id"], audio, subs, quality, now),
        )
    return get_prefs(state, profile)


def diagnostics(syncer, token, profile, version):
    sessions = companion.list_sessions(token, profile, version).get("sessions") or []
    logs = syncer.get_tv_logs()[:20]
    perf = syncer.get_tv_perf()[:10]
    playing = [row for row in sessions if row.get("now_playing")]
    return {
        "ok": True,
        "sessions": sessions,
        "playing": len(playing),
        "errors": logs,
        "perf": perf,
        "prefs": get_prefs(syncer.state, profile),
    }


def _norm_title(value):
    return " ".join(str(value or "").lower().split())


def _provider(row, key):
    return watchlist._provider_id(row, key)


def _page_library(token, user_id, include, version, fields):
    start = 0
    rows = []
    while start < SCAN_CAP:
        page, total = watchlist._jellyfin_items(token, user_id, {
            "Recursive": "true",
            "IncludeItemTypes": include,
            "StartIndex": start,
            "Limit": 40,
            "SortBy": "SortName",
            "EnableImages": "false",
            "EnableUserData": "false",
            "EnableTotalRecordCount": "true",
        }, version, fields=fields)
        if not page:
            break
        rows.extend(row for row in page if isinstance(row, dict))
        start += len(page)
        if type(total) is int and total > 0 and start >= total:
            break
        if len(page) < 40:
            break
    truncated = (type(total) is int and total > SCAN_CAP) or len(rows) > SCAN_CAP
    return rows[:SCAN_CAP], truncated


def _greek_status(item):
    try:
        versions = watchlist.classify_greek_versions(item)
    except Exception:
        return "unknown"
    if not versions:
        return "unknown"
    ranks = {"full": 3, "forced": 2, "none": 1, "unknown": 0}
    best = max(versions, key=lambda row: ranks.get(row.get("greek"), 0))
    return best.get("greek") or "unknown"


def library_insights(state, token, profile, version):
    movies, movies_cut = _page_library(token, profile["user_id"], "Movie", version, "ProviderIds")
    shows, shows_cut = _page_library(token, profile["user_id"], "Series", version, "ProviderIds,ChildCount,RecursiveItemCount")
    truncated = bool(movies_cut or shows_cut)
    duplicates = []
    seen_ids = {}
    seen_titles = {}
    missing_greek = []
    empty_shows = []

    def remember(kind, row, ext):
        title = str(row.get("Name") or "Untitled")[:200]
        year = row.get("ProductionYear") or 0
        key_id = (kind, str(ext)) if ext else None
        key_title = (kind, _norm_title(title), int(year or 0))
        bucket = None
        if key_id and key_id in seen_ids:
            bucket = seen_ids[key_id]
        elif key_title in seen_titles:
            bucket = seen_titles[key_title]
        if bucket is None:
            bucket = {"kind": kind, "title": title, "year": year or None, "count": 1, "ids": [str(row.get("Id") or "")]}
            if key_id:
                seen_ids[key_id] = bucket
            seen_titles[key_title] = bucket
        else:
            bucket["count"] += 1
            bucket["ids"].append(str(row.get("Id") or ""))

    greek_checked = 0
    for row in movies:
        ext = _provider(row, "Tmdb")
        remember("movie", row, ext)
        if greek_checked < GREEK_CHECK_CAP:
            details = row
            item_id = str(row.get("Id") or "")
            if item_id:
                try:
                    details = watchlist.fetch_item_details(token, profile["user_id"], item_id, version)
                except Exception:
                    details = row
            status = _greek_status(details)
            greek_checked += 1
            if status in ("none", "unknown"):
                missing_greek.append({
                    "kind": "movie",
                    "title": str(row.get("Name") or "Untitled")[:200],
                    "year": row.get("ProductionYear") or None,
                    "tmdb": int(ext) if str(ext).isdigit() else 0,
                    "greek": status,
                })

    for row in shows:
        ext = _provider(row, "Tvdb")
        remember("show", row, ext)
        children = row.get("RecursiveItemCount")
        if children is None:
            children = row.get("ChildCount")
        if children == 0:
            empty_shows.append({
                "kind": "show",
                "title": str(row.get("Name") or "Untitled")[:200],
                "year": row.get("ProductionYear") or None,
                "tvdb": int(ext) if str(ext).isdigit() else 0,
            })

    seen_buckets = set()
    for bucket in list(seen_ids.values()) + list(seen_titles.values()):
        marker = id(bucket)
        if bucket["count"] > 1 and marker not in seen_buckets:
            seen_buckets.add(marker)
            duplicates.append(bucket)

    library_movies = {_provider(row, "Tmdb") for row in movies if _provider(row, "Tmdb")}
    library_shows = {_provider(row, "Tvdb") for row in shows if _provider(row, "Tvdb")}
    missing_watchlist = []
    if not truncated:
        for item in watchlist.list_items(state, profile["id"]):
            ext = str(item.get("tvdb") if item.get("kind") == "show" else item.get("tmdb") or "")
            present = ext in (library_shows if item.get("kind") == "show" else library_movies)
            if ext and not present:
                missing_watchlist.append({
                    "kind": item.get("kind"),
                    "title": item.get("title") or "",
                    "year": item.get("year"),
                    "tmdb": item.get("tmdb") or 0,
                    "tvdb": item.get("tvdb") or 0,
                })

    return {
        "ok": True,
        "movies": len(movies),
        "shows": len(shows),
        "duplicates": duplicates[:INSIGHT_CAP],
        "missing_greek": missing_greek[:INSIGHT_CAP],
        "empty_shows": empty_shows[:INSIGHT_CAP],
        "missing_watchlist": missing_watchlist[:INSIGHT_CAP],
        "greek_checked": greek_checked,
        "truncated": truncated,
    }

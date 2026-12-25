"""Ready-to-watch: Greek subtitle matching, retries, and readiness checks.

Imported by app.py and watchlist.py. Automatic retries never download forced-only
Greek tracks. Notifications fire once per title when full Greek subtitles are
present.
"""
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

import requests

import watchlist

log = logging.getLogger("orama-server")

BACKOFF = (0, 900, 3600, 21600, 86400)
STATUSES = ("pending", "searching", "ready", "forced", "unavailable")
SOURCE_TAGS = ("bluray", "remux", "web-dl", "webdl", "webrip", "hdtv")
RESOLUTIONS = ("2160p", "1080p", "720p")
CODECS = ("x265", "hevc", "x264", "av1")
AUDIO_HDR = ("atmos", "dv", "hdr", "dovi")
WATCH_COLS = (
    "kind", "ext_id", "season", "episode", "title", "year", "arr_id", "status",
    "attempts", "max_attempts", "next_retry_at", "last_checked_at", "matched_release",
    "detail", "last_error", "ready_notified", "created_at", "updated_at",
)
_SOURCE_FAMILY = {
    "bluray": "disc", "remux": "disc",
    "web-dl": "web", "webdl": "web", "webrip": "web",
    "hdtv": "hdtv",
}


def ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS subtitle_watch ("
        "kind TEXT NOT NULL, ext_id INTEGER NOT NULL, season INTEGER NOT NULL, "
        "episode INTEGER NOT NULL, title TEXT, year INTEGER, arr_id INTEGER, "
        "status TEXT NOT NULL, attempts INTEGER NOT NULL, max_attempts INTEGER NOT NULL, "
        "next_retry_at INTEGER NOT NULL, last_checked_at INTEGER NOT NULL, "
        "matched_release TEXT, detail TEXT, last_error TEXT, ready_notified INTEGER NOT NULL, "
        "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
        "PRIMARY KEY (kind, ext_id, season, episode))"
    )


def clamp_retry_max(value, default=4):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(1, min(10, n))


def clamp_min_score(value, default=65):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(0, min(100, n))


def _norm_text(*parts):
    text = " ".join(str(p or "") for p in parts)
    text = text.replace("\\", "/").split("/")[-1]
    return text.lower()


def _release_has_tag(compact, raw, tag):
    """True when tag appears as a whole token, not as a substring of another word."""
    needle = re.escape(str(tag or "").lower())
    if not needle:
        return False
    pat = re.compile(rf"(?<![a-z0-9]){needle}(?![a-z0-9])")
    return bool(pat.search(compact) or pat.search(raw))


def tokenize_release(scene_name="", media_path=""):
    """Release group, source, resolution, codec, and audio/HDR tokens."""
    raw = _norm_text(scene_name, media_path)
    compact = raw.replace("_", ".").replace(" ", ".")
    compact = compact.replace("blu-ray", "bluray").replace("blu.ray", "bluray")
    compact = compact.replace("web-dl", "webdl").replace("web.dl", "webdl")
    tokens = set()
    for tag in SOURCE_TAGS:
        needle = "webdl" if tag in ("web-dl", "webdl") else tag
        if needle in compact or tag in raw:
            tokens.add("webdl" if tag in ("web-dl", "webdl") else tag)
    for tag in RESOLUTIONS + CODECS:
        if tag in compact or tag in raw:
            tokens.add(tag)
    for tag in AUDIO_HDR:
        if _release_has_tag(compact, raw, tag):
            tokens.add(tag)
    if (_release_has_tag(compact, raw, "dovi")
            or _release_has_tag(compact, raw, "dolby.vision")
            or "dolby vision" in raw):
        tokens.add("dv")
        tokens.add("dovi")
    group = ""
    stem = compact.rsplit(".", 1)[0] if compact.endswith((".mkv", ".mp4", ".avi", ".m4v")) else compact
    if "-" in stem:
        group = re.sub(r"[^a-z0-9]", "", stem.rsplit("-", 1)[-1])
    return {"group": group, "tokens": tokens, "text": compact}


def _forced_flag(value):
    if value is True:
        return True
    return str(value or "").strip().lower() in ("true", "1", "yes")


def _provider_score(row):
    try:
        return float(row.get("score") or 0)
    except (TypeError, ValueError):
        return 0.0


def rank_subtitle_results(results, scene_name="", media_path=""):
    """Annotate Bazarr hits with match_score / match_reason. Forced tracks rank last."""
    media = tokenize_release(scene_name, media_path)
    ranked = []
    for raw in results or []:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        rel = row.get("release") or row.get("release_info") or ""
        if isinstance(rel, (list, tuple)):
            rel = rel[0] if rel else ""
        sub = tokenize_release(str(rel), "")
        score = _provider_score(row)
        reasons = []
        if media["group"] and sub["group"] and media["group"] == sub["group"]:
            score += 12
            reasons.append("Release group")
        media_src = {t for t in media["tokens"] if t in _SOURCE_FAMILY or t in ("webdl",)}
        sub_src = {t for t in sub["tokens"] if t in _SOURCE_FAMILY or t in ("webdl",)}
        media_res = {t for t in media["tokens"] if t in RESOLUTIONS}
        sub_res = {t for t in sub["tokens"] if t in RESOLUTIONS}
        matched_src = media_src & sub_src
        matched_res = media_res & sub_res
        for tok in sorted(matched_src | matched_res):
            score += 6
            label = "WEB-DL" if tok == "webdl" else tok
            reasons.append(label if tok in RESOLUTIONS or tok == "webdl" else tok)
        media_fam = {_SOURCE_FAMILY.get(t) for t in media_src if _SOURCE_FAMILY.get(t)}
        sub_fam = {_SOURCE_FAMILY.get(t) for t in sub_src if _SOURCE_FAMILY.get(t)}
        if media_fam and sub_fam and media_fam.isdisjoint(sub_fam):
            score -= 15
        if media_res and sub_res and media_res.isdisjoint(sub_res):
            score -= 15
        forced = _forced_flag(row.get("forced"))
        if forced:
            score -= 40
        if reasons:
            if "Release group" in reasons and any(r in RESOLUTIONS for r in reasons):
                res = next(r for r in reasons if r in RESOLUTIONS)
                reason = f"Release group + {res} match"
            elif "Release group" in reasons:
                reason = "Release group match"
            elif any(r in RESOLUTIONS for r in reasons) and any(
                    r.lower() in ("bluray", "remux", "web-dl", "webdl", "webrip", "hdtv") or r == "WEB-DL"
                    for r in reasons):
                src = next(r for r in reasons if r == "WEB-DL" or r.lower() in
                           ("bluray", "remux", "webrip", "hdtv"))
                res = next(r for r in reasons if r in RESOLUTIONS)
                reason = f"{src} + {res} match"
            elif "WEB-DL" in reasons:
                reason = "WEB-DL match"
            else:
                reason = reasons[0] + " match" if not reasons[0].endswith("match") else reasons[0]
                if reasons[0] in RESOLUTIONS:
                    reason = f"{reasons[0]} match"
                elif reasons[0].lower() in ("bluray", "remux", "webrip", "hdtv"):
                    reason = f"{reasons[0].upper() if reasons[0] != 'bluray' else 'BluRay'} match"
        else:
            reason = "Provider score"
        row["match_score"] = score
        row["match_reason"] = reason
        row["forced"] = forced
        ranked.append(row)
    ranked.sort(key=lambda x: (-float(x.get("match_score") or 0), -_provider_score(x)))
    return ranked


def pick_auto_candidate(results, min_score=65):
    """Best non-forced candidate whose provider score meets the floor."""
    floor = clamp_min_score(min_score)
    best = None
    for row in results or []:
        if not isinstance(row, dict) or _forced_flag(row.get("forced")):
            continue
        if _provider_score(row) < floor:
            continue
        if best is None or float(row.get("match_score") or 0) > float(best.get("match_score") or 0):
            best = row
    return best


def _row_dict(row):
    if not row:
        return None
    item = dict(zip(WATCH_COLS, row))
    item["year"] = item["year"] if item["year"] not in (None, "") else None
    item["arr_id"] = item["arr_id"] if item["arr_id"] not in (None, "") else None
    return item


def get_watch(state, kind, ext_id, season=-1, episode=-1):
    with state.lock:
        row = state.db.execute(
            "SELECT " + ", ".join(WATCH_COLS) + " FROM subtitle_watch "
            "WHERE kind=? AND ext_id=? AND season=? AND episode=?",
            (kind, int(ext_id), int(season), int(episode)),
        ).fetchone()
    return _row_dict(row)


def list_watch(state):
    with state.lock:
        rows = state.db.execute(
            "SELECT " + ", ".join(WATCH_COLS) + " FROM subtitle_watch "
            "ORDER BY updated_at DESC, kind, ext_id, season, episode"
        ).fetchall()
    return [_row_dict(r) for r in rows]


def watch_for_query(state, query):
    if not query or query.get("kind") == "show":
        return None
    if query.get("kind") == "movie":
        return get_watch(state, "movie", query["ext_id"], -1, -1)
    if query.get("kind") == "episode":
        return get_watch(state, "episode", query["ext_id"], query.get("season") or 0, query.get("episode") or 0)
    return None


def enqueue(state, kind, ext_id, *, season=-1, episode=-1, title="", year=None, arr_id=None,
            max_attempts=4, now=None, status="searching"):
    now = int(time.time() if now is None else now)
    max_attempts = clamp_retry_max(max_attempts)
    if kind == "movie":
        season, episode = -1, -1
    kind, ext_id, season, episode = kind, int(ext_id), int(season), int(episode)
    select = (
        "SELECT " + ", ".join(WATCH_COLS) + " FROM subtitle_watch "
        "WHERE kind=? AND ext_id=? AND season=? AND episode=?"
    )
    with state.lock, state.db:
        existing = _row_dict(state.db.execute(select, (kind, ext_id, season, episode)).fetchone())
        if existing and existing["status"] == "ready":
            return existing
        state.db.execute(
            "INSERT INTO subtitle_watch (" + ", ".join(WATCH_COLS) + ") "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(kind, ext_id, season, episode) DO UPDATE SET "
            "title=COALESCE(NULLIF(excluded.title, ''), subtitle_watch.title), "
            "year=COALESCE(excluded.year, subtitle_watch.year), "
            "arr_id=COALESCE(excluded.arr_id, subtitle_watch.arr_id), "
            "max_attempts=excluded.max_attempts, "
            "updated_at=excluded.updated_at "
            "WHERE subtitle_watch.status != 'ready'",
            (kind, ext_id, season, episode, title or "", year, arr_id, status,
             0, max_attempts, now, 0, "", "", "", 0, now, now),
        )
        return _row_dict(state.db.execute(select, (kind, ext_id, season, episode)).fetchone())


def update_watch(state, kind, ext_id, season, episode, **fields):
    if not fields:
        return get_watch(state, kind, ext_id, season, episode)
    fields = dict(fields)
    fields["updated_at"] = int(fields.get("updated_at") or time.time())
    cols = []
    vals = []
    for key, value in fields.items():
        if key not in WATCH_COLS or key in ("kind", "ext_id", "season", "episode"):
            continue
        cols.append(f"{key}=?")
        vals.append(value)
    if not cols:
        return get_watch(state, kind, ext_id, season, episode)
    vals.extend([kind, int(ext_id), int(season), int(episode)])
    with state.lock, state.db:
        state.db.execute(
            "UPDATE subtitle_watch SET " + ", ".join(cols) +
            " WHERE kind=? AND ext_id=? AND season=? AND episode=?",
            vals,
        )
    return get_watch(state, kind, ext_id, season, episode)


def _greek_code(value):
    return watchlist.greek_language(value)


def bazarr_greek_status(row):
    """full / forced / none / unknown from a Bazarr movie or episode payload."""
    if not isinstance(row, dict):
        return "unknown"
    subs = row.get("subtitles")
    missing = row.get("missing_subtitles")
    full = forced = False
    saw = False
    if isinstance(subs, list):
        for sub in subs:
            if not isinstance(sub, dict):
                continue
            lang = sub.get("code2") or sub.get("code3") or sub.get("language") or sub.get("name")
            if not _greek_code(lang):
                continue
            saw = True
            if _forced_flag(sub.get("forced")):
                forced = True
            else:
                full = True
    if full:
        return "full"
    if isinstance(missing, list):
        for miss in missing:
            if not isinstance(miss, dict):
                continue
            lang = miss.get("code2") or miss.get("code3") or miss.get("language") or miss.get("name")
            if _greek_code(lang) and not _forced_flag(miss.get("forced")):
                return "forced" if forced else "none"
            if _greek_code(lang) and _forced_flag(miss.get("forced")) and not forced:
                pass
    if forced:
        return "forced"
    if saw:
        return "none"
    if isinstance(subs, list) or isinstance(missing, list):
        return "none"
    return "unknown"


def _scene_from_bazarr(row):
    if not isinstance(row, dict):
        return "", ""
    scene = str(row.get("sceneName") or row.get("scene_name") or "")
    path = str(row.get("path") or "")
    return scene, path


def fetch_bazarr_media(cfg, kind, arr_id):
    if not (getattr(cfg, "bazarr_url", "") and getattr(cfg, "bazarr_key", "")):
        return None
    base = cfg.bazarr_url.rstrip("/")
    headers = {"X-API-KEY": cfg.bazarr_key}
    if kind == "movie":
        url, params = base + "/api/movies", [("radarrid[]", arr_id)]
    else:
        url, params = base + "/api/episodes", [("episodeid[]", arr_id)]
    r = requests.get(url, params=params, headers=headers, timeout=30, allow_redirects=False)
    if r.status_code >= 400:
        raise LookupError("Bazarr media lookup failed")
    payload = r.json() if hasattr(r, "json") else {}
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                return row
    if isinstance(payload, dict) and (payload.get("sceneName") or payload.get("path") or payload.get("subtitles")):
        return payload
    return None


def _jellyfin_api_key(cfg):
    key = str(getattr(cfg, "jellyfin_api_key", "") or "").strip()
    if key:
        return key
    return str(os.environ.get("JELLYFIN_API_KEY") or "").strip()


def _jellyfin_json(path, api_key, version="3.1.0-alpha.1", params=None, timeout=8, max_body=1024 * 1024):
    base = watchlist.jellyfin_base()
    if not base:
        raise watchlist.WatchlistError(503, "Jellyfin is not configured")
    url = base + path
    if params:
        url += ("&" if "?" in path else "?") + urlencode(params)
    headers = {
        "Accept": "application/json",
        "Authorization": f'MediaBrowser Token="{api_key}"',
        "X-Emby-Token": api_key,
        "User-Agent": "Orama Server",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with watchlist._opener.open(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                raise watchlist.WatchlistError(502, "Jellyfin request failed")
            raw = resp.read(max_body + 1)
            if len(raw) > max_body:
                raise watchlist.WatchlistError(502, "Jellyfin response is too large")
    except watchlist.WatchlistError:
        raise
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            raise watchlist.WatchlistError(502, "Jellyfin redirect refused") from None
        if e.code in (401, 403):
            raise watchlist.WatchlistError(401, "Jellyfin sign-in failed") from None
        raise watchlist.WatchlistError(502, "Jellyfin request failed") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise watchlist.WatchlistError(502, "Could not reach Jellyfin") from None
    if not raw:
        return None
    try:
        return json.loads(raw.decode())
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise watchlist.WatchlistError(502, "Jellyfin returned invalid data") from None


def jellyfin_admin_profile(api_key, version="3.1.0-alpha.1"):
    """Pick an unrestricted or administrator user for library MediaStreams checks."""
    data = _jellyfin_json("/Users", api_key, version=version)
    users = data if isinstance(data, list) else (data.get("Items") if isinstance(data, dict) else None)
    if not isinstance(users, list):
        return None
    chosen = None
    for user in users:
        if not isinstance(user, dict):
            continue
        try:
            profile = watchlist.profile_from_user(user, fallback_server="jellyfin")
        except watchlist.WatchlistError:
            continue
        if profile.get("admin"):
            return profile
        if chosen is None:
            chosen = profile
    return chosen


def _collect_streams(item):
    streams = []
    if not isinstance(item, dict):
        return streams
    sources = item.get("MediaSources")
    if isinstance(sources, list):
        for source in sources:
            if isinstance(source, dict) and isinstance(source.get("MediaStreams"), list):
                streams.extend(s for s in source["MediaStreams"] if isinstance(s, dict))
    if not streams and isinstance(item.get("MediaStreams"), list):
        streams.extend(s for s in item["MediaStreams"] if isinstance(s, dict))
    return streams


def quality_detail(item=None, bazarr_row=None):
    parts = []
    streams = _collect_streams(item) if item else []
    video = next((s for s in streams if str(s.get("Type") or "") == "Video"), None)
    audio = next((s for s in streams if str(s.get("Type") or "") == "Audio"), None)
    if video:
        try:
            height = int(video.get("Height") or 0)
        except (TypeError, ValueError):
            height = 0
        try:
            width = int(video.get("Width") or 0)
        except (TypeError, ValueError):
            width = 0
        if width >= 3800 or height >= 2000:
            parts.append("2160p")
        elif width >= 1900 or height >= 1000:
            parts.append("1080p")
        elif height >= 700:
            parts.append("720p")
        blob = " ".join(str(video.get(k) or "") for k in
                        ("VideoRange", "VideoRangeType", "DisplayTitle", "Title", "Profile"))
        if re.search(r"\b(hdr|dovi|dolby vision|hdr10)\b", blob, re.I):
            parts.append("HDR")
    if audio:
        blob = " ".join(str(audio.get(k) or "") for k in
                        ("DisplayTitle", "Title", "Profile", "Codec", "ChannelLayout"))
        if re.search(r"atmos", blob, re.I):
            parts.append("Dolby Atmos")
        elif audio.get("Codec"):
            codec = str(audio.get("Codec") or "").upper()
            if codec:
                parts.append(codec)
    if not parts and isinstance(bazarr_row, dict):
        scene, path = _scene_from_bazarr(bazarr_row)
        tokens = tokenize_release(scene, path)["tokens"]
        for res in RESOLUTIONS:
            if res in tokens:
                parts.append(res)
                break
        if "hdr" in tokens or "dv" in tokens or "dovi" in tokens:
            parts.append("HDR")
        if "atmos" in tokens:
            parts.append("Dolby Atmos")
        langs = bazarr_row.get("audio_language") or bazarr_row.get("audioLanguage")
        if not parts and langs:
            if isinstance(langs, (list, tuple)):
                langs = ", ".join(str(x) for x in langs if x)
            if langs:
                parts.append(str(langs))
    parts.append("Greek subtitles available")
    return " · ".join(parts)


def jellyfin_greek(token, profile, kind, ext_id, season=None, episode=None, version="3.1.0-alpha.1"):
    query = {"kind": kind, "ext_id": int(ext_id)}
    if kind == "movie":
        query["tmdb"] = int(ext_id)
    else:
        query["kind"] = "episode"
        query["tvdb"] = int(ext_id)
        query["season"] = int(season)
        query["episode"] = int(episode)
    result = watchlist.greek_availability(token, profile, query, version=version)
    versions = result.get("versions") or []
    codes = [v.get("greek") for v in versions if isinstance(v, dict)]
    if any(c == "full" for c in codes):
        status = "full"
    elif any(c == "forced" for c in codes):
        status = "forced"
    elif codes and all(c == "none" for c in codes):
        status = "none"
    elif result.get("found") is False:
        status = "unknown"
    else:
        status = result.get("greek") or "unknown"
    item = None
    try:
        if result.get("found") and kind == "movie":
            item = watchlist.find_library_title(token, profile["user_id"], "movie", ext_id, version)
        elif result.get("found") and kind != "movie":
            series = watchlist.find_library_title(token, profile["user_id"], "show", ext_id, version)
            if series:
                for row in watchlist._episode_rows(token, profile["user_id"], str(series.get("Id")), version):
                    try:
                        if int(row.get("ParentIndexNumber")) == int(season) and int(row.get("IndexNumber")) == int(episode):
                            item = watchlist.fetch_item_details(token, profile["user_id"], str(row.get("Id")), version)
                            break
                    except (TypeError, ValueError):
                        continue
    except Exception:
        item = None
    return {"status": status, "result": result, "item": item}


def _arr_clients(syncer, cfg):
    radarr = getattr(syncer, "radarr", None)
    sonarr = getattr(syncer, "sonarr", None)
    if cfg.radarr.enabled and radarr is None:
        import app as appmod
        radarr = appmod.Arr("Radarr", cfg.radarr)
    if cfg.sonarr.enabled and sonarr is None:
        import app as appmod
        sonarr = appmod.Arr("Sonarr", cfg.sonarr)
    return radarr, sonarr


def _history_since(syncer, arr, key):
    raw = syncer.state.get(key)
    cursor = int(raw) if raw is not None else None
    found = []
    highest = cursor or 0
    for page in range(1, 4):
        # Radarr/Sonarr v3 reject the string name and want the enum value.
        payload = arr.get("/history", page=page, pageSize=50, sortKey="date",
                          sortDirection="descending", eventType=3)
        recs = payload.get("records") if isinstance(payload, dict) else payload
        recs = [r for r in (recs or []) if isinstance(r, dict)]
        if not recs:
            break
        stop = False
        for rec in recs:
            rid = rec.get("id")
            if isinstance(rid, bool) or not isinstance(rid, int):
                continue
            if rid > highest:
                highest = rid
            if cursor is not None and rid > cursor:
                found.append(rec)
            elif cursor is not None and rid <= cursor:
                stop = True
        if stop or len(recs) < 50:
            break
    if cursor is None:
        syncer.state.set(key, str(highest))
        return []
    if highest > cursor:
        syncer.state.set(key, str(highest))
    return found


def enqueue_imports(syncer, cfg=None, now=None):
    import app as appmod
    cfg = cfg or appmod.Config(syncer.settings.all())
    now = int(time.time() if now is None else now)
    max_attempts = clamp_retry_max(getattr(cfg, "subtitle_retry_max", 4))
    radarr, sonarr = _arr_clients(syncer, cfg)
    if radarr:
        try:
            for rec in _history_since(syncer, radarr, "ready_history_cursor_radarr"):
                movie = rec.get("movie") if isinstance(rec.get("movie"), dict) else {}
                tmdb = movie.get("tmdbId")
                if not tmdb:
                    continue
                enqueue(syncer.state, "movie", int(tmdb), title=movie.get("title") or "",
                        year=movie.get("year"), arr_id=rec.get("movieId") or movie.get("id"),
                        max_attempts=max_attempts, now=now)
        except Exception as e:
            log.warning("Ready import scan failed for radarr: %s", appmod.safe_err(e, syncer.all_secrets()))
    if sonarr:
        try:
            for rec in _history_since(syncer, sonarr, "ready_history_cursor_sonarr"):
                series = rec.get("series") if isinstance(rec.get("series"), dict) else {}
                episode = rec.get("episode") if isinstance(rec.get("episode"), dict) else {}
                tvdb = series.get("tvdbId")
                season = episode.get("seasonNumber")
                epn = episode.get("episodeNumber")
                if not tvdb or season is None or epn is None:
                    continue
                enqueue(syncer.state, "episode", int(tvdb), season=int(season), episode=int(epn),
                        title=series.get("title") or "", year=series.get("year"),
                        arr_id=episode.get("id") or rec.get("episodeId"),
                        max_attempts=max_attempts, now=now)
        except Exception as e:
            log.warning("Ready import scan failed for sonarr: %s", appmod.safe_err(e, syncer.all_secrets()))


def enqueue_from_notify(syncer, kind, records, now=None):
    import app as appmod
    cfg = appmod.Config(syncer.settings.all())
    now = int(time.time() if now is None else now)
    max_attempts = clamp_retry_max(getattr(cfg, "subtitle_retry_max", 4))
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        if kind == "movie":
            movie = rec.get("movie") if isinstance(rec.get("movie"), dict) else {}
            tmdb = movie.get("tmdbId")
            if not tmdb:
                continue
            enqueue(syncer.state, "movie", int(tmdb), title=movie.get("title") or "",
                    year=movie.get("year"), arr_id=rec.get("movieId") or movie.get("id"),
                    max_attempts=max_attempts, now=now)
        else:
            series = rec.get("series") if isinstance(rec.get("series"), dict) else {}
            episode = rec.get("episode") if isinstance(rec.get("episode"), dict) else {}
            tvdb = series.get("tvdbId")
            season = episode.get("seasonNumber")
            epn = episode.get("episodeNumber")
            if not tvdb or season is None or epn is None:
                continue
            enqueue(syncer.state, "episode", int(tvdb), season=int(season), episode=int(epn),
                    title=series.get("title") or "", year=series.get("year"),
                    arr_id=episode.get("id"), max_attempts=max_attempts, now=now)


def _resolve_arr_ids(syncer, cfg, row):
    import app as appmod
    if row.get("arr_id"):
        if row["kind"] == "movie":
            return {"radarrid": int(row["arr_id"])}
        radarr, sonarr = _arr_clients(syncer, cfg)
        if sonarr:
            try:
                series = sonarr.find(row["ext_id"], "")
                if series:
                    return {"seriesid": series["id"], "episodeid": int(row["arr_id"])}
            except Exception:
                pass
        return {"episodeid": int(row["arr_id"])}
    try:
        if row["kind"] == "movie":
            return syncer._subtitle_target(cfg, "movie", row["ext_id"], 0, "", 0, 0)
        return syncer._subtitle_target(cfg, "episode", 0, row["ext_id"], "", row["season"], row["episode"])
    except Exception:
        return None


def _check_ready_state(syncer, cfg, row, token=None, profile=None, version="3.1.0-alpha.1"):
    bazarr_row = None
    bazarr_status = "unknown"
    target = None
    if cfg.bazarr_url and cfg.bazarr_key:
        target = _resolve_arr_ids(syncer, cfg, row)
        arr_id = None
        if target:
            arr_id = target.get("radarrid") or target.get("episodeid")
        if arr_id:
            try:
                bazarr_row = fetch_bazarr_media(cfg, row["kind"], arr_id)
                bazarr_status = bazarr_greek_status(bazarr_row)
            except Exception:
                bazarr_status = "unknown"
    jf_status = "unknown"
    jf_item = None
    jf_result = None
    api_key = _jellyfin_api_key(cfg)
    use_token = token
    use_profile = profile
    if not use_token and api_key and watchlist.jellyfin_base():
        try:
            use_profile = jellyfin_admin_profile(api_key, version=version)
            use_token = api_key if use_profile else None
        except Exception:
            use_token = None
            use_profile = None
    if use_token and use_profile:
        try:
            checked = jellyfin_greek(
                use_token, use_profile, row["kind"], row["ext_id"],
                season=row["season"], episode=row["episode"], version=version,
            )
            jf_status = checked["status"]
            jf_item = checked["item"]
            jf_result = checked["result"]
        except Exception:
            jf_status = "unknown"
    if jf_status == "full" or (jf_status == "unknown" and bazarr_status == "full"):
        status = "full"
    elif jf_status == "forced" or (jf_status == "unknown" and bazarr_status == "forced"):
        status = "forced"
    elif jf_status == "none" or bazarr_status == "none":
        status = "none"
    else:
        status = "unknown"
    detail = ""
    if status == "full":
        detail = quality_detail(jf_item, bazarr_row)
    return {
        "status": status,
        "bazarr_status": bazarr_status,
        "jellyfin_status": jf_status,
        "bazarr_row": bazarr_row,
        "item": jf_item,
        "jellyfin": jf_result,
        "target": target,
        "detail": detail,
        "scene_name": _scene_from_bazarr(bazarr_row)[0],
        "media_path": _scene_from_bazarr(bazarr_row)[1],
    }


def _mark_ready(syncer, row, detail, now):
    update_watch(
        syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
        status="ready", detail=detail or "Greek subtitles available", last_error="",
        last_checked_at=now, next_retry_at=now,
    )
    name = row.get("title") or "Untitled"
    if row["kind"] == "episode":
        name = f"{name} S{int(row['season']):02d}E{int(row['episode']):02d}"
    key = f"ready:{row['kind']}:{row['ext_id']}:{row['season']}:{row['episode']}"
    current = get_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"])
    if current and not current.get("ready_notified"):
        syncer.notify("ready", name, year=row.get("year"),
                      detail=detail or "Greek subtitles available", dedupe=key)
        import app as appmod
        cfg = appmod.Config(syncer.settings.all())
        if not cfg.dry_run:
            update_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
                         ready_notified=1)
    return get_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"])


def _search_and_download(syncer, cfg, row, scene_name="", media_path="", dry_run=False):
    kind = "movie" if row["kind"] == "movie" else "episode"
    search = syncer.tv_subtitle_search(
        kind,
        tmdb=row["ext_id"] if kind == "movie" else 0,
        tvdb=row["ext_id"] if kind != "movie" else 0,
        season=0 if kind == "movie" else row["season"],
        episode=0 if kind == "movie" else row["episode"],
        lang="el",
    )
    ranked = rank_subtitle_results(search.get("results") or [], scene_name, media_path)
    pick = pick_auto_candidate(ranked, getattr(cfg, "subtitle_min_score", 65))
    if not pick:
        return {"downloaded": False, "matched_release": "", "results": ranked}
    if dry_run or cfg.dry_run:
        return {"downloaded": False, "dry_run": True, "matched_release": pick.get("release") or "",
                "results": ranked}
    index = None
    for i, item in enumerate(search.get("results") or []):
        if (item.get("provider") == pick.get("provider")
                and str(item.get("release") or "") == str(pick.get("release") or "")
                and not _forced_flag(item.get("forced"))):
            index = i
            break
    if index is None:
        return {"downloaded": False, "matched_release": "", "results": ranked}
    syncer.tv_subtitle_download(search["token"], index)
    return {"downloaded": True, "matched_release": pick.get("release") or "", "results": ranked}


def process_watch_row(syncer, row, cfg=None, now=None, token=None, profile=None,
                      allow_retry=True, version="3.1.0-alpha.1"):
    import app as appmod
    cfg = cfg or appmod.Config(syncer.settings.all())
    now = int(time.time() if now is None else now)
    checked = _check_ready_state(syncer, cfg, row, token=token, profile=profile, version=version)
    update_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
                 last_checked_at=now)
    if checked["status"] == "full":
        return _mark_ready(syncer, row, checked["detail"], now), checked, None
    max_attempts = clamp_retry_max(row.get("max_attempts") or getattr(cfg, "subtitle_retry_max", 4))
    attempts = int(row.get("attempts") or 0)
    due = now >= int(row.get("next_retry_at") or 0)
    downloaded = None
    just_downloaded = False
    if (allow_retry and getattr(cfg, "subtitle_retries", True) and not cfg.dry_run
            and cfg.bazarr_url and cfg.bazarr_key and attempts < max_attempts and due):
        try:
            downloaded = _search_and_download(
                syncer, cfg, row, checked.get("scene_name") or "", checked.get("media_path") or "",
                dry_run=False,
            )
            attempts += 1
            just_downloaded = bool(downloaded and downloaded.get("downloaded"))
            delay_idx = min(attempts, len(BACKOFF) - 1)
            next_at = now + (60 if just_downloaded else BACKOFF[delay_idx])
            update_watch(
                syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
                status="searching", attempts=attempts, next_retry_at=next_at,
                matched_release=(downloaded or {}).get("matched_release") or row.get("matched_release") or "",
                last_error="" if downloaded and (downloaded.get("downloaded") or downloaded.get("matched_release"))
                else "No matching Greek subtitles",
            )
        except Exception as e:
            attempts += 1
            delay_idx = min(attempts, len(BACKOFF) - 1)
            update_watch(
                syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
                status="searching", attempts=attempts, next_retry_at=now + BACKOFF[delay_idx],
                last_error=appmod.safe_err(e, syncer.all_secrets()),
            )
    row = get_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"])
    attempts = int(row.get("attempts") or 0)
    if (not just_downloaded) and attempts >= max_attempts and checked["status"] != "full":
        final = "forced" if checked["status"] == "forced" else "unavailable"
        update_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
                     status=final, last_checked_at=now)
    elif checked["status"] == "forced" and row.get("status") not in ("ready",):
        if not (allow_retry and getattr(cfg, "subtitle_retries", True)):
            update_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
                         status="forced")
        elif row.get("status") == "pending":
            update_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"],
                         status="searching")
    return get_watch(syncer.state, row["kind"], row["ext_id"], row["season"], row["episode"]), checked, downloaded


def run_ready_checks(syncer, now=None):
    lock = getattr(syncer, "tv_write_lock", None)
    if lock is None:
        return _run_ready_checks(syncer, now=now)
    with lock:
        return _run_ready_checks(syncer, now=now)


def _run_ready_checks(syncer, now=None):
    import app as appmod
    cfg = appmod.Config(syncer.settings.all())
    now = int(time.time() if now is None else now)
    enqueue_imports(syncer, cfg, now=now)
    with syncer.state.lock:
        rows = syncer.state.db.execute(
            "SELECT " + ", ".join(WATCH_COLS) + " FROM subtitle_watch "
            "WHERE status IN ('pending', 'searching')"
        ).fetchall()
    processed = []
    for raw in rows:
        row = _row_dict(raw)
        try:
            updated, _, _ = process_watch_row(syncer, row, cfg=cfg, now=now)
            processed.append(updated)
        except Exception as e:
            log.warning("Ready check failed: %s", appmod.safe_err(e, syncer.all_secrets()))
    return processed


def parse_retry_body(body):
    if not isinstance(body, dict):
        raise watchlist.WatchlistError(400, "expected a JSON object")
    kind = body.get("kind")
    if kind not in ("movie", "episode"):
        raise watchlist.WatchlistError(400, "kind must be movie or episode")
    key = "tmdb" if kind == "movie" else "tvdb"
    raw_id = str(body.get(key, body.get("ext_id", "")))
    ext_id = int(raw_id) if re.fullmatch(r"[0-9]{1,10}", raw_id) else 0
    if ext_id <= 0 or ext_id > watchlist.ID_MAX:
        raise watchlist.WatchlistError(400, "TMDB (movie) or TVDB (show) id needed")
    season = episode = -1
    if kind == "episode":
        raw_season, raw_episode = body.get("season"), body.get("episode")
        if isinstance(raw_season, bool) or isinstance(raw_episode, bool):
            raise watchlist.WatchlistError(400, "season and episode needed")
        try:
            season = int(raw_season)
            episode = int(raw_episode)
        except (TypeError, ValueError):
            raise watchlist.WatchlistError(400, "season and episode needed") from None
        if season < 0 or episode <= 0 or season > 999 or episode > 9999:
            raise watchlist.WatchlistError(400, "season and episode needed")
    title = str(body.get("title") or "").strip()[:watchlist.TITLE_MAX]
    year = body.get("year")
    if year in (None, ""):
        year = None
    else:
        if isinstance(year, bool):
            raise watchlist.WatchlistError(400, "bad year")
        try:
            year = int(str(year))
        except (TypeError, ValueError, OverflowError):
            raise watchlist.WatchlistError(400, "bad year") from None
        if year < 1880 or year > 2100:
            raise watchlist.WatchlistError(400, "bad year")
    return {"kind": kind, "ext_id": ext_id, key: ext_id, "season": season, "episode": episode,
            "title": title, "year": year}


def retry_now(syncer, token, profile, body, version="3.1.0-alpha.1"):
    lock = getattr(syncer, "tv_write_lock", None)
    if lock is None:
        return _retry_now(syncer, token, profile, body, version=version)
    with lock:
        return _retry_now(syncer, token, profile, body, version=version)


def _retry_now(syncer, token, profile, body, version="3.1.0-alpha.1"):
    import app as appmod
    cfg = appmod.Config(syncer.settings.all())
    item = parse_retry_body(body)
    now = int(time.time())
    query = {"kind": item["kind"], "ext_id": item["ext_id"],
             "season": None if item["kind"] == "movie" else item["season"],
             "episode": None if item["kind"] == "movie" else item["episode"]}
    if item["kind"] == "movie":
        query["tmdb"] = item["ext_id"]
        avail_query = {"kind": "movie", "ext_id": item["ext_id"], "tmdb": item["ext_id"],
                       "season": None, "episode": None}
    else:
        avail_query = {"kind": "episode", "ext_id": item["ext_id"], "tvdb": item["ext_id"],
                       "season": item["season"], "episode": item["episode"]}
    availability = watchlist.greek_availability(token, profile, avail_query, version=version)
    versions = availability.get("versions") or []
    codes = [v.get("greek") for v in versions if isinstance(v, dict)]
    already = any(c == "full" for c in codes)
    if already:
        watch = enqueue(
            syncer.state, item["kind"], item["ext_id"],
            season=item["season"], episode=item["episode"],
            title=item["title"] or availability.get("title") or "",
            year=item["year"], max_attempts=getattr(cfg, "subtitle_retry_max", 4), now=now,
        )
        detail = quality_detail(None, None)
        try:
            checked = jellyfin_greek(token, profile, item["kind"], item["ext_id"],
                                     season=item["season"], episode=item["episode"], version=version)
            detail = quality_detail(checked.get("item"), None)
        except Exception:
            pass
        watch = _mark_ready(syncer, watch, detail, now)
        return {"ok": True, "found": bool(availability.get("found")), "versions": versions,
                "watch": watch, "downloaded": False}
    if not (cfg.bazarr_url and cfg.bazarr_key):
        raise watchlist.WatchlistError(409, "Bazarr isn't set up in watchlist-sync")
    watch = enqueue(
        syncer.state, item["kind"], item["ext_id"],
        season=item["season"], episode=item["episode"],
        title=item["title"] or availability.get("title") or "",
        year=item["year"], max_attempts=getattr(cfg, "subtitle_retry_max", 4), now=now,
    )
    downloaded = False
    dry = bool(cfg.dry_run)
    try:
        scene = path = ""
        target = _resolve_arr_ids(syncer, cfg, watch)
        arr_id = (target or {}).get("radarrid") or (target or {}).get("episodeid")
        if arr_id:
            try:
                media = fetch_bazarr_media(cfg, item["kind"], arr_id)
                scene, path = _scene_from_bazarr(media)
            except Exception:
                pass
        result = _search_and_download(syncer, cfg, watch, scene, path, dry_run=dry)
        downloaded = bool(result.get("downloaded"))
        attempts = int(watch.get("attempts") or 0) + (0 if dry else 1)
        update_watch(
            syncer.state, watch["kind"], watch["ext_id"], watch["season"], watch["episode"],
            status="searching", attempts=attempts, next_retry_at=now + 60,
            matched_release=result.get("matched_release") or "",
            last_error="" if (downloaded or dry) else "No matching Greek subtitles",
        )
    except LookupError as e:
        raise watchlist.WatchlistError(409, str(e)) from None
    watch = get_watch(syncer.state, item["kind"], item["ext_id"], item["season"], item["episode"])
    # Re-check with the caller's token after a download attempt.
    try:
        checked = jellyfin_greek(token, profile, item["kind"], item["ext_id"],
                                 season=item["season"], episode=item["episode"], version=version)
        availability = checked.get("result") or availability
        versions = availability.get("versions") or versions
        if checked.get("status") == "full":
            watch = _mark_ready(syncer, watch, quality_detail(checked.get("item"), None), now)
    except Exception:
        pass
    payload = {"ok": True, "found": bool(availability.get("found")), "versions": versions, "watch": watch}
    if downloaded:
        payload["downloaded"] = True
    if dry:
        payload["dry_run"] = True
        payload["downloaded"] = False
    return payload

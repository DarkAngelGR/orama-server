"""Per-profile native watchlist for Jellyfin.

Jellyfin sessions are verified against the admin-configured JELLYFIN_URL.
The profile key is the verified server id plus user id, never a display name.
Save and remove only touch this list. An explicit request is a separate call.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlparse

JELLYFIN_TIMEOUT = 5
JELLYFIN_ITEM_TIMEOUT = 8
JELLYFIN_MAX_BODY = 256 * 1024
JELLYFIN_ITEM_MAX_BODY = 1024 * 1024
IMPORT_PLEX_MAX = 500
LIBRARY_PAGE = 100
LIBRARY_SCAN_MAX = 20000
EPISODE_MAX = 400
VERSION_MAX = 12
NAME_MAX = 128
PASSWORD_MAX = 256
TITLE_MAX = 200
IMPORT_MAX = 500          # bound one restore payload; the stored list itself is not hard-capped
ID_MAX = 2147483647
EXPORT_KIND = "orama-watchlist"
EXPORT_VERSION = 1

# TV / UI send the Jellyfin access token here so Authorization can stay Basic
# for UI_PASSWORD.
TOKEN_HEADERS = ("X-Emby-Token", "X-MediaBrowser-Token")


class WatchlistError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_opener = urllib.request.build_opener(_NoRedirect)


def jellyfin_base(raw=None):
    """Admin JELLYFIN_URL, or None when unset/invalid. Never taken from the UI."""
    text = (os.environ.get("JELLYFIN_URL", "") if raw is None else raw) or ""
    text = str(text).strip().rstrip("/")
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    return text


def feature_status(ui_password, lookup_available=False):
    base = jellyfin_base()
    password_set = bool(ui_password)
    return {
        "enabled": bool(password_set and base),
        "password_set": password_set,
        "jellyfin_configured": bool(base),
        "lookup": bool(lookup_available),
    }


def token_from_headers(headers):
    if not headers:
        return ""
    for name in TOKEN_HEADERS:
        value = (headers.get(name) or "").strip()
        if value:
            return value
    auth = headers.get("Authorization") or ""
    if auth.lower().startswith("mediabrowser "):
        match = re.search(r'Token="([^"]{1,256})"', auth, re.I)
        if match:
            return match.group(1)
    return ""


def _auth_header(token=None, version="3.0.0-alpha.2"):
    parts = [
        'Client="Orama Server"',
        'Device="Orama Server"',
        'DeviceId="orama-server"',
        f'Version="{version}"',
    ]
    if token:
        parts.append(f'Token="{token}"')
    return "MediaBrowser " + ", ".join(parts)


def _read_bounded(resp):
    raw = resp.read(JELLYFIN_MAX_BODY + 1)
    if len(raw) > JELLYFIN_MAX_BODY:
        raise WatchlistError(502, "Jellyfin response is too large")
    return raw


def jellyfin_call(method, path, *, token=None, body=None, version="3.0.0-alpha.2",
                 params=None, timeout=None, max_body=None):
    """Call the configured Jellyfin server. No redirects, bounded, no credential logs."""
    base = jellyfin_base()
    if not base:
        raise WatchlistError(503, "Jellyfin is not configured")
    url = base + path
    if params:
        url += ("&" if "?" in path else "?") + urlencode(params)
    headers = {
        "Accept": "application/json",
        "Authorization": _auth_header(token, version),
        "User-Agent": "Orama Server",
    }
    data = None
    if token:
        headers["X-Emby-Token"] = token
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    limit = JELLYFIN_MAX_BODY if max_body is None else max_body
    try:
        with _opener.open(req, timeout=JELLYFIN_TIMEOUT if timeout is None else timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                raise WatchlistError(502, "Jellyfin request failed")
            raw = resp.read(limit + 1)
            if len(raw) > limit:
                raise WatchlistError(502, "Jellyfin response is too large")
    except WatchlistError:
        raise
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            raise WatchlistError(502, "Jellyfin redirect refused") from None
        if e.code in (401, 403):
            raise WatchlistError(401, "Jellyfin sign-in failed") from None
        raise WatchlistError(502, "Jellyfin request failed") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise WatchlistError(502, "Could not reach Jellyfin") from None
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode())
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise WatchlistError(502, "Jellyfin returned invalid data") from None
    return parsed if isinstance(parsed, dict) else {}


def _policy(user):
    policy = user.get("Policy") if isinstance(user, dict) else None
    return policy if isinstance(policy, dict) else None


def profile_from_user(user, fallback_server=""):
    """Build a profile from a verified /Users/Me (or Authenticate) user object.

    Restricted, Kids, disabled, and missing-policy users fail closed: they
    cannot list, save, restore, export, or request through the native list.
    """
    if not isinstance(user, dict):
        raise WatchlistError(401, "Jellyfin sign-in failed")
    user_id = str(user.get("Id") or "").strip()
    server_id = str(user.get("ServerId") or fallback_server or "").strip()
    if not user_id or not server_id:
        raise WatchlistError(401, "Jellyfin sign-in failed")
    if len(user_id) > 80 or len(server_id) > 80:
        raise WatchlistError(401, "Jellyfin sign-in failed")
    policy = _policy(user)
    if not policy:
        raise WatchlistError(403, "This Jellyfin profile cannot use the watchlist")
    if policy.get("IsDisabled") is True:
        raise WatchlistError(403, "This Jellyfin user is disabled")
    if _is_restricted(policy):
        raise WatchlistError(403, "This Jellyfin profile cannot use the watchlist")
    name = str(user.get("Name") or "").strip()[:NAME_MAX]
    return {
        "id": f"{server_id}:{user_id}",
        "user_id": user_id,
        "server_id": server_id,
        "name": name,
        "restricted": False,
        "can_request": True,
        "admin": policy.get("IsAdministrator") is True,
    }


def _is_restricted(policy):
    # Jellyfin omits null ratings. Require explicit access flags and empty
    # restriction lists before showing an unfiltered external catalog.
    if (policy.get("IsDisabled") is not False or policy.get("EnableAllFolders") is not True
            or policy.get("MaxParentalRating") is not None
            or policy.get("EnableMediaPlayback") is not True):
        return True
    return any(policy.get(key) != [] for key in
               ("AllowedTags", "BlockedTags", "BlockUnratedItems", "BlockedMediaFolders"))


def verify_session(token, version="3.0.0-alpha.2"):
    token = (token or "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9._~-]{1,256}", token):
        raise WatchlistError(401, "Jellyfin session required")
    user = jellyfin_call("GET", "/Users/Me", token=token, version=version)
    return profile_from_user(user)


def login(username, password, version="3.0.0-alpha.2"):
    username = str(username or "").strip()
    password = "" if password is None else str(password)
    if not username or len(username) > NAME_MAX:
        raise WatchlistError(400, "Jellyfin username needed")
    if len(password) > PASSWORD_MAX:
        raise WatchlistError(400, "Jellyfin password is too long")
    # Jellyfin accepts Pw (older) and Password (newer). Never log this body.
    result = jellyfin_call(
        "POST",
        "/Users/AuthenticateByName",
        body={"Username": username, "Pw": password, "Password": password},
        version=version,
    )
    token = str(result.get("AccessToken") or "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9._~-]{1,256}", token):
        raise WatchlistError(401, "Jellyfin sign-in failed")
    user = result.get("User") if isinstance(result.get("User"), dict) else {}
    server_id = str(result.get("ServerId") or user.get("ServerId") or "").strip()
    # Confirm the new session against /Users/Me rather than trusting the label.
    profile = verify_session(token, version=version)
    if server_id and profile["server_id"] != server_id:
        raise WatchlistError(401, "Jellyfin sign-in failed")
    return {"token": token, "profile": _public_profile(profile)}


def _public_profile(profile):
    return {
        "id": profile["id"],
        "name": profile["name"],
        "server_id": profile["server_id"],
        "restricted": profile["restricted"],
        "can_request": profile["can_request"],
        "admin": bool(profile.get("admin")),
    }


def require_feature(ui_password):
    if not ui_password:
        raise WatchlistError(403, "Set a Watchlist Sync password to use the Jellyfin watchlist")
    if not jellyfin_base():
        raise WatchlistError(503, "Jellyfin is not configured")


def parse_item(body):
    if not isinstance(body, dict):
        raise WatchlistError(400, "expected a JSON object")
    kind = body.get("kind")
    if kind not in ("movie", "show"):
        raise WatchlistError(400, "kind must be movie or show")
    key = "tmdb" if kind == "movie" else "tvdb"
    raw_id = str(body.get(key, ""))
    ext_id = int(raw_id) if re.fullmatch(r"[0-9]{1,10}", raw_id) else 0
    if ext_id <= 0 or ext_id > ID_MAX:
        raise WatchlistError(400, "TMDB (movie) or TVDB (show) id needed")
    title = str(body.get("title") or "").strip()[:TITLE_MAX]
    year = body.get("year")
    if year in (None, ""):
        year = None
    else:
        try:
            year = int(str(year))
        except (TypeError, ValueError):
            raise WatchlistError(400, "bad year") from None
        if year < 1870 or year > 2100:
            raise WatchlistError(400, "bad year")
    return {"kind": kind, "ext_id": ext_id, "title": title, "year": year, key: ext_id}


def _row_item(row):
    kind, ext_id, title, year, added_at = row
    item = {
        "kind": kind,
        "title": title or "",
        "year": year,
        "added_at": added_at,
    }
    if kind == "movie":
        item["tmdb"] = ext_id
    else:
        item["tvdb"] = ext_id
    return item


def list_items(state, profile_id):
    with state.lock:
        rows = state.db.execute(
            "SELECT kind, ext_id, title, year, added_at FROM native_watchlist "
            "WHERE profile=? ORDER BY added_at DESC, kind, ext_id",
            (profile_id,),
        ).fetchall()
    return [_row_item(r) for r in rows]


def save_item(state, profile_id, item):
    now = int(time.time())
    with state.lock, state.db:
        existing = state.db.execute(
            "SELECT title, year, added_at FROM native_watchlist WHERE profile=? AND kind=? AND ext_id=?",
            (profile_id, item["kind"], item["ext_id"]),
        ).fetchone()
        if existing:
            title = item["title"] or existing[0] or ""
            year = item["year"] if item["year"] is not None else existing[1]
            state.db.execute(
                "UPDATE native_watchlist SET title=?, year=? WHERE profile=? AND kind=? AND ext_id=?",
                (title, year, profile_id, item["kind"], item["ext_id"]),
            )
            added_at = existing[2]
            created = False
        else:
            state.db.execute(
                "INSERT INTO native_watchlist (profile, kind, ext_id, title, year, added_at) "
                "VALUES (?,?,?,?,?,?)",
                (profile_id, item["kind"], item["ext_id"], item["title"], item["year"], now),
            )
            added_at = now
            created = True
    saved = {
        "kind": item["kind"],
        "title": item["title"] if created or item["title"] else (existing[0] or ""),
        "year": item["year"] if item["year"] is not None else (None if created else existing[1]),
        "added_at": added_at,
        "created": created,
    }
    if item["kind"] == "movie":
        saved["tmdb"] = item["ext_id"]
    else:
        saved["tvdb"] = item["ext_id"]
    return saved


def remove_item(state, profile_id, item):
    with state.lock, state.db:
        cur = state.db.execute(
            "DELETE FROM native_watchlist WHERE profile=? AND kind=? AND ext_id=?",
            (profile_id, item["kind"], item["ext_id"]),
        )
        removed = cur.rowcount > 0
    return {"ok": True, "removed": removed}


def export_list(state, profile):
    return {
        "product": "watchlist-sync",
        "kind": EXPORT_KIND,
        "version": EXPORT_VERSION,
        "profile": profile["id"],
        "items": list_items(state, profile["id"]),
    }


def restore_list(state, profile_id, body):
    """Add missing titles from an export. Existing rows stay; nothing is deleted."""
    if not isinstance(body, dict):
        raise WatchlistError(400, "expected a JSON object")
    items = body.get("items")
    if items is None and isinstance(body.get("watchlist"), dict):
        items = body["watchlist"].get("items")
    if not isinstance(items, list):
        raise WatchlistError(400, "items list needed")
    if len(items) > IMPORT_MAX:
        raise WatchlistError(400, "too many items")
    parsed, invalid, dupes = [], 0, 0
    seen = set()
    for raw in items:
        try:
            item = parse_item(raw)
        except WatchlistError:
            invalid += 1
            continue
        key = (item["kind"], item["ext_id"])
        if key in seen:
            dupes += 1
            continue
        seen.add(key)
        stamp = raw.get("added_at")
        item["added_at"] = stamp if type(stamp) is int and 0 < stamp <= int(time.time()) else int(time.time())
        parsed.append(item)
    added = 0
    with state.lock, state.db:
        for item in parsed:
            cur = state.db.execute(
                "INSERT OR IGNORE INTO native_watchlist (profile, kind, ext_id, title, year, added_at) "
                "VALUES (?,?,?,?,?,?)",
                (profile_id, item["kind"], item["ext_id"], item["title"], item["year"], item["added_at"]),
            )
            if cur.rowcount:
                added += 1
    skipped = (len(parsed) - added) + dupes
    return {
        "ok": True,
        "added": added,
        "skipped": skipped,
        "invalid": invalid,
        "items": list_items(state, profile_id),
    }


def import_plex_token():
    """One-time import credential. Never stored, logged, or sent to the dashboard."""
    token = (os.environ.get("ORAMA_IMPORT_PLEX_TOKEN") or "").strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9._~-]{8,128}", token):
        return ""
    return token


def plex_sync_configured(plex_token):
    return bool(str(plex_token or "").strip())


def import_status(profile, plex_token):
    token_set = bool(import_plex_token())
    sync_on = plex_sync_configured(plex_token)
    admin = bool(profile and profile.get("admin"))
    available = bool(admin and token_set and not sync_on)
    reason = ""
    if not admin:
        reason = "Only a Jellyfin administrator can import a Plex watchlist"
    elif sync_on:
        reason = "Turn off Plex watchlist sync before importing. Import is blocked while Plex sync is configured."
    elif not token_set:
        reason = "Set ORAMA_IMPORT_PLEX_TOKEN on the server to import a Plex watchlist"
    return {
        "available": available,
        "admin": admin,
        "import_token_set": token_set,
        "plex_sync_configured": sync_on,
        "reason": reason,
    }


def require_import(profile, plex_token):
    status = import_status(profile, plex_token)
    if not status["admin"]:
        raise WatchlistError(403, status["reason"])
    if status["plex_sync_configured"]:
        raise WatchlistError(409, status["reason"])
    if not status["import_token_set"]:
        raise WatchlistError(503, status["reason"])
    return status


def _existing_keys(state, profile_id):
    with state.lock:
        rows = state.db.execute(
            "SELECT kind, ext_id FROM native_watchlist WHERE profile=?",
            (profile_id,),
        ).fetchall()
    return {(row[0], row[1]) for row in rows}


def _insert_saved(state, profile_id, item):
    """Insert a new saved title. Existing rows keep their title, year, and added_at."""
    now = int(time.time())
    with state.lock, state.db:
        cur = state.db.execute(
            "INSERT OR IGNORE INTO native_watchlist (profile, kind, ext_id, title, year, added_at) "
            "VALUES (?,?,?,?,?,?)",
            (profile_id, item["kind"], item["ext_id"], item["title"], item["year"], now),
        )
        return cur.rowcount > 0


def import_plex_watchlist(state, profile_id, plex):
    """Save Plex owner watchlist titles into one native list. No Arr, cleanup, or other profiles."""
    added = skipped = unmatched = errors = 0
    seen = set()
    truncated = False
    pending = 0
    existing = _existing_keys(state, profile_id)
    try:
        rows = plex.own_watchlist()
        for rk, title, typ in rows:
            kind = "movie" if typ == "movie" else "show" if typ == "show" else ""
            if not kind or not rk or rk in seen:
                skipped += 1
                continue
            seen.add(rk)
            try:
                guids = plex.guids(rk) or {}
            except Exception:
                errors += 1
                pending += 1
                if pending >= IMPORT_PLEX_MAX:
                    truncated = True
                    break
                continue
            raw_id = guids.get("tmdb") if kind == "movie" else guids.get("tvdb")
            try:
                ext_id = int(raw_id)
            except (TypeError, ValueError):
                unmatched += 1
                pending += 1
                if pending >= IMPORT_PLEX_MAX:
                    truncated = True
                    break
                continue
            if ext_id <= 0 or ext_id > ID_MAX:
                unmatched += 1
                pending += 1
                if pending >= IMPORT_PLEX_MAX:
                    truncated = True
                    break
                continue
            key = (kind, ext_id)
            if key in existing:
                skipped += 1
                continue
            pending += 1
            if pending > IMPORT_PLEX_MAX:
                truncated = True
                break
            item = {
                "kind": kind,
                "ext_id": ext_id,
                "title": str(title or "").strip()[:TITLE_MAX],
                "year": None,
            }
            if _insert_saved(state, profile_id, item):
                added += 1
                existing.add(key)
            else:
                skipped += 1
    except WatchlistError:
        raise
    except Exception:
        if not seen and added == 0 and skipped == 0 and unmatched == 0:
            raise WatchlistError(502, "Could not read the Plex watchlist") from None
        errors += 1
    return {
        "ok": True,
        "added": added,
        "skipped": skipped,
        "unmatched": unmatched,
        "errors": errors,
        "truncated": truncated,
        "items": list_items(state, profile_id),
    }


def greek_language(value):
    """True for installed Greek tracks. Jellyfin 12.4 uses ell and 'Greek, Modern (1453-)'."""
    text = str(value or "").strip().lower()
    if not text:
        return False
    if text in ("el", "ell", "gre", "greek", "el-gr", "ell-gr", "gre-gr"):
        return True
    if text.startswith("greek"):
        return True
    if "ελλην" in text:
        return True
    return False


def _safe_version_label(source, index):
    container = str((source or {}).get("Container") or "").split(",")[0].strip()
    if container and re.fullmatch(r"[A-Za-z0-9._-]{1,16}", container):
        return f"Version {index} ({container})"
    return f"Version {index}"


def classify_greek_versions(item):
    """Per installed MediaSource: full Greek dialogue, forced only, none, or unknown."""
    if not isinstance(item, dict):
        return [{"index": 1, "label": "Version 1", "greek": "unknown"}]
    sources = item.get("MediaSources")
    if not isinstance(sources, list) or not sources:
        streams = item.get("MediaStreams")
        if not isinstance(streams, list):
            return [{"index": 1, "label": "Version 1", "greek": "unknown"}]
        sources = [{"MediaStreams": streams, "Container": item.get("Container")}]
    multi = len(sources) > 1
    out = []
    for i, source in enumerate(sources[:VERSION_MAX], start=1):
        if not isinstance(source, dict):
            out.append({"index": i, "label": f"Version {i}", "greek": "unknown"})
            continue
        streams = source.get("MediaStreams")
        # A missing per-version stream list is unknown. Top-level streams are
        # only usable when this title has a single installed version.
        if streams is None and not multi:
            streams = item.get("MediaStreams")
        label = _safe_version_label(source, i)
        out.append({"index": i, "label": label, "greek": _greek_from_streams(streams)})
    return out or [{"index": 1, "label": "Version 1", "greek": "unknown"}]


def _greek_from_streams(streams):
    if not isinstance(streams, list):
        return "unknown"
    if not streams:
        return "unknown"
    subs = [s for s in streams if isinstance(s, dict) and str(s.get("Type") or "") == "Subtitle"]
    if not subs:
        # Streams were present (video/audio) and none are subtitles.
        if any(isinstance(s, dict) and s.get("Type") for s in streams):
            return "none"
        return "unknown"
    full = forced = False
    missing_lang = False
    for sub in subs:
        lang = sub.get("Language")
        if lang in (None, ""):
            missing_lang = True
            continue
        if not greek_language(lang):
            continue
        if sub.get("IsForced") is True:
            forced = True
        else:
            full = True
    if full:
        return "full"
    if missing_lang:
        return "unknown"
    if forced:
        return "forced"
    return "none"


def _provider_id(item, key):
    ids = item.get("ProviderIds") if isinstance(item, dict) else None
    if not isinstance(ids, dict):
        return ""
    for name, value in ids.items():
        if str(name).lower() == key.lower():
            return str(value or "").strip()
    return ""


def _jellyfin_items(token, user_id, params, version, fields=None):
    query = {"UserId": user_id}
    if fields:
        query["Fields"] = fields
    query.update(params)
    data = jellyfin_call(
        "GET", "/Items", token=token, params=query, version=version,
        timeout=JELLYFIN_ITEM_TIMEOUT, max_body=JELLYFIN_ITEM_MAX_BODY,
    )
    rows = data.get("Items") if isinstance(data, dict) else None
    total = data.get("TotalRecordCount") if isinstance(data, dict) else None
    return (rows if isinstance(rows, list) else []), total


def _scan_library(token, user_id, include, version):
    """Paginated ProviderIds scan. Jellyfin 12.4 ignores AnyProviderIdEquals."""
    start = 0
    found = []
    total = None
    while start < LIBRARY_SCAN_MAX:
        rows, page_total = _jellyfin_items(token, user_id, {
            "Recursive": "true",
            "IncludeItemTypes": include,
            "StartIndex": start,
            "Limit": LIBRARY_PAGE,
            "Fields": "ProviderIds",
            "SortBy": "SortName",
            "EnableImages": "false",
            "EnableUserData": "false",
            "EnableTotalRecordCount": "true",
        }, version, fields=None)
        if page_total is not None:
            try:
                total = int(page_total)
            except (TypeError, ValueError):
                total = None
        if not rows:
            break
        found.extend(row for row in rows if isinstance(row, dict))
        start += len(rows)
        if total is not None and start >= total:
            break
        if len(rows) < LIBRARY_PAGE:
            break
    return found


def fetch_item_details(token, user_id, item_id, version="3.0.0-alpha.2"):
    rows, _ = _jellyfin_items(token, user_id, {
        "Ids": item_id,
        "Limit": 1,
        "EnableImages": "false",
    }, version, fields="MediaSources,ProviderIds,MediaStreams")
    for row in rows:
        if isinstance(row, dict) and str(row.get("Id") or "") == str(item_id):
            return row
    return rows[0] if rows and isinstance(rows[0], dict) else None


def find_library_title(token, user_id, kind, ext_id, version="3.0.0-alpha.2"):
    include = "Movie" if kind == "movie" else "Series"
    key = "Tmdb" if kind == "movie" else "Tvdb"
    match_id = None
    for row in _scan_library(token, user_id, include, version):
        if _provider_id(row, key) == str(ext_id) and row.get("Id"):
            match_id = str(row["Id"])
            break
    if not match_id:
        return None
    return fetch_item_details(token, user_id, match_id, version)


def _episode_rows(token, user_id, series_id, version):
    rows, _ = _jellyfin_items(token, user_id, {
        "ParentId": series_id,
        "Recursive": "true",
        "IncludeItemTypes": "Episode",
        "SortBy": "ParentIndexNumber,IndexNumber",
        "SortOrder": "Ascending",
        "Limit": EPISODE_MAX,
        "EnableImages": "false",
        "EnableUserData": "false",
    }, version, fields=None)
    out = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("Id"):
            continue
        series = str(row.get("SeriesId") or row.get("ParentId") or "")
        if series and series != str(series_id):
            continue
        try:
            season_n = int(row.get("ParentIndexNumber"))
            episode_n = int(row.get("IndexNumber"))
        except (TypeError, ValueError):
            continue
        if season_n < 0 or episode_n <= 0:
            continue
        out.append(row)
        if len(out) >= EPISODE_MAX:
            break
    return out


def list_library_episodes(token, user_id, series_id, version="3.0.0-alpha.2"):
    out = []
    for row in _episode_rows(token, user_id, series_id, version):
        out.append({
            "id": str(row["Id"])[:80],
            "season": int(row.get("ParentIndexNumber")),
            "episode": int(row.get("IndexNumber")),
            "title": str(row.get("Name") or "")[:TITLE_MAX],
        })
    return out


def parse_subtitle_query(qs):
    def one(name, default=""):
        values = qs.get(name) if isinstance(qs, dict) else None
        if isinstance(values, list):
            return (values[0] if values else default) or default
        return default

    kind = one("kind")
    if kind not in ("movie", "show", "episode"):
        raise WatchlistError(400, "kind must be movie, show, or episode")
    if kind == "movie":
        raw_id = one("tmdb")
        key = "tmdb"
    else:
        raw_id = one("tvdb")
        key = "tvdb"
    ext_id = int(raw_id) if re.fullmatch(r"[0-9]{1,10}", str(raw_id)) else 0
    if ext_id <= 0 or ext_id > ID_MAX:
        raise WatchlistError(400, "TMDB (movie) or TVDB (show) id needed")
    season = episode = None
    if kind in ("show", "episode") and (one("season") or one("episode") or kind == "episode"):
        try:
            season = int(one("season"))
            episode = int(one("episode"))
        except (TypeError, ValueError):
            raise WatchlistError(400, "season and episode needed") from None
        if season < 0 or episode <= 0 or season > 999 or episode > 9999:
            raise WatchlistError(400, "season and episode needed")
        kind = "episode"
    return {"kind": kind, "ext_id": ext_id, key: ext_id, "season": season, "episode": episode}


def greek_availability(token, profile, query, version="3.0.0-alpha.2"):
    """On-demand Greek subtitle availability from installed Jellyfin streams only."""
    user_id = profile["user_id"]
    kind = query["kind"]
    if kind == "movie":
        item = find_library_title(token, user_id, "movie", query["ext_id"], version)
        if not item:
            return {"ok": True, "found": False, "kind": "movie", "tmdb": query["ext_id"],
                    "versions": [], "greek": "unknown"}
        versions = classify_greek_versions(item)
        return {"ok": True, "found": True, "kind": "movie", "tmdb": query["ext_id"],
                "title": str(item.get("Name") or "")[:TITLE_MAX], "versions": versions}

    series = find_library_title(token, user_id, "show", query["ext_id"], version)
    if not series:
        payload = {"ok": True, "found": False, "kind": kind, "tvdb": query["ext_id"],
                   "versions": [], "greek": "unknown"}
        if kind == "show":
            payload["episodes"] = []
        return payload
    series_id = str(series.get("Id"))
    if kind == "show":
        return {
            "ok": True, "found": True, "kind": "show", "tvdb": query["ext_id"],
            "title": str(series.get("Name") or "")[:TITLE_MAX],
            "episodes": list_library_episodes(token, user_id, series_id, version),
        }

    match = None
    for row in _episode_rows(token, user_id, series_id, version):
        try:
            if int(row.get("ParentIndexNumber")) == query["season"] and int(row.get("IndexNumber")) == query["episode"]:
                match = row
                break
        except (TypeError, ValueError):
            continue
    if not match:
        return {"ok": True, "found": False, "kind": "episode", "tvdb": query["ext_id"],
                "season": query["season"], "episode": query["episode"],
                "versions": [], "greek": "unknown"}
    details = fetch_item_details(token, user_id, str(match.get("Id")), version) or match
    versions = classify_greek_versions(details)
    return {
        "ok": True, "found": True, "kind": "episode", "tvdb": query["ext_id"],
        "season": query["season"], "episode": query["episode"],
        "title": str(match.get("Name") or "")[:TITLE_MAX],
        "versions": versions,
    }

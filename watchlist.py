"""Per-profile native watchlist for Jellyfin.

Jellyfin sessions are verified against the admin-configured JELLYFIN_URL.
The profile key is the verified server id plus user id, never a display name.
Save and remove only touch this list. An explicit request is a separate call.
"""
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

log = logging.getLogger("orama-server")

JELLYFIN_TIMEOUT = 5
JELLYFIN_MAX_BODY = 256 * 1024
TOKEN_MAX = 256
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
            return value[:TOKEN_MAX]
    auth = headers.get("Authorization") or ""
    if auth.lower().startswith("mediabrowser "):
        match = re.search(r'Token="([^"]{1,256})"', auth, re.I)
        if match:
            return match.group(1)
    return ""


def _auth_header(token=None, version="3.0.0-alpha.1"):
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


def jellyfin_call(method, path, *, token=None, body=None, version="3.0.0-alpha.1"):
    """Call the configured Jellyfin server. No redirects, bounded, no credential logs."""
    base = jellyfin_base()
    if not base:
        raise WatchlistError(503, "Jellyfin is not configured")
    url = base + path
    headers = {
        "Accept": "application/json",
        "X-Emby-Authorization": _auth_header(token, version),
        "User-Agent": "Orama Server",
    }
    data = None
    if token:
        headers["X-Emby-Token"] = token
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _opener.open(req, timeout=JELLYFIN_TIMEOUT) as resp:
            if getattr(resp, "status", 200) >= 400:
                raise WatchlistError(502, "Jellyfin request failed")
            raw = _read_bounded(resp)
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
    }


def _is_restricted(policy):
    if policy.get("MaxParentalRating") not in (None, ""):
        return True
    tags = policy.get("BlockedTags")
    if isinstance(tags, list) and any(str(t).strip() for t in tags):
        return True
    blocked = policy.get("BlockUnratedItems")
    if isinstance(blocked, list) and blocked:
        return True
    if policy.get("EnableAllFolders") is False:
        return True
    return False


def verify_session(token, version="3.0.0-alpha.1"):
    token = (token or "").strip()
    if not token or len(token) > TOKEN_MAX:
        raise WatchlistError(401, "Jellyfin session required")
    user = jellyfin_call("GET", "/Users/Me", token=token, version=version)
    return profile_from_user(user)


def login(username, password, version="3.0.0-alpha.1"):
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
    if not token or len(token) > TOKEN_MAX:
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
    }


def require_feature(ui_password):
    if not ui_password:
        raise WatchlistError(403, "Set a Watchlist Sync password to use the Jellyfin watchlist")
    if not jellyfin_base():
        raise WatchlistError(503, "Jellyfin is not configured")


def parse_item(body, *, require_kind=True):
    if not isinstance(body, dict):
        raise WatchlistError(400, "expected a JSON object")
    kind = body.get("kind")
    if require_kind and kind not in ("movie", "show"):
        raise WatchlistError(400, "kind must be movie or show")
    if kind not in ("movie", "show"):
        raise WatchlistError(400, "kind must be movie or show")
    key = "tmdb" if kind == "movie" else "tvdb"
    try:
        ext_id = int(body.get(key) or 0)
    except (TypeError, ValueError):
        ext_id = 0
    if ext_id <= 0 or ext_id > ID_MAX:
        raise WatchlistError(400, "TMDB (movie) or TVDB (show) id needed")
    title = str(body.get("title") or "").strip()[:TITLE_MAX]
    year = body.get("year")
    if year in (None, ""):
        year = None
    else:
        try:
            year = int(year)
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
        parsed.append(item)
    now = int(time.time())
    added = 0
    with state.lock, state.db:
        for item in parsed:
            cur = state.db.execute(
                "INSERT OR IGNORE INTO native_watchlist (profile, kind, ext_id, title, year, added_at) "
                "VALUES (?,?,?,?,?,?)",
                (profile_id, item["kind"], item["ext_id"], item["title"], item["year"], now),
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


def session_payload(profile):
    return {"ok": True, "profile": _public_profile(profile), "items": None}

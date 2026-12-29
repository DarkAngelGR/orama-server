"""Read-only host and service status for the dashboard Overview.

Service checks are plain HTTP: any response counts as up. Bodies and API keys
never leave this module. Host figures come from /proc and shutil.
"""
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

CACHE_S = 30
TIMEOUT_S = 3
MAX_EXTRA = 16
MAX_PROBES = 64
NAME_MAX = 40
URL_MAX = 200

_lock = threading.Lock()
_compute = threading.Lock()  # one refresh at a time
_cache = None
_generation = 0  # bumped on reset so a refresh already running is not cached
_plex = {"key": None}
_probing = {}  # url -> (thread, result), so a URL has one probe in flight and a hung one is never stacked


def reset_cache():
    global _cache, _generation
    with _lock:
        _cache = None
        _generation += 1


def cached(now=None):
    now = time.time() if now is None else now
    with _lock:
        hit = _cache
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
    return None


def generation():
    with _lock:
        return _generation


def plex_address(discover, key):
    """Plex discovery can retry plex.tv for minutes, so wait TIMEOUT_S and let it finish behind.

    Each sign-in token gets its own result, so a slow lookup cannot answer for another account.
    """
    global _plex
    with _lock:
        if _plex["key"] != key:
            _plex = {"key": key, "url": None, "thread": None}
        entry = _plex
        thread = entry["thread"]
        if not (thread and thread.is_alive()):
            def run():
                try:
                    entry["url"] = discover()
                except Exception:
                    entry["url"] = None
            thread = entry["thread"] = threading.Thread(target=run, daemon=True)
            thread.start()
    thread.join(TIMEOUT_S)
    return entry["url"]


def url_embeds_credentials(url):
    text = str(url or "").strip()
    if not text:
        return False
    try:
        parts = urlparse(text)
    except ValueError:
        return False
    return bool(parts.username or parts.password)


def normalize_status_url(url):
    text = str(url or "").strip().rstrip("/")
    if not text:
        raise ValueError("Each extra service needs an http or https URL")
    if len(text) > URL_MAX:
        raise ValueError("Service URLs must be 200 characters or fewer")
    try:
        parts = urlparse(text)
    except ValueError:
        raise ValueError("Each extra service URL must be http or https")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Each extra service URL must be http or https")
    if parts.username or parts.password or url_embeds_credentials(text):
        raise ValueError("URLs must not include a username or password")
    return text


def parse_extra_services(text, strict=True):
    """Parse the Settings textarea: one `Name|http://host:port` per line."""
    rows = []
    seen = set()
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            name, url = (part.strip() for part in (line.split("|", 1) + [""])[:2])
            if not name or not url:
                raise ValueError("Each extra service must be Name|http://host:port")
            if len(name) > NAME_MAX:
                raise ValueError("Service names must be 40 characters or fewer")
            if name.lower() in seen:
                raise ValueError("Each extra service name must be unique")
            url = normalize_status_url(url)
            if len(rows) >= MAX_EXTRA:
                raise ValueError("At most 16 extra services")
        except ValueError:
            if strict:
                raise
            continue
        seen.add(name.lower())
        rows.append({"name": name, "url": url})
    return rows


def disk_paths(data_dir):
    raw = os.environ.get("STATUS_DISKS", "")
    paths = [p.strip() for p in str(raw).split(",") if p.strip()]
    return paths or [data_dir]


def read_cpu_load():
    try:
        with open("/proc/loadavg", encoding="utf-8") as f:
            parts = f.read().split()
        load = [round(float(parts[i]), 2) for i in range(3)]
        return {"load": load}
    except (OSError, ValueError, IndexError):
        return {"load": None, "error": "CPU load is unavailable"}


def _meminfo_kb():
    info = {}
    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            bits = rest.split()
            if not bits:
                continue
            info[key] = int(bits[0])
    return info


def read_memory():
    try:
        info = _meminfo_kb()
        total = info["MemTotal"] * 1024
        if "MemAvailable" in info:
            avail = info["MemAvailable"] * 1024
        else:
            avail = (info.get("MemFree", 0) + info.get("Buffers", 0) + info.get("Cached", 0)) * 1024
        used = max(0, total - avail)
        return {"used": used, "total": total}
    except (OSError, ValueError, KeyError):
        return {"used": None, "total": None, "error": "Memory is unavailable"}


def read_disks(paths):
    disks = []
    for path in paths:
        row = {"path": path}
        try:
            usage = shutil.disk_usage(path)
            row["free"] = int(usage.free)
            row["total"] = int(usage.total)
        except OSError:
            row["error"] = "not mounted"
        disks.append(row)
    return disks


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def probe_http(url):
    """GET url. Any HTTP status is up. Do not follow redirects or keep the body."""
    # urllib also opens file: and ftp: URLs, and the built-in service URLs are not validated.
    if not str(url).lower().startswith(("http://", "https://")):
        return {"up": False, "latency_ms": None}
    started = time.perf_counter()
    req = urllib.request.Request(url, method="GET")
    try:
        resp = _OPENER.open(req, timeout=TIMEOUT_S)
        try:
            resp.close()
        except Exception:
            pass
    except urllib.error.HTTPError as err:
        # 3xx/4xx/5xx still mean the service answered. Close without reading the body.
        try:
            err.close()
        except Exception:
            pass
    except Exception:
        return {"up": False, "latency_ms": None}
    latency = int((time.perf_counter() - started) * 1000)
    return {"up": True, "latency_ms": latency}


def configured_targets(settings, plex_url=None, plex_configured=False):
    targets = []
    if plex_configured:
        targets.append({"name": "Plex", "url": (plex_url or "").rstrip("/")})
    for name, key in (("Sonarr", "sonarr_url"), ("Radarr", "radarr_url"), ("Bazarr", "bazarr_url")):
        url = str(settings.get(key) or "").strip().rstrip("/")
        if url:
            targets.append({"name": name, "url": url})
    targets.extend(parse_extra_services(settings.get("status_services"), strict=False))
    return targets


def _start_probe(url):
    with _lock:
        hit = _probing.get(url)
        if hit and hit[0].is_alive():
            return hit
        for old, (thread, _) in list(_probing.items()):
            if not thread.is_alive():
                del _probing[old]
        result = {}
        if len(_probing) >= MAX_PROBES:  # hung lookups for URLs since changed: stop adding threads
            return threading.Thread(), result

        def run():
            try:
                result.update(probe_http(url))
            except Exception:
                pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        _probing[url] = (thread, result)
        return thread, result


def probe_targets(targets):
    """Probe in parallel with one overall deadline: a DNS lookup ignores the socket timeout."""
    probes = [_start_probe(t["url"]) if t.get("url") else None for t in targets]
    deadline = time.monotonic() + TIMEOUT_S + 1
    for probe in probes:
        if probe and probe[0].is_alive():
            probe[0].join(max(0, deadline - time.monotonic()))
    return [{"name": t["name"], "up": bool(p and p[1].get("up")),
             "latency_ms": p[1].get("latency_ms") if p else None}
            for t, p in zip(targets, probes)]


def first_up(urls, fallback=None):
    """Plex lists Docker bridge addresses as local too: take one as soon as it answers."""
    probes = [_start_probe(u) for u in urls]
    # Outlast a single probe: plex_address keeps an answer that comes after its own wait.
    deadline = time.monotonic() + TIMEOUT_S + 1
    while True:
        running = any(thread.is_alive() for thread, _ in probes)
        for url, (_, result) in zip(urls, probes):
            if result.get("up"):
                return url
        if not running or time.monotonic() >= deadline:
            return fallback or (urls[0] if urls else None)
        time.sleep(0.02)


def snapshot(settings, data_dir, plex_url=None, plex_configured=False, now=None, gen=None):
    """Cached Overview payload. Never includes response bodies or API keys."""
    global _cache
    now = time.time() if now is None else now
    gen = generation() if gen is None else gen
    with _compute:
        hit = cached(now)
        if hit is not None:
            return hit
        body = {
            "cpu": read_cpu_load(),
            "memory": read_memory(),
            "disks": read_disks(disk_paths(data_dir)),
            "services": probe_targets(configured_targets(settings, plex_url, plex_configured)),
        }
        with _lock:
            if gen == _generation:
                _cache = (now, body)
    return body

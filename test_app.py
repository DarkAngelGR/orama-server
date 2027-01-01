import json, os, re, tempfile, time
import urllib.parse
import requests
import app
app.AUTH_FAIL_LIMIT = 10_000  # the suite shares 127.0.0.1; the throttle test restores the real cap
import watchlist
import discovery
import household
import companion
import manage
import lists
import avail
import approvals
import status
import ready
import updater

def ui_source():
    chunks = []
    for name in ("ui.html", "ui.js", "ui.css"):
        with open(os.path.join(app.HERE, name), encoding="utf-8") as f:
            chunks.append(f.read())
    return "\n".join(chunks)

calls = []
pin_polls = []


class Resp:
    def __init__(self, code=200, body=None, content=None):
        self.status_code, self._b, self.headers = code, body, {}
        self.content = content or json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        return self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.HTTPError(str(self.status_code))
            err.response = self
            raise err


USERS_XML = b'<MediaContainer><User id="1" title="Maria" username="maria"/><User id="2" title="nikos" username="nikos"/></MediaContainer>'
META = {"101": ["tvdb://81189", "tmdb://1396"], "102": ["tmdb://27205", "imdb://tt1375666"],
        "201": ["tvdb://305288"], "202": ["tvdb://81189"], "203": ["tvdb://999"],
        "104": ["tvdb://424536"], "105": ["tvdb://371028"]}
owner_watchlist = [{"ratingKey": "101", "title": "Breaking Bad", "type": "show"},
                   {"ratingKey": "102", "title": "Inception", "type": "movie"}]
LOOKUP_EXTRA = {424536: {"genres": ["Anime", "Animation", "Fantasy"], "originalLanguage": {"name": "Japanese"}},
                371028: {"genres": ["Animation", "Action"], "originalLanguage": {"name": "English"}}}
sonarr_series, radarr_movies = [{"id": 1, "tvdbId": 999, "tags": []}], []
tags = {}


def fake(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
    m = re.search(r"/api/v3/(series|movie)/(\d+)$", url)
    if m and method in ("DELETE", "PUT"):
        coll = sonarr_series if m.group(1) == "series" else radarr_movies
        calls.append((method, url, params, json))
        idx = next(i for i, x in enumerate(coll) if x["id"] == int(m.group(2)))
        if method == "DELETE":
            assert params.get("deleteFiles") == "true"
            coll.pop(idx)
        else:
            coll[idx] = json
        return Resp(200, {})
    calls.append((method, url, params, json))
    if url.endswith("/ping"):
        return Resp(body={"status": "OK"})
    if url.endswith("/api/v2/pins") and method == "POST":
        return Resp(body={"id": 4242, "code": "abcd"})
    if "/api/v2/pins/4242" in url:
        pin_polls.append(1)
        return Resp(body={"authToken": "tok-from-pin" if len(pin_polls) > 1 else None})
    if url.endswith("/system/status"):
        if "6767" in url:
            return Resp(body={"data": {"bazarr_version": "1.5.3"}})
        return Resp(body={"version": "4.0.15"})
    if "plex.tv/api/v2/user" in url:
        return Resp(body={"username": "aggelos"})
    if "api/v2/ping" in url:
        return Resp(body={})
    if "watchlist/all" in url:
        return Resp(body={"MediaContainer": {"totalSize": len(owner_watchlist), "Metadata": owner_watchlist}})
    if "community.plex.tv" in url:
        if "allFriendsV2" in json["query"]:
            return Resp(body={"data": {"allFriendsV2": [
                {"user": {"id": "u-maria", "username": "maria"}},
                {"user": {"id": "u-nikos", "username": "nikos"}},
                {"user": {"id": "u-rando", "username": "rando"}}]}})
        uid = json["variables"]["uuid"]
        if uid == "u-nikos":
            return Resp(body={"errors": [{"message": "private"}]})
        if uid == "u-rando":
            raise AssertionError("non-server friend should be skipped")
        if "after" not in json["variables"]:
            return Resp(body={"data": {"user": {"watchlist": {
                "nodes": [{"id": "201", "title": "Stranger Things", "type": "SHOW"},
                          {"id": "202", "title": "Breaking Bad", "type": "SHOW"}],
                "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}}})
        return Resp(body={"data": {"user": {"watchlist": {
            "nodes": [{"id": "203", "title": "Already There", "type": "SHOW"}],
            "pageInfo": {"hasNextPage": False, "endCursor": None}}}}})
    if url.endswith("/api/users"):
        return Resp(content=USERS_XML)
    m = re.search(r"/library/metadata/(\d+)", url)
    if m:
        return Resp(body={"MediaContainer": {"Metadata": [{"Guid": [{"id": g} for g in META[m.group(1)]]}]}})
    if "/api/system/tasks" in url:
        return Resp(204, {})
    # *arr
    if url.endswith("/qualityprofile"):
        return Resp(body=[{"id": 1, "name": "Any"}, {"id": 4, "name": "HD-1080p"}, {"id": 7, "name": "Anime"}])
    if url.endswith("/rootfolder"):
        return Resp(body=[{"path": "/tv/"}, {"path": "/anime/"}] if ":8989" in url else [{"path": "/movies"}])
    if url.endswith("/languageprofile"):
        return Resp(404, {})
    if url.endswith("/tag"):
        if method == "POST":
            tags[json["label"]] = len(tags) + 1
            return Resp(body={"id": tags[json["label"]], "label": json["label"]})
        return Resp(body=[{"id": i, "label": l} for l, i in tags.items()])
    if url.endswith("/series") and method == "GET":
        if params and "tvdbId" in params:
            want = params["tvdbId"]
            return Resp(body=[x for x in sonarr_series if str(x.get("tvdbId")) == str(want)])
        return Resp(body=sonarr_series)
    if url.endswith("/series/lookup"):
        term = (params or {}).get("term", "")
        if ":" in term:
            tid = int(term.split(":")[1])
            return Resp(body=[{"title": f"show{tid}", "tvdbId": tid, "seasons": [], **LOOKUP_EXTRA.get(tid, {})}])
        return Resp(body=[])
    if url.endswith("/series") and method == "POST":
        sonarr_series.append({"id": len(sonarr_series) + 100, "tvdbId": json["tvdbId"], "tags": json["tags"], "title": json["title"]})
        return Resp(201, json)
    if url.endswith("/movie") and method == "GET":
        if params and "tmdbId" in params:
            want = params["tmdbId"]
            return Resp(body=[x for x in radarr_movies if str(x.get("tmdbId")) == str(want)])
        return Resp(body=radarr_movies)
    if url.endswith("/movie/lookup"):
        return Resp(body=[])
    if "/movie/lookup/tmdb" in url:
        return Resp(body={"title": "Inception", "tmdbId": params["tmdbId"]})
    if url.endswith("/movie") and method == "POST":
        radarr_movies.append({"id": len(radarr_movies) + 200, "tmdbId": json["tmdbId"], "tags": json["tags"]})
        return Resp(201, json)
    raise AssertionError(f"unexpected {method} {url}")


requests.Session.request = fake
requests.post = lambda url, **kw: fake(None, "POST", url, **kw)
requests.get = lambda url, **kw: fake(None, "GET", url, **kw)

d = tempfile.mkdtemp()
os.environ.update({
    "DATA_DIR": d, "DRY_RUN": "false",
    "SONARR_URL": "http://localhost:8989", "SONARR_API_KEY": "k", "SONARR_QUALITY_PROFILE": "hd-1080p",
    "RADARR_URL": "http://localhost:7878", "RADARR_API_KEY": "k",
    "BAZARR_URL": "http://localhost:6767", "BAZARR_API_KEY": "k",
})
s = app.Syncer(d)

# --- web API: sign-in flow + settings
import threading, urllib.request, urllib.error
from http.server import ThreadingHTTPServer
srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, ""))
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"
def call(path, body=None):
    req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"{}")

assert urllib.request.urlopen(base + "/").read().startswith(b"<!doctype html>")
skipped = s.run_once()
assert "Sign in with Plex" in skipped["skipped"], skipped
assert "Sign in" in call("/api/status")["problem"]
pin = call("/api/plex/pin", {})
assert pin["id"] == 4242 and "clientID=" in pin["url"] and "code=abcd" in pin["url"]
assert call(f"/api/plex/pin/{pin['id']}", {}) == {"done": False}
done = call(f"/api/plex/pin/{pin['id']}", {})
assert done["done"] and done["account"]["username"] == "aggelos"
assert s.settings.all()["plex_token"] == "tok-from-pin"
pub = call("/api/settings")
assert "plex_token" not in pub and pub["plex_token_set"] and pub["sonarr_api_key_set"]
assert "sonarr_api_key" not in json.dumps(pub).replace("sonarr_api_key_set", "")
# blank api key in form keeps the saved one; profile saved by name
call("/api/settings", {"sonarr_api_key": "", "sonarr_quality_profile": "HD-1080p", "plex_token": "evil"})
assert s.settings.all()["sonarr_api_key"] == "k" and s.settings.all()["plex_token"] == "tok-from-pin"
t1 = call("/api/test/sonarr", {"url": "", "api_key": ""})
assert t1["ok"] and t1["version"] == "4.0.15" and t1["roots"] == ["/tv/", "/anime/"], t1
assert call("/api/test/bazarr", {})["version"] == "1.5.3"

r1 = s.run_once()
print("cycle 1:", json.dumps(r1, indent=1))

posts = [c for c in calls if c[0] == "POST" and c[1].endswith(("/series", "/movie"))]
bb = next(c[3] for c in posts if c[3].get("tvdbId") == 81189)
assert bb["qualityProfileId"] == 4 and bb["rootFolderPath"] == "/tv/"
assert len(bb["tags"]) == 2, bb["tags"]  # requested by owner + maria
assert bb["addOptions"]["searchForMissingEpisodes"] is True
assert r1["shows"] == 3 and r1["movies"] == 1
assert sorted(r1["added_series"]) == ["Breaking Bad", "Stranger Things"]
assert r1["added_movies"] == ["Inception"]
assert any(c[2] == {"taskid": "update_series"} for c in calls)
assert any(c[2] == {"taskid": "update_movies"} for c in calls)

calls.clear()
r2 = s.run_once()
assert not r2["added_series"] and not r2["added_movies"] and not r2["errors"]
assert not any("/library/metadata/" in c[1] for c in calls), "guids should be cached"
assert not any("system/tasks" in c[1] for c in calls)
st = call("/api/status")
assert {u["name"]: u["status"] for u in st["users"]} == {"aggelos": "ok", "maria": "ok", "nikos": "private"}, st["users"]
# --- exclude maria: Stranger Things only she wanted -> deleted; Breaking Bad shared with owner -> kept, untagged
import time as _t
def wait_action():
    for _ in range(100):
        a = call("/api/status")["action"]
        if a and a["state"] == "done":
            return a
        _t.sleep(0.05)
    raise AssertionError("exclusion never finished")

plan = call("/api/users/maria/plan")
assert [x["title"] for x in plan["delete"]] == ["Stranger Things"], plan
assert [(x["title"], x["others"]) for x in plan["keep"]] == [("Breaking Bad", ["aggelos"])], plan
assert all(x["title"] != "Already There" for x in plan["delete"] + plan["keep"])  # never ours to delete
calls.clear()
call("/api/users/maria/exclude", {"delete": True})
act = wait_action()
assert act["deleted"] == ["Stranger Things"] and act["untagged"] == ["Breaking Bad"] and not act["errors"], act
dels = [c for c in calls if c[0] == "DELETE"]
assert len(dels) == 1 and dels[0][2]["deleteFiles"] == "true"
assert 305288 not in {x["tvdbId"] for x in sonarr_series}
bb = next(x for x in sonarr_series if x["tvdbId"] == 81189)
assert tags["plex-maria"] not in bb["tags"] and tags["plex-aggelos"] in bb["tags"], bb
assert 999 in {x["tvdbId"] for x in sonarr_series}  # pre-existing show untouched
assert "maria" in s.settings.all()["user_block"]
# next sync must not re-add what we deleted
r3 = s.run_once()
assert not r3["added_series"], r3
assert 305288 not in {x["tvdbId"] for x in sonarr_series}
assert {u["name"]: u["status"] for u in call("/api/status")["users"]}["maria"] == "excluded"

# --- include her again -> Stranger Things comes back
call("/api/users/maria/include", {})
assert "maria" not in s.settings.all()["user_block"]
r4 = s.run_once()
assert r4["added_series"] == ["Stranger Things"], r4

# --- exclude without deleting -> nothing removed
calls.clear()
call("/api/users/maria/exclude", {"delete": False})
wait_action()
assert not [c for c in calls if c[0] == "DELETE"]
call("/api/users/maria/include", {}); s.run_once()

# --- dry run: plan shown, nothing deleted
s.settings.update({"dry_run": True}); calls.clear()
call("/api/users/aggelos/exclude", {"delete": True})
act = wait_action()
assert act["deleted"] == ["Inception"], act   # Breaking Bad kept: maria wants it
assert not [c for c in calls if c[0] in ("DELETE", "PUT")]
call("/api/users/aggelos/include", {})
print("exclusion tests OK")

# --- TV clients (FlexPlex): status + "sync now" after a Watchlist add
info = call("/api/tv")
assert info["product"] == "watchlist-sync" and info["radarr"] and info["sonarr"], info
assert info["radarr_ok"] is True and info["sonarr_ok"] is True, info      # /ping answered
assert info["radarr_url"] == "http://localhost:7878" and info["signed_in"] is True, info
orig_get = requests.get
requests.get = lambda url, **kw: (_ for _ in ()).throw(requests.ConnectTimeout("timed out")) if ":7878/ping" in url else orig_get(url, **kw)
info = call("/api/tv")
assert info["radarr_ok"] is False and info["sonarr_ok"] is True, info     # unreachable Radarr is reported
requests.get = orig_get
s.wake.clear()
assert call("/api/tv/sync", {}) == {"queued": True}
assert s.wake.is_set()
for gone in ("/api/tv/suggestions",):
    try:
        call(gone); raise AssertionError("expected 404")
    except urllib.error.HTTPError as e:
        assert e.code == 404

# CORS only on /api/tv, preflight works, and UI_PASSWORD still applies
def raw(path, method="GET", headers=None, server=base):
    req = urllib.request.Request(server + path, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)
code, h = raw("/api/tv/sync", "OPTIONS")
assert code == 204 and h["Access-Control-Allow-Origin"] == "*" and "Authorization" in h["Access-Control-Allow-Headers"]
assert raw("/api/tv")[1].get("Access-Control-Allow-Origin") == "*"
assert "Access-Control-Allow-Origin" not in raw("/api/status")[1]
# other websites can't drive it through your browser; the TV app and LAN pages can
evil = {"Origin": "https://evil.example", "Content-Type": "text/plain"}
assert raw("/api/sync", "POST", evil)[0] == 403
assert raw("/api/tv/delete", "OPTIONS", {"Origin": "https://evil.example"})[0] == 403
assert "Access-Control-Allow-Origin" not in raw("/api/tv", headers={"Origin": "https://evil.example"})[1]
assert raw("/api/settings", headers={"Host": "evil.example:8789"})[0] == 403          # DNS rebinding
assert raw("/health", headers={"Host": "evil.example"})[0] == 200
assert raw("/api/tv/sync", "POST", {"Origin": "file://", "Content-Type": "application/json"})[0] == 202  # Orama on the TV
assert raw("/api/tv/sync", "OPTIONS", {"Origin": "null"})[1].get("Access-Control-Allow-Origin") == "null"
assert raw("/api/tv", headers={"Origin": "http://192.168.1.20:8800"})[1].get("Access-Control-Allow-Origin") == "http://192.168.1.20:8800"
assert raw("/api/settings", headers={"Host": "nas.local:8789"})[0] == 200
assert raw("/api/settings", headers={"Host": "nas.tail1234.ts.net"})[0] == 200
os.environ["ALLOWED_HOSTS"] = "sync.example.com"
assert raw("/api/settings", headers={"Host": "sync.example.com"})[0] == 200
del os.environ["ALLOWED_HOSTS"]
srv2 = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, "pw"))
threading.Thread(target=srv2.serve_forever, daemon=True).start()
b2 = f"http://127.0.0.1:{srv2.server_port}"
code, h = raw("/api/tv", server=b2)
assert code == 401 and h.get("Access-Control-Allow-Origin") == "*" and "WWW-Authenticate" not in h, (code, h)
assert raw("/api/status", server=b2)[1].get("WWW-Authenticate")    # the web UI still prompts
import base64 as b64
auth = {"Authorization": "Basic " + b64.b64encode(b"tv:pw").decode()}
assert raw("/api/tv", headers=auth, server=b2)[0] == 200
assert raw("/api/tv/sync", "OPTIONS", server=b2)[0] == 204         # preflight needs no password
srv2.shutdown()

# --- download progress for FlexPlex: Radarr + Sonarr queues, grouped, plus "searching"
prev = requests.Session.request
def queue_fake(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
    if url.endswith(":7878/api/v3/queue"):
        assert params["includeMovie"] == "true"
        return Resp(body={"records": [
            {"movieId": 5, "status": "downloading", "trackedDownloadState": "downloading", "size": 1000, "sizeleft": 250,
             "timeleft": "00:12:30", "movie": {"title": "Dune: Part Two", "year": 2024, "tmdbId": 693134, "imdbId": "tt15239678",
             "images": [{"coverType": "poster", "remoteUrl": "https://image.tmdb.org/p.jpg"}]}},
            {"movieId": 6, "status": "completed", "trackedDownloadState": "importPending", "size": 10, "sizeleft": 0,
             "movie": {"title": "Arrival", "year": 2016, "tmdbId": 329865}}]})
    if url.endswith(":8989/api/v3/queue"):
        return Resp(body={"records": [
            {"seriesId": 9, "status": "downloading", "size": 400, "sizeleft": 300, "timeleft": "1.02:00:00",
             "series": {"title": "Severance", "year": 2022, "tvdbId": 371980}, "episode": {"seasonNumber": 2, "episodeNumber": 1}},
            {"seriesId": 9, "status": "queued", "size": 600, "sizeleft": 600, "timeleft": None,
             "series": {"title": "Severance", "year": 2022, "tvdbId": 371980}, "episode": {"seasonNumber": 2, "episodeNumber": 2}}]})
    if url.endswith(":7878/api/v3/movie"):
        return Resp(body=[{"title": "Searching Movie", "year": 2025, "tmdbId": 4242, "hasFile": False, "monitored": True},
                          {"title": "Old Movie", "tmdbId": 1, "hasFile": False, "monitored": True}])
    if url.endswith(":8989/api/v3/series"):
        return Resp(body=[])
    return prev(self, method, url, params=params, json=json, headers=headers, timeout=timeout)
requests.Session.request = queue_fake
s.state.mark("radarr", 4242, "Searching Movie", {"aggelos"}, "added")
q = call("/api/tv/queue")
by = {x["title"]: x for x in q["items"]}
assert q["errors"] == {}, q
# downloading first (furthest along first), then importing, then searching
assert [x["title"] for x in q["items"]] == ["Dune: Part Two", "Severance", "Arrival", "Searching Movie"], [x["title"] for x in q["items"]]
d = by["Dune: Part Two"]
assert d["kind"] == "movie" and d["progress"] == 75.0 and d["status"] == "downloading" and d["timeleft"] == 750 and d["tmdb"] == 693134, d
assert d["poster"] == "https://image.tmdb.org/p.jpg", d
sv = by["Severance"]
assert sv["kind"] == "show" and sv["progress"] == 10.0 and sv["detail"] == "2 episodes" and sv["timeleft"] == 93600 and sv["status"] == "downloading", sv
assert by["Arrival"]["status"] == "importing", by["Arrival"]
assert by["Searching Movie"]["status"] == "searching" and "Old Movie" not in by, q   # only recent watchlist-sync adds
assert raw("/api/tv/queue")[1].get("Access-Control-Allow-Origin") == "*"
requests.Session.request = prev
# --- a movie's collection for FlexPlex (from Radarr)
prev2 = requests.Session.request
def coll_fake(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
    if url.endswith(":7878/api/v3/movie") and params and "tmdbId" in params:
        db = {155: {"tmdbId": 155, "title": "The Dark Knight", "hasFile": True, "monitored": True, "collection": {"title": "The Dark Knight Collection", "tmdbId": 263}},
              272: {"tmdbId": 272, "title": "Batman Begins", "hasFile": True, "monitored": True},
              49026: {"tmdbId": 49026, "title": "The Dark Knight Rises", "hasFile": False, "monitored": True}}
        m = db.get(int(params["tmdbId"]))
        return Resp(body=[m] if m else [])
    if url.endswith(":7878/api/v3/collection"):
        assert params["tmdbId"] == 263
        return Resp(body=[{"title": "The Dark Knight Collection", "tmdbId": 263, "movies": [
            {"tmdbId": 49026, "title": "The Dark Knight Rises", "year": 2012, "isExisting": True, "images": [{"coverType": "poster", "remoteUrl": "https://img/rises.jpg"}]},
            {"tmdbId": 155, "title": "The Dark Knight", "year": 2008, "isExisting": True},
            {"tmdbId": 272, "title": "Batman Begins", "year": 2005, "isExisting": True},
            {"tmdbId": 999, "title": "Joker Spin-off", "year": 2027, "isExisting": False}]}])
    if url.endswith(":7878/api/v3/movie/lookup/tmdb"):
        return Resp(body={"title": "Standalone"})
    return prev2(self, method, url, params=params, json=json, headers=headers, timeout=timeout)
requests.Session.request = coll_fake
c = call("/api/tv/collection?tmdb=155")["collection"]
assert c["title"] == "The Dark Knight Collection", c
assert [m["title"] for m in c["movies"]] == ["Batman Begins", "The Dark Knight", "The Dark Knight Rises", "Joker Spin-off"], c
byt = {m["title"]: m for m in c["movies"]}
assert byt["Batman Begins"]["hasFile"] and byt["The Dark Knight Rises"]["inRadarr"] and not byt["The Dark Knight Rises"]["hasFile"], c
assert not byt["Joker Spin-off"]["inRadarr"] and byt["The Dark Knight Rises"]["poster"] == "https://img/rises.jpg", c
assert call("/api/tv/collection?tmdb=1") == {"collection": None}
try:
    call("/api/tv/collection?tmdb=abc"); raise AssertionError("expected 400")
except urllib.error.HTTPError as e:
    assert e.code == 400
requests.Session.request = prev2
# --- deleting from a TV: Radarr/Sonarr delete with files, and it stays deleted
prev3 = requests.Session.request
deleted = []
def del_fake(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
    if method == "DELETE":
        deleted.append((url.split("/api/v3")[1], dict(params or {})))
        return Resp(body={})
    if url.endswith(":7878/api/v3/movie"):
        movies = [{"id": 31, "tmdbId": 27205, "imdbId": "tt1375666", "title": "Inception"}]
        if params and "tmdbId" in params:
            want = params["tmdbId"]
            return Resp(body=[x for x in movies if str(x.get("tmdbId")) == str(want)])
        return Resp(body=movies)
    if url.endswith(":8989/api/v3/series"):
        series = [{"id": 41, "tvdbId": 121361, "imdbId": "tt0944947", "title": "Game of Thrones"}]
        if params and "tvdbId" in params:
            want = params["tvdbId"]
            return Resp(body=[x for x in series if str(x.get("tvdbId")) == str(want)])
        return Resp(body=series)
    return prev3(self, method, url, params=params, json=json, headers=headers, timeout=timeout)
requests.Session.request = del_fake
assert call("/api/tv/delete", {"kind": "movie", "tmdb": 27205})["dry_run"] and not deleted   # dry run deletes nothing
was_dry = s.settings.all()["dry_run"]
s.settings.update({"dry_run": False})
r = call("/api/tv/delete", {"kind": "movie", "tmdb": 27205, "title": "Inception"})
assert r["deleted"] and r["service"] == "radarr", r
assert deleted[-1] == ("/movie/31", {"deleteFiles": "true", "addImportExclusion": "false"}), deleted
r = call("/api/tv/delete", {"kind": "show", "imdb": "tt0944947"})          # no tvdb: found by IMDb id
assert r["deleted"] and deleted[-1][0] == "/series/41", (r, deleted)
assert call("/api/tv/delete", {"kind": "movie", "tmdb": 1})["found"] is False
for bad in ({"kind": "song", "tmdb": 1}, {"kind": "movie"}):
    try:
        call("/api/tv/delete", bad); raise AssertionError("expected 400")
    except urllib.error.HTTPError as e:
        assert e.code == 400
# stays deleted while the same people have it listed; someone adding it again brings it back
s.state.mark("radarr", 27205, "Inception", {"aggelos", "maria"}, "deleted")
assert s._skip_deleted("radarr", 27205, {"aggelos", "maria"})
assert s._skip_deleted("radarr", 27205, {"maria"})                       # aggelos removed it from his watchlist
assert s.state.deleted_users("radarr", 27205) == {"maria"}
assert not s._skip_deleted("radarr", 27205, {"maria", "aggelos"})        # ...and later added it again
assert s.state.deleted_users("radarr", 27205) is None and not s.state.is_handled("radarr", 27205)
s.settings.update({"dry_run": was_dry})
requests.Session.request = prev3
# --- subtitles through Bazarr, and upcoming episodes (fakes for Radarr/Sonarr/Bazarr)
prev4 = requests.Session.request
prev_get, prev_post = requests.get, requests.post
bz = {"posted": None}
def tv4_fake(self, method, url, params=None, json=None, headers=None, timeout=None, data=None, **kw):
    if url.endswith(":7878/api/v3/movie"):
        movies = [{"id": 31, "tmdbId": 27205, "imdbId": "tt1375666", "title": "Inception"}]
        if params and "tmdbId" in params:
            want = params["tmdbId"]
            return Resp(body=[x for x in movies if str(x.get("tmdbId")) == str(want)])
        return Resp(body=movies)
    if url.endswith(":8989/api/v3/series"):
        series = [{"id": 41, "tvdbId": 121361, "title": "Game of Thrones"}]
        if params and "tvdbId" in params:
            want = params["tvdbId"]
            return Resp(body=[x for x in series if str(x.get("tvdbId")) == str(want)])
        return Resp(body=series)
    if url.endswith(":8989/api/v3/episode"):
        assert params["seriesId"] == 41
        return Resp(body=[{"id": 900, "seasonNumber": 1, "episodeNumber": 2}, {"id": 901, "seasonNumber": 1, "episodeNumber": 3}])
    if url.endswith(":8989/api/v3/calendar"):
        assert params["includeSeries"] == "true"
        return Resp(body=[
            {"seasonNumber": 2, "episodeNumber": 5, "title": "Later", "airDateUtc": "2026-10-30T01:00:00Z", "hasFile": False,
             "series": {"title": "Severance", "year": 2022, "tvdbId": 371980, "images": [{"coverType": "poster", "remoteUrl": "https://img/sev.jpg"}]}},
            {"seasonNumber": 1, "episodeNumber": 1, "title": "Sooner", "airDateUtc": "2026-10-27T01:00:00Z", "hasFile": False,
             "series": {"title": "New Show", "year": 2026, "tvdbId": 1}},
            {"seasonNumber": 4, "episodeNumber": 3, "title": "Got it", "airDateUtc": "2026-10-26T01:00:00Z", "hasFile": True,
             "series": {"title": "The Bear", "tvdbId": 2}}])
    return prev4(self, method, url, params=params, json=json, headers=headers, timeout=timeout)
def bz_get(url, params=None, headers=None, timeout=None, **kw):
    assert headers["X-API-KEY"] == "bzkey"
    if url.endswith("/api/providers/movies"):
        assert params == {"radarrid": 31}
        return Resp(body={"data": [
            {"provider": "opensubtitles", "language": "el", "hearing_impaired": "False", "forced": "False", "score": 90,
             "release_info": ["Inception.2010.1080p.BluRay"], "subtitle": "PICKLED-1", "original_format": "False", "uploader": "x"},
            {"provider": "podnapisi", "language": "en", "hearing_impaired": "True", "forced": "False", "score": 95,
             "release_info": ["Inception.2010.WEB"], "subtitle": "PICKLED-2", "original_format": "False"},
            {"provider": "subs4free", "language": "el:hi", "hearing_impaired": "True", "forced": "False", "score": 70,
             "release_info": [], "subtitle": "PICKLED-3", "original_format": "False"}]})
    if url.endswith("/api/providers/episodes"):
        assert params == {"episodeid": 901}
        return Resp(body={"data": [{"provider": "addic7ed", "language": "el", "score": 80, "subtitle": "PICKLED-E",
                                    "hearing_impaired": "False", "forced": "False", "original_format": "False"}]})
    return prev_get(url, params=params, headers=headers, timeout=timeout)
def bz_post(url, data=None, headers=None, timeout=None, **kw):
    if "/api/providers/" in url:
        bz["posted"] = (url.rsplit("/", 1)[1], dict(data))
        return Resp(204, body=None, content=b"")
    return prev_post(url, data=data, headers=headers, timeout=timeout, **kw)
requests.Session.request = tv4_fake
requests.get, requests.post = bz_get, bz_post
app.requests.get, app.requests.post = bz_get, bz_post
s.settings.update({"bazarr_url": "http://localhost:6767", "bazarr_api_key": "bzkey"})
r = call("/api/tv/subtitles?kind=movie&tmdb=27205&lang=el")
assert [x["provider"] for x in r["results"]] == ["opensubtitles", "subs4free"], r     # Greek only, best first
assert all("subtitle" not in x and "_post" not in x for x in r["results"]), r          # Bazarr's pickled ids stay here
assert r["results"][1]["hi"] is True and r["results"][0]["release"] == "Inception.2010.1080p.BluRay"
ok = call("/api/tv/subtitles/download", {"token": r["token"], "index": 1})
assert ok["ok"] and bz["posted"] == ("movies", {"hi": "True", "forced": "False", "original_format": "False",
                                                "provider": "subs4free", "subtitle": "PICKLED-3", "radarrid": "31"}), bz
r = call("/api/tv/subtitles?kind=episode&tvdb=121361&season=1&episode=3")
call("/api/tv/subtitles/download", {"token": r["token"], "index": 0})
assert bz["posted"][0] == "episodes" and bz["posted"][1]["seriesid"] == "41" and bz["posted"][1]["episodeid"] == "901"
for bad in ({"token": "nope", "index": 0}, {"token": r["token"], "index": 5}):
    try:
        call("/api/tv/subtitles/download", bad); raise AssertionError("expected 409")
    except urllib.error.HTTPError as e:
        assert e.code == 409
try:
    call("/api/tv/subtitles?kind=movie&tmdb=1"); raise AssertionError("expected 409")
except urllib.error.HTTPError as e:
    assert e.code == 409 and b"isn't in Radarr" in e.read()
up = call("/api/tv/upcoming?days=7")["items"]
assert [(x["show"], x["season"], x["episode"]) for x in up] == [("New Show", 1, 1), ("Severance", 2, 5)], up   # soonest first, no downloaded ones
assert up[1]["poster"] == "https://img/sev.jpg"
requests.Session.request = prev4
requests.get, requests.post = prev_get, prev_post
app.requests.get, app.requests.post = prev_get, prev_post
print("tv tests OK")

# --- anime: own folder, own profile, series type Anime
assert app.is_anime({"genres": ["Anime", "Animation"]})
assert app.is_anime({"genres": ["Animation"], "originalLanguage": {"name": "Japanese"}})
assert not app.is_anime({"genres": ["Animation"], "originalLanguage": {"name": "English"}})
assert not app.is_anime({"genres": ["Drama"]}) and not app.is_anime({})
s.settings.update({"dry_run": False})
owner_watchlist.append({"ratingKey": "104", "title": "Frieren", "type": "show"})
calls.clear()
s.run_once()     # anime folder not set yet: added like any show
body = next(c[3] for c in calls if c[0] == "POST" and c[1].endswith("/series"))
assert body["tvdbId"] == 424536 and body["seriesType"] == "standard" and body["rootFolderPath"] == "/tv/", body
sonarr_series[:] = [x for x in sonarr_series if x["tvdbId"] != 424536]
s.state.db.execute("DELETE FROM handled WHERE ext_id IN (424536, 371028)")
call("/api/settings", {"sonarr_anime_root_folder": "/anime/", "sonarr_anime_quality_profile": "Anime"})
owner_watchlist.append({"ratingKey": "105", "title": "Arcane", "type": "show"})
calls.clear()
r5 = s.run_once()
posted = {c[3]["tvdbId"]: c[3] for c in calls if c[0] == "POST" and c[1].endswith("/series")}
fr, ar = posted[424536], posted[371028]
assert fr["seriesType"] == "anime" and fr["rootFolderPath"] == "/anime/" and fr["qualityProfileId"] == 7, fr
assert ar["seriesType"] == "standard" and ar["rootFolderPath"] == "/tv/" and ar["qualityProfileId"] == 4, ar   # western animation
assert not r5["errors"], r5
s.settings.update({"sonarr_anime_quality_profile": ""})     # no anime profile: anime keeps the normal one
assert call("/api/settings")["sonarr_anime_root_folder"] == "/anime/"
print("anime tests OK")

# --- TV lookups and requests (for Jellyfin, which has no Watchlist)
prev_fake = requests.Session.request
def look_fake(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
    if url.endswith("/movie/lookup") and method == "GET":
        calls.append((method, url, params, json))
        return Resp(body=[
            {"title": "Dune", "year": 2021, "tmdbId": 438631, "imdbId": "tt1160419", "overview": "Paul.", "genres": ["Sci-Fi"],
             "images": [{"coverType": "poster", "remoteUrl": "https://img/dune.jpg"}], "ratings": {"tmdb": {"value": 7.8}}},
            {"title": "Inception", "year": 2010, "tmdbId": 27205, "images": []},
            {"title": "No id", "tmdbId": 0}])
    if url.endswith("/series/lookup") and not params["term"].startswith("tvdb:"):
        calls.append((method, url, params, json))
        return Resp(body=[{"title": "Frieren", "year": 2023, "tvdbId": 424536, "genres": ["Anime"], "network": "NTV"}])
    return prev_fake(self, method, url, params=params, json=json, headers=headers, timeout=timeout)
requests.Session.request = look_fake
radarr_movies[:] = [x for x in radarr_movies if x.get("tmdbId") != 27205] + [{"id": 299, "tmdbId": 27205, "tags": [], "hasFile": True}]
s._library_cache = {}
r = call("/api/tv/lookup?kind=movie&q=" + "dune")
assert [x["title"] for x in r["items"]] == ["Dune", "Inception"], r
dune, inc = r["items"]
assert dune["status"] == "none" and dune["poster"] == "https://img/dune.jpg" and dune["rating"] == 7.8 and dune["imdb"] == "tt1160419"
assert inc["status"] == "have"
r = call("/api/tv/lookup?kind=show&q=frieren")
assert r["items"][0]["tvdb"] == 424536 and r["items"][0]["kind"] == "show"
try:
    call("/api/tv/lookup?kind=book&q=x"); raise AssertionError("expected 400")
except urllib.error.HTTPError as e:
    assert e.code == 400
calls.clear()
res = call("/api/tv/request", {"kind": "movie", "tmdb": 438631, "user": "Aggelos <x>"})
assert res["status"] == "added", res
posted = next(c[3] for c in calls if c[0] == "POST" and c[1].endswith("/movie"))
assert posted["tmdbId"] == 438631 and posted["rootFolderPath"] == "/movies" and posted["addOptions"]["monitor"] == "movieOnly"
assert s.state.is_handled("radarr", 438631)
assert call("/api/tv/lookup?kind=movie&id=438631")["items"][0]["status"] == "requested"
assert call("/api/tv/request", {"kind": "movie", "tmdb": 438631})["status"] == "already-there"
# a show requested from the TV gets the anime folder like a watchlist add would
sonarr_series[:] = [x for x in sonarr_series if x["tvdbId"] != 424536]
calls.clear()
assert call("/api/tv/request", {"kind": "show", "tvdb": 424536, "user": "aggelos"})["status"] == "added"
body = next(c[3] for c in calls if c[0] == "POST" and c[1].endswith("/series"))
assert body["seriesType"] == "anime" and body["rootFolderPath"] == "/anime/", body
try:
    call("/api/tv/request", {"kind": "show", "tvdb": "x"}); raise AssertionError("expected 400")
except urllib.error.HTTPError as e:
    assert e.code == 400
requests.Session.request = prev_fake
print("tv lookup/request tests OK")

# --- Discover rows: Radarr's discover (no key) + TMDB trending shows (with a key)
prev_fake = requests.Session.request
tmdb_calls = []
def disc_fake(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
    if url.endswith("/importlist/movie"):
        assert params == {"includeRecommendations": "true", "includeTrending": "true", "includePopular": "true"}, params
        return Resp(body=[
            {"title": "Sinners", "year": 2025, "tmdbId": 1233413, "isTrending": True, "isPopular": True, "remotePoster": "https://img/sinners.jpg", "ratings": {"tmdb": {"value": 7.6}}},
            {"title": "Inception", "year": 2010, "tmdbId": 27205, "isExisting": True, "isTrending": True},
            {"title": "Excluded", "year": 2020, "tmdbId": 5, "isExcluded": True, "isPopular": True},
            {"title": "Arrival", "year": 2016, "tmdbId": 329865, "isRecommendation": True, "ratings": {"tmdb": {"value": 7.6}}},
            {"title": "Interstellar", "year": 2014, "tmdbId": 157336, "isRecommendation": True, "ratings": {"tmdb": {"value": 8.4}}},
            {"title": "From a list", "year": 2019, "tmdbId": 9, "lists": [1]}])
    if "api.themoviedb.org" in url:
        tmdb_calls.append((url, dict(params or {}), dict(headers or {})))
        if url.endswith("/genre/tv/list"):
            return Resp(body={"genres": [{"id": 18, "name": "Drama"}, {"id": 9648, "name": "Mystery"}]})
        if url.endswith("/trending/tv/week"):
            return Resp(body={"results": [
                {"id": 100088, "name": "The Last of Us", "first_air_date": "2023-01-15", "poster_path": "/p.jpg", "backdrop_path": "/b.jpg", "vote_average": 8.55, "genre_ids": [18, 9648]},
                {"id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20"},
                {"id": 1, "name": "No tvdb"}]})
        m = re.search(r"/tv/(\d+)/external_ids$", url)
        if m:
            return Resp(body={"tvdb_id": {"100088": 392256, "1396": 81189}.get(m.group(1))})
    return prev_fake(self, method, url, params=params, json=json, headers=headers, timeout=timeout)
requests.Session.request = disc_fake
requests.get = lambda url, **kw: disc_fake(None, "GET", url, **kw)
s._library_cache = {}
s.__dict__.pop("_discover_cache", None)
d1 = call("/api/tv/discover")
secs = {x["id"]: x for x in d1["sections"]}
assert [m["title"] for m in secs["trending"]["items"]] == ["Sinners"], secs     # no TMDB key: movies only
assert secs["trending"]["items"][0]["poster"] == "https://img/sinners.jpg" and secs["trending"]["items"][0]["status"] == "none"
assert [m["title"] for m in secs["recommended"]["items"]] == ["Interstellar", "Arrival"]              # best rated first
assert "popular" not in secs                                                                         # Sinners is already in trending
assert not tmdb_calls
call("/api/settings", {"tmdb_api_key": "v3key"})
assert call("/api/settings")["tmdb_api_key_set"] and "v3key" not in json.dumps(call("/api/settings"))
s.__dict__.pop("_discover_cache", None)
d2 = call("/api/tv/discover")
tr = [x for x in d2["sections"] if x["id"] == "trending"][0]["items"]
assert [(m["kind"], m["title"]) for m in tr] == [("movie", "Sinners"), ("show", "The Last of Us")], tr   # Breaking Bad is in Sonarr
lou = tr[1]
assert lou["tvdb"] == 392256 and lou["year"] == 2023 and lou["poster"].endswith("/w342/p.jpg") and lou["rating"] == 8.6
assert lou["genres"] == ["Drama", "Mystery"]
assert tmdb_calls[0][1].get("api_key") == "v3key"
assert call("/api/tv/discover") == d2          # cached
s.settings.update({"tmdb_api_key": "eyJabc"})
s.__dict__.pop("_discover_cache", None); tmdb_calls.clear()
call("/api/tv/discover")
assert tmdb_calls[0][2].get("Authorization") == "Bearer eyJabc" and "api_key" not in tmdb_calls[0][1]
# ranking runs without the shared lock, and a refresh that raced an add isn't cached
real_rank, real_library = s._rank_discover, s._library
def unlocked_rank(res, *a, **kw):
    assert not s.cache_lock.locked()
    return res
s._rank_discover = unlocked_rank
s.tv_discover()                                # cache hit
def added_meanwhile(*a, **kw):
    out = real_library(*a, **kw)
    s._invalidate_library()
    return out
s._library = added_meanwhile
s.__dict__.pop("_discover_cache", None)
s.tv_discover()
assert "_discover_cache" not in s.__dict__
s._rank_discover, s._library = real_rank, real_library
requests.Session.request = prev_fake
requests.get = lambda url, **kw: fake(None, "GET", url, **kw)
print("discover tests OK")

# The ranking route is optional and uses the same credentials as the TV API.
with ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, "pw")) as ranking_server:
    threading.Thread(target=ranking_server.serve_forever, daemon=True).start()
    rank_url = f"http://127.0.0.1:{ranking_server.server_port}/api/tv/recommend"
    rank_body = {
        "taste": {"genres": ["Mystery"], "token": "private"},
        "seed": {"title": "Severance", "kind": "show", "genres": ["Drama"]},
        "candidates": [
            {"id": "dark", "kind": "show", "title": "Dark", "year": 2017, "genres": ["Mystery"]},
            {"id": "arrival", "kind": "movie", "title": "Arrival", "year": 2016, "genres": ["Drama"]},
        ],
    }

    def post_ranking(body=rank_body, headers=auth, url=rank_url):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=4) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    from io import BytesIO
    from unittest.mock import patch

    with patch.dict(os.environ, {"RECOMMEND_URL": "", "RECOMMEND_MODEL": ""}):
        assert post_ranking()[0] == 503, "ranking is disabled without provider config"

    def provider_reply(content):
        res = requests.Response()
        res.status_code = 200
        res.raw = BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())
        res._content_consumed = False
        return res

    with patch.dict(os.environ, {
        "RECOMMEND_URL": "http://model.local/v1/chat/completions",
        "RECOMMEND_MODEL": "test-model",
        "RECOMMEND_API_KEY": "model-secret",
    }):
        with patch.object(requests, "post", return_value=provider_reply(json.dumps({"picks": [
            {"id": "dark", "reason": "A slow-burn mystery."},
            {"id": "invented", "reason": "Not a candidate"},
            {"id": "dark", "reason": "Duplicate"},
            {"id": "arrival", "reason": "a" * 160},
        ]}))) as provider:
            assert post_ranking(headers={})[0] == 401
            assert post_ranking(url=base + "/api/tv/recommend")[0] == 503
            assert post_ranking({**rank_body, "candidates": rank_body["candidates"] * 13})[0] == 400
            assert post_ranking({**rank_body, "ignored": "x" * 25000})[0] == 413
            assert not provider.called
            assert post_ranking() == (200, {"picks": [
                {"id": "dark", "reason": "A slow-burn mystery."},
                {"id": "arrival", "reason": "a" * 120},
            ]})
            provider_payload = provider.call_args.kwargs["json"]
            assert "private" not in json.dumps(provider_payload)
            assert provider.call_args.kwargs["headers"]["Authorization"] == "Bearer model-secret"
        with patch.object(requests, "post", return_value=provider_reply("bad json")):
            assert post_ranking()[0] == 502
        with patch.object(requests, "post", side_effect=requests.Timeout("provider detail")):
            code, err = post_ranking()
            assert code == 502 and "provider detail" not in err["error"]
    ranking_server.shutdown()
print("recommendation tests OK")

# --- Acquisition writes and restart recovery ---
def acquisition_tests(directory):
    syncer = app.Syncer(directory)
    state = {"space": 100 * 1024**3, "queued": False, "timeout": False, "commands": [], "writes": [], "disable_at_disk_check": False}

    def acquisition_fake(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
        if url.endswith("/rootfolder") and ":7878" in url:
            if state["disable_at_disk_check"]:
                syncer.settings.update({"auto_fetch": False})
            return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": state["space"]}])
        if url.endswith("/queue"):
            records = [{"movieId": 201, "movie": {"tmdbId": 7001}}] if state["queued"] else []
            return Resp(body={"records": records, "totalRecords": len(records)})
        if url.endswith("/command"):
            if method == "GET":
                return Resp(body=state.get("active_commands", []))
            state["commands"].append(json)
            return Resp(201, {"id": 55, "status": "queued"})
        if url.endswith("/movie") and method == "POST":
            state["writes"].append(json["tmdbId"])
            if state["timeout"]:
                radarr_movies.append({"id": 900, "tmdbId": json["tmdbId"], "title": "Recovered"})
                raise requests.Timeout("reply lost after the write")
        return fake(self, method, url, params=params, json=json, headers=headers, timeout=timeout)

    syncer.settings.update({"tag_by_user": True})
    radarr_movies.append({"id": 201, "tmdbId": 7001, "title": "Missing", "monitored": True})
    sonarr_series.append({"id": 301, "tvdbId": 9100, "title": "Show", "monitored": True})
    with patch.object(requests.Session, "request", acquisition_fake):
        assert syncer.tv_auto_fetch(7002, "disabled")["status"] == "disabled"
        syncer.settings.update({"auto_fetch": True, "auto_fetch_free_gib": 50, "dry_run": True})
        assert syncer.tv_auto_fetch(7002, "dry")["status"] == "dry-run"
        assert syncer.tv_search_again("movie", 7001)["status"] == "dry-run"
        before_tags = dict(tags)
        assert syncer.tv_request("movie", 7002, "should-not-create-a-tag")["status"] == "dry-run"
        assert tags == before_tags
        syncer.settings.update({"dry_run": False})
        assert syncer.tv_search_again("movie", 9999)["status"] == "not-tracked"
        state["queued"] = True
        assert syncer.tv_search_again("movie", 7001)["status"] == "active"
        state["queued"] = False
        assert syncer.tv_search_again("movie", 7001)["status"] == "searching"
        assert syncer.tv_search_again("movie", 7001)["status"] == "active"
        assert syncer.tv_search_again("show", 9100)["status"] == "searching"
        assert state["commands"] == [{"name": "MoviesSearch", "movieIds": [201]},
                                     {"name": "MissingEpisodeSearch", "seriesId": 301, "monitored": True}]
        assert not state["writes"]

        assert syncer.tv_auto_fetch(7001, "existing")["status"] == "already-there"
        state["space"] = None
        assert syncer.tv_auto_fetch(7002, "unknown-space")["status"] == "space-unavailable"
        state["space"] = 20 * 1024**3
        assert syncer.tv_auto_fetch(7002, "low-space")["status"] == "low-space"
        state["space"] = 100 * 1024**3
        state["disable_at_disk_check"] = True
        assert syncer.tv_auto_fetch(7002, "disabled-during-check")["status"] == "unavailable"
        assert not state["writes"]
        state["disable_at_disk_check"] = False
        syncer.settings.update({"auto_fetch": True})
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda tid: syncer.tv_auto_fetch(*tid)["status"],
                                    [(7002, "winner"), (7003, "second")]))
        assert sorted(results) == ["added", "quota-reached"], results
        winning_id = state["writes"][0]
        trigger = "winner" if winning_id == 7002 else "second"
        assert app.Syncer(directory).tv_auto_fetch(winning_id, trigger)["status"] == "added"
        assert len(state["writes"]) == 1
        assert all(row["tmdb"] != winning_id for row in syncer.tv_queue()["items"]), "An empty search should leave the queue"

        with tempfile.TemporaryDirectory() as retry_dir:
            restart = app.Syncer(retry_dir)
            restart.settings.update({"auto_fetch": True})
            state["timeout"] = True
            assert restart.tv_auto_fetch(7004, "lost-reply")["status"] == "pending"
            recovered = app.Syncer(retry_dir)
            assert recovered.tv_auto_status(7005, "lost-reply")["status"] == "trigger-conflict"
            assert recovered.tv_auto_status(7004, "lost-reply")["status"] == "added"
            assert recovered.tv_auto_fetch(7004, "lost-reply")["status"] == "added"
            assert recovered.tv_auto_fetch(7005, "another")["status"] == "quota-reached"
            assert state["writes"].count(7004) == 1
            restart.state.db.close()
            recovered.state.db.close()
    syncer.state.db.close()

acquisition_tests(tempfile.mkdtemp())
print("acquisition tests OK")

pages = []
def paging_fake(self, method, url, params=None, **kw):
    page = params["page"]
    pages.append(page)
    if page == 1:
        return Resp(body={"records": [{"movieId": i, "status": "queued"} for i in range(1, 201)], "totalRecords": 201})
    return Resp(body={"records": [{"movieId": 201, "status": "failed", "movie": {"tmdbId": 77}}], "totalRecords": 201})

with patch.object(requests.Session, "request", paging_fake):
    arr = app.Arr("Radarr", app.Config(s.settings.all()).radarr)
    assert next(x for x in s._queue_of(arr, "movie") if x["tmdb"] == 77)["status"] == "failed"
    assert pages == [1, 2]

for route in ("/api/tv/search-again", "/api/tv/auto-fetch"):
    assert raw(route, "POST")[0] == 403

call("/api/plex/logout", {})
assert call("/api/status")["account"] is None and not s.settings.all()["plex_token"]

# ===========================================================================
# Hardening Regression Tests
# ===========================================================================
from unittest.mock import patch
import base64 as b64
import time

# 1. Path traversal / Auth bypass & Security Headers
with ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, "sec-pw")) as srv_auth:
    threading.Thread(target=srv_auth.serve_forever, daemon=True).start()
    b_auth = f"http://127.0.0.1:{srv_auth.server_port}"

    # Path traversal attempting to bypass auth via /health/..
    c, _ = raw("/health/../api/settings", server=b_auth)
    assert c == 401, f"Expected 401 on /health/../api/settings, got {c}"

    # Genuine /health endpoint remains unauthenticated
    c, _ = raw("/health", server=b_auth)
    assert c == 200, f"Expected 200 on /health, got {c}"

    # Authenticated access succeeds
    auth_hdr = {"Authorization": "Basic " + b64.b64encode(b"admin:sec-pw").decode()}
    c, _ = raw("/api/settings", headers=auth_hdr, server=b_auth)
    assert c == 200, f"Expected 200 with auth, got {c}"

    # Security headers on HTML and JSON responses
    c, h_html = raw("/", headers=auth_hdr, server=b_auth)
    assert c == 200, f"Expected 200 on /, got {c}"
    assert h_html.get("X-Content-Type-Options") == "nosniff"
    assert h_html.get("X-Frame-Options") == "SAMEORIGIN"
    assert "Content-Security-Policy" in h_html

    c, h_json = raw("/api/settings", headers=auth_hdr, server=b_auth)
    assert h_json.get("X-Content-Type-Options") == "nosniff"
    assert h_json.get("X-Frame-Options") == "SAMEORIGIN"
    srv_auth.shutdown()

# 2. Secret Redaction
test_url = "https://api.themoviedb.org/3/trending?api_key=secret_tmdb_key_12345&language=en"
redacted = app.redact_secrets(test_url)
assert "secret_tmdb_key_12345" not in redacted
assert "api_key=[REDACTED]" in redacted

bearer_text = "Failed with Authorization: Bearer my_super_secret_token_abc123"
redacted_bearer = app.redact_secrets(bearer_text)
assert "my_super_secret_token_abc123" not in redacted_bearer
assert "Bearer [REDACTED]" in redacted_bearer

# Known secret redaction
custom_redacted = app.redact_secrets("Error connecting to radarr with key k_custom_999", secrets=["k_custom_999"])
assert "k_custom_999" not in custom_redacted
assert "[REDACTED]" in custom_redacted

# 3. Payload size limit (MAX_BODY)
def send_custom_post(server_url, path, data, headers=None):
    req = urllib.request.Request(server_url + path, method="POST", data=data,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except Exception:
            return e.code, b""

# Payload > 1MB returns 413
huge_payload = json.dumps({"test": "x" * (1_048_576 + 10)}).encode()
c_huge, b_huge = send_custom_post(base, "/api/settings", huge_payload)
assert c_huge == 413, f"Expected 413 for oversized body, got {c_huge}"

# Bad JSON returns 400
c_bad_json, _ = send_custom_post(base, "/api/settings", b"not-json{{{")
assert c_bad_json == 400, f"Expected 400 for bad JSON, got {c_bad_json}"

# 4. Settings invalid types and resilience
call("/api/settings", {"interval_min": "invalid-int-value"})
assert s.settings.all()["interval_min"] >= 1

# Corrupted settings file recovery
with tempfile.TemporaryDirectory() as td:
    corrupt_file = os.path.join(td, "settings.json")
    with open(corrupt_file, "w") as f:
        f.write("{corrupt json!")
    sett = app.Settings(corrupt_file)
    assert sett.all() == {} or isinstance(sett.all(), dict)

# 5. SQLite reliability and recovery
with tempfile.TemporaryDirectory() as td:
    state_inst = app.State(os.path.join(td, "state.db"))
    mode = state_inst.db.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() in ("wal", "memory"), f"Expected WAL mode, got {mode}"

    state_inst.db.execute("INSERT OR REPLACE INTO guid_cache (rating_key, guids) VALUES ('test', '{bad-json')")
    assert state_inst.cached_guids("test") is None
    state_inst.db.close()

# 6. Auto-fetch string tmdb in POST & stale pending recovery
with tempfile.TemporaryDirectory() as td:
    af_syncer = app.Syncer(td)
    af_syncer.settings.update({"auto_fetch": True, "auto_fetch_free_gib": 50})
    with ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(af_syncer, "pw")) as srv_af:
        threading.Thread(target=srv_af.serve_forever, daemon=True).start()
        b_af = f"http://127.0.0.1:{srv_af.server_port}"
        auth_af = {"Authorization": "Basic " + b64.b64encode(b"admin:pw").decode()}

        with patch.object(af_syncer, "tv_auto_fetch", return_value={"status": "added"}):
            c_af, b_resp = send_custom_post(b_af, "/api/tv/auto-fetch",
                                            json.dumps({"tmdb": "12345", "triggerId": "trig_1"}).encode(),
                                            headers=auth_af)
            assert c_af == 200, f"Expected 200 for string tmdb, got {c_af}: {b_resp}"

        c_bad_trig, _ = send_custom_post(b_af, "/api/tv/auto-fetch",
                                         json.dumps({"tmdb": 12345, "triggerId": "bad/trigger/!@"}).encode(),
                                         headers=auth_af)
        assert c_bad_trig == 400
        srv_af.shutdown()

    now_ts = int(time.time())
    af_syncer.state.db.execute("INSERT INTO auto_fetch VALUES (?, ?, ?, 'pending')",
                              ("stale-trig", 8888, now_ts - 200))
    assert af_syncer.state.reserve_auto("new-trig", 9999) == "reserved"
    af_syncer.state.db.close()

# 7. Endpoint Bounds and Input Validation
for bad_path in [
    "/api/tv/collection?tmdb=-1",
    "/api/tv/collection?tmdb=abc",
    "/api/tv/upcoming?days=-1",
    "/api/tv/upcoming?days=abc",
    "/api/tv/lookup?kind=movie&id=-5",
    "/api/tv/lookup?kind=invalid_kind&id=1",
    "/api/tv/subtitles?kind=invalid&tmdb=1",
    "/api/tv/subtitles?kind=movie&tmdb=-1",
]:
    c_bad, _ = raw(bad_path)
    assert c_bad == 400, f"Expected 400 for {bad_path}, got {c_bad}"

# 8. Thread-Safety / Concurrency Locks
assert isinstance(s.tv_write_lock, type(threading.RLock()))
with s.tv_write_lock:
    acquired = s.tv_write_lock.acquire(timeout=1.0)
    assert acquired
    s.tv_write_lock.release()

with s.action_lock:
    s.action = {"state": "done", "user": "test", "deleted": ["A", "B"], "untagged": [], "errors": [], "total": 2}
act_copy = s.get_action()
assert act_copy == s.action
assert act_copy["deleted"] is not s.action["deleted"]

# 9. Upstream malformed response handling
def bz_test_get(url, params=None, headers=None, timeout=None, **kw):
    if "/api/providers/movies" in url:
        return Resp(body={"data": [{"language": "en", "score": "not_a_num", "provider": "p1"}]})
    return Resp(body=[])

with patch.object(app.requests, "get", side_effect=bz_test_get), \
     patch.object(requests.Session, "request", return_value=Resp(body=[{"id": 31, "tmdbId": 27205}])):
    res = s.tv_subtitle_search("movie", tmdb=27205)
    assert len(res["results"]) == 1
    assert res["results"][0]["score"] == 0.0

# 10. UI XSS Escaping Verification
ui_content = ui_source()
assert "${esc(u.role)}" in ui_content
assert "${esc(u.status)}" in ui_content
assert "${esc(u.items ?? \"—\")}" in ui_content
assert "${esc(placeholder)}" in ui_content

# 11. Comprehensive Error-Path Tests for auto-fetch, request tracking, tv_request and tv_search_again
def error_path_tests():
    with tempfile.TemporaryDirectory() as td:
        err_syncer = app.Syncer(td)
        try:
            err_syncer.settings.update({
                "auto_fetch": True,
                "auto_fetch_free_gib": 50,
                "dry_run": False,
                "radarr_url": "http://radarr:7878",
                "radarr_api_key": "k_rad",
                "radarr_search": True,
                "sonarr_url": "http://sonarr:8989",
                "sonarr_api_key": "k_son",
                "sonarr_search": True,
            })

            with ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(err_syncer, "testpw")) as err_srv:
                threading.Thread(target=err_srv.serve_forever, daemon=True).start()
                err_base = f"http://127.0.0.1:{err_srv.server_port}"
                err_auth = {"Authorization": "Basic " + b64.b64encode(b"admin:testpw").decode()}

                try:
                    # 1. tv_request and tv_search_again with Sonarr/Radarr returning errors
                    # 1a. Services disabled -> 409
                    err_syncer.settings.update({
                        "radarr_url": "",
                        "radarr_api_key": "",
                        "sonarr_url": "",
                        "sonarr_api_key": "",
                    })
                    c, b = send_custom_post(err_base, "/api/tv/request", json.dumps({"kind": "movie", "tmdb": 1001}).encode(), headers=err_auth)
                    assert c == 409 and b"isn't set up" in b, f"Got {c}: {b}"
                    c, b = send_custom_post(err_base, "/api/tv/request", json.dumps({"kind": "show", "tvdb": 2001}).encode(), headers=err_auth)
                    assert c == 409 and b"isn't set up" in b, f"Got {c}: {b}"
                    c, b = send_custom_post(err_base, "/api/tv/search-again", json.dumps({"kind": "movie", "tmdb": 1001}).encode(), headers=err_auth)
                    assert c == 409 and b"isn't set up" in b, f"Got {c}: {b}"

                    err_syncer.settings.update({
                        "radarr_url": "http://radarr:7878",
                        "radarr_api_key": "k_rad",
                        "sonarr_url": "http://sonarr:8989",
                        "sonarr_api_key": "k_son",
                    })

                    # 1b. Item lookup not found -> 409
                    def mock_not_found(self, method, url, **kw):
                        if "/movie/lookup/tmdb" in url or "/series/lookup" in url:
                            return Resp(body=[])
                        if url.endswith("/movie") or url.endswith("/series"):
                            return Resp(body=[])
                        return Resp(200, {})

                    with patch.object(requests.Session, "request", mock_not_found):
                        c, b = send_custom_post(err_base, "/api/tv/request", json.dumps({"kind": "movie", "tmdb": 99999}).encode(), headers=err_auth)
                        assert c == 409 and b"couldn't find that movie" in b, f"Got {c}: {b}"
                        c, b = send_custom_post(err_base, "/api/tv/request", json.dumps({"kind": "show", "tvdb": 99999}).encode(), headers=err_auth)
                        assert c == 409 and b"couldn't find that show" in b, f"Got {c}: {b}"

                    # 1c. Upstream errors (500 / timeout) during tv_request -> 502 with redacted error
                    def mock_500(self, method, url, **kw):
                        if url.endswith("/movie") or url.endswith("/series"):
                            if method == "GET":
                                return Resp(body=[])
                            if method == "POST":
                                return Resp(500, content=b"Internal error with secret key k_rad")
                        if "/movie/lookup/tmdb" in url:
                            return Resp(body=[{"title": "Test Movie", "tmdbId": 1001}])
                        if url.endswith("/qualityprofile"):
                            return Resp(body=[{"id": 1, "name": "HD"}])
                        if url.endswith("/rootfolder"):
                            return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 100 * 1024**3}])
                        return Resp(500, content=b"Server Error")

                    with patch.object(requests.Session, "request", mock_500):
                        c, b = send_custom_post(err_base, "/api/tv/request", json.dumps({"kind": "movie", "tmdb": 1001}).encode(), headers=err_auth)
                        assert c == 502, f"Got {c}: {b}"
                        assert b"k_rad" not in b, "Secret leaked in error response"
                        assert b"Radarr:" in b

                    # 1d. tv_search_again error handling and bugfix check
                    def mock_search_err(self, method, url, **kw):
                        if url.endswith("/movie"):
                            return Resp(body=[{"id": 50, "tmdbId": 1001, "monitored": True, "hasFile": False}])
                        if url.endswith("/queue"):
                            return Resp(body={"records": [], "totalRecords": 0})
                        if url.endswith("/command"):
                            if method == "GET":
                                return Resp(body=[])
                            if method == "POST":
                                return Resp(500, content=b"Command failure with secret k_rad")
                        return Resp(200, {})

                    with patch.object(requests.Session, "request", mock_search_err):
                        c, b = send_custom_post(err_base, "/api/tv/search-again", json.dumps({"kind": "movie", "tmdb": 1001}).encode(), headers=err_auth)
                        assert c == 502, f"Got {c}: {b}"
                        assert b"k_rad" not in b, "Secret leaked in error response"
                        # Key bug check: ('movie', 1001) must NOT be cached in tv_searches!
                        assert ("movie", 1001) not in err_syncer.tv_searches, "Failed search command was erroneously cached in tv_searches"
                finally:
                    err_srv.shutdown()

            # 2. Auto-fetch failure cases
            # 2a. Radarr timeout during add -> stays pending, then reconciles to added
            radarr_db = []
            def mock_af_timeout_then_added(self, method, url, json=None, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 100 * 1024**3}])
                if url.endswith("/qualityprofile"):
                    return Resp(body=[{"id": 1, "name": "HD"}])
                if url.endswith("/tag"):
                    return Resp(body={"id": 1, "label": "plex-orama-auto-fetch"} if method == "POST" else [{"id": 1, "label": "plex-orama-auto-fetch"}])
                if "/movie/lookup/tmdb" in url:
                    return Resp(body=[{"title": "Pending Movie", "tmdbId": 8001}])
                if url.endswith("/queue"):
                    return Resp(body={"records": [], "totalRecords": 0})
                if url.endswith("/movie"):
                    if method == "GET":
                        p = kw.get("params")
                        if p and "tmdbId" in p:
                            return Resp(body=[x for x in radarr_db if str(x.get("tmdbId")) == str(p["tmdbId"])])
                        return Resp(body=radarr_db)
                    if method == "POST":
                        radarr_db.append({"id": 801, "tmdbId": 8001, "title": "Pending Movie"})
                        raise requests.Timeout("Gateway Timeout")
                return Resp(200, {})

            with patch.object(requests.Session, "request", mock_af_timeout_then_added):
                res = err_syncer.tv_auto_fetch(8001, "trig_timeout_add")
                assert res["status"] == "pending", f"Expected pending, got {res}"
                attempts = err_syncer.state.auto_attempts("trig_timeout_add")
                assert len(attempts) == 1 and attempts[0][3] == "pending"

                st = err_syncer.tv_auto_status(8001, "trig_timeout_add")
                assert st["status"] == "added", f"Expected added, got {st}"
                assert err_syncer.state.auto_attempts("trig_timeout_add")[0][3] == "added"
                assert err_syncer.state.is_handled("radarr", 8001)

            # 2b. Radarr 5xx during add -> stays pending, then reconciles to unconfirmed after 120s
            err_syncer.state.db.execute("UPDATE auto_fetch SET ts = ? WHERE trigger = 'trig_timeout_add'",
                                       (int(time.time()) - (8 * 86400),))
            def mock_af_500_then_unconfirmed(self, method, url, json=None, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 100 * 1024**3}])
                if url.endswith("/qualityprofile"):
                    return Resp(body=[{"id": 1, "name": "HD"}])
                if url.endswith("/tag"):
                    return Resp(body={"id": 1, "label": "plex-orama-auto-fetch"} if method == "POST" else [{"id": 1, "label": "plex-orama-auto-fetch"}])
                if "/movie/lookup/tmdb" in url:
                    return Resp(body=[{"title": "Failing 500 Movie", "tmdbId": 8002}])
                if url.endswith("/queue"):
                    return Resp(body={"records": [], "totalRecords": 0})
                if url.endswith("/movie"):
                    if method == "GET":
                        return Resp(body=[])
                    if method == "POST":
                        return Resp(500, content=b"Server Error")
                return Resp(200, {})

            with patch.object(requests.Session, "request", mock_af_500_then_unconfirmed):
                res = err_syncer.tv_auto_fetch(8002, "trig_500_add")
                assert res["status"] == "pending", f"Expected pending, got {res}"
                # While < 120s, reconcile stays pending
                st_early = err_syncer.tv_auto_status(8002, "trig_500_add")
                assert st_early["status"] == "pending"

                # Age attempt past 120s threshold
                err_syncer.state.db.execute("UPDATE auto_fetch SET ts = ? WHERE trigger = 'trig_500_add'",
                                           (int(time.time()) - 130,))
                st_late = err_syncer.tv_auto_status(8002, "trig_500_add")
                assert st_late["status"] == "unconfirmed", f"Expected unconfirmed, got {st_late}"
                assert err_syncer.state.auto_attempts("trig_500_add")[0][3] == "unconfirmed"

            # 2c. 4xx during add -> unavailable
            def mock_af_400(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 100 * 1024**3}])
                if url.endswith("/qualityprofile"):
                    return Resp(body=[{"id": 1, "name": "HD"}])
                if url.endswith("/tag"):
                    return Resp(body={"id": 1, "label": "plex-orama-auto-fetch"} if method == "POST" else [{"id": 1, "label": "plex-orama-auto-fetch"}])
                if "/movie/lookup/tmdb" in url:
                    return Resp(body=[{"title": "Bad 400 Movie", "tmdbId": 8003}])
                if url.endswith("/queue"):
                    return Resp(body={"records": [], "totalRecords": 0})
                if url.endswith("/movie"):
                    if method == "GET":
                        return Resp(body=[])
                    if method == "POST":
                        return Resp(400, content=b"Invalid Root Folder")
                return Resp(200, {})

            with patch.object(requests.Session, "request", mock_af_400):
                res = err_syncer.tv_auto_fetch(8003, "trig_400")
                assert res["status"] == "unavailable", f"Expected unavailable, got {res}"
                assert err_syncer.state.auto_attempts("trig_400")[0][3] == "unavailable"

            # Also 404 during add -> unavailable
            def mock_af_404(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 100 * 1024**3}])
                if url.endswith("/qualityprofile"):
                    return Resp(body=[{"id": 1, "name": "HD"}])
                if url.endswith("/tag"):
                    return Resp(body={"id": 1, "label": "plex-orama-auto-fetch"} if method == "POST" else [{"id": 1, "label": "plex-orama-auto-fetch"}])
                if "/movie/lookup/tmdb" in url:
                    return Resp(body=[{"title": "404 Movie", "tmdbId": 8004}])
                if url.endswith("/queue"):
                    return Resp(body={"records": [], "totalRecords": 0})
                if url.endswith("/movie"):
                    if method == "GET":
                        return Resp(body=[])
                    if method == "POST":
                        return Resp(404, content=b"Not found")
                return Resp(200, {})

            with patch.object(requests.Session, "request", mock_af_404):
                res = err_syncer.tv_auto_fetch(8004, "trig_404")
                assert res["status"] == "unavailable", f"Expected unavailable, got {res}"

            # 2d. Quota after an added fetch within 7 days
            def mock_af_generic(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 100 * 1024**3}])
                if url.endswith("/movie") or url.endswith("/queue"):
                    return Resp(body=[] if url.endswith("/movie") else {"records": [], "totalRecords": 0})
                return Resp(200, {})

            # Re-activate 8001 as recently added (e.g. 1 hour ago)
            err_syncer.state.db.execute("UPDATE auto_fetch SET ts = ? WHERE trigger = 'trig_timeout_add'",
                                       (int(time.time()) - 3600,))
            with patch.object(requests.Session, "request", mock_af_generic):
                # 8001 is added within 7 days -> returns quota-reached
                res = err_syncer.tv_auto_fetch(8005, "trig_quota_test")
                assert res["status"] == "quota-reached", f"Expected quota-reached, got {res}"

                # If added > 7 days ago, quota is not blocked
                err_syncer.state.db.execute("UPDATE auto_fetch SET ts = ? WHERE trigger = 'trig_timeout_add'",
                                           (int(time.time()) - (8 * 86400),))
                assert err_syncer.state.reserve_auto("trig_allowed_after_7d", 8006) == "reserved"
                err_syncer.state.finish_auto("trig_allowed_after_7d", "unconfirmed")

            # 2e. Trigger-conflict
            err_syncer.state.reserve_auto("trig_conflict_test", 8007)
            with patch.object(requests.Session, "request", mock_af_generic):
                res = err_syncer.tv_auto_fetch(8008, "trig_conflict_test")
                assert res["status"] == "trigger-conflict", f"Expected trigger-conflict, got {res}"
                res = err_syncer.tv_auto_status(8008, "trig_conflict_test")
                assert res["status"] == "trigger-conflict", f"Expected trigger-conflict, got {res}"
            err_syncer.state.finish_auto("trig_conflict_test", "unconfirmed")

            # 2f. Low-space and space-unavailable
            def mock_low_space(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 20 * 1024**3}])
                return Resp(body=[] if url.endswith("/movie") else {"records": [], "totalRecords": 0})

            with patch.object(requests.Session, "request", mock_low_space):
                res = err_syncer.tv_auto_fetch(8010, "trig_low_space")
                assert res["status"] == "low-space", f"Expected low-space, got {res}"

            def mock_inaccessible_space(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": False, "freeSpace": 100 * 1024**3}])
                return Resp(body=[] if url.endswith("/movie") else {"records": [], "totalRecords": 0})

            with patch.object(requests.Session, "request", mock_inaccessible_space):
                res = err_syncer.tv_auto_fetch(8011, "trig_inaccessible")
                assert res["status"] == "space-unavailable", f"Expected space-unavailable, got {res}"

            def mock_none_space(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": None}])
                return Resp(body=[] if url.endswith("/movie") else {"records": [], "totalRecords": 0})

            with patch.object(requests.Session, "request", mock_none_space):
                res = err_syncer.tv_auto_fetch(8012, "trig_none_space")
                assert res["status"] == "space-unavailable", f"Expected space-unavailable, got {res}"

            def mock_empty_folders(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    return Resp(body=[])
                return Resp(body=[] if url.endswith("/movie") else {"records": [], "totalRecords": 0})

            with patch.object(requests.Session, "request", mock_empty_folders):
                res = err_syncer.tv_auto_fetch(8013, "trig_empty_folders")
                assert res["status"] == "space-unavailable", f"Expected space-unavailable, got {res}"

            # 2g. Settings changed mid-flight
            def mock_midflight_change(self, method, url, **kw):
                if url.endswith("/rootfolder"):
                    err_syncer.settings.update({"auto_fetch_free_gib": 99})
                    return Resp(body=[{"path": "/movies", "accessible": True, "freeSpace": 200 * 1024**3}])
                return Resp(body=[] if url.endswith("/movie") else {"records": [], "totalRecords": 0})

            with patch.object(requests.Session, "request", mock_midflight_change):
                res = err_syncer.tv_auto_fetch(8014, "trig_midflight")
                assert res["status"] == "unavailable", f"Expected unavailable, got {res}"
        finally:
            err_syncer.state.db.close()

error_path_tests()

# 12. TV error log tests: validation, auth, rate limit, bounding, redaction, escaping, and auto-fetch history
def tv_log_tests():
    with tempfile.TemporaryDirectory() as td:
        log_syncer = app.Syncer(td)
        try:
            log_syncer.settings.update({
                "radarr_url": "http://radarr:7878",
                "radarr_api_key": "rad_secret_12345",
                "tmdb_api_key": "tmdb_secret_9999",
                "auto_fetch": True,
                "auto_fetch_free_gib": 50,
            })
            pw = "log_test_pw"
            with ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(log_syncer, pw)) as log_srv:
                threading.Thread(target=log_srv.serve_forever, daemon=True).start()
                base_url = f"http://127.0.0.1:{log_srv.server_port}"
                auth_hdr = {"Authorization": "Basic " + b64.b64encode(f"admin:{pw}".encode()).decode()}

                def post_log(data, headers=None):
                    h = dict(auth_hdr)
                    if headers:
                        h.update(headers)
                    body = json.dumps(data).encode()
                    req = urllib.request.Request(base_url + "/api/tv/log", method="POST", data=body,
                                                 headers={"Content-Type": "application/json", **h})
                    try:
                        with urllib.request.urlopen(req) as r:
                            return r.status, r.read()
                    except urllib.error.HTTPError as e:
                        try:
                            return e.code, e.read()
                        except Exception:
                            return e.code, b""

                def get_errors(headers=None):
                    h = dict(auth_hdr)
                    if headers is not None:
                        h = headers
                    req = urllib.request.Request(base_url + "/api/tv-errors", headers=h)
                    try:
                        with urllib.request.urlopen(req) as r:
                            return r.status, json.loads(r.read() or b"{}")
                    except urllib.error.HTTPError as e:
                        try:
                            return e.code, json.loads(e.read() or b"{}")
                        except Exception:
                            return e.code, {}

                try:
                    # 1. Auth tests
                    # POST without auth -> 401
                    c, _ = post_log({"level": "error", "message": "unauthed"}, headers={"Authorization": ""})
                    assert c == 401, f"Expected 401 without auth, got {c}"
                    # GET /api/tv-errors without auth -> 401
                    c, _ = get_errors(headers={})
                    assert c == 401, f"Expected 401 without auth on /api/tv-errors, got {c}"

                    # 2. Validation tests
                    # Invalid levels -> 400
                    for bad_lvl in ("info", "debug", "fatal", "", None, 123):
                        c, b = post_log({"level": bad_lvl, "message": "msg"})
                        assert c == 400, f"Expected 400 for level {bad_lvl}, got {c}: {b}"

                    # Valid error & warn levels -> 204
                    c, _ = post_log({"level": "warn", "message": "warning message"})
                    assert c == 204, f"Expected 204, got {c}"
                    c, _ = post_log({"level": "error", "message": "error message"})
                    assert c == 204, f"Expected 204, got {c}"

                    # Truncation of oversized fields
                    long_msg = "m" * 600
                    long_where = "w" * 100
                    long_ver = "v" * 30
                    long_dev = "d" * 50
                    c, _ = post_log({
                        "level": "error",
                        "message": long_msg,
                        "where": long_where,
                        "version": long_ver,
                        "device": long_dev,
                    }, headers={"X-Forwarded-For": "10.0.0.1"})
                    assert c == 204

                    c, err_data = get_errors()
                    assert c == 200
                    latest = err_data["logs"][0]
                    assert len(latest["message"]) == 500
                    assert len(latest["where"]) == 80
                    assert len(latest["version"]) == 20
                    assert len(latest["device"]) == 40
                    assert latest["ip"] == "10.0.0.1"

                    # 3. Secret Redaction
                    c, _ = post_log({
                        "level": "error",
                        "message": "Failed calling rad_secret_12345 and tmdb_secret_9999 with Bearer eyJmytoken123",
                        "where": "test_redact",
                    }, headers={"X-Forwarded-For": "10.0.0.2"})
                    assert c == 204

                    c, err_data = get_errors()
                    redacted_entry = err_data["logs"][0]
                    assert "rad_secret_12345" not in redacted_entry["message"]
                    assert "tmdb_secret_9999" not in redacted_entry["message"]
                    assert "eyJmytoken123" not in redacted_entry["message"]
                    assert "[REDACTED]" in redacted_entry["message"]
                    assert "Bearer [REDACTED]" in redacted_entry["message"]

                    # 4. Rate Limiting (30/min per IP, excess drops with 204)
                    rate_ip = "192.168.100.1"
                    with log_syncer.tv_log_lock:
                        log_syncer.tv_logs.clear()
                        log_syncer.tv_log_rates.clear()

                    for i in range(30):
                        c, _ = post_log({"level": "warn", "message": f"msg {i}"}, headers={"X-Forwarded-For": rate_ip})
                        assert c == 204, f"Request {i} failed: {c}"

                    assert len(log_syncer.tv_logs) == 30

                    # 31st request from same IP is dropped with 204
                    c, _ = post_log({"level": "warn", "message": "msg 31 dropped"}, headers={"X-Forwarded-For": rate_ip})
                    assert c == 204
                    assert len(log_syncer.tv_logs) == 30, "Excess log should not be stored"

                    # Request from different IP succeeds and is stored
                    diff_ip = "192.168.100.2"
                    c, _ = post_log({"level": "error", "message": "other ip"}, headers={"X-Forwarded-For": diff_ip})
                    assert c == 204
                    assert len(log_syncer.tv_logs) == 31
                    assert log_syncer.tv_logs[-1]["ip"] == diff_ip

                    # 5. Bounded Deque (max 200 items)
                    with log_syncer.tv_log_lock:
                        log_syncer.tv_logs.clear()
                        log_syncer.tv_log_rates.clear()

                    for i in range(250):
                        log_syncer.record_tv_log(f"10.1.{i//250}.{i%250}", "error", f"entry {i}", where="bound_test")

                    assert len(log_syncer.tv_logs) == 200, f"Expected 200 items in deque, got {len(log_syncer.tv_logs)}"
                    messages = [entry["message"] for entry in log_syncer.get_tv_logs()]
                    assert messages[0] == "entry 249"  # newest first
                    assert messages[-1] == "entry 50"  # oldest remaining

                    # 6. Escaping in UI HTML
                    ui_text = ui_source()

                    assert "renderTvErrors" in ui_text
                    assert 'id="tvErrBox"' in ui_text
                    assert 'id="autoFetchBox"' in ui_text
                    assert "${esc(x.message)}" in ui_text
                    assert "${esc(x.where || \"—\")}" in ui_text
                    assert "${esc(x.device || \"—\")}" in ui_text
                    assert "${esc(x.level)}" in ui_text
                    assert "${esc(x.ip || \"—\")}" in ui_text
                    assert "${esc(x.status)}" in ui_text
                    assert "${esc(x.trigger)}" in ui_text
                    assert "${esc(x.tmdb)}" in ui_text

                    # 7. Auto-fetch decisions surfaced in GET /api/tv-errors
                    log_syncer.state.record_auto("trig_low", 9001, "low-space")
                    log_syncer.state.record_auto("trig_quota", 9002, "quota-reached")
                    log_syncer.state.record_auto("trig_unavailable", 9003, "space-unavailable")

                    c, err_resp = get_errors()
                    assert c == 200
                    af_rows = err_resp.get("auto_fetches", [])
                    assert len(af_rows) >= 3
                    af_by_trig = {r["trigger"]: r for r in af_rows}
                    assert af_by_trig["trig_low"]["status"] == "low-space"
                    assert af_by_trig["trig_quota"]["status"] == "quota-reached"
                    assert af_by_trig["trig_unavailable"]["status"] == "space-unavailable"
                    assert all("ts" in r and "time" in r and "tmdb" in r for r in af_rows)

                    # 8. Perf entries in TV log
                    c, _ = post_log({
                        "level": "perf",
                        "message": "start 1180ms",
                        "where": "app_init",
                        "version": "1.0",
                        "device": "Samsung TV",
                    }, headers={"X-Forwarded-For": "10.0.0.99"})
                    assert c == 204, f"Expected 204 for perf level, got {c}"

                    c, err_data = get_errors()
                    assert c == 200
                    assert "perf" in err_data, "Missing 'perf' key in /api/tv-errors"
                    assert len(err_data["perf"]) >= 1
                    p_entry = err_data["perf"][0]
                    assert p_entry["level"] == "perf"
                    assert p_entry["message"] == "start 1180ms"
                    assert p_entry["where"] == "app_init"
                    assert p_entry["device"] == "Samsung TV"
                    assert p_entry["version"] == "1.0"
                    assert p_entry["ip"] == "10.0.0.99"
                    assert "ts" in p_entry

                    # Perf entries do not evict errors (separate bounded deques of 200)
                    with log_syncer.tv_log_lock:
                        log_syncer.tv_logs.clear()
                        log_syncer.tv_perf.clear()
                        log_syncer.tv_log_rates.clear()

                    for i in range(200):
                        log_syncer.record_tv_log(f"10.2.{i//200}.{i%200}", "error", f"err {i}")
                    assert len(log_syncer.tv_logs) == 200

                    for i in range(250):
                        log_syncer.record_tv_log(f"10.3.{i//200}.{i%200}", "perf", f"play {i}ms")
                    # Errors still 200 (not evicted by perf)
                    assert len(log_syncer.tv_logs) == 200
                    # Perf bounded to 200
                    assert len(log_syncer.tv_perf) == 200
                    perf_messages = [x["message"] for x in log_syncer.get_tv_perf()]
                    assert perf_messages[0] == "play 249ms"  # newest first
                    assert perf_messages[-1] == "play 50ms"  # oldest remaining

                    # Shares per-IP rate limit with error/warn
                    with log_syncer.tv_log_lock:
                        log_syncer.tv_logs.clear()
                        log_syncer.tv_perf.clear()
                        log_syncer.tv_log_rates.clear()
                    shared_ip = "192.168.200.5"
                    for i in range(15):
                        post_log({"level": "error", "message": f"err {i}"}, headers={"X-Forwarded-For": shared_ip})
                    for i in range(15):
                        post_log({"level": "perf", "message": f"home {i}ms"}, headers={"X-Forwarded-For": shared_ip})
                    assert len(log_syncer.tv_logs) == 15
                    assert len(log_syncer.tv_perf) == 15
                    # 31st request from same IP is dropped by rate limit
                    c, _ = post_log({"level": "perf", "message": "dropped perf"}, headers={"X-Forwarded-For": shared_ip})
                    assert c == 204
                    assert len(log_syncer.tv_perf) == 15, "Rate-limited perf entry should not be stored"

                    # UI HTML checks for TV performance section
                    assert 'id="tvPerfBox"' in ui_text
                    assert "TV performance" in ui_text
                finally:
                    log_srv.shutdown()
        finally:
            log_syncer.state.db.close()

tv_log_tests()

def single_title_lookup_tests():
    cfg = app.Config(s.settings.all())
    r_arr = app.Arr("Radarr", cfg.radarr)
    s_arr = app.Arr("Sonarr", cfg.sonarr)

    # 1. Movie lookup by tmdbId: requests ?tmdbId=..., never unfiltered /movie
    radarr_movies[:] = [{"id": 501, "tmdbId": 12345, "title": "Single Movie", "imdbId": "tt12345"}]
    calls.clear()
    found = r_arr.find(12345)
    assert found and found["id"] == 501
    movie_calls = [c for c in calls if c[0] == "GET" and c[1].endswith("/movie")]
    assert len(movie_calls) == 1, movie_calls
    assert movie_calls[0][2] == {"tmdbId": 12345}, movie_calls[0]

    # 2. Series lookup by tvdbId: requests ?tvdbId=..., never unfiltered /series
    sonarr_series[:] = [{"id": 601, "tvdbId": 54321, "title": "Single Show", "imdbId": "tt54321"}]
    calls.clear()
    found = s_arr.find(54321)
    assert found and found["id"] == 601
    series_calls = [c for c in calls if c[0] == "GET" and c[1].endswith("/series")]
    assert len(series_calls) == 1, series_calls
    assert series_calls[0][2] == {"tvdbId": 54321}, series_calls[0]

    # 3. Lookup when ID not found and no IMDb given: no unfiltered list call
    calls.clear()
    not_found = r_arr.find(99999)
    assert not_found is None
    movie_calls = [c for c in calls if c[0] == "GET" and c[1].endswith("/movie")]
    assert len(movie_calls) == 1 and movie_calls[0][2] == {"tmdbId": 99999}

    # 4. Lookup when ID not found BUT IMDb is given: falls back to unfiltered list
    calls.clear()
    found_imdb = r_arr.find(99999, imdb="tt12345")
    assert found_imdb and found_imdb["id"] == 501
    movie_calls = [c for c in calls if c[0] == "GET" and c[1].endswith("/movie")]
    assert len(movie_calls) == 2
    assert movie_calls[0][2] == {"tmdbId": 99999}
    assert not movie_calls[1][2], movie_calls[1]

    # 5. Lookup with only IMDb given (no ext_id): requests unfiltered list directly
    calls.clear()
    found_imdb_only = r_arr.find(None, imdb="tt12345")
    assert found_imdb_only and found_imdb_only["id"] == 501
    movie_calls = [c for c in calls if c[0] == "GET" and c[1].endswith("/movie")]
    assert len(movie_calls) == 1 and not movie_calls[0][2]

    print("single-title lookup tests OK")

single_title_lookup_tests()

def shared_library_tests():
    # 1. Clear cache and calls
    s._invalidate_library()
    calls.clear()

    # Restore plex token so sync cycle runs
    s.settings.update({"plex_token": "tok-from-pin"})
    r_res = s.run_once()
    assert "skipped" not in r_res, r_res
    initial_movie_full = len([c for c in calls if c[0] == "GET" and c[1].endswith("/movie") and not c[2]])
    initial_series_full = len([c for c in calls if c[0] == "GET" and c[1].endswith("/series") and not c[2]])
    assert initial_movie_full == 1, f"Expected 1 full /movie fetch in sync cycle, got {initial_movie_full}"
    assert initial_series_full == 1, f"Expected 1 full /series fetch in sync cycle, got {initial_series_full}"

    # Now perform TV lookups (e.g. for movie and show)
    # Since _library() was seeded by the sync cycle, TV lookups must reuse the cached library
    s.tv_lookup("movie", ext_id=27205)
    s.tv_lookup("show", ext_id=81189)

    total_movie_full = len([c for c in calls if c[0] == "GET" and c[1].endswith("/movie") and not c[2]])
    total_series_full = len([c for c in calls if c[0] == "GET" and c[1].endswith("/series") and not c[2]])

    assert total_movie_full == 1, f"Expected still 1 full /movie fetch across sync + lookup, got {total_movie_full}"
    assert total_series_full == 1, f"Expected still 1 full /series fetch across sync + lookup, got {total_series_full}"

    # 2. Test invalidation after delete
    was_dry = s.settings.all()["dry_run"]
    s.settings.update({"dry_run": False})
    # Add a mock movie to delete
    radarr_movies[:] = [x for x in radarr_movies if x.get("tmdbId") != 27205] + [{"id": 31, "tmdbId": 27205, "title": "Inception"}]
    s.tv_delete("movie", 27205, "", "Inception")
    s.settings.update({"dry_run": was_dry})

    # Cache for movie should be invalidated
    calls.clear()
    s.tv_lookup("movie", ext_id=27205)
    after_del_movie_full = len([c for c in calls if c[0] == "GET" and c[1].endswith("/movie") and not c[2]])
    assert after_del_movie_full == 1, f"Expected re-fetch after delete invalidation, got {after_del_movie_full}"

    print("shared library tests OK")

shared_library_tests()

def gzip_tests():
    import http.client, gzip
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_port)

    # 1. GET / with Accept-Encoding: gzip (ui.html is ~27KB > 1KB)
    conn.request("GET", "/", headers={"Accept-Encoding": "gzip"})
    r = conn.getresponse()
    headers = dict(r.getheaders())
    body = r.read()
    assert r.status == 200
    assert headers.get("Content-Encoding") == "gzip"
    assert "Accept-Encoding" in headers.get("Vary", "")
    assert headers.get("Content-Length") == str(len(body))
    decompressed = gzip.decompress(body)
    assert decompressed.startswith(b"<!doctype html>")
    assert len(body) < len(decompressed)

    # 2. GET / without Accept-Encoding
    conn.request("GET", "/")
    r = conn.getresponse()
    headers = dict(r.getheaders())
    body = r.read()
    assert r.status == 200
    assert "Content-Encoding" not in headers
    assert headers.get("Content-Length") == str(len(body))
    assert body.startswith(b"<!doctype html>")

    # 3. Small body (e.g. GET /health ~ 13 bytes) with Accept-Encoding: gzip -> not gzipped (< 1KB)
    conn.request("GET", "/health", headers={"Accept-Encoding": "gzip"})
    r = conn.getresponse()
    headers = dict(r.getheaders())
    body = r.read()
    assert r.status == 200
    assert "Content-Encoding" not in headers
    assert body == b'{"ok": true}'

    # 4. HEAD request on / with Accept-Encoding: gzip -> never gzipped, no body
    conn.request("HEAD", "/", headers={"Accept-Encoding": "gzip"})
    r = conn.getresponse()
    headers = dict(r.getheaders())
    body = r.read()
    assert r.status == 200
    assert "Content-Encoding" not in headers
    assert len(body) == 0

    # 5. 204 response (OPTIONS) with Accept-Encoding: gzip -> never gzipped
    conn.request("OPTIONS", "/api/tv/sync", headers={"Accept-Encoding": "gzip"})
    r = conn.getresponse()
    headers = dict(r.getheaders())
    body = r.read()
    assert r.status == 204
    assert "Content-Encoding" not in headers
    assert headers.get("Content-Length") == "0"
    assert len(body) == 0

    conn.close()
    print("gzip tests OK")

gzip_tests()

def guid_grouping_tests():
    assert app.external_num("81189") == 81189
    assert app.external_num("81189?lang=en") == 81189
    assert app.external_num("81189/1") == 81189
    assert app.external_num("movie/27205") == 27205
    assert app.external_num("  42 ") == 42
    assert app.external_num("nope") is None
    assert app.external_num(True) is None
    assert app.external_num(False) is None
    assert app.external_num(0) is None
    assert app.external_num(-3) is None
    assert app.external_num(None) is None
    assert app.external_num(12.5) is None

    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            plex = app.Plex("tok", sy.client_id, sy.state)
            plex._get_json = lambda url, **params: {"MediaContainer": {"Metadata": [{"Guid": [
                {"id": "tvdb://81189?lang=en"},
                {"id": "imdb://tt0903747"},
                {"id": "tmdb://movie/1396"},
                "nope",
                {"id": None},
                {"id": "tvdb://not-a-number"},
            ]}]}}
            assert plex.guids("rk1") == {"tvdb": "81189", "imdb": "tt0903747", "tmdb": "1396"}

            class P:
                def guids(self, rk):
                    return {
                        "good": {"tvdb": "81189"},
                        "dirty": {"tvdb": "305288?lang=en"},
                        "bad": {"tvdb": "nope"},
                    }[rk]
            sy.plex = P()
            summary = {"errors": []}
            grouped = sy._group_by({
                "good": {"title": "Breaking Bad", "users": {"a"}},
                "dirty": {"title": "Stranger Things", "users": {"b"}},
                "bad": {"title": "Mystery", "users": {"c"}},
            }, "tvdb", summary)
            assert set(grouped) == {81189, 305288}, grouped
            assert grouped[305288]["users"] == {"b"}
            assert summary["errors"] == []
            assert "Mystery" not in {v["title"] for v in grouped.values()}
        finally:
            sy.state.db.close()
    print("guid grouping tests OK")

guid_grouping_tests()

def watchlist_paging_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            plex = app.Plex("tok", sy.client_id, sy.state)
            calls = []

            def get_json(url, **params):
                assert "watchlist/all" in url
                start = int(params.get("X-Plex-Container-Start", 0))
                calls.append(start)
                if start == 0:
                    meta = [{"title": "skip-me", "type": "show"}, "junk"]
                    meta += [{"ratingKey": i, "title": f"T{i}", "type": "movie"} for i in range(1, 99)]
                    # 2 junk + 98 titles = 100. totalSize omitted, and one row has no ratingKey.
                    assert len(meta) == 100
                    return {"MediaContainer": {"totalSize": None, "Metadata": meta}}
                if start == 100:
                    return {"MediaContainer": {"Metadata": [
                        {"ratingKey": "last", "title": "Last", "type": "SHOW"},
                    ]}}
                raise AssertionError(f"unexpected page {start}")

            plex._get_json = get_json
            items = list(plex.own_watchlist())
            assert calls == [0, 100], calls
            assert [k for k, _, _ in items][0] == "1"
            assert items[-1][0] == "last" and items[-1][2] == "show"
            assert len(items) == 99  # 98 numbered + last; the row without ratingKey is skipped
            assert all(isinstance(t, str) for _, t, _ in items)

            spins = {"n": 0}

            def spin(url, **params):
                spins["n"] += 1
                return {"MediaContainer": {"totalSize": 10**9, "Metadata": []}}

            plex._get_json = spin
            assert list(plex.own_watchlist()) == []
            assert spins["n"] == 1

            repeats = {"n": 0}

            def repeat(url, **params):
                repeats["n"] += 1
                return {"MediaContainer": {"totalSize": 10**9, "Metadata": [
                    {"ratingKey": "same", "title": "Same", "type": "movie"},
                ] * 100}}

            plex._get_json = repeat
            assert [k for k, _, _ in plex.own_watchlist()] == ["same"] * 100
            assert repeats["n"] == 2  # second page repeats the first id and stops

            # Plex sending pages smaller than asked for must not cut the list
            # short while totalSize says there is more.
            small = []

            def small_pages(url, **params):
                start = int(params.get("X-Plex-Container-Start", 0))
                small.append(start)
                rows = [{"ratingKey": f"s{i}", "title": "S", "type": "movie"} for i in range(start, min(start + 50, 120))]
                return {"MediaContainer": {"totalSize": 120, "Metadata": rows}}

            plex._get_json = small_pages
            assert len(list(plex.own_watchlist())) == 120
            assert small == [0, 50, 100], small

            cursors = []

            def graphql(query, variables=None):
                variables = variables or {}
                cursors.append(variables.get("after"))
                if variables.get("after") == "c1":
                    return {"user": {"watchlist": {"nodes": [
                        {"id": "a", "title": "A", "type": "SHOW"},
                        {"title": "no-id", "type": "MOVIE"},
                        "x",
                    ], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}}
                return {"user": {"watchlist": {"nodes": [
                    {"id": "b", "title": "B", "type": "movie"},
                ], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}}

            plex._graphql = graphql
            got = list(plex.friend_watchlist("u"))
            assert [i[0] for i in got] == ["b", "a"], got
            assert cursors == [None, "c1"]

            plex._graphql = lambda *a, **k: {"user": None}
            try:
                list(plex.friend_watchlist("u"))
                raise AssertionError("null user should fail the friend's list")
            except RuntimeError:
                pass

            plex._graphql = lambda *a, **k: {"allFriendsV2": [
                {"user": {"id": "ok", "username": "mia"}},
                {"user": {"id": "", "username": "blank"}},
                "junk",
                {"user": {"username": "noid"}},
            ]}
            assert plex.friends() == [{"id": "ok", "username": "mia"}]

            sy.build()
            class P:
                def owner_name(self):
                    raise RuntimeError("plex-account-down")
                def own_watchlist(self):
                    raise AssertionError("owner list should not be read without a name")
                def friends(self):
                    return [{"id": "f1", "username": "mia"}]
                def server_usernames(self):
                    return {"mia"}
                def friend_watchlist(self, uid):
                    yield "9", "Show", "show"
            sy.plex = P()
            items = sy.collect()
            assert items["9"]["title"] == "Show" and "mia" in items["9"]["users"]
            assert sy.users[0]["status"] == "error"
            assert any(u["name"] == "mia" and u["status"] == "ok" for u in sy.users)

            class P2(P):
                def owner_name(self):
                    return "owner"
                def own_watchlist(self):
                    yield "1", "Owned", "movie"
                def server_usernames(self):
                    raise RuntimeError("users xml broke")
            sy.plex = P2()
            items = sy.collect()
            assert items["1"]["title"] == "Owned"
            assert "9" not in items  # friends skipped rather than opened to everyone
            assert all(u["role"] != "friend" for u in sy.users)
        finally:
            sy.state.db.close()
    print("watchlist paging tests OK")

watchlist_paging_tests()

def interval_limit_tests():
    with tempfile.TemporaryDirectory() as td:
        st = app.State(os.path.join(td, "state.db"))
        try:
            sett = app.Settings(st)
            sett.update({"interval_min": 10**400, "auto_fetch_free_gib": 10**12})
            assert sett.all()["interval_min"] == 10080
            # Only the sync interval is capped. A huge free-space threshold must not
            # be rewritten into a small one, or auto-fetch would start downloading.
            assert sett.all()["auto_fetch_free_gib"] == 10**12
            saved = json.loads(st.get("settings"))
            assert saved["interval_min"] == 10080
            # A value already stored before the cap still can't reach Event.wait.
            st.set("settings", json.dumps({"interval_min": 10**400}))
            assert sett.all()["interval_min"] == 10080
        finally:
            st.db.close()
    print("interval limit tests OK")

interval_limit_tests()

def handled_restore_tests():
    # A TV delete that Radarr refuses must put the title's old row back,
    # not erase its history.
    with tempfile.TemporaryDirectory() as td:
        st = app.State(os.path.join(td, "state.db"))
        try:
            st.mark("radarr", 7, "Seven", {"ann", "bob"}, "added")
            before = st.handled_row("radarr", 7)
            st.mark("radarr", 7, "Seven", set(), "deleted")
            st.restore_row("radarr", 7, before)
            assert st.handled_row("radarr", 7) == before
            st.mark("radarr", 8, "Eight", set(), "deleted")
            st.restore_row("radarr", 8, None)
            assert st.handled_row("radarr", 8) is None
        finally:
            st.db.close()
    print("handled restore tests OK")

handled_restore_tests()

def ntfy_subpath_tests():
    from unittest.mock import patch as _p
    with _p.object(app.requests, "post") as post:
        app.post_ntfy("https://host.lan/ntfy/house", "", "Added: X", "", "")
        assert post.call_args.args[0] == "https://host.lan/ntfy"
        assert post.call_args.kwargs["json"]["topic"] == "house"
        app.post_ntfy("https://ntfy.sh/house", "", "Added: X", "", "")
        assert post.call_args.args[0] == "https://ntfy.sh"
    print("ntfy subpath tests OK")

ntfy_subpath_tests()

def auto_fetch_order_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({
                "auto_fetch": True,
                "dry_run": False,
                "radarr_url": "http://localhost:7878",
                "radarr_api_key": "k",
                "radarr_search": True,
            })
            now = int(time.time())
            sy.state.db.execute(
                "INSERT INTO auto_fetch VALUES ('other-pending', 111, ?, 'pending')", (now,))
            sy.state.record_auto("mine", 222, "added")
            real = sy.state.auto_attempts

            def other_first(trigger):
                rows = list(real(trigger))
                return sorted(rows, key=lambda r: 0 if r[0] == "other-pending" else 1)

            sy.state.auto_attempts = other_first
            assert other_first("mine")[0][0] == "other-pending"
            assert sy.tv_auto_fetch(222, "mine")["status"] == "added"
            # A trigger we have never seen still yields to someone else's fresh pending row.
            assert sy.tv_auto_fetch(333, "new-one")["status"] == "quota-reached"
        finally:
            sy.state.db.close()
    print("auto-fetch order tests OK")

auto_fetch_order_tests()

def exclude_thread_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({"plex_token": "secret-plex-zzz"})
            sy.action = {"user": "a", "state": "running", "deleted": [], "untagged": [], "errors": [], "total": 1}
            sy.build = lambda: (_ for _ in ()).throw(RuntimeError("boom secret-plex-zzz"))
            sy._do_exclude("a", {"delete": [{"service": "sonarr", "id": 1, "title": "Show"}], "keep": []}, True)
            assert sy.action["state"] == "done"
            assert sy.action["errors"] and "secret-plex-zzz" not in sy.action["errors"][0]
            assert "boom" in sy.action["errors"][0]
        finally:
            sy.state.db.close()
    print("exclude thread tests OK")

exclude_thread_tests()

def exclude_race_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.action = {"state": "running", "user": "x", "deleted": [], "untagged": [], "errors": [], "total": 0}
            assert sy.exclude_user("newperson", False) is None
            assert "newperson" not in sy.settings.all()["user_block"].lower()
        finally:
            sy.state.db.close()
    s.action = {"state": "running", "user": "x", "deleted": [], "untagged": [], "errors": [], "total": 0}
    try:
        try:
            call("/api/users/somebody/exclude", {"delete": False})
            raise AssertionError("expected 409")
        except urllib.error.HTTPError as e:
            assert e.code == 409, e.code
        assert "somebody" not in s.settings.all()["user_block"].lower()
    finally:
        s.action = {"state": "done", "user": "x", "deleted": [], "untagged": [], "errors": [], "total": 0}
    print("exclude race tests OK")

exclude_race_tests()

def cache_lock_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({
                "dry_run": False,
                "radarr_url": "http://localhost:7878",
                "radarr_api_key": "k",
                "plex_token": "t",
            })
            sy._queue_cache = (time.time(), {"items": [1]})
            entered = []
            real_lock = sy.cache_lock

            class Wrap:
                def __enter__(self):
                    entered.append("lock")
                    return real_lock.__enter__()
                def __exit__(self, *args):
                    entered.append("unlock")
                    return real_lock.__exit__(*args)
                def locked(self):
                    return real_lock.locked()

            sy.cache_lock = Wrap()
            with patch.object(app.Arr, "find", return_value={"id": 3, "tmdbId": 9, "monitored": True, "hasFile": False}), \
                 patch.object(app.Arr, "queued", return_value=False), \
                 patch.object(app.Arr, "active_search_ids", return_value=set()), \
                 patch.object(app.Arr, "post", return_value={"id": 1}):
                assert sy.tv_search_again("movie", 9)["status"] == "searching"
            assert entered == ["lock", "unlock"], entered
            assert "_queue_cache" not in sy.__dict__

            events = []

            class Spy(dict):
                def clear(self):
                    events.append("clear")
                    dict.clear(self)

            class Wrap2(Wrap):
                def __enter__(self):
                    events.append("lock")
                    return real_lock.__enter__()
                def __exit__(self, *args):
                    events.append("unlock")
                    return real_lock.__exit__(*args)

            sy.cache_lock = Wrap2()
            sy._collection_cache = Spy({1: (0, {"collection": None})})
            sy._queue_cache = (1, {"items": []})
            with patch.object(app.Arr, "find", return_value={"id": 4, "tmdbId": 9, "title": "M"}), \
                 patch.object(app.Arr, "delete", return_value=None):
                res = sy.tv_delete("movie", 9, "", "M")
            assert res["deleted"] is True
            assert events[events.index("clear") - 1] == "lock", events
            assert sy._queue_cache is None
            assert sy._collection_cache == {}
        finally:
            sy.state.db.close()
    print("cache lock tests OK")

cache_lock_tests()

def collection_cache_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({"radarr_url": "http://localhost:7878", "radarr_api_key": "k"})
            now = time.time()
            cache = {i: (now - 1000, {"collection": None}) for i in range(30)}
            cache.update({10000 + i: (now, {"collection": i}) for i in range(210)})
            sy._collection_cache = cache

            def fake_req(self, method, url, params=None, **kw):
                if "/lookup/" in url:
                    return Resp(body={})
                return Resp(body=[])

            with patch.object(requests.Session, "request", fake_req):
                out = sy.tv_collection(424242)
            assert out == {"collection": None}
            stored = sy._collection_cache
            assert 424242 in stored
            assert all(k >= 10000 or k == 424242 for k in stored), sorted(stored)[:5]
            assert len(stored) <= 200, len(stored)
        finally:
            sy.state.db.close()
    print("collection cache tests OK")

collection_cache_tests()

def collection_lookup_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({"radarr_url": "http://localhost:7878", "radarr_api_key": "k"})

            def fake_req(self, method, url, params=None, **kw):
                if "/lookup/" in url:
                    return Resp(body=[{"collection": {"tmdbId": 9, "title": "Saga"}}])
                if url.endswith("/collection"):
                    assert params["tmdbId"] == 9
                    return Resp(body=[{"title": "Saga", "movies": [
                        {"tmdbId": 1, "title": "One", "year": 2001, "isExisting": False}]}])
                if url.endswith("/movie"):
                    return Resp(body=[{"collection": ["not-a-dict"]}])
                return Resp(body=[])

            with patch.object(requests.Session, "request", fake_req):
                out = sy.tv_collection(77)
            assert out["collection"]["title"] == "Saga", out
            assert [m["title"] for m in out["collection"]["movies"]] == ["One"]
        finally:
            sy.state.db.close()
    print("collection lookup tests OK")

collection_lookup_tests()

def subtitle_shape_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({
                "radarr_url": "http://localhost:7878", "radarr_api_key": "k",
                "sonarr_url": "http://localhost:8989", "sonarr_api_key": "k",
                "bazarr_url": "http://localhost:6767", "bazarr_api_key": "bz",
            })
            release = "Movie.2020.1080p.BluRay"

            def fake_get(url, params=None, headers=None, timeout=None, **kw):
                return Resp(body={"data": [{
                    "provider": "opensubtitles", "language": "en", "score": 10,
                    "release_info": release, "subtitle": "P",
                }]})

            def fake_req(self, method, url, params=None, **kw):
                if url.endswith("/movie"):
                    return Resp(body=[{"id": 7, "tmdbId": 5, "title": "M"}])
                if url.endswith("/series"):
                    return Resp(body=[{"id": 8, "tvdbId": 9, "title": "S"}])
                if url.endswith("/episode"):
                    return Resp(body={"id": 3, "seasonNumber": 1, "episodeNumber": 2})
                return Resp(body=[])

            with patch.object(requests.Session, "request", fake_req), \
                 patch.object(app.requests, "get", fake_get):
                movie = sy.tv_subtitle_search("movie", tmdb=5)
                assert movie["results"][0]["release"] == release, movie
                ep = sy.tv_subtitle_search("episode", tvdb=9, season=1, episode=2)
                assert ep["results"][0]["release"] == release
        finally:
            sy.state.db.close()
    print("subtitle shape tests OK")

subtitle_shape_tests()

def delete_rollback_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({"radarr_url": "http://localhost:7878", "radarr_api_key": "k", "dry_run": False})
            order = []

            def spy_delete(self, obj):
                order.append(("delete", sy.state.is_handled("radarr", 9)))
                raise app.ArrError(500, "down")

            with patch.object(app.Arr, "find", return_value={"id": 4, "tmdbId": 9, "title": "M"}), \
                 patch.object(app.Arr, "delete", spy_delete):
                try:
                    sy.tv_delete("movie", 9, "", "M")
                    raise AssertionError("expected ArrError")
                except app.ArrError:
                    pass
            assert order == [("delete", True)]
            assert not sy.state.is_handled("radarr", 9)

            with patch.object(app.Arr, "find", return_value={"id": 4, "tmdbId": "9", "title": "M"}), \
                 patch.object(app.Arr, "delete", return_value=None):
                res = sy.tv_delete("movie", 9, "", "M")
            assert res["deleted"] is True
            assert sy.state.deleted_users("radarr", 9) == set()
        finally:
            sy.state.db.close()
    print("delete rollback tests OK")

delete_rollback_tests()

def lookup_shape_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({
                "sonarr_url": "http://localhost:8989", "sonarr_api_key": "k",
                "radarr_url": "http://localhost:7878", "radarr_api_key": "k",
                "dry_run": False,
            })
            show = {"title": "Odd Show", "tvdbId": 55, "genres": ["Drama"],
                    "originalLanguage": {"name": "English"}}
            with patch.object(app.Arr, "find", return_value=None), \
                 patch.object(app.Arr, "get", return_value=show), \
                 patch.object(app.Arr, "quality_profile_id", return_value=1), \
                 patch.object(app.Arr, "root_folder", return_value="/tv"), \
                 patch.object(app.Arr, "tag_ids", return_value=[]), \
                 patch.object(app.Arr, "post", return_value={"id": 1}):
                sy._ai_candidate_pool = [{"kind": "movie", "tmdb": 1}]
                out = sy.tv_request("show", 55, "ada")
                assert "_ai_candidate_pool" not in sy.__dict__   # an add drops the AI pool too
            assert out["status"] == "added" and out["title"] == "Odd Show", out

            with patch.object(app.Arr, "find", return_value=None), \
                 patch.object(app.Arr, "get", return_value=["nope"]):
                try:
                    sy.tv_request("movie", 1, "ada")
                    raise AssertionError("expected LookupError")
                except LookupError as e:
                    assert "couldn't find" in str(e)

            summary = {"errors": [], "added_series": []}
            sy.cfg = app.Config(sy.settings.all())
            sy.sonarr = app.Arr("Sonarr", sy.cfg.sonarr)
            with patch.object(sy, "_group_by", return_value={56: {"title": "Odd Show", "users": {"ada"}}}), \
                 patch.object(sy, "_library", return_value={}), \
                 patch.object(sy, "_sonarr_ctx", return_value={
                     "profile": 1, "root": "/tv", "anime_root": None,
                     "anime_profile": 1, "lang_profile": None}), \
                 patch.object(app.Arr, "get", return_value=show), \
                 patch.object(app.Arr, "post", return_value={"id": 1}), \
                 patch.object(app.Arr, "tag_ids", return_value=[]):
                sy._sync_sonarr({}, summary)
            assert summary["added_series"] == ["Odd Show"], summary
            assert summary["errors"] == []
        finally:
            sy.state.db.close()
    print("lookup shape tests OK")

lookup_shape_tests()

def profile_shape_tests():
    cfg = type("C", (), {"url": "http://localhost:7878", "api_key": "k",
                         "quality_profile": "", "root_folder": ""})()
    arr = app.Arr("Radarr", cfg)
    with patch.object(arr, "get", return_value=[{"id": 1}, {"id": 2, "name": "HD"}]):
        assert arr.quality_profile_id() == 1
        assert arr.quality_profile_id("hd") == 2
    with patch.object(arr, "get", return_value={"id": 3, "name": "Any"}):
        assert arr.quality_profile_id() == 3
    with patch.object(arr, "get", return_value=[{"id": 9}, {"path": "/tv"}, {"path": None}, "nope"]):
        assert arr.root_folder() == "/tv"
    print("profile shape tests OK")

profile_shape_tests()

def queue_shape_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            class Q:
                def queue_records(self, **params):
                    return [
                        {"movieId": 5, "status": "downloading", "size": "1000", "sizeleft": "250",
                         "movie": {"title": "M", "tmdbId": 5},
                         "episode": {"seasonNumber": "1", "episodeNumber": "4"}},
                        {"movieId": 6, "status": "queued", "size": "nope", "sizeleft": True,
                         "movie": {"title": "N", "tmdbId": 6},
                         "episode": {"seasonNumber": 1, "episodeNumber": "nope"}},
                    ]
            out = {x["tmdb"]: x for x in sy._queue_of(Q(), "movie")}
            assert out[5]["size"] == 1000 and out[5]["progress"] == 75.0 and out[5]["detail"] == "S01E04", out[5]
            assert out[6]["size"] == 0 and out[6]["progress"] == 0 and out[6]["detail"] == ""
        finally:
            sy.state.db.close()
    print("queue shape tests OK")

queue_shape_tests()

def anime_shape_tests():
    assert app.is_anime({"genres": ["Animation"], "originalLanguage": "Japanese"})
    assert app.is_anime({"genres": "Anime"})
    assert not app.is_anime({"genres": "Drama"})
    assert not app.is_anime({"genres": 5, "originalLanguage": {"name": "Japanese"}})
    assert not app.is_anime(None)
    print("anime shape tests OK")

anime_shape_tests()

def sync_secret_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            secret = "plex-secret-xyz"
            sy.settings.update({
                "plex_token": secret,
                "sonarr_url": "http://localhost:8989",
                "sonarr_api_key": "k",
            })

            def boom():
                raise RuntimeError("failed " + secret)

            sy._last_ping = time.time()
            with patch.object(sy, "collect", boom):
                summary = sy._run_once()
            blob = " ".join(summary["errors"])
            assert secret not in blob, blob
            assert "[REDACTED]" in blob, blob
            assert secret not in json.dumps(sy.last_run)
        finally:
            sy.state.db.close()
    print("sync secret tests OK")

sync_secret_tests()

def maintenance_tests():
    now = int(time.time())
    with tempfile.TemporaryDirectory() as td:
        old_path = os.path.join(td, "old.db")
        raw = app.sqlite3.connect(old_path)
        raw.execute("CREATE TABLE guid_cache (rating_key TEXT PRIMARY KEY, guids TEXT)")
        raw.execute("INSERT INTO guid_cache VALUES ('rk', ?)", ('{"tmdb": "5"}',))
        raw.commit()
        raw.close()
        upgraded = app.State(old_path)
        try:
            assert upgraded.cached_guids("rk")["tmdb"] == "5"
            used = upgraded.db.execute("SELECT last_used FROM guid_cache WHERE rating_key='rk'").fetchone()[0]
            assert used and used >= now
            cols = {row[1] for row in upgraded.db.execute("PRAGMA table_info(guid_cache)")}
            assert "last_used" in cols
        finally:
            upgraded.db.close()

    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            assert sy.state.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
            st = sy.state
            st.cache_guids("fresh", {"tmdb": "1"})
            st.db.execute(
                "INSERT INTO guid_cache (rating_key, guids, last_used) VALUES (?,?,?)",
                ("stale", "{}", now - (app.GUID_KEEP_DAYS + 5) * 86400),
            )
            st.db.commit()

            def age_auto(trigger, tmdb, status, ts):
                st.record_auto(trigger, tmdb, status)
                st.db.execute("UPDATE auto_fetch SET ts=? WHERE trigger=?", (ts, trigger))
                st.db.commit()

            age_auto("old-added", 1, "added", now - 9 * 86400)
            age_auto("week-added", 2, "added", now - 6 * 86400)
            age_auto("edge", 3, "quota-reached", now - app.AUTO_FETCH_KEEP_DAYS * 86400)
            age_auto("just-over", 4, "low-space", now - app.AUTO_FETCH_KEEP_DAYS * 86400 - 1)
            age_auto("pending-new", 5, "pending", now - 3600)

            def age_handled(service, ext_id, title, result, ts):
                st.mark(service, ext_id, title, {"ada"}, result)
                st.db.execute(
                    "UPDATE handled SET ts=? WHERE service=? AND ext_id=?", (ts, service, ext_id))
                st.db.commit()

            old = now - (app.HANDLED_KEEP_DAYS + 20) * 86400
            edge_h = now - app.HANDLED_KEEP_DAYS * 86400
            age_handled("radarr", 1, "Gone added", "added", old)
            age_handled("radarr", 2, "Still wanted", "added", old)
            age_handled("radarr", 3, "Deleted stays", "deleted", old)
            age_handled("radarr", 4, "Deleted left", "deleted", old)
            age_handled("radarr", 5, "Already there", "already-present", old)
            age_handled("radarr", 6, "Young gone", "already-present", now - 10 * 86400)
            age_handled("radarr", 7, "Edge kept", "added", edge_h)
            age_handled("sonarr", 9, "No fresh wants", "added", old)
            age_handled("radarr", 8, "Requested gone", "requested", old)
            st.set_wants("radarr", {
                2: {"users": {"ada"}},
                3: {"users": {"ada"}},
                5: {"users": {"ada"}},
            })

            sy.tv_logs.append({"ts": now - (app.TV_LOG_KEEP_DAYS + 1) * 86400, "message": "old"})
            sy.tv_logs.append({"ts": now, "message": "new"})
            sy.tv_perf.append({"ts": now - (app.TV_LOG_KEEP_DAYS + 2) * 86400, "message": "old-perf"})
            sy.tv_perf.append({"ts": now, "message": "new-perf"})
            sy.tv_log_rates["old-ip"] = [now - 120]
            sy.tv_log_rates["new-ip"] = [now]

            counts = st.prune(now)
            assert st.cached_guids("fresh")["tmdb"] == "1"
            assert st.cached_guids("stale") is None
            left_auto = {row[0] for row in st.db.execute("SELECT trigger FROM auto_fetch")}
            assert left_auto == {"week-added", "edge", "pending-new"}, left_auto
            left_ids = {(row[0], row[1]) for row in st.db.execute("SELECT service, ext_id FROM handled")}
            assert left_ids == {("radarr", 2), ("radarr", 3), ("radarr", 4), ("radarr", 5), ("radarr", 6), ("radarr", 7), ("sonarr", 9)}, left_ids
            assert counts["guid"] >= 1 and counts["auto_fetch"] == 2 and counts["handled"] == 2

            # A wants refresh older than the freshness window must not look like "everyone removed it".
            st.db.execute("UPDATE kv SET v=? WHERE k='wants_at_radarr'", (str(now - app.WANTS_FRESH_SECONDS - 5),))
            st.db.commit()
            age_handled("radarr", 11, "Stale snapshot", "deleted", old)
            again = st.prune(now)
            assert st.handled_row("radarr", 11) is not None
            assert again["handled"] == 0

            mem = sy.prune_tv_state(now)
            assert [e["message"] for e in sy.tv_logs] == ["new"]
            assert [e["message"] for e in sy.tv_perf] == ["new-perf"]
            assert "old-ip" not in sy.tv_log_rates and sy.tv_log_rates["new-ip"] == [now]
            assert mem["logs"] == 2 and mem["ips"] == 1

            with patch.object(app.log, "info") as info:
                first = sy.maintain(now)
            assert first["vacuumed"] is True
            assert any(str(c.args[0]).startswith("Cleanup:") for c in info.call_args_list)
            assert sy.maintain(now + 10) is None
            st.db.execute(
                "INSERT INTO guid_cache (rating_key, guids, last_used) VALUES (?,?,?)",
                ("later", "{}", now - (app.GUID_KEEP_DAYS + 1) * 86400),
            )
            st.db.commit()
            assert sy.maintain(now + 10) is None
            # Don't read it through cached_guids: that stamps last_used and would keep the row.
            assert st.db.execute("SELECT guids FROM guid_cache WHERE rating_key='later'").fetchone()[0] == "{}"
            nxt = sy.maintain(now + app.MAINTAIN_INTERVAL)
            assert nxt and nxt["vacuumed"] is False and nxt["guid"] >= 1
            assert st.db.execute("SELECT 1 FROM guid_cache WHERE rating_key='later'").fetchone() is None
            week = sy.maintain(now + app.MAINTAIN_INTERVAL + app.VACUUM_INTERVAL)
            assert week["vacuumed"] is True

            # An empty watchlist that was actually read drops wants; a failed read does not.
            sy.settings.update({
                "plex_token": "t",
                "sonarr_url": "http://localhost:8989",
                "sonarr_api_key": "k",
                "dry_run": False,
            })
            age_handled("sonarr", 42, "Left the list", "deleted", old)
            st.set_wants("sonarr", {42: {"users": {"ada"}}})

            def collect_ok():
                sy.users = [{"name": "ada", "role": "owner", "items": 0, "status": "ok"}]
                return {}

            sy._last_ping = time.time()
            with patch.object(sy, "collect", collect_ok):
                sy.run_once()
            assert sy.state.wanters("sonarr", 42) == set()
            # Its deleted row stays even then: it is what stops a re-download.
            st.prune(int(time.time()))
            assert st.handled_row("sonarr", 42) is not None

            age_handled("sonarr", 43, "Unreadable", "deleted", old)
            st.set_wants("sonarr", {43: {"users": {"ada"}}})

            def collect_err():
                sy.users = [{"name": "ada", "role": "owner", "items": None, "status": "error"}]
                return {}

            with patch.object(sy, "collect", collect_err):
                sy.run_once()
            assert sy.state.wanters("sonarr", 43) == {"ada"}
            assert st.handled_row("sonarr", 43) is not None
        finally:
            sy.state.db.close()
    print("maintenance tests OK")

maintenance_tests()

def library_generation_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            started = threading.Event()
            release = threading.Event()

            class Slow:
                def get(self, path):
                    started.set()
                    assert release.wait(3)
                    return [{"tmdbId": 5, "hasFile": True}]

            before = sy._library_gen
            worker = threading.Thread(target=lambda: sy._library(Slow(), "movie", fresh=True))
            worker.start()
            assert started.wait(2)
            sy._invalidate_library("movie")
            assert sy._library_gen == before + 1
            release.set()
            worker.join(3)
            assert not worker.is_alive()
            assert "movie" not in sy.__dict__.get("_library_cache", {})

            class Fast:
                def get(self, path):
                    return [{"tmdbId": 6, "hasFile": False}]

            out = sy._library(Fast(), "movie", fresh=True)
            assert out[6] == ("requested", True)
            assert sy._library_cache["movie"][1][6][0] == "requested"
            sy._invalidate_library()
            assert "movie" not in sy._library_cache
            assert sy._library_gen == before + 2
        finally:
            sy.state.db.close()
    print("library generation tests OK")

library_generation_tests()

def notify_tests():
    head, body = app.notification_text("added", "Inception", 2010, who="aggelos")
    assert head == "Added: Inception (2010)" and body == "Requested by aggelos"
    head, body = app.notification_text("downloaded", "Breaking Bad", "2008", detail="2 episodes")
    assert head == "Downloaded: Breaking Bad (2008)" and body == "2 episodes"
    head, body = app.notification_text("failed", "Nope", detail="Download stalled")
    assert head == "Failed: Nope" and body == "Download stalled"
    head, body = app.notification_text("ready", "Inception", 2010, detail="2160p HDR · Dolby Atmos · Greek subtitles available")
    assert head == "Ready: Inception (2010)" and "Greek subtitles available" in body
    head, body = app.notification_text("discovery", "New Film", 2026, who="Tom Hanks")
    assert head == "New from Tom Hanks: New Film (2026)"
    one = app.group_imports([{
        "eventType": "downloadFolderImported", "seriesId": 1,
        "series": {"title": "Breaking Bad", "year": 2008, "tvdbId": 81189},
        "episode": {"seasonNumber": 1, "episodeNumber": 4},
    }], "show")
    assert one[0]["detail"] == "S01E04"
    assert app.group_imports([{"eventType": "grab", "seriesId": 1, "series": {"title": "X", "tvdbId": 1}}], "show") == []

    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            hook = "https://discord.com/api/webhooks/9/supersecret"
            sy.settings.update({
                "ntfy_url": "https://ntfy.sh/house",
                "ntfy_token": "tk_secret",
                "discord_webhook": hook,
                "dry_run": False,
                "notify_added": True,
                "notify_downloaded": True,
                "notify_failed": True,
                "tag_by_user": False,
                "radarr_url": "http://localhost:7878",
                "radarr_api_key": "k",
                "plex_token": "t",
            })
            pub = sy.settings.public()
            blob = json.dumps(pub)
            assert "supersecret" not in blob and "tk_secret" not in blob
            assert pub["discord_webhook_set"] and pub["ntfy_token_set"]
            assert "discord_webhook" not in pub and "ntfy_token" not in pub
            sy.settings.update({"discord_webhook": ""})
            assert sy.settings.all()["discord_webhook"] == hook

            jobs = []
            sy._spawn_notify = jobs.append
            sy.notify("added", "Inception", year=2010, who="aggelos", poster="https://img.example/p.jpg",
                      dedupe="added:radarr:1")
            sy.notify("added", "Inception", year=2010, who="aggelos", dedupe="added:radarr:1")
            assert len(jobs) == 1
            assert jobs[0]["title"] == "Added: Inception (2010)"
            assert jobs[0]["body"] == "Requested by aggelos"
            assert jobs[0]["poster"] == "https://img.example/p.jpg"

            sy.settings.update({"dry_run": True})
            with patch.object(app.log, "info") as info:
                sy.notify("added", "Heat", year=1995, who="maria", dedupe="added:radarr:2")
                sy.notify("added", "Heat", year=1995, who="maria", dedupe="added:radarr:2")
            assert len(jobs) == 1
            assert sum("[dry-run] notify" in str(c.args[0]) for c in info.call_args_list) == 1
            sy.settings.update({"dry_run": False})
            sy.notify("added", "Heat", year=1995, who="maria", dedupe="added:radarr:2")
            assert len(jobs) == 2 and jobs[1]["title"] == "Added: Heat (1995)"

            sent = []

            class Ok:
                status_code = 200

            def post(url, json=None, headers=None, timeout=None, **kw):
                sent.append({"url": url, "json": json, "headers": headers or {}, "timeout": timeout})
                return Ok()

            with patch("app.requests.post", post):
                assert sy._deliver(jobs[0], retries=1) is None
            ntfy = next(x for x in sent if (x["json"] or {}).get("topic") == "house")
            assert ntfy["json"]["title"] == "Added: Inception (2010)"
            assert ntfy["json"]["attach"] == ntfy["json"]["icon"] == "https://img.example/p.jpg"
            assert ntfy["headers"]["Authorization"] == "Bearer tk_secret" and ntfy["timeout"] == 10
            disc = next(x for x in sent if x["url"] == hook)
            assert disc["json"]["embeds"][0]["thumbnail"]["url"] == "https://img.example/p.jpg"
            assert disc["json"]["embeds"][0]["description"] == "Requested by aggelos"

            def boom(url, json=None, headers=None, timeout=None, **kw):
                raise requests.ConnectionError("POST " + hook)

            with patch("app.requests.post", boom), patch("app.time.sleep", lambda _s: None), \
                 patch.object(app.log, "warning") as warn:
                err = sy._deliver({"ntfy_url": "", "ntfy_token": "", "discord_webhook": hook,
                                   "title": "Failed: Inception", "body": "Download stalled", "poster": ""}, retries=3)
            assert isinstance(err, str) and "supersecret" not in err

            class Redirect:
                status_code = 302

            with patch("app.requests.post", lambda *a, **k: Redirect()), patch("app.time.sleep", lambda _s: None):
                err = sy._deliver({"ntfy_url": "https://ntfy.example/house", "ntfy_token": "",
                                   "discord_webhook": "", "title": "Hi", "body": "", "poster": ""}, retries=1)
            assert isinstance(err, str) and "302" in err
            logged = " ".join(str(c.args) for c in warn.call_args_list)
            assert "supersecret" not in logged and "[REDACTED]" in logged

            class Hist:
                def __init__(self):
                    self.records = []

                def get(self, path, **params):
                    assert path == "/history" and params["sortKey"] == "date" and params["eventType"] == 3
                    return {"records": list(self.records)}

            def ep(i, n):
                return {"id": i, "eventType": "downloadFolderImported", "seriesId": 1,
                        "series": {"title": "Breaking Bad", "year": 2008, "tvdbId": 81189,
                                   "images": [{"coverType": "poster", "remoteUrl": "https://img.example/bb.jpg"}]},
                        "episode": {"seasonNumber": 1, "episodeNumber": n}}

            hist = Hist()
            hist.records = [ep(10, 3), ep(9, 2)]
            sy.sonarr = hist
            sy.radarr = None
            before = len(jobs)
            sy._notify_imports()
            assert len(jobs) == before and sy.state.get("history_cursor_sonarr") == "10"
            hist.records = [
                {"id": 13, "eventType": "grab", "seriesId": 1,
                 "series": {"title": "Breaking Bad", "year": 2008, "tvdbId": 81189}},
                ep(12, 2), ep(11, 1), ep(10, 3),
            ]
            sy._notify_imports()
            assert len(jobs) == before + 1
            assert jobs[-1]["title"] == "Downloaded: Breaking Bad (2008)"
            assert jobs[-1]["body"] == "2 episodes" and jobs[-1]["poster"] == "https://img.example/bb.jpg"
            assert sy.state.get("history_cursor_sonarr") == "13"
            sy._notify_imports()
            assert len(jobs) == before + 1

            class Movies:
                def __init__(self):
                    self.records = []

                def get(self, path, **params):
                    return {"records": list(self.records)}

            movies = Movies()
            movies.records = [{"id": 4, "eventType": "downloadFolderImported", "movieId": 2,
                               "movie": {"title": "Inception", "year": 2010, "tmdbId": 27205}}]
            sy.radarr = movies
            sy._notify_imports()
            assert len(jobs) == before + 1 and sy.state.get("history_cursor_radarr") == "4"
            movies.records = [{"id": 5, "eventType": "downloadFolderImported", "movieId": 2,
                               "movie": {"title": "Inception", "year": 2010, "tmdbId": 27205,
                                         "images": [{"coverType": "poster", "remoteUrl": "https://img.example/i.jpg"}]}}]
            sy._notify_imports()
            assert jobs[-1]["title"] == "Downloaded: Inception (2010)"
            assert jobs[-1]["poster"] == "https://img.example/i.jpg" and len(jobs) == before + 2
            sy._notify_imports()
            assert len(jobs) == before + 2

            sy.sonarr = None
            sy.radarr = object()

            def queued(arr, kind):
                assert kind == "movie"
                return [{"title": "Inception", "year": 2010, "tmdb": 27205, "status": "stalled",
                         "poster": "https://img.example/i.jpg"}]

            with patch.object(sy, "_queue_of", queued):
                sy._notify_queue()
                sy._notify_queue()
            stalled = [j for j in jobs if j["body"] == "Download stalled"]
            assert len(stalled) == 1 and stalled[0]["title"] == "Failed: Inception (2010)"

            class P:
                def guids(self, rk):
                    return {"tmdb": "77"}

            sy.plex = P()
            sy.cfg = app.Config(sy.settings.all())
            sy.radarr = app.Arr("Radarr", sy.cfg.radarr)

            def lookup(self, path, **params):
                return {"title": "Inception", "year": 2010, "tmdbId": 77,
                        "images": [{"coverType": "poster", "remoteUrl": "https://img.example/p.jpg"}]}

            def fail_post(self, path, body, retries=4):
                raise app.ArrError(400, "nope")

            summary = {"added_movies": [], "errors": []}
            with patch.object(sy, "_library", return_value={}), \
                 patch.object(app.Arr, "quality_profile_id", return_value=1), \
                 patch.object(app.Arr, "root_folder", return_value="/movies"), \
                 patch.object(app.Arr, "get", lookup), \
                 patch.object(app.Arr, "post", fail_post):
                sy._sync_radarr({"rk": {"title": "Inception", "type": "movie", "users": {"maria"}}}, summary)
                sy._sync_radarr({"rk": {"title": "Inception", "type": "movie", "users": {"maria"}}}, summary)
            add_fails = [j for j in jobs if "nope" in (j["body"] or "")]
            assert len(add_fails) == 1 and len(summary["errors"]) == 2
            assert not sy.state.is_handled("radarr", 77)

            def ok_post(self, path, body, retries=4):
                return {"id": 1}

            summary2 = {"added_movies": [], "errors": []}
            with patch.object(sy, "_library", return_value={}), \
                 patch.object(app.Arr, "quality_profile_id", return_value=1), \
                 patch.object(app.Arr, "root_folder", return_value="/movies"), \
                 patch.object(app.Arr, "get", lookup), \
                 patch.object(app.Arr, "post", ok_post):
                sy._sync_radarr({"rk": {"title": "Inception", "type": "movie", "users": {"maria"}}}, summary2)
            added = [j for j in jobs if j["title"] == "Added: Inception (2010)" and "maria" in j["body"]]
            assert added and added[-1]["poster"] == "https://img.example/p.jpg"
            assert summary2["added_movies"] == ["Inception"]

            notes = []
            real_notify = sy.notify

            def watch_notify(*a, **k):
                notes.append((a, k))
                return real_notify(*a, **k)

            sy.notify = watch_notify
            with patch.object(app.Arr, "find", return_value=None), \
                 patch.object(app.Arr, "get", lookup), \
                 patch.object(app.Arr, "quality_profile_id", return_value=1), \
                 patch.object(app.Arr, "root_folder", return_value="/movies"), \
                 patch.object(app.Arr, "post", ok_post):
                res = sy.tv_request("movie", 88, "nikos")
            assert res["status"] == "added" and res["title"]
            assert notes[-1][0][0] == "added" and notes[-1][1]["who"] == "nikos"

            sy.settings.update({"notify_failed": False})
            n = len(jobs)
            sy.notify("failed", "Inception", detail="Download failed", dedupe="queue:radarr:1:failed")
            assert len(jobs) == n
        finally:
            sy.state.db.close()

    page = urllib.request.urlopen(base + "/").read().decode()
    assert 'name="ntfy_url"' in page and 'name="discord_webhook"' in page and 'name="notify_downloaded"' in page
    assert 'name="notify_discovery"' in page

    class Ok:
        status_code = 200

    seen = []

    def post(url, json=None, headers=None, timeout=None, **kw):
        seen.append((url, json, headers, timeout))
        return Ok()

    with patch("app.requests.post", post):
        res = call("/api/test/notify", {"channel": "ntfy", "ntfy_url": "https://ntfy.example/demo", "ntfy_token": "tk_test"})
    assert res["ok"] is True, res
    assert seen[0][1]["topic"] == "demo" and seen[0][1]["message"].startswith("Test notification")
    assert seen[0][2]["Authorization"] == "Bearer tk_test" and seen[0][3] == 10
    missing = call("/api/test/notify", {"channel": "discord"})
    assert missing["ok"] is False and "required" in missing["error"]
    code, _raw = send_custom_post(base, "/api/test/notify", json.dumps({"channel": "sms"}).encode())
    assert code == 400
    print("notify tests OK")

notify_tests()

def health_tests():
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({
                "plex_token": "plex-secret-token",
                "sonarr_url": "http://sonarr.internal:8989",
                "sonarr_api_key": "sonarr-secret",
                "radarr_url": "http://radarr.internal:7878",
                "radarr_api_key": "radarr-secret",
                "bazarr_url": "http://bazarr.internal:6767",
                "bazarr_api_key": "bazarr-secret",
                "interval_min": 15,
                "health_stale_factor": 3,
            })
            seen = []

            def get(url, headers=None, timeout=None, **kw):
                seen.append((url, headers or {}, timeout))
                if url.endswith("/ping"):
                    return Resp(200, {})
                if ":8989" in url:
                    return Resp(200, {"version": "4"})
                if ":7878" in url:
                    raise requests.ConnectTimeout("timed out talking to radarr.internal")
                if ":6767" in url:
                    return Resp(503, {"error": "nope"})
                raise AssertionError(url)

            now = 1_700_000_000
            with patch("app.requests.get", get):
                body = sy.health_report(now=now)
            blob = json.dumps(body)
            for secret in ("plex-secret-token", "sonarr-secret", "radarr-secret", "bazarr-secret",
                           "internal", "http", "8989", "7878", "6767"):
                assert secret not in blob, secret
            assert set(body["services"]) == {"plex", "sonarr", "radarr", "bazarr"}
            assert body["services"]["plex"]["status"] == "up"
            assert body["services"]["sonarr"]["status"] == "up"
            assert type(body["services"]["sonarr"]["latency_ms"]) is int
            assert body["services"]["radarr"] == {"status": "down", "latency_ms": None}
            assert body["services"]["bazarr"]["status"] == "down"
            assert type(body["services"]["bazarr"]["latency_ms"]) is int
            assert body["status"] == "degraded"
            assert body["version"] == app.VERSION
            assert body["last_sync"] is None and body["last_sync_age_s"] is None and body["last_sync_errors"] == 0
            ping = next(x for x in seen if x[0].endswith("/ping"))
            assert ping[0] == "https://plex.tv/api/v2/ping"
            assert ping[1].get("X-Plex-Token") == "plex-secret-token" and "plex-secret-token" not in ping[0]
            assert ping[2] == 3
            n = len(seen)
            with patch("app.requests.get", get):
                again = sy.health_report(now=now + 10)
            assert len(seen) == n and again["services"]["plex"]["status"] == "up"
            with patch("app.requests.get", get):
                sy.health_report(now=now + app.HEALTH_CACHE_S)
            assert len(seen) == n * 2

            def up(url, headers=None, timeout=None, **kw):
                return Resp(200, {"version": "1"})

            sy._health_cache = None
            sy.state.set("last_sync_ok", str(now - 60))
            sy.state.set("last_sync_errors", "0")
            with patch("app.requests.get", up):
                ok = sy.health_report(now=now)
            assert ok["status"] == "ok" and ok["last_sync_age_s"] == 60 and ok["last_sync_errors"] == 0

            max_age = 3 * 15 * 60
            sy._health_cache = None
            sy.state.set("last_sync_ok", str(now - max_age))
            with patch("app.requests.get", up):
                assert sy.health_report(now=now)["status"] == "ok"
            sy._health_cache = None
            sy.state.set("last_sync_ok", str(now - max_age - 1))
            with patch("app.requests.get", up):
                stale = sy.health_report(now=now)
            assert stale["status"] == "degraded" and stale["last_sync_age_s"] == max_age + 1

            sy._health_cache = None
            sy.state.set("last_sync_ok", str(now - 10))
            sy.state.set("last_sync_errors", "2")
            with patch("app.requests.get", up):
                bad = sy.health_report(now=now)
            assert bad["status"] == "ok" and bad["last_sync_errors"] == 2  # reported, not an outage

            sy._health_cache = None
            sy.state.set("last_sync_errors", "0")

            def down(url, headers=None, timeout=None, **kw):
                raise requests.ConnectionError("nope http://secret.internal")

            with patch("app.requests.get", down):
                dead = sy.health_report(now=now)
            assert dead["status"] == "down"
            dead_blob = json.dumps(dead)
            assert "secret" not in dead_blob and "internal" not in dead_blob and "http" not in dead_blob

            sy.settings.update({"bazarr_url": ""})
            sy._health_cache = None
            with patch("app.requests.get", up):
                no_bz = sy.health_report(now=now)
            assert set(no_bz["services"]) == {"plex", "sonarr", "radarr"}

            bare = app.Syncer(os.path.join(td, "bare"))
            try:
                bare.settings.update({
                    "sonarr_url": "", "radarr_url": "", "bazarr_url": "", "plex_token": "",
                })
                with patch("app.requests.get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("probed"))):
                    empty = bare.health_report(now=now)
                assert empty["status"] == "ok" and empty["services"] == {}
                assert empty["last_sync"] is None and empty["last_sync_errors"] == 0
                assert empty["version"] == app.VERSION
            finally:
                bare.state.db.close()

            sy._record_sync_health({"skipped": "Sign in"})
            assert sy.state.get("last_sync_ok") == str(now - 10)
            sy._record_sync_health({"errors": ["a", "b"]}, now=50)
            assert sy.state.get("last_sync_errors") == "2" and sy.state.get("last_sync_ok") == str(now - 10)
            sy._record_sync_health({"errors": []}, now=80)
            assert sy.state.get("last_sync_ok") == "80" and sy.state.get("last_sync_errors") == "0"
            sy.settings.update({"health_stale_factor": 99999})
            assert sy.settings.all()["health_stale_factor"] == 48

            srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(sy, "pw"))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base_h = f"http://127.0.0.1:{srv.server_port}"
            try:
                sy._health_cache = None
                sy._health_rates.clear()
                sy.state.set("last_sync_ok", str(int(time.time())))
                sy.state.set("last_sync_errors", "0")
                with patch("app.requests.get", up):
                    assert raw("/health", headers={"Host": "evil.example"}, server=base_h)[0] == 200
                    with urllib.request.urlopen(base_h + "/health") as r:
                        assert json.loads(r.read()) == {"ok": True}
                    assert raw("/health/full", headers={"Host": "evil.example"}, server=base_h)[0] == 200
                    with urllib.request.urlopen(base_h + "/health/full") as r:
                        full = json.loads(r.read())
                    assert full["status"] == "ok" and full["version"] == app.VERSION
                    dumped = json.dumps(full)
                    assert "http" not in dumped and "secret" not in dumped and "internal" not in dumped
                    assert raw("/api/settings", server=base_h)[0] == 401
                    sy._health_cache = None
                    sy.state.set("last_sync_ok", "1")   # stale sync = degraded (errors alone are not)
                    try:
                        urllib.request.urlopen(base_h + "/health/full")
                        raise AssertionError("expected 503")
                    except urllib.error.HTTPError as e:
                        degraded = json.loads(e.read())
                        assert e.code == 503 and degraded["status"] == "degraded"
                    sy._health_cache = (time.time(), {
                        "plex": {"status": "down", "latency_ms": None},
                        "sonarr": {"status": "down", "latency_ms": None},
                        "radarr": {"status": "down", "latency_ms": None},
                    })
                    try:
                        urllib.request.urlopen(base_h + "/health/full")
                        raise AssertionError("expected 503")
                    except urllib.error.HTTPError as e:
                        down_body = json.loads(e.read())
                        assert e.code == 503 and down_body["status"] == "down"
                    codes = [raw("/health/full", server=base_h)[0] for _ in range(app.HEALTH_RATE + 2)]
                    assert codes[-1] == 429
                    try:
                        urllib.request.urlopen(base_h + "/health/full")
                        raise AssertionError("expected 429")
                    except urllib.error.HTTPError as e:
                        err = json.loads(e.read())
                        assert e.code == 429 and err == {"error": "rate limited"}
                    assert raw("/health", server=base_h)[0] == 200
            finally:
                srv.shutdown()
        finally:
            sy.state.db.close()
    print("health tests OK")

health_tests()

def cleanup_tests():
    now = 1_700_000_000
    day = 86400
    rules = {"watched": True, "watched_days": 14, "unplayed": False, "unplayed_days": 90,
             "seasons": False, "keep_tag": "keep"}
    last = now - 14 * day

    def movie(**kw):
        base = {
            "service": "radarr", "id": 1, "arr_id": 10, "title": "Inception", "added": now - 30 * day,
            "size": 5 * 1024 ** 3, "tags": [], "requesters": {"aggelos", "maria"}, "kind": "movie",
            "has_file": True, "imdb": "tt1", "result": "added", "episodes": [], "ended": False,
        }
        base.update(kw)
        return base

    def play(user, at, **kw):
        rec = {"kind": "movie", "tmdb": 1, "imdb": "tt1", "tvdb": None, "episode_tvdb": None,
               "user": user, "at": at, "season": None, "episode": None}
        rec.update(kw)
        return rec

    def act(plays, sessions=None, scope="per-user", ambiguous=False):
        return {"scope": scope, "plays": plays, "sessions": sessions or [], "ambiguous": ambiguous}

    both = [play("aggelos", last - day), play("maria", last)]
    cands, scope = app.cleanup_candidates([movie()], act(both), set(), set(), rules, now)
    assert scope == "per-user" and len(cands) == 1 and cands[0]["why"] == app.WHY_WATCHED
    assert cands[0]["last_watched"] == last and cands[0]["season"] is None

    assert app.cleanup_candidates([movie()], act([play("aggelos", last)]), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([movie()], act(both), {("radarr", 1)}, set(), rules, now)[0] == []
    session = [play(None, None)]
    assert app.cleanup_candidates([movie()], act(both, session), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([movie(added=now - 10 * day)], act(both), set(), set(), rules, now)[0] == []
    recent = [play("aggelos", now - day), play("maria", now - day)]
    assert app.cleanup_candidates([movie()], act(recent), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([movie(tags=["Keep"])], act(both), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([movie()], act(both), set(), {("radarr", 1, -1)}, rules, now)[0] == []
    assert app.cleanup_candidates([movie(has_file=False)], act(both), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([movie(result="already-present")], act(both), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([movie()], act(both, ambiguous=True), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([movie()], act(both), set(), set(), dict(rules, watched=False), now)[0] == []

    owner, oscope = app.cleanup_candidates([movie()], act([play(None, last)], scope="owner"), set(), set(), rules, now)
    assert oscope == "owner" and owner[0]["why"] == app.WHY_OWNER
    assert app.cleanup_candidates([movie()], act([], scope="owner"), set(), set(), rules, now)[0] == []

    unplayed_rules = dict(rules, watched=False, unplayed=True)
    idle = app.cleanup_candidates([movie(added=now - 90 * day)], act([]), set(), set(), unplayed_rules, now)[0]
    assert idle[0]["why"] == app.WHY_UNPLAYED and idle[0]["last_watched"] is None
    assert app.cleanup_candidates([movie(added=now - 90 * day)], act([play("aggelos", last)]), set(), set(), unplayed_rules, now)[0] == []
    assert app.cleanup_candidates([movie(added=now - 10 * day)], act([]), set(), set(), unplayed_rules, now)[0] == []
    # A capped (partial) history can hide a play: the unplayed rule must not delete then.
    partial = dict(act([]), history_complete=False)
    assert app.cleanup_candidates([movie(added=now - 90 * day)], partial, set(), set(), unplayed_rules, now)[0] == []

    def episode(season, number, tvdb, file_id, size=100):
        return {"season": season, "episode": number, "tvdb": tvdb, "has_file": True, "file_id": file_id, "size": size}

    def show(**kw):
        eps = kw.pop("episodes", [episode(1, 1, 11, 1, 1000), episode(1, 2, 12, 2, 1000)])
        base = {
            "service": "sonarr", "id": 50, "arr_id": 7, "title": "Breaking Bad", "added": now - 40 * day,
            "size": 2000, "tags": [], "requesters": {"aggelos"}, "kind": "show", "has_file": True,
            "imdb": "", "result": "added", "ended": True, "episodes": eps,
        }
        base.update(kw)
        return base

    def eplay(user, at, season, number, episode_tvdb=None):
        return {"kind": "episode", "tmdb": None, "imdb": "", "tvdb": 50, "episode_tvdb": episode_tvdb,
                "user": user, "at": at, "season": season, "episode": number}

    watched_eps = [eplay("aggelos", last, 1, 1), eplay("aggelos", last, 1, 2)]
    whole, _ = app.cleanup_candidates([show()], act(watched_eps), set(), set(), rules, now)
    assert len(whole) == 1 and whole[0]["season"] is None and whole[0]["size"] == 2000
    assert app.cleanup_candidates([show(ended=False)], act(watched_eps), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates([show()], act(watched_eps[:1]), set(), set(), rules, now)[0] == []
    missing = [episode(1, 1, 11, 1), episode(1, 2, 12, 2)]
    missing[1]["has_file"] = False
    assert app.cleanup_candidates([show(episodes=missing)], act(watched_eps), set(), set(), rules, now)[0] == []

    seasons = [episode(1, 1, 11, 1, 400), episode(2, 1, 21, 2, 500)]
    rules_s = dict(rules, seasons=True)
    one_season = app.cleanup_candidates(
        [show(ended=False, episodes=seasons)], act([eplay("aggelos", last, 1, 1)]), set(), set(), rules_s, now)[0]
    assert len(one_season) == 1 and one_season[0]["season"] == 1 and one_season[0]["file_ids"] == [1]
    assert one_season[0]["why"] == app.WHY_SEASON and "S01" in one_season[0]["title"]
    assert app.cleanup_candidates(
        [show(ended=False, episodes=seasons)], act([eplay("aggelos", last, 1, 1)]), set(), set(), rules, now)[0] == []
    assert app.cleanup_candidates(
        [show(ended=False, episodes=seasons)], act([eplay("aggelos", last, 1, 1)]), set(),
        {("sonarr", 50, -1)}, rules_s, now)[0] == []
    both_seasons = [eplay("aggelos", last, 1, 1), eplay("aggelos", last, 2, 1)]
    kept_one = app.cleanup_candidates(
        [show(ended=False, episodes=seasons)], act(both_seasons), set(), {("sonarr", 50, 1)}, rules_s, now)[0]
    assert [c["season"] for c in kept_one] == [2]
    watching = [eplay(None, None, 1, 1)]
    while_playing = app.cleanup_candidates(
        [show(ended=False, episodes=seasons)], act(both_seasons, watching), set(), set(), rules_s, now)[0]
    assert [c["season"] for c in while_playing] == [2]
    assert app.cleanup_candidates([show()], act(watched_eps, watching), set(), set(), rules, now)[0] == []
    only_series = app.cleanup_candidates([show()], act(watched_eps), set(), set(), rules_s, now)[0]
    assert len(only_series) == 1 and only_series[0]["season"] is None
    assert app.cleanup_candidates(
        [show(ended=False, episodes=seasons)], act([eplay("aggelos", last, 1, 1)]), {("sonarr", 50)}, set(), rules_s, now)[0] == []
    # Nobody played an unfinished show: the whole series is the candidate, not each season.
    idle_show = app.cleanup_candidates(
        [show(ended=False, episodes=seasons, added=now - 100 * day)], act([]), set(), set(),
        dict(rules_s, watched=False, unplayed=True), now)[0]
    assert len(idle_show) == 1 and idle_show[0]["season"] is None and idle_show[0]["why"] == app.WHY_UNPLAYED

    history = {"MediaContainer": {"Metadata": [
        {"type": "movie", "viewedAt": last, "accountID": 1, "Guid": [{"id": "tmdb://1"}, {"id": "imdb://tt1"}]},
        {"type": "episode", "viewedAt": last, "accountID": 2, "parentIndex": 1, "index": 3,
         "grandparentGuid": "tvdb://50", "Guid": [{"id": "tvdb://999"}]},
    ]}}
    accounts = {"MediaContainer": {"Account": [{"id": 1, "name": "Aggelos"}, {"id": 2, "name": "Maria"}]}}
    sessions = {"MediaContainer": {"Metadata": [
        {"type": "episode", "parentIndex": 2, "index": 1, "grandparentGuid": "tvdb://50"},
    ]}}
    state = app.plex_watch_state(sessions, history, accounts)
    assert state["scope"] == "per-user" and state["ambiguous"] is False
    assert state["plays"][0]["user"] == "aggelos" and state["plays"][0]["tmdb"] == 1
    assert state["plays"][1]["user"] == "maria" and state["plays"][1]["tvdb"] == 50
    assert state["plays"][1]["episode_tvdb"] == 999 and state["plays"][1]["season"] == 1
    assert state["sessions"][0]["tvdb"] == 50 and state["sessions"][0]["season"] == 2
    no_user = app.plex_watch_state(
        {"MediaContainer": {}},
        {"MediaContainer": {"Metadata": [{"type": "movie", "viewedAt": last, "Guid": [{"id": "tmdb://1"}]}]}},
        {"MediaContainer": {}})
    assert no_user["scope"] == "owner" and no_user["plays"][0]["user"] is None
    assert app.plex_watch_state(
        {"MediaContainer": {"Metadata": [{"type": "movie", "title": "Mystery"}]}}, [], {})["ambiguous"] is True
    head, body = app.notification_text("cleanup", "Will delete in 2 days: Inception", detail=app.WHY_WATCHED)
    assert head == "Cleanup: Will delete in 2 days: Inception" and body == app.WHY_WATCHED
    assert app.fmt_size(3 * 1024 ** 3) == "3.0 GB"

    with tempfile.TemporaryDirectory() as td:
        off = app.Syncer(td)
        try:
            assert off.run_cleanup(now=now, force=True)["skipped"] == "off"
        finally:
            off.state.db.close()

        sy = app.Syncer(os.path.join(td, "run"))
        try:
            sy.settings.update({
                "plex_token": "t", "dry_run": False, "cleanup_watched": True, "cleanup_watched_days": 14,
                "cleanup_unplayed": False, "cleanup_grace_days": 2, "cleanup_keep_tag": "keep",
                "cleanup_seasons": True, "notify_cleanup": True, "ntfy_url": "https://ntfy.example/house",
                "radarr_url": "http://radarr.local:7878", "radarr_api_key": "k",
                "sonarr_url": "http://sonarr.local:8989", "sonarr_api_key": "k",
            })
            sy.state.mark("radarr", 1, "Inception", {"aggelos", "maria"}, "added")
            sy.state.mark("sonarr", 50, "Breaking Bad", {"aggelos"}, "added")
            sy.state.set("wants_at_radarr", str(now - app.WANTS_FRESH_SECONDS - 5))
            sy.state.set("wants_at_sonarr", str(now - app.WANTS_FRESH_SECONDS - 5))
            assert sy.run_cleanup(now=now, force=True)["skipped"] == "watchlists are not fresh"
            assert sy.state.handled_row("radarr", 1)[4] == "added"
            sy.state.set_wants("radarr", {})
            sy.state.set_wants("sonarr", {})

            movies = [{"id": 10, "title": "Inception", "tmdbId": 1, "hasFile": True, "sizeOnDisk": 3000,
                       "added": "2020-01-01T00:00:00Z", "tags": [], "imdbId": "tt1"}]
            series = [{"id": 7, "title": "Breaking Bad", "tvdbId": 50, "ended": False, "status": "continuing",
                       "added": "2020-01-01T00:00:00Z", "tags": [3], "statistics": {"sizeOnDisk": 9000},
                       "seasons": [{"seasonNumber": 1, "monitored": True}, {"seasonNumber": 2, "monitored": True}]}]
            episodes = [
                {"seriesId": 7, "seasonNumber": 1, "episodeNumber": 1, "hasFile": True, "episodeFileId": 11,
                 "tvdbId": 501, "episodeFile": {"size": 100}},
                {"seriesId": 7, "seasonNumber": 2, "episodeNumber": 1, "hasFile": True, "episodeFileId": 12,
                 "tvdbId": 502, "episodeFile": {"size": 100}},
            ]
            tags = [{"id": 3, "label": "plex-aggelos"}]

            def arr_get(self, path, **params):
                if path == "/movie":
                    return movies
                if path == "/series":
                    return series
                if path == "/tag":
                    return tags
                if path == "/episode":
                    assert params.get("seriesId") == 7
                    return episodes
                raise AssertionError(path)

            def arr_find(self, ext_id, imdb=None):
                if self.name == "Radarr":
                    return {"id": 10, "title": "Inception", "tmdbId": ext_id}
                return {"id": 7, "title": "Breaking Bad", "tvdbId": ext_id, "seasons": series[0]["seasons"]}

            recorded = []

            def record_request(session, method, url, retries=4, **kw):
                recorded.append((method, url, kw.get("params"), kw.get("json")))
                return Resp(200, {})

            activity = {"scope": "per-user", "ambiguous": False, "sessions": [], "plays": [
                play("aggelos", now - 20 * day), play("maria", now - 20 * day),
                eplay("aggelos", now - 20 * day, 1, 1, 501),
            ]}
            notes = []
            sy.notify = lambda *a, **k: notes.append((a, k))
            patches = (
                patch.object(app.Plex, "watch_activity", lambda self: activity),
                patch.object(app.Arr, "get", arr_get),
                patch.object(app.Arr, "find", arr_find),
                patch("app.request", record_request),
            )
            for p in patches:
                p.start()
            try:
                warned = sy.run_cleanup(now=now)
                assert warned["warned"] == ["Inception", "Breaking Bad S01"] and warned["deleted"] == []
                assert warned["freed"] == 0 and recorded == []
                assert notes and notes[0][0][0] == "cleanup" and notes[0][0][1].startswith("Will delete in 2 days:")
                assert "Inception" in notes[0][0][1] and "Breaking Bad S01" in notes[0][0][1]
                assert sy.run_cleanup(now=now + 10) is None
                waiting = sy.run_cleanup(now=now + 2 * day - 10, force=True)
                assert waiting["deleted"] == [] and recorded == []
                sy.settings.update({"dry_run": True})
                preview = sy.run_cleanup(now=now + 2 * day, force=True)
                assert preview["dry_run"] is True and preview["deleted"] == ["Inception", "Breaking Bad S01"]
                assert preview["freed"] == 3100 and recorded == []
                assert sy.state.handled_row("radarr", 1)[4] == "added"
                assert sy.state.handled_row("sonarr", 50)[4] == "added"
                assert any(a[0][1].startswith("Would free") for a in notes)
                sy.settings.update({"dry_run": False})
                done = sy.run_cleanup(now=now + 2 * day, force=True)
                assert done["deleted"] == ["Inception", "Breaking Bad S01"] and done["freed"] == 3100
                assert sy.state.handled_row("radarr", 1)[4] == "deleted"
                assert sy.state.handled_row("sonarr", 50)[4] == "added"
                movie_delete = next(c for c in recorded if c[0] == "DELETE" and c[1].endswith("/movie/10"))
                assert movie_delete[2]["deleteFiles"] == "true"
                assert any(c[0] == "DELETE" and c[1].endswith("/episodefile/11") for c in recorded)
                assert not any(c[1].endswith("/episodefile/12") for c in recorded)
                put = next(c for c in recorded if c[0] == "PUT" and c[1].endswith("/series/7"))
                seasons_body = {row["seasonNumber"]: row["monitored"] for row in put[3]["seasons"]}
                assert seasons_body[1] is False and seasons_body[2] is True
                assert any(a[0][1].startswith("Freed ") for a in notes)
                assert sy.state.cleanup_pending_rows() == []
            finally:
                for p in patches:
                    p.stop()

            srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(sy, ""))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            root = f"http://127.0.0.1:{srv.server_port}"
            try:
                page = urllib.request.urlopen(root + "/").read().decode()
                assert 'name="cleanup_watched"' in page and 'name="notify_cleanup"' in page and "Disk cleanup" in page
                kept = call_server(root, "/api/cleanup/keep", {"service": "sonarr", "id": 50, "season": 1})
                assert kept["kept"] and kept["kept"][0]["season"] == 1
                assert call_server(root, "/api/cleanup/unkeep", {"service": "sonarr", "id": 50, "season": 1})["kept"] == []
                try:
                    call_server(root, "/api/cleanup/keep", {"service": "plex", "id": 1})
                    raise AssertionError("expected 400")
                except urllib.error.HTTPError as e:
                    assert e.code == 400
            finally:
                srv.shutdown()
        finally:
            sy.state.db.close()

        hold = app.Syncer(os.path.join(td, "hold"))
        try:
            hold.settings.update({
                "plex_token": "t", "dry_run": False, "cleanup_watched": True, "cleanup_watched_days": 14,
                "cleanup_grace_days": 2, "radarr_url": "http://radarr.local:7878", "radarr_api_key": "k",
                "sonarr_url": "", "notify_cleanup": True, "ntfy_url": "https://ntfy.example/house",
            })
            hold.state.mark("radarr", 1, "Inception", {"aggelos"}, "added")
            hold.state.set_wants("radarr", {})
            hold.notify = lambda *a, **k: None
            one = {"scope": "per-user", "ambiguous": False, "sessions": [], "plays": [play("aggelos", now - 20 * day)]}
            film = [{"id": 10, "title": "Inception", "tmdbId": 1, "hasFile": True, "sizeOnDisk": 3000,
                     "added": "2020-01-01T00:00:00Z", "tags": [9], "imdbId": "tt1"}]

            def film_get(self, path, **params):
                if path == "/movie":
                    return film
                if path == "/tag":
                    return [{"id": 9, "label": "keep"}]
                raise AssertionError(path)

            with patch.object(app.Plex, "watch_activity", lambda self: one), patch.object(app.Arr, "get", film_get):
                assert hold.run_cleanup(now=now, force=True)["warned"] == []
            film[0]["tags"] = []
            with patch.object(app.Plex, "watch_activity", lambda self: one), patch.object(app.Arr, "get", film_get):
                assert hold.run_cleanup(now=now, force=True)["warned"] == ["Inception"]
            hold.state.cleanup_keep("radarr", 1, -1)
            calls = []
            with patch.object(app.Plex, "watch_activity", lambda self: one), \
                 patch.object(app.Arr, "get", film_get), \
                 patch.object(app.Arr, "delete", lambda self, obj: calls.append(obj)):
                saved = hold.run_cleanup(now=now + 2 * day, force=True)
            assert saved["deleted"] == [] and calls == [] and hold.state.handled_row("radarr", 1)[4] == "added"
            view = hold.cleanup_view()
            assert view["kept"][0]["title"] == "Inception" and view["pending"] == []
            assert "radarr.local" not in json.dumps(view)
        finally:
            hold.state.db.close()

    plex = app.Plex("token", "cid", app.State(os.path.join(tempfile.mkdtemp(), "plex.db")))
    try:
        def resources(self, url, **params):
            assert "resources" in url and "token" not in url
            return [{"provides": "server", "owned": True, "connections": [
                {"uri": "https://relay.example", "local": False, "relay": True},
                {"uri": "http://192.168.1.5:32400", "local": True, "relay": False},
            ]}]
        with patch.object(app.Plex, "_get_json", resources), \
             patch.object(app.status, "probe_http", lambda url: {"up": "192.168" in url, "latency_ms": 1}):
            assert plex.server_base() == "http://192.168.1.5:32400"
        # Only a first address that does not answer is skipped, and never for an unverified one.
        def bridged(self, url, **params):
            return [{"provides": "server", "owned": True, "connections": [
                {"uri": "https://172-19-0-1.x.plex.direct:32400", "local": True},
                {"uri": "http://172.18.0.1:32400", "local": True},
                {"uri": "https://192-168-1-5.x.plex.direct:32400", "local": True}]}]
        for dead, want in (("172-19", "https://192-168-1-5.x.plex.direct:32400"),
                           ("192-168", "https://172-19-0-1.x.plex.direct:32400")):
            app.status.reset_cache()
            with patch.object(app.Plex, "_get_json", bridged), \
                 patch.object(app.status, "probe_http", lambda url: {"up": dead not in url, "latency_ms": 1}):
                assert plex.server_base() == want
        # Nothing answers: keep the first address and its normal request timeout.
        app.status.reset_cache()
        with patch.object(app.Plex, "_get_json", bridged), \
             patch.object(app.status, "probe_http", lambda url: {"up": False, "latency_ms": None}):
            assert plex.server_base() == "https://172-19-0-1.x.plex.direct:32400"

        class Moved:
            status_code = 302
            def raise_for_status(self):
                pass
        sent = {}
        def moved(session, method, url, **kw):
            sent.update(kw)
            return Moved()
        with patch.object(app, "request", moved):
            try:
                plex._server_json("https://x", "/status/sessions")
                raise AssertionError("a redirect must not be followed")
            except RuntimeError:
                pass
        assert sent["allow_redirects"] is False
        seen = []

        def server_json(self, base, path, **params):
            seen.append(path)
            assert base == "http://192.168.1.5:32400" and "token" not in path
            if path == "/status/sessions":
                return {"MediaContainer": {"Metadata": []}}
            if path == "/accounts":
                return {"MediaContainer": {"Account": [{"id": 1, "name": "aggelos"}]}}
            if path == "/status/sessions/history/all":
                return {"MediaContainer": {"Metadata": [], "totalSize": 0}}
            if path == "/library/sections":
                return {"MediaContainer": {"Directory": [{"key": "2", "type": "movie"}]}}
            if path.endswith("/all"):
                return {"MediaContainer": {"size": 1, "totalSize": 1, "Metadata": [
                    {"type": "movie", "viewCount": 4, "lastViewedAt": last, "Guid": [{"id": "tmdb://9"}]}]}}
            raise AssertionError(path)

        plex.server_base = lambda: "http://192.168.1.5:32400"
        with patch.object(app.Plex, "_server_json", server_json):
            watched = plex.watch_activity()
        assert watched["scope"] == "owner" and watched["plays"][0]["tmdb"] == 9
        assert watched["plays"][0]["at"] == last and "/library/sections" in seen
    finally:
        plex.state.db.close()
    print("cleanup tests OK")

def call_server(root, path, body):
    req = urllib.request.Request(root + path, method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"{}")

cleanup_tests()

def updater_tests():
    import io, zipfile, base64 as b64
    assert app.parse_version("v1.2.10") == (1, 2, 10)
    assert app.newer("1.2.1", "1.2.0") and not app.newer("1.2.0", "1.2.0")
    assert app.newer("1.0", "") and not app.newer("", "1.0")
    keys = ("TV_IP", "AUTO_INSTALL", "CHECK_HOURS", "ALLOW_REINSTALL", "GITHUB_REPO", "GITHUB_TOKEN")
    saved_env = {k: os.environ.get(k) for k in keys}
    try:
        os.environ.update({
            "TV_IP": "192.168.1.50", "AUTO_INSTALL": "true", "CHECK_HOURS": "3",
            "ALLOW_REINSTALL": "yes", "GITHUB_REPO": "DarkAngelGR/orama",
            "GITHUB_TOKEN": "gh-secret-token",
        })
        with tempfile.TemporaryDirectory() as td:
            sy = app.Syncer(td)
            try:
                all_s = sy.settings.all()
                assert all_s["tv_ip"] == "192.168.1.50" and all_s["auto_install"] is True
                assert all_s["check_hours"] == 3 and all_s["allow_reinstall"] is True
                pub = sy.settings.public()
                assert pub["github_token_set"] is True and "gh-secret-token" not in json.dumps(pub)
                sy.settings.update({"auto_install": False, "github_token": "", "check_hours": 0})
                assert sy.settings.all()["auto_install"] is False
                assert sy.settings.all()["github_token"] == "gh-secret-token"
                assert sy.settings.all()["check_hours"] == 0.25
                sy.settings.update({"tv_ip": ""})
                assert sy.settings.all()["tv_ip"] == "192.168.1.50"
                sy.settings.update({"check_hours": 9999, "tv_ip": "10.0.0.8"})
                assert sy.settings.all()["check_hours"] == 168

                up = sy.updater
                up.update(latest={"version": "2.0.0", "notes": "Faster home.", "tag": "v2.0.0", "name": "v2.0.0",
                                  "published": "", "url": "", "asset": "http://example/a.wgt",
                                  "asset_name": "a.wgt", "size": 4},
                          checked_at="t", check_error="")
                up.update(installed="1.9.0", installed_at="t")
                body = up.public()
                assert body["product"] == "flexplex-installer" and body["server"] == "orama-server"
                assert body["version"] == app.INSTALLER_VERSION
                assert body["update_available"] is True and body["installed"] == "1.9.0"
                for key in ("installed", "latest", "update_available", "busy", "last", "check_error",
                            "repo", "tv_ip", "auto_install", "log", "certificate"):
                    assert key in body, key
                up.note_seen("2.1.0")
                assert up.public()["installed"] == "2.1.0"
                up.note_seen("nope")
                assert up.data["seen_on_tv"] == "2.1.0"
                summary = up.summary()
                assert summary["latest"] == "2.0.0" and "log" not in summary

                bad = io.BytesIO()
                with zipfile.ZipFile(bad, "w") as z:
                    z.writestr("../evil.txt", "nope")
                try:
                    up.install_certificate(bad.getvalue())
                    raise AssertionError("traversal should fail")
                except ValueError:
                    pass
                assert not os.path.exists(os.path.join(td, "evil.txt"))
                link = io.BytesIO()
                with zipfile.ZipFile(link, "w") as z:
                    info = zipfile.ZipInfo("link.txt")
                    info.external_attr = (0o120777) << 16
                    z.writestr(info, "target")
                try:
                    up.install_certificate(link.getvalue())
                    raise AssertionError("symlink should fail")
                except ValueError:
                    pass
                try:
                    up.install_certificate(b"x" * (app.CERT_ZIP_MAX + 1))
                    raise AssertionError("size")
                except ValueError as e:
                    assert "too large" in str(e)
                good = io.BytesIO()
                with zipfile.ZipFile(good, "w") as z:
                    z.writestr("Certificate/author.p12", b"cert-bytes")
                    z.writestr("Certificate/sub/device.xml", b"<x/>")
                saved = up.install_certificate(good.getvalue())
                assert saved["files"] == 2 and up.certificate_present()
                cert = os.path.join(td, "apps2samsung", "Certificate", "author.p12")
                assert open(cert, "rb").read() == b"cert-bytes"
                assert not os.path.exists(os.path.join(td, "apps2samsung", "author.p12"))

                # GitHub may also list Beta. Check the widget itself before any TV contact.
                from unittest.mock import Mock, patch
                import io, zipfile
                candidate = app.Updater(td, sy.settings)
                release = {"tag_name": "v1.2.3", "assets": [
                    {"name": "Orama-Beta-1.2.3.wgt", "url": "beta"},
                    {"name": "Orama-1.2.3.wgt", "url": "stable"}]}
                with patch.object(candidate, "github", return_value=io.BytesIO(json.dumps(release).encode())):
                    stable = candidate.check_latest()
                assert stable["asset"] == "stable"
                for app_id, valid in (("OramaBeta1.OramaBeta", False), ("FlexPlexDA.flexplex", True)):
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w") as z:
                        z.writestr("config.xml", f'<widget xmlns="http://www.w3.org/ns/widgets" version="1.2.3">'
                                   f'<application xmlns="http://tizen.org/ns/widgets" id="{app_id}" '
                                   f'package="{app_id.split(".")[0]}"/></widget>')
                    buf.seek(0)
                    signer = Mock(return_value=(0, {"ok": True}, ""))
                    with patch.object(candidate, "github", return_value=buf), patch.object(candidate, "a2s", signer), \
                            patch.object(candidate, "certificate_covers_tv") as check:
                        try:
                            candidate.do_install(stable)
                        except app.InstallError:
                            assert not valid
                        assert signer.call_count == check.call_count == int(valid)

                installed = []
                up.check_latest = lambda: {"version": "3.1.0", "notes": "", "tag": "v3.1.0", "name": "3.1.0",
                                            "published": "", "url": "", "asset": "http://example/a.wgt",
                                            "asset_name": "a.wgt", "size": 1}
                up.do_install = lambda latest: installed.append(latest["version"])
                assert up.start_install("9.9.9") is True
                for _ in range(50):
                    if not up.busy:
                        break
                    time.sleep(0.02)
                assert installed == [] and up.data["last"]["ok"] is False
                assert up.start_install("3.1.0") is True
                for _ in range(50):
                    if not up.busy:
                        break
                    time.sleep(0.02)
                assert installed == ["3.1.0"] and up.data["last"]["ok"] is True
                with up.lock:
                    up.busy = True
                assert up.start_install("3.1.0") is False
                up.busy = False

                srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(sy, "secret"))
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                root = f"http://127.0.0.1:{srv.server_port}"
                auth = {"Authorization": "Basic " + b64.b64encode(b"flexplex:secret").decode()}
                try:
                    urllib.request.urlopen(root + "/api/updates/status")
                    raise AssertionError("expected 401")
                except urllib.error.HTTPError as e:
                    assert e.code == 401 and "WWW-Authenticate" not in dict(e.headers)
                req = urllib.request.Request(root + "/api/updates/status?installed=1.4.0", headers={
                    **auth, "Origin": "http://192.168.1.40:8080"})
                with urllib.request.urlopen(req) as r:
                    got = json.loads(r.read())
                    headers = dict(r.headers)
                assert got["product"] == "flexplex-installer" and got["server"] == "orama-server"
                # The report replaces seen_on_tv. installed() is the newer of that and the copy this server put on the TV.
                assert got["installed"] == "1.9.0"
                assert headers.get("Access-Control-Allow-Origin") == "http://192.168.1.40:8080"
                st_req = urllib.request.Request(root + "/api/status", headers=auth)
                with urllib.request.urlopen(st_req) as r:
                    st = json.loads(r.read())
                assert st["version"] == app.VERSION and st["updates"]["tv_ip"] == "10.0.0.8"
                assert "product" not in st
                info_req = urllib.request.Request(root + "/api/tv", headers=auth)
                with urllib.request.urlopen(info_req) as r:
                    info = json.loads(r.read())
                assert info["product"] == "watchlist-sync"
                bad_req = urllib.request.Request(root + "/api/updates/install", data=b'{"version":"v1"}',
                                                 headers={**auth, "Content-Type": "application/json"}, method="POST")
                try:
                    urllib.request.urlopen(bad_req)
                    raise AssertionError("bad version")
                except urllib.error.HTTPError as e:
                    assert e.code == 400
                with up.lock:
                    up.busy = True
                busy_req = urllib.request.Request(root + "/api/updates/install", data=b"{}",
                                                   headers={**auth, "Content-Type": "application/json"}, method="POST")
                try:
                    urllib.request.urlopen(busy_req)
                    raise AssertionError("busy")
                except urllib.error.HTTPError as e:
                    assert e.code == 409
                up.busy = False
                evil = urllib.request.Request(root + "/api/updates/check", data=b"{}", method="POST",
                                               headers={**auth, "Origin": "https://evil.example", "Content-Type": "application/json"})
                try:
                    urllib.request.urlopen(evil)
                    raise AssertionError("evil origin")
                except urllib.error.HTTPError as e:
                    assert e.code == 403

                leg = ThreadingHTTPServer(("127.0.0.1", 0), app.make_legacy_handler(sy.updater, "secret"))
                threading.Thread(target=leg.serve_forever, daemon=True).start()
                lroot = f"http://127.0.0.1:{leg.server_port}"
                with urllib.request.urlopen(lroot + "/health") as r:
                    assert json.loads(r.read()) == {"ok": True}
                try:
                    urllib.request.urlopen(lroot + "/api/status")
                    raise AssertionError("legacy auth")
                except urllib.error.HTTPError as e:
                    assert e.code == 401 and b"password required" in e.read()
                lreq = urllib.request.Request(lroot + "/api/status?installed=4.0.0", headers=auth)
                with urllib.request.urlopen(lreq) as r:
                    legacy = json.loads(r.read())
                assert legacy["product"] == "flexplex-installer" and legacy["server"] == "orama-server"
                assert legacy["installed"] == "4.0.0"
            finally:
                sy.state.db.close()
    finally:
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    print("updater tests OK")

updater_tests()

def person_lookup_tests():
    prev_get = requests.get
    tmdb_hits = []

    def person_get(url, params=None, headers=None, timeout=None):
        tmdb_hits.append((url, dict(params or {}), dict(headers or {})))
        if url.endswith("/search/person"):
            query = params.get("query")
            if query == "Tom Hanks":
                return Resp(body={"results": [
                    {"id": 31, "name": "Tom Hanks", "popularity": 40},
                    {"id": 99, "name": "Someone Else"},
                ]})
            return Resp(body={"results": []})
        if url.endswith("/person/31"):
            assert params.get("append_to_response") == "combined_credits"
            return Resp(body={
                "id": 31, "name": "Tom Hanks", "biography": "An actor.",
                "birthday": "1956-07-09", "deathday": None, "place_of_birth": "Concord, California, USA",
                "combined_credits": {
                    "cast": [
                        {"id": 13, "media_type": "movie", "title": "Forrest Gump", "release_date": "1994-07-06",
                         "poster_path": "/fg.jpg", "popularity": 50, "overview": "Run.", "adult": False},
                        {"id": 857, "media_type": "movie", "title": "Saving Private Ryan", "release_date": "1998-07-24",
                         "poster_path": "/spr.jpg", "popularity": 40, "adult": False},
                        {"id": 13, "media_type": "movie", "title": "Forrest Gump", "release_date": "1994-07-06",
                         "poster_path": "/fg.jpg", "popularity": 50, "adult": False},
                        {"id": 1396, "media_type": "tv", "name": "Band of Brothers", "first_air_date": "2001-09-09",
                         "poster_path": "/bob.jpg", "popularity": 30, "adult": False},
                        {"id": 1, "media_type": "movie", "title": "Hidden", "adult": True, "release_date": "2000-01-01"},
                    ],
                    "crew": [
                        {"id": 857, "media_type": "movie", "title": "Saving Private Ryan", "release_date": "1998-07-24",
                         "poster_path": "/spr.jpg", "popularity": 40, "adult": False},
                    ],
                },
            })
        if url.endswith("/tv/1396/external_ids"):
            return Resp(body={"tvdb_id": 81189})
        raise AssertionError("unexpected TMDB " + url)

    requests.get = person_get
    s.settings.update({"tmdb_api_key": "v3key"})
    s.__dict__.pop("_person_cache", None)
    try:
        call("/api/tv/person"); raise AssertionError("expected 400")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    try:
        call("/api/tv/person?tmdb=-1"); raise AssertionError("expected 400")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    try:
        call("/api/tv/person?q=bad%0Aname"); raise AssertionError("expected 400")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    body = call("/api/tv/person?tmdb=31")
    assert body["name"] == "Tom Hanks" and body["birthday"] == "1956-07-09"
    assert body["birthplace"] == "Concord, California, USA" and body["biography"] == "An actor."
    assert "v3key" not in json.dumps(body)
    titles = [c["title"] for c in body["credits"]]
    assert titles == ["Band of Brothers", "Saving Private Ryan", "Forrest Gump"], titles
    show = body["credits"][0]
    assert show["kind"] == "show" and show["tvdb"] == 81189 and show["tmdb"] == 1396
    assert body["credits"][2]["poster"].endswith("/w342/fg.jpg")
    assert tmdb_hits[0][1].get("api_key") == "v3key"
    cached = call("/api/tv/person?tmdb=31")
    assert cached == body and len([h for h in tmdb_hits if h[0].endswith("/person/31")]) == 1
    tmdb_hits.clear()
    by_name = call("/api/tv/person?q=Tom%20Hanks")
    assert by_name["tmdb"] == 31 and by_name["credits"][0]["title"] == "Band of Brothers"
    tmdb_hits.clear()
    punk = call("/api/tv/person?q=P%21nk")
    assert punk["tmdb"] == 0 and punk["credits"] == []
    amp = call("/api/tv/person?q=Penn%20%26%20Teller")
    assert amp["tmdb"] == 0
    saved = s.settings._saved()
    saved["tmdb_api_key"] = ""
    s.state.set("settings", json.dumps(saved))
    s.__dict__.pop("_person_cache", None)
    try:
        call("/api/tv/person?tmdb=31"); raise AssertionError("expected 409")
    except urllib.error.HTTPError as e:
        assert e.code == 409
        err = json.loads(e.read())
        assert "TMDB" in err["error"] and "v3key" not in json.dumps(err)
    requests.get = prev_get
    print("person lookup tests OK")

person_lookup_tests()

def person_review_tests():
    import threading
    prev_get = requests.get
    tmdb_hits = []
    active = {"n": 0, "max": 0}
    lock = threading.Lock()

    def person_get(url, params=None, headers=None, timeout=None):
        tmdb_hits.append((url, dict(params or {})))
        if url.endswith("/search/person"):
            query = params.get("query")
            if query == "Alex Smith":
                return Resp(body={"results": [
                    {"id": 11, "name": "Alex Smith", "known_for": [
                        {"title": "Wrong Film", "release_date": "2001-01-01"},
                    ]},
                    {"id": 22, "name": "Alex Smith", "known_for": [
                        {"title": "Local Film", "release_date": "2018-05-01"},
                    ]},
                    {"id": 33, "name": "Someone Else"},
                ]})
            if query == "Only One":
                return Resp(body={"results": [
                    {"id": 44, "name": "Only One"},
                    {"id": 55, "name": "Someone Else"},
                ]})
            if query == "No Exact":
                return Resp(body={"results": [
                    {"id": 66, "name": "Almost Exact", "popularity": 99},
                ]})
            return Resp(body={"results": []})
        if url.endswith("/person/404"):
            return Resp(code=404, body={"status_code": 34})
        if "/person/" in url:
            pid = int(url.rsplit("/", 1)[-1])
            names = {11: "Alex Smith", 22: "Alex Smith", 44: "Only One", 31: "Tom Hanks"}
            shows = []
            if pid == 31:
                shows = [
                    {"id": 1000 + i, "media_type": "tv", "name": "Show %d" % i,
                     "first_air_date": "2001-01-0%d" % ((i % 9) + 1), "popularity": 10, "adult": False}
                    for i in range(6)
                ]
            return Resp(body={
                "id": pid, "name": names.get(pid, "Person"), "biography": "Bio",
                "birthday": "1970-01-01", "combined_credits": {"cast": shows, "crew": []},
            })
        m = re.search(r"/tv/(\d+)/external_ids$", url)
        if m:
            with lock:
                active["n"] += 1
                active["max"] = max(active["max"], active["n"])
            time.sleep(0.05)
            with lock:
                active["n"] -= 1
            return Resp(body={"tvdb_id": int(m.group(1)) + 50})
        raise AssertionError("unexpected TMDB " + url)

    requests.get = person_get
    s.settings.update({"tmdb_api_key": "v3key"})
    s.__dict__.pop("_person_cache", None)
    try:
        hinted = call("/api/tv/person?q=Alex%20Smith&title=Local%20Film&year=2018")
        assert hinted["tmdb"] == 22, hinted
        s.__dict__.pop("_person_cache", None)
        ambiguous = call("/api/tv/person?q=Alex%20Smith")
        assert ambiguous["tmdb"] == 0 and ambiguous["credits"] == []
        s.__dict__.pop("_person_cache", None)
        unique = call("/api/tv/person?q=Only%20One")
        assert unique["tmdb"] == 44
        s.__dict__.pop("_person_cache", None)
        blind = call("/api/tv/person?q=No%20Exact")
        assert blind["tmdb"] == 0
        s.__dict__.pop("_person_cache", None)
        stale = call("/api/tv/person?tmdb=404&q=Only%20One")
        assert stale["tmdb"] == 44, stale

        s.__dict__.pop("_person_cache", None)
        tmdb_hits.clear()
        active["n"] = active["max"] = 0
        started = time.time()
        many = call("/api/tv/person?tmdb=31")
        elapsed = time.time() - started
        shows = [c for c in many["credits"] if c["kind"] == "show"]
        assert len(shows) == 6, shows
        assert all(c["tvdb"] == c["tmdb"] + 50 for c in shows), shows
        assert active["max"] > 1, active
        assert elapsed < 0.25, elapsed

        now = time.time()
        cache = {("id", i): (now - 100000, {"tmdb": i}) for i in range(30)}
        cache.update({("id", 10000 + i): (now, {"tmdb": 10000 + i}) for i in range(210)})
        s._person_cache = cache
        s.tv_person(31)
        stored = s._person_cache
        assert ("id", 31) in stored
        assert all((k[1] >= 10000) or k == ("id", 31) for k in stored), list(stored)[:5]
        assert len(stored) <= 200, len(stored)
    finally:
        requests.get = prev_get
        s.__dict__.pop("_person_cache", None)
    print("person review tests OK")

person_review_tests()

# --- native Jellyfin watchlist (offline fake Jellyfin, no live services)
def native_watchlist_tests():
    import logging
    import sqlite3
    from http.server import BaseHTTPRequestHandler
    from unittest.mock import patch

    OPEN_POLICY = {"IsDisabled": False, "EnableMediaPlayback": True, "EnableAllFolders": True, "MaxParentalRating": None, "BlockedTags": [],
                   "AllowedTags": [], "BlockUnratedItems": [], "BlockedMediaFolders": []}
    jf_users = {
        "ada": {"password": "pw-ada-secret", "token": "tok-ada-secret",
                "user": {"Id": "user-ada", "ServerId": "srv-home", "Name": "Ada", "Policy": dict(OPEN_POLICY)}},
        "bea": {"password": "pw-bea-secret", "token": "tok-bea-secret",
                "user": {"Id": "user-bea", "ServerId": "srv-home", "Name": "Bea", "Policy": dict(OPEN_POLICY)}},
        "kid": {"password": "pw-kid-secret", "token": "tok-kid-secret",
                "user": {"Id": "user-kid", "ServerId": "srv-home", "Name": "Kid",
                         "Policy": {**OPEN_POLICY, "MaxParentalRating": 7}}},
        "nopol": {"password": "pw-nopol-secret", "token": "tok-nopol-secret",
                  "user": {"Id": "user-nopol", "ServerId": "srv-home", "Name": "NoPolicy"}},
        "dis": {"password": "pw-dis-secret", "token": "tok-dis-secret",
                "user": {"Id": "user-dis", "ServerId": "srv-home", "Name": "Disabled",
                         "Policy": {**OPEN_POLICY, "IsDisabled": True}}},
        "lim": {"password": "pw-lim-secret", "token": "tok-lim-secret",
                "user": {"Id": "user-lim", "ServerId": "srv-home", "Name": "Limited",
                         "Policy": {**OPEN_POLICY, "EnableAllFolders": False}}},
        "adm": {"password": "pw-adm-secret", "token": "tok-adm-secret",
                "user": {"Id": "user-adm", "ServerId": "srv-home", "Name": "Admin",
                         "Policy": {**OPEN_POLICY, "IsAdministrator": True}}},
    }
    jf_movies = [
        {"Id": "movie-decoy", "Name": "Decoy", "Type": "Movie", "ProviderIds": {"Tmdb": "1"},
         "MediaSources": [{"Id": "d1", "Name": "/secret/decoy.mkv", "Path": "/secret/decoy.mkv", "Container": "mkv",
                           "MediaStreams": [{"Type": "Video"}, {"Type": "Subtitle", "Language": "eng"}]}]},
        {"Id": "movie-inc", "Name": "Inception", "Type": "Movie", "ProviderIds": {"Tmdb": "27205"},
         "MediaSources": [
             {"Id": "v1", "Name": "/data/movies/Inception.mkv", "Path": "/data/movies/Inception.mkv", "Container": "mkv",
              "MediaStreams": [{"Type": "Video"}, {"Type": "Subtitle", "Language": "ell", "IsForced": False}]},
             {"Id": "v2", "Name": "Inception.2160p.mkv", "Path": "/secret/path/Inception.2160p.mkv", "Container": "mkv"},
         ],
         "MediaStreams": [{"Type": "Subtitle", "Language": "ell"}]},
        {"Id": "movie-unknown", "Name": "Unknown Subs", "Type": "Movie", "ProviderIds": {"Tmdb": "155"},
         "MediaSources": [{"Id": "u1", "Container": "mp4"}]},
    ]
    jf_series = [
        {"Id": "series-bb", "Name": "Breaking Bad", "Type": "Series", "ProviderIds": {"Tvdb": "81189"}},
    ]
    jf_episodes = [
        {"Id": "ep-other", "Name": "Pilot", "Type": "Episode", "SeriesId": "series-other",
         "ParentIndexNumber": 1, "IndexNumber": 1},
        {"Id": "ep-bb-1", "Name": "Pilot", "Type": "Episode", "SeriesId": "series-bb",
         "ParentIndexNumber": 1, "IndexNumber": 1,
         "MediaSources": [{"Id": "e1", "Name": "/shows/bb/s01e01.mkv", "Path": "/shows/bb/s01e01.mkv", "Container": "mkv",
                           "MediaStreams": [{"Type": "Subtitle", "Language": "Greek, Modern (1453-)", "IsForced": True}]}]},
        {"Id": "ep-bb-2", "Name": "Cat's in the Bag", "Type": "Episode", "SeriesId": "series-bb",
         "ParentIndexNumber": 1, "IndexNumber": 2,
         "MediaSources": [{"Id": "e2", "Container": "mkv",
                           "MediaStreams": [{"Type": "Video"}, {"Type": "Audio"}]}]},
    ]
    token_user = {v["token"]: v["user"] for v in jf_users.values()}
    jf_hits = []

    class Jellyfin(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _read(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _send(self, code, obj=None, redirect=None):
            if redirect:
                self.send_response(code)
                self.send_header("Location", redirect)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw = json.dumps(obj or {}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            jf_hits.append(("POST", self.path))
            if not self.headers.get("Authorization", "").startswith("MediaBrowser "):
                return self._send(400, {"error": "Jellyfin client identity required"})
            if self.path.rstrip("/") != "/Users/AuthenticateByName":
                return self._send(404, {"error": "no"})
            body = self._read()
            name = str(body.get("Username") or "")
            pw = str(body.get("Pw") or body.get("Password") or "")
            rec = jf_users.get(name)
            if not rec or rec["password"] != pw:
                return self._send(401, {"error": "bad"})
            return self._send(200, {"AccessToken": rec["token"], "ServerId": rec["user"]["ServerId"], "User": rec["user"]})

        def do_GET(self):
            jf_hits.append(("GET", self.path))
            if self.path.startswith("/redirect-me"):
                return self._send(302, redirect="http://127.0.0.1/Users/Me")
            parsed = urllib.parse.urlparse(self.path)
            tok = (self.headers.get("X-Emby-Token") or "").strip()
            user = token_user.get(tok)
            if parsed.path.rstrip("/") == "/Users/Me":
                if not user:
                    return self._send(401, {"error": "bad token"})
                return self._send(200, user)
            if parsed.path.rstrip("/") != "/Items":
                return self._send(404, {"error": "no"})
            if not user:
                return self._send(401, {"error": "bad token"})
            qs = urllib.parse.parse_qs(parsed.query)
            def one(name, default=""):
                return (qs.get(name) or [default])[0]
            # 12.4 ignores AnyProviderIdEquals and would otherwise return the wrong title.
            ids = one("Ids")
            include = one("IncludeItemTypes")
            parent = one("ParentId")
            if ids:
                pool = jf_movies + jf_series + jf_episodes
                hit = [row for row in pool if row["Id"] == ids]
                return self._send(200, {"Items": hit, "TotalRecordCount": len(hit)})
            if include == "Episode" or parent:
                rows = [row for row in jf_episodes if not parent or row.get("SeriesId") == parent or row.get("ParentId") == parent]
                # Include a foreign episode so callers must filter by series.
                if parent:
                    rows = jf_episodes
                start = int(one("StartIndex", "0") or 0)
                limit = int(one("Limit", "100") or 100)
                page = rows[start:start + limit]
                return self._send(200, {"Items": page, "TotalRecordCount": len(rows)})
            pool = jf_series if include == "Series" else jf_movies
            start = int(one("StartIndex", "0") or 0)
            limit = int(one("Limit", "100") or 100)
            page = pool[start:start + limit]
            return self._send(200, {"Items": page, "TotalRecordCount": len(pool)})

    class RedirectJF(Jellyfin):
        def do_GET(self):
            jf_hits.append(("GET", self.path))
            return self._send(302, redirect="http://127.0.0.1:%d/Users/Me" % jf_srv.server_port)

    jf_srv = ThreadingHTTPServer(("127.0.0.1", 0), Jellyfin)
    threading.Thread(target=jf_srv.serve_forever, daemon=True).start()
    redir_srv = ThreadingHTTPServer(("127.0.0.1", 0), RedirectJF)
    threading.Thread(target=redir_srv.serve_forever, daemon=True).start()

    prev_jf = os.environ.get("JELLYFIN_URL")
    os.environ["JELLYFIN_URL"] = f"http://127.0.0.1:{jf_srv.server_port}"
    wl_pw = "wl-ui-secret"
    wl_srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, wl_pw))
    threading.Thread(target=wl_srv.serve_forever, daemon=True).start()
    wl_base = f"http://127.0.0.1:{wl_srv.server_port}"
    basic = {"Authorization": "Basic " + b64.b64encode(("tv:" + wl_pw).encode()).decode(),
             "Content-Type": "application/json"}

    def wl(path, body=None, token=None, headers=None, server=None, password=True):
        hdrs = dict(headers or {})
        if password and "Authorization" not in hdrs:
            hdrs.update(basic)
        if token:
            hdrs["X-Emby-Token"] = token
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request((server or wl_base) + path,
                                     method="POST" if body is not None else "GET",
                                     data=data, headers=hdrs)
        try:
            with urllib.request.urlopen(req) as r:
                raw = r.read()
                return r.status, json.loads(raw or b"{}"), dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                parsed = json.loads(raw or b"{}")
            except Exception:
                parsed = {"error": raw.decode() if raw else ""}
            return e.code, parsed, dict(e.headers)

    logs = []
    class Catch(logging.Handler):
        def emit(self, record):
            logs.append(record.getMessage())
    catch = Catch()
    logging.getLogger("orama-server").addHandler(catch)
    logging.getLogger().addHandler(catch)

    try:
        # UI_PASSWORD is required; the open test server has none.
        code, body, _ = wl("/api/tv/watchlist/status", server=base, password=False)
        assert code == 200 and body["password_set"] is False and body["enabled"] is False, body
        code, body, _ = wl("/api/tv/watchlist", token="tok-ada-secret", server=base, password=False)
        assert code == 403, (code, body)

        code, body, _ = wl("/api/tv/watchlist/status")
        assert code == 200 and body["enabled"] is True and body["jellyfin_configured"] is True, body

        # Existing TV API stays compatible.
        code, info, _ = wl("/api/tv")
        assert code == 200 and info["product"] == "watchlist-sync", info

        # Invalid Jellyfin session: 401 JSON, no browser Basic prompt.
        code, body, hdrs = wl("/api/tv/watchlist", token="tok-bad")
        assert code == 401 and "WWW-Authenticate" not in hdrs, (code, hdrs)
        code, body, hdrs = wl("/api/tv/watchlist")
        assert code == 401 and "WWW-Authenticate" not in hdrs, (code, hdrs)

        # Login, list, save, dedup. Password/token never logged or stored.
        calls.clear()
        code, login, _ = wl("/api/tv/watchlist/login", {"username": "ada", "password": "pw-ada-secret"})
        assert code == 200 and login["token"] == "tok-ada-secret", login
        assert login["profile"]["id"] == "srv-home:user-ada", login
        assert login["profile"]["name"] == "Ada"
        joined = "\n".join(logs)
        for secret in ("pw-ada-secret", "tok-ada-secret", "wl-ui-secret"):
            assert secret not in joined, secret
        stored = json.dumps({k: s.state.get(k) for k in ("settings", "plex_account")})
        assert "pw-ada-secret" not in stored and "tok-ada-secret" not in stored

        token = login["token"]
        code, listed, _ = wl("/api/tv/watchlist", token=token)
        assert code == 200 and listed["items"] == [], listed

        before = list(calls)
        code, saved, _ = wl("/api/tv/watchlist", {"kind": "movie", "tmdb": 27205, "title": "Inception", "year": 2010}, token=token)
        assert code == 200 and saved["item"]["created"] is True, saved
        code, saved2, _ = wl("/api/tv/watchlist", {"kind": "movie", "tmdb": 27205, "title": "Inception"}, token=token)
        assert code == 200 and saved2["item"]["created"] is False, saved2
        code, saved3, _ = wl("/api/tv/watchlist", {"kind": "show", "tvdb": 81189, "title": "Breaking Bad"}, token=token)
        assert code == 200 and saved3["item"]["tvdb"] == 81189, saved3
        code, listed, _ = wl("/api/tv/watchlist", token=token)
        assert {(x["kind"], x.get("tmdb") or x.get("tvdb")) for x in listed["items"]} == {("movie", 27205), ("show", 81189)}
        assert calls == before, "save must not touch Arr or Plex"

        # Validation
        for bad in ({"kind": "book", "tmdb": 1}, {"kind": "movie"}, {"kind": "show", "tvdb": -1},
                    {"kind": "movie", "tmdb": 1, "year": 12}, {"kind": "movie", "tmdb": 1.5},
                    {"kind": "movie", "tmdb": True}):
            code, body, _ = wl("/api/tv/watchlist", bad, token=token)
            assert code == 400, (bad, code, body)

        # Profile isolation and verified id, not the display name.
        code, login_b, _ = wl("/api/tv/watchlist/login", {"username": "bea", "password": "pw-bea-secret"})
        assert code == 200
        code, listed_b, _ = wl("/api/tv/watchlist", token=login_b["token"])
        assert listed_b["items"] == [], listed_b
        jf_users["ada"]["user"]["Name"] = "Ada Lovelace"
        token_user["tok-ada-secret"]["Name"] = "Ada Lovelace"
        code, listed, _ = wl("/api/tv/watchlist", token=token)
        assert listed["profile"]["id"] == "srv-home:user-ada"
        assert len(listed["items"]) == 2, listed

        # Restricted / missing-policy / disabled fail closed for list, catalog save, restore, request.
        for user, pw, tok in (("kid", "pw-kid-secret", "tok-kid-secret"),
                              ("nopol", "pw-nopol-secret", "tok-nopol-secret"),
                              ("dis", "pw-dis-secret", "tok-dis-secret"),
                              ("lim", "pw-lim-secret", "tok-lim-secret")):
            code, body, _ = wl("/api/tv/watchlist/login", {"username": user, "password": pw})
            assert code == 403, (user, code, body)
            assert "token" not in body
            for path, payload in (("/api/tv/watchlist", None),
                                  ("/api/tv/watchlist/export", None),
                                  ("/api/tv/watchlist", {"kind": "movie", "tmdb": 1, "title": "X"}),
                                  ("/api/tv/watchlist/restore", {"items": [{"kind": "movie", "tmdb": 1}]}),
                                  ("/api/tv/watchlist/request", {"kind": "movie", "tmdb": 27205})):
                code, body, hdrs = wl(path, payload, token=tok)
                assert code == 403, (user, path, code, body)
                assert "WWW-Authenticate" not in hdrs

        for unsafe in ({k: v for k, v in OPEN_POLICY.items() if k != "EnableMediaPlayback"},
                       {"IsDisabled": False}, {**OPEN_POLICY, "AllowedTags": ["Kids"]},
                       {**OPEN_POLICY, "BlockedMediaFolders": ["films"]}):
            token_user["tok-ada-secret"]["Policy"] = unsafe
            code, _, _ = wl("/api/tv/watchlist/request", {"kind": "movie", "tmdb": 27205}, token=token)
            assert code == 403
        token_user["tok-ada-secret"]["Policy"] = OPEN_POLICY

        # Remove has no Arr/Plex side effects.
        calls.clear()
        code, removed, _ = wl("/api/tv/watchlist/remove", {"kind": "show", "tvdb": 81189}, token=token)
        assert code == 200 and removed["removed"] is True, removed
        assert calls == [], calls

        # Explicit request uses tv_request and respects dry run.
        s.settings.update({"dry_run": True})
        calls.clear()
        code, reqd, _ = wl("/api/tv/watchlist/request", {"kind": "movie", "tmdb": 27205}, token=token)
        assert code == 200 and reqd["status"] == "dry-run", reqd
        assert not [c for c in calls if c[0] == "POST" and str(c[1]).endswith("/movie")]
        s.settings.update({"dry_run": False})

        assert ("radarr", 27205, -1) not in s.state.cleanup_keeps()
        # A failed Keep write must abort before Arr receives a request.
        with patch.object(s.state, "cleanup_keep", side_effect=sqlite3.OperationalError("disk full")):
            code, result, _ = wl("/api/tv/watchlist/request", {"kind": "movie", "tmdb": 18382}, token=token)
            assert code == 503 and not s.state.is_handled("radarr", 18382)
            assert not [c for c in calls if c[0] == "POST" and str(c[1]).endswith("/movie")]
        code, result, _ = wl("/api/tv/watchlist/request", {"kind": "movie", "tmdb": 18382}, token=token)
        assert code == 200 and result["status"] == "added", result
        assert ("radarr", 18382, -1) in s.state.cleanup_keeps()
        s.state.cleanup_unkeep("radarr", 18382)
        code, result, _ = wl("/api/tv/watchlist/request", {"kind": "movie", "tmdb": 18382}, token=token)
        assert result["status"] == "already-there" and ("radarr", 18382, -1) in s.state.cleanup_keeps()

        # Export / additive restore in one shot; existing rows stay.
        code, exported, _ = wl("/api/tv/watchlist/export", token=token)
        assert code == 200 and exported["kind"] == "orama-watchlist" and exported["profile"] == "srv-home:user-ada"
        code, restored, _ = wl("/api/tv/watchlist/restore", {
            "items": exported["items"] + [
                {"kind": "movie", "tmdb": 438631, "title": "Dune", "added_at": 1234},
                {"kind": "movie", "tmdb": "nope"},
                {"kind": "show", "tvdb": 81189, "title": "Breaking Bad"},
            ]
        }, token=token)
        assert code == 200 and restored["added"] == 2 and restored["invalid"] == 1, restored
        assert restored["items"][-1]["added_at"] == 1234
        ids = {(x["kind"], x.get("tmdb") or x.get("tvdb")) for x in restored["items"]}
        assert ("movie", 27205) in ids and ("movie", 438631) in ids and ("show", 81189) in ids
        code, again, _ = wl("/api/tv/watchlist/restore", {"items": [{"kind": "movie", "tmdb": 27205}]}, token=token)
        assert again["added"] == 0 and again["skipped"] == 1, again
        code, too_many, _ = wl("/api/tv/watchlist/restore",
                               {"items": [{"kind": "movie", "tmdb": i} for i in range(1, 502)]}, token=token)
        assert code == 400, too_many

        # Redirects from Jellyfin are refused.
        os.environ["JELLYFIN_URL"] = f"http://127.0.0.1:{redir_srv.server_port}"
        code, body, _ = wl("/api/tv/watchlist", token=token)
        assert code == 502, (code, body)
        os.environ["JELLYFIN_URL"] = f"http://127.0.0.1:{jf_srv.server_port}"

        # Old database without the new table still opens, and a restart keeps rows.
        old = tempfile.mkdtemp()
        db = sqlite3.connect(os.path.join(old, "watchlist-sync.db"))
        db.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
        db.execute("INSERT INTO kv VALUES ('client_id', 'old-client')")
        db.commit()
        db.close()
        old_sync = app.Syncer(old)
        old_srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(old_sync, wl_pw))
        threading.Thread(target=old_srv.serve_forever, daemon=True).start()
        old_base = f"http://127.0.0.1:{old_srv.server_port}"
        code, saved, _ = wl("/api/tv/watchlist", {"kind": "movie", "tmdb": 155, "title": "The Dark Knight"},
                            token=token, server=old_base)
        assert code == 200, saved
        old_srv.shutdown()
        restarted = app.Syncer(old)
        rst_srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(restarted, wl_pw))
        threading.Thread(target=rst_srv.serve_forever, daemon=True).start()
        code, listed, _ = wl("/api/tv/watchlist", token=token, server=f"http://127.0.0.1:{rst_srv.server_port}")
        assert code == 200 and listed["items"][0]["tmdb"] == 155, listed
        rst_srv.shutdown()

        # Greek language labels from Jellyfin 12.4, and no top-level fallback across versions.
        assert watchlist.greek_language("ell") and watchlist.greek_language("Greek, Modern (1453-)")
        assert not watchlist.greek_language("eng")
        versions = watchlist.classify_greek_versions(jf_movies[1])
        assert versions[0]["greek"] == "full" and versions[1]["greek"] == "unknown", versions
        dumped = json.dumps(versions)
        assert "/data/" not in dumped and "/secret/" not in dumped and "Inception.mkv" not in dumped

        code, login_adm, _ = wl("/api/tv/watchlist/login", {"username": "adm", "password": "pw-adm-secret"})
        assert code == 200 and login_adm["profile"]["admin"] is True, login_adm
        adm = login_adm["token"]

        # Library scan must not trust AnyProviderIdEquals; details stay path-free.
        code, greek, _ = wl("/api/tv/watchlist/subtitles?kind=movie&tmdb=27205", token=adm)
        assert code == 200 and greek["found"] is True, greek
        assert [v["greek"] for v in greek["versions"]] == ["full", "unknown"], greek
        blob = json.dumps(greek)
        assert "/data/" not in blob and "/secret/" not in blob and "tok-adm-secret" not in blob
        code, missing, _ = wl("/api/tv/watchlist/subtitles?kind=movie&tmdb=999999", token=adm)
        assert code == 200 and missing["found"] is False and missing["greek"] == "unknown", missing
        code, show, _ = wl("/api/tv/watchlist/subtitles?kind=show&tvdb=81189", token=adm)
        assert code == 200 and show["found"] is True, show
        assert {(e["season"], e["episode"]) for e in show["episodes"]} == {(1, 1), (1, 2)}
        code, ep, _ = wl("/api/tv/watchlist/subtitles?kind=episode&tvdb=81189&season=1&episode=1", token=adm)
        assert code == 200 and ep["versions"][0]["greek"] == "forced", ep
        code, ep2, _ = wl("/api/tv/watchlist/subtitles?kind=episode&tvdb=81189&season=1&episode=2", token=adm)
        assert ep2["versions"][0]["greek"] == "none", ep2
        code, kid_subs, _ = wl("/api/tv/watchlist/subtitles?kind=movie&tmdb=27205", token="tok-kid-secret")
        assert code == 403, kid_subs

        # Show lookup uses the scan row; a large episode list still pages fully.
        jf_hits.clear()
        series = watchlist.find_library_title(adm, "user-adm", "show", 81189)
        assert series and series["Id"] == "series-bb" and series["Name"] == "Breaking Bad", series
        assert not any("Ids=" in path or "MediaSources" in path for method, path in jf_hits if method == "GET"), jf_hits

        # Restricted Jellyfin TVs cannot bypass Search again, auto-fetch, request, or delete.
        code, denied_search, _ = wl("/api/tv/search-again", {"kind": "movie", "tmdb": 27205}, token="tok-kid-secret")
        assert code == 403, denied_search
        code, denied_auto, _ = wl("/api/tv/auto-fetch", {"tmdb": 27205, "triggerId": "kid-auto"}, token="tok-kid-secret")
        assert code == 403, denied_auto
        code, denied_auto_get, _ = wl("/api/tv/auto-fetch?tmdb=27205&triggerId=kid-auto", token="tok-kid-secret")
        assert code == 403, denied_auto_get
        code, denied_request, _ = wl("/api/tv/request", {"kind": "movie", "tmdb": 27205}, token="tok-kid-secret")
        assert code == 403, denied_request
        code, denied_delete, _ = wl("/api/tv/delete", {"kind": "movie", "tmdb": 27205}, token="tok-kid-secret")
        assert code == 403, denied_delete
        code, plex_search, _ = wl("/api/tv/search-again", {"kind": "movie", "tmdb": 27205})
        assert code != 403, plex_search
        code, plex_auto, _ = wl("/api/tv/auto-fetch", {"tmdb": 27205, "triggerId": "plex-auto"})
        assert code != 403, plex_auto
        code, plex_request, _ = wl("/api/tv/request", {"kind": "movie", "tmdb": 27205})
        assert code != 403, plex_request
        code, plex_delete, _ = wl("/api/tv/delete", {"kind": "movie", "tmdb": 27205})
        assert code != 403, plex_delete
        s.settings.update({"request_approval": True, "request_limit_day": 0, "auto_fetch": True})
        s.cfg = app.Config(s.settings.all())
        try:
            with patch.object(s, "tv_auto_precheck", return_value=None):
                code, pending_auto, _ = wl("/api/tv/auto-fetch", {"tmdb": 27205, "triggerId": "ada-auto"},
                                           token="tok-ada-secret")
                assert code == 200 and pending_auto.get("status") == "pending", pending_auto
                s.settings.update({"request_approval": False, "request_limit_day": 1})
                s.cfg = app.Config(s.settings.all())
                code, limited_auto, _ = wl("/api/tv/auto-fetch", {"tmdb": 155, "triggerId": "ada-auto-2"},
                                           token="tok-ada-secret")
                assert code == 429, (code, limited_auto)
        finally:
            s.settings.update({"request_approval": False, "request_limit_day": 0, "auto_fetch": False})
            s.cfg = app.Config(s.settings.all())

        s.settings.update({"request_approval": True, "auto_fetch": False})
        s.cfg = app.Config(s.settings.all())
        try:
            code, disabled_auto, _ = wl("/api/tv/auto-fetch", {"tmdb": 27205, "triggerId": "ada-auto-off"},
                                       token="tok-ada-secret")
            assert code == 200 and disabled_auto.get("status") == "disabled", disabled_auto
            s.settings.update({"auto_fetch": True, "auto_fetch_free_gib": 50})
            s.cfg = app.Config(s.settings.all())
            with patch.object(s, "tv_auto_precheck", return_value={"status": "low-space"}):
                code, space_auto, _ = wl("/api/tv/auto-fetch", {"tmdb": 27205, "triggerId": "ada-auto-space"},
                                         token="tok-ada-secret")
            assert code == 200 and space_auto.get("status") == "low-space", space_auto
        finally:
            s.settings.update({"request_approval": False, "auto_fetch": False})
            s.cfg = app.Config(s.settings.all())

        s.settings.update({"request_approval": False, "request_limit_day": 1, "auto_fetch": True})
        s.cfg = app.Config(s.settings.all())
        approvals.ensure_table(s.state.db)
        started = threading.Event()
        release = threading.Event()

        def slow_fetch(tid, trigger):
            started.set()
            release.wait(2)
            return {"status": "added"}

        try:
            with patch.object(s, "tv_auto_precheck", return_value=None), \
                 patch.object(s, "tv_auto_fetch", side_effect=slow_fetch):
                results = []

                def run(trig, tmdb):
                    results.append((trig, tmdb, wl("/api/tv/auto-fetch", {"tmdb": tmdb, "triggerId": trig},
                                                   token="tok-bea-secret")))

                t1 = threading.Thread(target=run, args=("bea-par-1", 101))
                t1.start()
                assert started.wait(2)
                t2 = threading.Thread(target=run, args=("bea-par-2", 102))
                t2.start()
                t2.join(2)
                release.set()
                t1.join(2)
                codes = sorted(r[2][0] for r in results)
                assert codes == [200, 429], results
                winner = next(r for r in results if r[2][0] == 200)
                code, again, _ = wl("/api/tv/auto-fetch", {"tmdb": winner[1], "triggerId": winner[0]},
                                    token="tok-bea-secret")
                assert code == 200, (code, again)
        finally:
            release.set()
            s.settings.update({"request_limit_day": 0, "auto_fetch": False})
            s.cfg = app.Config(s.settings.all())

        s.settings.update({"request_approval": False, "request_limit_day": 0, "auto_fetch": True,
                           "radarr_api_key": "k_rad_secret"})
        s.cfg = app.Config(s.settings.all())
        try:
            secret = "k_rad_secret"
            with patch.object(s, "tv_auto_precheck", side_effect=requests.RequestException("Radarr key " + secret)):
                code, precheck_err, _ = wl("/api/tv/auto-fetch", {"tmdb": 27205, "triggerId": "ada-precheck"},
                                           token="tok-ada-secret")
            assert code == 502, (code, precheck_err)
            assert secret not in json.dumps(precheck_err), precheck_err
            assert "Could not verify Radarr availability" in precheck_err.get("error", ""), precheck_err
        finally:
            s.settings.update({"auto_fetch": False})
            s.cfg = app.Config(s.settings.all())

        approvals.ensure_table(s.state.db)
        s.settings.update({"request_limit_day": 2, "request_limit_week": 0})
        ada = {"id": "user-ada", "name": "Ada"}
        bea = {"id": "user-bea", "name": "Bea"}
        dune = {"kind": "movie", "ext_id": 27205, "title": "Dune"}
        heat = {"kind": "movie", "ext_id": 949, "title": "Heat"}
        first = approvals.reserve_auto(s, ada, dune, "same-trig")
        assert approvals.reserve_auto(s, ada, dune, "same-trig") == first
        try:
            approvals.reserve_auto(s, ada, heat, "same-trig")
            raise AssertionError("a different title reused the reservation")
        except approvals.RequestError as e:
            assert e.status == 409, e
        try:
            approvals.reserve_auto(s, bea, dune, "same-trig")
            raise AssertionError("a different profile reused the reservation")
        except approvals.RequestError as e:
            assert e.status == 409, e
        other = approvals.reserve_auto(s, ada, heat, "other-trig")
        approvals.finish_auto(s, first, False)
        row = s.state.db.execute("SELECT status FROM request_queue WHERE id=?", (other,)).fetchone()
        assert row and row[0] == "sending", row
        leftover = s.state.db.execute("SELECT req_id FROM auto_fetch_quota WHERE trigger=?", ("other-trig",)).fetchone()
        assert leftover and leftover[0] == other, leftover
        approvals.finish_auto(s, other, True)
        approvals.finish_auto(s, other, False)  # late failure of an identical request
        assert approvals.reserve_auto(s, ada, heat, "other-trig") == other
        held = approvals.reserve_auto(s, bea, dune, "pending-trig", "pending")
        assert approvals.reserve_auto(s, bea, dune, "pending-trig", "pending") == held
        s.settings.update({"request_limit_day": 0})

        # Identical concurrent POSTs share one reservation. A late success must still count.
        s.settings.update({"request_approval": False, "request_limit_day": 0, "auto_fetch": True})
        s.cfg = app.Config(s.settings.all())
        approvals.ensure_table(s.state.db)
        used = s.state.db.execute(
            "SELECT COUNT(*) FROM request_queue WHERE profile=? AND created_at>=? "
            "AND status IN ('pending','approved','sent','sending','approving')",
            ("srv-home:user-ada", int(time.time()) - 86400),
        ).fetchone()[0]
        s.settings.update({"request_limit_day": int(used) + 1})
        s.cfg = app.Config(s.settings.all())
        first_in = threading.Event()
        second_in = threading.Event()
        fail_now = threading.Event()
        succeed_now = threading.Event()
        fetch_n = {"i": 0}
        fetch_lock = threading.Lock()

        def split_fetch(tid, trigger):
            with fetch_lock:
                fetch_n["i"] += 1
                n = fetch_n["i"]
            if n == 1:
                first_in.set()
                fail_now.wait(2)
                raise RuntimeError("transient auto-fetch failure")
            second_in.set()
            succeed_now.wait(2)
            return {"status": "added"}

        try:
            with patch.object(s, "tv_auto_precheck", return_value=None), \
                 patch.object(s, "tv_auto_fetch", side_effect=split_fetch):
                race = []

                def run_race():
                    race.append(wl("/api/tv/auto-fetch", {"tmdb": 603, "triggerId": "ada-race"},
                                   token="tok-ada-secret"))

                t1 = threading.Thread(target=run_race)
                t1.start()
                assert first_in.wait(2)
                t2 = threading.Thread(target=run_race)
                t2.start()
                assert second_in.wait(2)
                fail_now.set()
                t1.join(2)
                succeed_now.set()
                t2.join(2)
                codes = sorted(r[0] for r in race)
                assert 200 in codes, race
                row = s.state.db.execute(
                    "SELECT r.status FROM auto_fetch_quota q JOIN request_queue r ON r.id=q.req_id "
                    "WHERE q.trigger=?", ("ada-race",),
                ).fetchone()
                assert row and row[0] == "sent", row
                code, blocked, _ = wl("/api/tv/auto-fetch", {"tmdb": 604, "triggerId": "ada-race-next"},
                                      token="tok-ada-secret")
                assert code == 429, (code, blocked)
        finally:
            fail_now.set()
            succeed_now.set()
            s.settings.update({"request_limit_day": 0, "auto_fetch": False})
            s.cfg = app.Config(s.settings.all())

        # Approval-held auto-fetch must be visible to GET, and a deny must stick to the trigger.
        s.settings.update({"request_approval": True, "request_limit_day": 0, "auto_fetch": True})
        s.cfg = app.Config(s.settings.all())
        try:
            with patch.object(s, "tv_auto_precheck", return_value=None):
                code, held_auto, _ = wl("/api/tv/auto-fetch", {"tmdb": 605, "triggerId": "ada-hold"},
                                        token="tok-ada-secret")
                assert code == 200 and held_auto.get("status") == "pending", held_auto
                code, held_get, _ = wl("/api/tv/auto-fetch?tmdb=605&triggerId=ada-hold",
                                       token="tok-ada-secret")
                assert code == 200 and held_get.get("status") == "pending", held_get
                code, denied_hold, _ = wl("/api/requests/decide",
                                          {"id": held_auto["id"], "action": "deny"})
                assert code == 200 and denied_hold.get("status") == "denied", denied_hold
                code, retry_hold, _ = wl("/api/tv/auto-fetch", {"tmdb": 605, "triggerId": "ada-hold"},
                                         token="tok-ada-secret")
                assert code == 200 and retry_hold.get("status") != "pending", retry_hold
                pending_again = s.state.db.execute(
                    "SELECT COUNT(*) FROM request_queue WHERE profile=? AND ext_id=? AND status='pending'",
                    ("srv-home:user-ada", 605),
                ).fetchone()[0]
                assert pending_again == 0, pending_again
                code, denied_get, _ = wl("/api/tv/auto-fetch?tmdb=605&triggerId=ada-hold",
                                         token="tok-ada-secret")
                assert code == 200 and denied_get.get("status") not in ("pending", "not-recorded"), denied_get
        finally:
            s.settings.update({"request_approval": False, "auto_fetch": False})
            s.cfg = app.Config(s.settings.all())

        # Saved-only Plex import: admin, isolated token, blocked while Plex sync is configured.
        prev_import = os.environ.get("ORAMA_IMPORT_PLEX_TOKEN")
        os.environ["ORAMA_IMPORT_PLEX_TOKEN"] = "import-plex-token"
        try:
            code, st, _ = wl("/api/tv/watchlist/import", token=token)
            assert code == 200 and st["available"] is False and st["admin"] is False, st
            code, denied, _ = wl("/api/tv/watchlist/import", {}, token=token)
            assert code == 403, denied
            s.settings.update({"plex_token": "tok-from-pin"})
            code, blocked, _ = wl("/api/tv/watchlist/import", token=adm)
            assert code == 200 and blocked["available"] is False and blocked["plex_sync_configured"] is True, blocked
            code, blocked_run, _ = wl("/api/tv/watchlist/import", {}, token=adm)
            assert code == 409, blocked_run
            s.settings.update({"plex_token": ""})
            code, ready, _ = wl("/api/tv/watchlist/import", token=adm)
            assert code == 200 and ready["available"] is True, ready
            wl("/api/tv/watchlist", {"kind": "movie", "tmdb": 27205, "title": "Keep this title", "year": 2010}, token=adm)
            calls.clear()
            code, imported, _ = wl("/api/tv/watchlist/import", {}, token=adm)
            assert code == 200 and imported["added"] >= 1, imported
            assert imported["skipped"] >= 1, imported
            kept = next(x for x in imported["items"] if x.get("tmdb") == 27205)
            assert kept["title"] == "Keep this title" and kept["year"] == 2010, kept
            assert any(x.get("tvdb") == 81189 for x in imported["items"])
            assert not [c for c in calls if c[0] == "POST" and str(c[1]).endswith(("/movie", "/series"))]
            joined = "\n".join(logs)
            assert "import-plex-token" not in joined and "import-plex-token" not in json.dumps(imported)
            code, again, _ = wl("/api/tv/watchlist/import", {}, token=adm)
            assert again["added"] == 0 and again["skipped"] >= 2, again
            old_max = watchlist.IMPORT_PLEX_MAX
            watchlist.IMPORT_PLEX_MAX = 1
            try:
                other = tempfile.mkdtemp()
                other_sync = app.Syncer(other)
                other_srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(other_sync, wl_pw))
                threading.Thread(target=other_srv.serve_forever, daemon=True).start()
                other_base = f"http://127.0.0.1:{other_srv.server_port}"
                code, first, _ = wl("/api/tv/watchlist/import", {}, token=adm, server=other_base)
                assert code == 200 and first["added"] == 1 and first["truncated"] is True, first
                code, second, _ = wl("/api/tv/watchlist/import", {"offset": first["next_offset"]}, token=adm, server=other_base)
                assert code == 200 and second["added"] == 1, second
                with patch.object(app.Plex, "own_watchlist", return_value=[
                        ("x", "No id", "movie"), ("y", "Found", "movie")]), \
                     patch.object(app.Plex, "guids", side_effect=[{}, {"tmdb": "70003"}]):
                    code, part, _ = wl("/api/tv/watchlist/import", {}, token=adm, server=other_base)
                    assert part["unmatched"] == 1 and part["next_offset"] == 1
                    code, part, _ = wl("/api/tv/watchlist/import", {"offset": 1}, token=adm, server=other_base)
                    assert part["added"] == 1 and not part["truncated"]
                other_srv.shutdown()
            finally:
                watchlist.IMPORT_PLEX_MAX = old_max
        finally:
            s.settings.update({"plex_token": ""})
            if prev_import is None:
                os.environ.pop("ORAMA_IMPORT_PLEX_TOKEN", None)
            else:
                os.environ["ORAMA_IMPORT_PLEX_TOKEN"] = prev_import

        ui = ui_source()
        assert "Sign in with Jellyfin" in ui
        assert "X-Emby-Token" in ui
        assert "Import Plex watchlist" in ui and "Greek" in ui
        assert "localStorage" not in ui and "sessionStorage" not in ui
        with open(os.path.join(app.HERE, "Dockerfile"), encoding="utf-8") as f:
            copied = f.read()
        assert "watchlist.py" in copied and "ready.py" in copied and "discovery.py" in copied
        assert "household.py" in copied
        assert "companion.py" in copied and "companion.html" in copied
        assert "manage.py" in copied
        assert "lists.py" in copied
        assert "avail.py" in copied
        assert "approvals.py" in copied
        assert app.VERSION == "3.10.1"
        print("native watchlist tests OK")
    finally:
        logging.getLogger("orama-server").removeHandler(catch)
        logging.getLogger().removeHandler(catch)
        wl_srv.shutdown()
        jf_srv.shutdown()
        redir_srv.shutdown()
        if prev_jf is None:
            os.environ.pop("JELLYFIN_URL", None)
        else:
            os.environ["JELLYFIN_URL"] = prev_jf

def watchlist_library_scan_tests():
    from unittest.mock import patch

    def pages(rows, total):
        def fake(token, user_id, params, version, fields=None):
            start = int(params.get("StartIndex") or 0)
            limit = int(params.get("Limit") or watchlist.LIBRARY_PAGE)
            return rows[start:start + limit], total
        return fake

    movies = [{"Id": f"m{i}", "Name": f"Movie {i}", "ProviderIds": {"Tmdb": str(i)}} for i in range(150)]
    with patch.object(watchlist, "_jellyfin_items", pages(movies, 0)):
        found = list(watchlist._scan_library("tok", "user", "Movie", "3.0.0-alpha.2"))
        assert [row["Id"] for row in found] == [row["Id"] for row in movies], len(found)
    with patch.object(watchlist, "_jellyfin_items", pages(movies, None)):
        found = list(watchlist._scan_library("tok", "user", "Movie", "3.0.0-alpha.2"))
        assert len(found) == 150, len(found)

    old_max = watchlist.LIBRARY_SCAN_MAX
    watchlist.LIBRARY_SCAN_MAX = 250
    try:
        def endless(token, user_id, params, version, fields=None):
            start = int(params.get("StartIndex") or 0)
            return [{"Id": f"x{start + i}"} for i in range(watchlist.LIBRARY_PAGE)], 0
        def endless_omitted(token, user_id, params, version, fields=None):
            start = int(params.get("StartIndex") or 0)
            return [{"Id": f"y{start + i}"} for i in range(watchlist.LIBRARY_PAGE)], None
        with patch.object(watchlist, "_jellyfin_items", endless_omitted):
            try:
                list(watchlist._scan_library("tok", "user", "Movie", "3.0.0-alpha.2"))
                raise AssertionError("omitted TotalRecordCount must still honor LIBRARY_SCAN_MAX")
            except watchlist.WatchlistError as e:
                assert e.status == 502 and "Library scan limit reached" in e.message, e.message
        with patch.object(watchlist, "_jellyfin_items", endless):
            try:
                list(watchlist._scan_library("tok", "user", "Movie", "3.0.0-alpha.2"))
                raise AssertionError("TotalRecordCount 0 must still honor LIBRARY_SCAN_MAX")
            except watchlist.WatchlistError as e:
                assert e.status == 502, e.message
    finally:
        watchlist.LIBRARY_SCAN_MAX = old_max

    episodes = [{
        "Id": f"ep-{i}", "Name": f"Episode {i}", "SeriesId": "series-long",
        "ParentIndexNumber": 1 + (i // 20), "IndexNumber": 1 + (i % 20),
    } for i in range(450)]
    with patch.object(watchlist, "_jellyfin_items", pages(episodes, 0)):
        listed = watchlist.list_library_episodes("tok", "user", "series-long")
        assert len(listed) == 450, len(listed)
        assert listed[0]["episode"] == 1 and listed[-1]["id"] == "ep-449", listed[-1]

    with patch.object(watchlist, "_jellyfin_items", return_value=([], 0)):
        try:
            watchlist.fetch_item_details("tok", "user", "movie-inc")
            raise AssertionError("empty item details must fail")
        except watchlist.WatchlistError as e:
            assert e.status == 502 and "could not confirm" in e.message, e.message
    with patch.object(watchlist, "_jellyfin_items", return_value=([{"Id": "other-item", "Name": "Wrong"}], 1)):
        try:
            watchlist.fetch_item_details("tok", "user", "movie-inc")
            raise AssertionError("mismatched item details must fail")
        except watchlist.WatchlistError as e:
            assert e.status == 502, e.message

    print("watchlist library scan tests OK")


watchlist_library_scan_tests()
native_watchlist_tests()


def ready_server_tests():
    import base64 as b64
    import threading
    import time
    import urllib.error
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from unittest.mock import patch
    import ready

    ranked = ready.rank_subtitle_results([
        {"provider": "opensubtitles", "score": 80, "forced": False,
         "release": "Inception.2010.1080p.WEB-DL.x264-OTHER"},
        {"provider": "subs4free", "score": 78, "forced": False,
         "release": "Inception.2010.2160p.BluRay.x265-GRP"},
        {"provider": "forcedsrc", "score": 99, "forced": True,
         "release": "Inception.2010.2160p.BluRay.x265-GRP"},
        {"provider": "low", "score": 40, "forced": False,
         "release": "Inception.2010.2160p.BluRay.x265-GRP"},
    ], scene_name="Inception.2010.2160p.BluRay.x265-GRP")
    assert ranked[0]["provider"] == "subs4free", ranked
    assert "Release group" in ranked[0]["match_reason"] and "2160p" in ranked[0]["match_reason"], ranked[0]
    assert ranked[0]["score"] == 78
    forced = next(x for x in ranked if x["provider"] == "forcedsrc")
    assert forced["match_score"] < ranked[0]["match_score"]
    pick = ready.pick_auto_candidate(ranked, 65)
    assert pick and pick["provider"] == "subs4free" and pick["forced"] is False, pick
    adventure = ready.tokenize_release("Adventure.2019.DVDRip.x264-GRP")
    assert "dv" not in adventure["tokens"] and "dovi" not in adventure["tokens"], adventure
    dvd = ready.tokenize_release("Movie.2020.DVD.x264-GRP")
    assert "dv" not in dvd["tokens"], dvd
    dovi = ready.tokenize_release("Film.2021.2160p.BluRay.DV.x265-GRP")
    assert "dv" in dovi["tokens"], dovi
    scope = ready.quality_detail({
        "MediaSources": [{"MediaStreams": [
            {"Type": "Video", "Width": 3840, "Height": 1608, "DisplayTitle": "Adventure DVD"},
        ]}],
    })
    assert "2160p" in scope and "HDR" not in scope, scope
    bazarr_scope = ready.quality_detail(None, {
        "sceneName": "Adventure.2019.DVDRip.x264-GRP",
        "path": "/movies/Adventure.2019.DVDRip.x264-GRP.mkv",
    })
    assert "HDR" not in bazarr_scope, bazarr_scope
    for bad in (
        {"kind": "episode", "tvdb": 81189, "season": True, "episode": 1},
        {"kind": "episode", "tvdb": 81189, "season": 1, "episode": False},
        {"kind": "movie", "tmdb": 27205, "year": True},
        {"kind": "movie", "tmdb": 27205, "year": 1879},
        {"kind": "movie", "tmdb": 27205, "year": 2101},
        {"kind": "movie", "tmdb": 27205, "year": 10 ** 20},
    ):
        try:
            ready.parse_retry_body(bad)
            raise AssertionError(f"retry body must reject {bad}")
        except watchlist.WatchlistError as e:
            assert e.status == 400, (bad, e.status, e.message)
    ok_year = ready.parse_retry_body({"kind": "movie", "tmdb": 27205, "year": 2010})
    assert ok_year["year"] == 2010, ok_year
    prev_score = os.environ.get("SUBTITLE_MIN_SCORE")
    os.environ["SUBTITLE_MIN_SCORE"] = "0"
    try:
        with tempfile.TemporaryDirectory() as score_td:
            score_sy = app.Syncer(score_td)
            try:
                assert score_sy.settings.all()["subtitle_min_score"] == 0, score_sy.settings.all()["subtitle_min_score"]
                assert app.Config(score_sy.settings.all()).subtitle_min_score == 0
            finally:
                score_sy.state.db.close()
    finally:
        if prev_score is None:
            os.environ.pop("SUBTITLE_MIN_SCORE", None)
        else:
            os.environ["SUBTITLE_MIN_SCORE"] = prev_score
    with patch.object(ready, "_jellyfin_json", return_value=[{
        "Id": "user-adm", "Name": "Admin",
        "Policy": {"IsDisabled": False, "EnableMediaPlayback": True, "EnableAllFolders": True,
                   "IsAdministrator": True, "MaxParentalRating": None, "BlockedTags": [],
                   "AllowedTags": [], "BlockUnratedItems": [], "BlockedMediaFolders": []},
    }]):
        admin = ready.jellyfin_admin_profile("jf-key")
        assert admin and admin["user_id"] == "user-adm" and admin["server_id"] == "jellyfin", admin
    web = ready.rank_subtitle_results([
        {"provider": "a", "score": 70, "forced": False, "release": "Show.S01E01.1080p.WEB-DL-NTb"},
        {"provider": "b", "score": 70, "forced": False, "release": "Show.S01E01.720p.HDTV-GRP"},
    ], scene_name="Show.S01E01.1080p.WEB-DL-NTb")
    assert web[0]["provider"] == "a" and ("WEB-DL" in web[0]["match_reason"] or "1080p" in web[0]["match_reason"]), web

    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        try:
            sy.settings.update({
                "plex_token": "",
                "radarr_url": "http://localhost:7878", "radarr_api_key": "rk",
                "sonarr_url": "http://localhost:8989", "sonarr_api_key": "sk",
                "bazarr_url": "http://localhost:6767", "bazarr_api_key": "bzkey",
                "dry_run": False, "subtitle_retries": True, "subtitle_retry_max": 4,
                "subtitle_min_score": 65, "notify_ready": True,
                "ntfy_url": "https://ntfy.example/house",
                "jellyfin_api_key": "jf-secret-key-31",
            })
            pub = sy.settings.public()
            assert "jellyfin_api_key" not in pub and pub["jellyfin_api_key_set"] is True
            assert "jf-secret-key-31" not in json.dumps(pub)
            assert "jellyfin_api_key" in app.SECRETS
            assert "jf-secret-key-31" in sy.all_secrets()
            skipped = sy._run_once()
            assert skipped.get("skipped") and "Sign in with Plex" in skipped["skipped"], skipped

            notes = []
            def watch_notify(event, title, year=None, who="", detail="", poster="", dedupe=None):
                notes.append({"event": event, "title": title, "detail": detail, "dedupe": dedupe})
                return app.Syncer.notify(sy, event, title, year=year, who=who, detail=detail,
                                         poster=poster, dedupe=dedupe)
            sy.notify = watch_notify

            class Hist:
                def __init__(self, records):
                    self.records = records
                def get(self, path, **params):
                    assert path == "/history" and params.get("eventType") == 3
                    return {"records": list(self.records)}
                def find(self, tmdb, imdb=""):
                    return {"id": 31, "tmdbId": 27205, "title": "Inception"}

            movie_rec = {"id": 5, "eventType": "downloadFolderImported", "movieId": 31,
                         "movie": {"title": "Inception", "year": 2010, "tmdbId": 27205}}
            sy.radarr = Hist([])
            sy.sonarr = None
            sy.state.set("ready_history_cursor_radarr", "4")
            sy.radarr.records = [movie_rec]
            posted = []
            greek_ready = {"on": False}

            def fake_get(url, params=None, headers=None, timeout=None, **kw):
                if url.endswith("/api/movies"):
                    status_subs = ([{"code2": "el", "forced": False}] if greek_ready["on"]
                                   else [])
                    missing = [] if greek_ready["on"] else [{"code2": "el", "forced": False}]
                    return Resp(body={"data": [{
                        "radarrId": 31, "sceneName": "Inception.2010.2160p.BluRay.x265-GRP",
                        "path": "/movies/Inception.2010.2160p.BluRay.x265-GRP.mkv",
                        "subtitles": status_subs, "missing_subtitles": missing,
                        "audio_language": ["eng"],
                    }]})
                if url.endswith("/api/providers/movies"):
                    return Resp(body={"data": [
                        {"provider": "opensubtitles", "language": "el", "hearing_impaired": "False",
                         "forced": "True", "score": 99, "release_info": ["Inception.2010.2160p.BluRay.x265-GRP"],
                         "subtitle": "FORCED", "original_format": "False"},
                        {"provider": "subs4free", "language": "el", "hearing_impaired": "False",
                         "forced": "False", "score": 88, "release_info": ["Inception.2010.2160p.BluRay.x265-GRP"],
                         "subtitle": "FULL", "original_format": "False"},
                    ]})
                raise AssertionError(url)

            def fake_post(url, data=None, headers=None, timeout=None, **kw):
                posted.append(dict(data or {}))
                greek_ready["on"] = True
                return Resp(204, body=None, content=b"")

            def fake_req(self, method, url, params=None, **kw):
                if url.endswith("/movie"):
                    return Resp(body=[{"id": 31, "tmdbId": 27205, "title": "Inception"}])
                return Resp(body=[])

            now = 1_700_000_000
            with patch.object(app.requests, "get", fake_get), \
                 patch.object(app.requests, "post", fake_post), \
                 patch.object(requests.Session, "request", fake_req), \
                 patch.object(ready, "jellyfin_admin_profile", return_value=None):
                sy.run_ready_checks(now=now)
                row = ready.get_watch(sy.state, "movie", 27205, -1, -1)
                assert row and row["status"] == "searching" and row["attempts"] == 1, row
                assert row["matched_release"] == "Inception.2010.2160p.BluRay.x265-GRP", row
                assert posted and posted[0]["subtitle"] == "FULL" and posted[0]["forced"] == "False", posted
                sy.run_ready_checks(now=now + 30)
                row = ready.get_watch(sy.state, "movie", 27205, -1, -1)
                assert row["attempts"] == 1, row
                sy.run_ready_checks(now=now + 60)
                row = ready.get_watch(sy.state, "movie", 27205, -1, -1)
                assert row["status"] == "ready", row
                assert "Greek subtitles available" in (row["detail"] or ""), row
                ready_notes = [n for n in notes if n["event"] == "ready"]
                assert len(ready_notes) == 1, notes
                assert ready_notes[0]["dedupe"] == "ready:movie:27205:-1:-1"
                sy.run_ready_checks(now=now + 120)
                assert len([n for n in notes if n["event"] == "ready"]) == 1

            ready.enqueue(sy.state, "episode", 81189, season=1, episode=1,
                          title="Breaking Bad", year=2008, now=now)
            ep_row = ready.get_watch(sy.state, "episode", 81189, 1, 1)
            ready._mark_ready(sy, ep_row, "Greek subtitles available", now)
            ep_notes = [n for n in notes if n["event"] == "ready" and n["dedupe"] == "ready:episode:81189:1:1"]
            assert ep_notes, notes
            assert "Breaking Bad" in ep_notes[0]["title"] and "S01E01" in ep_notes[0]["title"], ep_notes[0]

            sy.state.set("ready_history_cursor_radarr", "5")
            sy.radarr.records = [{"id": 6, "eventType": "downloadFolderImported", "movieId": 99,
                                  "movie": {"title": "No Tmdb", "year": 2011}}]
            ready.enqueue_imports(sy, now=now)
            assert ready.get_watch(sy.state, "movie", 99, -1, -1) is None
            assert ready.get_watch(sy.state, "movie", 31, -1, -1) is None

            # dry_run must not download
            ready.enqueue(sy.state, "movie", 155, title="Dry", max_attempts=4, now=now)
            sy.settings.update({"dry_run": True})
            posted.clear()
            greek_ready["on"] = False
            with patch.object(app.requests, "get", fake_get), \
                 patch.object(app.requests, "post", fake_post), \
                 patch.object(requests.Session, "request", fake_req), \
                 patch.object(ready, "jellyfin_admin_profile", return_value=None):
                sy.run_ready_checks(now=now + 200)
            assert posted == []
            dry_row = ready.get_watch(sy.state, "movie", 155, -1, -1)
            assert dry_row["attempts"] == 0 and dry_row["status"] == "searching", dry_row

            notes.clear()
            ready.enqueue(sy.state, "movie", 603, title="Dry Ready", year=1999, now=now)
            dry_ready = ready.get_watch(sy.state, "movie", 603, -1, -1)
            ready._mark_ready(sy, dry_ready, "Greek subtitles available", now)
            dry_ready = ready.get_watch(sy.state, "movie", 603, -1, -1)
            assert dry_ready["status"] == "ready" and not dry_ready["ready_notified"], dry_ready
            assert any(n["event"] == "ready" and n["dedupe"] == "ready:movie:603:-1:-1" for n in notes), notes
            notes.clear()
            sy.settings.update({"dry_run": False})
            ready._mark_ready(sy, dry_ready, "Greek subtitles available", now + 1)
            dry_ready = ready.get_watch(sy.state, "movie", 603, -1, -1)
            assert dry_ready["ready_notified"], dry_ready
            assert any(n["event"] == "ready" and n["dedupe"] == "ready:movie:603:-1:-1" for n in notes), notes
            sy.settings.update({"dry_run": True})

            # bounded retries + backoff, then unavailable
            sy.settings.update({"dry_run": False, "subtitle_retry_max": 2})
            ready.enqueue(sy.state, "movie", 999, title="Nope", max_attempts=2, now=now)
            def empty_get(url, params=None, headers=None, timeout=None, **kw):
                if url.endswith("/api/movies"):
                    return Resp(body={"data": [{"radarrId": 31, "sceneName": "Nope.2020.1080p.WEB-DL-GRP",
                                                "subtitles": [], "missing_subtitles": [{"code2": "el"}]}]})
                if url.endswith("/api/providers/movies"):
                    return Resp(body={"data": [
                        {"provider": "opensubtitles", "language": "el", "forced": "True", "score": 99,
                         "release_info": ["Nope.2020.1080p.WEB-DL-GRP"], "subtitle": "F",
                         "hearing_impaired": "False", "original_format": "False"},
                    ]})
                raise AssertionError(url)
            def find_movie(self, tmdb, imdb=""):
                return {"id": 31, "tmdbId": tmdb, "title": "Nope"}
            with patch.object(app.requests, "get", empty_get), \
                 patch.object(app.requests, "post", fake_post), \
                 patch.object(requests.Session, "request", fake_req), \
                 patch.object(app.Arr, "find", find_movie), \
                 patch.object(ready, "jellyfin_admin_profile", return_value=None):
                sy.run_ready_checks(now=now + 300)
                miss = ready.get_watch(sy.state, "movie", 999, -1, -1)
                assert miss["attempts"] == 1 and miss["status"] == "searching", miss
                assert miss["next_retry_at"] == now + 300 + 900, miss
                sy.run_ready_checks(now=now + 300 + 10)
                miss = ready.get_watch(sy.state, "movie", 999, -1, -1)
                assert miss["attempts"] == 1, miss
                sy.run_ready_checks(now=now + 300 + 900)
                miss = ready.get_watch(sy.state, "movie", 999, -1, -1)
                assert miss["attempts"] == 2 and miss["status"] == "unavailable", miss
            assert posted == []
        finally:
            sy.state.db.close()

    OPEN_POLICY = {"IsDisabled": False, "EnableMediaPlayback": True, "EnableAllFolders": True,
                   "MaxParentalRating": None, "BlockedTags": [], "AllowedTags": [],
                   "BlockUnratedItems": [], "BlockedMediaFolders": []}
    users = {
        "tok-adm": {"Id": "user-adm", "ServerId": "srv-home", "Name": "Admin",
                    "Policy": {**OPEN_POLICY, "IsAdministrator": True}},
        "tok-kid": {"Id": "user-kid", "ServerId": "srv-home", "Name": "Kid",
                    "Policy": {**OPEN_POLICY, "MaxParentalRating": 7}},
    }
    movie = {"Id": "movie-none", "Name": "No Greek", "Type": "Movie", "ProviderIds": {"Tmdb": "42"},
             "MediaSources": [{"Id": "v1", "Container": "mkv",
                               "MediaStreams": [{"Type": "Video", "Height": 2160, "VideoRange": "HDR"},
                                                {"Type": "Audio", "DisplayTitle": "Dolby Atmos"},
                                                {"Type": "Subtitle", "Language": "eng"}]}]}

    class Jellyfin(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def _send(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            tok = (self.headers.get("X-Emby-Token") or "").strip()
            auth = self.headers.get("Authorization") or ""
            if not tok and 'Token="' in auth:
                tok = auth.split('Token="', 1)[1].split('"', 1)[0]
            if parsed.path.rstrip("/") == "/Users":
                if tok != "jf-secret-key-31":
                    return self._send(401, {"error": "bad"})
                return self._send(200, list(users.values()))
            user = users.get(tok) or (users["tok-adm"] if tok == "jf-secret-key-31" else None)
            if parsed.path.rstrip("/") == "/Users/Me":
                return self._send(200, user) if user else self._send(401, {"error": "bad"})
            if parsed.path.rstrip("/") != "/Items" or not user:
                return self._send(401 if not user else 404, {"error": "no"})
            qs = urllib.parse.parse_qs(parsed.query)
            ids = (qs.get("Ids") or [""])[0]
            if ids:
                hit = [movie] if movie["Id"] == ids else []
                return self._send(200, {"Items": hit, "TotalRecordCount": len(hit)})
            return self._send(200, {"Items": [movie], "TotalRecordCount": 1})

    jf = ThreadingHTTPServer(("127.0.0.1", 0), Jellyfin)
    threading.Thread(target=jf.serve_forever, daemon=True).start()
    prev_jf = os.environ.get("JELLYFIN_URL")
    os.environ["JELLYFIN_URL"] = f"http://127.0.0.1:{jf.server_port}"
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        pw = "ready-ui-secret"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(sy, pw))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_port}"
        basic = {"Authorization": "Basic " + b64.b64encode(("tv:" + pw).encode()).decode(),
                 "Content-Type": "application/json"}

        def call_ready(path, body=None, token=None):
            hdrs = dict(basic)
            if token:
                hdrs["X-Emby-Token"] = token
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                         data=data, headers=hdrs)
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                raw = e.read()
                try:
                    parsed = json.loads(raw or b"{}")
                except Exception:
                    parsed = {"error": raw.decode() if raw else ""}
                return e.code, parsed

        try:
            code, kid = call_ready("/api/tv/watchlist/subtitles/retry",
                                   {"kind": "movie", "tmdb": 42}, token="tok-kid")
            assert code == 403, (code, kid)
            code, listed = call_ready("/api/tv/watchlist/ready", token="tok-adm")
            assert code == 200 and listed["ok"] is True and listed["items"] == [], listed
            prev_bz_url, prev_bz_key = os.environ.get("BAZARR_URL"), os.environ.get("BAZARR_API_KEY")
            os.environ.pop("BAZARR_URL", None)
            os.environ.pop("BAZARR_API_KEY", None)
            try:
                code, missing_bz = call_ready("/api/tv/watchlist/subtitles/retry",
                                              {"kind": "movie", "tmdb": 42, "title": "No Greek"}, token="tok-adm")
                assert code == 409, (code, missing_bz)
                assert ready.get_watch(sy.state, "movie", 42, -1, -1) is None
            finally:
                if prev_bz_url is None:
                    os.environ.pop("BAZARR_URL", None)
                else:
                    os.environ["BAZARR_URL"] = prev_bz_url
                if prev_bz_key is None:
                    os.environ.pop("BAZARR_API_KEY", None)
                else:
                    os.environ["BAZARR_API_KEY"] = prev_bz_key
            code, bad_year = call_ready("/api/tv/watchlist/subtitles/retry",
                                        {"kind": "movie", "tmdb": 42, "year": True}, token="tok-adm")
            assert code == 400, (code, bad_year)
            code, bad_season = call_ready("/api/tv/watchlist/subtitles/retry",
                                          {"kind": "episode", "tvdb": 81189, "season": True, "episode": 1},
                                          token="tok-adm")
            assert code == 400, (code, bad_season)

            sy.settings.update({
                "bazarr_url": "http://localhost:6767", "bazarr_api_key": "bzkey",
                "radarr_url": "http://localhost:7878", "radarr_api_key": "rk",
                "dry_run": False, "jellyfin_api_key": "jf-secret-key-31",
            })
            posted = []
            def fake_get(url, params=None, headers=None, timeout=None, **kw):
                if "/api/movies" in url and "/providers/" not in url:
                    return Resp(body={"data": [{"radarrId": 7, "sceneName": "No.Greek.2020.2160p.WEB-DL-GRP",
                                                "subtitles": [], "missing_subtitles": [{"code2": "el"}]}]})
                if url.endswith("/api/providers/movies"):
                    return Resp(body={"data": [
                        {"provider": "subs4free", "language": "el", "forced": "False", "score": 90,
                         "release_info": ["No.Greek.2020.2160p.WEB-DL-GRP"], "subtitle": "FULL",
                         "hearing_impaired": "False", "original_format": "False"},
                    ]})
                raise AssertionError(url)
            def fake_post(url, data=None, headers=None, timeout=None, **kw):
                posted.append(dict(data or {}))
                return Resp(204, body=None, content=b"")
            def fake_req(self, method, url, params=None, **kw):
                if url.endswith("/movie"):
                    return Resp(body=[{"id": 7, "tmdbId": 42, "title": "No Greek"}])
                return Resp(body=[])
            with patch.object(app.requests, "get", fake_get), \
                 patch.object(app.requests, "post", fake_post), \
                 patch.object(requests.Session, "request", fake_req):
                code, retried = call_ready("/api/tv/watchlist/subtitles/retry",
                                           {"kind": "movie", "tmdb": 42, "title": "No Greek", "year": 2020},
                                           token="tok-adm")
            assert code == 200 and retried["ok"] is True, retried
            assert retried.get("downloaded") is True and posted and posted[0]["subtitle"] == "FULL", retried
            assert retried["watch"]["matched_release"] == "No.Greek.2020.2160p.WEB-DL-GRP", retried
            code, greek = call_ready("/api/tv/watchlist/subtitles?kind=movie&tmdb=42", token="tok-adm")
            assert code == 200 and greek.get("watch") and greek["watch"]["kind"] == "movie", greek
            code, listed = call_ready("/api/tv/watchlist/ready", token="tok-adm")
            assert code == 200 and any(x["ext_id"] == 42 for x in listed["items"]), listed

            # Jellyfin API key verification marks ready and notifies once.
            movie["MediaSources"][0]["MediaStreams"].append(
                {"Type": "Subtitle", "Language": "ell", "IsForced": False})
            notes = []
            orig_notify = sy.notify
            def capture(event, title, year=None, who="", detail="", poster="", dedupe=None):
                notes.append((event, title, detail, dedupe))
                return orig_notify(event, title, year=year, who=who, detail=detail, poster=poster, dedupe=dedupe)
            sy.notify = capture
            sy.settings.update({"ntfy_url": "https://ntfy.example/house", "notify_ready": True, "dry_run": True})
            with patch.object(app.requests, "get", fake_get), \
                 patch.object(requests.Session, "request", fake_req):
                ready.update_watch(sy.state, "movie", 42, -1, -1, status="searching", next_retry_at=0)
                sy.run_ready_checks(now=int(time.time()) + 5)
            row = ready.get_watch(sy.state, "movie", 42, -1, -1)
            assert row["status"] == "ready", row
            assert "2160p" in row["detail"] and "Dolby Atmos" in row["detail"], row
            assert any(n[0] == "ready" and n[3] == "ready:movie:42:-1:-1" for n in notes), notes
        finally:
            srv.shutdown()
            jf.shutdown()
            sy.state.db.close()
            if prev_jf is None:
                os.environ.pop("JELLYFIN_URL", None)
            else:
                os.environ["JELLYFIN_URL"] = prev_jf

    ui = ui_source()
    assert 'name="notify_ready"' in ui and 'name="subtitle_retries"' in ui
    assert 'name="subtitle_retry_max"' in ui and 'name="subtitle_min_score"' in ui
    assert 'name="jellyfin_api_key"' in ui
    assert "Retry Greek subtitles" in ui
    print("ready server tests OK")


ready_server_tests()

def _day(offset):
    """Calendar fixtures must stay ahead of today."""
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + offset * 86400))


def discovery_tests():
    import base64 as b64
    import logging
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from unittest.mock import patch

    OPEN_POLICY = {"IsDisabled": False, "EnableMediaPlayback": True, "EnableAllFolders": True, "MaxParentalRating": None,
                   "BlockedTags": [], "AllowedTags": [], "BlockUnratedItems": [], "BlockedMediaFolders": []}
    users = {
        "tok-ada": {"Id": "user-ada", "ServerId": "srv-home", "Name": "Ada", "Policy": dict(OPEN_POLICY)},
        "tok-kid": {"Id": "user-kid", "ServerId": "srv-home", "Name": "Kid",
                    "Policy": {**OPEN_POLICY, "MaxParentalRating": 7}},
    }

    class Jellyfin(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            tok = self.headers.get("X-Emby-Token") or ""
            user = users.get(tok)
            if self.path.startswith("/Users/Me") and user:
                raw = json.dumps(user).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

    jf = ThreadingHTTPServer(("127.0.0.1", 0), Jellyfin)
    threading.Thread(target=jf.serve_forever, daemon=True).start()
    prev_jf = os.environ.get("JELLYFIN_URL")
    os.environ["JELLYFIN_URL"] = f"http://127.0.0.1:{jf.server_port}"

    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        pw = "disc-ui-secret"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(sy, pw))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_port}"
        basic = {"Authorization": "Basic " + b64.b64encode(("tv:" + pw).encode()).decode(),
                 "Content-Type": "application/json"}

        def call(path, body=None, token=None):
            hdrs = dict(basic)
            if token:
                hdrs["X-Emby-Token"] = token
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                         data=data, headers=hdrs)
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                raw = e.read()
                try:
                    parsed = json.loads(raw or b"{}")
                except Exception:
                    parsed = {"error": raw.decode() if raw else ""}
                return e.code, parsed

        tmdb_hits = []
        arr_writes = []
        ext_hits = []

        def many_credits(prefix):
            cast = []
            for i in range(42):
                cast.append({
                    "id": prefix * 1000 + i, "media_type": "movie",
                    "title": f"Solo {prefix}-{i}", "release_date": f"2026-{(i % 12) + 1:02d}-15",
                    "popularity": 90 - i, "adult": False,
                })
            cast.append({
                "id": 4242, "media_type": "movie", "title": "Old Shared Film",
                "release_date": "1988-01-01", "popularity": 1, "adult": False,
            })
            cast.append({
                "id": 1396, "media_type": "tv", "name": "Old Shared Show",
                "first_air_date": "1989-01-01", "popularity": 1, "adult": False,
            })
            return cast

        def tmdb_get(url, params=None, headers=None, timeout=None):
            tmdb_hits.append((url, dict(params or {})))
            if url.endswith("/search/person"):
                q = (params or {}).get("query")
                if q == "Tom Hanks":
                    return Resp(body={"results": [{"id": 31, "name": "Tom Hanks"}]})
                if q == "Meg Ryan":
                    return Resp(body={"results": [{"id": 5344, "name": "Meg Ryan"}]})
                if q == "Nobody Real":
                    return Resp(body={"results": []})
                return Resp(body={"results": []})
            if "/person/31" in url:
                return Resp(body={
                    "id": 31, "name": "Tom Hanks", "biography": "An actor.",
                    "birthday": "1956-07-09", "place_of_birth": "Concord, California, USA",
                    "combined_credits": {
                        "cast": [
                            {"id": 13, "media_type": "movie", "title": "Forrest Gump", "release_date": "1994-07-06",
                             "poster_path": "/fg.jpg", "popularity": 50, "adult": False},
                            {"id": 9001, "media_type": "movie", "title": "Shared Hit", "release_date": "2026-06-01",
                             "poster_path": "/sh.jpg", "popularity": 80, "adult": False},
                            {"id": 9002, "media_type": "movie", "title": "Upcoming Hanks", "release_date": _day(1),
                             "poster_path": "/uh.jpg", "popularity": 20, "adult": False},
                            {"id": 9003, "media_type": "movie", "title": "Far Future Hanks", "release_date": _day(400),
                             "poster_path": "/ff.jpg", "popularity": 10, "adult": False},
                        ],
                        "crew": [],
                    },
                })
            if "/person/5344" in url:
                return Resp(body={
                    "id": 5344, "name": "Meg Ryan", "biography": "An actor.",
                    "birthday": "1961-11-19", "place_of_birth": "Fairfield, Connecticut, USA",
                    "combined_credits": {
                        "cast": [
                            {"id": 9001, "media_type": "movie", "title": "Shared Hit", "release_date": "2026-06-01",
                             "poster_path": "/sh.jpg", "popularity": 80, "adult": False},
                            {"id": 858, "media_type": "movie", "title": "Sleepless in Seattle", "release_date": "1993-06-25",
                             "poster_path": "/ss.jpg", "popularity": 30, "adult": False},
                        ],
                        "crew": [],
                    },
                })
            if "/person/7001" in url:
                return Resp(body={
                    "id": 7001, "name": "Deep Cast A", "biography": "", "birthday": "",
                    "place_of_birth": "", "combined_credits": {"cast": many_credits(7), "crew": []},
                })
            if "/person/7002" in url:
                return Resp(body={
                    "id": 7002, "name": "Deep Cast B", "biography": "", "birthday": "",
                    "place_of_birth": "", "combined_credits": {"cast": many_credits(8), "crew": []},
                })
            if "/external_ids" in url:
                ext_hits.append(url)
                if url.endswith("/tv/1396/external_ids"):
                    return Resp(body={"tvdb_id": 81189})
                return Resp(body={"tvdb_id": 1})
            raise AssertionError("unexpected TMDB " + url)

        def arr_req(self, method, url, params=None, json=None, headers=None, timeout=None, data=None, **kw):
            if method in ("POST", "PUT", "DELETE"):
                arr_writes.append((method, url, json))
            if url.endswith("/calendar") and ":8989" in url:
                return Resp(body=[
                    {"seasonNumber": 1, "episodeNumber": 1, "title": "Sooner", "airDateUtc": "2026-12-26T01:00:00Z",
                     "hasFile": False, "series": {"title": "New Show", "year": 2026, "tvdbId": 1}},
                ])
            if url.endswith("/calendar") and ":7878" in url:
                return Resp(body=[
                    {"title": "Cinema Night", "year": 2026, "tmdbId": 555, "imdbId": "tt555",
                     "overview": "Soon", "inCinemas": _day(2) + "T00:00:00Z",
                     "digitalRelease": _day(60) + "T00:00:00Z", "hasFile": False, "monitored": True,
                     "images": [{"coverType": "poster", "remoteUrl": "https://img/cn.jpg"}]},
                ])
            if "/movie" in url and "tmdbId" in (params or {}):
                want = int(params["tmdbId"])
                if want in (10, 11):
                    return Resp(body=[{"tmdbId": want, "collection": {"tmdbId": 77, "title": "Saga"},
                                       "hasFile": want == 10}])
                return Resp(body=[])
            if url.endswith("/collection"):
                return Resp(body=[{"title": "Saga", "tmdbId": 77, "movies": [
                    {"tmdbId": 10, "title": "One", "year": 2001, "releaseDate": "2001-12-19", "isExisting": True},
                    {"tmdbId": 11, "title": "Two", "year": 2003, "releaseDate": "2003-05-15", "isExisting": False},
                ]}])
            if url.endswith("/movie") and params and "tmdbId" in params:
                return Resp(body=[])
            return Resp(body=[])

        prev_get = requests.get
        prev_req = requests.Session.request
        requests.get = tmdb_get
        app.requests.get = tmdb_get
        requests.Session.request = arr_req
        try:
            # Restricted profiles cannot follow.
            code, body = call("/api/tv/watchlist/follows", token="tok-kid")
            assert code == 403, (code, body)
            code, body = call("/api/tv/watchlist/follows", {"name": "Tom Hanks"}, token="tok-kid")
            assert code == 403, (code, body)

            # TMDB missing and no person_id -> 409. Invalid id -> 400.
            sy.settings.update({"tmdb_api_key": ""})
            code, body = call("/api/tv/watchlist/follows", {"name": "Tom Hanks"}, token="tok-ada")
            assert code == 409, (code, body)
            code, body = call("/api/tv/watchlist/follows", {"person_id": -3, "name": "X"}, token="tok-ada")
            assert code == 400, (code, body)

            # Follow by explicit id without TMDB, then list and unfollow by name.
            code, body = call("/api/tv/watchlist/follows",
                              {"person_id": 99, "name": "Local Star", "thumb": "https://img/star.jpg"},
                              token="tok-ada")
            assert code == 200 and body["ok"] and body["item"]["person_id"] == 99, body
            code, listed = call("/api/tv/watchlist/follows", token="tok-ada")
            assert code == 200 and listed["items"][0]["name"] == "Local Star", listed
            code, gone = call("/api/tv/watchlist/follows/remove", {"name": "Local Star"}, token="tok-ada")
            assert code == 200 and gone["removed"] is True, gone

            sy.settings.update({
                "tmdb_api_key": "v3key",
                "sonarr_url": "http://localhost:8989", "sonarr_api_key": "k",
                "radarr_url": "http://localhost:7878", "radarr_api_key": "k",
                "ntfy_url": "https://ntfy.example/house",
                "notify_discovery": True, "dry_run": True,
            })
            sy.__dict__.pop("_person_cache", None)
            sy.__dict__.pop("_collection_cache", None)
            sy.__dict__.pop("_upcoming_cache", None)
            sy.__dict__.pop("_discovery_person_cache", None)

            code, body = call("/api/tv/watchlist/follows", {"person_id": False, "name": "X"}, token="tok-ada")
            assert code == 400, (code, body)
            code, body = call("/api/tv/watchlist/follows", {"person_id": True, "name": "X"}, token="tok-ada")
            assert code == 400, (code, body)
            code, body = call("/api/tv/watchlist/follows",
                              {"person_id": 31, "name": "Tom Hanks", "year": False}, token="tok-ada")
            assert code == 400, (code, body)
            code, body = call("/api/tv/watchlist/follows",
                              {"person_id": 31, "name": "Tom Hanks", "thumb": "javascript:alert(1)"},
                              token="tok-ada")
            assert code == 400, (code, body)
            code, body = call("/api/tv/watchlist/follows",
                              {"person_id": 31, "name": "Tom Hanks", "thumb": "ftp://img/hanks.jpg"},
                              token="tok-ada")
            assert code == 400, (code, body)

            code, followed = call("/api/tv/watchlist/follows",
                                  {"name": "Tom Hanks", "thumb": "https://img/hanks.jpg"}, token="tok-ada")
            assert code == 200 and followed["item"]["person_id"] == 31, followed
            assert followed["item"]["thumb"] == "https://img/hanks.jpg", followed
            known_row = sy.state.db.execute(
                "SELECT known_credits FROM followed_people WHERE person_id=31").fetchone()
            known_keys = json.loads(known_row[0] or "[]")
            assert "movie:13" in known_keys and "movie:9003" not in known_keys, known_keys
            code, again = call("/api/tv/watchlist/follows",
                               {"person_id": 31, "name": "Thomas Hanks"}, token="tok-ada")
            assert code == 200 and again["item"]["name"] == "Thomas Hanks", again
            assert again["item"]["thumb"] == "https://img/hanks.jpg", again
            kept = json.loads(sy.state.db.execute(
                "SELECT known_credits FROM followed_people WHERE person_id=31").fetchone()[0] or "[]")
            assert kept == known_keys, (kept, known_keys)
            sy.state.db.execute("UPDATE followed_people SET known_credits=? WHERE person_id=31", ("",))
            sy.state.db.commit()
            code, filled = call("/api/tv/watchlist/follows",
                                {"person_id": 31, "name": "Tom Hanks"}, token="tok-ada")
            assert code == 200, filled
            refilled = json.loads(sy.state.db.execute(
                "SELECT known_credits FROM followed_people WHERE person_id=31").fetchone()[0] or "[]")
            assert "movie:13" in refilled and "movie:9003" not in refilled, refilled
            code, listed = call("/api/tv/watchlist/follows", token="tok-ada")
            assert any(x["person_id"] == 31 for x in listed["items"]), listed
            assert any(x["thumb"] == "https://img/hanks.jpg" for x in listed["items"]), listed

            # Shared filmography intersection and validation.
            code, shared = call("/api/tv/person/shared?q_a=Tom%20Hanks&q_b=Meg%20Ryan")
            assert code == 200 and shared["ok"], shared
            assert [p["name"] for p in shared["people"]] == ["Tom Hanks", "Meg Ryan"], shared
            assert [x["title"] for x in shared["shared"]] == ["Shared Hit"], shared
            code, missing = call("/api/tv/person/shared?q_a=Tom%20Hanks")
            assert code == 400, (code, missing)
            code, same = call("/api/tv/person/shared?tmdb_a=31&tmdb_b=31")
            assert code == 400, (code, same)
            code, nobody = call("/api/tv/person/shared?q_a=Nobody%20Real&q_b=Meg%20Ryan")
            assert code == 400, (code, nobody)
            sy.__dict__.pop("_discovery_person_cache", None)
            ext_hits.clear()
            tmdb_hits.clear()
            code, deep = call("/api/tv/person/shared?tmdb_a=7001&tmdb_b=7002")
            assert code == 200 and deep["ok"], deep
            deep_titles = [x["title"] for x in deep["shared"]]
            assert "Old Shared Film" in deep_titles and "Old Shared Show" in deep_titles, deep_titles
            assert not ext_hits, ext_hits
            assert not any("/external_ids" in url for url, _ in tmdb_hits), tmdb_hits
            saved = sy.settings._saved()
            saved["tmdb_api_key"] = ""
            sy.state.set("settings", json.dumps(saved))
            sy.__dict__.pop("_person_cache", None)
            code, no_tmdb = call("/api/tv/person/shared?tmdb_a=31&tmdb_b=5344")
            assert code == 409, (code, no_tmdb)
            sy.settings.update({"tmdb_api_key": "v3key"})
            sy.__dict__.pop("_person_cache", None)

            # Franchise completion counts from a saved watchlist movie.
            watchlist.save_item(sy.state, "srv-home:user-ada",
                                {"kind": "movie", "ext_id": 10, "title": "One", "year": 2001})
            code, coll = call("/api/tv/collection?tmdb=10")
            assert code == 200 and coll["owned_count"] == 1 and coll["total_count"] == 2, coll
            assert coll["missing_count"] == 1 and coll["complete"] is False, coll
            assert [m["title"] for m in coll["collection"]["movies"]] == ["One", "Two"], coll
            code, fr = call("/api/tv/watchlist/franchises", token="tok-ada")
            assert code == 200 and fr["items"] and fr["items"][0]["tmdb"] == 77, fr
            assert fr["items"][0]["owned_count"] == 1 and fr["items"][0]["missing_count"] == 1, fr
            code, kid_fr = call("/api/tv/watchlist/franchises", token="tok-kid")
            assert code == 403, (code, kid_fr)

            # Default upcoming stays Sonarr-only and backward compatible.
            code, up = call("/api/tv/upcoming?days=7")
            assert code == 200 and up["items"] and "show" in up["items"][0] and "kind" not in up["items"][0], up
            code, cal = call("/api/tv/upcoming?days=30&include=all", token="tok-ada")
            assert code == 200 and cal.get("ok") is True, cal
            kinds = {(x.get("kind"), x.get("release_type")) for x in cal["items"]}
            assert ("episode", "air") in kinds, cal
            assert ("movie", "cinemas") in kinds, cal
            assert any(x.get("release_type") == "followed" and x.get("title") == "Upcoming Hanks" for x in cal["items"]), cal
            code, alias = call("/api/tv/calendar?days=30")
            assert code == 200 and alias.get("ok") is True, alias
            airs = [x.get("air") or "" for x in cal["items"]]
            assert airs == sorted(airs), airs
            sy.__dict__.pop("_discovery_person_cache", None)
            tmdb_hits.clear()
            first_cal = discovery.calendar(sy, 30, "srv-home:user-ada")
            person_hits = [url for url, _ in tmdb_hits if "/person/31" in url]
            assert person_hits, tmdb_hits
            tmdb_hits.clear()
            second_cal = discovery.calendar(sy, 30, "srv-home:user-ada")
            assert second_cal["items"] == first_cal["items"], (second_cal, first_cal)
            assert not [url for url, _ in tmdb_hits if "/person/31" in url], tmdb_hits

            # New followed credits notify once, never write to Arr.
            notes = []
            orig_notify = sy.notify
            def capture(event, title, year=None, who="", detail="", poster="", dedupe=None):
                notes.append((event, title, who, dedupe))
                return orig_notify(event, title, year=year, who=who, detail=detail, poster=poster, dedupe=dedupe)
            sy.notify = capture
            sy.state.db.execute("UPDATE followed_people SET known_credits=?, last_checked_at=0 WHERE person_id=31",
                                (json.dumps(["movie:13", "movie:9001"]),))
            sy.state.db.commit()
            first = discovery.check_followed_releases(sy, now=int(time.time()))
            assert first["notified"] >= 1, first
            assert any(n[0] == "discovery" and n[3] == "person:31:movie:9002" for n in notes), notes
            notes.clear()
            second = discovery.check_followed_releases(sy, now=int(time.time()) + 60)
            assert second["checked"] == 0, second
            later = discovery.check_followed_releases(sy, now=int(time.time()) + 13 * 3600)
            assert later["notified"] == 0, later
            assert not arr_writes, arr_writes
            sy.settings.update({"notify_discovery": False})
            sy.state.db.execute("UPDATE followed_people SET known_credits=?, last_checked_at=0 WHERE person_id=31",
                                (json.dumps(["movie:13"]),))
            sy.state.db.commit()
            muted = discovery.check_followed_releases(sy, now=int(time.time()) + 20 * 3600)
            assert muted["notified"] == 0, muted

            sy.settings.update({"notify_discovery": True})
            sy.__dict__.pop("_discovery_person_cache", None)
            sy.state.db.execute(
                "UPDATE followed_people SET known_credits=?, last_checked_at=0 WHERE person_id=31",
                (json.dumps(["movie:13", "movie:9001", "movie:9002"]),))
            sy.state.db.commit()
            notes.clear()
            future_now = int(time.time())
            held = discovery.check_followed_releases(sy, now=future_now)
            held_known = json.loads(sy.state.db.execute(
                "SELECT known_credits FROM followed_people WHERE person_id=31").fetchone()[0] or "[]")
            assert "movie:9003" not in held_known, held_known
            assert not any(n[3] == "person:31:movie:9003" for n in notes), notes
            enter = int(time.time() + 50 * 86400)
            notes.clear()
            entered = discovery.check_followed_releases(sy, now=enter)
            assert entered["notified"] >= 1, entered
            assert any(n[0] == "discovery" and n[3] == "person:31:movie:9003" for n in notes), notes

            secret = "v3key"
            logged = []
            orig_debug = discovery.log.debug

            def capture(msg, *args):
                logged.append(msg % args if args else str(msg))

            discovery.log.debug = capture
            orig_collection = sy.tv_collection
            orig_tmdb = sy._tmdb

            def boom_collection(tmdb):
                raise RuntimeError("franchise failed api_key=" + secret)

            def boom_tmdb(key, path, **params):
                raise RuntimeError("https://api.themoviedb.org/3" + path + "?api_key=" + secret)

            try:
                sy.tv_collection = boom_collection
                discovery.list_franchises(sy, "srv-home:user-ada")
                sy._tmdb = boom_tmdb
                sy.__dict__.pop("_discovery_person_cache", None)
                discovery.calendar(sy, 30, "srv-home:user-ada")
                discovery._seed_credits(sy, 31, "Tom Hanks")
            finally:
                discovery.log.debug = orig_debug
                sy.tv_collection = orig_collection
                sy._tmdb = orig_tmdb
            blob = "\n".join(logged)
            assert logged, "expected discovery debug logs"
            assert secret not in blob, blob

            ui = ui_source()
            assert 'id="page-discovery"' in ui and 'name="notify_discovery"' in ui
            assert "Followed people" in ui and "Shared filmography" in ui
            assert "Franchise completion" in ui and "Release calendar" in ui
            print("discovery tests OK")
        finally:
            requests.get = prev_get
            app.requests.get = prev_get
            requests.Session.request = prev_req
            srv.shutdown()
            jf.shutdown()
            sy.state.db.close()
            if prev_jf is None:
                os.environ.pop("JELLYFIN_URL", None)
            else:
                os.environ["JELLYFIN_URL"] = prev_jf


discovery_tests()


def household_tests():
    import base64 as b64
    import threading
    import urllib.error
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from unittest.mock import patch

    OPEN_POLICY = {"IsDisabled": False, "EnableMediaPlayback": True, "EnableAllFolders": True, "MaxParentalRating": None,
                   "BlockedTags": [], "AllowedTags": [], "BlockUnratedItems": [], "BlockedMediaFolders": []}
    users = {
        "tok-ada": {"Id": "user-ada", "ServerId": "srv-home", "Name": "Ada", "Policy": dict(OPEN_POLICY)},
        "tok-bea": {"Id": "user-bea", "ServerId": "srv-home", "Name": "Bea", "Policy": dict(OPEN_POLICY)},
        "tok-cal": {"Id": "user-cal", "ServerId": "srv-home", "Name": "Cal", "Policy": dict(OPEN_POLICY)},
        "tok-kid": {"Id": "user-kid", "ServerId": "srv-home", "Name": "Kid",
                    "Policy": {**OPEN_POLICY, "MaxParentalRating": 7}},
        "tok-nopol": {"Id": "user-nopol", "ServerId": "srv-home", "Name": "NoPolicy"},
        "tok-dis": {"Id": "user-dis", "ServerId": "srv-home", "Name": "Disabled",
                    "Policy": {**OPEN_POLICY, "IsDisabled": True}},
        "tok-zoe": {"Id": "user-zoe", "ServerId": "srv-other", "Name": "Zoe", "Policy": dict(OPEN_POLICY)},
    }
    jf_movies = [
        {"Id": "movie-inc", "Name": "Inception", "Type": "Movie", "ProviderIds": {"Tmdb": "27205"},
         "MediaSources": [{"Id": "v1", "Container": "mkv",
                           "MediaStreams": [{"Type": "Video"}, {"Type": "Subtitle", "Language": "ell"}]}]},
    ]
    jf_series = [
        {"Id": "series-bb", "Name": "Breaking Bad", "Type": "Series", "ProviderIds": {"Tvdb": "81189"}},
    ]
    arr_writes = []

    class Jellyfin(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj=None):
            raw = json.dumps(obj or {}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            tok = (self.headers.get("X-Emby-Token") or "").strip()
            user = users.get(tok)
            if parsed.path.rstrip("/") == "/Users/Me":
                if not user:
                    return self._send(401, {"error": "bad token"})
                return self._send(200, user)
            if parsed.path.rstrip("/") != "/Items":
                return self._send(404, {"error": "no"})
            if not user:
                return self._send(401, {"error": "bad token"})
            qs = urllib.parse.parse_qs(parsed.query)
            ids = (qs.get("Ids") or [""])[0]
            include = (qs.get("IncludeItemTypes") or [""])[0]
            if ids:
                pool = jf_movies + jf_series
                hit = [row for row in pool if row["Id"] == ids]
                return self._send(200, {"Items": hit, "TotalRecordCount": len(hit)})
            pool = jf_series if include == "Series" else jf_movies
            return self._send(200, {"Items": pool, "TotalRecordCount": len(pool)})

    jf = ThreadingHTTPServer(("127.0.0.1", 0), Jellyfin)
    threading.Thread(target=jf.serve_forever, daemon=True).start()
    prev_jf = os.environ.get("JELLYFIN_URL")
    os.environ["JELLYFIN_URL"] = f"http://127.0.0.1:{jf.server_port}"

    def arr_req(self, method, url, params=None, json=None, headers=None, timeout=None, data=None, **kw):
        if method in ("POST", "PUT", "DELETE"):
            arr_writes.append((method, url, json))
        return Resp(body=[])

    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        pw = "hh-ui-secret"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(sy, pw))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_port}"
        basic = {"Authorization": "Basic " + b64.b64encode(("tv:" + pw).encode()).decode(),
                 "Content-Type": "application/json"}

        def call(path, body=None, token=None, password=True):
            hdrs = dict(basic) if password else {"Content-Type": "application/json"}
            if token:
                hdrs["X-Emby-Token"] = token
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                         data=data, headers=hdrs)
            try:
                with urllib.request.urlopen(req) as r:
                    raw = r.read()
                    return r.status, json.loads(raw or b"{}")
            except urllib.error.HTTPError as e:
                raw = e.read()
                try:
                    parsed = json.loads(raw or b"{}")
                except Exception:
                    parsed = {"error": raw.decode() if raw else ""}
                return e.code, parsed

        prev_req = requests.Session.request
        requests.Session.request = arr_req
        try:
            assert app.VERSION == "3.10.1"
            household.ensure_table(sy.state.db)
            sy.state.db.execute("SELECT profile FROM household_profiles")

            # Direct helper: touch must not overwrite an existing shared bit.
            ada_profile = {"id": "srv-home:user-ada", "server_id": "srv-home", "user_id": "user-ada", "name": "Ada"}
            household.touch_profile(sy.state, ada_profile)
            household.set_sharing(sy.state, ada_profile, {"shared": True})
            household.touch_profile(sy.state, {**ada_profile, "name": "Ada Lovelace"})
            row = sy.state.db.execute(
                "SELECT name, shared FROM household_profiles WHERE profile=?",
                (ada_profile["id"],),
            ).fetchone()
            assert row[0] == "Ada Lovelace" and row[1] == 1, row
            household.set_sharing(sy.state, ada_profile, {"shared": False})

            try:
                household.set_sharing(sy.state, ada_profile, {"shared": "true"})
                raise AssertionError("string shared must fail")
            except household.HouseholdError as e:
                assert e.status == 400
            try:
                household.set_sharing(sy.state, ada_profile, {"shared": 1})
                raise AssertionError("int shared must fail")
            except household.HouseholdError as e:
                assert e.status == 400

            # Fail closed without a token, for restricted/Kids, missing policy, and disabled users.
            code, body = call("/api/tv/household/profiles")
            assert code == 401, (code, body)
            code, body = call("/api/tv/household/list?kind=all")
            assert code == 401, (code, body)
            code, body = call("/api/tv/household/movie-night")
            assert code == 401, (code, body)
            code, body = call("/api/tv/household/sharing", {"shared": True})
            assert code == 401, (code, body)
            for tok in ("tok-kid", "tok-nopol", "tok-dis"):
                for path, payload in (("/api/tv/household/profiles", None),
                                      ("/api/tv/household/list?kind=all", None),
                                      ("/api/tv/household/movie-night", None),
                                      ("/api/tv/household/sharing", {"shared": True})):
                    code, body = call(path, payload, token=tok)
                    assert code == 403, (tok, path, code, body)

            # Watchlist use records the profile. Unshared peers stay hidden.
            code, saved = call("/api/tv/watchlist", {"kind": "movie", "tmdb": 27205, "title": "Inception", "year": 2010},
                               token="tok-ada")
            assert code == 200, saved
            code, saved = call("/api/tv/watchlist", {"kind": "show", "tvdb": 81189, "title": "Breaking Bad", "year": 2008},
                               token="tok-ada")
            assert code == 200, saved
            code, saved = call("/api/tv/watchlist", {"kind": "movie", "tmdb": 27205, "title": "Inception", "year": 2010},
                               token="tok-bea")
            assert code == 200, saved
            code, saved = call("/api/tv/watchlist", {"kind": "movie", "tmdb": 155, "title": "The Dark Knight", "year": 2008},
                               token="tok-cal")
            assert code == 200, saved
            code, saved = call("/api/tv/watchlist", {"kind": "movie", "tmdb": 11, "title": "Star Wars", "year": 1977},
                               token="tok-zoe")
            assert code == 200, saved

            code, listed = call("/api/tv/household/profiles", token="tok-ada")
            assert code == 200 and listed["ok"] is True, listed
            assert listed["me"]["profile"] == "srv-home:user-ada" and listed["me"]["shared"] is False, listed
            assert listed["me"]["saved_count"] == 2, listed
            names = [p["name"] for p in listed["profiles"]]
            assert names[0] == "Ada" and listed["profiles"][0]["is_me"] is True, listed
            assert "Bea" not in names and "Cal" not in names and "Zoe" not in names, listed
            assert listed["shared_count"] == 0, listed

            code, bad = call("/api/tv/household/sharing", {"shared": "true"}, token="tok-ada")
            assert code == 400, (code, bad)
            code, bad = call("/api/tv/household/sharing", {"shared": 1}, token="tok-ada")
            assert code == 400, (code, bad)
            code, shared = call("/api/tv/household/sharing", {"shared": True}, token="tok-ada")
            assert code == 200 and shared == {"ok": True, "shared": True, "profile": "srv-home:user-ada", "name": "Ada"}, shared
            code, shared_b = call("/api/tv/household/sharing", {"shared": True}, token="tok-bea")
            assert code == 200 and shared_b["shared"] is True, shared_b
            code, shared_z = call("/api/tv/household/sharing", {"shared": True}, token="tok-zoe")
            assert code == 200 and shared_z["shared"] is True, shared_z

            code, listed = call("/api/tv/household/profiles", token="tok-ada")
            names = [p["name"] for p in listed["profiles"]]
            assert names[0] == "Ada" and "Bea" in names, listed
            assert "Cal" not in names and "Zoe" not in names, listed
            assert listed["shared_count"] == 2, listed  # Inception + Breaking Bad
            bea = next(p for p in listed["profiles"] if p["name"] == "Bea")
            assert bea["shared"] is True and bea["is_me"] is False and bea["saved_count"] == 1, bea

            code, bad_kind = call("/api/tv/household/list?kind=episode", token="tok-ada")
            assert code == 400, (code, bad_kind)
            code, shared_list = call("/api/tv/household/list?kind=all", token="tok-ada")
            assert code == 200 and shared_list["ok"] is True, shared_list
            titles = [item["title"] for item in shared_list["items"]]
            assert titles[0] == "Inception", shared_list
            inception = shared_list["items"][0]
            assert inception["saved_count"] == 2 and inception["in_my_list"] is True, inception
            assert set(inception["saved_by"]) == {"Ada", "Bea"}, inception
            assert inception["tmdb"] == 27205 and inception["tvdb"] is None, inception
            assert "The Dark Knight" not in titles and "Star Wars" not in titles, shared_list
            code, movies = call("/api/tv/household/list?kind=movie", token="tok-ada")
            assert all(item["kind"] == "movie" for item in movies["items"]), movies
            code, shows = call("/api/tv/household/list?kind=show", token="tok-ada")
            assert [item["title"] for item in shows["items"]] == ["Breaking Bad"], shows

            # Cross-server isolation: Zoe sees only her own server.
            code, zoe_list = call("/api/tv/household/profiles", token="tok-zoe")
            zoe_names = [p["name"] for p in zoe_list["profiles"]]
            assert zoe_names == ["Zoe"], zoe_list
            code, zoe_shared = call("/api/tv/household/list?kind=all", token="tok-zoe")
            assert [item["title"] for item in zoe_shared["items"]] == ["Star Wars"], zoe_shared

            ready.enqueue(sy.state, "movie", 27205, title="Inception", year=2010)
            ready.update_watch(sy.state, "movie", 27205, -1, -1, status="ready", detail="Greek subtitles ready")
            sy.settings.update({
                "sonarr_url": "http://localhost:8989", "sonarr_api_key": "k",
                "radarr_url": "http://localhost:7878", "radarr_api_key": "k",
            })
            arr_writes.clear()
            with patch.object(requests.Session, "request", arr_req):
                code, night = call("/api/tv/household/movie-night?kind=all&playable=0", token="tok-ada")
            assert code == 200 and night["ok"] is True, night
            selected = [p["name"] for p in night["selected_profiles"]]
            assert selected[0] == "Ada" and "Bea" in selected and "Cal" not in selected, night
            match_titles = [item["title"] for item in night["matches"]]
            assert match_titles == ["Inception"], night
            inception_n = night["matches"][0]
            assert inception_n["match_count"] == 2 and inception_n["playable"] is True, inception_n
            assert inception_n["jellyfin_id"] == "movie-inc", inception_n
            assert inception_n["ready_status"] == "ready" and "Greek" in inception_n["ready_detail"], inception_n
            assert inception_n["matched_profiles"] == inception_n["saved_by"], inception_n
            assert set(inception_n["matched_profiles"]) == {"Ada", "Bea"}, inception_n
            item_titles = [item["title"] for item in night["items"]]
            assert "Breaking Bad" in item_titles and "The Dark Knight" not in item_titles, night
            bb = next(item for item in night["items"] if item["title"] == "Breaking Bad")
            assert bb["playable"] is True and bb["jellyfin_id"] == "series-bb", bb
            assert bb["matched_profiles"] == bb["saved_by"] == ["Ada"], bb
            for row in night["items"] + night["matches"]:
                assert row["matched_profiles"] == list(row["saved_by"]), row

            code, only_ada = call("/api/tv/household/movie-night?profiles=srv-home:user-ada&kind=all", token="tok-ada")
            assert code == 200 and only_ada["matches"] == [], only_ada
            assert {item["title"] for item in only_ada["items"]} == {"Inception", "Breaking Bad"}, only_ada

            code, denied = call("/api/tv/household/movie-night?profiles=srv-home:user-cal", token="tok-ada")
            assert code == 403, (code, denied)
            code, denied = call("/api/tv/household/movie-night?profiles=srv-other:user-zoe", token="tok-ada")
            assert code == 403, (code, denied)
            code, denied = call("/api/tv/household/movie-night?profiles=" + ",".join(["srv-home:user-ada"] * 13),
                                token="tok-ada")
            # duplicates collapse, so this is still one profile
            assert code == 200, (code, denied)
            too_many = ",".join(f"srv-home:user-{i}" for i in range(13))
            code, denied = call("/api/tv/household/movie-night?profiles=" + too_many, token="tok-ada")
            assert code == 400, (code, denied)
            code, bad_play = call("/api/tv/household/movie-night?playable=2", token="tok-ada")
            assert code == 400, (code, bad_play)

            # Save a title that is not in the fake library, share Cal, then filter playable.
            code, saved = call("/api/tv/watchlist", {"kind": "movie", "tmdb": 999001, "title": "Missing Film"},
                               token="tok-ada")
            assert code == 200, saved
            code, playable = call("/api/tv/household/movie-night?kind=movie&playable=1", token="tok-ada")
            assert code == 200, playable
            play_titles = [item["title"] for item in playable["items"]]
            assert "Inception" in play_titles and "Missing Film" not in play_titles, playable
            assert all(item["playable"] is True for item in playable["items"] + playable["matches"]), playable
            assert arr_writes == [], arr_writes

            scans = []
            orig_scan = watchlist._scan_library

            def counting_scan(token, user_id, include, version, parent=None):
                scans.append(include)
                yield from orig_scan(token, user_id, include, version, parent)

            with patch.object(watchlist, "_scan_library", counting_scan):
                code, scanned = call("/api/tv/household/movie-night?kind=all&playable=0", token="tok-ada")
            assert code == 200, scanned
            assert scans.count("Movie") == 1 and scans.count("Series") == 1, scans
            assert scans.count("Movie") + scans.count("Series") == len(scans), scans
            scanned_inc = next(item for item in scanned["items"] if item["title"] == "Inception")
            assert scanned_inc["playable"] is True and scanned_inc["matched_profiles"] == scanned_inc["saved_by"], scanned_inc

            night_items = [
                {"kind": "movie", "tmdb": 27205, "tvdb": None, "title": "Inception",
                 "saved_by": ["Ada", "Bea"], "matched_profiles": ["Ada", "Bea"]},
                {"kind": "show", "tmdb": None, "tvdb": 81189, "title": "Breaking Bad",
                 "saved_by": ["Ada"], "matched_profiles": ["Ada"]},
            ]
            orig_budget = household.NIGHT_LOOKUP_BUDGET_S
            release_series = threading.Event()

            def slow_series_scan(token, user_id, include, version, parent=None):
                if include == "Series":
                    release_series.wait(5)
                yield from orig_scan(token, user_id, include, version, parent)

            household.NIGHT_LOOKUP_BUDGET_S = 0.35
            try:
                with patch.object(watchlist, "_scan_library", slow_series_scan):
                    t0 = time.time()
                    timed = household._enrich_items(sy.state, "tok-ada", ada_profile, night_items, app.VERSION)
                    elapsed = time.time() - t0
            finally:
                release_series.set()
                household.NIGHT_LOOKUP_BUDGET_S = orig_budget
            assert elapsed < 1.5, elapsed
            timed_inc = next(item for item in timed if item["title"] == "Inception")
            timed_bb = next(item for item in timed if item["title"] == "Breaking Bad")
            assert timed_inc["playable"] is True and timed_inc["jellyfin_id"] == "movie-inc", timed_inc
            assert timed_bb["playable"] is False and timed_bb["jellyfin_id"] == "", timed_bb
            assert timed_inc["matched_profiles"] == ["Ada", "Bea"], timed_inc

            orig_find = watchlist.find_library_title
            release_show = threading.Event()

            def slow_show_find(token, user_id, kind, ext_id, version="3.0.0-alpha.2"):
                if kind == "show":
                    release_show.wait(5)
                return orig_find(token, user_id, kind, ext_id, version)

            household.NIGHT_LOOKUP_BUDGET_S = 0.35
            try:
                watchlist.find_library_title = slow_show_find
                t0 = time.time()
                timed_lookup = household._enrich_items(sy.state, "tok-ada", ada_profile, night_items, app.VERSION)
                elapsed = time.time() - t0
            finally:
                watchlist.find_library_title = orig_find
                release_show.set()
                household.NIGHT_LOOKUP_BUDGET_S = orig_budget
            assert elapsed < 1.5, elapsed
            lookup_inc = next(item for item in timed_lookup if item["title"] == "Inception")
            lookup_bb = next(item for item in timed_lookup if item["title"] == "Breaking Bad")
            assert lookup_inc["playable"] is True and lookup_inc["jellyfin_id"] == "movie-inc", lookup_inc
            assert lookup_bb["playable"] is False and lookup_bb["jellyfin_id"] == "", lookup_bb

            ui = ui_source()
            assert 'id="page-household"' in ui and 'id="hhShareToggle"' in ui
            assert 'id="hhNightRunBtn"' in ui and 'id="hhNightPickBtn"' in ui
            print("household tests OK")

            companion.ensure_table(sy.state.db)
            code, body = call("/api/tv/companion/sessions")
            assert code == 401, (code, body)
            code, body = call("/api/tv/companion/votes")
            assert code == 401, (code, body)
            code, body = call("/api/tv/companion/vote", {"kind": "movie", "tmdb": 27205, "vote": True})
            assert code == 401, (code, body)
            for tok in ("tok-kid", "tok-nopol", "tok-dis"):
                code, body = call("/api/tv/companion/sessions", token=tok)
                assert code == 403, (tok, code, body)
                code, body = call("/api/tv/companion/vote", {"kind": "movie", "tmdb": 27205, "vote": True}, token=tok)
                assert code == 403, (tok, code, body)

            sessions = [{
                "Id": "sess-ada", "UserId": "user-ada", "DeviceName": "Living Room",
                "Client": "Orama", "UserName": "Ada", "SupportsRemoteControl": True,
                "NowPlayingItem": {"Id": "movie-inc", "Name": "Inception"},
                "PlayState": {"IsPaused": False},
            }, {
                "Id": "sess-bea", "UserId": "user-bea", "DeviceName": "Bedroom",
                "Client": "Orama", "UserName": "Bea", "SupportsRemoteControl": True,
            }]
            commands = []

            orig_jf = watchlist.jellyfin_call

            def fake_jf(method, path, **kwargs):
                if method == "GET" and path == "/Sessions":
                    return sessions
                if path.startswith("/Sessions/"):
                    commands.append((method, path, kwargs.get("params")))
                    return {}
                return orig_jf(method, path, **kwargs)

            with patch.object(watchlist, "jellyfin_call", side_effect=fake_jf):
                code, listed = call("/api/tv/companion/sessions", token="tok-ada")
                assert code == 200 and listed["ok"] is True, listed
                assert [s["id"] for s in listed["sessions"]] == ["sess-ada"], listed
                assert listed["sessions"][0]["now_playing"] == "Inception", listed
                code, bad = call("/api/tv/companion/play",
                                 {"session_id": "sess-bea", "item_id": "movie-inc"}, token="tok-ada")
                assert code == 404, (code, bad)
                code, played = call("/api/tv/companion/play",
                                    {"session_id": "sess-ada", "item_id": "movie-inc"}, token="tok-ada")
                assert code == 200 and played["ok"] is True, played
                code, paused = call("/api/tv/companion/command",
                                    {"session_id": "sess-ada", "command": "pause"}, token="tok-ada")
                assert code == 200 and paused["command"] == "pause", paused
                code, bad_cmd = call("/api/tv/companion/command",
                                     {"session_id": "sess-ada", "command": "explode"}, token="tok-ada")
                assert code == 400, (code, bad_cmd)
            assert any(path.endswith("/Playing") for _, path, _ in commands), commands
            assert any(path.endswith("/Playing/Pause") for _, path, _ in commands), commands

            code, voted = call("/api/tv/companion/vote",
                               {"kind": "movie", "tmdb": 27205, "title": "Inception", "vote": True},
                               token="tok-ada")
            assert code == 200 and voted["items"][0]["votes"] == 1 and voted["items"][0]["voted"] is True, voted
            code, voted_b = call("/api/tv/companion/vote",
                                 {"kind": "movie", "tmdb": 27205, "title": "Inception", "vote": True},
                                 token="tok-bea")
            assert code == 200 and voted_b["items"][0]["votes"] == 2, voted_b
            code, listed_votes = call("/api/tv/companion/votes", token="tok-ada")
            assert code == 200 and listed_votes["items"][0]["votes"] == 2, listed_votes
            code, cleared = call("/api/tv/companion/vote",
                                 {"kind": "movie", "tmdb": 27205, "vote": False}, token="tok-ada")
            assert code == 200 and cleared["items"][0]["votes"] == 1 and cleared["items"][0]["voted"] is False, cleared
            code, bad_vote = call("/api/tv/companion/vote",
                                  {"kind": "movie", "tmdb": 27205, "vote": "yes"}, token="tok-ada")
            assert code == 400, (code, bad_vote)
            code, huge = call("/api/tv/companion/vote",
                              {"kind": "movie", "tmdb": 10**25, "vote": True}, token="tok-ada")
            assert code == 400, (code, huge)

            req = urllib.request.Request(base + "/api/tv/watchlist/login", method="POST",
                                         data=b'{"username":"ada","password":"x"}',
                                         headers={"Content-Type": "application/json",
                                                  "Origin": base, "Host": base.split("://", 1)[1]})
            try:
                urllib.request.urlopen(req)
                raise AssertionError("same-origin companion login must challenge for the UI password")
            except urllib.error.HTTPError as e:
                assert e.code == 401 and e.headers.get("WWW-Authenticate"), dict(e.headers)
            req = urllib.request.Request(base + "/api/tv/lookup?kind=movie&q=Dune",
                                         headers={"Referer": base + "/companion",
                                                  "Host": base.split("://", 1)[1]})
            try:
                urllib.request.urlopen(req)
                raise AssertionError("companion lookup must challenge for the UI password")
            except urllib.error.HTTPError as e:
                assert e.code == 401 and e.headers.get("WWW-Authenticate"), dict(e.headers)
            req = urllib.request.Request(base + "/companion", headers=basic)
            with urllib.request.urlopen(req) as r:
                page = r.read().decode()
            assert "Orama Companion" in page and "Movie Night" in page
            req = urllib.request.Request(base + "/companion.js", headers=basic)
            with urllib.request.urlopen(req) as r:
                script = r.read().decode()
            assert "/api/tv/companion/play" in script and "/api/tv/companion/vote" in script
            print("companion tests OK")

            manage.ensure_table(sy.state.db)
            code, body = call("/api/tv/manage/prefs")
            assert code == 401, (code, body)
            code, body = call("/api/tv/manage/library")
            assert code == 401, (code, body)
            for tok in ("tok-kid", "tok-nopol", "tok-dis"):
                code, body = call("/api/tv/manage/prefs", token=tok)
                assert code == 403, (tok, code, body)
                code, body = call("/api/tv/manage/library", token=tok)
                assert code == 403, (tok, code, body)
                code, body = call("/api/tv/manage/diagnostics", token=tok)
                assert code == 403, (tok, code, body)
            code, prefs = call("/api/tv/manage/prefs", token="tok-ada")
            assert code == 200 and prefs["subtitle_lang"] == "ell" and prefs["quality"] == "auto", prefs
            code, bad = call("/api/tv/manage/prefs", {"audio_lang": "ell", "subtitle_lang": "ell", "quality": "8k"}, token="tok-ada")
            assert code == 400, (code, bad)
            code, saved = call("/api/tv/manage/prefs",
                               {"audio_lang": "ell", "subtitle_lang": "eng", "quality": "1080p"}, token="tok-ada")
            assert code == 200 and saved["audio_lang"] == "ell" and saved["quality"] == "1080p", saved
            code, again = call("/api/tv/manage/prefs", token="tok-ada")
            assert code == 200 and again["subtitle_lang"] == "eng", again
            code, other = call("/api/tv/manage/prefs", token="tok-bea")
            assert code == 200 and other["subtitle_lang"] == "ell", other

            movies = [
                {"Id": "m1", "Name": "Dune", "ProductionYear": 2021, "ProviderIds": {"Tmdb": "438631"},
                 "MediaStreams": [{"Type": "Video"}, {"Type": "Subtitle", "Language": "eng"}]},
                {"Id": "m2", "Name": "Dune", "ProductionYear": 2021, "ProviderIds": {"Tmdb": "438631"},
                 "MediaStreams": [{"Type": "Video"}, {"Type": "Subtitle", "Language": "ell"}]},
                {"Id": "m3", "Name": "Arrival", "ProductionYear": 2016, "ProviderIds": {"Tmdb": "329865"},
                 "MediaStreams": [{"Type": "Video"}, {"Type": "Audio", "Language": "eng"}]},
            ]
            shows = [
                {"Id": "s1", "Name": "Empty Show", "ProductionYear": 2020, "ProviderIds": {"Tvdb": "1"},
                 "ChildCount": 0, "RecursiveItemCount": 0},
            ]

            def fake_items(token, user_id, params, version, fields=None):
                include = params.get("IncludeItemTypes")
                ids = params.get("Ids")
                if ids:
                    hit = next((row for row in movies if row["Id"] == ids), None)
                    return ([hit] if hit else []), 1 if hit else 0
                if include == "Movie":
                    return movies, len(movies)
                if include == "Series":
                    return shows, len(shows)
                return [], 0

            with patch.object(watchlist, "_jellyfin_items", side_effect=fake_items):
                code, lib = call("/api/tv/manage/library", token="tok-ada")
            assert code == 200 and lib["ok"] is True, lib
            assert lib["movies"] == 3 and lib["shows"] == 1, lib
            assert lib["duplicates"] and lib["duplicates"][0]["count"] == 2, lib
            assert any(item["title"] == "Dune" and item["greek"] == "none" for item in lib["missing_greek"]), lib
            assert lib["empty_shows"] and lib["empty_shows"][0]["title"] == "Empty Show", lib
            assert any(item["title"] == "Inception" for item in lib["missing_watchlist"]), lib
            assert lib.get("truncated") is False, lib

            orig_jf = watchlist.jellyfin_call

            def fake_sessions(method, path, **kwargs):
                if method == "GET" and path == "/Sessions":
                    return [{"Id": "sess-ada", "UserId": "user-ada", "DeviceName": "Living Room",
                             "Client": "Orama", "SupportsRemoteControl": True}]
                return orig_jf(method, path, **kwargs)

            with patch.object(watchlist, "jellyfin_call", side_effect=fake_sessions):
                code, diag = call("/api/tv/manage/diagnostics", token="tok-ada")
            assert code == 200 and diag["ok"] is True, diag
            assert diag["sessions"] and diag["sessions"][0]["device"] == "Living Room", diag
            assert diag["prefs"]["quality"] == "1080p", diag

            ui = ui_source()
            assert 'id="page-manage"' in ui and 'id="mgLibBtn"' in ui
            print("manage tests OK")

            lists.ensure_table(sy.state.db)
            code, body = call("/api/tv/watchlist/lists")
            assert code == 401, (code, body)
            for tok in ("tok-kid", "tok-nopol", "tok-dis"):
                code, body = call("/api/tv/watchlist/lists", token=tok)
                assert code == 403, (tok, code, body)
            code, created = call("/api/tv/watchlist/lists", {"name": "Weekend Watching"}, token="tok-ada")
            assert code == 200 and created["list"]["name"] == "Weekend Watching", created
            list_id = created["list"]["id"]
            code, dup = call("/api/tv/watchlist/lists", {"name": "Weekend Watching"}, token="tok-ada")
            assert code == 409, (code, dup)
            code, added = call("/api/tv/watchlist/lists/add",
                               {"id": list_id, "kind": "movie", "tmdb": 27205, "title": "Inception", "year": 2010},
                               token="tok-ada")
            assert code == 200 and added["items"][0]["title"] == "Inception", added
            code, listed = call("/api/tv/watchlist/lists", token="tok-ada")
            assert code == 200 and listed["lists"][0]["count"] == 1, listed
            code, items = call("/api/tv/watchlist/lists/items?id=" + str(list_id), token="tok-ada")
            assert code == 200 and items["items"][0]["tmdb"] == 27205, items
            code, other = call("/api/tv/watchlist/lists/items?id=" + str(list_id), token="tok-bea")
            assert code == 404, (code, other)
            code, other = call("/api/tv/watchlist/lists/add",
                               {"id": list_id, "kind": "movie", "tmdb": 27205, "title": "Inception"},
                               token="tok-bea")
            assert code == 404, (code, other)
            code, other = call("/api/tv/watchlist/lists/remove",
                               {"id": list_id, "kind": "movie", "tmdb": 27205}, token="tok-bea")
            assert code == 404, (code, other)
            code, other = call("/api/tv/watchlist/lists/delete", {"id": list_id}, token="tok-bea")
            assert code == 404, (code, other)
            code, saved = call("/api/tv/watchlist", token="tok-ada")
            assert any(item.get("tmdb") == 27205 for item in saved.get("items") or []), saved
            code, removed = call("/api/tv/watchlist/lists/remove",
                                 {"id": list_id, "kind": "movie", "tmdb": 27205}, token="tok-ada")
            assert code == 200 and removed["items"] == [], removed
            code, deleted = call("/api/tv/watchlist/lists/delete", {"id": list_id}, token="tok-ada")
            assert code == 200 and deleted["deleted"] is True, deleted
            ui = ui_source()
            assert 'id="wlListsCard"' in ui and 'id="wlListForm"' in ui
            print("lists tests OK")

            avail.ensure_table(sy.state.db)
            assert avail.classify({"kind": "movie", "status": "have"})[0] == "in_library"
            assert avail.classify({"kind": "movie", "status": "none", "available": False,
                                   "digital": "2099-01-01", "arr_status": "announced"})[0] == "waiting"
            assert avail.classify({"kind": "movie", "status": "none", "available": True})[0] == "available"
            assert avail.classify({"kind": "show", "status": "none", "arr_status": "upcoming"})[0] == "waiting"
            assert avail.classify({"kind": "show", "status": "none", "first_aired": "2099-01-01"})[0] == "waiting"
            code, body = call("/api/tv/watchlist/availability")
            assert code == 401, (code, body)
            for tok in ("tok-kid", "tok-nopol", "tok-dis"):
                code, body = call("/api/tv/watchlist/availability", token=tok)
                assert code == 403, (tok, code, body)
            watchlist.save_item(sy.state, "srv-home:user-ada",
                                {"kind": "movie", "ext_id": 11, "title": "Soon", "year": 2027})
            notes = []
            sy.notify = lambda *a, **k: notes.append((a, k))
            sy.settings.update({"dry_run": False})
            sy.cfg = app.Config(sy.settings.all())
            def fake_lookup(kind, ext_id):
                if ext_id == 11:
                    return {"kind": "movie", "title": "Soon", "year": 2027, "status": "none",
                            "available": False, "digital": "2099-06-01", "arr_status": "announced"}
                return {"kind": "movie", "title": "Now", "year": 2020, "status": "none",
                        "available": True, "arr_status": "released"}
            first = avail.check_rows(sy, [("srv-home:user-ada", "movie", 11, "Soon", 2027)],
                                     lookup_fn=fake_lookup, notify=True, auto_request=False)
            assert first["checked"] == 1 and first["became_available"] == [], first
            listed = avail.list_profile(sy.state, "srv-home:user-ada")
            assert listed["items"][0]["status"] == "waiting", listed
            second = avail.check_rows(sy, [("srv-home:user-ada", "movie", 11, "Soon", 2027)],
                                      lookup_fn=lambda kind, ext_id: {
                                          "kind": "movie", "title": "Soon", "year": 2027, "status": "none",
                                          "available": True, "arr_status": "released"},
                                      notify=True, auto_request=False)
            assert second["became_available"] and second["became_available"][0]["title"] == "Soon", second
            assert notes and notes[0][0][0] == "available", notes
            notes.clear()
            third = avail.check_rows(sy, [("srv-home:user-ada", "movie", 11, "Soon", 2027)],
                                     lookup_fn=lambda kind, ext_id: {
                                         "kind": "movie", "title": "Soon", "year": 2027, "status": "none",
                                         "available": True, "arr_status": "released"},
                                     notify=True, auto_request=False)
            assert third["became_available"] == [] and notes == [], (third, notes)
            code, forced = call("/api/tv/watchlist/availability/check", {}, token="tok-ada")
            assert code == 200 and forced["ok"] is True, forced
            watchlist.save_item(sy.state, "srv-home:user-ada",
                                {"kind": "movie", "ext_id": 21, "title": "Later", "year": 2028})
            avail.check_rows(sy, [("srv-home:user-ada", "movie", 21, "Later", 2028)],
                             lookup_fn=lambda kind, ext_id: {
                                 "kind": "movie", "title": "Later", "year": 2028, "status": "none",
                                 "available": False, "digital": "2099-01-01", "arr_status": "announced"},
                             notify=False, auto_request=False, finalize=False)
            sy.cfg = app.Config({**sy.settings.all(), "dry_run": True, "watchlist_auto_request": True})
            asked = []
            orig_tv_request = sy.tv_request
            orig_lookup = sy.tv_lookup
            sy.tv_request = lambda *a, **k: asked.append(a) or {"ok": True, "status": "dry-run"}
            sy.tv_lookup = lambda kind, ext_id=0, **k: {"items": [{
                "kind": kind, "title": "Later", "year": 2028, "status": "none",
                "available": True, "arr_status": "released"}]}
            try:
                ran = avail.run_checks(sy, now=avail._now() + avail.STALE + 1)
                assert ran["checked"] >= 1, ran
                stored = sy.state.db.execute(
                    "SELECT notified, auto_done FROM watchlist_avail WHERE profile=? AND ext_id=?",
                    ("srv-home:user-ada", 21),
                ).fetchone()
                assert stored and stored[0] == 0 and stored[1] == 0, stored
            finally:
                sy.tv_request = orig_tv_request
                sy.tv_lookup = orig_lookup
            sy.settings.update({"dry_run": True, "watchlist_auto_request": False})
            sy.cfg = app.Config(sy.settings.all())
            code, avail_http = call("/api/tv/watchlist/availability", token="tok-ada")
            assert code == 200 and avail_http["ok"] is True, avail_http
            ui = ui_source()
            assert 'id="wlAvailBtn"' in ui and 'name="watchlist_auto_request"' in ui
            print("availability tests OK")

            approvals.ensure_table(sy.state.db)
            code, body = call("/api/tv/watchlist/requests")
            assert code == 401, (code, body)
            sy.settings.update({"request_approval": True, "request_limit_day": 2, "dry_run": True})
            sy.cfg = app.Config(sy.settings.all())
            orig_tv_request = sy.tv_request
            sy.tv_request = lambda *a, **k: {"ok": True, "status": "dry-run", "service": "Radarr"}
            try:
                code, pending = call("/api/tv/watchlist/request",
                                     {"kind": "movie", "tmdb": 11, "title": "Soon"}, token="tok-ada")
                assert code == 200 and pending["status"] == "pending", pending
                code, listed = call("/api/requests/pending")
                assert code == 200 and listed["items"] and listed["items"][0]["title"] == "Soon", listed
                req_id = listed["items"][0]["id"]
                code, denied = call("/api/requests/decide", {"id": req_id, "action": "deny"})
                assert code == 200 and denied["status"] == "denied", denied
                code, pending2 = call("/api/tv/watchlist/request",
                                      {"kind": "movie", "tmdb": 12, "title": "Next"}, token="tok-ada")
                assert code == 200 and pending2["status"] == "pending", pending2
                code, approved = call("/api/requests/decide", {"id": pending2["id"], "action": "approve"})
                assert code == 200 and approved["status"] == "approved", approved
                code, pending3 = call("/api/tv/watchlist/request",
                                      {"kind": "movie", "tmdb": 13, "title": "Third"}, token="tok-ada")
                assert code == 200 and pending3["status"] == "pending", pending3
                code, limited = call("/api/tv/watchlist/request",
                                     {"kind": "movie", "tmdb": 14, "title": "Limit"}, token="tok-ada")
                assert code == 429, (code, limited)
                code, bad_id = call("/api/requests/decide", {"id": True, "action": "deny"})
                assert code == 400, (code, bad_id)
                sy.cfg = None
                sy.settings.update({"request_approval": False, "request_limit_day": 0})
                code, live = call("/api/tv/watchlist/request",
                                  {"kind": "movie", "tmdb": 15, "title": "Live"}, token="tok-ada")
                assert code == 200 and live.get("status") == "dry-run", live
                code, huge = call("/api/tv/request",
                                  {"kind": "movie", "tmdb": True, "title": "Bad"}, token="tok-ada")
                assert code == 400, (code, huge)
                code, year = call("/api/tv/request",
                                  {"kind": "movie", "tmdb": 16, "title": "Year", "year": {"bad": 1}}, token="tok-ada")
                assert code == 400, (code, year)
            finally:
                sy.tv_request = orig_tv_request
            sy.settings.update({"request_approval": False, "request_limit_day": 0})
            sy.cfg = app.Config(sy.settings.all())
            assert sy.settings.all()["request_limit_day"] == 0
            ui = ui_source()
            assert 'id="pendingBox"' in ui and 'name="request_approval"' in ui
            print("request approval tests OK")
        finally:
            requests.Session.request = prev_req
            srv.shutdown()
            jf.shutdown()
            sy.state.db.close()
            if prev_jf is None:
                os.environ.pop("JELLYFIN_URL", None)
            else:
                os.environ["JELLYFIN_URL"] = prev_jf


household_tests()


def security_hardening_tests():
    import hashlib
    import io
    import socket
    import stat
    from unittest.mock import patch

    # CSRF: another website, including another LAN origin, cannot mutate.
    assert raw("/api/sync", "POST", {"Origin": "http://192.168.1.20:8800",
                                     "Content-Type": "application/json"})[0] == 403
    assert raw("/api/sync", "POST", {"Origin": "null"})[0] == 403
    assert raw("/api/sync", "POST", {"Origin": "null", "Content-Type": "text/plain"})[0] == 403
    assert raw("/api/tv/sync", "POST", {"Origin": "null", "Content-Type": "application/json"})[0] == 202
    assert raw("/api/updates/check", "POST", {"Origin": "null"})[0] == 403
    assert "Access-Control-Allow-Origin" not in raw("/api/tvfoo", headers={"Origin": "null"})[1]
    assert raw("/api/sync", "POST", {"Content-Type": "application/json"})[0] == 202
    host = urllib.parse.urlparse(base).netloc
    assert raw("/api/sync", "POST", {"Origin": "http://" + host, "Host": host,
                                     "Content-Type": "application/json"})[0] == 202
    os.environ["ALLOWED_HOSTS"] = "sync.example.com"
    try:
        assert raw("/api/sync", "POST", {"Origin": "https://sync.example.com",
                                         "Host": "sync.example.com",
                                         "Content-Type": "application/json"})[0] == 202
        assert raw("/api/sync", "POST", {"Origin": "https://evil.example",
                                         "Host": "sync.example.com",
                                         "Content-Type": "application/json"})[0] == 403
        assert raw("/api/sync", "POST", {"Origin": "https://sync.example.com:8443",
                                         "Host": "sync.example.com",
                                         "Content-Type": "application/json"})[0] == 403
    finally:
        del os.environ["ALLOWED_HOSTS"]
    try:
        urllib.request.urlopen(base + f"/api/plex/pin/{pin['id']}")
        raise AssertionError("GET must not complete Plex sign-in")
    except urllib.error.HTTPError as e:
        assert e.code == 404

    # Saved Arr keys stay bound to the URL they were saved for.
    try:
        call("/api/test/sonarr", {"url": "http://evil.example:8989", "api_key": ""})
        raise AssertionError("blank key must not follow a new URL")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    saved_url = s.settings.all()["sonarr_url"]
    saved_key = s.settings.all()["sonarr_api_key"]
    s.settings.update({"ntfy_url": "https://ntfy.example/house", "ntfy_token": "tk_saved"})
    try:
        call("/api/settings", {"ntfy_url": "https://evil.example/topic", "ntfy_token": ""})
        raise AssertionError("saving a new ntfy URL with a blank token must fail")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    assert s.settings.all()["ntfy_url"] == "https://ntfy.example/house"
    assert s.settings.all()["ntfy_token"] == "tk_saved"
    try:
        call("/api/settings", {"sonarr_url": "http://evil.example:8989", "sonarr_api_key": ""})
        raise AssertionError("saving a new URL with a blank key must fail")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    assert s.settings.all()["sonarr_url"] == saved_url and s.settings.all()["sonarr_api_key"] == saved_key
    try:
        call("/api/settings", {"sonarr_url": "http://user:secret@localhost:8989"})
        raise AssertionError("embedded URL credentials must be rejected")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    assert s.settings.all()["sonarr_url"] == saved_url

    seen = {}
    prev_req = requests.Session.request

    def spy(self, method, url, params=None, json=None, headers=None, timeout=None, **kw):
        seen["allow_redirects"] = kw.get("allow_redirects")
        return prev_req(self, method, url, params=params, json=json, headers=headers, timeout=timeout, **kw)

    requests.Session.request = spy
    try:
        app.Arr("Sonarr", type("C", (), {"url": saved_url, "api_key": saved_key,
                                         "quality_profile": "", "root_folder": ""})()).get("/system/status")
    finally:
        requests.Session.request = prev_req
    assert seen.get("allow_redirects") is False

    # Data directory and database files are owner-only when the filesystem allows it.
    with tempfile.TemporaryDirectory() as td:
        os.chmod(td, 0o755)
        sy = app.Syncer(td)
        try:
            mode_dir = stat.S_IMODE(os.stat(td).st_mode)
            db = os.path.join(td, "watchlist-sync.db")
            mode_db = stat.S_IMODE(os.stat(db).st_mode)
            if mode_dir != 0o700 or mode_db != 0o600:
                # Some filesystems ignore chmod; creation must still succeed.
                assert os.path.isdir(td) and os.path.isfile(db)
            else:
                assert mode_dir == 0o700 and mode_db == 0o600
        finally:
            sy.state.db.close()

    handler = app.make_handler(s, "")
    assert handler.timeout == app.REQUEST_READ_TIMEOUT

    # Auth throttle: repeated failures are limited, a correct password still works.
    app.AUTH_FAIL_LIMIT = 8
    app._auth_fails.clear()
    srv_auth = app.BoundedThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, "throttle-pw"))
    threading.Thread(target=srv_auth.serve_forever, daemon=True).start()
    try:
        auth_base = f"http://127.0.0.1:{srv_auth.server_port}"
        last = None
        for _ in range(8):
            last = raw("/api/status", server=auth_base)[0]
        assert last == 429, last
        good = {"Authorization": "Basic " + b64.b64encode(b"tv:throttle-pw").decode()}
        assert raw("/api/status", headers=good, server=auth_base)[0] == 200
        app._auth_fails.clear()
        last_h = None
        for _ in range(8):
            last, last_h = raw("/api/tv", headers={"Origin": "null"}, server=auth_base)
        assert last == 429, last
        assert last_h.get("Access-Control-Allow-Origin") == "null", last_h
    finally:
        srv_auth.shutdown()
        app.AUTH_FAIL_LIMIT = 10_000
        app._auth_fails.clear()

    # Cap concurrent request threads.
    started = threading.Event()
    release = threading.Event()

    class Slow(app.BaseHTTPRequestHandler):
        timeout = app.REQUEST_READ_TIMEOUT

        def do_GET(self):
            started.set()
            release.wait(2)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    held = app.BoundedThreadingHTTPServer(("127.0.0.1", 0), Slow, max_threads=1)
    threading.Thread(target=held.serve_forever, daemon=True).start()
    try:
        def hit():
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{held.server_port}/", timeout=2).read()
            except Exception:
                pass
        t = threading.Thread(target=hit, daemon=True)
        t.start()
        assert started.wait(2)
        refused = False
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{held.server_port}/", timeout=0.4)
        except Exception:
            refused = True
        assert refused
        release.set()
        t.join(2)
    finally:
        release.set()
        held.shutdown()

    # WGT download cap and GitHub digest, when the API supplies one.
    with tempfile.TemporaryDirectory() as td:
        sy = app.Syncer(td)
        sy.settings.update({"tv_ip": "10.0.0.8"})
        up = sy.updater
        blob = b"wgt-bytes"
        digest = "sha256:" + hashlib.sha256(blob).hexdigest()
        latest = {"version": "1.2.3", "asset": "http://example/a.wgt", "asset_name": "a.wgt",
                  "size": len(blob), "digest": digest}

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        up.certificate_covers_tv = lambda: True
        up.a2s = lambda *a, **k: (0, {"ok": True}, "")
        try:
            with patch.object(up, "github", return_value=FakeResp(blob)):
                try:
                    up.do_install(latest)
                except app.InstallError as e:
                    # config.xml check runs after digest; digest itself must pass.
                    assert "digest" not in str(e)
            bad = dict(latest, digest="sha256:" + ("0" * 64))
            with patch.object(up, "github", return_value=FakeResp(blob)):
                try:
                    up.do_install(bad)
                    raise AssertionError("digest mismatch must fail")
                except app.InstallError as e:
                    assert "digest" in str(e)
            huge = dict(latest, size=app.WGT_MAX + 1, digest="")
            try:
                up.do_install(huge)
                raise AssertionError("oversize package must fail")
            except app.InstallError as e:
                assert "too large" in str(e)
        finally:
            sy.state.db.close()

    print("security hardening tests OK")


security_hardening_tests()


def tv_login_and_password_tests():
    import base64 as b64
    from unittest.mock import patch

    ui_pw, tv_pw = "ui-secret", "tv-secret"
    ui_auth = {"Authorization": "Basic " + b64.b64encode(("dash:" + ui_pw).encode()).decode()}
    tv_auth = {"Authorization": "Basic " + b64.b64encode(("tv:" + tv_pw).encode()).decode(),
               "Content-Type": "application/json"}

    def hit(server, path, method="GET", headers=None, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(server + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req) as r:
                raw = r.read()
                try:
                    parsed = json.loads(raw or b"{}")
                except Exception:
                    parsed = raw
                return r.status, parsed
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                parsed = json.loads(raw or b"{}")
            except Exception:
                parsed = {"error": raw.decode() if raw else ""}
            return e.code, parsed

    srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, ui_pw, tv_pw))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{srv.server_port}"
    try:
        assert hit(root, "/api/tv", headers=tv_auth)[0] == 200
        assert hit(root, "/api/tv/queue", headers=tv_auth)[0] == 200
        assert hit(root, "/api/updates/status", headers=tv_auth)[0] == 200
        code, denied = hit(root, "/api/settings", headers=tv_auth)
        assert code == 403, (code, denied)
        assert hit(root, "/", headers=tv_auth)[0] == 403
        assert hit(root, "/api/status", headers=tv_auth)[0] == 403
        assert hit(root, "/api/dash", headers=tv_auth)[0] == 403
        assert hit(root, "/api/requests/pending", headers=tv_auth)[0] == 403
        code, deleted = hit(root, "/api/tv/delete", "POST", tv_auth, {"kind": "movie", "tmdb": 1})
        assert code == 403 and deleted.get("error") == "Delete from the dashboard.", deleted
        assert hit(root, "/api/updates/certificate/check", "POST", tv_auth, {})[0] == 403
        assert hit(root, "/api/tv/watchlist/status", headers=tv_auth)[0] == 200
        code, feedback = hit(root, "/api/tv/feedback", "POST", tv_auth,
                             {"viewer": "user-1", "kind": "movie", "id": 1, "action": "more"})
        assert code == 403 and "verified profile" in str(feedback.get("error", "")), feedback
        assert hit(root, "/api/settings", headers=ui_auth)[0] == 200
        assert hit(root, "/", headers=ui_auth)[0] == 200
        code, ui_delete = hit(root, "/api/tv/delete", "POST",
                              {**ui_auth, "Content-Type": "application/json"},
                              {"kind": "movie", "tmdb": 1, "title": "Nope"})
        assert code != 403, ui_delete
        assert hit(root, "/api/tv")[0] == 401
    finally:
        srv.shutdown()

    leg = ThreadingHTTPServer(("127.0.0.1", 0), app.make_legacy_handler(s.updater, ui_pw, tv_pw))
    threading.Thread(target=leg.serve_forever, daemon=True).start()
    lroot = f"http://127.0.0.1:{leg.server_port}"
    try:
        assert hit(lroot, "/api/status", headers=tv_auth)[0] == 200
        assert hit(lroot, "/api/status", headers=ui_auth)[0] == 200
        assert hit(lroot, "/health")[0] == 200
        assert hit(lroot, "/api/status")[0] == 401
    finally:
        leg.shutdown()

    class UsersMe(app.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            tok = (self.headers.get("X-Emby-Token") or "").strip()
            if self.path.split("?", 1)[0] != "/Users/Me" or tok != "tok-tv-ada":
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = json.dumps({"Id": "user-ada", "ServerId": "srv-home", "Name": "Ada",
                               "Policy": {"IsDisabled": False, "EnableMediaPlayback": True,
                                          "EnableAllFolders": True, "MaxParentalRating": None,
                                          "BlockedTags": [], "AllowedTags": [],
                                          "BlockUnratedItems": [], "BlockedMediaFolders": []}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    jf = ThreadingHTTPServer(("127.0.0.1", 0), UsersMe)
    threading.Thread(target=jf.serve_forever, daemon=True).start()
    prev_jf = os.environ.get("JELLYFIN_URL")
    prev_plex = s.settings.all().get("plex_token")
    os.environ["JELLYFIN_URL"] = f"http://127.0.0.1:{jf.server_port}"
    s.settings.update({"plex_token": ""})
    gate = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, ui_pw, tv_pw))
    threading.Thread(target=gate.serve_forever, daemon=True).start()
    groot = f"http://127.0.0.1:{gate.server_port}"
    try:
        code, refused = hit(groot, "/api/tv/request", "POST", tv_auth, {"kind": "movie", "tmdb": 27205})
        assert code == 403 and "Jellyfin profile" in str(refused.get("error", "")), refused
        code, refused_auto = hit(groot, "/api/tv/auto-fetch", "POST", tv_auth, {"tmdb": 27205, "triggerId": "tv-gate"})
        assert code == 403, refused_auto
        code, ui_ok = hit(groot, "/api/tv/request", "POST",
                          {**ui_auth, "Content-Type": "application/json"},
                          {"kind": "movie", "tmdb": 27205})
        assert code != 403, ui_ok
        code, token_ok = hit(groot, "/api/tv/request", "POST",
                             {**tv_auth, "X-Emby-Token": "tok-tv-ada"},
                             {"kind": "movie", "tmdb": 27205})
        assert code != 403, token_ok
        s.settings.update({"plex_token": "plex-token"})
        code, plex_ok = hit(groot, "/api/tv/request", "POST", tv_auth, {"kind": "movie", "tmdb": 27205})
        assert code != 403, plex_ok
        code, plex_auto = hit(groot, "/api/tv/auto-fetch", "POST", tv_auth, {"tmdb": 27205, "triggerId": "plex-both"})
        assert code != 403, plex_auto
    finally:
        gate.shutdown()
        jf.shutdown()
        s.settings.update({"plex_token": prev_plex or ""})
        if prev_jf is None:
            os.environ.pop("JELLYFIN_URL", None)
        else:
            os.environ["JELLYFIN_URL"] = prev_jf

    saved_installer = os.environ.get("INSTALLER_PORT")
    try:
        os.environ.pop("INSTALLER_PORT", None)
        assert app.installer_port() == 0
        os.environ["INSTALLER_PORT"] = "8790"
        assert app.installer_port() == 8790
        os.environ["INSTALLER_PORT"] = "nope"
        assert app.installer_port() == 0
    finally:
        if saved_installer is None:
            os.environ.pop("INSTALLER_PORT", None)
        else:
            os.environ["INSTALLER_PORT"] = saved_installer

    try:
        app.require_http_password("", "")
        raise AssertionError("missing password must refuse to start")
    except SystemExit as e:
        assert "UI_PASSWORD" in str(e) and "PASSWORD" in str(e)
        assert ui_pw not in str(e) and tv_pw not in str(e)
    try:
        app.require_http_password("same-secret", "same-secret")
        raise AssertionError("matching TV_PASSWORD must refuse to start")
    except SystemExit as e:
        assert "TV_PASSWORD" in str(e)
        assert "same-secret" not in str(e)
    assert app.require_http_password("ui-secret", "tv-secret") == ("ui-secret", "tv-secret")
    assert app.require_http_password("ui-secret", "") == ("ui-secret", "")

    with patch.dict(os.environ, {"UI_PASSWORD": "", "PASSWORD": ""}, clear=False):
        assert app.ui_password() == ""
    print("TV login and required password tests OK")


tv_login_and_password_tests()


def review_fix_tests():
    import base64 as b64
    from unittest.mock import patch

    import http.client
    ui_pw = "ui-secret"
    auth = "Basic " + b64.b64encode(("tv:" + ui_pw).encode()).decode()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, ui_pw))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        conn.request("POST", "/api/updates/check", body=b"",
                     headers={"Authorization": auth, "Origin": "null"})
        res = conn.getresponse()
        assert res.status == 200, res.status
        res.read()
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        conn.request("POST", "/api/updates/check", body=b"", headers={"Origin": "null"})
        res = conn.getresponse()
        assert res.status == 403, res.status
        res.read()
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        conn.request("POST", "/api/updates/install", body=b"",
                     headers={"Authorization": auth, "Origin": "null"})
        res = conn.getresponse()
        assert res.status == 403, res.status
        res.read()
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        conn.request("POST", "/api/tv/sync", body=b"",
                     headers={"Authorization": auth, "Origin": "file://"})
        res = conn.getresponse()
        assert res.status == 403, res.status
        res.read()
        conn.close()
        leg = ThreadingHTTPServer(("127.0.0.1", 0), app.make_legacy_handler(s.updater, ui_pw))
        threading.Thread(target=leg.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", leg.server_port, timeout=5)
            conn.request("POST", "/api/check", body=b"",
                         headers={"Authorization": auth, "Origin": "file://"})
            res = conn.getresponse()
            assert res.status == 200, res.status
            res.read()
            conn.close()
        finally:
            leg.shutdown()
    finally:
        srv.shutdown()

    seen = {}

    def get(url, headers=None, timeout=None, **kw):
        seen["allow_redirects"] = kw.get("allow_redirects")
        seen["url"] = url
        class R:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {"uuid": "viewer-1", "Id": "viewer-1"}
        return R()

    with patch.dict(os.environ, {"RECOMMENDER_AUTH_PROVIDER": "plex"}, clear=False):
        with patch("app.requests.get", get):
            assert s._ai_verified("viewer-1", "plex-token-1") is True
            assert seen.get("allow_redirects") is False

    posted = {}

    def post(url, json=None, headers=None, timeout=None, **kw):
        posted["allow_redirects"] = kw.get("allow_redirects")
        posted["headers"] = headers
        class R:
            status_code = 200
        return R()

    with patch("app.requests.post", post):
        app.post_ntfy("https://ntfy.example/house", "tk_secret", "Hi", "Body", "")
    assert posted.get("allow_redirects") is False
    assert posted["headers"]["Authorization"] == "Bearer tk_secret"

    s.settings.update({"request_approval": True, "request_limit_day": 1, "auto_fetch": True})
    s.cfg = app.Config(s.settings.all())
    print("review fix tests OK")


review_fix_tests()


def status_card_tests():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from unittest.mock import patch

    status.reset_cache()
    parsed = status.parse_extra_services("Prowlarr|http://192.168.1.64:9696\n\nSABnzbd|https://sab.local:8080/\n")
    assert parsed == [
        {"name": "Prowlarr", "url": "http://192.168.1.64:9696"},
        {"name": "SABnzbd", "url": "https://sab.local:8080"},
    ]
    for bad in (
        "Prowlarr http://x",
        "Prowlarr|file:///etc/passwd",
        "Prowlarr|ftp://host:21",
        "Prowlarr|http://user:secret@host:9696",
        "|http://host:1",
        "Prowlarr|",
        "Same|http://a:1\nSame|http://b:2",
    ):
        try:
            status.parse_extra_services(bad)
            raise AssertionError("invalid extra services must be rejected: " + bad)
        except ValueError:
            pass

    hits = []

    class Probe(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append(self.path)
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", "/secret-body")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/auth"):
                body = b"api-key-should-not-leak"
                self.send_response(401)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/slow"):
                time.sleep(0.4)
            body = b"internal-body"
            self.send_response(500 if self.path.startswith("/err") else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    probe = ThreadingHTTPServer(("127.0.0.1", 0), Probe)
    threading.Thread(target=probe.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{probe.server_port}"
    try:
        up401 = status.probe_http(root + "/auth")
        assert up401["up"] is True and up401["latency_ms"] is not None
        assert "api-key" not in json.dumps(up401) and "body" not in up401
        up500 = status.probe_http(root + "/err")
        assert up500["up"] is True
        hits.clear()
        redir = status.probe_http(root + "/redirect")
        assert redir["up"] is True
        assert hits == ["/redirect"], hits
        down = status.probe_http("http://127.0.0.1:1/")
        assert down == {"up": False, "latency_ms": None}

        started = time.perf_counter()
        both = status.probe_targets([
            {"name": "A", "url": root + "/slow"},
            {"name": "B", "url": root + "/slow"},
        ])
        elapsed = time.perf_counter() - started
        assert [x["up"] for x in both] == [True, True]
        assert elapsed < 0.75, elapsed
    finally:
        probe.shutdown()

    cpu = status.read_cpu_load()
    mem = status.read_memory()
    assert cpu.get("load") and len(cpu["load"]) == 3
    assert mem["total"] > 0 and mem["used"] >= 0
    data_dir = s.data_dir
    disks = status.read_disks([data_dir, "/no/such/status-disk"])
    assert disks[0]["total"] > 0 and disks[0]["free"] >= 0
    assert disks[1]["error"] == "not mounted"
    with patch.dict(os.environ, {"STATUS_DISKS": data_dir + ",/tmp"}, clear=False):
        assert status.disk_paths("/data") == [data_dir, "/tmp"]
    with patch.dict(os.environ, {"STATUS_DISKS": ""}, clear=False):
        assert status.disk_paths(data_dir) == [data_dir]

    settings = {
        "plex_token": "tok",
        "sonarr_url": "http://localhost:8989",
        "sonarr_api_key": "secret-sonarr",
        "radarr_url": "http://localhost:7878",
        "radarr_api_key": "secret-radarr",
        "bazarr_url": "http://localhost:6767",
        "bazarr_api_key": "secret-bazarr",
        "status_services": "Prowlarr|http://127.0.0.1:9696",
    }
    names = [t["name"] for t in status.configured_targets(settings, "http://192.168.1.5:32400", True)]
    assert names == ["Plex", "Sonarr", "Radarr", "Bazarr", "Prowlarr"]

    calls = {"n": 0}

    def fake_probe(url):
        calls["n"] += 1
        assert "secret-" not in url
        return {"up": True, "latency_ms": 7}

    status.reset_cache()
    with patch.object(status, "probe_http", fake_probe):
        first = status.snapshot(settings, data_dir, "http://192.168.1.5:32400", True, now=1000)
        second = status.snapshot(settings, data_dir, "http://192.168.1.5:32400", True, now=1010)
        third = status.snapshot(settings, data_dir, "http://192.168.1.5:32400", True, now=1000 + status.CACHE_S)
    assert first is second
    assert calls["n"] == 10
    assert third["services"][0]["name"] == "Plex"
    dumped = json.dumps(first)
    assert "secret-" not in dumped and "api_key" not in dumped and "internal-body" not in dumped
    assert "tok" not in dumped

    # Only http(s) is probed, one bad line does not hide the rest, and a reset beats a running refresh.
    assert status.probe_http("file:///etc/hostname") == {"up": False, "latency_ms": None}
    assert [r["name"] for r in status.parse_extra_services("A|http://a:1\nbroken\nB|http://b:2", strict=False)] == ["A", "B"]
    status.reset_cache()
    old = status.generation()
    status.reset_cache()
    status.snapshot({}, data_dir, now=5000, gen=old)
    assert status.cached(5000) is None

    # A hung lookup cannot hold the refresh, and one account's Plex address never serves another.
    hang = threading.Event()
    with patch.object(status, "TIMEOUT_S", 0.1), patch.object(status, "probe_http", lambda url: hang.wait(30) and {}):
        began = time.monotonic()
        assert status.probe_targets([{"name": "Hung", "url": "http://x"}]) == [
            {"name": "Hung", "up": False, "latency_ms": None}]
        assert time.monotonic() - began < 3
        assert status.plex_address(lambda: "http://a", "one") == "http://a"
        assert status.plex_address(lambda: hang.wait(30), "two") is None
        # A hung probe is not started again, and a late Plex answer is kept.
        before = threading.active_count()
        status.probe_targets([{"name": "Hung", "url": "http://x"}])
        assert threading.active_count() == before
        slow = threading.Event()
        assert status.plex_address(lambda: slow.wait(30) and "http://late", "three") is None
        slow.set()
        time.sleep(0.05)
        assert status.plex_address(lambda: hang.wait(30) and "http://later", "three") == "http://late"
    hang.set()

    with patch.object(status, "probe_http", lambda url: {"up": url == "http://lan", "latency_ms": 1}):
        assert status.first_up(["http://bridge", "http://lan"]) == "http://lan"
        assert status.first_up(["http://bridge"]) == "http://bridge" and status.first_up([]) is None
    # A hung address does not delay one that answers, and cards sharing a URL share one probe.
    stuck, seen = threading.Event(), []
    def one(url):
        seen.append(url)
        if url == "http://hung":
            stuck.wait(30)
        return {"up": True, "latency_ms": 1}
    with patch.object(status, "probe_http", one):
        began = time.monotonic()
        assert status.first_up(["http://hung", "http://good"]) == "http://good"
        assert time.monotonic() - began < 1
        twins = status.probe_targets([{"name": "A", "url": "http://twin"}, {"name": "B", "url": "http://twin"}])
        assert [t["up"] for t in twins] == [True, True]
        with patch.object(status, "MAX_PROBES", 0):
            assert status.probe_targets([{"name": "C", "url": "http://full"}])[0]["up"] is False
    stuck.set()

    ui = ui_source()
    assert 'style="width' not in ui
    assert 'id="statusCards"' in ui and 'name="status_services"' in ui
    assert "/api/dash" in ui and "esc(s.name)" in ui
    assert "Up" in ui and "Down" in ui

    try:
        s.settings.update({"status_services": "Prowlarr|file:///etc/passwd"})
        raise AssertionError("file URL must be rejected")
    except ValueError:
        pass
    s.settings.update({"status_services": "Prowlarr|http://127.0.0.1:9696"})
    assert "Prowlarr|http://127.0.0.1:9696" in s.settings.all()["status_services"]
    pub = s.settings.public()
    assert pub["status_services"] == "Prowlarr|http://127.0.0.1:9696"
    assert "sonarr_api_key" not in pub

    status.reset_cache()
    with patch.object(status, "probe_http", lambda url: {"up": True, "latency_ms": 3}), \
         patch.object(app.Plex, "server_base", lambda self: "http://192.168.1.5:32400"):
        report = s.dash_report(now=2000)
    assert report["cpu"]["load"] and report["memory"]["total"] > 0
    assert report["disks"] and "services" in report
    blob = json.dumps(report)
    assert "api_key" not in blob and "plex_token" not in blob
    assert "secret-sonarr" not in blob and "internal-body" not in blob

    srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, "dash-pw", "tv-pw"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    ui_auth = {"Authorization": "Basic " + b64.b64encode(b"dash:dash-pw").decode()}
    tv_auth = {"Authorization": "Basic " + b64.b64encode(b"tv:tv-pw").decode()}
    try:
        req = urllib.request.Request(base + "/api/dash", headers=tv_auth)
        try:
            urllib.request.urlopen(req)
            raise AssertionError("TV_PASSWORD must not read /api/dash")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        status.reset_cache()
        with patch.object(status, "probe_http", lambda url: {"up": False, "latency_ms": None}), \
             patch.object(app.Plex, "server_base", lambda self: "http://192.168.1.5:32400"):
            req = urllib.request.Request(base + "/api/dash", headers=ui_auth)
            with urllib.request.urlopen(req) as r:
                body = json.loads(r.read())
        assert r.status == 200
        assert any(x["name"] == "Sonarr" for x in body["services"])
        assert "sonarr_api_key" not in json.dumps(body)
        try:
            urllib.request.urlopen(base + "/api/dash")
            raise AssertionError("unauthenticated /api/dash must fail")
        except urllib.error.HTTPError as e:
            assert e.code == 401
        bad = urllib.request.Request(base + "/api/settings", method="POST",
                                     data=json.dumps({"status_services": "Nope"}).encode(),
                                     headers={**ui_auth, "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(bad)
            raise AssertionError("bad extra services must be rejected")
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        srv.shutdown()

    s.settings.update({"status_services": ""})
    status.reset_cache()
    print("status card tests OK")


status_card_tests()

print("recent:", [(x["title"], x["users"], x["result"]) for x in s.state.recent()])


def container_update_tests():
    import base64 as b64
    import socket as pysock
    import stat as pystat
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import unquote, urlparse

    class FakeDocker:
        def __init__(self, sock_path):
            self.sock_path = sock_path
            self.requests = []
            self.lock = threading.Lock()
            self.images = {}
            self.tags = {}
            self.containers = {}
            self.remote = {}
            self.fail_distribution = set()
            self.httpd = None

        def add_image(self, image_id, tags, digest=None):
            repo_digests = []
            if digest and tags:
                repo_digests = [tags[0].rsplit(":", 1)[0] + "@" + digest]
            self.images[image_id] = {
                "Id": image_id, "RepoTags": list(tags), "RepoDigests": repo_digests, "Config": {},
            }
            for tag in tags:
                self.tags[tag] = image_id

        def add_container(self, spec):
            self.containers[spec["Id"]] = spec
            return spec

        def list_payload(self):
            out = []
            for item in self.containers.values():
                out.append({
                    "Id": item["Id"],
                    "Names": ["/" + item["Name"]],
                    "Image": item.get("ListImage") or item.get("ImageName") or "",
                    "ImageID": item.get("Image") or "",
                    "State": "running" if item.get("Running", True) else "exited",
                    "Labels": item.get("Labels") or {},
                    "HostConfig": {"NetworkMode": item.get("NetworkMode") or "bridge"},
                })
            return out

        def inspect_payload(self, item):
            return {
                "Id": item["Id"],
                "Name": "/" + item["Name"],
                "Image": item.get("Image") or "",
                "Config": {
                    "Image": item.get("ImageName") or "",
                    "Labels": item.get("Labels") or {},
                },
                "HostConfig": {"NetworkMode": item.get("NetworkMode") or "bridge"},
                "State": {"Running": item.get("Running", True)},
            }

        def start_http(self):
            fake = self

            class H(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    return

                def _normalized_path(self):
                    parsed = urlparse(self.path)
                    path = parsed.path
                    if path.startswith("/v1.") or path.startswith("/v1/"):
                        parts = path.split("/", 2)
                        path = "/" + parts[2] if len(parts) > 2 else "/"
                    return path

                def parse_request(self):
                    ok = BaseHTTPRequestHandler.parse_request(self)
                    if not ok:
                        return False
                    with fake.lock:
                        fake.requests.append({
                            "method": self.command,
                            "path": self._normalized_path(),
                            "raw_path": self.path,
                        })
                    return True

                def _deny(self):
                    body = b'{"message":"method not allowed"}'
                    self.send_response(405)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def do_POST(self):
                    self._deny()

                def do_PUT(self):
                    self._deny()

                def do_DELETE(self):
                    self._deny()

                def do_PATCH(self):
                    self._deny()

                def do_HEAD(self):
                    self._deny()

                def do_GET(self):
                    path = self._normalized_path()
                    with fake.lock:
                        code, obj = fake.dispatch(path)
                    body = json.dumps(obj).encode()
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            if os.path.lexists(self.sock_path):
                os.unlink(self.sock_path)

            class UnixServer(ThreadingHTTPServer):
                address_family = pysock.AF_UNIX
                daemon_threads = True

                def server_bind(self):
                    self.socket.bind(self.server_address)
                    self.server_address = self.socket.getsockname()
                    self.server_name = "localhost"
                    self.server_port = 0

            self.httpd = UnixServer(self.sock_path, H)
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

        def stop_http(self):
            if self.httpd:
                self.httpd.shutdown()
                self.httpd.server_close()

        def dispatch(self, path):
            if path == "/version":
                return 200, {"ApiVersion": "1.44", "MinAPIVersion": "1.40"}
            if path == "/containers/json":
                return 200, self.list_payload()
            if path.startswith("/containers/") and path.endswith("/json"):
                key = unquote(path[len("/containers/"):-len("/json")])
                item = self.containers.get(key)
                if not item:
                    for cand in self.containers.values():
                        if cand["Name"] == key or cand["Id"].startswith(key):
                            item = cand
                            break
                if not item:
                    return 404, {"message": "no such container"}
                return 200, self.inspect_payload(item)
            if path.startswith("/images/") and path.endswith("/json"):
                ref = unquote(path[len("/images/"):-len("/json")])
                image_id = self.tags.get(ref) or (ref if ref in self.images else None)
                if not image_id:
                    for iid in self.images:
                        if iid == ref or iid.startswith(ref) or ref.startswith(iid):
                            image_id = iid
                            break
                if not image_id:
                    return 404, {"message": "no such image SECRET=should-not-leak"}
                return 200, self.images[image_id]
            if path.startswith("/distribution/"):
                key = unquote(path[len("/distribution/"):-len("/json")])
                if key in self.fail_distribution:
                    return 500, {"message": "daemon exploded UI_PASSWORD=leaked-secret"}
                digest = self.remote.get(key)
                if not digest:
                    return 404, {"message": "tag missing TOKEN=abcd"}
                return 200, {"Descriptor": {"digest": digest}}
            return 404, {"message": "not found " + path}

    def labels(service, extra=None):
        data = {
            "com.docker.compose.project": "media",
            "com.docker.compose.service": service,
            "com.docker.compose.oneoff": "False",
            "com.docker.compose.project.working_dir": "/srv/media files",
            "com.docker.compose.project.config_files": "/srv/media files/compose.yml",
        }
        data.update(extra or {})
        return data

    def wait_checked(checker, seconds=4):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if checker.checked and not checker.checking:
                return
            time.sleep(0.02)
        raise AssertionError("check did not finish")

    td = tempfile.mkdtemp()
    sock = os.path.join(td, "docker.sock")
    fake = FakeDocker(sock)
    old_id = "sha256:" + "a" * 64
    new_id = "sha256:" + "b" * 64
    local_id = "sha256:" + "c" * 64
    pin_id = "sha256:" + "d" * 64
    err_id = "sha256:" + "e" * 64
    fake.add_image(old_id, ["demo/app:latest"], digest="sha256:old")
    fake.add_image(new_id, ["demo/app:next"], digest="sha256:new")
    fake.add_image(local_id, ["demo/local:latest"])
    fake.add_image(pin_id, ["demo/pin:1"], digest="sha256:pin")
    fake.add_image(err_id, ["demo/err:latest"], digest="sha256:err")
    fake.remote["demo/app:latest"] = "sha256:old"
    fake.remote["demo/app:next"] = "sha256:new"
    fake.remote["demo/pin:1"] = "sha256:pin"
    fake.fail_distribution.add("demo/err:latest")
    fake.add_container({
        "Id": "aaa111000001" + "b" * 52, "Name": "current", "Image": old_id,
        "ImageName": "demo/app:latest", "Labels": labels("current"),
    })
    fake.add_container({
        "Id": "bbb222000001" + "b" * 52, "Name": "stale", "Image": old_id,
        "ImageName": "demo/app:latest", "Labels": labels("stale"),
    })
    fake.remote["demo/app:latest"] = "sha256:moved"
    fake.add_container({
        "Id": "ccc333000001" + "b" * 52, "Name": "downloaded", "Image": old_id,
        "ImageName": "demo/app:next", "ListImage": old_id, "Labels": labels("downloaded"),
    })
    fake.add_container({
        "Id": "ddd444000001" + "b" * 52, "Name": "pinned", "Image": pin_id,
        "ImageName": "demo/pin@sha256:pin", "Labels": labels("pinned"),
    })
    fake.add_container({
        "Id": "eee555000001" + "b" * 52, "Name": "local", "Image": local_id,
        "ImageName": "demo/local:latest", "Labels": labels("local"),
    })
    fake.add_container({
        "Id": "fff666000001" + "b" * 52, "Name": "broken", "Image": err_id,
        "ImageName": "demo/err:latest", "Labels": labels("broken"),
    })
    fake.add_container({
        "Id": "111777000001" + "b" * 52, "Name": "quoted", "Image": old_id,
        "ImageName": "demo/app:latest",
        "Labels": labels("quoted svc", {
            "com.docker.compose.project": "media stack",
            "com.docker.compose.service": "quoted svc",
        }),
    })
    fake.add_container({
        "Id": "222888000001" + "b" * 52, "Name": "unsafe", "Image": old_id,
        "ImageName": "demo/app:latest",
        "Labels": labels("-evil", {"com.docker.compose.service": "-evil"}),
    })
    fake.add_container({
        "Id": "333999000001" + "b" * 52, "Name": "app", "Image": old_id,
        "ImageName": "demo/app:latest", "Labels": labels("app"),
    })
    fake.add_container({
        "Id": "444aaa000001" + "b" * 52, "Name": "helper", "Image": old_id,
        "ImageName": "demo/app:latest", "Labels": labels("helper"),
        "NetworkMode": "container:333999000001" + "b" * 52,
    })
    fake.add_container({
        "Id": "555bbb000001" + "b" * 52, "Name": "plain", "Image": old_id,
        "ImageName": "demo/plain:latest", "Labels": {},
    })
    fake.start_http()
    engine = updater.DockerEngine(sock)
    checker = updater.Checker(engine=engine)
    try:
        checker.refresh()
        methods = {r["method"] for r in fake.requests}
        assert methods == {"GET"}, methods
        wait_checked(checker)
        by_name = {it["name"]: it for it in checker.public()["items"]}
        assert "plain" not in by_name
        assert by_name["current"]["state"] == "available"
        assert by_name["stale"]["state"] == "available"
        assert by_name["downloaded"]["state"] == "available"
        assert by_name["downloaded"]["message"] == updater.MSG_TAG_DIFFERS
        assert "already downloaded" not in by_name["downloaded"]["message"]
        assert by_name["stale"]["message"] == updater.MSG_AVAILABLE
        assert by_name["pinned"]["state"] == "pinned"
        assert by_name["local"]["state"] == "local"
        assert by_name["broken"]["state"] == "error"
        assert by_name["broken"]["message"] == updater.MSG_ERROR
        blob = json.dumps(checker.public())
        assert "leaked-secret" not in blob and "TOKEN=abcd" not in blob
        assert "should-not-leak" not in blob
        assert "command" not in by_name["quoted"]
        assert "followers" not in by_name["app"]
        versioned = [r for r in fake.requests if str(r.get("raw_path") or "").startswith("/v1.44/")]
        assert versioned, fake.requests[:3]
    finally:
        fake.stop_http()

    # current: registry digest matches the running image.
    td = tempfile.mkdtemp()
    fake = FakeDocker(os.path.join(td, "docker.sock"))
    fake.add_image(old_id, ["demo/app:latest"], digest="sha256:old")
    fake.remote["demo/app:latest"] = "sha256:old"
    fake.add_container({
        "Id": "aaa111000001" + "b" * 52, "Name": "current", "Image": old_id,
        "ImageName": "demo/app:latest", "Labels": labels("current"),
    })
    fake.start_http()
    try:
        checker = updater.Checker(engine=updater.DockerEngine(fake.sock_path))
        checker.refresh()
        item = checker.public()["items"][0]
        assert item["state"] == "current" and "command" not in item, item
        assert {r["method"] for r in fake.requests} == {"GET"}
    finally:
        fake.stop_http()

    # HTTP: off by default, TV refusal, same-origin, no update route.
    td = tempfile.mkdtemp()
    sock_path = os.path.join(td, "updater.sock")
    prev_sock = os.environ.get("UPDATER_SOCKET")
    os.environ["UPDATER_SOCKET"] = os.path.join(td, "missing.sock")
    srv_off = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, "secret", "tv-secret"))
    threading.Thread(target=srv_off.serve_forever, daemon=True).start()
    off_root = f"http://127.0.0.1:{srv_off.server_port}"
    admin = {"Authorization": "Basic " + b64.b64encode(b"admin:secret").decode()}
    tv = {"Authorization": "Basic " + b64.b64encode(b"flexplex:tv-secret").decode()}

    def hit(root, path, method="GET", headers=None, body=None):
        data = None if body is None else json.dumps(body).encode()
        hdrs = dict(headers or {})
        if data is not None:
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(root + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}"), dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                parsed = json.loads(raw or b"{}")
            except ValueError:
                parsed = {"error": raw.decode()}
            return e.code, parsed, dict(e.headers)

    code, body, hdrs = hit(off_root, "/api/containers", headers=admin)
    assert code == 200 and body.get("present") is False, body
    assert "Access-Control-Allow-Origin" not in hdrs
    code, body, _ = hit(off_root, "/api/containers/update", "POST", admin, {"name": "sonarr"})
    assert code == 404, (code, body)
    srv_off.shutdown()

    fake_td = tempfile.mkdtemp()
    fake = FakeDocker(os.path.join(fake_td, "docker.sock"))
    fake.add_image(old_id, ["demo/app:latest"], digest="sha256:old")
    fake.remote["demo/app:latest"] = "sha256:moved"
    fake.add_container({
        "Id": "aaa111000001" + "b" * 52, "Name": "sonarr", "Image": old_id,
        "ImageName": "demo/app:latest", "Labels": labels("sonarr"),
    })
    fake.start_http()
    live = updater.Checker(engine=updater.DockerEngine(fake.sock_path))
    updater.prepare_socket(sock_path)
    httpd = updater.UnixHTTPServer(sock_path, updater.make_updater_handler(live))
    os.chmod(sock_path, updater.SOCK_MODE)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    mode = os.stat(sock_path).st_mode
    assert pystat.S_ISSOCK(mode)
    assert pystat.S_IMODE(mode) == updater.SOCK_MODE
    assert pystat.S_IMODE(os.stat(td).st_mode) == updater.SOCK_DIR_MODE
    os.environ["UPDATER_SOCKET"] = sock_path

    srv = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(s, "secret", "tv-secret"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{srv.server_port}"
    host = urllib.parse.urlparse(root).netloc
    try:
        names = set()
        body = {}
        hdrs = {}
        for _ in range(50):
            code, body, hdrs = hit(root, "/api/containers", headers=admin)
            names = {it["name"] for it in body.get("items") or []}
            if "sonarr" in names:
                break
            time.sleep(0.05)
        assert code == 200 and body.get("present") is True, body
        assert "sonarr" in names
        sonarr = [it for it in body["items"] if it["name"] == "sonarr"][0]
        assert sonarr["state"] == "available" and "command" not in sonarr
        assert sonarr["message"] == updater.MSG_AVAILABLE
        assert "Access-Control-Allow-Origin" not in hdrs

        code, _, _ = hit(root, "/api/containers", headers=tv)
        assert code == 403
        code, _, _ = hit(root, "/api/containers", headers={**admin, "Origin": "http://192.168.1.40:8080"})
        assert code == 403
        code, _, _ = hit(root, "/api/containers", headers={**admin, "Origin": "null"})
        assert code == 403
        code, _, _ = hit(root, "/api/containers", headers={**admin, "Origin": "file://"})
        assert code == 403
        code, body, _ = hit(root, "/api/containers", headers=admin)
        assert code == 200, body
        code, body, _ = hit(root, "/api/containers", headers={**admin, "Origin": "http://" + host, "Host": host})
        assert code == 200, body
        code, body, _ = hit(root, "/api/containers", headers={**admin, "Origin": "https://" + host, "Host": host})
        assert code == 200, body
        code, _, _ = hit(root, "/api/containers/update", "POST", admin, {"name": "sonarr"})
        assert code == 404
        code, body, _ = hit(root, "/api/updates/status", headers={**tv, "Origin": "null"})
        assert code == 200
        code, body, _ = hit(root, "/api/updates/status", headers=tv)
        assert code == 200
        assert {r["method"] for r in fake.requests} == {"GET"}
    finally:
        srv.shutdown()
        httpd.shutdown()
        fake.stop_http()
        os.environ.pop("UPDATER_SOCKET", None)
        if prev_sock:
            os.environ["UPDATER_SOCKET"] = prev_sock

    # GET /v1/containers returns immediately; overlapping scans are skipped.
    fake_td = tempfile.mkdtemp()
    fake = FakeDocker(os.path.join(fake_td, "docker.sock"))
    fake.add_image(old_id, ["demo/app:latest"], digest="sha256:old")
    fake.remote["demo/app:latest"] = "sha256:old"
    fake.add_container({
        "Id": "aaa111000001" + "b" * 52, "Name": "sonarr", "Image": old_id,
        "ImageName": "demo/app:latest", "Labels": labels("sonarr"),
    })
    fake.start_http()
    engine = updater.DockerEngine(fake.sock_path)
    scans = {"n": 0}
    orig_list = engine.list_containers

    def slow_list():
        scans["n"] += 1
        time.sleep(0.3)
        return orig_list()

    engine.list_containers = slow_list
    live = updater.Checker(engine=engine)
    td = tempfile.mkdtemp()
    sock_path = os.path.join(td, "updater.sock")
    updater.prepare_socket(sock_path)
    httpd = updater.UnixHTTPServer(sock_path, updater.make_updater_handler(live))
    os.chmod(sock_path, updater.SOCK_MODE)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def unix_http(method, path, timeout=2):
        conn = updater.UnixHTTPConnection(sock_path, timeout=timeout)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode() or "{}")
        finally:
            conn.close()

    t0 = time.time()
    code, body = unix_http("GET", "/v1/containers")
    elapsed = time.time() - t0
    assert code == 200 and elapsed < 0.25, elapsed
    assert body.get("checking") is True
    time.sleep(0.5)
    first_scans = scans["n"]
    code, body = unix_http("GET", "/v1/containers")
    assert scans["n"] == first_scans, (scans["n"], first_scans)
    code, body = unix_http("POST", "/v1/update")
    assert code == 405
    httpd.shutdown()
    fake.stop_http()

    # Idle timeout, total deadline, bounded concurrency, oversized body.
    fake_td = tempfile.mkdtemp()
    fake = FakeDocker(os.path.join(fake_td, "docker.sock"))
    fake.start_http()
    live = updater.Checker(engine=updater.DockerEngine(fake.sock_path))
    td = tempfile.mkdtemp()
    sock_path = os.path.join(td, "updater.sock")
    updater.prepare_socket(sock_path)
    httpd = updater.UnixHTTPServer(sock_path, updater.make_updater_handler(live))
    os.chmod(sock_path, updater.SOCK_MODE)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    old_deadline = updater.REQUEST_DEADLINE
    try:
        conn = updater.UnixHTTPConnection(sock_path, timeout=3)
        conn.putrequest("GET", "/v1/containers")
        conn.putheader("Content-Length", "70000")
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 400
        conn.close()

        idle = pysock.socket(pysock.AF_UNIX, pysock.SOCK_STREAM)
        idle.settimeout(updater.REQUEST_READ_TIMEOUT + 3)
        idle.connect(sock_path)
        t0 = time.time()
        try:
            idle.recv(16)
        except Exception:
            pass
        waited = time.time() - t0
        idle.close()
        assert waited <= updater.REQUEST_READ_TIMEOUT + 2, waited

        updater.REQUEST_DEADLINE = 1
        slow = pysock.socket(pysock.AF_UNIX, pysock.SOCK_STREAM)
        slow.settimeout(4)
        slow.connect(sock_path)
        t0 = time.time()
        try:
            slow.sendall(b"GET /v1/containers HTTP/1.1\r\nHost: localhost\r\n")
            time.sleep(0.4)
            slow.sendall(b"X-Pad: ")
            while time.time() - t0 < 3:
                try:
                    slow.sendall(b"a")
                except Exception:
                    break
                time.sleep(0.2)
            try:
                slow.recv(16)
            except Exception:
                pass
        except Exception:
            pass
        waited = time.time() - t0
        slow.close()
        assert waited <= 2.5, waited
        updater.REQUEST_DEADLINE = old_deadline

        held = []
        for _ in range(updater.MAX_CONNECTIONS):
            sck = pysock.socket(pysock.AF_UNIX, pysock.SOCK_STREAM)
            sck.settimeout(2)
            sck.connect(sock_path)
            held.append(sck)
        time.sleep(0.1)
        extra = pysock.socket(pysock.AF_UNIX, pysock.SOCK_STREAM)
        extra.settimeout(1)
        extra.connect(sock_path)
        extra.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
        try:
            got = extra.recv(64)
        except Exception:
            got = b""
        extra.close()
        assert got == b"", got
        for sck in held:
            sck.close()
        assert all(r["method"] == "GET" for r in fake.requests)
    finally:
        updater.REQUEST_DEADLINE = old_deadline
        httpd.shutdown()
        fake.stop_http()

    ui = ui_source()
    assert 'id="containerUpdatesCard"' in ui and "/api/containers" in ui
    assert "/api/updates/status" in ui
    assert "does not change containers" in ui
    assert "the way you normally do" in ui
    assert "Copy command" not in ui and "cu-cmd" not in ui
    assert "UPDATE_PASSWORD" not in ui
    assert "/api/containers/update" not in ui
    readme = open(os.path.join(app.HERE, "README.md"), encoding="utf-8").read()
    compose_yml = open(os.path.join(app.HERE, "docker-compose.yml"), encoding="utf-8").read()
    dockerfile = open(os.path.join(app.HERE, "Dockerfile"), encoding="utf-8").read()
    env_example = open(os.path.join(app.HERE, ".env.example"), encoding="utf-8").read()
    assert "TV_PASSWORD" in readme and "do not give a tv the ui password" in readme.lower()
    assert "29.5" in readme and "XDG_RUNTIME_DIR" in readme
    assert "docker compose up -d" in readme
    assert "UPDATE_PASSWORD" not in readme and "UPDATE_PASSWORD" not in compose_yml
    assert "UPDATE_PASSWORD" not in env_example
    assert "compose folder" not in readme.lower()
    assert "repository" in readme.lower() and "docker-compose.yml" in readme
    assert "quick-start snippet" in readme.lower()
    assert "no Origin header is accepted" in readme
    assert "scheme is ignored" in readme
    assert "already downloaded" not in readme
    assert "command built from the compose labels" not in readme
    assert "orama-updater:/run/orama-updater:ro" in compose_yml
    assert "compose project folder" not in compose_yml
    assert "docker-cli" not in dockerfile and "docker-compose" not in dockerfile
    print("container update tests OK")


container_update_tests()

print("ALL OK")

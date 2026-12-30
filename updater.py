#!/usr/bin/env python3
"""
Opt-in container update check for Orama Server.

The web app never talks to Docker. This process lists compose-labelled
containers and asks the engine whether a tag has moved. It sends only GET
requests. Callers cannot pass images, paths, or flags. The Unix socket is
the only way in.
"""
import http.client
import json
import logging
import os
import socket
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlparse

log = logging.getLogger("orama-updater")

P = "com.docker.compose."
SOCK_DIR_MODE = 0o750
SOCK_MODE = 0o660
DEFAULT_SOCKET = "/run/orama-updater/updater.sock"
DEFAULT_DOCKER = "/var/run/docker.sock"
SCAN_COOLDOWN = 20
REQUEST_READ_TIMEOUT = 10
REQUEST_DEADLINE = 15
MAX_REQUEST_BYTES = 65536
MAX_CONNECTIONS = 8
API_PIN = "1.44"

STATE_LOCK = threading.Lock()

MSG_CURRENT = "Up to date"
MSG_AVAILABLE = "The registry tag points to a different image"
MSG_TAG_DIFFERS = "This container is not running the image currently tagged locally"
MSG_PINNED = "Pinned to an exact image"
MSG_LOCAL = "Locally built image"
MSG_ERROR = "Could not check"
MSG_DOCKER = "Could not reach Docker"


def socket_path():
    return os.environ.get("UPDATER_SOCKET", DEFAULT_SOCKET)


def docker_socket():
    host = os.environ.get("DOCKER_HOST", "")
    if host.startswith("unix://"):
        return host[len("unix://"):]
    return os.environ.get("DOCKER_SOCKET", DEFAULT_DOCKER)


def image_ref(image):
    """'lscr.io/linuxserver/sonarr' -> ('lscr.io/linuxserver/sonarr', 'latest')."""
    if not image or "@" in image:
        return image, None
    last = image.rsplit("/", 1)[-1]
    if ":" in last:
        repo, tag = image.rsplit(":", 1)
        return repo, tag
    return image, "latest"


def pinned_image(image):
    image = image or ""
    if "@" in image or image.startswith("sha256:"):
        return True
    return len(image) == 64 and all(c in "0123456789abcdef" for c in image)


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=60):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock


def _api_tuple(value):
    parts = str(value or "0").split(".")
    nums = []
    for part in parts[:2]:
        try:
            nums.append(int(part))
        except ValueError:
            nums.append(0)
    while len(nums) < 2:
        nums.append(0)
    return tuple(nums)


class DockerEngine:
    def __init__(self, sock=None):
        self.sock = sock or docker_socket()
        self.prefix = ""
        self.api_version = ""

    def negotiate(self):
        if self.api_version:
            return self.api_version
        status, data = self._json("/version", timeout=15, prefixed=False)
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(MSG_DOCKER)
        server = str(data.get("ApiVersion") or API_PIN)
        minimum = str(data.get("MinAPIVersion") or "1.40")
        chosen = API_PIN
        if _api_tuple(chosen) > _api_tuple(server):
            chosen = server
        if _api_tuple(chosen) < _api_tuple(minimum):
            chosen = minimum
        self.api_version = chosen
        self.prefix = "/v" + chosen
        return chosen

    def _path(self, path, prefixed=True):
        if not prefixed:
            return path
        self.negotiate()
        if path.startswith("/v"):
            return path
        return self.prefix + path

    def _json(self, path, timeout=60, prefixed=True):
        conn = UnixHTTPConnection(self.sock, timeout=timeout)
        try:
            conn.request("GET", self._path(path, prefixed=prefixed))
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()
        data = None
        if raw:
            try:
                data = json.loads(raw.decode() or "null")
            except ValueError:
                data = None
        return resp.status, data

    def list_containers(self):
        status, data = self._json("/containers/json?all=true")
        if status != 200 or not isinstance(data, list):
            raise RuntimeError(MSG_DOCKER)
        return data

    def inspect_container(self, cid):
        if not cid:
            return None
        status, data = self._json("/containers/" + quote(str(cid), safe="") + "/json")
        if status != 200 or not isinstance(data, dict):
            return None
        return data

    def inspect_image(self, ref):
        if not ref:
            return None
        status, data = self._json("/images/" + quote(str(ref), safe=":@/") + "/json")
        if status != 200 or not isinstance(data, dict):
            return None
        return data

    def distribution_digest(self, repo, tag):
        path = "/distribution/" + quote(repo, safe="/:") + ":" + quote(tag, safe="") + "/json"
        status, data = self._json(path, timeout=90)
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(MSG_ERROR)
        digest = (data.get("Descriptor") or {}).get("digest")
        if not digest:
            raise RuntimeError(MSG_ERROR)
        return digest


def item_from_container(raw, inspect=None):
    labels = raw.get("Labels") or {}
    names = raw.get("Names") or ["/"]
    name = str(names[0]).lstrip("/")
    image = raw.get("Image") or ""
    image_id = raw.get("ImageID") or ""
    running = (raw.get("State") or "") == "running"
    if inspect:
        cfg = inspect.get("Config") or {}
        labels = cfg.get("Labels") or labels
        image = cfg.get("Image") or image
        image_id = inspect.get("Image") or image_id
        name = str(inspect.get("Name") or name).lstrip("/")
        running = bool((inspect.get("State") or {}).get("Running"))
    return {
        "name": name,
        "id": raw.get("Id") or (inspect or {}).get("Id") or "",
        "image": image,
        "image_id": image_id,
        "running": running,
        "project": labels.get(P + "project", "") or "",
        "service": labels.get(P + "service", "") or "",
        "oneoff": str(labels.get(P + "oneoff", "") or "").lower() in ("true", "1"),
        "state": "unknown",
        "message": "",
    }


def compose_labelled(item):
    return bool(item.get("project") and item.get("service") and not item.get("oneoff"))


class Checker:
    def __init__(self, engine=None):
        self.engine = engine or DockerEngine()
        self.items = []
        self.checked = 0
        self.checking = False
        self.check_error = None
        self._check_lock = threading.Lock()
        self._scan_finished = 0

    def public(self):
        with STATE_LOCK:
            items = [dict(it) for it in self.items]
            checked = self.checked
            checking = self.checking
            error = self.check_error
        items.sort(key=lambda x: (x.get("name") or "").lower())
        out = []
        for it in items:
            out.append({
                "name": it.get("name") or "",
                "image": it.get("image") or "",
                "running": bool(it.get("running")),
                "state": it.get("state") or "unknown",
                "message": it.get("message") or "",
            })
        return {
            "present": True,
            "checked": checked,
            "checking": checking,
            "check_error": error,
            "items": out,
        }

    def request_scan(self, force=False):
        with self._check_lock:
            if self.checking:
                return False
            now = time.time()
            if not force and self._scan_finished and (now - self._scan_finished) < SCAN_COOLDOWN:
                return False
            self.checking = True
        threading.Thread(target=self._refresh_job, daemon=True).start()
        return True

    def refresh(self):
        with self._check_lock:
            self.checking = True
        self._refresh_job()

    def _refresh_job(self):
        try:
            self.check_error = None
            self._refresh()
        except Exception:
            self.check_error = MSG_DOCKER
        finally:
            self.checking = False
            self._scan_finished = time.time()

    def _refresh(self):
        listed = []
        for raw in self.engine.list_containers():
            inspect = None
            labels = raw.get("Labels") or {}
            if labels.get(P + "project") and labels.get(P + "service"):
                inspect = self.engine.inspect_container(raw.get("Id") or "")
            listed.append(item_from_container(raw, inspect))
        managed = [it for it in listed if compose_labelled(it)]
        images = {}
        for it in managed:
            images.setdefault((it["image"], it["image_id"]), []).append(it)
        for (image, image_id), group in images.items():
            state, msg = self._image_state(image, image_id)
            for it in group:
                it["state"], it["message"] = state, msg
        with STATE_LOCK:
            self.items = managed
            self.checked = time.time()

    def _image_state(self, image, image_id):
        try:
            if pinned_image(image):
                return "pinned", MSG_PINNED
            tagged = self.engine.inspect_image(image) if image else None
            tag_id = (tagged or {}).get("Id") if tagged else None
            if tag_id and image_id and tag_id != image_id:
                return "available", MSG_TAG_DIFFERS
            info = self.engine.inspect_image(image_id) or tagged or {}
            digests = [x.split("@", 1)[1] for x in info.get("RepoDigests") or [] if "@" in x]
            if not digests:
                return "local", MSG_LOCAL
            repo, tag = image_ref(image)
            if tag is None:
                return "pinned", MSG_PINNED
            remote = self.engine.distribution_digest(repo, tag)
            if remote and remote not in digests:
                return "available", MSG_AVAILABLE
            return "current", MSG_CURRENT
        except Exception:
            return "error", MSG_ERROR


def prepare_socket(path):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=SOCK_DIR_MODE, exist_ok=True)
    os.chmod(directory, SOCK_DIR_MODE)
    if os.path.lexists(path):
        mode = os.lstat(path).st_mode
        if stat.S_ISSOCK(mode) or stat.S_ISREG(mode):
            os.unlink(path)
        else:
            raise RuntimeError("socket path exists and is not a socket")
    return directory


class UnixHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_UNIX
    daemon_threads = True
    request_queue_size = MAX_CONNECTIONS
    max_workers = MAX_CONNECTIONS

    def __init__(self, *args, **kwargs):
        self._workers = threading.BoundedSemaphore(self.max_workers)
        super().__init__(*args, **kwargs)

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name = "localhost"
        self.server_port = 0

    def server_activate(self):
        self.socket.listen(self.request_queue_size)
        os.chmod(self.server_address, SOCK_MODE)

    def handle_error(self, request, client_address):
        err = sys.exc_info()[1]
        if isinstance(err, (BrokenPipeError, ConnectionResetError, TimeoutError)):
            return
        ThreadingHTTPServer.handle_error(self, request, client_address)

    def process_request(self, request, client_address):
        if not self._workers.acquire(blocking=False):
            try:
                request.close()
            except Exception:
                pass
            return
        thread = threading.Thread(target=self._bounded_thread, args=(request, client_address))
        thread.daemon = self.daemon_threads
        thread.start()

    def _bounded_thread(self, request, client_address):
        timer = threading.Timer(REQUEST_DEADLINE, _close_quietly, args=(request,))
        timer.daemon = True
        timer.start()
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            timer.cancel()
            self.shutdown_request(request)
            self._workers.release()


def _close_quietly(request):
    try:
        request.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass
    try:
        request.close()
    except Exception:
        pass


def make_updater_handler(checker):
    class H(BaseHTTPRequestHandler):
        timeout = REQUEST_READ_TIMEOUT

        def address_string(self):
            addr = self.client_address
            if isinstance(addr, tuple) and addr:
                return str(addr[0])
            return "unix"

        def log_message(self, fmt, *args):
            log.info("%s " + fmt, self.address_string(), *args)

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _reject_body(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except (ValueError, TypeError):
                return True
            if n < 0 or n > MAX_REQUEST_BYTES:
                return True
            if n:
                self.rfile.read(n)
            return False

        def do_GET(self):
            if self._reject_body():
                return self._send(400, {"error": "bad request"})
            path = urlparse(self.path).path
            if path == "/v1/containers":
                checker.request_scan()
                return self._send(200, checker.public())
            if path == "/health":
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            self._reject_body()
            return self._send(405, {"error": "method not allowed"})

        def do_PUT(self):
            return self.do_POST()

        def do_DELETE(self):
            return self.do_POST()

        def do_PATCH(self):
            return self.do_POST()

    return H


def serve(checker=None, path=None):
    path = path or socket_path()
    checker = checker or Checker()
    prepare_socket(path)
    httpd = UnixHTTPServer(path, make_updater_handler(checker))
    log.info("Updater listening on %s", path)
    checker.request_scan(force=True)
    httpd.serve_forever()


def main():
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(message)s",
    )
    serve()


if __name__ == "__main__":
    main()

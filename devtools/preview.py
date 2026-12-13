"""Local preview: serve the working copy's page and fonts, proxy the rest to the portal.
Usage: python3 preview.py STATIC_DIR UPSTREAM [PORT]"""
import sys, urllib.request, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
STATIC = Path(sys.argv[1]).resolve(); UP = sys.argv[2].rstrip("/"); PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 8111
TYPES = {".html": "text/html; charset=utf-8", ".woff2": "font/woff2", ".txt": "text/plain"}

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def _local(self):
        path = self.path.split("?")[0]
        if path in ("/", "/static/index.html"):
            return STATIC / "index.html"
        if path.startswith("/static/fonts/"):
            f = (STATIC / path[len("/static/"):]).resolve()
            if STATIC in f.parents and f.is_file():
                return f
        return None
    def _send(self, code, headers, body):
        self.send_response(code)
        for k, v in headers:
            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def _proxy(self):
        f = self._local() if self.command == "GET" else None
        if f:
            return self._send(200, [("Content-Type", TYPES.get(f.suffix, "application/octet-stream"))], f.read_bytes())
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else None
        hdr = {k: v for k, v in self.headers.items() if k.lower() in ("content-type", "range", "accept")}
        req = urllib.request.Request(UP + self.path, data=data, headers=hdr, method=self.command)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                self._send(r.status, r.getheaders(), r.read())
        except urllib.error.HTTPError as e:
            self._send(e.code, e.headers.items(), e.read())
    do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = _proxy

ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()

"""Profile loading against a fake Trilium share server.  Run: python -m tests.test_profile_source"""

from __future__ import annotations

import base64
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from garmin_coach import profile_source

MD = "# Athlete profile\n\n## Preferences\n- Units: imperial\n"
HTML = ("<h2>Preferences</h2><ul><li>Units: <strong>imperial</strong></li><li>Days: 5</li></ul>"
        "<p>Knee is fine now.</p>")
PAGE = "<!DOCTYPE html><html><head><title>x</title></head><body>rendered</body></html>"
CREDS = "coach:s3cret"


class FakeTrilium(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        routes = {"/share/md?raw": ("text/plain", MD), "/share/html?raw": ("text/html", HTML),
                  "/share/page": ("text/html", PAGE)}
        if self.path == "/share/locked?raw":
            if self.headers.get("Authorization") != "Basic " + base64.b64encode(CREDS.encode()).decode():
                self.send_response(401); self.end_headers(); return
            routes[self.path] = ("text/plain", MD)
        if self.path not in routes:
            self.send_response(404); self.end_headers(); return
        ctype, body = routes[self.path]
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeTrilium)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    tmp = Path(tempfile.mkdtemp())
    secret, fallback = tmp / "athlete_profile", tmp / "fallback.md"
    fallback.write_text("OLD LOCAL PROFILE")

    def load(content):
        profile_source._cache.clear()
        secret.write_text(content)
        return profile_source.load_profile(secret, fallback)

    r = load(f"# comment\n{base}/share/md?raw\n")
    assert r == {"text": MD.strip(), "source": "trilium"}, r

    r = load(f"{base}/share/html?raw")
    print(r["text"])
    assert "## Preferences" in r["text"] and "- Units: **imperial**" in r["text"] and "Knee is fine" in r["text"]

    r = load(f"{base}/share/page")  # forgot ?raw
    assert r["source"] == "local file" and "?raw" in r["warning"], r

    r = load(f"{base}/share/locked?raw")
    assert r["source"] == "local file" and "401" in r["warning"], r
    r = load(f"{base}/share/locked?raw\n{CREDS}\n")
    assert r["source"] == "trilium", r

    r = load("http://127.0.0.1:9/share/x?raw")  # unreachable (e.g. off the tailnet)
    assert r["source"] == "local file" and "127.0.0.1" not in r["warning"], r

    fallback.unlink()
    r = load("http://127.0.0.1:9/share/x?raw")
    assert r["text"] is None and "Ask the user" in r["warning"], r
    srv.shutdown()
    print("\nPROFILE CHECKS PASSED")


if __name__ == "__main__":
    main()

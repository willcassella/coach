"""In-memory fake of the parts of Trilium's ETAPI that the sync uses."""

from __future__ import annotations

import itertools
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TOKEN = "etapi-test-token"
_ids = itertools.count(1)


def nid(prefix="n"):
    return f"{prefix}{next(_ids):06d}"


class Store:
    def __init__(self):
        self.notes: dict[str, dict] = {}
        self.attachments: dict[str, dict] = {}
        self.content_puts: dict[str, int] = {}
        self.writes: list[str] = []
        self.ghosts: set[str] = set()
        self.attachment_reads = 0  # deleted notes that search still returns (stale index)
        self.add("root", "root", None)

    def add(self, note_id, title, parent, content="", ntype="text", mime="text/html", attrs=()):
        self.notes[note_id] = {"noteId": note_id, "title": title, "type": ntype, "mime": mime,
                               "content": content, "parentNoteIds": [parent] if parent else [],
                               "childNoteIds": [], "attributes": []}
        if parent:
            self.notes[parent]["childNoteIds"].append(note_id)
        for kind, name, value in attrs:
            self.attr(note_id, kind, name, value)
        return self.notes[note_id]

    def attr(self, note_id, kind, name, value):
        a = {"attributeId": nid("a"), "noteId": note_id, "type": kind, "name": name, "value": value,
             "isInheritable": False, "position": 10}
        self.notes[note_id]["attributes"].append(a)
        return a

    def ancestors(self, note_id):
        seen, stack = set(), list(self.notes[note_id]["parentNoteIds"])
        while stack:
            p = stack.pop()
            if p not in seen:
                seen.add(p)
                stack += self.notes[p]["parentNoteIds"]
        return seen

    def now(self):
        """Increasing fake timestamps, like Trilium's utcDateModified."""
        self._clock = getattr(self, "_clock", 0) + 1
        return f"2026-01-01 00:00:{self._clock:06d}Z"

    def label(self, n, name):
        return next((a["value"] for a in n["attributes"] if a["type"] == "label" and a["name"] == name), None)

    def search(self, q, ancestor):
        terms = [t.strip() for t in q.split(" and ")]
        out = []
        for n in self.notes.values():
            if ancestor and ancestor != "root" and ancestor not in self.ancestors(n["noteId"]):
                continue
            ok = True
            for t in terms:
                m = re.fullmatch(r'#(\w+)(?:\s*(>=|<=|=)\s*"([^"]*)")?', t)
                if not m:
                    raise ValueError(f"fake search can't parse {t!r}")
                v = self.label(n, m.group(1))
                if v is None:
                    ok = False
                elif m.group(2) == ">=":
                    ok = ok and v >= m.group(3)
                elif m.group(2) == "<=":
                    ok = ok and v <= m.group(3)
                elif m.group(2) == "=":
                    ok = ok and v == m.group(3)
            if ok:
                out.append(self.public(n))
        return out

    def public(self, n):
        return {k: v for k, v in n.items() if k != "content"}


def make_handler(store: Store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body=None, ctype="application/json"):
            raw = b"" if body is None else (body if isinstance(body, bytes) else
                                            (json.dumps(body).encode() if ctype == "application/json" else body.encode()))
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else b""

        def _auth(self):
            if self.headers.get("Authorization") != TOKEN:
                self._send(401, {"message": "bad token"})
                return False
            return True

        def do_GET(self):
            if not self._auth():
                return
            u = urlparse(self.path)
            p, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
            if p == "/etapi/app-info":
                return self._send(200, {"appVersion": "0.104.0-fake"})
            if p == "/etapi/notes":
                return self._send(200, {"results": store.search(q["search"], q.get("ancestorNoteId"))})
            m = re.fullmatch(r"/etapi/notes/(\w+)(/content|/attachments)?", p)
            if m and m.group(1) in store.notes and m.group(1) not in store.ghosts:
                n = store.notes[m.group(1)]
                if m.group(2) == "/content":
                    return self._send(200, n["content"], "text/html")
                if m.group(2) == "/attachments":
                    return self._send(200, [{k: v for k, v in a.items() if k != "content"}
                                            for a in store.attachments.values() if a["ownerId"] == n["noteId"]])
                return self._send(200, store.public(n))
            m = re.fullmatch(r"/etapi/attachments/(\w+)", p)
            if m and m.group(1) in store.attachments:
                return self._send(200, {k: v for k, v in store.attachments[m.group(1)].items() if k != "content"})
            m = re.fullmatch(r"/etapi/attachments/(\w+)/content", p)
            if m and m.group(1) in store.attachments:
                store.attachment_reads += 1
                return self._send(200, store.attachments[m.group(1)]["content"], "application/octet-stream")
            self._send(404, {"message": "not found"})

        def do_POST(self):
            if not self._auth():
                return
            body = json.loads(self._body() or b"{}")
            store.writes.append(f"POST {self.path}")
            if self.path == "/etapi/create-note":
                parent = body["parentNoteId"]
                if parent not in store.notes or parent in store.ghosts:
                    return self._send(400, {"status": 400, "code": "PROPERTY_VALIDATION_ERROR",
                                            "message": f"Validation failed on property 'parentNoteId': Note '{parent}' does not exist."})
                n = store.add(nid(), body["title"], parent, body.get("content", ""), body.get("type", "text"),
                              body.get("mime"))
                # Like Trilium: apply the parent's ~child:template, and an inherited one from above.
                for anc in [parent, *store.ancestors(parent)]:
                    rel = next((a for a in store.notes[anc]["attributes"] if a["type"] == "relation"
                                and a["name"] == "child:template" and (anc == parent or a.get("isInheritable"))), None)
                    if rel:
                        store.attr(n["noteId"], "relation", "template", rel["value"])
                        break
                return self._send(201, {"note": store.public(n), "branch": {"branchId": nid("b")}})
            if self.path == "/etapi/attributes":
                return self._send(201, store.attr(body["noteId"], body["type"], body["name"], body["value"]))
            if self.path == "/etapi/attachments":
                a = {"attachmentId": nid("att"), "ownerId": body["ownerId"], "title": body["title"],
                     "mime": body["mime"], "role": body["role"], "content": b"",
                     "blobId": "empty", "utcDateModified": store.now(), "contentLength": 0}
                store.attachments[a["attachmentId"]] = a
                return self._send(201, {k: v for k, v in a.items() if k != "content"})
            self._send(404)

        def do_PUT(self):
            if not self._auth():
                return
            data = self._body()
            store.writes.append(f"PUT {self.path}")
            m = re.fullmatch(r"/etapi/notes/(\w+)/content", self.path)
            if m:
                store.notes[m.group(1)]["content"] = data.decode()
                store.content_puts[m.group(1)] = store.content_puts.get(m.group(1), 0) + 1
                return self._send(204)
            m = re.fullmatch(r"/etapi/attachments/(\w+)/content", self.path)
            if m:
                store.attachments[m.group(1)].update(content=data, contentLength=len(data), utcDateModified=store.now(),
                                                     blobId=__import__("hashlib").sha1(data).hexdigest()[:20])
                return self._send(204)
            self._send(404)

        def do_PATCH(self):
            if not self._auth():
                return
            body = json.loads(self._body() or b"{}")
            store.writes.append(f"PATCH {self.path}")
            m = re.fullmatch(r"/etapi/notes/(\w+)", self.path)
            if m:
                store.notes[m.group(1)].update(body)
                return self._send(200, store.public(store.notes[m.group(1)]))
            m = re.fullmatch(r"/etapi/attributes/(\w+)", self.path)
            if m:
                for n in store.notes.values():
                    for a in n["attributes"]:
                        if a["attributeId"] == m.group(1):
                            a.update(body)
                            return self._send(200, a)
            self._send(404)

        def do_DELETE(self):
            if not self._auth():
                return
            store.writes.append(f"DELETE {self.path}")
            m = re.fullmatch(r"/etapi/attributes/(\w+)", self.path)
            if m:
                for n in store.notes.values():
                    n["attributes"] = [a for a in n["attributes"] if a["attributeId"] != m.group(1)]
                return self._send(204)
            m = re.fullmatch(r"/etapi/attachments/(\w+)", self.path)
            if m and m.group(1) in store.attachments:
                del store.attachments[m.group(1)]
                return self._send(204)
            self._send(404)
    return H


def serve(store: Store) -> ThreadingHTTPServer:
    import threading
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

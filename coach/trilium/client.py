"""Small Trilium ETAPI client (standard library only).

Trilium ETAPI tokens can read and write the whole database, so scoping is enforced here:
- every write must target a note this client has seen *inside* the configured root
  (the root itself, a search result restricted to the root, or a note it created there);
- `read_only=True` turns every non-GET request into an error.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

log = logging.getLogger(__name__)


class TriliumError(RuntimeError):
    def __init__(self, status: int, method: str, path: str, body: str = ""):
        super().__init__(f"Trilium {method} {path} -> {status}: {body[:300]}")
        self.status = status


class ScopeError(RuntimeError):
    pass


class Trilium:
    def __init__(self, base_url: str, token: str, root_note_id: str, read_only: bool = False,
                 timeout: float = 30):
        self.base = base_url.rstrip("/") + "/etapi"
        self._token = token
        self.root = root_note_id
        self.read_only = read_only
        self.timeout = timeout
        self._in_scope: set[str] = {root_note_id}

    # ------------------------------------------------------------------ transport
    def _call(self, method: str, path: str, *, params: dict | None = None, json_body: Any = None,
              data: bytes | None = None, content_type: str | None = None, raw: bool = False) -> Any:
        if self.read_only and method != "GET":
            raise ScopeError(f"read-only Trilium client refused {method} {path}")
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        headers = {"Authorization": self._token, "Accept": "application/json, */*"}
        if json_body is not None:
            data = json.dumps(json_body).encode()
            content_type = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        for attempt in range(4):
            req = urllib.request.Request(url, method=method, data=data, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read()
                    if raw:
                        return body
                    if not body:
                        return None
                    text = body.decode("utf-8", "replace")
                    if "json" in (resp.headers.get("Content-Type") or ""):
                        return json.loads(text)
                    return text
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                if e.code >= 500 and attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                if e.code == 401:
                    detail = "ETAPI token rejected - check the token file. " + detail
                raise TriliumError(e.code, method, path, detail) from None
            except urllib.error.URLError as e:
                if attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise TriliumError(0, method, path, f"cannot reach Trilium: {e.reason}") from None

    def _require_scope(self, note_id: str) -> None:
        if note_id not in self._in_scope:
            raise ScopeError(f"refusing to modify note {note_id}: not known to be inside root {self.root}")

    def _mark(self, notes: list[dict]) -> list[dict]:
        for n in notes:
            self._in_scope.add(n["noteId"])
        return notes

    # ------------------------------------------------------------------ reads
    def app_info(self) -> dict:
        return self._call("GET", "/app-info")

    def note(self, note_id: str) -> dict:
        return self._call("GET", f"/notes/{note_id}")

    def content(self, note_id: str) -> str:
        out = self._call("GET", f"/notes/{note_id}/content")
        return out if isinstance(out, str) else json.dumps(out)

    def search(self, query: str, limit: int = 1000, ancestor: str | None = None,
               sample: bool = False) -> list[dict]:
        """Search restricted to the root's subtree (or `ancestor`, which must be inside it).
        Raises if the result count reaches `limit`, unless `sample` (a deliberately partial look)."""
        res = self._call("GET", "/notes", params={
            "search": query, "ancestorNoteId": ancestor or self.root, "limit": limit,
            "fastSearch": "false", "includeArchivedNotes": "true"})
        results = (res or {}).get("results", [])
        if len(results) >= limit and not sample:
            # Trilium silently truncates at `limit`; acting on partial results would create duplicates.
            raise TriliumError(0, "GET", "/notes", f"search returned {len(results)} results (the limit) for "
                               f"{query!r}; refusing to continue with possibly truncated results")
        return self._mark(results)

    def search_elsewhere(self, query: str, ancestor: str, limit: int = 1000) -> list[dict]:
        """Search outside the root (e.g. a templates folder). Results are read-only: they are
        NOT added to the writable scope."""
        res = self._call("GET", "/notes", params={
            "search": query, "ancestorNoteId": ancestor, "limit": limit, "fastSearch": "false"})
        return (res or {}).get("results", [])

    def attachments(self, note_id: str) -> list[dict]:
        return self._call("GET", f"/notes/{note_id}/attachments") or []

    def attachment(self, attachment_id: str) -> dict | None:
        """An attachment's details (ownerId, title, mime, ...), or None if it doesn't exist."""
        try:
            return self._call("GET", f"/attachments/{attachment_id}")
        except TriliumError as e:
            if e.status == 404:
                return None
            raise

    def attachment_content(self, attachment_id: str) -> bytes:
        return self._call("GET", f"/attachments/{attachment_id}/content", raw=True)

    def children(self, note_id: str) -> list[dict]:
        self._require_scope(note_id)
        n = self.note(note_id)
        kids = [self.note(cid) for cid in n.get("childNoteIds", [])]
        return self._mark(kids)

    # ------------------------------------------------------------------ writes (scoped)
    def create_note(self, parent_id: str, title: str, content: str, note_type: str = "text",
                    mime: str | None = None, position: int | None = None) -> dict:
        self._require_scope(parent_id)
        body = {"parentNoteId": parent_id, "title": title, "type": note_type, "content": content}
        if mime:
            body["mime"] = mime
        if position is not None:
            body["notePosition"] = position
        res = self._call("POST", "/create-note", json_body=body)
        note = res["note"]
        self._in_scope.add(note["noteId"])
        return note

    def set_title(self, note_id: str, title: str) -> None:
        self._require_scope(note_id)
        self._call("PATCH", f"/notes/{note_id}", json_body={"title": title})

    def set_content(self, note_id: str, content: str) -> None:
        self._require_scope(note_id)
        self._call("PUT", f"/notes/{note_id}/content", data=content.encode(), content_type="text/plain")

    def add_attribute(self, note_id: str, kind: str, name: str, value: str, inheritable: bool = False) -> dict:
        self._require_scope(note_id)
        return self._call("POST", "/attributes", json_body={
            "noteId": note_id, "type": kind, "name": name, "value": value, "isInheritable": inheritable})

    def set_attribute_value(self, note_id: str, attribute_id: str, value: str) -> None:
        self._require_scope(note_id)
        self._call("PATCH", f"/attributes/{attribute_id}", json_body={"value": value})

    def delete_attribute(self, note_id: str, attribute_id: str) -> None:
        self._require_scope(note_id)
        self._call("DELETE", f"/attributes/{attribute_id}")

    def delete_attachment(self, note_id: str, attachment_id: str) -> None:
        self._require_scope(note_id)
        self._call("DELETE", f"/attachments/{attachment_id}")

    def put_attachment(self, note_id: str, title: str, mime: str, content: bytes,
                       attachment_id: str | None = None) -> dict:
        """Create an attachment on a note, or with `attachment_id` replace that attachment's content in
        place (its ID and title stay the same). Two-step upload per the ETAPI docs."""
        self._require_scope(note_id)
        if attachment_id is None:
            att = self._call("POST", "/attachments", json_body={
                "ownerId": note_id, "role": "file", "mime": mime, "title": title, "content": ""})
        else:
            att = {"attachmentId": attachment_id, "ownerId": note_id, "title": title, "mime": mime}
        self._call("PUT", f"/attachments/{att['attachmentId']}/content", data=content,
                   content_type="application/octet-stream")
        return att


def attachment_href(note_id: str, attachment_id: str) -> str:
    """Trilium's internal link to an attachment (what the editor inserts for attachment links)."""
    return f"#root/{note_id}?viewMode=attachments&attachmentId={attachment_id}"


def label_values(note: dict, name: str) -> list[str]:
    """All values of an own (possibly multi-valued) label."""
    return [a.get("value", "") for a in note.get("attributes", [])
            if a.get("type") == "label" and a.get("name") == name
            and a.get("noteId", note.get("noteId")) == note.get("noteId")]


def own_relations(note: dict, name: str) -> list[dict]:
    return [a for a in note.get("attributes", []) if a.get("type") == "relation" and a.get("name") == name
            and a.get("noteId", note.get("noteId")) == note.get("noteId")]


def labels(note: dict) -> dict[str, dict]:
    """Own labels of a note keyed by name (first occurrence)."""
    out: dict[str, dict] = {}
    for a in note.get("attributes", []):
        if a.get("type") == "label" and a.get("noteId", note.get("noteId")) == note.get("noteId"):
            out.setdefault(a["name"], a)
    return out

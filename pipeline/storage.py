"""Blob storage: images, email bodies, Brox AI reports and attachments.

`LocalBlobStore` is for development and tests. `SupabaseBlobStore` talks to Supabase Storage's REST API
(private bucket + signed URLs). Check endpoint details against the current Supabase Storage docs before
production use.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Protocol


class BlobStore(Protocol):
    def put(self, path: str, data: bytes, content_type: str = "application/octet-stream") -> str: ...
    def get(self, path: str) -> bytes: ...
    def exists(self, path: str) -> bool: ...
    def signed_url(self, path: str, ttl_seconds: int) -> str: ...


def _clean(path: str) -> str:
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    if not parts:
        raise ValueError("empty storage path")
    return "/".join(parts)


class LocalBlobStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _full(self, path: str) -> Path:
        return self.root / _clean(path)

    def put(self, path: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        full = self._full(path)
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(data)
        return _clean(path)

    def get(self, path: str) -> bytes:
        return self._full(path).read_bytes()

    def exists(self, path: str) -> bool:
        return self._full(path).exists()

    def signed_url(self, path: str, ttl_seconds: int) -> str:
        return self._full(path).resolve().as_uri()


class SupabaseBlobStore:
    """Minimal Supabase Storage client (service key, server-side only)."""

    def __init__(self, url: str, service_key: str, bucket: str, timeout: float = 30.0):
        self.base = url.rstrip("/") + "/storage/v1"
        self.key = service_key
        self.bucket = bucket
        self.timeout = timeout

    def _req(self, method: str, endpoint: str, data: bytes | None = None, headers: dict | None = None):
        h = {"Authorization": f"Bearer {self.key}", "apikey": self.key}
        h.update(headers or {})
        req = urllib.request.Request(self.base + endpoint, data=data, method=method, headers=h)
        return urllib.request.urlopen(req, timeout=self.timeout)

    def _obj(self, path: str) -> str:
        return f"/object/{self.bucket}/{urllib.parse.quote(_clean(path))}"

    def put(self, path: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        self._req("POST", self._obj(path), data, {"Content-Type": content_type, "x-upsert": "true"}).close()
        return _clean(path)

    def get(self, path: str) -> bytes:
        with self._req("GET", self._obj(path)) as resp:
            return resp.read()

    def exists(self, path: str) -> bool:
        try:
            self._req("HEAD", self._obj(path)).close()
            return True
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):
                return False
            raise

    def signed_url(self, path: str, ttl_seconds: int) -> str:
        body = json.dumps({"expiresIn": int(ttl_seconds)}).encode()
        endpoint = f"/object/sign/{self.bucket}/{urllib.parse.quote(_clean(path))}"
        with self._req("POST", endpoint, body, {"Content-Type": "application/json"}) as resp:
            signed = json.loads(resp.read())["signedURL"]
        return self.base + signed if signed.startswith("/") else signed

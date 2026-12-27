#!/usr/bin/env python3
"""Minimal GHCR OCI pack cache client modeled on projectsolstice/mercury.

Stores coarse-grained build archives (zstd-compressed tarballs) as chunked OCI
manifests in a container registry (typically ghcr.io/<owner>/pad-go-build-cache)
so public CI builds bypass GitHub Actions' 10 GiB cache limit.

Pure Python stdlib (no external packages required). Cross-host redirects
(e.g. GHCR -> blob storage) automatically strip the Authorization header.

Environment:
  CACHE_REPO      registry/repository, e.g. ghcr.io/siddhj2206/pad-go-build-cache
  REGISTRY_USER   optional registry username (defaults to "token")
  REGISTRY_TOKEN  optional registry token (required when CACHE_PUSH=1)
  CACHE_PUSH      "1" to permit writes; anything else enforces read-only mode
  CACHE_CHUNK_MB  OCI layer chunk size in MiB (default: 512)
  CACHE_WORKERS   parallel chunk upload/download threads (default: 4)
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import http.client
import json
import os
import re
import ssl
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

PACK_MEDIA_TYPE = "application/vnd.padgo.build-pack.v1.tar+zstd"
PACK_ARTIFACT_TYPE = "application/vnd.padgo.build-pack.v1"
INDEX_MEDIA_TYPE = "application/vnd.padgo.cache-index.v1+json"
INDEX_ARTIFACT_TYPE = "application/vnd.padgo.cache-index.v1"
CONFIG_MEDIA_TYPE = "application/vnd.oci.empty.v1+json"
MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"
EMPTY_CONFIG = b"{}"
EMPTY_CONFIG_DIGEST = "sha256:" + hashlib.sha256(EMPTY_CONFIG).hexdigest()
IO_CHUNK = 4 * 1024 * 1024
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
RETRY_STATUSES = {429, 500, 502, 503, 504}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha256_range(path: Path, offset: int, length: int) -> str:
    h = hashlib.sha256()
    remaining = length
    with path.open("rb") as f:
        f.seek(offset)
        while remaining > 0:
            buf = f.read(min(IO_CHUNK, remaining))
            if not buf:
                raise IOError(f"unexpected EOF reading {path} at offset {offset}")
            h.update(buf)
            remaining -= len(buf)
    return "sha256:" + h.hexdigest()


class RegistryError(RuntimeError):
    """Raised on unrecoverable OCI registry errors."""


class DigestMismatchError(RegistryError):
    """Raised on transient truncated/corrupt blob download (safe to retry)."""


class _Response:
    def __init__(self, status: int, headers: dict[str, str], body: bytes):
        self.status = status
        self.headers = headers
        self.body = body


class Registry:
    """Minimal OCI Distribution v2 client using Python stdlib http.client."""

    def __init__(
        self,
        repo: str,
        user: str | None = None,
        token: str | None = None,
        push: bool = False,
        timeout: int = 300,
    ):
        if "/" not in repo:
            raise ValueError(f"CACHE_REPO must be host/name, got {repo!r}")
        host, _, name = repo.partition("/")
        name = name.lower()
        self.host = host
        self.name = name
        self.scheme = "http" if host.startswith(("localhost", "127.0.0.1")) else "https"
        self.user = user or "token"
        self.secret = token or ""
        self.push = bool(push)
        self.scope = f"repository:{name}:pull,push" if self.push else f"repository:{name}:pull"
        self.timeout = timeout
        self._bearer: str | None = None
        self._auth_lock = threading.Lock()
        self._known_blobs: set[str] = set()
        self._blob_lock = threading.Lock()
        self._ssl_ctx = ssl.create_default_context() if self.scheme == "https" else None

    def _base_url(self, path: str) -> str:
        return f"{self.scheme}://{self.host}/v2/{self.name}/{path}"

    def _open_conn(self, parsed: urllib.parse.SplitResult) -> http.client.HTTPConnection:
        if parsed.scheme == "https":
            return http.client.HTTPSConnection(
                parsed.hostname,
                parsed.port or 443,
                timeout=self.timeout,
                context=self._ssl_ctx,
            )
        return http.client.HTTPConnection(
            parsed.hostname,
            parsed.port or 80,
            timeout=self.timeout,
        )

    def _authenticate(self, challenge: str) -> None:
        params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        realm = params.get("realm")
        if not realm:
            raise RegistryError(f"unsupported WWW-Authenticate challenge: {challenge!r}")
        query = {"scope": self.scope}
        if "service" in params:
            query["service"] = params["service"]
        sep = "&" if "?" in realm else "?"
        auth_url = f"{realm}{sep}{urllib.parse.urlencode(query)}"
        headers = {}
        if self.secret:
            raw = f"{self.user}:{self.secret}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        resp = self._single_request("GET", auth_url, headers=headers, allow_auth=False)
        if resp.status != 200:
            raise RegistryError(f"token auth failed with HTTP {resp.status}")
        payload = json.loads(resp.body)
        token = payload.get("token") or payload.get("access_token")
        if not token:
            raise RegistryError("token auth response contained no token")
        self._bearer = token

    def _single_request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        stream_path: Path | None = None,
        stream_offset: int = 0,
        stream_length: int | None = None,
        dest_path: Path | None = None,
        expected_digest: str | None = None,
        allow_auth: bool = True,
    ) -> _Response:
        current_url = url
        origin_netloc = urllib.parse.urlsplit(url).netloc
        req_headers = dict(headers or {})
        if allow_auth and self._bearer:
            req_headers["Authorization"] = f"Bearer {self._bearer}"

        for _ in range(6):
            parsed = urllib.parse.urlsplit(current_url)
            target = parsed.path or "/"
            if parsed.query:
                target += "?" + parsed.query
            # Strip Authorization whenever redirected to a different host.
            if parsed.netloc != origin_netloc:
                req_headers = {
                    k: v for k, v in req_headers.items() if k.lower() != "authorization"
                }

            conn = self._open_conn(parsed)
            try:
                if stream_path is not None and stream_length is not None:
                    req_headers["Content-Length"] = str(stream_length)
                    conn.putrequest(method, target)
                    for k, v in req_headers.items():
                        conn.putheader(k, v)
                    conn.endheaders()
                    remaining = stream_length
                    with stream_path.open("rb") as f:
                        f.seek(stream_offset)
                        while remaining > 0:
                            buf = f.read(min(IO_CHUNK, remaining))
                            if not buf:
                                raise IOError(f"short read from {stream_path}")
                            conn.send(buf)
                            remaining -= len(buf)
                else:
                    if body is not None:
                        req_headers["Content-Length"] = str(len(body))
                    conn.request(method, target, body=body, headers=req_headers)

                raw_resp = conn.getresponse()
                resp_headers = {k.lower(): v for k, v in raw_resp.getheaders()}
                status = raw_resp.status
                if status in REDIRECT_STATUSES and "location" in resp_headers:
                    raw_resp.read()
                    current_url = urllib.parse.urljoin(current_url, resp_headers["location"])
                    continue

                if dest_path is not None and status == 200:
                    h = hashlib.sha256()
                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
                    with tmp_path.open("wb") as out:
                        while True:
                            chunk = raw_resp.read(IO_CHUNK)
                            if not chunk:
                                break
                            h.update(chunk)
                            out.write(chunk)
                    actual = "sha256:" + h.hexdigest()
                    if expected_digest and actual != expected_digest:
                        tmp_path.unlink(missing_ok=True)
                        raise DigestMismatchError(
                            f"digest mismatch for {expected_digest}: got {actual}"
                        )
                    os.replace(tmp_path, dest_path)
                    return _Response(status, resp_headers, b"")

                data = raw_resp.read()
                if expected_digest and status == 200:
                    actual = _sha256_bytes(data)
                    if actual != expected_digest:
                        raise DigestMismatchError(
                            f"digest mismatch for {expected_digest}: got {actual}"
                        )
                return _Response(status, resp_headers, data)
            finally:
                conn.close()
        raise RegistryError(f"{method} {url}: too many redirects")

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        ok: tuple[int, ...] = (200,),
        stream_path: Path | None = None,
        stream_offset: int = 0,
        stream_length: int | None = None,
        dest_path: Path | None = None,
        expected_digest: str | None = None,
    ) -> _Response:
        if method in {"POST", "PUT", "PATCH", "DELETE"} and not self.push:
            raise RegistryError("refusing write in read-only mode (set CACHE_PUSH=1)")

        last_err: Exception | None = None
        for attempt in range(5):
            try:
                resp = self._single_request(
                    method,
                    url,
                    headers=headers,
                    body=body,
                    stream_path=stream_path,
                    stream_offset=stream_offset,
                    stream_length=stream_length,
                    dest_path=dest_path,
                    expected_digest=expected_digest,
                )
            except (OSError, http.client.HTTPException, TimeoutError, DigestMismatchError) as exc:
                last_err = exc
                if attempt < 4:
                    print(
                        f"retrying {method} {url} after {type(exc).__name__}: {exc} (attempt {attempt + 1}/5)",
                        file=sys.stderr,
                        flush=True,
                    )
                    time.sleep(2**attempt)
                    continue
                raise RegistryError(f"{method} {url}: {exc}") from exc

            if resp.status == 401 and attempt < 2:
                challenge = resp.headers.get("www-authenticate", "")
                if not challenge:
                    raise RegistryError(f"{method} {url}: HTTP 401 without challenge")
                with self._auth_lock:
                    self._authenticate(challenge)
                continue

            if resp.status in ok:
                return resp

            if resp.status in RETRY_STATUSES and attempt < 4:
                retry_after = resp.headers.get("retry-after")
                delay = int(retry_after) if (retry_after and retry_after.isdigit()) else 2**attempt
                time.sleep(min(delay, 60))
                continue

            detail = resp.body[:200].decode(errors="replace")
            raise RegistryError(f"{method} {url}: HTTP {resp.status}: {detail}")

        raise RegistryError(f"{method} {url}: retries exhausted ({last_err})")

    def list_tags(self) -> list[str]:
        tags: set[str] = set()
        url: str | None = self._base_url("tags/list?n=1000")
        while url:
            resp = self.request("GET", url, ok=(200, 404))
            if resp.status == 404:
                break
            payload = json.loads(resp.body)
            tags.update(t for t in (payload.get("tags") or []) if TAG_RE.match(t))
            link = resp.headers.get("link", "")
            m = re.search(r'<([^>]+)>;\s*rel="next"', link)
            url = urllib.parse.urljoin(url, m.group(1)) if m else None
        return sorted(tags)

    def get_manifest(self, tag: str) -> dict | None:
        _check_tag(tag)
        resp = self.request(
            "GET",
            self._base_url(f"manifests/{tag}"),
            headers={"Accept": MANIFEST_MEDIA_TYPE},
            ok=(200, 404),
        )
        if resp.status == 404:
            return None
        return json.loads(resp.body)

    def exists(self, tag: str) -> bool:
        _check_tag(tag)
        resp = self.request(
            "HEAD",
            self._base_url(f"manifests/{tag}"),
            headers={"Accept": MANIFEST_MEDIA_TYPE},
            ok=(200, 404),
        )
        return resp.status == 200

    def blob_exists(self, digest: str) -> bool:
        with self._blob_lock:
            if digest in self._known_blobs:
                return True
        resp = self.request("HEAD", self._base_url(f"blobs/{digest}"), ok=(200, 404))
        if resp.status == 200:
            with self._blob_lock:
                self._known_blobs.add(digest)
            return True
        return False

    def upload_blob_bytes(self, data: bytes) -> str:
        digest = _sha256_bytes(data)
        if self.blob_exists(digest):
            return digest
        start = self.request("POST", self._base_url("blobs/uploads/"), body=b"", ok=(202,))
        location = urllib.parse.urljoin(self._base_url(""), start.headers["location"])
        sep = "&" if "?" in location else "?"
        target = f"{location}{sep}digest={urllib.parse.quote(digest)}"
        self.request(
            "PUT",
            target,
            body=data,
            headers={"Content-Type": "application/octet-stream"},
            ok=(201,),
        )
        with self._blob_lock:
            self._known_blobs.add(digest)
        return digest

    def upload_blob_range(self, path: Path, offset: int, length: int, digest: str) -> None:
        if self.blob_exists(digest):
            return
        start = self.request("POST", self._base_url("blobs/uploads/"), body=b"", ok=(202,))
        location = urllib.parse.urljoin(self._base_url(""), start.headers["location"])
        sep = "&" if "?" in location else "?"
        target = f"{location}{sep}digest={urllib.parse.quote(digest)}"
        self.request(
            "PUT",
            target,
            headers={"Content-Type": "application/octet-stream"},
            stream_path=path,
            stream_offset=offset,
            stream_length=length,
            ok=(201,),
        )
        with self._blob_lock:
            self._known_blobs.add(digest)

    def put_manifest(self, tag: str, manifest: dict) -> None:
        _check_tag(tag)
        data = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        self.request(
            "PUT",
            self._base_url(f"manifests/{tag}"),
            body=data,
            headers={"Content-Type": MANIFEST_MEDIA_TYPE},
            ok=(201,),
        )

    def download_blob_bytes(self, digest: str) -> bytes:
        resp = self.request(
            "GET",
            self._base_url(f"blobs/{digest}"),
            ok=(200,),
            expected_digest=digest,
        )
        return resp.body

    def download_blob_file(self, digest: str, dest: Path) -> None:
        self.request(
            "GET",
            self._base_url(f"blobs/{digest}"),
            ok=(200,),
            dest_path=dest,
            expected_digest=digest,
        )


def _check_tag(tag: str) -> None:
    if not TAG_RE.match(tag):
        raise ValueError(f"invalid OCI tag: {tag!r}")


def push_pack(
    reg: Registry,
    tag: str,
    file_path: Path,
    *,
    chunk_bytes: int = 512 * 1024 * 1024,
    workers: int = 4,
    annotations: dict[str, str] | None = None,
) -> dict:
    if not file_path.is_file():
        raise FileNotFoundError(file_path)
    total = file_path.stat().st_size
    if total == 0:
        raise ValueError(f"refusing to push empty archive: {file_path}")
    cfg_digest = reg.upload_blob_bytes(EMPTY_CONFIG)
    slices: list[tuple[int, int, int]] = []
    offset = 0
    idx = 0
    while offset < total:
        length = min(chunk_bytes, total - offset)
        slices.append((idx, offset, length))
        offset += length
        idx += 1

    layers: list[dict] = [None] * len(slices)  # type: ignore[list-item]

    def _upload_one(item: tuple[int, int, int]) -> tuple[int, dict]:
        i, off, length = item
        digest = _sha256_range(file_path, off, length)
        reg.upload_blob_range(file_path, off, length, digest)
        return i, {
            "mediaType": PACK_MEDIA_TYPE,
            "digest": digest,
            "size": length,
            "annotations": {"io.padgo.part.index": str(i)},
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(slices)))) as pool:
        for i, layer in pool.map(_upload_one, slices):
            layers[i] = layer

    manifest: dict = {
        "schemaVersion": 2,
        "mediaType": MANIFEST_MEDIA_TYPE,
        "artifactType": PACK_ARTIFACT_TYPE,
        "config": {
            "mediaType": CONFIG_MEDIA_TYPE,
            "digest": cfg_digest,
            "size": len(EMPTY_CONFIG),
        },
        "layers": layers,
        "annotations": {
            "io.padgo.total.size": str(total),
            "io.padgo.part.count": str(len(layers)),
            "io.padgo.filename": file_path.name,
            **(annotations or {}),
        },
    }
    reg.put_manifest(tag, manifest)
    return manifest


def push_stream_pack(
    reg: Registry,
    tag: str,
    in_stream,
    *,
    chunk_bytes: int = 512 * 1024 * 1024,
    workers: int = 3,
    temp_dir: Path | None = None,
    annotations: dict[str, str] | None = None,
    commit_manifest: bool = True,
) -> dict:
    """Read a stream into bounded temp chunks and upload them concurrently.

    Keeps at most ``workers`` chunk files on disk (default 3 x 512 MiB <= 1.5 GiB)
    while overlapping compression/stdin reads with GHCR uploads. When
    ``commit_manifest=False``, the manifest dict is returned without calling
    ``put_manifest`` so callers in a shell pipeline can verify upstream exit
    status before making the tag visible.
    """
    _check_tag(tag)
    if not reg.push:
        raise RegistryError("push_stream_pack requires CACHE_PUSH=1")
    cfg_digest = reg.upload_blob_bytes(EMPTY_CONFIG)
    max_workers = max(1, int(workers))
    parent_dir = str(temp_dir) if temp_dir is not None else None
    layers_by_idx: dict[int, dict] = {}
    total = 0

    def _upload_part(idx: int, part_path: Path, length: int, digest: str) -> tuple[int, dict]:
        try:
            reg.upload_blob_range(part_path, 0, length, digest)
        finally:
            part_path.unlink(missing_ok=True)
        return idx, {
            "mediaType": PACK_MEDIA_TYPE,
            "digest": digest,
            "size": length,
            "annotations": {"io.padgo.part.index": str(idx)},
        }

    with tempfile.TemporaryDirectory(prefix=".padgo-push-", dir=parent_dir) as td:
        tmp_path = Path(td)
        inflight: set[concurrent.futures.Future[tuple[int, dict]]] = set()
        idx = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            while True:
                # Bound temp disk to <= max_workers chunks before creating the next file.
                while len(inflight) >= max_workers:
                    done, inflight = concurrent.futures.wait(
                        inflight, return_when=concurrent.futures.FIRST_COMPLETED
                    )
                    for fut in done:
                        part_i, layer = fut.result()
                        layers_by_idx[part_i] = layer

                part_path = tmp_path / f"part-{idx:04d}"
                h = hashlib.sha256()
                part_size = 0
                with part_path.open("wb") as out:
                    remaining = chunk_bytes
                    while remaining > 0:
                        buf = in_stream.read(min(IO_CHUNK, remaining))
                        if not buf:
                            break
                        out.write(buf)
                        h.update(buf)
                        n = len(buf)
                        part_size += n
                        remaining -= n
                if part_size == 0:
                    part_path.unlink(missing_ok=True)
                    break
                total += part_size
                digest = "sha256:" + h.hexdigest()
                inflight.add(pool.submit(_upload_part, idx, part_path, part_size, digest))
                idx += 1

            for fut in concurrent.futures.as_completed(inflight):
                part_i, layer = fut.result()
                layers_by_idx[part_i] = layer

    if total == 0:
        raise ValueError(f"refusing to push empty stream for tag: {tag}")
    layers = [layers_by_idx[i] for i in range(len(layers_by_idx))]
    manifest: dict = {
        "schemaVersion": 2,
        "mediaType": MANIFEST_MEDIA_TYPE,
        "artifactType": PACK_ARTIFACT_TYPE,
        "config": {
            "mediaType": CONFIG_MEDIA_TYPE,
            "digest": cfg_digest,
            "size": len(EMPTY_CONFIG),
        },
        "layers": layers,
        "annotations": {
            "io.padgo.total.size": str(total),
            "io.padgo.part.count": str(len(layers)),
            "io.padgo.filename": f"{tag}.tar.zst",
            **(annotations or {}),
        },
    }
    if commit_manifest:
        reg.put_manifest(tag, manifest)
    return manifest


def pull_pack(reg: Registry, tag: str, dest_path: Path, *, workers: int = 4) -> int:
    manifest = reg.get_manifest(tag)
    if manifest is None:
        raise RegistryError(f"pack tag not found: {tag}")
    layers = manifest.get("layers") or []
    if not layers:
        raise RegistryError(f"pack tag has no layers: {tag}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".padgo-pull-", dir=dest_path.parent) as td:
        tmp_dir = Path(td)
        part_paths = [tmp_dir / f"part-{i:04d}" for i in range(len(layers))]

        def _download_one(i: int) -> None:
            layer = layers[i]
            reg.download_blob_file(layer["digest"], part_paths[i])

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, min(workers, len(layers)))
        ) as pool:
            list(pool.map(_download_one, range(len(layers))))

        assembled = tmp_dir / "assembled.tar.zst"
        written = 0
        with assembled.open("wb") as out:
            for part in part_paths:
                with part.open("rb") as inp:
                    while True:
                        buf = inp.read(IO_CHUNK)
                        if not buf:
                            break
                        out.write(buf)
                        written += len(buf)
                part.unlink(missing_ok=True)
        expected = int((manifest.get("annotations") or {}).get("io.padgo.total.size", written))
        if written != expected:
            raise RegistryError(f"assembled size mismatch for {tag}: {written} != {expected}")
        os.replace(assembled, dest_path)
    return written


MAX_RAM_LAYER_BYTES = 1024 * 1024 * 1024


def pull_stream_pack(
    reg: Registry,
    tag: str,
    out_stream,
    *,
    temp_dir: Path | None = None,
    prefetch: int = 3,
    in_memory: bool = True,
) -> int:
    """Download and verify layers sequentially with a bounded prefetch window.

    When ``in_memory=True`` (default), layers up to 1 GiB are downloaded,
    SHA-256 verified, and streamed directly from RAM (<=1.5 GiB for 3 x 512 MiB
    chunks, well within the runner's ~14 GiB free RAM before Ninja starts),
    eliminating double SSD write/read I/O on the temp filesystem. Oversized
    layers or ``in_memory=False`` automatically fall back to ``temp_dir``.
    """
    manifest = reg.get_manifest(tag)
    if manifest is None:
        raise RegistryError(f"pack tag not found: {tag}")
    layers = manifest.get("layers") or []
    if not layers:
        raise RegistryError(f"pack tag has no layers: {tag}")

    window = max(1, min(int(prefetch), len(layers)))
    written = 0
    parent_dir = str(temp_dir) if temp_dir is not None else None
    with tempfile.TemporaryDirectory(prefix=".padgo-stream-", dir=parent_dir) as td:
        tmp_root = Path(td)

        def _fetch(i: int) -> bytes | Path:
            layer = layers[i]
            size_hint = int(layer.get("size") or 0)
            if in_memory and (0 < size_hint <= MAX_RAM_LAYER_BYTES):
                return reg.download_blob_bytes(layer["digest"])
            dest = tmp_root / f"part-{i:04d}"
            reg.download_blob_file(layer["digest"], dest)
            return dest

        with concurrent.futures.ThreadPoolExecutor(max_workers=window) as pool:
            inflight: dict[int, concurrent.futures.Future[bytes | Path]] = {}
            next_submit = 0
            while next_submit < window:
                inflight[next_submit] = pool.submit(_fetch, next_submit)
                next_submit += 1
            for i in range(len(layers)):
                item = inflight.pop(i).result()
                if next_submit < len(layers):
                    inflight[next_submit] = pool.submit(_fetch, next_submit)
                    next_submit += 1
                if isinstance(item, bytes):
                    view = memoryview(item)
                    pos = 0
                    total_len = len(view)
                    while pos < total_len:
                        end = min(pos + IO_CHUNK, total_len)
                        out_stream.write(view[pos:end])
                        pos = end
                    written += total_len
                    out_stream.flush()
                    del view, item
                else:
                    try:
                        with item.open("rb") as inp:
                            while True:
                                buf = inp.read(IO_CHUNK)
                                if not buf:
                                    break
                                out_stream.write(buf)
                                written += len(buf)
                        out_stream.flush()
                    finally:
                        item.unlink(missing_ok=True)

    expected = int((manifest.get("annotations") or {}).get("io.padgo.total.size", written))
    if written != expected:
        raise RegistryError(f"streamed size mismatch for {tag}: {written} != {expected}")
    return written


def get_index(reg: Registry, tag: str) -> dict:
    manifest = reg.get_manifest(tag)
    if manifest is None:
        return {"packs": []}
    layers = manifest.get("layers") or []
    if not layers:
        return {"packs": []}
    data = reg.download_blob_bytes(layers[0]["digest"])
    parsed = json.loads(data)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("packs"), list):
        raise RegistryError(f"invalid cache index payload in {tag}")
    return parsed


def put_index(reg: Registry, tag: str, index_data: dict) -> dict:
    if not isinstance(index_data.get("packs"), list):
        raise ValueError("index must contain a 'packs' list")
    cfg_digest = reg.upload_blob_bytes(EMPTY_CONFIG)
    payload = json.dumps(index_data, sort_keys=True, indent=2).encode()
    layer_digest = reg.upload_blob_bytes(payload)
    manifest = {
        "schemaVersion": 2,
        "mediaType": MANIFEST_MEDIA_TYPE,
        "artifactType": INDEX_ARTIFACT_TYPE,
        "config": {
            "mediaType": CONFIG_MEDIA_TYPE,
            "digest": cfg_digest,
            "size": len(EMPTY_CONFIG),
        },
        "layers": [
            {
                "mediaType": INDEX_MEDIA_TYPE,
                "digest": layer_digest,
                "size": len(payload),
            }
        ],
    }
    reg.put_manifest(tag, manifest)
    return manifest


def _env_registry(force_read_only: bool = False) -> Registry:
    repo = os.environ.get("CACHE_REPO", "").strip()
    if not repo:
        raise SystemExit("CACHE_REPO environment variable is required")
    push = False if force_read_only else os.environ.get("CACHE_PUSH") == "1"
    return Registry(
        repo=repo,
        user=os.environ.get("REGISTRY_USER"),
        token=os.environ.get("REGISTRY_TOKEN"),
        push=push,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GHCR OCI pack cache client")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exists = sub.add_parser("exists")
    p_exists.add_argument("tag")

    p_push = sub.add_parser("push")
    p_push.add_argument("tag")
    p_push.add_argument("file", type=Path)
    p_push.add_argument("--annotation", action="append", default=[])

    p_push_stream = sub.add_parser("push-stream")
    p_push_stream.add_argument("tag")
    p_push_stream.add_argument("--annotation", action="append", default=[])
    p_push_stream.add_argument("--manifest-out", type=Path, default=None)

    p_put_manifest = sub.add_parser("put-manifest")
    p_put_manifest.add_argument("tag")
    p_put_manifest.add_argument("src", type=Path)

    p_pull = sub.add_parser("pull")
    p_pull.add_argument("tag")
    p_pull.add_argument("dest", type=Path)

    p_pull_stream = sub.add_parser("pull-stream")
    p_pull_stream.add_argument("tag")

    p_get_idx = sub.add_parser("get-index")
    p_get_idx.add_argument("tag")
    p_get_idx.add_argument("dest", type=Path)

    p_put_idx = sub.add_parser("put-index")
    p_put_idx.add_argument("tag")
    p_put_idx.add_argument("src", type=Path)

    p_app_idx = sub.add_parser("append-index")
    p_app_idx.add_argument("tag")
    p_app_idx.add_argument("pack_tag")

    p_rm_idx = sub.add_parser("remove-index")
    p_rm_idx.add_argument("tag")
    p_rm_idx.add_argument("pack_tag")

    sub.add_parser("list")

    args = parser.parse_args(argv)
    chunk_bytes = int(os.environ.get("CACHE_CHUNK_MB", "512")) * 1024 * 1024
    workers = int(os.environ.get("CACHE_WORKERS", "4"))

    if args.cmd == "exists":
        reg = _env_registry(force_read_only=True)
        return 0 if reg.exists(args.tag) else 1
    if args.cmd == "list":
        reg = _env_registry(force_read_only=True)
        for tag in reg.list_tags():
            print(tag)
        return 0
    if args.cmd == "push":
        reg = _env_registry()
        annotations = {}
        for item in args.annotation:
            k, sep, v = item.partition("=")
            if not sep:
                raise SystemExit(f"invalid --annotation (expected k=v): {item!r}")
            annotations[k] = v
        manifest = push_pack(
            reg, args.tag, args.file, chunk_bytes=chunk_bytes, workers=workers, annotations=annotations
        )
        print(
            f"pushed {args.tag}: {len(manifest['layers'])} part(s), "
            f"{manifest['annotations']['io.padgo.total.size']} bytes"
        )
        return 0
    if args.cmd == "push-stream":
        reg = _env_registry()
        annotations = {}
        for item in args.annotation:
            k, sep, v = item.partition("=")
            if not sep:
                raise SystemExit(f"invalid --annotation (expected k=v): {item!r}")
            annotations[k] = v
        tmp_env = os.environ.get("RUNNER_TEMP", "").strip()
        temp_dir = Path(tmp_env) / "padgo-cache" if tmp_env else None
        if temp_dir is not None:
            temp_dir.mkdir(parents=True, exist_ok=True)
        stream_workers = int(os.environ.get("CACHE_UPLOAD_WORKERS", "3"))
        commit = args.manifest_out is None
        manifest = push_stream_pack(
            reg,
            args.tag,
            sys.stdin.buffer,
            chunk_bytes=chunk_bytes,
            workers=stream_workers,
            temp_dir=temp_dir,
            annotations=annotations,
            commit_manifest=commit,
        )
        if args.manifest_out is not None:
            args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
            args.manifest_out.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
            print(
                f"uploaded {args.tag}: {len(manifest['layers'])} part(s), "
                f"{manifest['annotations']['io.padgo.total.size']} bytes "
                f"(manifest staged at {args.manifest_out})"
            )
        else:
            print(
                f"pushed {args.tag}: {len(manifest['layers'])} part(s), "
                f"{manifest['annotations']['io.padgo.total.size']} bytes"
            )
        return 0
    if args.cmd == "put-manifest":
        reg = _env_registry()
        manifest = json.loads(args.src.read_text())
        reg.put_manifest(args.tag, manifest)
        print(f"committed manifest {args.tag}: {len(manifest.get('layers') or [])} part(s)")
        return 0
    if args.cmd == "pull":
        reg = _env_registry(force_read_only=True)
        size = pull_pack(reg, args.tag, args.dest, workers=workers)
        print(f"pulled {args.tag}: {size} bytes -> {args.dest}")
        return 0
    if args.cmd == "pull-stream":
        reg = _env_registry(force_read_only=True)
        tmp_env = os.environ.get("RUNNER_TEMP", "").strip()
        temp_dir = Path(tmp_env) / "padgo-cache" if tmp_env else None
        if temp_dir is not None:
            temp_dir.mkdir(parents=True, exist_ok=True)
        prefetch = int(os.environ.get("CACHE_PREFETCH", "3"))
        in_memory = os.environ.get("CACHE_RAM_PREFETCH", "1") != "0"
        size = pull_stream_pack(
            reg,
            args.tag,
            sys.stdout.buffer,
            temp_dir=temp_dir,
            prefetch=prefetch,
            in_memory=in_memory,
        )
        print(f"streamed {args.tag}: {size} bytes", file=sys.stderr)
        return 0
    if args.cmd == "get-index":
        reg = _env_registry(force_read_only=True)
        data = get_index(reg, args.tag)
        args.dest.parent.mkdir(parents=True, exist_ok=True)
        args.dest.write_text(json.dumps(data, indent=2) + "\n")
        print(f"loaded index {args.tag}: {len(data['packs'])} pack(s)")
        return 0
    if args.cmd == "put-index":
        reg = _env_registry()
        data = json.loads(args.src.read_text())
        put_index(reg, args.tag, data)
        print(f"updated index {args.tag}: {len(data['packs'])} pack(s)")
        return 0
    if args.cmd == "append-index":
        reg = _env_registry()
        _check_tag(args.pack_tag)
        data = get_index(reg, args.tag)
        if args.pack_tag not in data["packs"]:
            data["packs"].append(args.pack_tag)
        put_index(reg, args.tag, data)
        print(f"index {args.tag} now lists {len(data['packs'])} pack(s)")
        return 0
    if args.cmd == "remove-index":
        reg = _env_registry()
        _check_tag(args.pack_tag)
        data = get_index(reg, args.tag)
        before = len(data["packs"])
        data["packs"] = [p for p in data["packs"] if p != args.pack_tag]
        if len(data["packs"]) != before:
            put_index(reg, args.tag, data)
            print(f"removed {args.pack_tag}; index {args.tag} now lists {len(data['packs'])} pack(s)")
        else:
            print(f"{args.pack_tag} not present in index {args.tag} ({before} pack(s))")
        return 0
    raise SystemExit(f"unknown command: {args.cmd}")


if __name__ == "__main__":
    raise SystemExit(main())

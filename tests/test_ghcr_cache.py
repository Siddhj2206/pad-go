import hashlib
import http.server
import io
import json
import re
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

from scripts.ghcr_cache import (
    Registry,
    RegistryError,
    get_index,
    pull_pack,
    pull_stream_pack,
    push_pack,
    put_index,
)


class _FakeOCIServer:
    """In-memory OCI v2 registry with bearer token challenge and redirect check."""

    def __init__(self, require_auth: bool = True):
        self.require_auth = require_auth
        self.blobs: dict[str, bytes] = {}
        self.fail_blob_once: set[str] = set()
        self.uploads: dict[str, bytes] = {}
        self.manifests: dict[str, bytes] = {}
        self.blob_auth_seen: list[str | None] = []
        self.next_upload = 0
        self.lock = threading.Lock()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_port
        self.blob_server = http.server.ThreadingHTTPServer(
            ("localhost", 0), self._make_blob_handler()
        )
        self.blob_port = self.blob_server.server_port
        self._threads = [
            threading.Thread(target=self.server.serve_forever, daemon=True),
            threading.Thread(target=self.blob_server.serve_forever, daemon=True),
        ]

    def start(self):
        for t in self._threads:
            t.start()

    def stop(self):
        self.server.shutdown()
        self.blob_server.shutdown()
        self.server.server_close()
        self.blob_server.server_close()

    def _make_blob_handler(self):
        parent = self

        class BlobHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                parent.blob_auth_seen.append(self.headers.get("Authorization"))
                digest = self.path.lstrip("/")
                data = parent.blobs.get(digest)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                with parent.lock:
                    corrupt = digest in parent.fail_blob_once
                    if corrupt:
                        parent.fail_blob_once.remove(digest)
                if corrupt:
                    data = data[: max(1, len(data) // 2)]
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return BlobHandler

    def _make_handler(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _authorized(self) -> bool:
                if not parent.require_auth:
                    return True
                if self.headers.get("Authorization") == "Bearer ok-token":
                    return True
                self.send_response(401)
                self.send_header(
                    "WWW-Authenticate",
                    f'Bearer realm="http://127.0.0.1:{parent.port}/token",service="fake"',
                )
                self.end_headers()
                return False

            def _send_json(self, status: int, obj: dict):
                raw = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/token":
                    auth = self.headers.get("Authorization", "")
                    if auth.startswith("Basic "):
                        self._send_json(200, {"token": "ok-token"})
                    else:
                        self.send_response(401)
                        self.end_headers()
                    return
                if not self._authorized():
                    return
                if m := re.match(r"^/v2/[^/]+/[^/]+/tags/list$", parsed.path):
                    self._send_json(200, {"tags": sorted(parent.manifests)})
                    return
                if m := re.match(r"^/v2/[^/]+/[^/]+/manifests/([^/]+)$", parsed.path):
                    raw = parent.manifests.get(m.group(1))
                    if raw is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if m := re.match(r"^/v2/[^/]+/[^/]+/blobs/([^/]+)$", parsed.path):
                    digest = urllib.parse.unquote(m.group(1))
                    if digest not in parent.blobs:
                        self.send_response(404)
                        self.end_headers()
                        return
                    # Redirect to a different host name (localhost vs 127.0.0.1).
                    self.send_response(307)
                    self.send_header(
                        "Location", f"http://localhost:{parent.blob_port}/{digest}"
                    )
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_HEAD(self):
                if not self._authorized():
                    return
                parsed = urllib.parse.urlsplit(self.path)
                if m := re.match(r"^/v2/[^/]+/[^/]+/manifests/([^/]+)$", parsed.path):
                    self.send_response(200 if m.group(1) in parent.manifests else 404)
                    self.end_headers()
                    return
                if m := re.match(r"^/v2/[^/]+/[^/]+/blobs/([^/]+)$", parsed.path):
                    digest = urllib.parse.unquote(m.group(1))
                    self.send_response(200 if digest in parent.blobs else 404)
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if not self._authorized():
                    return
                parsed = urllib.parse.urlsplit(self.path)
                if re.match(r"^/v2/[^/]+/[^/]+/blobs/uploads/$", parsed.path):
                    with parent.lock:
                        parent.next_upload += 1
                        uid = str(parent.next_upload)
                    self.send_response(202)
                    self.send_header("Location", f"/v2/o/r/blobs/uploads/{uid}")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_PUT(self):
                if not self._authorized():
                    return
                parsed = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                data = self.rfile.read(length)
                if re.match(r"^/v2/[^/]+/[^/]+/blobs/uploads/[^/]+$", parsed.path):
                    qs = urllib.parse.parse_qs(parsed.query)
                    digest = qs["digest"][0]
                    assert "sha256:" + hashlib.sha256(data).hexdigest() == digest
                    with parent.lock:
                        parent.blobs[digest] = data
                    self.send_response(201)
                    self.end_headers()
                    return
                if m := re.match(r"^/v2/[^/]+/[^/]+/manifests/([^/]+)$", parsed.path):
                    with parent.lock:
                        parent.manifests[m.group(1)] = data
                    self.send_response(201)
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

        return Handler


class GHCRCacheTests(unittest.TestCase):
    def setUp(self):
        self.srv = _FakeOCIServer(require_auth=True)
        self.srv.start()

    def tearDown(self):
        self.srv.stop()

    def test_chunked_roundtrip_and_redirect_strips_auth(self):
        payload = b"pixelos-test-data-" * 100
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "pack.tar.zst"
            dst = Path(td) / "out.tar.zst"
            src.write_bytes(payload)

            writer = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=True
            )
            manifest = push_pack(writer, "graph-abc", src, chunk_bytes=512, workers=3)
            self.assertGreater(len(manifest["layers"]), 1)
            self.assertTrue(writer.exists("graph-abc"))
            self.assertEqual(writer.list_tags(), ["graph-abc"])

            reader = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=False
            )
            written = pull_pack(reader, "graph-abc", dst, workers=3)
            self.assertEqual(written, len(payload))
            self.assertEqual(dst.read_bytes(), payload)
            stream_buf = io.BytesIO()
            streamed = pull_stream_pack(
                reader, "graph-abc", stream_buf, temp_dir=Path(td), prefetch=3
            )
            self.assertEqual(streamed, len(payload))
            self.assertEqual(stream_buf.getvalue(), payload)
            # Cross-host redirect must never leak Authorization header.
            self.assertTrue(self.srv.blob_auth_seen)
            self.assertTrue(all(h is None for h in self.srv.blob_auth_seen))

    def test_pull_stream_retries_truncated_blob(self):
        payload = b"retry-stream-chunk-" * 120
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "pack.tar.zst"
            src.write_bytes(payload)
            writer = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=True
            )
            manifest = push_pack(writer, "ckpt-retry", src, chunk_bytes=512, workers=2)
            # Corrupt the first delivery of layer 1 to exercise DigestMismatchError retry.
            self.srv.fail_blob_once.add(manifest["layers"][1]["digest"])
            reader = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=False
            )
            stream_buf = io.BytesIO()
            streamed = pull_stream_pack(
                reader, "ckpt-retry", stream_buf, temp_dir=Path(td), prefetch=3
            )
            self.assertEqual(streamed, len(payload))
            self.assertEqual(stream_buf.getvalue(), payload)
            self.assertFalse(self.srv.fail_blob_once)

    def test_push_stream_deferred_manifest_and_roundtrip(self):
        from scripts.ghcr_cache import push_stream_pack

        payload = b"streaming-upload-chunk-" * 150
        with tempfile.TemporaryDirectory() as td:
            writer = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=True
            )
            manifest = push_stream_pack(
                writer,
                "ckpt-stream-up",
                io.BytesIO(payload),
                chunk_bytes=512,
                workers=2,
                temp_dir=Path(td),
                annotations={"io.padgo.kind": "checkpoint"},
                commit_manifest=False,
            )
            # Tag must not be visible until put_manifest is called explicitly.
            reader = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=False
            )
            self.assertFalse(reader.exists("ckpt-stream-up"))
            self.assertEqual(int(manifest["annotations"]["io.padgo.total.size"]), len(payload))
            # Temp chunk files must already be cleaned up.
            self.assertEqual(list(Path(td).iterdir()), [])
            writer.put_manifest("ckpt-stream-up", manifest)
            self.assertTrue(reader.exists("ckpt-stream-up"))
            out = io.BytesIO()
            got = pull_stream_pack(reader, "ckpt-stream-up", out, temp_dir=Path(td), prefetch=2)
            self.assertEqual(got, len(payload))
            self.assertEqual(out.getvalue(), payload)

    def test_pull_stream_in_memory_retries_truncated_blob(self):
        payload = b"ram-prefetch-retry-" * 140
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "pack.tar.zst"
            src.write_bytes(payload)
            writer = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=True
            )
            manifest = push_pack(writer, "ckpt-ram-retry", src, chunk_bytes=512, workers=2)
            self.srv.fail_blob_once.add(manifest["layers"][1]["digest"])
            reader = Registry(
                f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=False
            )
            # Empty temp dir proves zero disk chunks were created for in-memory prefetch.
            ram_td = Path(td) / "empty"
            ram_td.mkdir()
            stream_buf = io.BytesIO()
            streamed = pull_stream_pack(
                reader, "ckpt-ram-retry", stream_buf, temp_dir=ram_td, prefetch=3, in_memory=True
            )
            self.assertEqual(streamed, len(payload))
            self.assertEqual(stream_buf.getvalue(), payload)
            self.assertFalse(self.srv.fail_blob_once)
            self.assertEqual(list(ram_td.iterdir()), [])

    def test_read_only_blocks_writes(self):
        reader = Registry(
            f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=False
        )
        with self.assertRaises(RegistryError):
            reader.upload_blob_bytes(b"hello")
        with self.assertRaises(RegistryError):
            put_index(reader, "idx-1", {"packs": ["p1"]})

    def test_index_roundtrip_and_missing(self):
        import os
        from unittest import mock
        from scripts.ghcr_cache import main as ghcr_main

        reader = Registry(
            f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=False
        )
        self.assertEqual(get_index(reader, "idx-missing"), {"packs": []})
        writer = Registry(
            f"127.0.0.1:{self.srv.port}/o/r", user="ci", token="secret", push=True
        )
        put_index(writer, "idx-1", {"packs": ["ckpt-a", "ckpt-b"], "skip_graph": True})
        self.assertEqual(
            get_index(reader, "idx-1"), {"packs": ["ckpt-a", "ckpt-b"], "skip_graph": True}
        )
        env = {
            "CACHE_REPO": f"127.0.0.1:{self.srv.port}/o/r",
            "CACHE_PUSH": "1",
            "REGISTRY_USER": "ci",
            "REGISTRY_TOKEN": "secret",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            rc = ghcr_main(["remove-index", "idx-1", "ckpt-a"])
        self.assertEqual(rc, 0)
        self.assertEqual(get_index(reader, "idx-1"), {"packs": ["ckpt-b"], "skip_graph": True})


if __name__ == "__main__":
    unittest.main()

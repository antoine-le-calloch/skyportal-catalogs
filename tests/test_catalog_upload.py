import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from _catalog_upload import CatalogUpload, file_manifest
from catalog_upload import prepare_snapshot_file


class UploadHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def read_body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def reply(self, data=None, code=200):
        payload = json.dumps({"status": "success", "data": data}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def state(self):
        return {
            "id": "start",
            "status": self.server.upload_status,
            "chunk_size": 8,
            "received": {
                name: sorted(chunks) for name, chunks in self.server.chunks.items()
            },
            "result": {"rows_imported": 2}
            if self.server.upload_status == "complete"
            else None,
        }

    def do_POST(self):
        if self.headers.get("Authorization") != "token test":
            self.reply(code=401)
            return
        manifest = json.loads(self.read_body())
        if self.path == "/api/catalogs/uploads":
            if manifest != self.server.expected_manifest:
                self.reply(code=400)
                return
        elif self.path == "/api/catalogs/uploads/start/finalize":
            self.server.upload_status = "loading"
        else:
            self.reply(code=404)
            return
        self.reply(self.state())

    def do_PUT(self):
        name, index = self.path.rsplit("/", 2)[1:]
        position = int(index)
        raw = self.read_body()
        if self.headers.get("Content-Type") != "application/octet-stream":
            self.reply(code=415)
            return
        chunks = self.server.chunks[name]
        if position in chunks and chunks[position] != raw:
            self.reply(code=409)
            return
        chunks[position] = raw
        self.server.sends.append((name, position))
        if len(self.server.sends) == 1:
            self.reply(code=503)
        else:
            self.reply()

    def do_GET(self):
        self.server.upload_status = "complete"
        self.reply(self.state())


class CatalogUploadTest(TestCase):
    def test_matched_snapshot_resumes_retries_and_polls(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            files = {}
            content = {
                "basic": b"oid,main_id\n1,M31\n",
                "ident": b"oidref,id\n1,NGC 224\n",
            }
            for name, data in content.items():
                source = folder / f"{name}.csv"
                source.write_bytes(data)
                prepared = prepare_snapshot_file(str(source), folder, name)
                self.assertEqual(
                    prepared, prepare_snapshot_file(str(source), folder, name)
                )
                self.assertEqual(gzip.decompress(prepared.read_bytes()), data)
                files[name] = prepared
            manifest = {
                "kind": "simbad",
                "release": "fixture",
                "files": {
                    name: file_manifest(path, "gzip") for name, path in files.items()
                },
            }

            with ThreadingHTTPServer(("127.0.0.1", 0), UploadHandler) as server:
                server.expected_manifest = manifest
                server.chunks = {
                    name: {0: path.read_bytes()[:8]} for name, path in files.items()
                }
                server.upload_status = "uploading"
                server.sends = []
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    uploader = CatalogUpload(
                        f"http://127.0.0.1:{server.server_port}", "test"
                    )
                    with patch("_catalog_upload.sleep"):
                        self.assertEqual(
                            uploader.upload(manifest, files), {"rows_imported": 2}
                        )
                        self.assertEqual(
                            uploader.upload(manifest, files), {"rows_imported": 2}
                        )
                        sends = list(server.sends)
                        server.upload_status = "loading"
                        self.assertEqual(
                            uploader.upload(manifest, files), {"rows_imported": 2}
                        )
                        self.assertEqual(server.sends, sends)
                finally:
                    server.shutdown()
                    thread.join()

                self.assertEqual(server.sends.count(("basic", 1)), 2)
                self.assertNotIn(("basic", 0), server.sends)
                self.assertNotIn(("ident", 0), server.sends)
                for name, path in files.items():
                    chunks = server.chunks[name]
                    self.assertEqual(
                        b"".join(chunks[index] for index in sorted(chunks)),
                        path.read_bytes(),
                    )

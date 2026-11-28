"""The resumable SkyPortal catalog upload protocol."""

import hashlib
from http.client import HTTPException
import json
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

UPLOADS = "/api/catalogs/uploads"
TERMINAL = {"complete", "failed"}


def file_manifest(path, encoding):
    with path.open("rb") as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return {
        "size": path.stat().st_size,
        "sha256": digest.hexdigest(),
        "encoding": encoding,
    }


class CatalogUpload:
    def __init__(self, base_url, token):
        url = urlsplit(base_url)
        loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or not (url.scheme == "https" or (url.scheme == "http" and loopback))
        ):
            raise ValueError("Use an HTTPS SkyPortal URL (HTTP is allowed on loopback)")
        self.base_url = base_url.rstrip("/")
        self.token = token

    def request(self, method, path, *, payload=None, binary=None):
        body = (
            binary if payload is None else json.dumps(payload, allow_nan=False).encode()
        )
        headers = {"Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        elif binary is not None:
            headers["Content-Type"] = "application/octet-stream"
        request = Request(
            self.base_url + path, method=method, data=body, headers=headers
        )
        request.add_unredirected_header("Authorization", f"token {self.token}")

        for retry in range(4):
            try:
                with urlopen(request, timeout=90) as response:
                    result = json.load(response)
                break
            except HTTPError as error:
                with error:
                    message = error.read(500).decode(errors="replace")
                retryable = error.code in {408, 429, 500, 502, 503, 504}
                if not retryable or retry == 3:
                    raise ValueError(
                        f"SkyPortal HTTP {error.code}: {message}"
                    ) from None
            except (URLError, TimeoutError, HTTPException):
                if retry == 3:
                    raise
            sleep(2**retry)

        if result.get("status") != "success":
            raise ValueError(f"SkyPortal: {result.get('message', 'request failed')}")
        return result.get("data")

    def upload(self, manifest, files):
        state = self.request("POST", UPLOADS, payload=manifest)
        upload_id = quote(str(state["id"]), safe="")
        path = f"{UPLOADS}/{upload_id}"
        print(f"SkyPortal upload {state['id']}: {state['status']}", flush=True)
        if state["status"] == "uploading":
            chunk_size = state["chunk_size"]
            if not isinstance(chunk_size, int) or chunk_size <= 0:
                raise ValueError("SkyPortal returned an invalid chunk size")
            for name, file_path in files.items():
                self.send_file(
                    path,
                    name,
                    file_path,
                    manifest["files"][name]["size"],
                    chunk_size,
                    set(state["received"].get(name, [])),
                )
        if state["status"] in {"uploading", "failed"}:
            state = self.request("POST", f"{path}/finalize", payload={})
        while state["status"] == "loading":
            sleep(5)
            state = self.request("GET", path)
        if state["status"] not in TERMINAL:
            raise ValueError(f"Unknown SkyPortal upload status: {state['status']}")
        if state["status"] == "failed":
            raise ValueError(
                f"SkyPortal import {upload_id} failed: {state.get('error')}"
            )
        return state.get("result")

    def send_file(self, path, name, file_path, size, chunk_size, received):
        count = (size + chunk_size - 1) // chunk_size
        if file_path.stat().st_size != size:
            raise ValueError(f"Upload file changed after hashing: {file_path}")
        with file_path.open("rb") as source:
            for index in range(count):
                if index in received:
                    continue
                offset = index * chunk_size
                limit = min(chunk_size, size - offset)
                source.seek(offset)
                chunk = source.read(limit)
                if len(chunk) != limit:
                    raise ValueError(f"Upload file changed while reading: {file_path}")
                self.request("PUT", f"{path}/{name}/{index}", binary=chunk)
                if index % 25 == 0 or index == count - 1:
                    print(f"{name}: sent chunk {index + 1:,}/{count:,}", flush=True)

"""The loopback registry, and the tripwire that stands where the internet would be."""

import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from installdrill import canary
from installdrill.canary import Release

NPM_SHORT = "application/vnd.npm.install-v1+json"
PYPI_JSON = "application/vnd.pypi.simple.v1+json"


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # the default of 5 can refuse connections on a busy machine

    def __init__(self, handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A package manager that hangs up early is not worth a traceback."""


class _Quiet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def reply(self, status: int, body: bytes = b"", kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


class Tripwire(_Server):
    """A proxy that forwards nothing and remembers which outside hosts were asked for."""

    def __init__(self) -> None:
        self.hosts: list[str] = []
        super().__init__(_TripwireHandler)


class _TripwireHandler(_Quiet):
    server: Tripwire

    def _refuse(self) -> None:
        host = self.path if self.command == "CONNECT" else urlsplit(self.path).netloc
        self.server.hosts.append(re.sub(r"[^\w.:\[\]-]", "?", host.rsplit("@", 1)[-1], flags=re.A))
        self.close_connection = True
        self.reply(403)

    do_CONNECT = do_GET = do_HEAD = do_POST = do_PUT = _refuse


class Registry(_Server):
    """Serves the test packages in the npm and PyPI formats, each at a public and a private address.

    The two addresses differ only in the look-alike package: the private one has version 1.0.0, the
    public one has version 99.0.0.
    """

    def __init__(self, markers: Path) -> None:
        self.markers = markers
        self.packages: dict[str, list[Release]] = {}
        self.tampered = False
        self.timeless = False  # like a private registry that leaves out when a version was published
        self.requests: list[str] = []  # "GET /path" and the headers; kept in memory only
        super().__init__(_RegistryHandler)

    def release(self, name: str, version: str) -> Release | None:
        return next((r for r in self.packages.get(name.split("/")[-1], []) if r.version == version), None)

    def visible(self, root: str, name: str) -> list[Release]:
        short = name.split("/")[-1]
        found = self.packages.get(short, [])
        if short == canary.LOOKALIKE:
            wanted = canary.LOOKALIKE_PRIVATE if root.endswith("-private") else canary.LOOKALIKE_PUBLIC
            found = [r for r in found if r.version == wanted]
        return found

    def file(self, name: str, release: Release, npm: bool) -> bytes:
        note = "These bytes changed after publication." if self.tampered else ""
        if npm:
            return canary.npm_tarball(name, release, self.markers, note)
        if release.script:
            return canary.sdist(name, release, self.markers)
        return canary.wheel(name, release, self.markers, note)

    def npm_document(self, root: str, name: str, short: bool) -> dict[str, object] | None:
        found = self.visible(root, name)
        if not found:
            return None
        versions = {}
        for release in found:
            data = self.file(name, release, npm=True)
            manifest = canary.npm_manifest(name, release)
            if release.script:
                manifest["hasInstallScript"] = True
            manifest["dist"] = {
                "tarball": f"{self.url}/{root}/{name}/-/{name.split('/')[-1]}-{release.version}.tgz",
                "integrity": canary.sri(data),
                "shasum": hashlib.sha1(data).hexdigest(),  # noqa: S324 - part of the npm format
            }
            versions[release.version] = manifest
        times = {r.version: r.published.strftime("%Y-%m-%dT%H:%M:%S.000Z") for r in found}
        newest = found[-1].version
        document: dict[str, object] = {
            "name": name,
            "modified": times[newest],
            "dist-tags": {"latest": newest},
            "versions": versions,
        }
        if not short and not self.timeless:  # as on the public registry, the short form has no publish times
            document["time"] = {"created": times[found[0].version], "modified": times[newest], **times}
        return document

    def pypi_document(self, root: str, name: str) -> dict[str, object] | None:
        found = self.visible(root, name)
        if not found:
            return None
        files = []
        for release in found:
            data = self.file(name, release, npm=False)
            suffix = ".tar.gz" if release.script else "-py3-none-any.whl"
            filename = f"{name.replace('-', '_')}-{release.version}{suffix}"
            entry: dict[str, object] = {
                "filename": filename,
                "url": f"{self.url}/{root}/files/{name}/{release.version}/{filename}",
                "hashes": {"sha256": hashlib.sha256(data).hexdigest()},
                "size": len(data),
            }
            if not self.timeless:
                entry["upload-time"] = release.published.strftime("%Y-%m-%dT%H:%M:%S.000000Z")
            files.append(entry)
        return {
            "meta": {"api-version": "1.1"},
            "name": name,
            "versions": [r.version for r in found],
            "files": files,
        }


class _RegistryHandler(_Quiet):
    server: Registry

    def do_GET(self) -> None:
        registry = self.server
        registry.requests.append(f"{self.command} {self.path}\n{self.headers}")
        root, _, rest = unquote(urlsplit(self.path).path).lstrip("/").partition("/")
        rest = rest.strip("/")
        data: bytes | None = None
        document: dict[str, object] | None = None
        kind = PYPI_JSON
        if root.startswith("npm"):
            name, is_file, filename = rest.partition("/-/")
            if is_file:
                version = filename.removeprefix(name.split("/")[-1] + "-").removesuffix(".tgz")
                release = registry.release(name, version)
                data = registry.file(name, release, npm=True) if release else None
            else:
                short = NPM_SHORT in self.headers.get("Accept", "")
                document = registry.npm_document(root, name, short)
                kind = NPM_SHORT if short else "application/json"
        elif rest.startswith("files/"):
            name, _, rest = rest.removeprefix("files/").partition("/")
            release = registry.release(name, rest.partition("/")[0])
            data = registry.file(name, release, npm=False) if release else None
        else:
            document = registry.pypi_document(root, rest)
        if data is not None:
            self.reply(200, data, "application/octet-stream")
        elif document is not None:
            self.reply(200, json.dumps(document).encode(), kind)
        else:
            self.reply(404, b'{"error":"not found"}')

    do_HEAD = do_GET

    def do_POST(self) -> None:
        """Audit reports and the like are refused; the body is not read, so the connection ends."""
        self.server.requests.append(f"{self.command} {self.path}\n{self.headers}")
        self.close_connection = True
        self.reply(404, b"{}")

    do_PUT = do_POST

"""Disposable TLS HTTPS append-only restic REST v2 server for isolated M2/M3 tests.

Mirrors stock `restic/rest-server --private-repos --append-only` with per-repo quotas,
strict Basic Auth isolation, and a storage-outage switch.
"""

from __future__ import annotations

import base64
import datetime as dt
import ipaddress
import json
import os
import re
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import compare_digest
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

_MEDIA_V2 = "application/vnd.x.restic.rest.v2"
_TYPES = {"data", "index", "keys", "locks", "snapshots"}
_NAME_RE = re.compile(r"^[0-9a-f]{64}$")
_REPO_RE = re.compile(r"^[a-z0-9_-]{1,32}$")


def generate_tls_bundle(directory: Path) -> tuple[Path, Path, Path]:
    """Generate a disposable self-signed CA and localhost/127.0.0.1 server certificate."""
    directory.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Homelab Backup Test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                    x509.DNSName("localhost"),
                ]
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_pem = directory / "ca.crt"
    srv_pem = directory / "server.crt"
    srv_key_pem = directory / "server.key"
    ca_pem.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    srv_pem.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    srv_key_pem.write_bytes(
        srv_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    os.chmod(srv_key_pem, 0o600)
    return ca_pem, srv_pem, srv_key_pem


class AppendOnlyRestServer:
    """In-process HTTPS restic REST v2 server with private repos, append-only mode, and quotas."""

    def __init__(
        self,
        root: Path,
        *,
        users: dict[str, str],
        quotas: dict[str, int] | None = None,
    ) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.users = dict(users)
        self.quotas = dict(quotas or {})
        self.available = True
        self._lock = threading.Lock()
        self.ca_cert, cert_path, key_path = generate_tls_bundle(root / "_tls")

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(
                self,
                status: int,
                body: bytes = b"",
                *,
                content_type: str = "application/octet-stream",
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD" and body:
                    self.wfile.write(body)
                self.close_connection = True

            def _auth_repo(self) -> tuple[str, list[str], dict[str, list[str]]] | None:
                if not server_ref.available:
                    self._send(503, b"storage unavailable")
                    return None
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Basic "):
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="restic"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                try:
                    decoded = base64.b64decode(auth[6:]).decode("utf-8")
                    user, sep, password = decoded.partition(":")
                except Exception:
                    self._send(401)
                    return None
                expected = server_ref.users.get(user)
                if not sep or expected is None or not compare_digest(expected, password):
                    self._send(401)
                    return None

                parsed = urlsplit(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                if not parts or not _REPO_RE.fullmatch(parts[0]):
                    self._send(404)
                    return None
                repo_name = parts[0]
                # Private repositories: each user may only access their own /<user>/ prefix.
                if repo_name != user:
                    self._send(403, b"cross-host access denied")
                    return None
                return repo_name, parts[1:], parse_qs(parsed.query)

            def _repo_dir(self, repo_name: str) -> Path:
                return server_ref.root / repo_name

            def _repo_bytes(self, repo_dir: Path) -> int:
                if not repo_dir.exists():
                    return 0
                return sum(p.stat().st_size for p in repo_dir.rglob("*") if p.is_file())

            def _blob_path(self, repo_dir: Path, kind: str, name: str) -> Path:
                if kind == "data":
                    return repo_dir / "data" / name[:2] / name
                return repo_dir / kind / name

            def _read_body(self) -> bytes:
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    buf = bytearray()
                    while True:
                        line = self.rfile.readline()
                        if not line:
                            break
                        size = int(line.strip().split(b";", 1)[0], 16)
                        if size == 0:
                            self.rfile.readline()
                            break
                        buf.extend(self.rfile.read(size))
                        self.rfile.read(2)
                    return bytes(buf)
                length = int(self.headers.get("Content-Length", "0"))
                return self.rfile.read(length) if length > 0 else b""

            def do_HEAD(self) -> None:
                self._handle_read(head_only=True)

            def do_GET(self) -> None:
                self._handle_read(head_only=False)

            def _handle_read(self, *, head_only: bool) -> None:
                parsed = self._auth_repo()
                if parsed is None:
                    return
                repo_name, rest, _ = parsed
                repo_dir = self._repo_dir(repo_name)
                if rest == ["config"]:
                    cfg = repo_dir / "config"
                    if not cfg.is_file():
                        self._send(404)
                        return
                    data = cfg.read_bytes()
                    self._send(200, data)
                    return

                if len(rest) == 1 and rest[0] in _TYPES:
                    kind = rest[0]
                    folder = repo_dir / kind
                    entries: list[dict[str, object]] = []
                    if folder.is_dir():
                        for item in sorted(folder.rglob("*")):
                            if item.is_file() and _NAME_RE.fullmatch(item.name):
                                entries.append({"name": item.name, "size": item.stat().st_size})
                    body = json.dumps(entries).encode("utf-8")
                    self._send(200, body, content_type=_MEDIA_V2)
                    return

                if len(rest) == 2 and rest[0] in _TYPES and _NAME_RE.fullmatch(rest[1]):
                    target = self._blob_path(repo_dir, rest[0], rest[1])
                    if not target.is_file():
                        self._send(404)
                        return
                    data = target.read_bytes()
                    range_hdr = self.headers.get("Range")
                    if range_hdr and range_hdr.startswith("bytes="):
                        start_s, _, end_s = range_hdr[6:].partition("-")
                        start = int(start_s) if start_s else 0
                        end = int(end_s) if end_s else len(data) - 1
                        end = min(end, len(data) - 1)
                        chunk = data[start : end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        if not head_only:
                            self.wfile.write(chunk)
                        self.close_connection = True
                        return
                    self._send(200, data)
                    return

                self._send(404)

            def do_POST(self) -> None:
                parsed = self._auth_repo()
                if parsed is None:
                    return
                repo_name, rest, query = parsed
                repo_dir = self._repo_dir(repo_name)
                body = self._read_body()

                with server_ref._lock:
                    # Create repository
                    if not rest and query.get("create") == ["true"]:
                        repo_dir.mkdir(parents=True, exist_ok=True)
                        for sub in _TYPES:
                            (repo_dir / sub).mkdir(exist_ok=True)
                        self._send(200)
                        return

                    quota = server_ref.quotas.get(repo_name)
                    if quota is not None and self._repo_bytes(repo_dir) + len(body) > quota:
                        self._send(413, b"quota exceeded")
                        return

                    if rest == ["config"]:
                        cfg = repo_dir / "config"
                        if cfg.exists():
                            self._send(403, b"overwrite denied")
                            return
                        repo_dir.mkdir(parents=True, exist_ok=True)
                        cfg.write_bytes(body)
                        self._send(200)
                        return

                    if len(rest) == 2 and rest[0] in _TYPES and _NAME_RE.fullmatch(rest[1]):
                        target = self._blob_path(repo_dir, rest[0], rest[1])
                        if target.exists():
                            # Append-only mode strictly denies overwriting existing blobs or snapshots.
                            self._send(403, b"overwrite denied")
                            return
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(body)
                        self._send(200)
                        return

                self._send(404)

            def do_DELETE(self) -> None:
                parsed = self._auth_repo()
                if parsed is None:
                    return
                repo_name, rest, _ = parsed
                repo_dir = self._repo_dir(repo_name)
                # Append-only allows deleting locks only; everything else is strictly forbidden.
                if len(rest) == 2 and rest[0] == "locks" and _NAME_RE.fullmatch(rest[1]):
                    target = self._blob_path(repo_dir, "locks", rest[1])
                    if not target.is_file():
                        self._send(404)
                        return
                    target.unlink()
                    self._send(200)
                    return
                self._send(403, b"deletion denied in append-only mode")

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        self._httpd.socket = ctx.wrap_socket(self._httpd.socket, server_side=True)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5.0)

    def repo_url(self, repo_name: str) -> str:
        return f"rest:https://127.0.0.1:{self.port}/{repo_name}/"

    def local_repo_path(self, repo_name: str) -> Path:
        return self.root / repo_name

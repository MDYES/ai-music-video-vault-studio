"""Read-only loopback HTTP Range streamer for 0ms native playback inside Scène-Studio NLE."""
from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mimetypes
from pathlib import Path
import secrets
import threading
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import config

_MIME_OVERRIDES: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
}

_SERVER_LOCK = threading.Lock()
_SERVER: _VaultMediaHTTPServer | None = None
_SERVER_THREAD: threading.Thread | None = None


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_OVERRIDES:
        return _MIME_OVERRIDES[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _parse_range_header(range_header: str, file_size: int) -> tuple[int, int] | None:
    raw = (range_header or "").strip()
    if not raw.startswith("bytes="):
        return None
    spec = raw[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            # Suffix byte range: last N bytes
            suffix_len = int(end_s)
            if suffix_len <= 0:
                return None
            start = max(0, file_size - suffix_len)
            end = max(0, file_size - 1)
            return (start, end) if start <= end else None
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
    except ValueError:
        return None
    if start < 0 or start >= file_size:
        return None
    end = min(end, file_size - 1)
    if end < start:
        return None
    return (start, end)


class _VaultMediaHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, vault_dir: Path, token: str) -> None:
        self.vault_dir = vault_dir.expanduser().resolve()
        self.token = token
        super().__init__(("127.0.0.1", 0), _VaultMediaHandler)


class _VaultMediaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Range, Content-Type")
        self.send_header("Access-Control-Expose-Headers", "Content-Range, Content-Length, Accept-Ranges")

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:
        self._serve(send_body=False)

    def do_GET(self) -> None:
        self._serve(send_body=True)

    def _serve(self, send_body: bool) -> None:
        srv: _VaultMediaHTTPServer = self.server  # type: ignore[assignment]
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        req_tok = (query.get("t") or [""])[0]
        if not secrets.compare_digest(req_tok, srv.token):
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        raw_path = parsed.path or ""
        if not raw_path.startswith("/media/"):
            self.send_response(HTTPStatus.NOT_FOUND)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        rel_unquoted = unquote(raw_path[len("/media/"):])
        norm_parts = [p for p in Path(rel_unquoted).parts if p not in ("", ".")]
        if ".." in norm_parts or rel_unquoted.startswith("/"):
            self.send_response(HTTPStatus.FORBIDDEN)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        try:
            target = (srv.vault_dir / rel_unquoted).resolve()
        except Exception:
            self.send_response(HTTPStatus.FORBIDDEN)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if srv.vault_dir not in target.parents or target == srv.vault_dir:
            self.send_response(HTTPStatus.FORBIDDEN)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if not target.exists() or not target.is_file():
            self.send_response(HTTPStatus.NOT_FOUND)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        file_size = target.stat().st_size
        mime = _guess_mime(target)
        range_hdr = self.headers.get("Range")

        if range_hdr:
            parsed_rng = _parse_range_header(range_hdr, file_size)
            if parsed_rng is None:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self._send_cors_headers()
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = parsed_rng
            length = (end - start) + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
        else:
            start = 0
            length = file_size
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers()
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

        if not send_body or length <= 0:
            return

        chunk_size = 65536
        remaining = length
        try:
            with open(target, "rb") as f_in:
                if start > 0:
                    f_in.seek(start)
                while remaining > 0:
                    data = f_in.read(min(chunk_size, remaining))
                    if not data:
                        break
                    self.wfile.write(data)
                    remaining -= len(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def ensure_media_server(vault_dir: Path | None = None) -> tuple[str, str]:
    """Start (or reuse) the localhost-only HTTP Range media server for a Vault directory."""
    global _SERVER, _SERVER_THREAD
    target_vault = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR.resolve()
    with _SERVER_LOCK:
        if _SERVER is not None and _SERVER.vault_dir == target_vault:
            port = int(_SERVER.server_address[1])
            return f"http://127.0.0.1:{port}", _SERVER.token

        if _SERVER is not None:
            try:
                _SERVER.shutdown()
                _SERVER.server_close()
            except Exception:
                pass
            _SERVER = None
            _SERVER_THREAD = None

        tok = secrets.token_urlsafe(16)
        srv = _VaultMediaHTTPServer(target_vault, tok)
        th = threading.Thread(target=srv.serve_forever, name="vault-media-server", daemon=True)
        th.start()
        _SERVER = srv
        _SERVER_THREAD = th
        port = int(srv.server_address[1])
        return f"http://127.0.0.1:{port}", tok


def get_media_url(rel_path: str, vault_dir: Path | None = None) -> str:
    """Return an authenticated localhost URL streaming `rel_path` with HTTP Range support."""
    clean_rel = str(rel_path or "").strip().lstrip("/")
    if not clean_rel:
        return ""
    base_url, tok = ensure_media_server(vault_dir=vault_dir)
    return f"{base_url}/media/{quote(clean_rel, safe='/')}?t={tok}"


def stop_media_server() -> None:
    """Cleanly stop the background media server (used in tests/shutdown)."""
    global _SERVER, _SERVER_THREAD
    with _SERVER_LOCK:
        if _SERVER is not None:
            try:
                _SERVER.shutdown()
                _SERVER.server_close()
            except Exception:
                pass
            _SERVER = None
            _SERVER_THREAD = None

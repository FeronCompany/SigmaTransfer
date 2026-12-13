"""HTTP 接口服务（局域网共享端）。"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlsplit

from . import APP_NAME, APP_VERSION
from .config import Config
from .service import ApiError, ShareService

CHUNK = 262_144


class _Handler(BaseHTTPRequestHandler):
    server_version = f"{APP_NAME}/{APP_VERSION}"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    service: ShareService
    log_cb: Callable[[str], None]

    # ---------- 基础工具 ----------
    def log_message(self, fmt: str, *args: Any) -> None:  # 屏蔽默认 stderr 日志
        pass

    def _client_ip(self) -> str:
        return self.client_address[0]

    def _query(self) -> dict[str, str]:
        parsed = urlsplit(self.path)
        params = parse_qs(parsed.query)
        return {k: v[0] for k, v in params.items() if v}

    def _path(self) -> str:
        return urlsplit(self.path).path

    def _token(self, query: dict[str, str]) -> str:
        return self.headers.get("X-Sigma-Token", "") or query.get("token", "")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.close_connection = True

    def _error(self, err: ApiError) -> None:
        self._send_json(err.status, {"error": err.code, "message": err.message})

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    # ---------- 路由 ----------
    def do_GET(self) -> None:
        try:
            path = self._path()
            query = self._query()
            ip = self._client_ip()
            if path == "/api/ping":
                self._send_json(200, {"ok": True, "app": APP_NAME, "version": APP_VERSION})
            elif path == "/api/info":
                self._send_json(200, self.service.public_info(ip, self._token(query)))
            elif path == "/api/list":
                data = self.service.list_dir(ip, query.get("share_id", ""), query.get("path", ""), self._token(query))
                self._send_json(200, data)
            elif path == "/api/stat":
                data = self.service.stat_path(ip, query.get("share_id", ""), query.get("path", ""), self._token(query))
                self._send_json(200, data)
            elif path == "/api/download":
                self._download(query)
            else:
                self._send_json(404, {"error": "not_found", "message": "未知接口"})
        except ApiError as err:
            self._error(err)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - 兜底避免线程崩溃
            self._send_json(500, {"error": "internal", "message": f"服务内部错误：{exc}"})

    def do_POST(self) -> None:
        try:
            path = self._path()
            query = self._query()
            ip = self._client_ip()
            if path == "/api/auth":
                body = self._read_json()
                data = self.service.authenticate(ip, str(body.get("code", "")))
                self._send_json(200, data)
            elif path == "/api/mkdir":
                data = self.service.mkdir(ip, query.get("share_id", ""), query.get("path", ""), self._token(query))
                self._send_json(200, data)
            elif path == "/api/rename":
                body = self._read_json()
                data = self.service.rename(
                    ip,
                    query.get("share_id", ""),
                    query.get("path", ""),
                    self._token(query),
                    str(body.get("name", "")),
                )
                self._send_json(200, data)
            else:
                self._send_json(404, {"error": "not_found", "message": "未知接口"})
        except ApiError as err:
            self._error(err)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            self._send_json(500, {"error": "internal", "message": f"服务内部错误：{exc}"})

    def do_PUT(self) -> None:
        try:
            path = self._path()
            query = self._query()
            if path != "/api/upload":
                self._send_json(404, {"error": "not_found", "message": "未知接口"})
                return
            length_header = self.headers.get("Content-Length")
            if length_header is None:
                self._send_json(411, {"error": "length_required", "message": "缺少 Content-Length"})
                return
            length = int(length_header)
            if length < 0:
                self._send_json(400, {"error": "bad_length", "message": "长度不合法"})
                return
            data = self.service.save_upload(
                self._client_ip(), query.get("share_id", ""), query.get("path", ""), self._token(query), self.rfile, length
            )
            self._send_json(200, data)
        except ApiError as err:
            self.close_connection = True
            self._error(err)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            self.close_connection = True
            self._send_json(500, {"error": "internal", "message": f"服务内部错误：{exc}"})

    def do_DELETE(self) -> None:
        try:
            path = self._path()
            query = self._query()
            if path != "/api/file":
                self._send_json(404, {"error": "not_found", "message": "未知接口"})
                return
            recursive = query.get("recursive") in ("1", "true", "yes")
            data = self.service.delete(
                self._client_ip(), query.get("share_id", ""), query.get("path", ""), self._token(query), recursive
            )
            self._send_json(200, data)
        except ApiError as err:
            self._error(err)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            self._send_json(500, {"error": "internal", "message": f"服务内部错误：{exc}"})

    # ---------- 下载 ----------
    def _range_start(self, size: int) -> tuple[int, bool]:
        """解析 Range 请求头，支持断线续传；返回（起始偏移, 是否部分内容）。"""
        header = (self.headers.get("Range") or "").strip()
        if not header.startswith("bytes=") or size <= 0:
            return 0, False
        raw = header[len("bytes="):].split(",")[0].strip()
        begin = raw.split("-")[0].strip()
        if not begin.isdigit():
            return 0, False
        return min(int(begin), size), True

    def _download(self, query: dict[str, str]) -> None:
        target, _share = self.service.open_download(
            self._client_ip(), query.get("share_id", ""), query.get("path", ""), self._token(query)
        )
        size = target.stat().st_size
        filename = quote(target.name.encode("utf-8"))
        start, partial = self._range_start(size)
        if partial and start >= size:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size - start))
            self.send_header("Accept-Ranges", "bytes")
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{filename}")
            self.end_headers()
            remaining = size - start
            with open(target, "rb") as fh:
                if start:
                    fh.seek(start)
                while remaining > 0:
                    chunk = fh.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True


class TransferServer:
    """HTTP 服务封装，端口被占用时自动向后寻找可用端口。"""

    def __init__(self, config: Config, service: ShareService, log: Callable[[str], None] | None = None) -> None:
        self.config = config
        self.service = service
        self.log = log or (lambda _m: None)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0
        self.error: str = ""

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self, port: int | None = None) -> bool:
        self.stop()
        self.error = ""
        handler = type(
            "SigmaHandler",
            (_Handler,),
            {"service": self.service, "log_cb": self.log},
        )
        base = port if port else self.config.http_port
        last_exc: OSError | None = None
        for offset in range(20):
            candidate = base + offset
            try:
                httpd = ThreadingHTTPServer(("0.0.0.0", candidate), handler)
            except OSError as exc:
                last_exc = exc
                continue
            httpd.daemon_threads = True
            httpd.allow_reuse_address = True
            self._httpd = httpd
            self.port = candidate
            self.config.http_port = candidate
            self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.3}, daemon=True)
            self._thread.start()
            self.log(f"共享服务已启动，端口 {candidate}")
            return True
        self.error = f"无法监听端口 {base}+：{last_exc}"
        self.log(self.error)
        return False

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self.port:
            self.log("共享服务已停止")

    def test_bind(self, port: int) -> tuple[bool, str]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("0.0.0.0", port))
            return True, ""
        except OSError as exc:
            return False, str(exc)
        finally:
            sock.close()

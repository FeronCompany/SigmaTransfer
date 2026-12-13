"""访问其它设备的 HTTP 客户端。"""

from __future__ import annotations

import http.client
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

CHUNK = 262_144


class RemoteError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Cancelled(Exception):
    pass


class PeerClient:
    def __init__(self, host: str, port: int, timeout: float = 15.0) -> None:
        self.host = host
        self.port = int(port)
        self.timeout = timeout

    # ---------- 基础请求 ----------
    def _connect(self, timeout: float | None = None) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)

    @staticmethod
    def _parse_error(status: int, raw: bytes) -> RemoteError:
        message = f"HTTP {status}"
        code = "http_error"
        try:
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                message = str(data.get("message") or message)
                code = str(data.get("error") or code)
        except (ValueError, UnicodeDecodeError):
            pass
        return RemoteError(status, code, message)

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        query = ""
        if params:
            pairs = [f"{k}={quote(str(v), safe='')}" for k, v in params.items() if v is not None]
            query = "?" + "&".join(pairs) if pairs else ""
        conn = self._connect(timeout)
        try:
            hdrs = dict(headers or {})
            if body is not None:
                hdrs["Content-Type"] = "application/json; charset=utf-8"
                hdrs["Content-Length"] = str(len(body))
            conn.request(method, path + query, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                raise self._parse_error(resp.status, raw)
            if not raw:
                return {}
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return {}
            return data if isinstance(data, dict) else {}
        except (OSError, http.client.HTTPException) as exc:
            raise RemoteError(0, "network", f"无法连接 {self.host}:{self.port}（{exc}）") from None
        finally:
            conn.close()

    # ---------- 接口 ----------
    def info(self, token: str = "", timeout: float | None = None) -> dict[str, Any]:
        return self._request("GET", "/api/info", {"token": token} if token else None, timeout=timeout or 4.0)

    def ping(self) -> bool:
        try:
            return bool(self._request("GET", "/api/ping", timeout=2.5).get("ok"))
        except RemoteError:
            return False

    def auth(self, code: str) -> dict[str, Any]:
        body = json.dumps({"code": code}).encode("utf-8")
        return self._request("POST", "/api/auth", body=body)

    def list_dir(self, share_id: str, path: str, token: str) -> dict[str, Any]:
        return self._request("GET", "/api/list", {"share_id": share_id, "path": path, "token": token})

    def stat(self, share_id: str, path: str, token: str) -> dict[str, Any]:
        return self._request("GET", "/api/stat", {"share_id": share_id, "path": path, "token": token})

    def mkdir(self, share_id: str, path: str, token: str) -> dict[str, Any]:
        return self._request("POST", "/api/mkdir", {"share_id": share_id, "path": path, "token": token})

    def delete(self, share_id: str, path: str, token: str, recursive: bool = False) -> dict[str, Any]:
        return self._request(
            "DELETE", "/api/file", {"share_id": share_id, "path": path, "token": token, "recursive": "1" if recursive else ""}
        )

    def rename(self, share_id: str, path: str, token: str, new_name: str) -> dict[str, Any]:
        body = json.dumps({"name": new_name}).encode("utf-8")
        return self._request("POST", "/api/rename", {"share_id": share_id, "path": path, "token": token}, body=body)

    # ---------- 传输 ----------
    def download(
        self,
        share_id: str,
        path: str,
        token: str,
        dest: Path,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> Path:
        params = "&".join(
            f"{k}={quote(str(v), safe='')}" for k, v in (("share_id", share_id), ("path", path), ("token", token)) if v
        )
        conn = self._connect(timeout=30.0)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.sigmatmp")
        try:
            conn.request("GET", f"/api/download?{params}", headers={"X-Sigma-Token": token})
            resp = conn.getresponse()
            if resp.status >= 400:
                raise self._parse_error(resp.status, resp.read())
            total = int(resp.getheader("Content-Length") or 0)
            done = 0
            with open(tmp, "wb") as fh:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled("已取消")
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
            os.replace(tmp, dest)
            return dest
        except (OSError, http.client.HTTPException) as exc:
            try:
                tmp.unlink()
            except OSError:
                pass
            if isinstance(exc, RemoteError):
                raise
            raise RemoteError(0, "network", f"下载失败：{exc}") from None
        except Cancelled:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        finally:
            conn.close()

    def upload(
        self,
        share_id: str,
        path: str,
        token: str,
        src: Path,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        size = src.stat().st_size
        params = "&".join(
            f"{k}={quote(str(v), safe='')}" for k, v in (("share_id", share_id), ("path", path), ("token", token)) if v
        )
        conn = self._connect(timeout=60.0)
        try:
            conn.putrequest("PUT", f"/api/upload?{params}")
            conn.putheader("Content-Length", str(size))
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("X-Sigma-Token", token)
            conn.endheaders()
            done = 0
            with open(src, "rb") as fh:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled("已取消")
                    chunk = fh.read(CHUNK)
                    if not chunk:
                        break
                    conn.send(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, size)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                raise self._parse_error(resp.status, raw)
            return json.loads(raw.decode("utf-8")) if raw else {}
        except (OSError, http.client.HTTPException) as exc:
            raise RemoteError(0, "network", f"上传失败：{exc}") from None
        finally:
            conn.close()

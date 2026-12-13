"""访问其它设备的 HTTP 客户端。"""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

CHUNK = 262_144
RETRY_DELAY = 1.5
MAX_RETRIES = 3


class RemoteError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Cancelled(Exception):
    pass


class PauseGate:
    """传输暂停开关：暂停期间让传输线程挂起，继续后从断点接着传。"""

    def __init__(self) -> None:
        self._resume = threading.Event()
        self._resume.set()

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    def pause(self) -> None:
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    def wait(self, cancel: threading.Event | None = None) -> None:
        """暂停时阻塞当前线程，被取消时抛出 Cancelled。"""
        while not self._resume.is_set():
            if cancel is not None and cancel.is_set():
                raise Cancelled("已取消")
            self._resume.wait(0.15)
        if cancel is not None and cancel.is_set():
            raise Cancelled("已取消")


def _is_retryable(exc: Exception) -> bool:
    """网络类错误可重试；明确的业务错误（权限、路径等）不再重试。"""
    if isinstance(exc, RemoteError):
        return exc.status == 0 or exc.status in (408, 425, 429) or exc.status >= 500
    return isinstance(exc, (OSError, http.client.HTTPException))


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
    @staticmethod
    def _cleanup(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass

    @staticmethod
    def _params(share_id: str, path: str, token: str) -> str:
        return "&".join(
            f"{k}={quote(str(v), safe='')}" for k, v in (("share_id", share_id), ("path", path), ("token", token)) if v
        )

    def download(
        self,
        share_id: str,
        path: str,
        token: str,
        dest: Path,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
        pause: PauseGate | None = None,
        retries: int = MAX_RETRIES,
    ) -> Path:
        """下载文件；断线时自动重连并从断点续传，最多重试 retries 次。"""
        params = self._params(share_id, path, token)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.sigmatmp")
        self._cleanup(tmp)
        offset = 0
        attempt = 0
        while True:
            attempt += 1
            try:
                self._download_once(params, token, tmp, offset, progress, cancel, pause)
                break
            except Cancelled:
                self._cleanup(tmp)
                raise
            except Exception as exc:  # noqa: BLE001 - 统一判断是否可重试
                if cancel is not None and cancel.is_set():
                    self._cleanup(tmp)
                    raise Cancelled("已取消") from None
                if attempt > retries or not _is_retryable(exc):
                    self._cleanup(tmp)
                    if isinstance(exc, RemoteError):
                        raise
                    raise RemoteError(0, "network", f"下载失败：{exc}") from None
                # 断线重连：保留已写入分片，从断点续传
                try:
                    offset = tmp.stat().st_size
                except OSError:
                    offset = 0
                try:
                    if pause is not None:
                        pause.wait(cancel)
                except Cancelled:
                    self._cleanup(tmp)
                    raise
                time.sleep(RETRY_DELAY * attempt)
        try:
            os.replace(tmp, dest)
        except OSError as exc:
            self._cleanup(tmp)
            raise RemoteError(0, "io_error", f"保存文件失败：{exc}") from None
        return dest

    def _download_once(
        self,
        params: str,
        token: str,
        tmp: Path,
        offset: int,
        progress: Callable[[int, int], None] | None,
        cancel: threading.Event | None,
        pause: PauseGate | None,
    ) -> None:
        conn = self._connect(timeout=30.0)
        try:
            headers = {"X-Sigma-Token": token}
            if offset > 0:
                headers["Range"] = f"bytes={offset}-"
            conn.request("GET", f"/api/download?{params}", headers=headers)
            resp = conn.getresponse()
            if resp.status >= 400:
                raise self._parse_error(resp.status, resp.read())
            length = int(resp.getheader("Content-Length") or 0)
            if resp.status == 206:
                resume = offset
                total = offset + length
            else:
                resume = 0
                total = length
            done = resume
            if progress:
                progress(done, total)
            with open(tmp, "ab" if resume > 0 else "wb") as fh:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled("已取消")
                    if pause is not None:
                        pause.wait(cancel)
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
            if total and done < total:
                raise http.client.IncompleteRead(b"", total - done)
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
        pause: PauseGate | None = None,
        retries: int = MAX_RETRIES,
    ) -> dict[str, Any]:
        """上传文件；断线时自动重连重传，最多重试 retries 次。"""
        size = src.stat().st_size
        params = self._params(share_id, path, token)
        attempt = 0
        while True:
            attempt += 1
            try:
                return self._upload_once(params, token, src, size, progress, cancel, pause)
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                if cancel is not None and cancel.is_set():
                    raise Cancelled("已取消") from None
                if attempt > retries or not _is_retryable(exc):
                    if isinstance(exc, RemoteError):
                        raise
                    raise RemoteError(0, "network", f"上传失败：{exc}") from None
                if pause is not None:
                    pause.wait(cancel)
                time.sleep(RETRY_DELAY * attempt)
                if progress:
                    progress(0, size)

    def _upload_once(
        self,
        params: str,
        token: str,
        src: Path,
        size: int,
        progress: Callable[[int, int], None] | None,
        cancel: threading.Event | None,
        pause: PauseGate | None,
    ) -> dict[str, Any]:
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
                    if pause is not None:
                        pause.wait(cancel)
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
        finally:
            conn.close()

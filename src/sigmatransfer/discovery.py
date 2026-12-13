"""局域网设备发现：UDP 广播心跳 + 监听。"""

from __future__ import annotations

import json
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from . import APP_NAME, PROTOCOL_VERSION

BEACON_INTERVAL = 2.0
PEER_TIMEOUT = 8.0


@dataclass
class Peer:
    id: str
    name: str
    ip: str
    port: int
    version: str = ""
    last_seen: float = field(default_factory=time.time)

    @property
    def base_url(self) -> str:
        return f"http://{self.ip}:{self.port}"

    @property
    def address(self) -> str:
        return f"{self.ip}:{self.port}"


class Discovery:
    """同时负责广播自己的存在与收集其它设备。"""

    def __init__(
        self,
        device_id: str,
        device_name: str,
        http_port: int,
        udp_port: int,
        on_change: Callable[[], None] | None = None,
        logger: Callable[[str], None] | None = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.http_port = http_port
        self.udp_port = udp_port
        self.on_change = on_change
        self.log = logger or (lambda _msg: None)
        self.peers: dict[str, Peer] = {}
        self.announce = False  # 是否对外广播自己（仅在开启共享时为 True）
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._send_sock: socket.socket | None = None
        self._recv_sock: socket.socket | None = None
        self.error: str = ""

    @property
    def running(self) -> bool:
        return self._recv_sock is not None and not self._stop.is_set()

    # ---------- 生命周期 ----------
    def start(self) -> bool:
        self.stop()
        self._stop.clear()
        self.error = ""
        if not self._open_sockets():
            return False
        for target in (self._broadcast_loop, self._listen_loop, self._cleanup_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        return True

    def _open_sockets(self) -> bool:
        try:
            send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            send_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            send_sock.settimeout(1.0)
            self._send_sock = send_sock

            recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            recv_sock.settimeout(1.0)
            recv_sock.bind(("", self.udp_port))
            self._recv_sock = recv_sock
            return True
        except OSError as exc:
            self.error = f"UDP 端口 {self.udp_port} 不可用：{exc}"
            self._close_sockets()
            return False

    def stop(self) -> None:
        self.announce = False
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.5)
        self._threads.clear()
        self._close_sockets()
        with self._lock:
            self.peers.clear()

    def _close_sockets(self) -> None:
        for sock in (self._send_sock, self._recv_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self._send_sock = None
        self._recv_sock = None

    # ---------- 广播 ----------
    def _beacon_payload(self) -> bytes:
        payload = {
            "app": APP_NAME,
            "v": PROTOCOL_VERSION,
            "id": self.device_id,
            "name": self.device_name,
            "port": self.http_port,
            "ts": int(time.time()),
        }
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _send_packet(self, data: bytes) -> None:
        sock = self._send_sock
        if sock is None:
            return
        for target in ("255.255.255.255", "127.0.0.1"):
            try:
                sock.sendto(data, (target, self.udp_port))
            except OSError:
                pass

    def _broadcast_loop(self) -> None:
        while not self._stop.is_set():
            if self.announce:
                self._send_packet(self._beacon_payload())
            self._stop.wait(BEACON_INTERVAL)

    def set_announce(self, value: bool) -> None:
        """开启共享时对外广播；关闭共享时停止广播并通知对端立即移除本机。"""
        self.announce = bool(value)
        if self.announce:
            self._send_packet(self._beacon_payload())

    def send_bye(self) -> None:
        self.announce = False
        payload = {
            "app": APP_NAME,
            "v": PROTOCOL_VERSION,
            "id": self.device_id,
            "name": self.device_name,
            "port": self.http_port,
            "bye": True,
        }
        self._send_packet(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    # ---------- 监听 ----------
    def _listen_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._recv_sock
            if sock is None:
                return
            try:
                raw, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            self._handle_packet(raw, addr[0])

    def _handle_packet(self, raw: bytes, ip: str) -> None:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(data, dict) or data.get("app") != APP_NAME:
            return
        peer_id = str(data.get("id") or "")
        if not peer_id or peer_id == self.device_id:
            return
        if data.get("bye"):
            with self._lock:
                gone = self.peers.pop(peer_id, None)
            if gone is not None:
                self.log(f"设备 {gone.name} 已停止共享")
                if self.on_change:
                    self.on_change()
            return
        port = data.get("port")
        if not isinstance(port, int):
            return
        changed = False
        with self._lock:
            existing = self.peers.get(peer_id)
            if existing is None:
                self.peers[peer_id] = Peer(
                    id=peer_id,
                    name=str(data.get("name") or ip),
                    ip=ip,
                    port=port,
                    version=str(data.get("v") or ""),
                )
                changed = True
                self.log(f"发现设备 {data.get('name') or ip} ({ip}:{port})")
            else:
                if existing.ip != ip or existing.port != port or existing.name != str(data.get("name") or ip):
                    existing.ip = ip
                    existing.port = port
                    existing.name = str(data.get("name") or ip)
                    changed = True
                existing.last_seen = time.time()
        if changed and self.on_change:
            self.on_change()

    def _cleanup_loop(self) -> None:
        while not self._stop.wait(2.0):
            now = time.time()
            changed = False
            with self._lock:
                for peer_id, peer in list(self.peers.items()):
                    if now - peer.last_seen > PEER_TIMEOUT:
                        del self.peers[peer_id]
                        changed = True
            if changed and self.on_change:
                self.on_change()

    # ---------- 查询 ----------
    def snapshot(self) -> list[Peer]:
        with self._lock:
            return sorted(self.peers.values(), key=lambda p: p.name.lower())

    def get(self, peer_id: str) -> Peer | None:
        with self._lock:
            return self.peers.get(peer_id)

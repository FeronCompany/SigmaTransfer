"""局域网设备发现：UDP 广播心跳 + 监听。"""

from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from . import APP_NAME, PROTOCOL_VERSION
from .network import local_ipv4_addresses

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
        device_name: str,
        http_port: int,
        udp_port: int,
        on_change: Callable[[], None] | None = None,
        logger: Callable[[str], None] | None = None,
    ) -> None:
        # 每次运行使用独立标识，避免拷贝同一份配置的两台机器互相忽略
        self.device_id = uuid.uuid4().hex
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
        self._reply_at: dict[str, float] = {}
        self._targets: list[str] = []
        self._targets_at = 0.0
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

    def _broadcast_targets(self) -> list[str]:
        now = time.time()
        if self._targets and now - self._targets_at < 30.0:
            return self._targets
        targets = {"255.255.255.255", "127.0.0.1"}
        for ip in local_ipv4_addresses():
            parts = ip.split(".")
            if len(parts) == 4 and not ip.startswith("127."):
                # 常见 /24 网段的定向广播，兼顾多网卡/VPN 场景
                targets.add(".".join(parts[:3] + ["255"]))
        self._targets = sorted(targets)
        self._targets_at = now
        return self._targets

    def _send_packet(self, data: bytes) -> None:
        sock = self._send_sock
        if sock is None:
            return
        for target in self._broadcast_targets():
            try:
                sock.sendto(data, (target, self.udp_port))
            except OSError:
                pass

    def _reply_direct(self, ip: str) -> None:
        """把自己的广播直接单播回给来源，解决对方网卡选择错误导致收不到的问题。"""
        if not self.announce:
            return
        now = time.time()
        if now - self._reply_at.get(ip, 0.0) < 4.0:
            return
        self._reply_at[ip] = now
        payload = json.loads(self._beacon_payload().decode("utf-8"))
        payload["direct"] = True
        sock = self._send_sock
        if sock is None:
            return
        try:
            sock.sendto(json.dumps(payload, ensure_ascii=False).encode("utf-8"), (ip, self.udp_port))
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
        if not data.get("direct"):
            self._reply_direct(ip)
        if changed and self.on_change:
            self.on_change()

    def learn(self, items: list[dict[str, Any]] | None) -> bool:
        """学习其他设备通过接口返回的邻居列表（UDP 广播不通时的兜底）。"""
        if not items:
            return False
        now = time.time()
        changed = False
        with self._lock:
            for item in items:
                if not isinstance(item, dict):
                    continue
                peer_id = str(item.get("id") or "")
                ip = str(item.get("ip") or "")
                port = item.get("port")
                if not peer_id or peer_id == self.device_id or not ip or not isinstance(port, int):
                    continue
                name = str(item.get("name") or ip)
                existing = self.peers.get(peer_id)
                if existing is None:
                    self.peers[peer_id] = Peer(id=peer_id, name=name, ip=ip, port=port)
                    changed = True
                    self.log(f"发现设备 {name} ({ip}:{port})")
                else:
                    if existing.ip != ip or existing.port != port or existing.name != name:
                        existing.ip, existing.port, existing.name = ip, port, name
                        changed = True
                    existing.last_seen = now
        if changed and self.on_change:
            self.on_change()
        return changed

    def _cleanup_loop(self) -> None:
        while not self._stop.wait(2.0):
            now = time.time()
            changed = False
            with self._lock:
                for peer_id, peer in list(self.peers.items()):
                    if now - peer.last_seen > PEER_TIMEOUT:
                        del self.peers[peer_id]
                        changed = True
                for ip, stamp in list(self._reply_at.items()):
                    if now - stamp > 60:
                        self._reply_at.pop(ip, None)
            if changed and self.on_change:
                self.on_change()

    # ---------- 查询 ----------
    def snapshot(self) -> list[Peer]:
        with self._lock:
            return sorted(self.peers.values(), key=lambda p: p.name.lower())

    def get(self, peer_id: str) -> Peer | None:
        with self._lock:
            return self.peers.get(peer_id)

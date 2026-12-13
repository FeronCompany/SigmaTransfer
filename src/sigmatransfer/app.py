"""应用上下文：配置、共享服务、HTTP 服务与设备发现的装配。"""

from __future__ import annotations

import queue
import threading
import time

from . import APP_TITLE, APP_VERSION
from .config import Config, app_dir
from .discovery import Discovery
from .server import TransferServer
from .service import ShareService


class AppContext:
    def __init__(self, config: Config | None = None) -> None:
        self.config = config or Config()
        self.log_queue: "queue.Queue[str]" = queue.Queue()
        self.events: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.service = ShareService(self.config, self.log)
        self.service.on_blocked = self._on_blocked
        self.server = TransferServer(self.config, self.service, self.log)
        self.discovery = Discovery(
            device_name=self.config.device_name,
            http_port=self.config.http_port,
            udp_port=self.config.discovery_port,
            on_change=self._on_peers_changed,
            logger=self.log,
        )
        self.service.peer_source = self._known_peers
        self._log_lock = threading.Lock()
        self._log_path = app_dir() / "sigma.log"

    # ---------------- 日志 ----------------
    def log(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        self.log_queue.put(line)
        try:
            with self._log_lock:
                if self._log_path.exists() and self._log_path.stat().st_size > 1_500_000:
                    backup = self._log_path.with_suffix(".old.log")
                    self._log_path.replace(backup)
                with open(self._log_path, "a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        except OSError:
            pass

    # ---------------- 事件 ----------------
    def _known_peers(self) -> list[dict[str, object]]:
        return [
            {"id": p.id, "name": p.name, "ip": p.ip, "port": p.port}
            for p in self.discovery.snapshot()
        ]

    def _on_blocked(self, ip: str, share_id: str) -> None:
        self.events.put(("blocked", {"ip": ip, "share_id": share_id}))

    def _on_peers_changed(self) -> None:
        self.events.put(("peers", None))

    # ---------------- 网络 ----------------
    def start_discovery(self) -> bool:
        """设备发现常驻运行，未开启共享时也能发现并浏览其他设备。"""
        self.discovery.device_name = self.config.device_name
        self.discovery.udp_port = self.config.discovery_port
        if self.discovery.running:
            return True
        if not self.discovery.start():
            self.log(f"设备发现启动失败：{self.discovery.error}")
            return False
        self.log(f"设备发现服务已就绪（UDP {self.config.discovery_port}）")
        return True

    def start_network(self) -> tuple[bool, str]:
        """开启共享：启动 HTTP 服务并对外广播。"""
        if not self.server.start():
            return False, self.server.error
        self.discovery.http_port = self.server.port
        self.discovery.device_name = self.config.device_name
        self.discovery.udp_port = self.config.discovery_port
        self.start_discovery()
        self.discovery.set_announce(True)
        self.log(f"共享已开启（HTTP {self.server.port}，UDP {self.config.discovery_port}）")
        return True, ""

    def stop_sharing(self) -> None:
        """结束共享：停止 HTTP 服务并通知对端移除本机，设备发现继续运行。"""
        self.discovery.send_bye()
        self.server.stop()

    def stop_network(self) -> None:
        if self.server.running:
            self.discovery.send_bye()
        self.discovery.stop()
        self.server.stop()

    def restart_network(self) -> tuple[bool, str]:
        serving = self.server.running
        self.discovery.stop()
        if serving:
            return self.start_network()
        self.server.stop()
        self.start_discovery()
        self.log("设备发现服务已重启（共享仍处于关闭状态）")
        return True, ""

    def shutdown(self) -> None:
        self.stop_network()
        self.config.save()

    @property
    def version(self) -> str:
        return APP_VERSION

    @property
    def title(self) -> str:
        return APP_TITLE

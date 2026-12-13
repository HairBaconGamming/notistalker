from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from PySide6.QtCore import QObject, QProcess, Signal

from .process_adapter import ProcessAdapter


URL_PATTERN = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
REGISTERED_PATTERN = re.compile(r"Registered tunnel connection", re.IGNORECASE)
ERR_LINE_PATTERN = re.compile(r"\bERR\b[^\r\n]*")
ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*m")
VERIFY_TIMEOUT_SECONDS = 90.0
VERIFY_INTERVAL_SECONDS = 2.0
VERIFY_HTTP_TIMEOUT_SECONDS = 8.0
EDGE_REGISTER_WAIT_SECONDS = 8.0
DNS_PROPAGATION_DELAY_SECONDS = 1.0


def _host_resolvable(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return True
    except OSError:
        return False


def _ssl_context() -> ssl.SSLContext:
    """Tạo SSL context dùng CA bundle đi kèm (bản đóng gói không có CA mặc định của OpenSSL)."""
    try:
        import certifi

        bundle = Path(certifi.where())
        if bundle.is_file():
            return ssl.create_default_context(cafile=str(bundle))
    except Exception:
        pass
    return ssl.create_default_context()


def _resolve_via_doh(host: str, context: ssl.SSLContext) -> str:
    """Phân giải DNS qua Cloudflare DoH (1.1.1.1) nếu cache DNS Windows đang giữ NXDOMAIN."""
    query_url = f"https://1.1.1.1/dns-query?name={quote(host, safe='')}&type=A"
    request = Request(
        query_url,
        method="GET",
        headers={
            "Accept": "application/dns-json",
            "User-Agent": "notistalker-tunnel-check",
        },
    )
    try:
        with urlopen(request, timeout=VERIFY_HTTP_TIMEOUT_SECONDS, context=context) as response:
            if int(response.status) != 200:
                return ""
            payload = json.loads(response.read(32 * 1024).decode("utf-8", errors="replace"))
    except Exception:
        return ""
    if not isinstance(payload, dict) or int(payload.get("Status", -1)) != 0:
        return ""
    answers = payload.get("Answer")
    if not isinstance(answers, list):
        return ""
    for answer in answers:
        if isinstance(answer, dict) and int(answer.get("type", 0)) == 1:
            ip = str(answer.get("data") or "").strip()
            if ip:
                return ip
    return ""


def _is_notistalker_health_payload(raw: bytes) -> bool:
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return False
    return isinstance(data, dict) and data.get("ok") is True and data.get("service") == "notistalker"


def _check_health_direct_ip(host: str, ip: str, context: ssl.SSLContext) -> bool:
    conn: http.client.HTTPSConnection | None = None
    try:
        raw_sock = socket.create_connection((ip, 443), timeout=VERIFY_HTTP_TIMEOUT_SECONDS)
        tls_sock = context.wrap_socket(raw_sock, server_hostname=host)
        conn = http.client.HTTPSConnection(host, 443, timeout=VERIFY_HTTP_TIMEOUT_SECONDS, context=context)
        conn.sock = tls_sock
        conn.request(
            "GET",
            "/api/health",
            headers={
                "Host": host,
                "User-Agent": "notistalker-tunnel-check",
                "Cache-Control": "no-cache",
                "Connection": "close",
            },
        )
        response = conn.getresponse()
        body = response.read(4096)
        return int(response.status) == 200 and _is_notistalker_health_payload(body)
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _tunnel_reachable(url: str) -> bool:
    """Kiểm tra tên miền Cloudflare đã phân giải và đã định tuyến thông suốt tới Notistalker."""
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if not host:
        return False
    context = _ssl_context()
    health_url = f"{url.rstrip('/')}/api/health"
    request = Request(
        health_url,
        method="GET",
        headers={
            "User-Agent": "notistalker-tunnel-check",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urlopen(request, timeout=VERIFY_HTTP_TIMEOUT_SECONDS, context=context) as response:
            body = response.read(4096)
            return int(response.status) == 200 and _is_notistalker_health_payload(body)
    except HTTPError:
        return False
    except URLError as error:
        if isinstance(error.reason, socket.gaierror) or not _host_resolvable(host):
            ip = _resolve_via_doh(host, context)
            if ip:
                return _check_health_direct_ip(host, ip, context)
        return False
    except Exception:
        return False


class CloudflareTunnel(QObject):
    urlReady = Signal(str)
    statusChanged = Signal(str, str)
    failed = Signal(str, str)

    def __init__(self, binary: Path, port: int, parent: QObject | None = None):
        super().__init__(parent)
        self.binary = binary
        self.port = port
        self.process: ProcessAdapter | None = None
        self._buffer = bytearray()
        self._url = ""
        self._intentional_stop = False
        self._generation = 0
        self._edge_registered = False
        self._last_error_line = ""
        self._edge_event = threading.Event()
        self._stop_event = threading.Event()

    @property
    def url(self) -> str:
        return self._url

    @property
    def running(self) -> bool:
        return bool(self.process and self.process.state() != QProcess.NotRunning)

    def start(self) -> None:
        if self.running:
            return
        if not isinstance(self.port, int) or not (1 <= self.port <= 65535):
            self.failed.emit("tunnel_invalid_port", "Cổng dịch vụ cục bộ không hợp lệ để mở Cloudflare Tunnel.")
            return
        if not self.binary or not Path(self.binary).is_file():
            self.failed.emit("tunnel_binary_missing", "Không tìm thấy tệp thực thi Cloudflare Tunnel (cloudflared).")
            return

        self._intentional_stop = False
        self._generation += 1
        self._url = ""
        self._edge_registered = False
        self._last_error_line = ""
        self._buffer.clear()
        self._edge_event = threading.Event()
        self._stop_event = threading.Event()

        process = ProcessAdapter(self)
        process.setProcessChannelMode(QProcess.SeparateChannels)
        process.readyReadStandardOutput.connect(self._read_output)
        process.readyReadStandardError.connect(self._read_output)
        process.errorOccurred.connect(self._on_process_error)
        process.finished.connect(self._on_finished)
        self.process = process
        self.statusChanged.emit("starting", "Đang tạo liên kết Cloudflare...")
        # Dùng --protocol http2 (TCP/TLS) thay vì QUIC (UDP 7844) để tránh lỗi mở được URL
        # nhưng tunnel không hoạt động trên các mạng/router/tường lửa chặn hoặc bóp UDP.
        process.start(
            str(self.binary),
            [
                "tunnel",
                "--url",
                f"http://127.0.0.1:{self.port}",
                "--protocol",
                "http2",
                "--no-autoupdate",
            ],
        )
        if not process.waitForStarted(10_000):
            self.failed.emit("tunnel_start_failed", "Không thể khởi động Cloudflare Tunnel.")
            return

    def _read_output(self) -> None:
        if not self.process:
            return
        self._buffer.extend(bytes(self.process.readAllStandardOutput()))
        self._buffer.extend(bytes(self.process.readAllStandardError()))
        if len(self._buffer) > 128 * 1024:
            del self._buffer[: -16 * 1024]
        text = ANSI_PATTERN.sub("", self._buffer.decode("utf-8", errors="replace"))

        err_matches = ERR_LINE_PATTERN.findall(text)
        if err_matches:
            self._last_error_line = err_matches[-1].strip()[:240]

        if not self._edge_registered and REGISTERED_PATTERN.search(text):
            self._edge_registered = True
            self._edge_event.set()
            if self._url:
                self.statusChanged.emit("starting", "Đang xác minh liên kết Cloudflare...")

        if not self._url:
            match = URL_PATTERN.search(text)
            if not match:
                return
            candidate = match.group(0)
            parsed = urlsplit(candidate)
            if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".trycloudflare.com"):
                return
            self._url = candidate
            self.statusChanged.emit("starting", "Đang kết nối tới máy chủ Cloudflare...")
            self._start_verification(candidate, self._generation, self._edge_event, self._stop_event)

    def _start_verification(
        self,
        url: str,
        generation: int,
        edge_event: threading.Event,
        stop_event: threading.Event,
    ) -> None:
        worker = threading.Thread(
            target=self._verify_tunnel,
            args=(url, generation, edge_event, stop_event),
            name="notistalker-tunnel-verify",
            daemon=True,
        )
        worker.start()

    def _verify_tunnel(
        self,
        url: str,
        generation: int,
        edge_event: threading.Event,
        stop_event: threading.Event,
    ) -> None:
        """Chỉ báo sẵn sàng khi tunnel đã đăng ký với Cloudflare và trả lời end-to-end.

        cloudflared in URL ngay khi cấp tên miền, trước khi kết nối edge và bản ghi DNS
        sẵn sàng. Chờ kết nối edge hoàn tất trước khi kiểm tra HTTP giúp tránh cache
        NXDOMAIN trên Windows và đảm bảo điện thoại quét QR kết nối được ngay.
        """
        deadline = time.monotonic() + VERIFY_TIMEOUT_SECONDS
        edge_event.wait(timeout=EDGE_REGISTER_WAIT_SECONDS)
        if generation != self._generation or stop_event.is_set():
            return
        stop_event.wait(timeout=DNS_PROPAGATION_DELAY_SECONDS)

        while generation == self._generation and not stop_event.is_set():
            if _tunnel_reachable(url):
                if generation != self._generation or stop_event.is_set():
                    return
                self.urlReady.emit(url)
                self.statusChanged.emit("online", "Điện thoại có thể quét mã QR để kết nối.")
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            stop_event.wait(timeout=min(VERIFY_INTERVAL_SECONDS, remaining))

        if generation != self._generation or stop_event.is_set():
            return
        detail = f" ({self._last_error_line})" if self._last_error_line else ""
        self.failed.emit(
            "tunnel_unverified",
            f"Chưa xác minh được liên kết Cloudflare{detail}. Hãy kiểm tra mạng/tường lửa rồi tắt và bật lại truy cập điện thoại.",
        )

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        if not self._intentional_stop:
            self._generation += 1
            self._stop_event.set()
            self.failed.emit("tunnel_process_error", f"Cloudflare Tunnel gặp lỗi: {error.name}")

    def _on_finished(self, code: int, status: QProcess.ExitStatus) -> None:
        self._generation += 1
        self._stop_event.set()
        if self._intentional_stop:
            self.statusChanged.emit("stopped", "Đã tắt truy cập từ điện thoại.")
            return
        detail = f" ({self._last_error_line})" if self._last_error_line else ""
        self.failed.emit("tunnel_stopped", f"Cloudflare Tunnel đã dừng (mã {code}){detail}.")

    def stop(self) -> None:
        self._intentional_stop = True
        self._generation += 1
        self._edge_event.set()
        self._stop_event.set()
        process = self.process
        self.process = None
        self._url = ""
        self._edge_registered = False
        self._buffer.clear()
        if process and process.state() != QProcess.NotRunning:
            process.terminate()
            if not process.waitForFinished(3000):
                process.kill()
                process.waitForFinished(3000)
        self.statusChanged.emit("stopped", "Đã tắt truy cập từ điện thoại.")
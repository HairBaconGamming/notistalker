from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import threading
import time
import unicodedata
import uuid
from collections import deque
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlsplit

from PySide6.QtCore import QObject, Signal

from .paths import AppPaths
from .security import atomic_write, decrypt_json, encrypt_json, restrict_path_permissions
from .storage import Storage


LOG = logging.getLogger("notistalker.remote")
MIB = 1024 * 1024
ACCESS_TTL_SECONDS = 30 * 60
REFRESH_TTL_SECONDS = 30 * 24 * 60 * 60
PAIRING_TTL_SECONDS = 5 * 60
MAX_DEVICES = 10
MAX_JSON_BYTES = 16 * 1024
MAX_CONVERSATIONS = 100
MAX_MESSAGE_LIMIT = 100
DEVICE_SEEN_PERSIST_MS = 300_000
GZIP_MIN_BYTES = 512
LINK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,80}$")
INSTALLATION_ID_PATTERN = re.compile(r"^devinstall_[A-Za-z0-9_-]{20,50}$")
HASH_PATTERN = re.compile(r"^[a-f0-9]{64}$")
TUNNEL_HOST_PATTERN = re.compile(r"^[a-z0-9-]+\.trycloudflare\.com$")
STATIC_FILES = {
    "": ("index.html", "text/html; charset=utf-8"),
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "styles.css": ("styles.css", "text/css; charset=utf-8"),
    "sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "icon.svg": ("icon.svg", "image/svg+xml"),
    "icon-192.png": ("icon-192.png", "image/png"),
    "icon-512.png": ("icon-512.png", "image/png"),
}
KIND_LABELS = {
    "image": "Ảnh",
    "sticker": "Sticker",
    "file": "Tệp",
    "video": "Video",
    "audio": "Âm thanh",
    "unknown": "Tin nhắn",
}


class RemoteError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(slots=True)
class _StaticAsset:
    raw: bytes
    gzip: bytes | None = None
    etag: str = ""
    gzip_etag: str = ""


class RateLimitError(RemoteError):
    def __init__(self) -> None:
        super().__init__(HTTPStatus.TOO_MANY_REQUESTS, "rate_limited", "Bạn đang thao tác quá nhanh. Hãy thử lại sau ít phút.")


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _etag_matches(header_value: str, etag: str) -> bool:
    for candidate in header_value.split(","):
        value = candidate.strip()
        if value == "*":
            return True
        if value.startswith("W/"):
            value = value[2:].strip()
        if value == etag.removeprefix("W/"):
            return True
    return False


def _accepts_gzip(header_value: str) -> bool:
    qualities: dict[str, float] = {}
    for part in header_value.lower().split(","):
        fields = [field.strip() for field in part.split(";")]
        coding = fields[0]
        if not coding:
            continue
        quality = 1.0
        for field in fields[1:]:
            if field.startswith("q="):
                try:
                    quality = max(0.0, min(1.0, float(field[2:])))
                except ValueError:
                    quality = 0.0
        qualities[coding] = quality
    if "gzip" in qualities:
        return qualities["gzip"] > 0
    return qualities.get("*", 0.0) > 0


def _is_gzip_type(content_type: str) -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    return mime in {"text/html", "text/javascript", "text/css", "application/json", "application/manifest+json"}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _new_token() -> str:
    return secrets.token_urlsafe(32)


def _safe_device_name(value: Any) -> str:
    if not isinstance(value, str):
        raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_device", "Tên thiết bị không hợp lệ.")
    cleaned = " ".join(value.split())
    if not cleaned:
        cleaned = "Điện thoại"
    if len(cleaned) > 80:
        raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_device", "Tên thiết bị tối đa 80 ký tự.")
    return cleaned


def _safe_installation_id(value: Any) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not INSTALLATION_ID_PATTERN.fullmatch(value):
        raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_device", "Mã thiết bị không hợp lệ.")
    return value


def _encode_cursor(values: tuple[int, int, str]) -> str:
    raw = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value: str) -> tuple[int, int, str] | None:
    if not value:
        return None
    if len(value) > 512:
        raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_cursor", "Điểm tiếp tục không hợp lệ.")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        values = json.loads(raw)
        if not isinstance(values, list) or len(values) != 3:
            raise ValueError
        timestamp, received, message_id = values
        if not isinstance(timestamp, int) or not isinstance(received, int) or not isinstance(message_id, str):
            raise ValueError
        if timestamp < 0 or received < 0 or not message_id or len(message_id) > 512:
            raise ValueError
        return timestamp, received, message_id
    except Exception as error:
        raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_cursor", "Điểm tiếp tục không hợp lệ.") from error


def _encode_conversation_cursor(values: tuple[int, str]) -> str:
    raw = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_conversation_cursor(value: str) -> tuple[int, str] | None:
    if not value:
        return None
    if len(value) > 512:
        raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_cursor", "Điểm tiếp tục không hợp lệ.")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        values = json.loads(raw)
        if not isinstance(values, list) or len(values) != 2:
            raise ValueError
        timestamp, thread_id = values
        if not isinstance(timestamp, int) or timestamp < 0 or not isinstance(thread_id, str) or not thread_id or len(thread_id) > 512:
            raise ValueError
        return timestamp, thread_id
    except Exception as error:
        raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_cursor", "Điểm tiếp tục không hợp lệ.") from error


def _safe_quote(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    text = str(value.get("text") or "")
    sender = str(value.get("senderName") or "")
    if not text and not sender:
        return None
    return {"text": text, "senderName": sender}


def _ascii_download_filename(value: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    filename = normalized.encode("ascii", "ignore").decode("ascii")
    filename = filename.replace("\\", "_").replace("/", "_")
    filename = re.sub(r"[^A-Za-z0-9._ -]", "_", filename)
    filename = re.sub(r"[\s_]+", "_", filename).strip("._- ")
    if not filename:
        return "download"
    if len(filename) <= 120:
        return filename
    dot = filename.rfind(".")
    suffix = filename[dot:] if 0 < dot <= len(filename) - 1 and len(filename) - dot <= 24 else ""
    stem = filename[: -len(suffix)] if suffix else filename
    return f"{stem[: 120 - len(suffix)].rstrip('._- ')}{suffix}" or "download"


def _public_device(device: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in device.items()
        if not key.endswith("Hash") and key != "installationId"
    }


def _host_and_port(netloc: str, default_port: int | None = None) -> tuple[str, int | None]:
    parsed = urlsplit(f"//{netloc.strip().lower()}")
    hostname = parsed.hostname or ""
    port = parsed.port if parsed.port is not None else default_port
    return hostname, port


class RemoteAccessService(QObject):
    devicesChanged = Signal(object)
    readStateChanged = Signal()
    commandRequested = Signal(str)
    mediaDownloadRequested = Signal(str)
    settingsRequested = Signal(object)
    serverError = Signal(str)

    def __init__(
        self,
        paths: AppPaths,
        secrets_store: Any,
        storage: Storage,
        account_id: str,
        settings_provider: Callable[[], Any],
        state_provider: Callable[[], dict[str, Any]],
        public_url_provider: Callable[[], str] | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.paths = paths
        self.storage = storage
        self.account_id = account_id
        self.settings_provider = settings_provider
        self.state_provider = state_provider
        self.public_url_provider = public_url_provider or (lambda: "")
        self.key = secrets_store.key("remote-access")
        self.state_file = paths.sessions_dir / "remote-access.json"
        self._state_error = ""
        self._lock = threading.RLock()
        self._static_cache_lock = threading.Lock()
        self._static_cache: dict[tuple[str, int], _StaticAsset] = {}
        self._last_seen_persisted: dict[str, int] = {}
        self._device_state_dirty = False
        self._state = self._load_state()
        self._last_seen_persisted = {
            str(device["id"]): int(device["lastSeenAt"]) for device in self._state["devices"]
        }
        self._pairing_token: str | None = None
        self._pairing_expires_at = 0.0
        self._server: RemoteHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._rate_lock = threading.Lock()
        self._rate_events: dict[str, deque[float]] = {}
        self._settings_condition = threading.Condition()
        self._settings_pending: set[str] = set()
        self._settings_results: dict[str, tuple[bool, str]] = {}
        self._capture_state = {"state": "stopped", "message": "Chưa kết nối"}

    @property
    def link_id(self) -> str:
        return str(self._state["linkId"])

    @property
    def available(self) -> bool:
        return not self._state_error

    @property
    def unavailable_message(self) -> str:
        return self._state_error

    @property
    def port(self) -> int:
        return int(self._server.server_address[1]) if self._server else 0

    def set_account(self, account_id: str) -> None:
        """Point the mobile API at another local account without restarting the link."""
        with self._lock:
            self.account_id = str(account_id or "")

    def _load_state(self) -> dict[str, Any]:
        if not self.state_file.exists():
            state = {"version": 1, "linkId": secrets.token_urlsafe(24), "devices": []}
            self._state = state
            self._save_locked()
            return state
        try:
            envelope = json.loads(self.state_file.read_text(encoding="utf-8"))
            if envelope.get("version") != 1:
                raise ValueError("version")
            payload = base64.b64decode(envelope["payload"], validate=True)
            state = decrypt_json(self.key, payload, b"notistalker-remote-access-v1")
            link_id = state.get("linkId")
            devices = state.get("devices")
            if not isinstance(link_id, str) or not LINK_ID_PATTERN.fullmatch(link_id):
                raise ValueError("link_id")
            if not isinstance(devices, list) or len(devices) > MAX_DEVICES:
                raise ValueError("devices")
            validated: list[dict[str, Any]] = []
            for device in devices:
                if not isinstance(device, dict):
                    raise ValueError("device")
                device_id = device.get("id")
                name = device.get("name")
                access_hash = device.get("accessHash")
                refresh_hash = device.get("refreshHash")
                access_expires = device.get("accessExpiresAt")
                refresh_expires = device.get("refreshExpiresAt")
                created = device.get("createdAt")
                last_seen = device.get("lastSeenAt")
                installation_id = device.get("installationId", "")
                if (
                    not isinstance(device_id, str)
                    or not re.fullmatch(r"dev_[A-Za-z0-9_-]{12,40}", device_id)
                    or not isinstance(name, str)
                    or not name
                    or len(name) > 80
                    or not isinstance(access_hash, str)
                    or not HASH_PATTERN.fullmatch(access_hash)
                    or not isinstance(refresh_hash, str)
                    or not HASH_PATTERN.fullmatch(refresh_hash)
                    or not isinstance(access_expires, int)
                    or not isinstance(refresh_expires, int)
                    or not isinstance(created, int)
                    or not isinstance(last_seen, int)
                    or not isinstance(installation_id, str)
                    or (installation_id and not INSTALLATION_ID_PATTERN.fullmatch(installation_id))
                ):
                    raise ValueError("device_fields")
                validated.append(
                    {
                        "id": device_id,
                        "name": name,
                        "accessHash": access_hash,
                        "refreshHash": refresh_hash,
                        "accessExpiresAt": access_expires,
                        "refreshExpiresAt": refresh_expires,
                        "createdAt": created,
                        "lastSeenAt": last_seen,
                        "installationId": installation_id,
                    }
                )
            return {"version": 1, "linkId": link_id, "devices": validated}
        except Exception as error:
            LOG.error("Không đọc được dữ liệu thiết bị remote: %s", type(error).__name__)
            self._state_error = "Dữ liệu thiết bị remote bị hỏng; truy cập từ điện thoại đã bị chặn."
            return {"version": 1, "linkId": secrets.token_urlsafe(24), "devices": []}

    def _save_locked(self) -> None:
        if self._state_error:
            raise RuntimeError(self._state_error)
        envelope = {
            "version": 1,
            "payload": base64.b64encode(
                encrypt_json(self.key, self._state, b"notistalker-remote-access-v1")
            ).decode(),
        }
        atomic_write(self.state_file, json.dumps(envelope, separators=(",", ":")).encode())
        restrict_path_permissions(self.state_file)
        self._device_state_dirty = False
        self._last_seen_persisted = {
            str(device["id"]): int(device["lastSeenAt"]) for device in self._state["devices"]
        }

    def _prune_locked(self) -> bool:
        now = time.time()
        before = len(self._state["devices"])
        self._state["devices"] = [
            device
            for device in self._state["devices"]
            if int(device["refreshExpiresAt"]) > now or int(device["accessExpiresAt"]) > now
        ]
        return len(self._state["devices"]) != before

    def start(self) -> int:
        if self._state_error:
            raise RuntimeError(self._state_error)
        with self._lock:
            if self._server:
                return self.port
            server = RemoteHTTPServer(("127.0.0.1", 0), self)
            self._server = server
            self._thread = threading.Thread(target=server.serve_forever, name="notistalker-remote", daemon=True)
            self._thread.start()
            return server.server_address[1]

    def stop(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._pairing_token = None
        if server:
            server.shutdown()
            server.server_close()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._lock:
            if self._device_state_dirty and not self._state_error:
                try:
                    self._save_locked()
                except Exception as error:
                    LOG.error("Không lưu được trạng thái thiết bị remote khi dừng: %s", type(error).__name__)
        with self._settings_condition:
            for request_id in self._settings_pending:
                self._settings_results[request_id] = (False, "Ứng dụng đang dừng nên chưa thể lưu cài đặt.")
            self._settings_condition.notify_all()

    def complete_settings(self, request_id: str, error: str = "") -> None:
        with self._settings_condition:
            if request_id in self._settings_pending:
                self._settings_results[request_id] = (not error, error[:300])
                self._settings_condition.notify_all()

    def create_pairing(self) -> str:
        if self._state_error:
            raise RuntimeError(self._state_error)
        with self._lock:
            self._prune_locked()
            token = _new_token()
            self._pairing_token = token
            self._pairing_expires_at = time.time() + PAIRING_TTL_SECONDS
            return token

    def pairing_expires_at(self) -> float:
        with self._lock:
            return self._pairing_expires_at

    def invalidate_pairing(self) -> None:
        with self._lock:
            self._pairing_token = None
            self._pairing_expires_at = 0.0

    def pairing_url(self, public_url: str, token: str) -> str:
        return f"{public_url.rstrip('/')}/r/{self.link_id}/#pair={quote(token, safe='')}"

    def _issue_tokens_locked(self, device: dict[str, Any]) -> tuple[str, str]:
        access = _new_token()
        refresh = _new_token()
        now = time.time()
        device["accessHash"] = _token_hash(access)
        device["refreshHash"] = _token_hash(refresh)
        device["accessExpiresAt"] = int(now + ACCESS_TTL_SECONDS)
        device["refreshExpiresAt"] = int(now + REFRESH_TTL_SECONDS)
        device["lastSeenAt"] = _now_ms()
        return access, refresh

    def pair(self, token: str, device_name: Any, device_id: str = "") -> dict[str, Any]:
        if self._state_error:
            raise RemoteError(HTTPStatus.SERVICE_UNAVAILABLE, "remote_unavailable", "Truy cập điện thoại đang bị tắt do dữ liệu bảo mật không hợp lệ.")
        if not isinstance(token, str) or len(token) > 128:
            raise RemoteError(HTTPStatus.UNAUTHORIZED, "invalid_pairing", "Mã ghép không hợp lệ hoặc đã hết hạn.")
        name = _safe_device_name(device_name)
        installation_id = _safe_installation_id(device_id)
        with self._lock:
            expected = self._pairing_token
            if not expected or time.time() >= self._pairing_expires_at or not hmac.compare_digest(token, expected):
                self._pairing_token = None
                raise RemoteError(HTTPStatus.UNAUTHORIZED, "invalid_pairing", "Mã ghép không hợp lệ hoặc đã hết hạn.")
            self._pairing_token = None
            self._prune_locked()
            if installation_id:
                self._state["devices"] = [
                    device for device in self._state["devices"] if device.get("installationId") != installation_id
                ]
            else:
                same_name = [device for device in self._state["devices"] if device.get("name") == name]
                if same_name:
                    oldest = min(same_name, key=lambda device: int(device["createdAt"]))
                    self._state["devices"] = [device for device in self._state["devices"] if device["id"] != oldest["id"]]
            if len(self._state["devices"]) >= MAX_DEVICES:
                raise RemoteError(HTTPStatus.CONFLICT, "device_limit", "Đã đạt giới hạn thiết bị. Hãy thu hồi một thiết bị cũ trên máy Windows.")
            now = _now_ms()
            device = {
                "id": f"dev_{secrets.token_urlsafe(18)}",
                "name": name,
                "createdAt": now,
                "lastSeenAt": now,
                "installationId": installation_id,
            }
            access, refresh = self._issue_tokens_locked(device)
            self._state["devices"].append(device)
            self._save_locked()
            summary = {"id": device["id"], "name": device["name"], "createdAt": device["createdAt"], "lastSeenAt": device["lastSeenAt"]}
        self.devicesChanged.emit(self.devices())
        return {"device": summary, "access": access, "refresh": refresh, "expiresIn": ACCESS_TTL_SECONDS}

    def _find_device_locked(self, token: str, field: str) -> dict[str, Any] | None:
        if not token or len(token) > 128:
            return None
        digest = _token_hash(token)
        expiry_field = "accessExpiresAt" if field == "accessHash" else "refreshExpiresAt"
        now = time.time()
        for device in self._state["devices"]:
            stored = str(device[field])
            if hmac.compare_digest(digest, stored) and int(device[expiry_field]) > now:
                return device
        return None

    def authenticate(self, access_token: str) -> dict[str, Any] | None:
        with self._lock:
            self._prune_locked()
            device = self._find_device_locked(access_token, "accessHash")
            if not device:
                return None
            now = _now_ms()
            if now - int(device["lastSeenAt"]) >= 30_000:
                device["lastSeenAt"] = now
                self._device_state_dirty = True
                last_persisted = self._last_seen_persisted.get(str(device["id"]), 0)
                if now - last_persisted >= DEVICE_SEEN_PERSIST_MS:
                    self._save_locked()
            return _public_device(device)

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        with self._lock:
            self._prune_locked()
            device = self._find_device_locked(refresh_token, "refreshHash")
            if not device:
                raise RemoteError(HTTPStatus.UNAUTHORIZED, "invalid_session", "Phiên đã hết hạn. Hãy ghép lại thiết bị.")
            access, refresh = self._issue_tokens_locked(device)
            self._save_locked()
            summary = _public_device(device)
        return {"device": summary, "access": access, "refresh": refresh, "expiresIn": ACCESS_TTL_SECONDS}

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            before = len(self._state["devices"])
            self._state["devices"] = [device for device in self._state["devices"] if device["id"] != device_id]
            changed = len(self._state["devices"]) != before
            if changed:
                self._save_locked()
        if changed:
            self.devicesChanged.emit(self.devices())
        return changed

    def revoke_all(self) -> None:
        with self._lock:
            self._state["devices"] = []
            self._pairing_token = None
            self._pairing_expires_at = 0.0
            self._save_locked()
        self.devicesChanged.emit([])

    def devices(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_locked()
            return [
                {
                    "id": device["id"],
                    "name": device["name"],
                    "createdAt": int(device["createdAt"]),
                    "lastSeenAt": int(device["lastSeenAt"]),
                }
                for device in self._state["devices"]
            ]

    def set_capture_state(self, state: str, message: str) -> None:
        self._capture_state = {"state": state, "message": message}

    def check_rate(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._rate_lock:
            if len(self._rate_events) > 2048:
                self._rate_events.pop(next(iter(self._rate_events)))
            events = self._rate_events.setdefault(key, deque())
            while events and events[0] < cutoff:
                events.popleft()
            if len(events) >= limit:
                raise RateLimitError()
            events.append(now)

    def bootstrap(self, device: dict[str, Any]) -> dict[str, Any]:
        settings = self.settings_provider()
        account = self.storage.get_account(self.account_id) or {}
        capture = self.state_provider()
        return {
            "accountName": str(account.get("display_name") or "Tài khoản Zalo"),
            "summary": {**self.storage.archive_summary(self.account_id), "unread": self.storage.unread_count(self.account_id)},
            "capture": {
                "state": str(capture.get("state") or self._capture_state["state"]),
                "message": str(capture.get("message") or self._capture_state["message"]),
            },
            "limits": {
                "imageLimit": int(settings.image_limit),
                "fileLimit": int(settings.file_limit),
                "videoLimit": int(settings.video_limit),
            },
            "device": {"id": device["id"], "name": device["name"]},
            "publicUrl": self.public_url_provider(),
            "serverTime": _now_ms(),
        }

    def conversations(
        self,
        query: str,
        recalled_only: bool,
        limit: int,
        before: tuple[int, str] | None,
        unread_only: bool = False,
    ) -> dict[str, Any]:
        cleaned = query.strip()
        rows = self.storage.list_conversations(
            self.account_id,
            limit=limit + 1,
            before=before,
            recalled_only=recalled_only,
            search_query=cleaned,
            unread_only=unread_only,
        )
        has_more = len(rows) > limit
        rows = rows[:limit]
        result: list[dict[str, Any]] = []
        for conversation in rows:
            name = str(conversation.get("name") or "Hội thoại")
            if int(conversation.get("last_recalled") or 0):
                preview = "Tin nhắn đã thu hồi"
            else:
                preview = str(conversation.get("last_text") or KIND_LABELS.get(str(conversation.get("last_kind")), "Tin nhắn"))
                sender = str(conversation.get("last_sender_name") or "")
                if conversation.get("kind") == "group" and sender:
                    preview = f"{sender}: {preview}"
            result.append(
                {
                    "threadId": str(conversation["thread_id"]),
                    "name": name,
                    "kind": str(conversation.get("kind") or "user"),
                    "avatarHash": str(conversation.get("avatar_sha256") or ""),
                    "memberCount": int(conversation.get("member_count") or 0),
                    "memberAvatarHashes": [
                        str(m["sha256"])
                        for m in (conversation.get("member_avatars") or [])
                        if isinstance(m, dict) and m.get("sha256")
                    ],
                    "lastMessage": preview,
                    "lastTimestamp": int(conversation.get("last_ts_ms") or conversation.get("last_event_at_ms") or 0),
                    "messageCount": int(conversation.get("message_count") or 0),
                    "recalledCount": int(conversation.get("recalled_count") or 0),
                    "unreadCount": int(conversation.get("unread_count") or 0),
                }
            )
        next_cursor = ""
        if has_more and rows:
            last = rows[-1]
            next_cursor = _encode_conversation_cursor((int(last["last_event_at_ms"]), str(last["thread_id"])))
        return {"items": result, "nextCursor": next_cursor, "hasMore": has_more}

    def messages(
        self,
        thread_id: str,
        limit: int,
        before: tuple[int, int, str] | None,
        recalled_only: bool,
        search_query: str,
    ) -> dict[str, Any]:
        stored = self.storage.list_messages(
            self.account_id,
            thread_id,
            limit=limit + 1,
            before=before,
            recalled_only=recalled_only,
            search_query=search_query,
        )
        has_more = len(stored) > limit
        stored = stored[-limit:]
        media_map = self.storage.list_public_media_for_messages(
            self.account_id, [str(message["message_id"]) for message in stored]
        )
        items: list[dict[str, Any]] = []
        for message in stored:
            message_id = str(message["message_id"])
            items.append(
                {
                    "id": message_id,
                    "sender": str(message.get("sender_name") or "Người gửi"),
                    "senderAvatarHash": str(message.get("sender_avatar_sha256") or ""),
                    "senderIsAdmin": bool(message.get("sender_is_admin")),
                    "text": str(message.get("text") or ""),
                    "kind": str(message.get("kind") or "unknown"),
                    "timestamp": int(message.get("server_ts_ms") or message.get("received_at_ms") or 0),
                    "receivedTimestamp": int(message.get("received_at_ms") or 0),
                    "isRecalled": bool(message.get("is_recalled")),
                    "recalledAt": int(message.get("recalled_at_ms") or 0),
                    "isRead": bool(message.get("is_read", 1)),
                    "isSelf": bool(message.get("is_self", 0)) or str(message.get("direction") or "") == "outgoing",
                    "direction": str(message.get("direction") or "incoming"),
                    "deliveryStatus": str(message.get("delivery_status") or "received"),
                    "readAt": int(message.get("read_at_ms") or 0),
                    "quote": _safe_quote(message.get("quote")),
                    "reactions": message.get("reactions") or [],
                    "media": media_map.get(message_id, []),
                }
            )
        next_cursor = ""
        if has_more and items:
            oldest = items[0]
            next_cursor = _encode_cursor((oldest["timestamp"], oldest["receivedTimestamp"], oldest["id"]))
        return {"items": items, "nextCursor": next_cursor, "hasMore": has_more}

    def set_thread_read(self, thread_id: str, is_read: bool) -> int:
        changed = self.storage.mark_thread_read(self.account_id, thread_id) if is_read else self.storage.mark_thread_unread(self.account_id, thread_id)
        if not changed and not self.storage.conversation_exists(self.account_id, thread_id):
            raise RemoteError(HTTPStatus.NOT_FOUND, "thread_not_found", "Không tìm thấy hội thoại.")
        if changed:
            self.readStateChanged.emit()
        return changed

    def set_message_read(self, message_id: str, is_read: bool) -> int:
        changed = self.storage.mark_message_read(self.account_id, message_id, is_read)
        if changed:
            self.readStateChanged.emit()
        return changed

    def set_all_read(self) -> int:
        changed = self.storage.mark_all_read(self.account_id)
        if changed:
            self.readStateChanged.emit()
        return changed

    def update_settings(self, changes: dict[str, Any]) -> dict[str, int]:
        limits: dict[str, int] = {}
        for key, maximum in (("imageLimit", 1024), ("fileLimit", 4096), ("videoLimit", 8192)):
            value = changes.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_limit", f"Giới hạn {key} không hợp lệ.")
            limits[key] = value * MIB
        request_id = uuid.uuid4().hex
        with self._settings_condition:
            self._settings_pending.add(request_id)
        self.settingsRequested.emit({"requestId": request_id, "changes": limits})
        try:
            with self._settings_condition:
                completed = self._settings_condition.wait_for(
                    lambda: request_id in self._settings_results,
                    timeout=10,
                )
                if not completed:
                    raise RemoteError(HTTPStatus.GATEWAY_TIMEOUT, "settings_timeout", "Máy Windows chưa xác nhận lưu cài đặt.")
                success, message = self._settings_results[request_id]
            if not success:
                raise RemoteError(HTTPStatus.INTERNAL_SERVER_ERROR, "settings_failed", message or "Không thể lưu cài đặt.")
            return limits
        finally:
            with self._settings_condition:
                self._settings_pending.discard(request_id)
                self._settings_results.pop(request_id, None)

    def static_asset(self, path: Path, *, use_gzip: bool, compressible: bool) -> tuple[bytes, str, bool]:
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError as error:
            raise RemoteError(HTTPStatus.NOT_FOUND, "not_found", "Không tìm thấy tài nguyên.") from error
        cache_key = (str(path), mtime_ns)
        with self._static_cache_lock:
            asset = self._static_cache.get(cache_key)
            if asset is None:
                try:
                    raw = path.read_bytes()
                except OSError as error:
                    raise RemoteError(HTTPStatus.NOT_FOUND, "not_found", "Không tìm thấy tài nguyên.") from error
                asset = _StaticAsset(raw=raw, etag=f'"{hashlib.sha256(raw).hexdigest()}"')
                for old_key in [key for key in self._static_cache if key[0] == cache_key[0]]:
                    self._static_cache.pop(old_key, None)
                self._static_cache[cache_key] = asset
            if use_gzip and compressible and len(asset.raw) > GZIP_MIN_BYTES:
                if asset.gzip is None:
                    asset.gzip = gzip.compress(asset.raw, compresslevel=6, mtime=0)
                    asset.gzip_etag = f'"{hashlib.sha256(asset.gzip).hexdigest()}"'
                return asset.gzip, asset.gzip_etag, True
            return asset.raw, asset.etag, False

    def request_media_download(self, media_id: str) -> dict[str, str]:
        if not isinstance(media_id, str) or not HASH_PATTERN.fullmatch(media_id):
            raise RemoteError(HTTPStatus.NOT_FOUND, "media_unavailable", "Tệp không khả dụng.")
        media = self.storage.get_public_media(media_id, self.account_id)
        if not media:
            raise RemoteError(HTTPStatus.NOT_FOUND, "media_unavailable", "Tệp không khả dụng.")
        self.mediaDownloadRequested.emit(media_id)
        return {"mediaId": media_id, "state": str(media.get("state") or "")}

    def media_file(self, media_id: str) -> tuple[Path, dict[str, Any]]:
        media = self.storage.get_public_media(media_id, self.account_id)
        if not media or media.get("state") != "downloaded" or not media.get("relative_path"):
            raise RemoteError(HTTPStatus.NOT_FOUND, "media_unavailable", "Tệp chưa được tải hoặc không còn khả dụng.")
        root = self.paths.media_dir.resolve()
        path = (root / str(media["relative_path"])).resolve()
        try:
            path.relative_to(root)
        except ValueError as error:
            raise RemoteError(HTTPStatus.NOT_FOUND, "media_unavailable", "Tệp không khả dụng.") from error
        if not path.is_file():
            raise RemoteError(HTTPStatus.NOT_FOUND, "media_unavailable", "Tệp không còn trên máy Windows.")
        return path, media

    def avatar_file(self, sha256_hex: str) -> Path:
        if not HASH_PATTERN.fullmatch(sha256_hex):
            raise RemoteError(HTTPStatus.NOT_FOUND, "avatar_unavailable", "Ảnh đại diện không khả dụng.")
        row = self.storage.get_avatar_by_hash(sha256_hex)
        if not row or not row.get("relative_path"):
            raise RemoteError(HTTPStatus.NOT_FOUND, "avatar_unavailable", "Ảnh đại diện chưa được lưu.")
        root = self.paths.media_dir.resolve()
        path = (root / str(row["relative_path"])).resolve()
        try:
            path.relative_to(root)
        except ValueError as error:
            raise RemoteError(HTTPStatus.NOT_FOUND, "avatar_unavailable", "Ảnh đại diện không khả dụng.") from error
        if not path.is_file():
            raise RemoteError(HTTPStatus.NOT_FOUND, "avatar_unavailable", "Ảnh đại diện không còn trên máy Windows.")
        return path


class RemoteHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], service: RemoteAccessService):
        self.service = service
        super().__init__(address, RemoteRequestHandler)


class RemoteRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Notistalker"
    sys_version = ""
    timeout = 60

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._head_only = False
        self._body_consumed = True
        super().__init__(*args, **kwargs)

    @property
    def service(self) -> RemoteAccessService:
        return self.server.service  # type: ignore[attr-defined]

    @property
    def base_path(self) -> str:
        return f"/r/{self.service.link_id}"

    def log_message(self, _format: str, *args: Any) -> None:
        return

    def _write_body(self, payload: bytes) -> None:
        if self._head_only:
            return
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if self._is_secure_request():
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()

    def _host(self) -> str:
        return str(self.headers.get("Host") or "").lower()

    def _hostname(self) -> str:
        try:
            hostname, _ = _host_and_port(self._host())
            return hostname
        except ValueError:
            return ""

    def _is_secure_request(self) -> bool:
        proto = str(self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
        if proto == "https":
            return True
        hostname = self._hostname()
        return bool(hostname and TUNNEL_HOST_PATTERN.fullmatch(hostname))

    def _allowed_hosts(self) -> set[str]:
        hosts = {"localhost", "127.0.0.1", "::1"}
        public_url = str(self.service.public_url_provider() or "").strip()
        if public_url:
            try:
                parsed = urlsplit(public_url)
                if parsed.hostname:
                    hosts.add(parsed.hostname.lower())
            except ValueError:
                pass
        return hosts

    def _validate_host(self) -> None:
        host = self._host()
        try:
            hostname, _ = _host_and_port(host)
        except ValueError as error:
            raise RemoteError(HTTPStatus.MISDIRECTED_REQUEST, "invalid_host", "Tên máy chủ không hợp lệ.") from error
        if hostname not in self._allowed_hosts() and not TUNNEL_HOST_PATTERN.fullmatch(hostname):
            raise RemoteError(HTTPStatus.MISDIRECTED_REQUEST, "invalid_host", "Tên máy chủ không được phép.")

    def _same_origin(self, origin: str) -> bool:
        try:
            parsed = urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return False
            default_port = 443 if parsed.scheme == "https" else 80
            origin_host, origin_port = _host_and_port(parsed.netloc, default_port=default_port)
            req_default_port = 443 if self._is_secure_request() else 80
            req_host, req_port = _host_and_port(self._host(), default_port=req_default_port)
            return bool(origin_host) and origin_host == req_host and origin_port == req_port
        except ValueError:
            return False

    def _safe_route(self, path: str) -> str:
        parts = [part for part in path.split("/") if part]
        if len(parts) >= 2 and parts[0] == "r":
            suffix = "/api" if len(parts) >= 3 and parts[2] == "api" else ""
            return f"/r/<link>{suffix}"
        return "/<other>"

    def _not_found(self, path: str, *, stale: bool = False) -> None:
        LOG.warning("Remote %s route not found: %s", self.command, self._safe_route(path))
        if stale:
            raise RemoteError(
                HTTPStatus.NOT_FOUND,
                "stale_link",
                "Liên kết QR đã cũ. Hãy tạo mã QR mới trong Notistalker trên máy Windows.",
            )
        raise RemoteError(HTTPStatus.NOT_FOUND, "not_found", "Không tìm thấy tài nguyên.")

    def _redirect_api_base(self, path: str, query: str = "") -> bool:
        if not path.startswith("/r/api/"):
            return False
        location = f"{self.base_path}/api/{path[len('/r/api/') :]}"
        if query:
            location += f"?{query}"
        self.send_response(HTTPStatus.TEMPORARY_REDIRECT)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return True

    def _client_ip(self) -> str:
        forwarded = str(self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
        for value in (forwarded, str(self.client_address[0])):
            try:
                return str(ipaddress.ip_address(value))
            except ValueError:
                continue
        return "unknown"

    def _validate_write_request(self) -> None:
        origin = self.headers.get("Origin")
        if origin and not self._same_origin(origin):
            raise RemoteError(HTTPStatus.FORBIDDEN, "invalid_origin", "Yêu cầu không đến từ đúng thiết bị.")
        fetch_site = str(self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site and fetch_site != "same-origin":
            raise RemoteError(HTTPStatus.FORBIDDEN, "invalid_origin", "Yêu cầu không đến từ đúng thiết bị.")
        if self.headers.get("X-Notistalker-Client") != "mobile-v1":
            raise RemoteError(HTTPStatus.FORBIDDEN, "invalid_client", "Yêu cầu không được phép.")

    def _cookie_token(self, name: str) -> str:
        try:
            cookie = SimpleCookie()
            cookie.load(str(self.headers.get("Cookie") or ""))
            morsel = cookie.get(name)
            return str(morsel.value) if morsel else ""
        except Exception:
            return ""

    def _session_cookie_headers(self, access: str, refresh: str) -> list[tuple[str, str]]:
        secure_attr = " Secure;" if self._is_secure_request() else ""
        common = f"Path={self.base_path};{secure_attr} HttpOnly; SameSite=Strict; Priority=High"
        return [
            ("Set-Cookie", f"nsm_access={access}; Max-Age={ACCESS_TTL_SECONDS}; {common}"),
            ("Set-Cookie", f"nsm_refresh={refresh}; Max-Age={REFRESH_TTL_SECONDS}; {common}"),
        ]

    def _clear_session_cookie_headers(self) -> list[tuple[str, str]]:
        secure_attr = " Secure;" if self._is_secure_request() else ""
        common = f"Path={self.base_path};{secure_attr} HttpOnly; SameSite=Strict; Max-Age=0"
        return [
            ("Set-Cookie", f"nsm_access=; {common}"),
            ("Set-Cookie", f"nsm_refresh=; {common}"),
        ]

    def _read_json(self) -> dict[str, Any]:
        if self.headers.get("Transfer-Encoding"):
            raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_body", "Dạng yêu cầu không được hỗ trợ.")
        content_type = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise RemoteError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "invalid_content_type", "Yêu cầu phải là JSON.")
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as error:
            raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_body", "Kích thước yêu cầu không hợp lệ.") from error
        if length <= 0 or length > MAX_JSON_BYTES:
            raise RemoteError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "invalid_body", "Yêu cầu quá lớn.")
        raw = self.rfile.read(length)
        self._body_consumed = True
        try:
            value = json.loads(raw)
        except Exception as error:
            raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_json", "JSON không hợp lệ.") from error
        if not isinstance(value, dict):
            raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_json", "JSON không hợp lệ.")
        return value

    def _json(self, status: int, value: dict[str, Any], extra_headers: list[tuple[str, str]] | None = None) -> None:
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for key, header_value in extra_headers or []:
            self.send_header(key, header_value)
        self.end_headers()
        self._write_body(payload)

    def _error(self, error: RemoteError) -> None:
        if not self._body_consumed:
            self.close_connection = True
        self._json(error.status, {"ok": False, "code": error.code, "message": error.message})

    def _require_device(self) -> dict[str, Any]:
        ip = self._client_ip()
        token = self._cookie_token("nsm_access")
        device = self.service.authenticate(token)
        if not device:
            self.service.check_rate(f"auth:{ip}", 60, 60)
            self.service.check_rate("auth:global", 180, 60)
            raise RemoteError(HTTPStatus.UNAUTHORIZED, "invalid_session", "Phiên đã hết hạn. Hãy mở lại ứng dụng trên điện thoại.")
        self.service.check_rate(f"device:{device['id']}", 240, 60)
        return device

    def _not_modified(self, headers: list[tuple[str, str]]) -> None:
        self.send_response(HTTPStatus.NOT_MODIFIED)
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()

    def _serve_static(self, relative: str) -> None:
        entry = STATIC_FILES.get(relative)
        if not entry:
            raise RemoteError(HTTPStatus.NOT_FOUND, "not_found", "Không tìm thấy tài nguyên.")
        filename, content_type = entry
        path = Path(__file__).resolve().parent / "mobile" / filename
        payload, etag, compressed = self.service.static_asset(
            path,
            use_gzip=_accepts_gzip(str(self.headers.get("Accept-Encoding") or "")),
            compressible=_is_gzip_type(content_type),
        )
        cache_headers = [
            ("Content-Type", content_type),
            ("Cache-Control", "no-cache"),
            ("ETag", etag),
            ("Vary", "Accept-Encoding"),
        ]
        if content_type.startswith("text/html"):
            cache_headers.append(
                (
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                    "media-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                )
            )
        if _etag_matches(str(self.headers.get("If-None-Match") or ""), etag):
            self._not_modified(cache_headers)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Length", str(len(payload)))
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        for key, value in cache_headers:
            self.send_header(key, value)
        self.end_headers()
        self._write_body(payload)

    def _serve_media(self, media_id: str, device: dict[str, Any], *, force_download: bool = False) -> None:
        self.service.check_rate(f"device:{device['id']}", 240, 60)
        path, media = self.service.media_file(media_id)
        size = path.stat().st_size
        mime = str(media.get("mime") or "application/octet-stream")
        if not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", mime) or mime.startswith(("text/html", "image/svg", "application/xml", "text/xml")):
            mime = "application/octet-stream"
        inline = mime.startswith(("image/", "video/", "audio/")) or mime == "application/pdf"
        disposition = "attachment" if force_download or not inline else "inline"
        original_filename = str(media.get("originalName") or "tệp")
        ascii_filename = _ascii_download_filename(original_filename)
        encoded_filename = quote(original_filename, safe="", errors="replace")
        digest = str(media.get("sha256") or "")
        etag = f'"{digest if HASH_PATTERN.fullmatch(digest) else media_id}"'
        cache_headers = [
            ("Content-Type", mime),
            ("Accept-Ranges", "bytes"),
            ("Cache-Control", "private, no-cache"),
            ("ETag", etag),
            ("Content-Disposition", f'{disposition}; filename="{ascii_filename}"; filename*=UTF-8\'\'{encoded_filename}'),
            ("Content-Security-Policy", "default-src 'none'; sandbox; allow-downloads"),
        ]
        if _etag_matches(str(self.headers.get("If-None-Match") or ""), etag):
            self._not_modified(cache_headers)
            return
        start, end = 0, size - 1
        status = HTTPStatus.OK
        range_header = str(self.headers.get("Range") or "")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match or (not match.group(1) and not match.group(2)):
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if match.group(1):
                start = int(match.group(1))
                end = min(int(match.group(2)), size - 1) if match.group(2) else size - 1
            else:
                suffix = int(match.group(2))
                start = max(0, size - suffix)
            if start >= size or end < start:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = HTTPStatus.PARTIAL_CONTENT
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Length", str(length))
        for key, value in cache_headers:
            self.send_header(key, value)
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self._head_only:
            return
        try:
            with path.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining:
                    chunk = handle.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_avatar(self, sha256_hex: str, device: dict[str, Any]) -> None:
        self.service.check_rate(f"device:{device['id']}", 240, 60)
        path = self.service.avatar_file(sha256_hex)
        etag = f'"{sha256_hex}"'
        cache_headers = [
            ("ETag", etag),
            ("Cache-Control", "private, max-age=31536000, immutable"),
            ("Content-Security-Policy", "default-src 'none'; sandbox"),
        ]
        if _etag_matches(str(self.headers.get("If-None-Match") or ""), etag):
            self._not_modified(cache_headers)
            return
        payload = path.read_bytes()
        mime = "image/jpeg"
        if payload.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
            mime = "image/webp"
        elif payload.startswith((b"GIF87a", b"GIF89a")):
            mime = "image/gif"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        for key, value in cache_headers:
            self.send_header(key, value)
        self.end_headers()
        self._write_body(payload)

    def do_HEAD(self) -> None:  # noqa: N802
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    def do_GET(self) -> None:  # noqa: N802
        self._body_consumed = True
        try:
            self._validate_host()
            parsed = urlsplit(self.path)
            path = re.sub(r"/{2,}", "/", parsed.path) or "/"
            if path in {"/api/health", f"{self.base_path}/api/health"}:
                self._json(HTTPStatus.OK, {"ok": True, "service": "notistalker"})
                return
            if self._redirect_api_base(path, parsed.query):
                return
            if path == self.base_path or path == f"{self.base_path}/":
                if path == self.base_path:
                    self.send_response(HTTPStatus.PERMANENT_REDIRECT)
                    self.send_header("Location", f"{self.base_path}/")
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                self._serve_static("")
                return
            if not path.startswith(f"{self.base_path}/"):
                self._not_found(path, stale=path.startswith("/r/"))
            relative = path[len(self.base_path) + 1 :]
            if relative in STATIC_FILES:
                self._serve_static(relative)
                return
            if not relative.startswith("api/"):
                self._serve_static("")
                return
            device = self._require_device()
            query = parse_qs(parsed.query, max_num_fields=20)
            if relative == "api/bootstrap":
                self._json(HTTPStatus.OK, {"ok": True, **self.service.bootstrap(device)})
                return
            if relative == "api/conversations":
                search = str(query.get("q", [""])[0])[:200]
                recalled = query.get("recalled", ["0"])[0] == "1"
                unread = query.get("unread", ["0"])[0] == "1"
                try:
                    limit = int(query.get("limit", ["50"])[0])
                except ValueError as error:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_limit", "Số hội thoại không hợp lệ.") from error
                if not 1 <= limit <= MAX_CONVERSATIONS:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_limit", "Số hội thoại không hợp lệ.")
                before = _decode_conversation_cursor(str(query.get("before", [""])[0]))
                self._json(
                    HTTPStatus.OK,
                    {"ok": True, **self.service.conversations(search, recalled, limit, before, unread)},
                )
                return
            if relative.startswith("api/conversations/") and relative.endswith("/messages"):
                encoded_thread = relative[len("api/conversations/") : -len("/messages")]
                thread_id = unquote(encoded_thread)
                if not thread_id or len(thread_id) > 512 or "/" in thread_id:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_thread", "Hội thoại không hợp lệ.")
                try:
                    limit = int(query.get("limit", ["50"])[0])
                except ValueError as error:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_limit", "Số tin nhắn không hợp lệ.") from error
                if not 1 <= limit <= MAX_MESSAGE_LIMIT:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_limit", "Số tin nhắn không hợp lệ.")
                before = _decode_cursor(str(query.get("before", [""])[0]))
                recalled = query.get("recalled", ["0"])[0] == "1"
                search = str(query.get("q", [""])[0])[:200]
                self._json(HTTPStatus.OK, {"ok": True, **self.service.messages(thread_id, limit, before, recalled, search)})
                return
            if relative.startswith("api/media/"):
                media_id = unquote(relative[len("api/media/") :])
                if not re.fullmatch(r"[a-f0-9]{64}", media_id):
                    raise RemoteError(HTTPStatus.NOT_FOUND, "media_unavailable", "Tệp không khả dụng.")
                self._serve_media(media_id, device, force_download=query.get("download", ["0"])[0] == "1")
                return
            if relative.startswith("api/avatar/"):
                sha256_hex = unquote(relative[len("api/avatar/") :])
                if not HASH_PATTERN.fullmatch(sha256_hex):
                    raise RemoteError(HTTPStatus.NOT_FOUND, "avatar_unavailable", "Ảnh đại diện không khả dụng.")
                self._serve_avatar(sha256_hex, device)
                return
            self._not_found(path)
        except RemoteError as error:
            self._error(error)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as error:
            LOG.error("Lỗi API remote: %s", type(error).__name__)
            self._error(RemoteError(HTTPStatus.INTERNAL_SERVER_ERROR, "server_error", "Máy Windows gặp lỗi khi xử lý yêu cầu."))

    def do_POST(self) -> None:  # noqa: N802
        self._body_consumed = int(self.headers.get("Content-Length") or "0") <= 0 and not self.headers.get("Transfer-Encoding")
        try:
            self._validate_host()
            parsed = urlsplit(self.path)
            path = re.sub(r"/{2,}", "/", parsed.path) or "/"
            if self._redirect_api_base(path, parsed.query):
                return
            if not path.startswith(f"{self.base_path}/"):
                self._not_found(path, stale=path.startswith("/r/"))
            relative = path[len(self.base_path) + 1 :]
            self._validate_write_request()
            body = self._read_json()
            ip = self._client_ip()
            if relative == "api/pair":
                token = str(body.get("token") or "")
                self.service.check_rate("pair:global", 30, 60)
                self.service.check_rate(f"pair:{ip}", 10, 60)
                self.service.check_rate(f"pair-token:{hashlib.sha256(token.encode('utf-8')).hexdigest()[:16]}", 10, 60)
                result = self.service.pair(token, body.get("deviceName"), str(body.get("deviceId") or ""))
                self._json(
                    HTTPStatus.OK,
                    {"ok": True, "device": result["device"], "expiresIn": result["expiresIn"], "serverTime": _now_ms()},
                    self._session_cookie_headers(result["access"], result["refresh"]),
                )
                return
            if relative == "api/session/refresh":
                self.service.check_rate(f"refresh:{ip}", 30, 60)
                result = self.service.refresh(self._cookie_token("nsm_refresh"))
                self._json(
                    HTTPStatus.OK,
                    {"ok": True, "device": result["device"], "expiresIn": result["expiresIn"], "serverTime": _now_ms()},
                    self._session_cookie_headers(result["access"], result["refresh"]),
                )
                return
            device = self._require_device()
            if relative.startswith("api/media/") and relative.endswith("/request-download"):
                media_id = unquote(relative[len("api/media/") : -len("/request-download")])
                if not re.fullmatch(r"[a-f0-9]{64}", media_id):
                    raise RemoteError(HTTPStatus.NOT_FOUND, "media_unavailable", "Tệp không khả dụng.")
                self.service.check_rate(f"media-download:{device['id']}", 12, 60)
                result = self.service.request_media_download(media_id)
                self._json(HTTPStatus.ACCEPTED, {"ok": True, **result})
                return
            if relative == "api/session/revoke":
                self.service.revoke(str(device["id"]))
                self._json(HTTPStatus.OK, {"ok": True}, self._clear_session_cookie_headers())
                return
            if relative == "api/connection":
                action = body.get("action")
                if action not in {"connect", "disconnect"}:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_action", "Thao tác kết nối không hợp lệ.")
                self.service.check_rate(f"connection:{device['id']}", 12, 60)
                self.service.commandRequested.emit(str(action))
                self._json(HTTPStatus.ACCEPTED, {"ok": True, "action": action})
                return
            if relative == "api/read-all":
                self.service.check_rate(f"read:{device['id']}", 60, 60)
                changed = self.service.set_all_read()
                self._json(HTTPStatus.OK, {"ok": True, "changed": changed, "serverTime": _now_ms()})
                return
            if relative.startswith("api/conversations/") and relative.endswith("/read"):
                encoded_thread = relative[len("api/conversations/") : -len("/read")]
                thread_id = unquote(encoded_thread)
                if not thread_id or len(thread_id) > 512 or "/" in thread_id:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_thread", "Hội thoại không hợp lệ.")
                is_read = body.get("isRead")
                if not isinstance(is_read, bool):
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_read_state", "Trạng thái đọc không hợp lệ.")
                self.service.check_rate(f"read:{device['id']}", 60, 60)
                changed = self.service.set_thread_read(thread_id, is_read)
                self._json(HTTPStatus.OK, {"ok": True, "changed": changed, "serverTime": _now_ms()})
                return
            if relative.startswith("api/messages/") and relative.endswith("/read"):
                message_id = unquote(relative[len("api/messages/") : -len("/read")])
                if not message_id or len(message_id) > 512:
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_message", "Tin nhắn không hợp lệ.")
                is_read = body.get("isRead")
                if not isinstance(is_read, bool):
                    raise RemoteError(HTTPStatus.BAD_REQUEST, "invalid_read_state", "Trạng thái đọc không hợp lệ.")
                self.service.check_rate(f"read:{device['id']}", 60, 60)
                changed = self.service.set_message_read(message_id, is_read)
                if changed == 0:
                    raise RemoteError(HTTPStatus.NOT_FOUND, "message_not_found", "Không tìm thấy tin nhắn.")
                self._json(HTTPStatus.OK, {"ok": True, "changed": changed, "serverTime": _now_ms()})
                return
            if relative == "api/settings":
                self.service.check_rate(f"settings:{device['id']}", 30, 60)
                limits = self.service.update_settings(body)
                self._json(HTTPStatus.OK, {"ok": True, "limits": limits})
                return
            self._not_found(path)
        except RemoteError as error:
            self._error(error)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as error:
            LOG.error("Lỗi API remote: %s", type(error).__name__)
            self._error(RemoteError(HTTPStatus.INTERNAL_SERVER_ERROR, "server_error", "Máy Windows gặp lỗi khi xử lý yêu cầu."))
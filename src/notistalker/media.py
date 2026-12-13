from __future__ import annotations

import hashlib
import ipaddress
import os
import queue
import random
import secrets
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

import httpx
import filetype
from PIL import Image

from .paths import AppPaths
from .storage import Storage


MIB = 1024 * 1024
ALLOWED_HOST_SUFFIXES = (
    "zadn.vn",
    "zdn.vn",
    "zalo.me",
    "zalo-api.com",
    "dlfl.vn",
    "dlmd.me",
    "mdchat.me",
    "zdl.vn",
    "zaloapp.com",
    "zalocdn.com",
    "flchat.vn",
)

_DNS_CACHE_LOCK = threading.Lock()
_DNS_CACHE: dict[tuple[str, int], tuple[float, list[str]]] = {}
_DNS_CACHE_TTL = 30.0


@dataclass
class MediaSettings:
    image_limit: int = 25 * MIB
    file_limit: int = 100 * MIB
    video_limit: int = 250 * MIB
    workers: int = 2
    retries: int = 3
    connect_timeout: float = 10.0
    read_timeout: float = 30.0
    total_timeout: float = 120.0
    max_redirects: int = 3

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> "MediaSettings":
        value = value or {}
        return cls(
            image_limit=int(value.get("imageLimit", 25 * MIB)),
            file_limit=int(value.get("fileLimit", 100 * MIB)),
            video_limit=int(value.get("videoLimit", 250 * MIB)),
            workers=max(1, min(int(value.get("workers", 2)), 8)),
            retries=max(0, min(int(value.get("retries", 3)), 10)),
            connect_timeout=float(value.get("connectTimeout", 10)),
            read_timeout=float(value.get("readTimeout", 30)),
            total_timeout=float(value.get("totalTimeout", 120)),
            max_redirects=max(0, min(int(value.get("maxRedirects", 3)), 5)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "imageLimit": self.image_limit,
            "fileLimit": self.file_limit,
            "videoLimit": self.video_limit,
            "workers": self.workers,
            "retries": self.retries,
            "connectTimeout": self.connect_timeout,
            "readTimeout": self.read_timeout,
            "totalTimeout": self.total_timeout,
            "maxRedirects": self.max_redirects,
        }


class DownloadError(Exception):
    def __init__(self, code: str, retryable: bool = False, retry_after: float | None = None):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


class MediaExportError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def export_media_blob(paths: AppPaths, media: dict[str, Any], destination: Path) -> Path:
    if str(media.get("state") or "") != "downloaded":
        raise MediaExportError("not_available")
    expected_hash = str(media.get("sha256") or "").strip().lower()
    if len(expected_hash) != 64 or any(char not in "0123456789abcdef" for char in expected_hash):
        raise MediaExportError("checksum_unavailable")
    expected_size = int(media.get("size") or media.get("size_bytes") or 0)
    if expected_size < 0:
        raise MediaExportError("size_mismatch")
    relative_path = Path(str(media.get("relative_path") or ""))
    if not relative_path.parts or relative_path.is_absolute():
        raise MediaExportError("invalid_path")
    source = (paths.media_dir / relative_path).resolve()
    try:
        source.relative_to(paths.media_dir.resolve())
    except ValueError as error:
        raise MediaExportError("invalid_path") from error
    if not source.is_file():
        raise MediaExportError("missing")
    if source.stat().st_size != expected_size:
        raise MediaExportError("size_mismatch")

    destination = Path(destination).expanduser().absolute()
    if destination.resolve() == source or destination.is_dir():
        raise MediaExportError("invalid_destination")
    temporary: Path | None = None
    digest = hashlib.sha256()
    size = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=".notistalker-",
            suffix=".part",
            dir=destination.parent,
            delete=False,
        ) as output:
            temporary = Path(output.name)
            with source.open("rb") as input_file:
                for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
                    output.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            output.flush()
            os.fsync(output.fileno())
        if size != expected_size or digest.hexdigest() != expected_hash:
            raise MediaExportError("checksum_mismatch")
        os.replace(temporary, destination)
        temporary = None
        return destination
    except MediaExportError:
        raise
    except OSError as error:
        raise MediaExportError("copy_failed") from error
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _host_allowed(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_HOST_SUFFIXES)


def validate_media_url(url: str) -> httpx.URL:
    try:
        parsed = httpx.URL(url)
    except Exception as error:
        raise DownloadError("invalid_url") from error
    host = parsed.host
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise DownloadError("invalid_url")
    if parsed.port not in (None, 443):
        raise DownloadError("invalid_url")
    if not _host_allowed(host):
        raise DownloadError("unsafe_url")

    port = parsed.port or 443
    cache_key = (host.lower().rstrip("."), port)
    now = time.monotonic()
    ips: list[str] | None = None
    with _DNS_CACHE_LOCK:
        cached = _DNS_CACHE.get(cache_key)
        if cached and cached[0] > now:
            ips = cached[1]
    if ips is None:
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as error:
            raise DownloadError("dns_error", retryable=True) from error
        if not addresses:
            raise DownloadError("dns_error", retryable=True)
        ips = list(dict.fromkeys(str(address[4][0]) for address in addresses))
        with _DNS_CACHE_LOCK:
            if len(_DNS_CACHE) > 512:
                _DNS_CACHE.clear()
            _DNS_CACHE[cache_key] = (now + _DNS_CACHE_TTL, ips)

    for raw_ip in ips:
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError as error:
            raise DownloadError("unsafe_url") from error
        if not ip.is_global or ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved:
            raise DownloadError("unsafe_url")
    return parsed


LARGE_MEDIA_FLOOR = 2 * 1024 * MIB


def _size_limit(kind: str, settings: MediaSettings) -> int:
    if kind in {"image", "sticker"}:
        return settings.image_limit
    if kind in {"video", "audio"}:
        return max(settings.video_limit, LARGE_MEDIA_FLOOR)
    return max(settings.file_limit, LARGE_MEDIA_FLOOR)


def _detected_mime(path: Path, declared: str) -> str:
    with path.open("rb") as handle:
        prefix = handle.read(512).lstrip().lower()
    if prefix.startswith((b"<html", b"<!doctype html", b"<svg")):
        return "text/html"
    guessed = filetype.guess(path)
    if guessed:
        return guessed.mime
    if declared.startswith("image/"):
        try:
            with Image.open(path) as image:
                image.verify()
                return Image.MIME.get(image.format, declared.split(";", 1)[0])
        except Exception:
            return "application/x-invalid"
    return "application/octet-stream"


class MediaService:
    def __init__(
        self,
        paths: AppPaths,
        storage: Storage,
        settings: MediaSettings,
        update_callback: Callable[[str, str], None] | None = None,
        avatar_callback: Callable[[str], None] | None = None,
    ):
        self.paths = paths
        self.storage = storage
        self.settings = settings
        self.update_callback = update_callback
        self.avatar_callback = avatar_callback
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._queued: set[tuple[str, str]] = set()
        self._queued_lock = threading.Lock()
        self._stop = threading.Event()
        self._executor: ThreadPoolExecutor | None = None
        self._scheduler: threading.Thread | None = None
        self._thread_local = threading.local()
        self._clients_lock = threading.Lock()
        self._clients: list[httpx.Client] = []

    def _get_client(self) -> httpx.Client:
        client = getattr(self._thread_local, "client", None)
        if client is None or getattr(client, "is_closed", False):
            timeout = httpx.Timeout(self.settings.read_timeout, connect=self.settings.connect_timeout)
            client = httpx.Client(
                follow_redirects=False,
                timeout=timeout,
                trust_env=False,
                limits=httpx.Limits(max_connections=12, max_keepalive_connections=6),
            )
            with self._clients_lock:
                self._clients.append(client)
            self._thread_local.client = client
        return client

    def _discard_client(self) -> None:
        client = getattr(self._thread_local, "client", None)
        if client is None:
            return
        self._thread_local.client = None
        with self._clients_lock:
            try:
                self._clients.remove(client)
            except ValueError:
                pass
        try:
            client.close()
        except Exception:
            pass

    def start(self) -> None:
        self.storage.reset_downloading()
        self.storage.requeue_now_allowed_media(_host_allowed)
        self.storage.repair_failed_media(_host_allowed)
        self._executor = ThreadPoolExecutor(max_workers=self.settings.workers, thread_name_prefix="notistalker-media")
        self._scheduler = threading.Thread(target=self._run, name="notistalker-media-scheduler", daemon=True)
        self._scheduler.start()

    def enqueue(self, media_ids: list[str]) -> None:
        for media_id in media_ids:
            key = ("media", media_id)
            with self._queued_lock:
                if key in self._queued:
                    continue
                self._queued.add(key)
            self._queue.put(key)

    def enqueue_avatars(self, urls: list[str]) -> None:
        for url in urls:
            cleaned = str(url or "").strip()
            if not cleaned:
                continue
            key = ("avatar", cleaned)
            with self._queued_lock:
                if key in self._queued:
                    continue
                self._queued.add(key)
            self._queue.put(key)

    def _run(self) -> None:
        assert self._executor is not None
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=3)
            except queue.Empty:
                self.enqueue(self.storage.pending_media_ids(limit=self.settings.workers * 4))
                self.enqueue_avatars(self.storage.pending_avatar_urls(limit=self.settings.workers * 4))
                continue
            try:
                kind, target = item
                if kind == "avatar":
                    self._executor.submit(self._process_avatar, target)
                else:
                    self._executor.submit(self._process, target)
            finally:
                self._queue.task_done()

    def _process(self, media_id: str) -> None:
        try:
            media = self.storage.get_media(media_id)
            if not media:
                return
            if media["state"] == "downloaded":
                blob = self.paths.media_dir / str(media["relative_path"] or "")
                if blob.is_file():
                    return
                self.storage.media_failed(media_id, "missing")
                self._notify(media_id, "failed")
                return
            if not self.storage.claim_media(media_id):
                return
            self._notify(media_id, "downloading")
            limit = _size_limit(media["kind"], self.settings)
            if media.get("declaredSize") and int(media["declaredSize"]) > limit:
                self.storage.media_failed(media_id, "too_large")
                self._notify(media_id, "skipped_too_large")
                return

            remote_candidates = [candidate for candidate in media["candidates"] if str(candidate).lower().startswith("https://")]
            if not remote_candidates:
                self.storage.media_failed(media_id, "local_only")
                self._notify(media_id, "missing")
                return

            last_error: DownloadError | None = None
            for candidate in remote_candidates:
                try:
                    self._download(candidate, media, limit)
                    return
                except DownloadError as error:
                    last_error = error
                    if error.code == "too_large":
                        break
            assert last_error is not None
            attempts = int(media["attempts"]) + 1
            if last_error.retryable and attempts <= self.settings.retries:
                delay = last_error.retry_after if last_error.retry_after is not None else min(60, 2 ** max(0, attempts - 1))
                delay = min(max(delay, 1), 300) + random.uniform(0, 0.5)
                self.storage.media_retry(media_id, last_error.code, time.time_ns() // 1_000_000 + int(delay * 1000))
                self._notify(media_id, "retry_wait")
            else:
                self.storage.media_failed(media_id, last_error.code)
                self._notify(media_id, "failed")
        except Exception:
            self.storage.media_failed(media_id, "internal_error")
            self._notify(media_id, "failed")
        finally:
            with self._queued_lock:
                self._queued.discard(("media", media_id))

    def _process_avatar(self, url: str) -> None:
        try:
            row = self.storage.claim_avatar(url)
            if not row:
                return
            current = validate_media_url(url)
            temporary = self.paths.media_tmp_dir / f"ava-{secrets.token_hex(8)}.part"
            limit = 4 * MIB
            digest = hashlib.sha256()
            size = 0
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Notistalker/0.1",
                "Referer": "https://chat.zalo.me/",
            }
            client = self._get_client()
            try:
                for redirect_count in range(self.settings.max_redirects + 1):
                    try:
                        with client.stream("GET", current, headers=headers) as response:
                            status = response.status_code
                            if status in {301, 302, 303, 307, 308}:
                                location = response.headers.get("location")
                                if not location or redirect_count >= self.settings.max_redirects:
                                    raise DownloadError("too_many_redirects")
                                current = validate_media_url(urljoin(str(current), location))
                                continue
                            if status == 429 or status >= 500:
                                raise DownloadError("server_error", retryable=True)
                            if status != 200:
                                raise DownloadError("http_error")
                            content_length = response.headers.get("content-length")
                            if content_length and int(content_length) > limit:
                                raise DownloadError("too_large")
                            with temporary.open("xb") as handle:
                                for chunk in response.iter_bytes(chunk_size=32 * 1024):
                                    size += len(chunk)
                                    if size > limit:
                                        raise DownloadError("too_large")
                                    digest.update(chunk)
                                    handle.write(chunk)
                            break
                    except (httpx.TimeoutException, httpx.NetworkError) as error:
                        self._discard_client()
                        raise DownloadError("network_error", retryable=True) from error
                else:
                    raise DownloadError("too_many_redirects")
                mime = _detected_mime(temporary, "image/jpeg")
                if not mime.startswith("image/") or mime == "image/svg+xml":
                    raise DownloadError("unsafe_content")
                digest_hex = digest.hexdigest()
                target = self.paths.avatar_path(digest_hex)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    temporary.unlink(missing_ok=True)
                else:
                    os.replace(temporary, target)
                    try:
                        os.chmod(target, 0o600)
                    except OSError:
                        pass
                self.storage.avatar_downloaded(url, digest_hex, self.paths.avatar_relative_path(digest_hex))
                if self.avatar_callback:
                    self.avatar_callback(url)
            finally:
                temporary.unlink(missing_ok=True)
        except DownloadError as error:
            attempts = int((row or {}).get("attempts") or 0) + 1 if "row" in locals() and row else 1
            if error.retryable and attempts <= 2:
                self.storage.avatar_retry(url, time.time_ns() // 1_000_000 + 10_000)
            else:
                self.storage.avatar_failed(url)
        except Exception:
            self.storage.avatar_failed(url)
        finally:
            with self._queued_lock:
                self._queued.discard(("avatar", url))

    def _download(self, candidate: str, media: dict[str, Any], limit: int) -> None:
        current = validate_media_url(candidate)
        temporary = self.paths.media_tmp_dir / f"{media['media_id']}-{secrets.token_hex(6)}.part"
        digest = hashlib.sha256()
        size = 0
        started = time.monotonic()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Notistalker/0.1",
            "Referer": "https://chat.zalo.me/",
        }
        client = self._get_client()
        try:
            for redirect_count in range(self.settings.max_redirects + 1):
                try:
                    with client.stream("GET", current, headers=headers) as response:
                        status = response.status_code
                        if status in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location or redirect_count >= self.settings.max_redirects:
                                raise DownloadError("too_many_redirects")
                            current = validate_media_url(urljoin(str(current), location))
                            continue
                        if status == 429:
                            retry_after = response.headers.get("retry-after", "5")
                            try:
                                delay = float(retry_after)
                            except ValueError:
                                delay = 5
                            raise DownloadError("rate_limited", retryable=True, retry_after=delay)
                        if status in {401, 403}:
                            raise DownloadError("expired")
                        if status == 404:
                            raise DownloadError("not_found")
                        if status >= 500:
                            raise DownloadError("server_error", retryable=True)
                        if status != 200:
                            raise DownloadError("http_error", retryable=status >= 500)
                        content_length = response.headers.get("content-length")
                        if content_length and int(content_length) > limit:
                            raise DownloadError("too_large")
                        with temporary.open("xb") as handle:
                            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                                if time.monotonic() - started > self.settings.total_timeout:
                                    raise DownloadError("timeout", retryable=True)
                                size += len(chunk)
                                if size > limit:
                                    raise DownloadError("too_large")
                                digest.update(chunk)
                                handle.write(chunk)
                            handle.flush()
                            os.fsync(handle.fileno())
                        break
                except (httpx.TimeoutException, httpx.NetworkError) as error:
                    self._discard_client()
                    raise DownloadError("network_error", retryable=True) from error
            else:
                raise DownloadError("too_many_redirects")

            mime = _detected_mime(temporary, media.get("declaredMime") or "")
            if mime in {"text/html", "application/xhtml+xml", "image/svg+xml", "text/xml", "application/xml", "application/x-invalid"}:
                raise DownloadError("unsafe_content")
            kind = str(media.get("kind") or "")
            if kind in {"video", "audio"} and mime.startswith("image/"):
                raise DownloadError("unsafe_content")
            if kind in {"image", "sticker"} and mime.startswith(("video/", "audio/")):
                raise DownloadError("unsafe_content")
            digest_hex = digest.hexdigest()
            blob = self.paths.blob_path(digest_hex)
            blob.parent.mkdir(parents=True, exist_ok=True)
            if blob.exists():
                temporary.unlink(missing_ok=True)
            else:
                os.replace(temporary, blob)
                try:
                    os.chmod(blob, 0o600)
                except OSError:
                    pass
            self.storage.media_downloaded(media["media_id"], digest_hex, self.paths.blob_relative_path(digest_hex), mime, size)
            self._notify(media["media_id"], "downloaded")
        finally:
            temporary.unlink(missing_ok=True)

    def retry_one(self, media_id: str) -> bool:
        changed = self.storage.retry_media(media_id)
        if changed:
            self.enqueue([media_id])
        return bool(changed)

    def retry_failed(self) -> int:
        count = self.storage.retry_failed_media()
        self.enqueue(self.storage.pending_media_ids(limit=1000))
        return count

    def verify_archive(self) -> tuple[int, list[str]]:
        problems: list[str] = []
        for media in self.storage.downloaded_media_for_verify():
            blob = self.paths.media_dir / str(media["relative_path"] or "")
            if not blob.is_file():
                problems.append(f"missing:{media['media_id']}")
                continue
            digest = hashlib.sha256()
            with blob.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != media["sha256"]:
                problems.append(f"checksum:{media['media_id']}")
        for account in self.storage.list_accounts():
            account_id = str(account["account_id"])
            for sticker in self.storage.custom_stickers_for_verify(account_id):
                blob = self.paths.media_dir / str(sticker["relative_path"] or "")
                if not blob.is_file():
                    problems.append(f"sticker-missing:{sticker['sticker_id']}")
                    continue
                digest = hashlib.sha256()
                with blob.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != sticker["sha256"]:
                    problems.append(f"sticker-checksum:{sticker['sticker_id']}")
        return len(problems), problems

    def _notify(self, media_id: str, state: str) -> None:
        if self.update_callback:
            self.update_callback(media_id, state)

    def stop(self) -> None:
        self._stop.set()
        if self._scheduler:
            self._scheduler.join(timeout=5)
        if self._executor:
            self._executor.shutdown(wait=True, cancel_futures=True)
        with self._clients_lock:
            clients = list(self._clients)
            self._clients.clear()
        for client in clients:
            try:
                client.close()
            except Exception:
                pass

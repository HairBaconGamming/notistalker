from __future__ import annotations

import base64
import hashlib

import httpx
import pytest

from notistalker.media import (
    MediaExportError,
    MediaService,
    MediaSettings,
    _DNS_CACHE,
    _DNS_CACHE_LOCK,
    export_media_blob,
    validate_media_url,
)
from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _media_row(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    event = {
        "eventId": "event-1",
        "connectionId": "connection-1",
        "seq": 1,
        "eventType": "message",
        "accountId": "account-1",
        "normalized": {
            "messageId": "msg-1",
            "threadId": "thread-1",
            "threadKind": "user",
            "senderId": "sender-1",
            "senderName": "Sender",
            "kind": "image",
            "text": "",
            "media": [
                {
                    "kind": "image",
                    "scope": "message",
                    "ordinal": 0,
                    "candidates": ["https://photo.zadn.vn/test.png"],
                    "originalName": "test.png",
                    "declaredMime": "image/png",
                }
            ],
        },
        "raw": {},
    }
    media_id = storage.apply_event(event)["mediaIds"][0]
    return paths, storage, media_id


def test_url_policy_rejects_lookalike_and_private_host(monkeypatch):
    lookups = []

    def public_lookup(*args, **kwargs):
        lookups.append(args)
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    with _DNS_CACHE_LOCK:
        _DNS_CACHE.clear()
    monkeypatch.setattr("notistalker.media.socket.getaddrinfo", public_lookup)
    assert str(validate_media_url("https://photo.zadn.vn/a.jpg").host) == "photo.zadn.vn"
    assert str(validate_media_url("https://photo.zadn.vn/a.jpg").host) == "photo.zadn.vn"
    assert len([call for call in lookups if call[0] == "photo.zadn.vn"]) == 1
    assert str(validate_media_url("https://file-stal-21.dlfl.vn/doc.docx").host) == "file-stal-21.dlfl.vn"
    assert str(validate_media_url("https://video-stal-38.dlmd.me/vid.mp4").host) == "video-stal-38.dlmd.me"
    assert str(validate_media_url("https://video-stal-38-te-vnno-mb-2.mdchat.me/vid.mp4").host) == "video-stal-38-te-vnno-mb-2.mdchat.me"
    with pytest.raises(Exception):
        validate_media_url("https://evilzadn.vn/a.jpg")
    with pytest.raises(Exception):
        validate_media_url("https://evildlfl.vn/doc.docx")
    with _DNS_CACHE_LOCK:
        _DNS_CACHE.clear()
    monkeypatch.setattr("notistalker.media.socket.getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(Exception):
        validate_media_url("https://photo.zadn.vn/a.jpg")
    with _DNS_CACHE_LOCK:
        _DNS_CACHE.clear()


def test_requeue_now_allowed_media_recovers_unsafe_url(tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    try:
        media_id = storage.apply_event(
            {
                "eventId": "ev-file-1",
                "connectionId": "conn-1",
                "seq": 1,
                "eventType": "message",
                "accountId": "account-1",
                "normalized": {
                    "messageId": "msg-file-1",
                    "threadId": "thread-1",
                    "threadKind": "user",
                    "senderId": "sender-1",
                    "senderName": "Sender",
                    "kind": "file",
                    "text": "report.docx",
                    "media": [
                        {
                            "kind": "file",
                            "scope": "message",
                            "ordinal": 0,
                            "candidates": ["https://file-stal-21.dlfl.vn/report.docx"],
                            "originalName": "report.docx",
                        }
                    ],
                },
                "raw": {},
            }
        )["mediaIds"][0]
        storage.media_failed(media_id, "unsafe_url")
        assert storage.get_media(media_id)["state"] == "failed"

        processed: list[str] = []
        service = MediaService(paths, storage, MediaSettings())
        monkeypatch.setattr(service, "_process", processed.append)
        service.start()
        try:
            assert storage.get_media(media_id)["state"] == "pending"
            assert storage.get_media(media_id)["last_error_code"] == ""
        finally:
            service.stop()
    finally:
        storage.close()


def test_media_download_hash_and_verify(tmp_path, monkeypatch):
    paths, storage, media_id = _media_row(tmp_path)
    monkeypatch.setattr("notistalker.media.validate_media_url", lambda url: httpx.URL(url))
    original_client = httpx.Client

    def handler(request):
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png", "content-length": str(len(PNG))})

    monkeypatch.setattr(
        "notistalker.media.httpx.Client",
        lambda *args, **kwargs: original_client(transport=httpx.MockTransport(handler), trust_env=False),
    )
    service = MediaService(paths, storage, MediaSettings())
    try:
        service._process(media_id)
        media = storage.get_media(media_id)
        assert media["state"] == "downloaded"
        assert media["sha256"] == hashlib.sha256(PNG).hexdigest()
        assert media["detected_mime"] == "image/png"
        assert service.verify_archive() == (0, [])
    finally:
        storage.close()


def test_export_media_blob_copies_exact_plaintext(tmp_path):
    paths, storage, media_id = _media_row(tmp_path)
    try:
        digest = hashlib.sha256(PNG).hexdigest()
        blob = paths.blob_path(digest)
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(PNG)
        storage.media_downloaded(media_id, digest, paths.blob_relative_path(digest), "image/png", len(PNG))
        destination = tmp_path / "exports" / "test.png"
        destination.parent.mkdir()
        destination.write_bytes(b"old destination")

        result = export_media_blob(paths, storage.get_public_media(media_id, "account-1"), destination)

        assert result == destination
        assert destination.read_bytes() == PNG
        assert hashlib.sha256(destination.read_bytes()).hexdigest() == digest
        assert not list(destination.parent.glob(".notistalker-*.part"))
    finally:
        storage.close()


def test_export_media_blob_refuses_checksum_mismatch(tmp_path):
    paths, storage, media_id = _media_row(tmp_path)
    try:
        digest = hashlib.sha256(PNG).hexdigest()
        blob = paths.blob_path(digest)
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(b"X" * len(PNG))
        storage.media_downloaded(media_id, digest, paths.blob_relative_path(digest), "image/png", len(PNG))
        destination = tmp_path / "exports" / "test.png"
        destination.parent.mkdir()

        with pytest.raises(MediaExportError) as caught:
            export_media_blob(paths, storage.get_public_media(media_id, "account-1"), destination)

        assert caught.value.code == "checksum_mismatch"
        assert not destination.exists()
        assert not list(destination.parent.glob(".notistalker-*.part"))
    finally:
        storage.close()


def test_media_rejects_html_content(tmp_path, monkeypatch):
    paths, storage, media_id = _media_row(tmp_path)
    monkeypatch.setattr("notistalker.media.validate_media_url", lambda url: httpx.URL(url))
    original_client = httpx.Client
    response = httpx.Response(200, content=b"<html>error</html>", headers={"content-type": "text/html"})
    monkeypatch.setattr(
        "notistalker.media.httpx.Client",
        lambda *args, **kwargs: original_client(transport=httpx.MockTransport(lambda request: response), trust_env=False),
    )
    service = MediaService(paths, storage, MediaSettings())
    try:
        service._process(media_id)
        assert storage.get_media(media_id)["state"] == "failed"
        assert storage.get_media(media_id)["last_error_code"] == "unsafe_content"
    finally:
        storage.close()


def test_media_rejects_declared_oversize(tmp_path, monkeypatch):
    paths, storage, media_id = _media_row(tmp_path)
    monkeypatch.setattr("notistalker.media.validate_media_url", lambda url: httpx.URL(url))
    original_client = httpx.Client
    response = httpx.Response(200, content=b"small", headers={"content-length": str(30 * 1024 * 1024)})
    monkeypatch.setattr(
        "notistalker.media.httpx.Client",
        lambda *args, **kwargs: original_client(transport=httpx.MockTransport(lambda request: response), trust_env=False),
    )
    service = MediaService(paths, storage, MediaSettings())
    try:
        service._process(media_id)
        assert storage.get_media(media_id)["state"] == "skipped_too_large"
        assert storage.get_media(media_id)["last_error_code"] == "too_large"
    finally:
        storage.close()


def test_video_rejects_image_blob_and_requeues_existing_image_video(tmp_path, monkeypatch):
    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    try:
        media_id = storage.apply_event(
            {
                "eventId": "ev-vid-1",
                "connectionId": "conn-1",
                "seq": 1,
                "eventType": "message",
                "accountId": "account-1",
                "normalized": {
                    "messageId": "msg-vid-1",
                    "threadId": "thread-1",
                    "threadKind": "user",
                    "senderId": "sender-1",
                    "senderName": "Sender",
                    "kind": "video",
                    "text": "",
                    "media": [
                        {
                            "kind": "video",
                            "scope": "message",
                            "ordinal": 0,
                            "candidates": ["https://video-stal-38.dlmd.me/vid"],
                        }
                    ],
                },
                "raw": {},
            }
        )["mediaIds"][0]

        # Simulate an old broken download that saved the JPEG thumbnail as a video blob.
        storage.media_downloaded(media_id, "a" * 64, "blobs/aa/" + "a" * 64, "image/jpeg", len(jpeg))
        service = MediaService(paths, storage, MediaSettings())
        monkeypatch.setattr(service, "_process", lambda _mid: None)
        service.start()
        try:
            recovered = storage.get_media(media_id)
            assert recovered["state"] == "pending"
            assert recovered["detected_mime"] == ""
            assert recovered["relative_path"] is None
        finally:
            service.stop()

        monkeypatch.setattr("notistalker.media.validate_media_url", lambda url: httpx.URL(url))
        original_client = httpx.Client
        response = httpx.Response(200, content=jpeg, headers={"content-type": "image/jpeg"})
        monkeypatch.setattr(
            "notistalker.media.httpx.Client",
            lambda *args, **kwargs: original_client(transport=httpx.MockTransport(lambda request: response), trust_env=False),
        )
        service2 = MediaService(paths, storage, MediaSettings())
        service2._process(media_id)
        failed = storage.get_media(media_id)
        assert failed["state"] == "failed"
        assert failed["last_error_code"] == "unsafe_content"
    finally:
        storage.close()

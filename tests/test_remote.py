from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import re
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from PySide6.QtCore import Qt

from notistalker.media import MediaSettings, MIB
from notistalker.paths import AppPaths
from notistalker.remote_access import RemoteAccessService, RemoteError
from notistalker.security import SecretsStore, new_key
from notistalker.storage import Storage


class RemoteClient:
    def __init__(self, port: int, base_path: str):
        self.port = port
        self.base_path = base_path
        self.cookies: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        host: str | None = None,
        origin: str | None = None,
        client_header: bool = True,
        request_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, list[str]], Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers: dict[str, str] = dict(request_headers or {})
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in self.cookies.items())
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode()
        else:
            payload = None
        if host:
            headers["Host"] = host
        if origin:
            headers["Origin"] = origin
        if client_header:
            headers["X-Notistalker-Client"] = "mobile-v1"
        connection.request(method, path, body=payload, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        response_headers: dict[str, list[str]] = {}
        for key, value in response.getheaders():
            response_headers.setdefault(key.lower(), []).append(value)
        for value in response_headers.get("set-cookie", []):
            cookie = SimpleCookie()
            cookie.load(value)
            for name, morsel in cookie.items():
                if morsel["max-age"] == "0":
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.value
        content_type = response.getheader("Content-Type") or ""
        data: Any = raw
        if "application/json" in content_type:
            data = json.loads(raw) if raw else {}
        connection.close()
        return response.status, response_headers, data


@pytest.fixture()
def remote(qapp, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    secrets = SecretsStore(paths)
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1", "private-zalo-uid", "Tài khoản thử")
    for index in range(1, 4):
        timestamp = 1_700_000_000_000 + index
        storage.apply_event(
            {
                "eventId": f"event-{index}",
                "connectionId": "connection-1",
                "seq": index,
                "eventType": "message",
                "accountId": "account-1",
                "parserVersion": 1,
                "normalized": {
                    "messageId": f"message-{index}",
                    "threadId": "thread-1",
                    "threadKind": "user",
                    "senderId": "sender-1",
                    "senderName": "Người gửi",
                    "serverTsMs": timestamp,
                    "kind": "image",
                    "text": f"Nội dung {index}",
                    "media": [
                        {
                            "kind": "image",
                            "ordinal": 0,
                            "candidates": ["https://photo.zadn.vn/private-candidate.jpg"],
                            "originalName": "anh.jpg",
                            "declaredMime": "image/jpeg",
                            "declaredSize": 12,
                        }
                    ] if index == 1 else [],
                },
                "raw": {"secret": "raw-secret"},
            }
        )
    commands: list[str] = []
    setting_changes: list[dict[str, int]] = []
    service = RemoteAccessService(
        paths,
        secrets,
        storage,
        "account-1",
        lambda: MediaSettings(),
        lambda: {"state": "online", "message": "Đang lưu tin nhắn mới"},
        lambda: "https://example.trycloudflare.com",
    )
    service.commandRequested.connect(commands.append)

    def handle_settings(request):
        setting_changes.append(request["changes"])
        service.complete_settings(request["requestId"])

    service.settingsRequested.connect(handle_settings, Qt.DirectConnection)
    port = service.start()
    client = RemoteClient(port, f"/r/{service.link_id}")
    yield service, storage, paths, client, commands, setting_changes
    service.stop()
    storage.close()


def pair(client: RemoteClient, token: str, name: str = "Điện thoại thử", device_id: str = "") -> dict[str, Any]:
    status, _headers, data = client.request(
        "POST",
        f"{client.base_path}/api/pair",
        {"token": token, "deviceName": name, "deviceId": device_id},
    )
    assert status == 200, data
    assert "nsm_access" in client.cookies and "nsm_refresh" in client.cookies
    return data


def create_media(
    storage: Storage,
    paths: AppPaths,
    *,
    payload: bytes = b"plaintext-media",
    mime: str = "application/octet-stream",
    name: str | None = "tệp.bin",
    kind: str = "file",
    account_id: str = "account-1",
    downloaded: bool = True,
    thread_id: str | None = None,
) -> str:
    token = hashlib.sha256(f"{account_id}:{name}:{mime}:{payload!r}".encode()).hexdigest()[:20]
    media_id = storage.apply_event(
        {
            "eventId": f"event-{token}",
            "connectionId": f"connection-{token}",
            "seq": 1,
            "eventType": "message",
            "accountId": account_id,
            "parserVersion": 1,
            "normalized": {
                "messageId": f"message-{token}",
                "threadId": f"thread-{token}",
                "threadKind": "user",
                "senderId": "sender-1",
                "senderName": "Người gửi",
                "serverTsMs": 1_700_000_100_000,
                "kind": kind,
                "text": "",
                "media": [
                    {
                        "kind": kind,
                        "ordinal": 0,
                        "candidates": ["https://photo.zadn.vn/private-candidate.bin"],
                        "originalName": name,
                        "declaredMime": mime,
                        "declaredSize": len(payload),
                    }
                ],
            },
            "raw": {"secret": "raw-secret"},
        }
    )["mediaIds"][0]
    if downloaded:
        digest = hashlib.sha256(payload).hexdigest()
        blob = paths.blob_path(digest)
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(payload)
        storage.media_downloaded(media_id, digest, paths.blob_relative_path(digest), mime, len(payload))
    return media_id


def test_read_state_syncs_between_mobile_and_desktop(remote):
    service, storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())

    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/conversations/thread-1/read", {"isRead": True}
    )
    assert status == 200 and data["changed"] == 3
    assert storage.unread_count("account-1") == 0

    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/conversations/thread-1/read", {"isRead": False}
    )
    assert status == 200 and data["changed"] == 1
    assert storage.unread_count("account-1") == 1

    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/messages/message-3/read", {"isRead": True}
    )
    assert status == 200 and data["changed"] == 1
    assert storage.unread_count("account-1") == 0

    status, _headers, conversations = client.request("GET", f"{client.base_path}/api/conversations?unread=1")
    assert status == 200 and conversations["items"] == []


def test_remote_messages_expose_self_direction_and_delivery(remote):
    service, storage, _paths, client, _commands, _settings = remote
    storage.apply_event(
        {
            "eventId": "event-self",
            "connectionId": "connection-self",
            "seq": 1,
            "eventType": "message",
            "accountId": "account-1",
            "origin": "outbound",
            "normalized": {
                "messageId": "message-self",
                "threadId": "thread-1",
                "threadKind": "user",
                "senderId": "private-zalo-uid",
                "senderName": "Tài khoản thử",
                "serverTsMs": 1_700_000_010_000,
                "kind": "text",
                "text": "Tin nhắn tôi gửi",
                "media": [],
                "isSelf": True,
                "cliMsgId": "client-self",
                "deliveryStatus": "sent",
                "clientRequestId": "request-self",
            },
            "raw": {},
        }
    )
    pair(client, service.create_pairing())
    status, _headers, messages = client.request(
        "GET", f"{client.base_path}/api/conversations/thread-1/messages?limit=10"
    )
    assert status == 200
    item = next(message for message in messages["items"] if message["id"] == "message-self")
    assert item["isSelf"] is True
    assert item["direction"] == "outgoing"
    assert item["deliveryStatus"] == "sent"
    assert item["isRead"] is True


def test_has_more_is_false_when_total_matches_limit(remote):
    service, _storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    status, _headers, messages = client.request(
        "GET", f"{client.base_path}/api/conversations/thread-1/messages?limit=3"
    )
    assert status == 200
    assert len(messages["items"]) == 3
    assert messages["hasMore"] is False
    assert messages["nextCursor"] == ""


def test_static_assets_support_gzip_etag_and_304(remote):
    service, _storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    cookie = "; ".join(f"{key}={value}" for key, value in client.cookies.items())
    connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
    connection.request(
        "GET",
        f"{client.base_path}/",
        headers={"Cookie": cookie, "X-Notistalker-Client": "mobile-v1", "Accept-Encoding": "gzip"},
    )
    response = connection.getresponse()
    payload = response.read()
    etag = response.getheader("ETag")
    assert response.status == 200
    assert response.getheader("Content-Encoding") == "gzip"
    assert etag
    assert b"Notistalker" in gzip.decompress(payload)
    connection.close()

    connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
    connection.request(
        "GET",
        f"{client.base_path}/",
        headers={"Cookie": cookie, "X-Notistalker-Client": "mobile-v1", "Accept-Encoding": "gzip", "If-None-Match": etag},
    )
    response = connection.getresponse()
    assert response.status == 304
    assert response.read() == b""
    connection.close()


def test_pairing_is_one_time_encrypted_and_scoped(remote):
    service, _storage, paths, client, _commands, _settings = remote
    token = service.create_pairing()
    pairing_url = service.pairing_url("https://random.trycloudflare.com", token)
    assert pairing_url.endswith(f"#pair={token}")
    assert token not in pairing_url.split("#", 1)[0]

    result = pair(client, token)
    assert result["device"]["name"] == "Điện thoại thử"
    state_bytes = service.state_file.read_bytes()
    assert token.encode() not in state_bytes
    assert "Điện thoại thử".encode() not in state_bytes
    assert client.cookies["nsm_access"].encode() not in state_bytes

    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/pair", {"token": token, "deviceName": "Máy khác"}
    )
    assert status == 401
    assert data["code"] == "invalid_pairing"

    status, headers, data = client.request("GET", f"{client.base_path}/")
    assert status == 200
    assert "content-security-policy" in headers
    assert headers["x-content-type-options"] == ["nosniff"]
    status, _headers, _data = client.request("GET", client.base_path)
    assert status == 308

    status, headers, data = client.request("GET", f"{client.base_path}/scan-link")
    assert status == 200
    assert headers["content-type"] == ["text/html; charset=utf-8"]
    assert data.startswith(b"<!doctype html>")

    status, headers, data = client.request("GET", f"{client.base_path}/%23pair={token}")
    assert status == 200
    assert headers["content-type"] == ["text/html; charset=utf-8"]
    assert data.startswith(b"<!doctype html>")


def test_bootstrap_conversations_and_messages_do_not_leak_internal_fields(remote):
    service, _storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())

    status, _headers, bootstrap = client.request("GET", f"{client.base_path}/api/bootstrap")
    assert status == 200
    assert bootstrap["summary"] == {"conversations": 1, "messages": 3, "recalled": 0, "unread": 3}
    assert bootstrap["accountName"] == "Tài khoản thử"
    assert "private-zalo-uid" not in json.dumps(bootstrap)
    assert bootstrap["capture"]["state"] == "online"

    status, _headers, conversations = client.request("GET", f"{client.base_path}/api/conversations?q={quote('Nội dung')}")
    assert status == 200
    assert conversations["items"][0]["threadId"] == "thread-1"

    status, _headers, messages = client.request(
        "GET", f"{client.base_path}/api/conversations/thread-1/messages?limit=2"
    )
    assert status == 200
    assert [item["id"] for item in messages["items"]] == ["message-2", "message-3"]
    assert messages["items"][0]["isRead"] is False
    assert messages["hasMore"] is True
    serialized = json.dumps(messages)
    assert "private-candidate" not in serialized
    assert "relative_path" not in serialized
    assert "raw-secret" not in serialized

    status, _headers, older = client.request(
        "GET",
        f"{client.base_path}/api/conversations/thread-1/messages?limit=2&before={messages['nextCursor']}",
    )
    assert status == 200
    assert [item["id"] for item in older["items"]] == ["message-1"]
    assert older["items"][0]["media"][0]["available"] is False


def test_media_range_and_path_validation(remote):
    service, storage, paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    media_id = storage.apply_event(
        {
            "eventId": "event-media",
            "connectionId": "connection-1",
            "seq": 10,
            "eventType": "message",
            "accountId": "account-1",
            "normalized": {
                "messageId": "message-media",
                "threadId": "thread-media",
                "senderName": "Người gửi",
                "kind": "image",
                "text": "",
                "media": [{"kind": "image", "candidates": ["https://photo.zadn.vn/a.jpg"], "originalName": "a.jpg"}],
            },
        }
    )["mediaIds"][0]
    payload = b"0123456789"
    digest = hashlib.sha256(payload).hexdigest()
    blob = paths.blob_path(digest)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(payload)
    storage.media_downloaded(media_id, digest, paths.blob_relative_path(digest), "image/png", len(payload))

    status, headers, data = client.request("GET", f"{client.base_path}/api/media/{media_id}")
    assert status == 200
    assert data == payload
    assert headers["content-type"] == ["image/png"]
    assert headers["accept-ranges"] == ["bytes"]

    connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
    cookie = "; ".join(f"{key}={value}" for key, value in client.cookies.items())
    connection.request(
        "GET",
        f"{client.base_path}/api/media/{media_id}",
        headers={"Cookie": cookie, "X-Notistalker-Client": "mobile-v1", "Range": "bytes=2-5"},
    )
    response = connection.getresponse()
    assert response.status == 206
    assert response.read() == b"2345"
    assert response.getheader("Content-Range") == f"bytes 2-5/{len(payload)}"
    connection.close()

    storage.connection.execute(
        "UPDATE media SET relative_path = '../../outside' WHERE media_id = ?", (media_id,)
    )
    status, _headers, data = client.request("GET", f"{client.base_path}/api/media/{media_id}")
    assert status == 404

    avatar_bytes = b"\x89PNG\r\n\x1a\n" + b"avatar-data"
    av_digest = hashlib.sha256(avatar_bytes).hexdigest()
    av_file = paths.avatar_path(av_digest)
    av_file.parent.mkdir(parents=True, exist_ok=True)
    av_file.write_bytes(avatar_bytes)
    storage.connection.execute(
        "INSERT INTO avatar_cache(url, sha256, relative_path, state, updated_at_ms) VALUES (?, ?, ?, 'downloaded', 1)",
        ("https://s120-ava-talk.zadn.vn/av.png", av_digest, paths.avatar_relative_path(av_digest)),
    )
    status, headers, data = client.request("GET", f"{client.base_path}/api/avatar/{av_digest}")
    assert status == 200
    assert data == avatar_bytes
    assert headers["content-type"] == ["image/png"]


def test_media_streams_exact_plaintext_without_internal_fields(remote):
    service, storage, paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    payload = bytes(range(256)) + b"\x00plaintext-local-blob\xff" * 17
    media_id = create_media(storage, paths, payload=payload, mime="image/png", name="ảnh.png", kind="image")

    status, headers, data = client.request("GET", f"{client.base_path}/api/media/{media_id}")
    assert status == 200
    assert data == payload
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256(payload).hexdigest()
    assert headers["content-length"] == [str(len(payload))]
    assert headers["x-content-type-options"] == ["nosniff"]
    assert headers["accept-ranges"] == ["bytes"]
    assert headers["etag"] and headers["etag"][0]
    csp = headers["content-security-policy"][0]
    assert "sandbox" in csp and "allow-downloads" in csp
    assert b"candidates_ciphertext" not in data
    assert b"metadata_ciphertext" not in data
    assert b"private-candidate" not in data

    message_id = storage.get_media(media_id)["message_id"]
    thread_id = storage.connection.execute(
        "SELECT thread_id FROM messages WHERE account_id = ? AND message_id = ?",
        ("account-1", message_id),
    ).fetchone()[0]
    status, _headers, messages = client.request(
        "GET", f"{client.base_path}/api/conversations/{thread_id}/messages"
    )
    assert status == 200
    serialized = json.dumps(messages)
    assert "candidates_ciphertext" not in serialized
    assert "metadata_ciphertext" not in serialized
    assert "private-candidate" not in serialized
    assert "relative_path" not in serialized
    assert messages["items"][0]["media"][0]["sha256"] == hashlib.sha256(payload).hexdigest()


@pytest.mark.parametrize(
    ("mime", "preview_disposition"),
    [
        ("image/png", "inline"),
        ("application/pdf", "inline"),
        ("video/mp4", "inline"),
        ("audio/mpeg", "inline"),
        ("application/octet-stream", "attachment"),
    ],
)
def test_media_download_query_forces_attachment_for_every_mime(remote, mime, preview_disposition):
    service, storage, paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    payload = b"plaintext-" + mime.encode("ascii")
    media_id = create_media(storage, paths, payload=payload, mime=mime, name="tệp tải về.bin")
    url = f"{client.base_path}/api/media/{media_id}"

    status, headers, data = client.request("GET", url)
    assert status == 200 and data == payload
    assert headers["content-disposition"][0].split(";", 1)[0] == preview_disposition

    status, headers, data = client.request("GET", f"{url}?download=1")
    assert status == 200 and data == payload
    assert headers["content-disposition"][0].split(";", 1)[0] == "attachment"
    assert "allow-downloads" in headers["content-security-policy"][0]


@pytest.mark.parametrize(
    "name",
    [
        'ảnh "đính kèm";\r\nX-Injected: yes.jpg',
        "../../outside.pdf",
        "相手册.pdf",
        "ả" * 200 + ".pdf",
        None,
    ],
)
def test_media_filename_has_safe_ascii_and_utf8_fallbacks(remote, name):
    service, storage, paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    media_id = create_media(storage, paths, name=name, mime="application/pdf")
    status, headers, data = client.request("GET", f"{client.base_path}/api/media/{media_id}?download=1")
    assert status == 200 and data == b"plaintext-media"
    disposition = headers["content-disposition"][0]
    match = re.search(r'filename="([^"]*)"', disposition)
    assert match, disposition
    fallback = match.group(1)
    assert fallback.isascii()
    assert re.fullmatch(r"[A-Za-z0-9._-]+", fallback)
    assert fallback not in {".", ".."}
    assert len(fallback) <= 120
    assert "/" not in fallback and "\\" not in fallback
    assert "\r" not in disposition and "\n" not in disposition
    assert disposition.isascii()
    assert f"filename*=UTF-8''{quote(name or 'tệp', safe='')}" in disposition


def test_media_304_range_and_unsatisfiable_range_are_preserved(remote):
    service, storage, paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    payload = b"0123456789abcdef"
    media_id = create_media(storage, paths, payload=payload, mime="video/mp4", name="video.mp4", kind="video")
    url = f"{client.base_path}/api/media/{media_id}?download=1"

    status, headers, data = client.request("GET", url)
    assert status == 200 and data == payload
    etag = headers["etag"][0]
    status, headers, data = client.request(
        "GET", url, request_headers={"If-None-Match": etag, "Range": "bytes=0-3"}
    )
    assert status == 304 and data == b""
    assert headers["etag"] == [etag]
    assert headers["content-disposition"][0].startswith("attachment;")
    assert headers["x-content-type-options"] == ["nosniff"]
    assert "allow-downloads" in headers["content-security-policy"][0]

    status, headers, data = client.request("GET", url, request_headers={"Range": "bytes=4-9"})
    assert status == 206 and data == b"456789"
    assert headers["content-range"] == [f"bytes 4-9/{len(payload)}"]
    assert headers["content-disposition"][0].startswith("attachment;")

    status, headers, data = client.request("GET", url, request_headers={"Range": "bytes=-4"})
    assert status == 206 and data == b"cdef"
    assert headers["content-range"] == [f"bytes 12-15/{len(payload)}"]

    status, headers, data = client.request("GET", url, request_headers={"Range": "bytes=99-100"})
    assert status == 416 and data == b""
    assert headers["content-range"] == [f"bytes */{len(payload)}"]


def test_unavailable_media_remains_404(remote):
    service, storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    media_id = create_media(storage, service.paths, downloaded=False)
    status, _headers, data = client.request("GET", f"{client.base_path}/api/media/{media_id}")
    assert status == 404
    assert data["code"] == "media_unavailable"


def test_request_media_download_is_authenticated_scoped_and_emits_signal(remote):
    service, storage, paths, client, _commands, _settings = remote
    requested: list[str] = []
    service.mediaDownloadRequested.connect(requested.append, Qt.DirectConnection)
    media_id = create_media(storage, paths, downloaded=False)
    url = f"{client.base_path}/api/media/{media_id}/request-download"

    anonymous = RemoteClient(client.port, client.base_path)
    status, _headers, data = anonymous.request("POST", url, {})
    assert status == 401 and data["code"] == "invalid_session"
    assert requested == []

    pair(client, service.create_pairing())
    status, _headers, data = client.request("POST", url, {}, origin="https://evil.example")
    assert status == 403 and data["code"] == "invalid_origin"
    assert requested == []

    status, _headers, data = client.request("GET", f"{client.base_path}/api/media/{media_id}")
    assert status == 404
    status, _headers, data = client.request("POST", url, {})
    assert status == 202
    assert data == {"ok": True, "mediaId": media_id, "state": "pending"}
    assert requested == [media_id]
    serialized = json.dumps(data)
    assert "candidate" not in serialized
    assert "token" not in serialized
    assert "http" not in serialized

    storage.ensure_account("account-2", "other-private-uid", "Tài khoản khác")
    foreign_id = create_media(storage, paths, account_id="account-2", downloaded=False, name="khác.bin")
    status, _headers, data = client.request("POST", f"{client.base_path}/api/media/{foreign_id}/request-download", {})
    assert status == 404 and data["code"] == "media_unavailable"
    status, _headers, _data = client.request("GET", f"{client.base_path}/api/media/{foreign_id}")
    assert status == 404
    with pytest.raises(RemoteError) as error:
        service.request_media_download(foreign_id)
    assert error.value.status == 404
    assert requested == [media_id]

    storage.media_failed(media_id, "network")
    assert service.request_media_download(media_id) == {"mediaId": media_id, "state": "failed"}
    assert requested == [media_id, media_id]


def test_request_media_download_is_rate_limited(remote):
    service, storage, paths, client, _commands, _settings = remote
    requested: list[str] = []
    service.mediaDownloadRequested.connect(requested.append, Qt.DirectConnection)
    pair(client, service.create_pairing())
    media_id = create_media(storage, paths, downloaded=False)
    url = f"{client.base_path}/api/media/{media_id}/request-download"

    for _index in range(12):
        status, _headers, data = client.request("POST", url, {})
        assert status == 202, data
    status, _headers, data = client.request("POST", url, {})
    assert status == 429
    assert data["code"] == "rate_limited"
    assert requested == [media_id] * 12


def test_mobile_service_worker_bypasses_api_cache():
    source = (Path(__file__).resolve().parents[1] / "src/notistalker/mobile/sw.js").read_text(encoding="utf-8")
    guard = source.index("url.pathname.startsWith(apiPath)")
    assert guard < source.index('request.mode === "navigate"')
    assert "return;" in source[guard : guard + 100]


def test_refresh_rotation_revoke_and_persistent_device_session(remote):
    service, _storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    old_refresh = client.cookies["nsm_refresh"]
    status, headers, data = client.request("POST", f"{client.base_path}/api/session/refresh", {})
    assert status == 200
    assert data["ok"] is True
    assert client.cookies["nsm_refresh"] != old_refresh
    assert all("HttpOnly" in value and "Secure" in value and "SameSite=Strict" in value for value in headers["set-cookie"])

    client.cookies["nsm_refresh"] = old_refresh
    status, _headers, data = client.request("POST", f"{client.base_path}/api/session/refresh", {})
    assert status == 401
    client.cookies["nsm_refresh"] = data.get("refresh", client.cookies.get("nsm_refresh", ""))

    status, _headers, _data = client.request("POST", f"{client.base_path}/api/session/revoke", {})
    assert status == 200
    status, _headers, _data = client.request("GET", f"{client.base_path}/api/bootstrap")
    assert status == 401


def test_device_session_survives_restart(qapp, remote):
    service, storage, paths, client, _commands, _settings = remote
    pair(client, service.create_pairing(), "Điện thoại lâu dài")
    service.stop()

    restarted = RemoteAccessService(
        paths,
        SecretsStore(paths),
        storage,
        "account-1",
        lambda: MediaSettings(),
        lambda: {"state": "online", "message": "Đang lưu tin nhắn mới"},
    )
    restarted.start()
    client.port = restarted.port
    try:
        status, _headers, bootstrap = client.request("GET", f"{client.base_path}/api/bootstrap")
        assert status == 200
        assert bootstrap["device"]["name"] == "Điện thoại lâu dài"
    finally:
        restarted.stop()


def test_pairing_replaces_same_phone_installation(remote):
    service, _storage, _paths, client, _commands, _settings = remote
    installation_id = "devinstall_" + "a" * 24
    pair(client, service.create_pairing(), "Điện thoại Android", installation_id)
    old_access = client.cookies["nsm_access"]
    pair(client, service.create_pairing(), "Điện thoại Android", installation_id)
    assert len(service.devices()) == 1
    client.cookies["nsm_access"] = old_access
    status, _headers, _data = client.request("GET", f"{client.base_path}/api/bootstrap")
    assert status == 401


def test_pairing_replaces_oldest_same_name_phone_after_origin_change(remote):
    service, _storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing(), "Điện thoại Android")
    pair(client, service.create_pairing(), "Điện thoại Android")
    assert len(service.devices()) == 1


def test_corrupt_remote_state_disables_remote_without_losing_archive(remote):
    service, storage, paths, _client, _commands, _settings = remote
    service.stop()
    service.state_file.write_bytes(b"not-valid-json")
    restarted = RemoteAccessService(
        paths,
        SecretsStore(paths),
        storage,
        "account-1",
        lambda: MediaSettings(),
        lambda: {"state": "stopped", "message": "Chưa kết nối"},
    )
    assert restarted.available is False
    assert restarted.devices() == []
    with pytest.raises(RuntimeError):
        restarted.start()
    assert storage.archive_summary("account-1")["messages"] == 3


def test_revoke_all_invalidates_outstanding_pairing(remote):
    service, _storage, _paths, client, _commands, _settings = remote
    token = service.create_pairing()
    service.revoke_all()
    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/pair", {"token": token, "deviceName": "Điện thoại mới"}
    )
    assert status == 401
    assert data["code"] == "invalid_pairing"


def test_conversations_are_paginated_without_silent_truncation(remote):
    service, storage, _paths, client, _commands, _settings = remote
    pair(client, service.create_pairing())
    now = 1_700_000_000_000
    for index in range(105):
        storage.connection.execute(
            """
            INSERT INTO conversations(account_id, thread_id, kind, name, last_event_at_ms)
            VALUES (?, ?, 'user', ?, ?)
            """,
            ("account-1", f"extra-thread-{index:03d}", f"Hội thoại {index:03d}", now + index),
        )

    first = client.request("GET", f"{client.base_path}/api/conversations?limit=50")[2]
    assert len(first["items"]) == 50
    assert first["hasMore"] is True
    second = client.request(
        "GET", f"{client.base_path}/api/conversations?limit=50&before={first['nextCursor']}"
    )[2]
    assert len(second["items"]) == 50
    third = client.request(
        "GET", f"{client.base_path}/api/conversations?limit=50&before={second['nextCursor']}"
    )[2]
    assert len(third["items"]) == 6
    assert third["hasMore"] is False
    thread_ids = [item["threadId"] for item in first["items"] + second["items"] + third["items"]]
    assert len(set(thread_ids)) == 106


def test_legacy_api_base_redirect_and_stale_link_diagnostics(remote):
    service, _storage, _paths, client, _commands, _settings = remote

    status, headers, _data = client.request("GET", "/r/api/bootstrap")
    assert status == 307
    assert headers["location"] == [f"/r/{service.link_id}/api/bootstrap"]

    status, headers, _data = client.request("GET", f"{client.base_path}//api/bootstrap")
    assert status == 401
    assert headers["content-type"] == ["application/json; charset=utf-8"]

    status, _headers, data = client.request("GET", "/r/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/")
    assert status == 404
    assert data["code"] == "stale_link"
    assert "QR mới" in data["message"]


def test_command_settings_validation_csrf_and_host_allowlist(qapp, remote):
    service, _storage, _paths, client, commands, settings = remote
    pair(client, service.create_pairing())

    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/connection", {"action": "disconnect"}
    )
    assert status == 202
    assert data["action"] == "disconnect"
    qapp.processEvents()
    assert commands == ["disconnect"]

    status, _headers, data = client.request(
        "POST",
        f"{client.base_path}/api/settings",
        {"imageLimit": 30, "fileLimit": 120, "videoLimit": 300},
    )
    assert status == 200
    assert data["limits"]["imageLimit"] == 30 * MIB
    qapp.processEvents()
    assert settings == [{"imageLimit": 30 * MIB, "fileLimit": 120 * MIB, "videoLimit": 300 * MIB}]

    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/settings", {"imageLimit": 0, "fileLimit": 120, "videoLimit": 300}
    )
    assert status == 400
    assert data["code"] == "invalid_limit"

    status, _headers, data = client.request(
        "POST",
        f"{client.base_path}/api/connection",
        {"action": "disconnect"},
        origin="https://evil.example",
    )
    assert status == 403
    assert data["code"] == "invalid_origin"

    status, _headers, data = client.request(
        "POST", f"{client.base_path}/api/connection", {"action": "disconnect"}, client_header=False
    )
    assert status == 403
    assert data["code"] == "invalid_client"

    status, _headers, data = client.request("GET", f"{client.base_path}/", host="evil.example")
    assert status == 421
    assert data["code"] == "invalid_host"

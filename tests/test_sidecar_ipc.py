from __future__ import annotations

import asyncio
import base64
import json
import secrets

import pytest
import websockets
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.sidecar import PROTOCOL_VERSION, SidecarConnection, SidecarSupervisor, _derive_ipc_key


def _decrypt_frame(key: bytes, raw: str, direction: str) -> dict:
    frame = json.loads(raw)
    assert frame["v"] == PROTOCOL_VERSION
    assert frame["dir"] == direction
    seq = frame["seq"]
    nonce = bytes.fromhex(frame["nonce"])
    aad = f"{PROTOCOL_VERSION}|{direction}|{seq}".encode()
    plaintext = AESGCM(key).decrypt(nonce, base64.b64decode(frame["ciphertext"]), aad)
    return json.loads(plaintext)


async def _encrypt_frame(key: bytes, value: dict, seq: int) -> str:
    nonce = secrets.token_bytes(12)
    aad = f"{PROTOCOL_VERSION}|s2c|{seq}".encode()
    plaintext = json.dumps(value, separators=(",", ":")).encode()
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    return json.dumps(
        {"v": PROTOCOL_VERSION, "dir": "s2c", "seq": seq, "nonce": nonce.hex(), "ciphertext": base64.b64encode(ciphertext).decode()},
        separators=(",", ":"),
    )


@pytest.mark.asyncio
async def test_sidecar_client_handshake_and_encrypted_event(monkeypatch):
    cipher_instances = []
    original_aesgcm = AESGCM

    def track_aesgcm(key):
        cipher_instances.append(key)
        return original_aesgcm(key)

    monkeypatch.setattr("notistalker.sidecar.AESGCM", track_aesgcm)
    token = "ab" * 32
    ipc_key = new_key()
    received = asyncio.Event()
    events = []
    statuses = []

    async def handler(websocket):
        hello = json.loads(await websocket.recv())
        assert hello["type"] == "hello"
        assert hello["token"] == token
        client_nonce = bytes.fromhex(hello["clientNonce"])
        server_nonce = bytes.fromhex("cd" * 32)
        key = _derive_ipc_key(ipc_key, client_nonce, server_nonce)
        await websocket.send(json.dumps({"type": "hello.ok", "serverNonce": server_nonce.hex(), "protocolVersion": PROTOCOL_VERSION}))
        restore_frame = await websocket.recv()
        assert "session-secret" not in restore_frame
        restore = _decrypt_frame(key, restore_frame, "c2s")
        assert restore["type"] == "account.restore"
        assert restore["session"] == {"cookie": "session-secret"}
        await websocket.send(await _encrypt_frame(key, {"type": "status", "state": "online", "message": "Đang lưu"}, 1))
        event = {
            "type": "event",
            "eventId": "event-1",
            "connectionId": "connection-1",
            "seq": 1,
            "eventType": "message",
            "accountId": "account-1",
            "normalized": {"messageId": "msg-1"},
            "raw": {"text": "Xin chào"},
        }
        await websocket.send(await _encrypt_frame(key, event, 2))
        await websocket.wait_closed()

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        connection = SidecarConnection(
            port,
            token,
            ipc_key,
            {"cookie": "session-secret"},
            None,
            {
                "connected": lambda: None,
                "status": lambda state, message: statuses.append((state, message)),
                "qr": lambda state, image: None,
                "session_requested": lambda request_id, session: None,
                "account_ready": lambda request_id, uid, name: None,
                "event": lambda value: (events.append(value), received.set()),
                "fatal": lambda code, message: None,
                "account_id": lambda: "account-1",
            },
        )
        task = asyncio.create_task(connection.run())
        await asyncio.wait_for(received.wait(), timeout=3)
        connection.stop()
        await asyncio.wait_for(task, timeout=3)
    assert statuses == [("online", "Đang lưu")]
    assert events[0]["eventId"] == "event-1"
    assert events[0]["raw"]["text"] == "Xin chào"
    assert len(cipher_instances) == 1


@pytest.mark.asyncio
async def test_sidecar_client_holds_send_lock_through_websocket_send():
    key = new_key()
    connection = SidecarConnection(0, "ab" * 32, key, None, None, {})
    connection.key = key
    connection._aesgcm = AESGCM(key)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    sent = []

    class FakeWebSocket:
        async def send(self, raw):
            seq = json.loads(raw)["seq"]
            if seq == 1:
                first_started.set()
                await release_first.wait()
            sent.append(raw)

    connection.websocket = FakeWebSocket()
    first = asyncio.create_task(connection.send_command({"type": "first"}))
    await asyncio.wait_for(first_started.wait(), timeout=1)
    second = asyncio.create_task(connection.send_command({"type": "second"}))
    await asyncio.sleep(0)
    assert sent == []
    assert second.done() is False

    release_first.set()
    await asyncio.wait_for(asyncio.gather(first, second), timeout=1)
    assert [json.loads(raw)["seq"] for raw in sent] == [1, 2]
    assert [_decrypt_frame(key, raw, "c2s")["type"] for raw in sent] == ["first", "second"]


@pytest.mark.asyncio
async def test_sidecar_client_avoids_utf8_encode_for_small_frames():
    key = new_key()
    statuses = []
    connection = SidecarConnection(
        0,
        "ab" * 32,
        key,
        None,
        None,
        {
            "status": lambda state, message: statuses.append((state, message)),
            "qr": lambda state, image: None,
            "session_requested": lambda request_id, session: None,
            "account_ready": lambda request_id, uid, name: None,
            "event": lambda value: None,
            "fatal": lambda code, message: None,
        },
    )
    connection.key = key
    connection._aesgcm = AESGCM(key)

    class CountingFrame(str):
        encode_calls = 0

        def encode(self, *args, **kwargs):
            self.encode_calls += 1
            return super().encode(*args, **kwargs)

    raw_frame = CountingFrame(await _encrypt_frame(key, {"type": "status", "state": "online", "message": "Đang lưu"}, 0))
    await connection._handle_frame(raw_frame)
    assert statuses == [("online", "Đang lưu")]
    assert raw_frame.encode_calls == 0


@pytest.mark.asyncio
async def test_sidecar_command_errors_are_correlated_and_nonfatal():
    key = new_key()
    results = []
    errors = []
    fatals = []
    catalogs = []
    connection = SidecarConnection(
        0,
        "ab" * 32,
        key,
        None,
        None,
        {
            "command_result": lambda *args: results.append(args),
            "command_error": lambda *args: errors.append(args),
            "fatal": lambda *args: fatals.append(args),
            "sticker_catalog": lambda *args: catalogs.append(args),
        },
    )
    connection.key = key
    connection._aesgcm = AESGCM(key)
    frames = [
        ({"type": "command.ok", "requestId": "send-1", "commandType": "message.send"}, 0),
        ({"type": "command.error", "requestId": "send-2", "commandType": "message.send", "code": "send_failed", "message": "Không gửi được"}, 1),
        ({"type": "heartbeat.ok", "requestId": "heartbeat-1"}, 2),
        ({"type": "sticker.catalog", "requestId": "catalog-1", "items": [{"id": "12"}]}, 3),
    ]
    for message, seq in frames:
        await connection._handle_frame(await _encrypt_frame(key, message, seq))

    assert results == [("send-1", "ok", "")]
    assert errors == [("send-2", "send_failed", "Không gửi được")]
    assert fatals == []
    assert catalogs == [("catalog-1", [{"id": "12"}])]

    await connection._handle_frame(
        await _encrypt_frame(
            key,
            {
                "type": "command.error",
                "requestId": "restore-1",
                "commandType": "account.restore",
                "code": "session_invalid",
                "message": "Phiên hết hạn",
            },
            4,
        )
    )
    assert fatals == [("session_invalid", "Phiên hết hạn")]


@pytest.mark.asyncio
async def test_sidecar_backfill_progress_and_command_errors_are_nonfatal():
    key = new_key()
    progress = []
    results = []
    errors = []
    fatals = []
    connection = SidecarConnection(
        0,
        "ab" * 32,
        key,
        None,
        None,
        {
            "backfill_progress": progress.append,
            "command_result": lambda *args: results.append(args),
            "command_error": lambda *args: errors.append(args),
            "fatal": lambda *args: fatals.append(args),
        },
    )
    connection.key = key
    connection._aesgcm = AESGCM(key)
    frames = [
        (
            {
                "type": "backfill.progress",
                "requestId": "backfill-1",
                "threadId": "thread-1",
                "mode": "cloud",
                "phase": "fetching",
                "page": 1,
                "fetched": 30,
                "archived": 12,
                "expected": None,
                "hasMore": True,
            },
            0,
        ),
        ({"type": "command.ok", "requestId": "backfill-1", "commandType": "message.backfill"}, 1),
        (
            {
                "type": "command.error",
                "requestId": "backfill-2",
                "commandType": "message.backfill",
                "code": "backfill_failed",
                "message": "Không tải được",
            },
            2,
        ),
    ]
    for message, seq in frames:
        await connection._handle_frame(await _encrypt_frame(key, message, seq))

    assert progress == [frames[0][0]]
    assert results == [("backfill-1", "ok", "")]
    assert errors == [("backfill-2", "backfill_failed", "Không tải được")]
    assert fatals == []


@pytest.mark.asyncio
async def test_sidecar_board_snapshot_events_and_errors_are_nonfatal():
    key = new_key()
    snapshots = []
    events = []
    results = []
    errors = []
    fatals = []
    connection = SidecarConnection(
        0,
        "ab" * 32,
        key,
        None,
        None,
        {
            "board_snapshot": lambda *args: snapshots.append(args),
            "board_event": events.append,
            "command_result": lambda *args: results.append(args),
            "command_error": lambda *args: errors.append(args),
            "fatal": lambda *args: fatals.append(args),
        },
    )
    connection.key = key
    connection._aesgcm = AESGCM(key)
    frames = [
        ({"type": "board.snapshot", "requestId": "board-1", "threadId": "group-1", "items": [{"id": "poll-1", "kind": "poll", "payload": {}}]}, 0),
        ({"type": "board.event", "threadId": "group-1", "eventType": "update_board", "data": {}}, 1),
        ({"type": "command.ok", "requestId": "board-1", "commandType": "board.list"}, 2),
        ({"type": "command.error", "requestId": "board-2", "commandType": "board.list", "code": "board_failed", "message": "Lỗi board"}, 3),
    ]
    for message, seq in frames:
        await connection._handle_frame(await _encrypt_frame(key, message, seq))
    assert snapshots == [("board-1", "group-1", frames[0][0]["items"])]
    assert events == [frames[1][0]]
    assert results == [("board-1", "ok", "")]
    assert errors == [("board-2", "board_failed", "Lỗi board")]
    assert fatals == []


@pytest.mark.asyncio
async def test_sidecar_conversation_state_snapshot_and_errors_are_nonfatal():
    key = new_key()
    snapshots = []
    results = []
    errors = []
    fatals = []
    connection = SidecarConnection(
        0,
        "ab" * 32,
        key,
        None,
        None,
        {
            "conversation_state": lambda *args: snapshots.append(args),
            "command_result": lambda *args: results.append(args),
            "command_error": lambda *args: errors.append(args),
            "fatal": lambda *args: fatals.append(args),
        },
    )
    connection.key = key
    connection._aesgcm = AESGCM(key)
    frames = [
        ({"type": "conversation.state", "requestId": "state-1", "snapshot": {"pinned": ["group-1"]}}, 0),
        ({"type": "command.ok", "requestId": "state-1", "commandType": "conversation.state"}, 1),
        ({"type": "command.error", "requestId": "state-2", "commandType": "conversation.state", "code": "conversation_state_failed", "message": "Lỗi trạng thái"}, 2),
    ]
    for message, seq in frames:
        await connection._handle_frame(await _encrypt_frame(key, message, seq))
    assert snapshots == [("state-1", {"pinned": ["group-1"]})]
    assert results == [("state-1", "ok", "")]
    assert errors == [("state-2", "conversation_state_failed", "Lỗi trạng thái")]
    assert fatals == []


@pytest.mark.asyncio
async def test_sidecar_group_members_snapshot_and_errors_are_nonfatal():
    key = new_key()
    snapshots = []
    results = []
    errors = []
    fatals = []
    connection = SidecarConnection(
        0,
        "ab" * 32,
        key,
        None,
        None,
        {
            "group_members": lambda *args: snapshots.append(args),
            "command_result": lambda *args: results.append(args),
            "command_error": lambda *args: errors.append(args),
            "fatal": lambda *args: fatals.append(args),
        },
    )
    connection.key = key
    connection._aesgcm = AESGCM(key)
    frames = [
        ({"type": "group.members", "requestId": "members-1", "threadId": "group-1", "members": [{ "id": "u1" }], "pending": [], "extra": {}}, 0),
        ({"type": "command.ok", "requestId": "members-1", "commandType": "group.members"}, 1),
        ({"type": "command.error", "requestId": "members-2", "commandType": "group.members", "code": "group_members_failed", "message": "Lỗi thành viên"}, 2),
    ]
    for message, seq in frames:
        await connection._handle_frame(await _encrypt_frame(key, message, seq))
    assert snapshots == [("members-1", "group-1", [{ "id": "u1" }], [], {})]
    assert results == [("members-1", "ok", "")]
    assert errors == [("members-2", "group_members_failed", "Lỗi thành viên")]
    assert fatals == []


@pytest.mark.asyncio
async def test_sidecar_sticker_discovery_snapshot_and_errors_are_nonfatal():
    key = new_key()
    snapshots = []
    results = []
    errors = []
    fatals = []
    connection = SidecarConnection(
        0,
        "ab" * 32,
        key,
        None,
        None,
        {
            "sticker_discovery": lambda *args: snapshots.append(args),
            "command_result": lambda *args: results.append(args),
            "command_error": lambda *args: errors.append(args),
            "fatal": lambda *args: fatals.append(args),
        },
    )
    connection.key = key
    connection._aesgcm = AESGCM(key)
    frames = [
        ({"type": "sticker.discovery", "requestId": "discover-1", "snapshot": {"keywords": ["mèo"], "items": []}}, 0),
        ({"type": "command.ok", "requestId": "discover-1", "commandType": "sticker.discovery"}, 1),
        ({"type": "command.error", "requestId": "discover-2", "commandType": "sticker.discovery", "code": "sticker_discovery_failed", "message": "Lỗi GIF"}, 2),
    ]
    for message, seq in frames:
        await connection._handle_frame(await _encrypt_frame(key, message, seq))
    assert snapshots == [("discover-1", {"keywords": ["mèo"], "items": []})]
    assert results == [("discover-1", "ok", "")]
    assert errors == [("discover-2", "sticker_discovery_failed", "Lỗi GIF")]
    assert fatals == []


def test_sidecar_supervisor_exposes_command_signal_and_outbound_helpers(tmp_path):
    supervisor = SidecarSupervisor(
        AppPaths(tmp_path),
        "account-1",
        new_key(),
        new_key(),
        lambda: (None, None),
    )
    sent = []
    signal_results = []
    progress_results = []
    board_results = []
    state_results = []
    member_results = []
    discovery_results = []
    supervisor.send_command = lambda command: sent.append(command)
    supervisor.commandResult.connect(lambda *args: signal_results.append(args))
    supervisor.backfillProgress.connect(progress_results.append)
    supervisor.boardSnapshot.connect(lambda *args: board_results.append(args))
    supervisor.conversationState.connect(lambda *args: state_results.append(args))
    supervisor.groupMembers.connect(lambda *args: member_results.append(args))
    supervisor.stickerDiscovery.connect(lambda *args: discovery_results.append(args))

    request_id = supervisor.send_message(
        {"threadId": "user-2", "threadKind": "user", "text": "Xin chào"},
        requestId="send-1",
    )
    assert request_id == "send-1"
    assert sent[-1] == {
        "type": "message.send",
        "requestId": "send-1",
        "accountId": "account-1",
        "threadId": "user-2",
        "threadKind": "user",
        "text": "Xin chào",
    }
    assert supervisor.list_stickers("hello", "catalog-1") == "catalog-1"
    assert sent[-1] == {
        "type": "sticker.list",
        "requestId": "catalog-1",
        "accountId": "account-1",
        "keyword": "hello",
    }
    assert supervisor.list_stickers(request_id="category-1", cate_id=9) == "category-1"
    assert sent[-1] == {
        "type": "sticker.list",
        "requestId": "category-1",
        "accountId": "account-1",
        "cateId": 9,
    }
    assert supervisor.discover_stickers("mèo", offset=10, limit=5, request_id="discover-1") == "discover-1"
    assert sent[-1] == {
        "type": "sticker.discovery",
        "requestId": "discover-1",
        "accountId": "account-1",
        "keyword": "mèo",
        "offset": 10,
        "limit": 5,
    }
    supervisor.stickerDiscovery.emit("discover-1", {"keywords": ["mèo"], "items": []})
    assert discovery_results == [("discover-1", {"keywords": ["mèo"], "items": []})]
    assert supervisor.backfill_messages(
        {
            "threadId": "group-1",
            "threadKind": "group",
            "mode": "cloud",
            "maxMessages": 500,
        },
        requestId="backfill-1",
    ) == "backfill-1"
    assert sent[-1] == {
        "type": "message.backfill",
        "requestId": "backfill-1",
        "accountId": "account-1",
        "threadId": "group-1",
        "threadKind": "group",
        "mode": "cloud",
        "maxMessages": 500,
    }
    progress = {"type": "backfill.progress", "requestId": "backfill-1", "phase": "fetching"}
    supervisor.backfillProgress.emit(progress)
    assert progress_results == [progress]
    assert supervisor.list_board("group-1", "board-1") == "board-1"
    assert sent[-1] == {
        "type": "board.list",
        "requestId": "board-1",
        "accountId": "account-1",
        "threadId": "group-1",
        "threadKind": "group",
        "page": 1,
        "count": 50,
    }
    supervisor.boardSnapshot.emit("board-1", "group-1", [{"id": "poll-1", "kind": "poll", "payload": {}}])
    assert board_results == [("board-1", "group-1", [{"id": "poll-1", "kind": "poll", "payload": {}}])]
    assert supervisor.get_conversation_state("state-1") == "state-1"
    assert sent[-1] == {"type": "conversation.state", "requestId": "state-1", "accountId": "account-1"}
    supervisor.conversationState.emit("state-1", {"pinned": ["group-1"]})
    assert state_results == [("state-1", {"pinned": ["group-1"]})]
    assert supervisor.get_group_members("group-1", "members-1") == "members-1"
    assert sent[-1] == {"type": "group.members", "requestId": "members-1", "accountId": "account-1", "threadId": "group-1", "threadKind": "group"}
    supervisor.groupMembers.emit("members-1", "group-1", [{"id": "u1"}], [], {})
    assert member_results == [("members-1", "group-1", [{"id": "u1"}], [], {})]
    supervisor.commandResult.emit("send-1", False, "send_failed: Không gửi được")
    assert signal_results == [("send-1", False, "send_failed: Không gửi được")]


def test_sidecar_supervisor_stop_drops_queued_stopping_status(qtbot, tmp_path):
    import threading

    supervisor = SidecarSupervisor(
        AppPaths(tmp_path),
        "account-1",
        new_key(),
        new_key(),
        lambda: (None, None),
    )
    statuses: list[tuple[str, str]] = []
    supervisor.status.connect(lambda state, message: statuses.append((state, message)))

    stale_gen = 1
    supervisor._generation = stale_gen
    # Simulate a queued status frame from the IPC worker thread racing with stop()
    worker = threading.Thread(
        target=lambda: supervisor._connectionStatus.emit(stale_gen, "stopping", "Stopping the Zalo listener.")
    )
    worker.start()
    worker.join()
    supervisor.stop()
    qtbot.wait(30)

    assert statuses == [("stopped", "Đã ngắt kết nối.")]

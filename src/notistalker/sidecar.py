from __future__ import annotations

import asyncio
import base64
import json
import secrets
import threading
import time
import uuid
from typing import Any, Callable

import websockets
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from PySide6.QtCore import QObject, QProcess, QTimer, Signal, Slot

from .paths import AppPaths
from .process_adapter import ProcessAdapter


PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 8 * 1024 * 1024
RESULT_COMMANDS = frozenset({
    "message.send",
    "message.react",
    "message.undo",
    "message.delete",
    "message.forward",
    "thread.seen",
    "thread.typing",
    "conversation.pin",
    "conversation.mute",
    "conversation.archive",
    "conversation.unread",
    "conversation.delete",
    "conversation.labels",
    "sticker.list",
    "sticker.discovery",
    "message.backfill",
    "board.list",
    "conversation.state",
    "group.members",
})


def _derive_ipc_key(shared_key: bytes, client_nonce: bytes, server_nonce: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=client_nonce + server_nonce,
        info=b"notistalker-ipc-v1",
    ).derive(shared_key)


class SidecarConnection:
    def __init__(
        self,
        port: int,
        token: str,
        ipc_key: bytes,
        session: Any,
        expected_uid: str | None,
        callbacks: dict[str, Callable[..., Any]],
    ):
        self.port = port
        self.token = token
        self.ipc_key = ipc_key
        self.session = session
        self.expected_uid = expected_uid
        self.callbacks = callbacks
        self.loop: asyncio.AbstractEventLoop | None = None
        self.websocket: websockets.ClientConnection | None = None
        self.key: bytes | None = None
        self._aesgcm: AESGCM | None = None
        self.client_nonce = secrets.token_bytes(32)
        self._send_seq = 0
        self._receive_seq = -1
        self._send_lock = asyncio.Lock()
        self._closed = threading.Event()

    def stop(self) -> None:
        self._closed.set()
        if self.loop and self.websocket and not self.loop.is_closed():
            close_coroutine = self.websocket.close()
            try:
                asyncio.run_coroutine_threadsafe(close_coroutine, self.loop)
            except RuntimeError:
                close_coroutine.close()

    async def send_command(self, command: dict[str, Any]) -> None:
        if not self.websocket or not self.key or not self._aesgcm:
            raise RuntimeError("Sidecar chưa kết nối")
        command.setdefault("requestId", str(uuid.uuid4()))
        plaintext = json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode()
        async with self._send_lock:
            self._send_seq += 1
            seq = self._send_seq
            nonce = secrets.token_bytes(12)
            aad = f"{PROTOCOL_VERSION}|c2s|{seq}".encode()
            ciphertext = self._aesgcm.encrypt(nonce, plaintext, aad)
            frame = {
                "v": PROTOCOL_VERSION,
                "dir": "c2s",
                "seq": seq,
                "nonce": nonce.hex(),
                "ciphertext": base64.b64encode(ciphertext).decode(),
            }
            await self.websocket.send(json.dumps(frame, separators=(",", ":")))

    async def _heartbeat(self) -> None:
        while not self._closed.is_set():
            await asyncio.sleep(15)
            await self.send_command({"type": "heartbeat"})

    async def run(self) -> None:
        try:
            await self._run()
        except websockets.exceptions.ConnectionClosed:
            return

    async def _run(self) -> None:
        self.loop = asyncio.get_running_loop()
        uri = f"ws://127.0.0.1:{self.port}"
        async with websockets.connect(uri, max_size=MAX_FRAME_BYTES, ping_interval=None) as websocket:
            self.websocket = websocket
            hello = {
                "type": "hello",
                "token": self.token,
                "protocolVersion": PROTOCOL_VERSION,
                "clientNonce": self.client_nonce.hex(),
            }
            await websocket.send(json.dumps(hello, separators=(",", ":")))
            response = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
            if response.get("type") != "hello.ok" or response.get("protocolVersion") != PROTOCOL_VERSION:
                raise RuntimeError("Sidecar từ chối kết nối")
            server_nonce = bytes.fromhex(response["serverNonce"])
            if len(server_nonce) != 32:
                raise RuntimeError("Nonce sidecar không hợp lệ")
            self.key = _derive_ipc_key(self.ipc_key, self.client_nonce, server_nonce)
            self._aesgcm = AESGCM(self.key)
            self.callbacks["connected"]()
            heartbeat = asyncio.create_task(self._heartbeat())
            try:
                await self.send_command(
                    {
                        "type": "account.restore",
                        "accountId": self.callbacks["account_id"](),
                        "session": self.session,
                        "zaloUidExpected": self.expected_uid,
                    }
                )
                while not self._closed.is_set():
                    raw_frame = await asyncio.wait_for(websocket.recv(), timeout=45)
                    if not isinstance(raw_frame, str):
                        raise RuntimeError("Frame IPC không hợp lệ")
                    await self._handle_frame(raw_frame)
            finally:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass

    async def _handle_frame(self, raw_frame: str) -> None:
        if len(raw_frame) * 4 > MAX_FRAME_BYTES and len(raw_frame.encode()) > MAX_FRAME_BYTES:
            raise RuntimeError("Frame IPC vượt giới hạn")
        frame = json.loads(raw_frame)
        if frame.get("v") != PROTOCOL_VERSION or frame.get("dir") != "s2c":
            raise RuntimeError("Phiên bản hoặc chiều frame không hợp lệ")
        seq = int(frame["seq"])
        if seq <= self._receive_seq:
            raise RuntimeError("Phát hiện replay frame IPC")
        self._receive_seq = seq
        nonce = bytes.fromhex(frame["nonce"])
        if len(nonce) != 12:
            raise RuntimeError("Nonce frame không hợp lệ")
        aad = f"{PROTOCOL_VERSION}|s2c|{seq}".encode()
        ciphertext = base64.b64decode(frame["ciphertext"], validate=True)
        if not self._aesgcm:
            raise RuntimeError("Sidecar chưa kết nối")
        plaintext = self._aesgcm.decrypt(nonce, ciphertext, aad)
        message = json.loads(plaintext.decode())
        message_type = message.get("type")
        if message_type == "status":
            self.callbacks["status"](str(message.get("state", "")), str(message.get("message", "")))
        elif message_type == "qr.update":
            self.callbacks["qr"](str(message.get("state", "")), message.get("image"))
        elif message_type == "session.save_request":
            self.callbacks["session_requested"](str(message.get("requestId", "")), message.get("session"))
        elif message_type == "account.ready":
            self.callbacks["account_ready"](
                str(message.get("requestId", "")),
                str(message.get("zaloUid", "")),
                str(message.get("displayName", "")),
            )
        elif message_type == "event":
            self.callbacks["event"](message)
        elif message_type == "metadata.update":
            cb = self.callbacks.get("metadata_updated")
            if cb:
                cb(message)
        elif message_type == "sticker.catalog":
            cb = self.callbacks.get("sticker_catalog")
            if cb:
                cb(str(message.get("requestId", "")), message.get("items") or [])
        elif message_type == "sticker.discovery":
            cb = self.callbacks.get("sticker_discovery")
            if cb:
                cb(str(message.get("requestId", "")), message.get("snapshot") or {})
        elif message_type == "backfill.progress":
            cb = self.callbacks.get("backfill_progress")
            if cb:
                cb(message)
        elif message_type == "board.snapshot":
            cb = self.callbacks.get("board_snapshot")
            if cb:
                cb(str(message.get("requestId") or ""), str(message.get("threadId") or ""), message.get("items") or [])
        elif message_type == "board.event":
            cb = self.callbacks.get("board_event")
            if cb:
                cb(message)
        elif message_type == "conversation.state":
            cb = self.callbacks.get("conversation_state")
            if cb:
                cb(str(message.get("requestId") or ""), message.get("snapshot") or {})
        elif message_type == "group.members":
            cb = self.callbacks.get("group_members")
            if cb:
                cb(
                    str(message.get("requestId") or ""),
                    str(message.get("threadId") or ""),
                    message.get("members") or [],
                    message.get("pending") or [],
                    message.get("extra") or {},
                )
        elif message_type == "fatal":
            self.callbacks["fatal"](str(message.get("code", "sidecar_error")), str(message.get("message", "")))
        elif message_type in {"command.ok", "command.error"}:
            command_type = str(message.get("commandType") or "")
            if command_type in RESULT_COMMANDS:
                cb = self.callbacks.get("command_result" if message_type == "command.ok" else "command_error")
                if cb:
                    cb(
                        str(message.get("requestId", "")),
                        str(message.get("code", "ok" if message_type == "command.ok" else "command_error")),
                        str(message.get("message", "")),
                    )
            elif message_type == "command.error":
                self.callbacks["fatal"](str(message.get("code", "command_error")), str(message.get("message", "")))
        elif message_type == "heartbeat.ok":
            pass


class SidecarSupervisor(QObject):
    status = Signal(str, str)
    qr = Signal(str, object)
    sessionRequested = Signal(str, object)
    accountReady = Signal(str, str, str)
    eventReceived = Signal(object)
    metadataUpdated = Signal(object)
    commandResult = Signal(str, bool, str)
    backfillProgress = Signal(object)
    boardSnapshot = Signal(str, str, object)
    boardEvent = Signal(object)
    conversationState = Signal(str, object)
    groupMembers = Signal(str, str, object, object, object)
    stickerCatalog = Signal(str, object)
    stickerDiscovery = Signal(str, object)
    fatal = Signal(str, str)
    connected = Signal()
    connectionClosed = Signal(int)
    _connectionStatus = Signal(int, str, str)

    def __init__(
        self,
        paths: AppPaths,
        account_id: str,
        ipc_key: bytes,
        spool_key: bytes,
        capture_provider: Callable[[], tuple[int | None, int | None]],
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.paths = paths
        self.account_id = account_id
        self.ipc_key = ipc_key
        self.spool_key = spool_key
        self.capture_provider = capture_provider
        self.session: Any = None
        self.expected_uid: str | None = None
        self.process: ProcessAdapter | None = None
        self.thread: threading.Thread | None = None
        self.connection: SidecarConnection | None = None
        self._stdout_buffer = bytearray()
        self._token_value = ""
        self._restart_scheduled = False
        self._intentional_stop = False
        self._restart_count = 0
        self._generation = 0
        self.connectionClosed.connect(self._on_connection_finished)
        self._connectionStatus.connect(self._on_connection_status)

    def start(self, session: Any, expected_uid: str | None) -> None:
        self.session = session
        self.expected_uid = expected_uid
        self._intentional_stop = False
        self._restart_scheduled = False
        self._restart_count = 0
        self._launch()

    def _launch(self) -> None:
        self._cleanup_connection()
        if self.process:
            self.process.blockSignals(True)
            if self.process.state() != QProcess.NotRunning:
                self.process.kill()
                self.process.waitForFinished(3000)
            self.process.deleteLater()
        self._generation += 1
        generation = self._generation
        token = secrets.token_hex(32)
        self._token_value = token
        process = ProcessAdapter(self)
        process.setProcessChannelMode(QProcess.SeparateChannels)
        process.readyReadStandardOutput.connect(self._on_stdout)
        process.readyReadStandardError.connect(self._discard_stderr)
        process.errorOccurred.connect(self._on_process_error)
        process.finished.connect(lambda code, status, g=generation: self._on_process_finished(g, code, status))
        self.process = process
        bootstrap = {
            "token": token,
            "ipcKey": self.ipc_key.hex(),
            "spoolKey": self.spool_key.hex(),
            "accountId": self.account_id,
            "protocolVersion": PROTOCOL_VERSION,
        }
        process.setWorkingDirectory(str(self.paths.sidecar_dir))
        process.start(str(self.paths.bundled_node), [str(self.paths.sidecar_dir / "src" / "index.js")])
        if not process.waitForStarted(10_000):
            self.fatal.emit("node_start_failed", "Không thể khởi động sidecar Node.")
            return
        process.write(json.dumps(bootstrap, separators=(",", ":")).encode() + b"\n")
        process.closeWriteChannel()
        self.status.emit("starting", "Đang khởi động bộ thu Zalo...")

    def _on_stdout(self) -> None:
        if not self.process:
            return
        self._stdout_buffer.extend(bytes(self.process.readAllStandardOutput()))
        while b"\n" in self._stdout_buffer:
            line, _, remainder = self._stdout_buffer.partition(b"\n")
            self._stdout_buffer = bytearray(remainder)
            try:
                message = json.loads(line.decode())
            except Exception:
                self.fatal.emit("sidecar_output_invalid", "Sidecar trả về dữ liệu khởi động không hợp lệ.")
                continue
            if message.get("type") == "ready" and message.get("protocolVersion") == PROTOCOL_VERSION:
                self._start_connection(int(message["port"]), self._token_value, self._generation)
            elif message.get("type") != "ready":
                self.fatal.emit("sidecar_output_invalid", "Sidecar trả về thông điệp không hợp lệ.")

    def _start_connection(self, port: int, token: str, generation: int) -> None:
        if generation != self._generation or self.connection or self._intentional_stop:
            return
        connection = SidecarConnection(
            port,
            token,
            self.ipc_key,
            self.session,
            self.expected_uid,
            {
                "connected": self.connected.emit,
                "status": lambda state, message, gen=generation: self._connectionStatus.emit(gen, state, message),
                "qr": self.qr.emit,
                "session_requested": self.sessionRequested.emit,
                "account_ready": self.accountReady.emit,
                "event": self.eventReceived.emit,
                "metadata_updated": self.metadataUpdated.emit,
                "command_result": lambda request_id, code, message: self.commandResult.emit(request_id, True, message),
                "command_error": lambda request_id, code, message: self.commandResult.emit(
                    request_id,
                    False,
                    f"{code}: {message}" if message else code,
                ),
                "backfill_progress": self.backfillProgress.emit,
                "board_snapshot": self.boardSnapshot.emit,
                "board_event": self.boardEvent.emit,
                "conversation_state": self.conversationState.emit,
                "group_members": self.groupMembers.emit,
                "sticker_catalog": self.stickerCatalog.emit,
                "sticker_discovery": self.stickerDiscovery.emit,
                "fatal": self.fatal.emit,
                "account_id": lambda: self.account_id,
            },
        )
        thread = threading.Thread(
            target=self._run_connection,
            args=(connection, generation),
            name="notistalker-ipc",
            daemon=True,
        )
        self.thread = thread
        self.connection = connection
        thread.start()

    def _run_connection(self, connection: SidecarConnection, generation: int) -> None:
        try:
            asyncio.run(connection.run())
        except Exception as error:
            self.fatal.emit("ipc_closed", type(error).__name__)
        finally:
            self.connectionClosed.emit(generation)

    def _discard_stderr(self) -> None:
        if self.process:
            self.process.readAllStandardError()

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        self.fatal.emit("sidecar_process_error", f"Lỗi tiến trình sidecar: {error.name}")

    def _on_process_finished(self, generation: int, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        if generation != self._generation or self._intentional_stop:
            return
        if not self._restart_scheduled:
            self._schedule_restart()

    @Slot(int, str, str)
    def _on_connection_status(self, generation: int, state: str, message: str) -> None:
        if generation != self._generation or self._intentional_stop:
            return
        self.status.emit(state, message)

    def _on_connection_finished(self, generation: int) -> None:
        if generation != self._generation:
            return
        self._cleanup_connection()
        if not self._intentional_stop and not self._restart_scheduled:
            self._schedule_restart()

    def _schedule_restart(self) -> None:
        if self._restart_scheduled or self._intentional_stop:
            return
        self._restart_scheduled = True
        self._restart_count += 1
        delay = min(60, 2 ** min(self._restart_count - 1, 6))
        self.status.emit("reconnecting", f"Mất kết nối. Thử lại sau {delay} giây...")
        QTimer.singleShot(delay * 1000, self._restart)

    def _restart(self) -> None:
        if not self._intentional_stop:
            self._launch()
        self._restart_scheduled = False

    def _cleanup_connection(self) -> None:
        if self.connection:
            self.connection.stop()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=1)
        self.connection = None
        self.thread = None

    def send_command(self, command: dict[str, Any]) -> None:
        if not self.connection or not self.connection.loop or not self.connection.key or self.connection.loop.is_closed():
            return
        send_coroutine = self.connection.send_command(command)
        try:
            future = asyncio.run_coroutine_threadsafe(send_coroutine, self.connection.loop)
        except RuntimeError:
            send_coroutine.close()
            return

        def consume_result(result: asyncio.Future) -> None:
            if not result.cancelled():
                result.exception()

        future.add_done_callback(consume_result)

    def send_message(self, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        command = dict(payload or {})
        command.update(fields)
        command["type"] = "message.send"
        command["accountId"] = self.account_id
        request_id = str(command.get("requestId") or uuid.uuid4())
        command["requestId"] = request_id
        self.send_command(command)
        return request_id

    def backfill_messages(self, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        command = dict(payload or {})
        command.update(fields)
        command["type"] = "message.backfill"
        command["accountId"] = self.account_id
        request_id = str(command.get("requestId") or uuid.uuid4())
        command["requestId"] = request_id
        self.send_command(command)
        return request_id

    def get_conversation_state(self, request_id: str | None = None) -> str:
        request_id = request_id or str(uuid.uuid4())
        self.send_command({
            "type": "conversation.state",
            "requestId": request_id,
            "accountId": self.account_id,
        })
        return request_id

    def _command(self, command_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        command = dict(payload or {})
        command.update(fields)
        command["type"] = command_type
        command["accountId"] = self.account_id
        request_id = str(command.get("requestId") or uuid.uuid4())
        command["requestId"] = request_id
        self.send_command(command)
        return request_id

    def react_message(
        self,
        thread_id: str,
        thread_kind: str,
        message_id: str,
        cli_msg_id: str | None = None,
        *,
        icon: str | None = None,
        remove: bool = False,
    ) -> str:
        fields: dict[str, Any] = {
            "threadId": thread_id,
            "threadKind": thread_kind,
            "messageId": message_id,
        }
        if cli_msg_id:
            fields["cliMsgId"] = cli_msg_id
        if remove:
            fields["remove"] = True
        else:
            fields["icon"] = icon or ""
        return self._command("message.react", **fields)

    def undo_message(self, thread_id: str, thread_kind: str, message_id: str, cli_msg_id: str | None = None) -> str:
        fields: dict[str, Any] = {"threadId": thread_id, "threadKind": thread_kind, "messageId": message_id}
        if cli_msg_id:
            fields["cliMsgId"] = cli_msg_id
        return self._command("message.undo", **fields)

    def delete_message(
        self,
        thread_id: str,
        thread_kind: str,
        message_id: str,
        cli_msg_id: str | None = None,
        sender_id: str | None = None,
    ) -> str:
        fields: dict[str, Any] = {"threadId": thread_id, "threadKind": thread_kind, "messageId": message_id}
        if cli_msg_id:
            fields["cliMsgId"] = cli_msg_id
        if sender_id:
            fields["senderId"] = sender_id
        return self._command("message.delete", **fields)

    def forward_message(
        self,
        targets: list[dict[str, str]],
        message_id: str | None = None,
        cli_msg_id: str | None = None,
        text: str = "",
        ts: int | None = None,
    ) -> str:
        payload: dict[str, Any] = {"targets": [dict(item) for item in targets], "text": text}
        if message_id:
            payload["messageId"] = message_id
        if cli_msg_id:
            payload["cliMsgId"] = cli_msg_id
        if ts:
            payload["ts"] = int(ts)
        return self._command("message.forward", **payload)

    def seen_thread(self, thread_id: str, thread_kind: str, messages: list[dict[str, Any]]) -> str:
        return self._command(
            "thread.seen",
            threadId=thread_id,
            threadKind=thread_kind,
            messages=[dict(item) for item in messages],
        )

    def typing_thread(self, thread_id: str, thread_kind: str) -> str:
        return self._command("thread.typing", threadId=thread_id, threadKind=thread_kind)

    def pin_conversation(self, thread_id: str, thread_kind: str, pinned: bool) -> str:
        return self._command(
            "conversation.pin",
            threadId=thread_id,
            threadKind=thread_kind,
            pinned=bool(pinned),
        )

    def mute_conversation(
        self,
        thread_id: str,
        thread_kind: str,
        muted: bool,
        duration: int | None = None,
    ) -> str:
        fields: dict[str, Any] = {"threadId": thread_id, "threadKind": thread_kind, "muted": bool(muted)}
        if muted and duration is not None:
            fields["duration"] = int(duration)
        return self._command("conversation.mute", **fields)

    def archive_conversation(self, thread_id: str, thread_kind: str, archived: bool) -> str:
        return self._command(
            "conversation.archive",
            threadId=thread_id,
            threadKind=thread_kind,
            archived=bool(archived),
        )

    def mark_unread(self, thread_id: str, thread_kind: str, marked: bool) -> str:
        return self._command(
            "conversation.unread",
            threadId=thread_id,
            threadKind=thread_kind,
            marked=bool(marked),
        )

    def delete_conversation(self, thread_id: str, thread_kind: str, last_message: dict[str, Any]) -> str:
        return self._command(
            "conversation.delete",
            threadId=thread_id,
            threadKind=thread_kind,
            lastMessage=dict(last_message),
        )

    def update_conversation_labels(self, thread_id: str, thread_kind: str, label_ids: list[str]) -> str:
        return self._command(
            "conversation.labels",
            threadId=thread_id,
            threadKind=thread_kind,
            labelIds=[str(value) for value in label_ids],
        )

    def get_group_members(self, thread_id: str, request_id: str | None = None) -> str:
        request_id = request_id or str(uuid.uuid4())
        self.send_command({
            "type": "group.members",
            "requestId": request_id,
            "accountId": self.account_id,
            "threadId": thread_id,
            "threadKind": "group",
        })
        return request_id

    def list_board(self, thread_id: str, request_id: str | None = None) -> str:
        request_id = request_id or str(uuid.uuid4())
        self.send_command({
            "type": "board.list",
            "requestId": request_id,
            "accountId": self.account_id,
            "threadId": thread_id,
            "threadKind": "group",
            "page": 1,
            "count": 50,
        })
        return request_id

    def list_stickers(
        self,
        keyword: str = "",
        request_id: str | None = None,
        cate_id: int | str | None = None,
    ) -> str:
        request_id = request_id or str(uuid.uuid4())
        command = {
            "type": "sticker.list",
            "requestId": request_id,
            "accountId": self.account_id,
        }
        if cate_id is not None:
            command["cateId"] = cate_id
        else:
            command["keyword"] = keyword
        self.send_command(command)
        return request_id

    def discover_stickers(
        self,
        keyword: str = "",
        offset: int = 0,
        limit: int = 20,
        request_id: str | None = None,
    ) -> str:
        request_id = request_id or str(uuid.uuid4())
        self.send_command(
            {
                "type": "sticker.discovery",
                "requestId": request_id,
                "accountId": self.account_id,
                "keyword": keyword,
                "offset": offset,
                "limit": limit,
            }
        )
        return request_id

    @Slot(str, str, str)
    def on_account_ready(self, request_id: str, zalo_uid: str, display_name: str) -> None:
        if self.expected_uid and zalo_uid != self.expected_uid:
            self.fatal.emit("account_mismatch", "Tài khoản Zalo không khớp với phiên đã lưu.")
            self.stop()
            return
        started_at, disconnected_at = self.capture_provider()
        first = started_at is None
        now = time.time_ns() // 1_000_000
        self.send_command(
            {
                "type": "capture.begin",
                "captureStartedAtMs": started_at or now,
                "lastDisconnectedAtMs": disconnected_at,
                "isFirstCapture": first,
            }
        )

    def update_session(self, session: Any) -> None:
        self.session = session

    def session_saved(self, request_id: str) -> None:
        self.send_command({"type": "session.saved", "requestId": request_id})

    def ack_event(self, event_id: str) -> None:
        self.send_command({"type": "event.ack", "eventId": event_id})

    def is_connected(self) -> bool:
        return bool(
            self.connection
            and self.connection.key
            and not self._intentional_stop
            and self.process
            and self.process.state() != QProcess.NotRunning
        )

    def start_qr(self) -> None:
        self.send_command({"type": "qr.start"})

    def cancel_qr(self) -> None:
        self.send_command({"type": "qr.cancel"})

    def stop(self) -> None:
        self._intentional_stop = True
        self._generation += 1
        self._restart_scheduled = False
        if self.connection:
            self.send_command({"type": "shutdown"})
        if self.process and self.process.state() != QProcess.NotRunning:
            self.process.waitForFinished(3000)
            if self.process.state() != QProcess.NotRunning:
                self.process.kill()
                self.process.waitForFinished(3000)
        self._cleanup_connection()
        self.status.emit("stopped", "Đã ngắt kết nối.")

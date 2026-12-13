import { hkdfSync, randomBytes, timingSafeEqual } from "node:crypto";
import { WebSocketServer } from "ws";
import { decryptGcm, encryptGcm } from "./crypto.js";

export const MAX_PAYLOAD = 8 * 1024 * 1024;
export const HEARTBEAT_TIMEOUT_MS = 45_000;
export const IPC_INFO = "notistalker-ipc-v1";
const UTF8_DECODER = new TextDecoder("utf-8", { fatal: true });

const ERROR_MESSAGES = {
  invalid_request: "The command is invalid.",
  unknown_command: "The command is not supported.",
  session_required: "An active Zalo session is required.",
  unknown_thread: "The destination is not a known Zalo conversation.",
  invalid_attachment: "The attachment path or declaration is invalid.",
  attachment_too_large: "The attachment exceeds the allowed size or count.",
  invalid_sticker: "The sticker payload is invalid.",
  sticker_unavailable: "The Zalo sticker catalog is unavailable.",
  sticker_discovery_unavailable: "Zalo sticker and GIF discovery is unavailable.",
  sticker_discovery_failed: "Zalo sticker and GIF discovery could not be loaded.",
  send_failed: "Zalo could not send the message.",
  send_timeout: "The Zalo send operation timed out.",
  interaction_unavailable: "This Zalo interaction is unavailable for the current session.",
  interaction_failed: "Zalo could not complete the interaction.",
  backfill_in_progress: "A message history backfill is already in progress.",
  history_unavailable: "Zalo message history is unavailable for this conversation.",
  history_timeout: "The Zalo message history request timed out.",
  history_failed: "The message history backfill could not be completed.",
  board_unavailable: "The Zalo group board is unavailable.",
  board_failed: "The Zalo group board could not be loaded.",
  conversation_state_unavailable: "Zalo conversation state is unavailable.",
  conversation_state_failed: "Zalo conversation state could not be loaded.",
  group_members_unavailable: "Zalo group members are unavailable.",
  group_members_failed: "Zalo group members could not be loaded.",
  operation_cancelled: "The operation was cancelled or superseded.",
  session_required: "A saved Zalo session is required.",
  invalid_session: "The saved Zalo session is invalid.",
  session_invalid: "The saved Zalo session is no longer valid.",
  uid_mismatch: "The logged-in Zalo account does not match the expected account.",
  login_unavailable: "Zalo login is temporarily unavailable.",
  already_logged_in: "A Zalo listener is already active.",
  qr_in_progress: "A QR login is already in progress.",
  qr_unavailable: "QR login is temporarily unavailable.",
  qr_cancelled: "QR login was cancelled.",
  qr_declined: "QR login was declined.",
  save_not_pending: "No session save is pending.",
  spool_unavailable: "The local event spool is unavailable.",
  internal_error: "The command could not be completed.",
  shutdown: "The sidecar is shutting down.",
};

const FATAL_MESSAGES = {
  heartbeat_timeout: "The client heartbeat timed out.",
  spool_write_failed: "The local event spool could not be written.",
  spool_corrupt: "The local event spool failed authentication.",
  event_too_large: "An event exceeds the IPC payload limit.",
  internal_error: "The sidecar encountered an internal error.",
};

export class CommandError extends Error {
  constructor(code, message) {
    super(message || (ERROR_MESSAGES[code] ?? ERROR_MESSAGES.internal_error));
    this.name = "CommandError";
    this.code = Object.prototype.hasOwnProperty.call(ERROR_MESSAGES, code) ? code : "internal_error";
  }
}

export function fatalEvent(code) {
  return {
    type: "fatal",
    code: Object.prototype.hasOwnProperty.call(FATAL_MESSAGES, code) ? code : "internal_error",
    message: FATAL_MESSAGES[code] ?? FATAL_MESSAGES.internal_error,
  };
}

export function diagnostic(code) {
  const safe = typeof code === "string" ? code.replace(/[^a-z0-9_]/g, "_").slice(0, 64) : "internal_error";
  return `notistalker-sidecar: ${safe || "internal_error"}\n`;
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isHex(value, length) {
  return typeof value === "string" && value.length === length && /^[0-9a-f]+$/i.test(value);
}

function isRequestId(value) {
  return typeof value === "string" && value.length > 0 && value.length <= 128;
}

function decodeBase64(value) {
  if (typeof value !== "string" || value.length === 0 || value.length % 4 !== 0) return null;
  if (!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value)) return null;
  const decoded = Buffer.from(value, "base64");
  return decoded.toString("base64") === value ? decoded : null;
}

function tokenMatches(provided, expected) {
  const wellFormed = isHex(provided, 64);
  const candidate = wellFormed ? Buffer.from(provided, "hex") : Buffer.alloc(32);
  const matches = timingSafeEqual(candidate, expected);
  return wellFormed && matches;
}

export function deriveIpcKey(ipcKey, clientNonce, serverNonce) {
  return Buffer.from(hkdfSync(
    "sha256",
    Buffer.from(ipcKey, "hex"),
    Buffer.concat([Buffer.from(clientNonce, "hex"), Buffer.from(serverNonce, "hex")]),
    Buffer.from(IPC_INFO, "ascii"),
    32,
  ));
}

function closeCode(reason) {
  return reason === "payload" ? 1009 : 1008;
}

export class IpcServer {
  constructor({
    token,
    ipcKey,
    onCommand = async () => {},
    onAuthenticated = async () => {},
    onDisconnect = () => {},
    onDiagnostic = () => {},
    heartbeatTimeoutMs = HEARTBEAT_TIMEOUT_MS,
    helloTimeoutMs = 10_000,
    serverFactory = (options) => new WebSocketServer(options),
  } = {}) {
    if (!isHex(token, 64) || !isHex(ipcKey, 64)) throw new CommandError("invalid_request");
    this.expectedToken = Buffer.from(token, "hex");
    this.ipcKey = Buffer.from(ipcKey, "hex");
    this.onCommand = onCommand;
    this.onAuthenticated = onAuthenticated;
    this.onDisconnect = onDisconnect;
    this.onDiagnostic = onDiagnostic;
    this.heartbeatTimeoutMs = heartbeatTimeoutMs;
    this.helloTimeoutMs = helloTimeoutMs;
    this.serverFactory = serverFactory;
    this.server = null;
    this.socket = null;
    this.tokenUsed = false;
    this.state = "new";
    this.key = null;
    this.lastC2sSeq = null;
    this.nextS2cSeq = 0;
    this.pendingSends = new Set();
    this.heartbeatTimer = null;
    this.helloTimer = null;
    this.closed = false;
  }

  async start() {
    if (this.server) throw new CommandError("invalid_request");
    this.server = this.serverFactory({
      host: "127.0.0.1",
      port: 0,
      maxPayload: MAX_PAYLOAD,
      perMessageDeflate: false,
    });
    await new Promise((resolve, reject) => {
      const onError = (error) => {
        this.onDiagnostic("ipc_server_error");
        reject(error);
      };
      this.server.once("error", onError);
      this.server.once("listening", () => {
        this.server.off("error", onError);
        this.server.on("error", () => this.onDiagnostic("ipc_server_error"));
        resolve();
      });
    });
    this.server.on("connection", (socket) => this.accept(socket));
    const address = this.server.address();
    if (!address || typeof address === "string") throw new Error("IPC server did not bind a TCP port");
    this.port = address.port;
    return this.port;
  }

  accept(socket) {
    if (this.closed || this.socket) {
      socket.close(1013, "busy");
      return;
    }
    this.socket = socket;
    this.state = "hello";
    this.key = null;
    this.lastC2sSeq = null;
    this.nextS2cSeq = 0;
    socket.on("message", (data, isBinary) => {
      void this.receive(socket, data, isBinary);
    });
    socket.on("close", () => {
      this.clearTimers();
      if (this.socket === socket) {
        const wasAuthenticated = this.state === "encrypted";
        this.socket = null;
        this.state = "closed";
        if (wasAuthenticated && !this.closed) this.onDisconnect();
      }
    });
    socket.on("error", () => {
      this.onDiagnostic("ipc_socket_error");
      if (socket.readyState === socket.OPEN) socket.close(1011, "socket_error");
    });
    this.helloTimer = setTimeout(() => {
      if (this.socket === socket && this.state === "hello") this.fail(socket, "hello_timeout");
    }, this.helloTimeoutMs);
    this.helloTimer.unref?.();
  }

  async receive(socket, data, isBinary) {
    if (socket !== this.socket) return;
    if (isBinary) {
      this.fail(socket, "invalid_frame");
      return;
    }
    let frame;
    try {
      frame = typeof data === "string" ? data : UTF8_DECODER.decode(data);
    } catch {
      this.fail(socket, "invalid_frame");
      return;
    }
    if (Buffer.byteLength(frame, "utf8") > MAX_PAYLOAD) {
      this.fail(socket, "payload");
      return;
    }

    if (this.state === "hello") {
      await this.receiveHello(socket, frame);
      return;
    }
    if (this.state !== "encrypted") {
      this.fail(socket, "invalid_state");
      return;
    }

    let envelope;
    try {
      envelope = JSON.parse(frame);
    } catch {
      this.fail(socket, "invalid_frame");
      return;
    }
    if (!isObject(envelope)
      || envelope.v !== 1
      || envelope.dir !== "c2s"
      || !Number.isSafeInteger(envelope.seq)
      || envelope.seq < 0
      || !isHex(envelope.nonce, 24)
      || (this.lastC2sSeq !== null && envelope.seq <= this.lastC2sSeq)) {
      this.fail(socket, "invalid_frame");
      return;
    }
    const nonce = Buffer.from(envelope.nonce, "hex");
    const ciphertext = decodeBase64(envelope.ciphertext);
    if (!ciphertext || ciphertext.length > MAX_PAYLOAD || ciphertext.length < 16) {
      this.fail(socket, "invalid_frame");
      return;
    }

    let plaintext;
    try {
      plaintext = decryptGcm(
        this.key,
        nonce,
        ciphertext,
        Buffer.from(`${envelope.v}|${envelope.dir}|${envelope.seq}`, "ascii"),
      );
      if (plaintext.length > MAX_PAYLOAD) throw new Error("plaintext_too_large");
    } catch {
      this.fail(socket, "authentication_failed");
      return;
    }

    let command;
    try {
      command = JSON.parse(UTF8_DECODER.decode(plaintext));
    } catch {
      this.fail(socket, "invalid_frame");
      return;
    }
    if (!isObject(command) || typeof command.type !== "string" || !isRequestId(command.requestId)) {
      this.fail(socket, "invalid_command");
      return;
    }

    this.lastC2sSeq = envelope.seq;
    this.resetHeartbeat(socket);
    await this.dispatch(command);
  }

  async receiveHello(socket, data) {
    if (this.tokenUsed) {
      this.fail(socket, "token_reused");
      return;
    }
    let hello;
    try {
      hello = JSON.parse(data);
    } catch {
      this.fail(socket, "invalid_hello");
      return;
    }
    if (!isObject(hello)
      || hello.type !== "hello"
      || hello.protocolVersion !== 1
      || !isHex(hello.clientNonce, 64)
      || typeof hello.token !== "string"
      || !tokenMatches(hello.token, this.expectedToken)) {
      this.fail(socket, "authentication_failed");
      return;
    }

    this.tokenUsed = true;
    const serverNonce = randomBytes(32).toString("hex");
    this.key = deriveIpcKey(this.ipcKey.toString("hex"), hello.clientNonce, serverNonce);
    this.state = "encrypted";
    this.clearTimers();
    this.resetHeartbeat(socket);
    try {
      await new Promise((resolve, reject) => {
        socket.send(JSON.stringify({ type: "hello.ok", serverNonce, protocolVersion: 1 }), (error) => error ? reject(error) : resolve());
      });
    } catch {
      this.fail(socket, "hello_send_failed");
      return;
    }
    try {
      await this.onAuthenticated();
    } catch {
      this.onDiagnostic("ipc_replay_failed");
    }
  }

  async dispatch(command) {
    try {
      await this.onCommand(command);
      await this.sendEvent({ type: "command.ok", requestId: command.requestId, commandType: command.type });
    } catch (error) {
      const failure = error instanceof CommandError ? error : new CommandError("internal_error");
      if (!(error instanceof CommandError)) this.onDiagnostic("command_failed");
      try {
        await this.sendEvent({
          type: "command.error",
          requestId: command.requestId,
          commandType: command.type,
          code: failure.code,
          message: failure.message,
        });
      } catch {
        this.onDiagnostic("command_response_failed");
      }
    }
  }

  sendEvent(event) {
    if (this.state !== "encrypted" || !this.socket || this.socket.readyState !== this.socket.OPEN || this.closed) {
      return Promise.reject(new Error("ipc_unavailable"));
    }
    if (!Number.isSafeInteger(this.nextS2cSeq)) return Promise.reject(new Error("sequence_exhausted"));
    const seq = this.nextS2cSeq;
    const nonceBuf = randomBytes(12);
    const nonce = nonceBuf.toString("hex");
    let payload;
    try {
      const plaintext = Buffer.from(JSON.stringify(event), "utf8");
      if (plaintext.length > MAX_PAYLOAD) throw new Error("payload_too_large");
      const ciphertext = encryptGcm(
        this.key,
        nonceBuf,
        plaintext,
        Buffer.from(`1|s2c|${seq}`, "ascii"),
      );
      payload = JSON.stringify({
        v: 1,
        dir: "s2c",
        seq,
        nonce,
        ciphertext: ciphertext.toString("base64"),
      });
      if (payload.length > MAX_PAYLOAD) throw new Error("payload_too_large");
    } catch {
      return Promise.reject(new Error("payload_too_large"));
    }

    this.nextS2cSeq += 1;
    const promise = new Promise((resolve, reject) => {
      try {
        this.socket.send(payload, (error) => error ? reject(error) : resolve());
      } catch {
        reject(new Error("send_failed"));
      }
    });
    this.pendingSends.add(promise);
    promise.then(() => this.pendingSends.delete(promise), () => this.pendingSends.delete(promise));
    return promise;
  }

  resetHeartbeat(socket) {
    if (this.heartbeatTimer) clearTimeout(this.heartbeatTimer);
    this.heartbeatTimer = setTimeout(() => {
      if (this.socket !== socket || this.state !== "encrypted" || this.closed) return;
      this.onDiagnostic("heartbeat_timeout");
      this.sendEvent(fatalEvent("heartbeat_timeout"))
        .catch(() => {})
        .finally(() => {
          if (this.socket === socket) socket.close(1001, "heartbeat_timeout");
        });
    }, this.heartbeatTimeoutMs);
    this.heartbeatTimer.unref?.();
  }

  fail(socket, reason) {
    const safeReason = /^[a-z0-9_]+$/i.test(reason) ? reason : "invalid_frame";
    this.onDiagnostic(safeReason);
    if (socket.readyState === socket.OPEN || socket.readyState === socket.CONNECTING) {
      socket.close(closeCode(safeReason === "payload" ? "payload" : "protocol"), safeReason);
    }
  }

  clearTimers() {
    if (this.heartbeatTimer) clearTimeout(this.heartbeatTimer);
    if (this.helloTimer) clearTimeout(this.helloTimer);
    this.heartbeatTimer = null;
    this.helloTimer = null;
  }

  async drain(timeoutMs = 2_000) {
    const sends = [...this.pendingSends];
    if (sends.length === 0) return;
    let timer;
    try {
      await Promise.race([
        Promise.allSettled(sends),
        new Promise((resolve) => {
          timer = setTimeout(resolve, timeoutMs);
        }),
      ]);
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async close() {
    if (this.closed) return;
    this.closed = true;
    this.clearTimers();
    const socket = this.socket;
    this.socket = null;
    this.state = "closed";
    if (socket && socket.readyState !== socket.CLOSED) socket.close(1001, "shutdown");
    if (!this.server) return;
    await new Promise((resolve) => {
      this.server.close(() => resolve());
      for (const client of this.server.clients) {
        if (client.readyState !== client.CLOSED) client.terminate();
      }
    });
    this.key = null;
    this.expectedToken.fill(0);
    this.ipcKey.fill(0);
  }
}

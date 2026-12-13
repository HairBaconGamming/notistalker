import assert from "node:assert/strict";
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import test from "node:test";
import { once } from "node:events";
import WebSocket from "ws";
import { deriveIpcKey, IpcServer, MAX_PAYLOAD } from "../src/protocol.js";

function credentials() {
  return {
    token: randomBytes(32).toString("hex"),
    ipcKey: randomBytes(32).toString("hex"),
  };
}

function helloFor(token, clientNonce = randomBytes(32).toString("hex")) {
  return { type: "hello", token, protocolVersion: 1, clientNonce };
}

async function connect(port) {
  const socket = new WebSocket(`ws://127.0.0.1:${port}`, { maxPayload: MAX_PAYLOAD * 2 });
  await once(socket, "open");
  return socket;
}

function closeResult(socket) {
  return new Promise((resolve) => socket.once("close", (code, reason) => resolve({ code, reason: reason.toString() })));
}

function nextMessage(socket) {
  return new Promise((resolve, reject) => {
    const cleanup = () => {
      socket.off("message", onMessage);
      socket.off("error", onError);
      socket.off("close", onClose);
    };
    const onMessage = (data) => {
      cleanup();
      resolve(data.toString());
    };
    const onError = (error) => {
      cleanup();
      reject(error);
    };
    const onClose = () => {
      cleanup();
      reject(new Error("socket_closed"));
    };
    socket.on("message", onMessage);
    socket.on("error", onError);
    socket.on("close", onClose);
  });
}

function encryptCommand(command, key, seq) {
  const nonce = randomBytes(12).toString("hex");
  const plaintext = Buffer.from(JSON.stringify(command));
  const cipher = createCipheriv("aes-256-gcm", key, Buffer.from(nonce, "hex"));
  cipher.setAAD(Buffer.from(`1|c2s|${seq}`, "ascii"));
  const output = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  const tag = cipher.getAuthTag();
  const body = output.length === plaintext.length ? output : output.subarray(0, output.length - tag.length);
  const ciphertext = Buffer.concat([body, tag]);
  return JSON.stringify({ v: 1, dir: "c2s", seq, nonce, ciphertext: ciphertext.toString("base64") });
}

function decryptEnvelope(payload, key, direction) {
  const envelope = JSON.parse(payload);
  assert.equal(envelope.v, 1);
  assert.equal(envelope.dir, direction);
  const ciphertext = Buffer.from(envelope.ciphertext, "base64");
  const decipher = createDecipheriv("aes-256-gcm", key, Buffer.from(envelope.nonce, "hex"));
  decipher.setAAD(Buffer.from(`1|${direction}|${envelope.seq}`, "ascii"));
  decipher.setAuthTag(ciphertext.subarray(ciphertext.length - 16));
  const plaintext = Buffer.concat([decipher.update(ciphertext.subarray(0, ciphertext.length - 16)), decipher.final()]);
  return JSON.parse(plaintext.toString("utf8"));
}

async function authenticate(socket, port, secrets) {
  const clientNonce = randomBytes(32).toString("hex");
  const response = nextMessage(socket);
  socket.send(JSON.stringify(helloFor(secrets.token, clientNonce)));
  const hello = JSON.parse(await response);
  assert.equal(hello.type, "hello.ok");
  assert.match(hello.serverNonce, /^[0-9a-f]{64}$/);
  return deriveIpcKey(secrets.ipcKey, clientNonce, hello.serverNonce);
}

test("protocol rejects a wrong token without consuming the valid token", async (t) => {
  const secrets = credentials();
  const diagnostics = [];
  const ipc = new IpcServer({ ...secrets, onDiagnostic: (code) => diagnostics.push(code) });
  t.after(() => ipc.close());
  const port = await ipc.start();
  const socket = await connect(port);
  const closed = closeResult(socket);
  socket.send(JSON.stringify(helloFor(randomBytes(32).toString("hex"))));
  assert.deepEqual(await closed, { code: 1008, reason: "authentication_failed" });
  assert.equal(ipc.tokenUsed, false);
  assert.equal(diagnostics.includes(secrets.token), false);
  assert.equal(diagnostics.includes(secrets.ipcKey), false);
});

test("protocol authenticates, enforces increasing sequence, and uses a token once", async (t) => {
  const secrets = credentials();
  const commands = [];
  const ipc = new IpcServer({ ...secrets, onCommand: async (command) => commands.push(command) });
  t.after(() => ipc.close());
  const port = await ipc.start();
  const socket = await connect(port);
  const key = await authenticate(socket, port, secrets);
  const serverClosed = closeResult(ipc.socket);

  const response = nextMessage(socket);
  const frame = encryptCommand({ type: "heartbeat", requestId: "request-1" }, key, 0);
  socket.send(frame);
  const envelope = JSON.parse(await response);
  assert.equal(envelope.seq, 0);
  assert.deepEqual(decryptEnvelope(JSON.stringify(envelope), key, "s2c"), {
    type: "command.ok",
    requestId: "request-1",
    commandType: "heartbeat",
  });
  assert.equal(commands.length, 1);

  const clientClosed = closeResult(socket);
  socket.send(frame);
  const replayClose = await clientClosed;
  assert.equal(replayClose.code, 1008);
  assert.equal(replayClose.reason, "invalid_frame");
  await serverClosed;
  assert.equal(commands.length, 1);

  const reused = await connect(port);
  const reusedClosed = closeResult(reused);
  reused.send(JSON.stringify(helloFor(secrets.token)));
  assert.deepEqual(await reusedClosed, { code: 1008, reason: "token_reused" });
});

test("protocol allows only one active client", async (t) => {
  const secrets = credentials();
  const ipc = new IpcServer(secrets);
  t.after(() => ipc.close());
  const port = await ipc.start();
  const first = await connect(port);
  await authenticate(first, port, secrets);
  const second = await connect(port);
  const closed = closeResult(second);
  assert.deepEqual(await closed, { code: 1013, reason: "busy" });
  assert.equal(first.readyState, WebSocket.OPEN);
});

test("protocol closes oversized frames with payload code", async (t) => {
  const secrets = credentials();
  const ipc = new IpcServer(secrets);
  t.after(() => ipc.close());
  const port = await ipc.start();
  const socket = await connect(port);
  const closed = closeResult(socket);
  socket.send("x".repeat(MAX_PAYLOAD + 1));
  const result = await closed;
  assert.equal(result.code, 1009);
});

test("protocol emits a sanitized fatal event on heartbeat timeout", async (t) => {
  const secrets = credentials();
  const ipc = new IpcServer({ ...secrets, heartbeatTimeoutMs: 30 });
  t.after(() => ipc.close());
  const port = await ipc.start();
  const socket = await connect(port);
  const key = await authenticate(socket, port, secrets);
  const response = nextMessage(socket);
  const closed = closeResult(socket);
  const fatal = decryptEnvelope(await response, key, "s2c");
  assert.deepEqual(fatal, {
    type: "fatal",
    code: "heartbeat_timeout",
    message: "The client heartbeat timed out.",
  });
  assert.equal((await closed).code, 1001);
});

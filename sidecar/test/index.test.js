import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createCipheriv, createDecipheriv, randomBytes, randomUUID } from "node:crypto";
import { once } from "node:events";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import WebSocket from "ws";
import { deriveIpcKey } from "../src/protocol.js";

const sidecarEntry = fileURLToPath(new URL("../src/index.js", import.meta.url));
const testDirectory = fileURLToPath(new URL(".", import.meta.url));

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
  const ciphertext = Buffer.concat([cipher.update(plaintext), cipher.final(), cipher.getAuthTag()]);
  return JSON.stringify({
    v: 1,
    dir: "c2s",
    seq,
    nonce,
    ciphertext: ciphertext.toString("base64"),
  });
}

function decryptEnvelope(payload, key) {
  const envelope = JSON.parse(payload);
  assert.equal(envelope.dir, "s2c");
  const ciphertext = Buffer.from(envelope.ciphertext, "base64");
  const decipher = createDecipheriv("aes-256-gcm", key, Buffer.from(envelope.nonce, "hex"));
  decipher.setAAD(Buffer.from(`1|s2c|${envelope.seq}`, "ascii"));
  decipher.setAuthTag(ciphertext.subarray(ciphertext.length - 16));
  return JSON.parse(Buffer.concat([
    decipher.update(ciphertext.subarray(0, ciphertext.length - 16)),
    decipher.final(),
  ]).toString("utf8"));
}

test("sidecar emits one ready line, completes encrypted IPC, and shuts down cleanly", { timeout: 15_000 }, async (t) => {
  const directory = mkdtempSync(join(testDirectory, ".tmp-"));
  const accountId = randomUUID();
  const bootstrap = {
    token: randomBytes(32).toString("hex"),
    ipcKey: randomBytes(32).toString("hex"),
    spoolKey: randomBytes(32).toString("hex"),
    accountId,
    protocolVersion: 1,
  };
  const child = spawn(process.execPath, [sidecarEntry], {
    env: { ...process.env, NOTISTALKER_DATA_DIR: directory },
    stdio: ["pipe", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (chunk) => { stdout += chunk.toString(); });
  child.stderr.on("data", (chunk) => { stderr += chunk.toString(); });
  child.stdin.on("error", () => {});
  child.stdin.write(`${JSON.stringify(bootstrap)}\n`);
  t.after(async () => {
    if (child.exitCode === null && child.signalCode === null) {
      child.kill();
      await once(child, "exit").catch(() => {});
    }
    rmSync(directory, { recursive: true, force: true });
  });

  const ready = await new Promise((resolve, reject) => {
    let buffered = "";
    const onData = (chunk) => {
      buffered += chunk.toString();
      const newline = buffered.indexOf("\n");
      if (newline < 0) return;
      child.stdout.off("data", onData);
      try {
        resolve(JSON.parse(buffered.slice(0, newline)));
      } catch {
        reject(new Error("invalid_ready_line"));
      }
    };
    child.stdout.on("data", onData);
    child.once("error", reject);
    child.once("exit", () => reject(new Error("sidecar_exited_before_ready")));
  });
  t.diagnostic("stage ready");
  assert.equal(ready.type, "ready");
  assert.equal(ready.protocolVersion, 1);
  assert.ok(Number.isInteger(ready.port) && ready.port > 0);

  const socket = new WebSocket(`ws://127.0.0.1:${ready.port}`);
  socket.on("error", () => {});
  await once(socket, "open");
  t.diagnostic("stage open");
  const clientNonce = randomBytes(32).toString("hex");
  const helloResponse = nextMessage(socket);
  socket.send(JSON.stringify({
    type: "hello",
    token: bootstrap.token,
    protocolVersion: 1,
    clientNonce,
  }));
  const hello = JSON.parse(await helloResponse);
  t.diagnostic("stage hello");
  assert.equal(hello.type, "hello.ok");
  const key = deriveIpcKey(bootstrap.ipcKey, clientNonce, hello.serverNonce);

  const heartbeatResponse = nextMessage(socket);
  socket.send(encryptCommand({ type: "heartbeat", requestId: "heartbeat-1" }, key, 0));
  assert.deepEqual(decryptEnvelope(await heartbeatResponse, key), {
    type: "command.ok",
    requestId: "heartbeat-1",
    commandType: "heartbeat",
  });

  t.diagnostic("stage heartbeat");
  const sendErrorResponse = nextMessage(socket);
  socket.send(encryptCommand({
    type: "message.send",
    requestId: "send-invalid",
    accountId: randomUUID(),
    threadId: "thread-1",
    threadKind: "user",
    text: "hello",
  }, key, 1));
  const sendError = decryptEnvelope(await sendErrorResponse, key);
  assert.equal(sendError.type, "command.error");
  assert.equal(sendError.requestId, "send-invalid");
  assert.equal(sendError.code, "invalid_request");
  assert.equal(socket.readyState, WebSocket.OPEN);

  const heartbeatAfterError = nextMessage(socket);
  socket.send(encryptCommand({ type: "heartbeat", requestId: "heartbeat-2" }, key, 2));
  assert.deepEqual(decryptEnvelope(await heartbeatAfterError, key), {
    type: "command.ok",
    requestId: "heartbeat-2",
    commandType: "heartbeat",
  });

  const exited = once(child, "exit");
  const shutdownResponse = nextMessage(socket);
  socket.send(encryptCommand({ type: "shutdown", requestId: "shutdown-1" }, key, 3));
  assert.deepEqual(decryptEnvelope(await shutdownResponse, key), {
    type: "command.ok",
    requestId: "shutdown-1",
    commandType: "shutdown",
  });
  t.diagnostic("stage shutdown reply");
  const [exitCode] = await exited;
  assert.equal(exitCode, 0);
  assert.equal(stdout, `${JSON.stringify(ready)}\n`);
  assert.equal(stderr, "");
  assert.equal(stdout.includes(bootstrap.token), false);
  assert.equal(stderr.includes(bootstrap.ipcKey), false);
  const spoolFile = join(directory, "spool", `${accountId}.jsonl.enc`);
  assert.equal(existsSync(spoolFile), true);
  assert.equal(readFileSync(spoolFile, "utf8"), "");
});

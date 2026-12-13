import { randomBytes, randomUUID } from "node:crypto";
import {
  chmodSync,
  closeSync,
  existsSync,
  fsyncSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { basename, dirname, join } from "node:path";
import { decryptGcm, encryptGcm } from "./crypto.js";

const MAX_PAYLOAD = 8 * 1024 * 1024;
const MAX_LINE_BYTES = MAX_PAYLOAD * 2;
const SPOOL_AAD = "notistalker-spool-v1";
const UTF8_DECODER = new TextDecoder("utf-8", { fatal: true });
const OPEN_SPOOLS = new Map();

export class SpoolError extends Error {
  constructor(code) {
    super(code === "spool_corrupt" ? "The local event spool failed authentication." : "The local event spool is unavailable.");
    this.name = "SpoolError";
    this.code = code === "spool_corrupt" ? code : "spool_unavailable";
  }
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isHex(value, length) {
  return typeof value === "string" && value.length === length && /^[0-9a-f]+$/i.test(value);
}

function decodeBase64(value) {
  if (typeof value !== "string" || value.length === 0 || value.length % 4 !== 0) return null;
  if (!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value)) return null;
  const decoded = Buffer.from(value, "base64");
  return decoded.toString("base64") === value ? decoded : null;
}

function validEvent(event) {
  return isObject(event)
    && event.type === "event"
    && typeof event.eventId === "string"
    && event.eventId.length > 0
    && typeof event.connectionId === "string"
    && event.connectionId.length > 0
    && Number.isSafeInteger(event.seq)
    && event.seq >= 0
    && (event.eventType === "message" || event.eventType === "undo" || event.eventType === "reaction")
    && typeof event.accountId === "string"
    && Number.isSafeInteger(event.occurredAtMs)
    && event.parserVersion === 1
    && isObject(event.normalized)
    && Object.prototype.hasOwnProperty.call(event, "raw");
}

function encryptEvent(key, event) {
  const plaintext = Buffer.from(JSON.stringify(event), "utf8");
  if (plaintext.length > MAX_PAYLOAD) throw new SpoolError("spool_unavailable");
  const nonceBuf = randomBytes(12);
  const nonce = nonceBuf.toString("hex");
  const ciphertext = encryptGcm(
    key,
    nonceBuf,
    plaintext,
    Buffer.from(`${SPOOL_AAD}|${event.eventId}`, "ascii"),
  );
  return `${JSON.stringify({
    v: 1,
    eventId: event.eventId,
    nonce,
    ciphertext: ciphertext.toString("base64"),
  })}\n`;
}

function encryptAck(key, eventId) {
  const plaintext = Buffer.from(JSON.stringify({ op: "ack", eventId }), "utf8");
  const nonceBuf = randomBytes(12);
  const ciphertext = encryptGcm(
    key,
    nonceBuf,
    plaintext,
    Buffer.from(`${SPOOL_AAD}|ack|${eventId}`, "ascii"),
  );
  return `${JSON.stringify({
    v: 1,
    op: "ack",
    eventId,
    nonce: nonceBuf.toString("hex"),
    ciphertext: ciphertext.toString("base64"),
  })}\n`;
}

function decryptLine(key, line) {
  let envelope;
  try {
    envelope = JSON.parse(line);
  } catch {
    throw new SpoolError("spool_corrupt");
  }
  if (!isObject(envelope)
    || envelope.v !== 1
    || typeof envelope.eventId !== "string"
    || !isHex(envelope.nonce, 24)) {
    throw new SpoolError("spool_corrupt");
  }
  const ciphertext = decodeBase64(envelope.ciphertext);
  if (!ciphertext || ciphertext.length > MAX_PAYLOAD + 16 || ciphertext.length < 16) {
    throw new SpoolError("spool_corrupt");
  }
  const isAck = envelope.op === "ack";
  const aad = Buffer.from(isAck ? `${SPOOL_AAD}|ack|${envelope.eventId}` : `${SPOOL_AAD}|${envelope.eventId}`, "ascii");
  let parsed;
  try {
    const plaintext = decryptGcm(key, Buffer.from(envelope.nonce, "hex"), ciphertext, aad);
    if (plaintext.length > MAX_PAYLOAD) throw new Error("plaintext_too_large");
    parsed = JSON.parse(UTF8_DECODER.decode(plaintext));
  } catch {
    throw new SpoolError("spool_corrupt");
  }
  if (isAck) {
    if (!isObject(parsed) || parsed.op !== "ack" || parsed.eventId !== envelope.eventId) {
      throw new SpoolError("spool_corrupt");
    }
    return { kind: "ack", eventId: parsed.eventId };
  }
  if (!validEvent(parsed) || parsed.eventId !== envelope.eventId) throw new SpoolError("spool_corrupt");
  return { kind: "event", event: parsed };
}

function syncDirectory(path) {
  if (process.platform === "win32") return;
  let descriptor;
  try {
    descriptor = openSync(path, "r");
    fsyncSync(descriptor);
  } catch {
    return;
  } finally {
    if (descriptor !== undefined) {
      try {
        closeSync(descriptor);
      } catch {
        return;
      }
    }
  }
}

export class EncryptedSpool {
  constructor({ filePath, key }) {
    if (typeof filePath !== "string" || !filePath || !Buffer.isBuffer(key) || key.length !== 32) {
      throw new SpoolError("spool_unavailable");
    }
    this.filePath = filePath;
    this.key = Buffer.from(key);
    this.events = new Map();
    this.tombstones = 0;
    this.fd = null;
    this.tail = Promise.resolve();
    this.failure = null;
    this.closed = false;
    mkdirSync(dirname(filePath), { recursive: true, mode: 0o700 });
    this.load();
  }

  load() {
    this.events.clear();
    this.tombstones = 0;
    if (!existsSync(this.filePath)) return;
    const data = readFileSync(this.filePath);
    let text;
    try {
      text = UTF8_DECODER.decode(data);
    } catch {
      throw new SpoolError("spool_corrupt");
    }
    const lines = text.split("\n");
    if (lines.at(-1) === "") lines.pop();
    for (const line of lines) {
      if (!line || Buffer.byteLength(line, "utf8") > MAX_LINE_BYTES) throw new SpoolError("spool_corrupt");
      const decoded = decryptLine(this.key, line);
      if (decoded.kind === "ack") {
        this.events.delete(decoded.eventId);
        this.tombstones += 1;
        continue;
      }
      const event = decoded.event;
      const existing = this.events.get(event.eventId);
      if (existing && JSON.stringify(existing) !== JSON.stringify(event)) throw new SpoolError("spool_corrupt");
      this.events.set(event.eventId, event);
    }
  }

  enqueue(operation) {
    const result = this.tail.then(operation);
    this.tail = result.catch(() => {});
    return result;
  }

  ensureWritable() {
    if (this.closed) throw new SpoolError("spool_unavailable");
    if (this.failure) throw this.failure;
  }

  ensureAppendDescriptor() {
    if (this.fd === null) {
      this.fd = openSync(this.filePath, "a", 0o600);
      let spools = OPEN_SPOOLS.get(this.filePath);
      if (!spools) {
        spools = new Set();
        OPEN_SPOOLS.set(this.filePath, spools);
      }
      spools.add(this);
    }
    return this.fd;
  }

  closeAppendDescriptor() {
    if (this.fd === null) return;
    const descriptor = this.fd;
    this.fd = null;
    try {
      closeSync(descriptor);
    } finally {
      const spools = OPEN_SPOOLS.get(this.filePath);
      spools?.delete(this);
      if (spools?.size === 0) OPEN_SPOOLS.delete(this.filePath);
    }
  }

  appendRawLine(line) {
    if (Buffer.byteLength(line, "utf8") > MAX_LINE_BYTES) throw new SpoolError("spool_unavailable");
    const descriptor = this.ensureAppendDescriptor();
    writeFileSync(descriptor, line, "utf8");
    fsyncSync(descriptor);
    chmodSync(this.filePath, 0o600);
  }

  async append(event) {
    this.ensureWritable();
    if (!validEvent(event)) throw new SpoolError("spool_unavailable");
    return this.enqueue(async () => {
      this.ensureWritable();
      const existing = this.events.get(event.eventId);
      if (existing) {
        if (JSON.stringify(existing) !== JSON.stringify(event)) throw new SpoolError("spool_corrupt");
        return existing;
      }
      try {
        this.appendRawLine(encryptEvent(this.key, event));
        this.events.set(event.eventId, event);
        return event;
      } catch (error) {
        this.failure = error instanceof SpoolError ? error : new SpoolError("spool_unavailable");
        throw this.failure;
      }
    });
  }

  async replace(events) {
    const directory = dirname(this.filePath);
    const temporary = join(directory, `.${basename(this.filePath)}.${process.pid}.${randomBytes(8).toString("hex")}.tmp`);
    let descriptor;
    try {
      // Windows cannot replace the file while another append descriptor is open.
      const openSpools = OPEN_SPOOLS.get(this.filePath);
      if (openSpools) {
        for (const spool of [...openSpools]) spool.closeAppendDescriptor();
      }
      descriptor = openSync(temporary, "wx", 0o600);
      for (const event of events) writeFileSync(descriptor, encryptEvent(this.key, event), "utf8");
      fsyncSync(descriptor);
      closeSync(descriptor);
      descriptor = undefined;
      chmodSync(temporary, 0o600);
      renameSync(temporary, this.filePath);
      chmodSync(this.filePath, 0o600);
      syncDirectory(directory);
      this.events = new Map(events.map((event) => [event.eventId, event]));
      this.tombstones = 0;
    } catch (error) {
      this.failure = error instanceof SpoolError ? error : new SpoolError("spool_unavailable");
      throw this.failure;
    } finally {
      if (descriptor !== undefined) {
        try {
          closeSync(descriptor);
        } catch {
          this.failure = new SpoolError("spool_unavailable");
        }
      }
      rmSync(temporary, { force: true });
    }
  }

  async ack(eventId) {
    if (typeof eventId !== "string" || !eventId) throw new SpoolError("spool_unavailable");
    return this.enqueue(async () => {
      this.ensureWritable();
      if (!this.events.has(eventId)) return false;
      try {
        const remainingEvents = this.events.size - 1;
        const tombstones = this.tombstones + 1;
        if (remainingEvents === 0 || (tombstones >= 64 && tombstones >= remainingEvents)) {
          await this.replace([...this.events.values()].filter((event) => event.eventId !== eventId));
        } else {
          this.appendRawLine(encryptAck(this.key, eventId));
          this.tombstones = tombstones;
        }
        this.events.delete(eventId);
        return true;
      } catch (error) {
        this.failure = error instanceof SpoolError ? error : new SpoolError("spool_unavailable");
        throw this.failure;
      }
    });
  }

  async compact() {
    return this.enqueue(async () => {
      this.ensureWritable();
      await this.replace([...this.events.values()]);
      return this.events.size;
    });
  }

  pending() {
    return [...this.events.values()];
  }

  async close() {
    if (this.closed) return;
    try {
      await this.tail;
      if (!this.failure) {
        this.closeAppendDescriptor();
        // Do not let an older instance resurrect events ACKed by another instance.
        this.load();
      }
      await this.compact();
    } finally {
      this.closed = true;
      try {
        this.closeAppendDescriptor();
      } finally {
        this.key.fill(0);
      }
    }
  }
}

export function newEventId() {
  return randomUUID();
}

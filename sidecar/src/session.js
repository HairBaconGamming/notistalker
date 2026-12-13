import { createHash, randomUUID } from "node:crypto";
import { open, readFile, realpath, stat } from "node:fs/promises";
import FormData from "form-data";
import { homedir } from "node:os";
import { basename, dirname, extname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { toDataURL } from "qrcode";
import { Reactions, ThreadType, Zalo } from "zca-js";
import {
  collectCloudHistory,
  collectPhoneHistory,
  parseContent,
  normalizeCloudHistoryMessage,
  normalizeSyncHistoryConversation,
} from "./history.js";
import { extractMentions, isDeleteMessage, normalizeMessage, normalizeReaction, normalizeUndo, safeRaw } from "./normalizer.js";
import { CommandError, MAX_PAYLOAD } from "./protocol.js";

class SessionError extends Error {
  constructor(code) {
    super(code);
    this.name = "SessionError";
    this.code = code;
  }
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function requestIdOf(command) {
  if (!isObject(command) || typeof command.requestId !== "string" || !command.requestId || command.requestId.length > 128) {
    throw new CommandError("invalid_request");
  }
  return command.requestId;
}

function eventName(event) {
  const type = event?.type;
  if (type === 0 || type === "QRCodeGenerated") return "generated";
  if (type === 1 || type === "QRCodeExpired") return "expired";
  if (type === 2 || type === "QRCodeScanned") return "scanned";
  if (type === 3 || type === "QRCodeDeclined") return "declined";
  if (type === 4 || type === "GotLoginInfo") return "login";
  return "unknown";
}

function isSessionInvalid(error) {
  return error instanceof SessionError
    || error?.name === "ZcaApiError"
    || error?.name === "ZaloApiLoginQRAborted"
    || error?.name === "ZaloApiLoginQRDeclined";
}

export function reconnectDelayMs(attempt, random = Math.random) {
  const normalized = Number.isSafeInteger(attempt) && attempt >= 0 ? attempt : 0;
  const base = Math.min(1_000 * 2 ** Math.min(normalized, 6), 60_000);
  return base + Math.floor(random() * Math.min(1_000, Math.max(1, Math.floor(base * 0.2))));
}

export const OUTBOUND_MIN_INTERVAL_MS = 3_000;
export const OUTBOUND_MAX_PER_MINUTE = 20;
export const MAX_OUTBOUND_TEXT_LENGTH = 20_000;
export const MAX_OUTBOUND_ATTACHMENTS = 10;
export const MAX_OUTBOUND_ATTACHMENT_BYTES = 50 * 1024 * 1024;
export const MAX_OUTBOUND_ATTACHMENT_TOTAL_BYTES = 100 * 1024 * 1024;
export const OUTBOUND_UPLOAD_TIMEOUT_MS = 120_000;
export const OUTBOUND_SEND_TIMEOUT_MS = 30_000;
export const HISTORY_TIMEOUT_MS = 180_000;

const IMAGE_EXTENSIONS = new Set([".jpg", ".jpeg", ".png", ".webp", ".gif"]);
const REACTIONS_NONE = Reactions?.NONE ?? "";
const gifSenderInstalled = new WeakSet();

function safeSendError(error) {
  const raw = error instanceof Error ? error.message : String(error || "Unknown Zalo error");
  return raw
    .replace(/https?:\/\/\S+/gi, "[url]")
    .replace(/\b[0-9a-f]{32,}\b/gi, "[redacted]")
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .trim()
    .slice(0, 240);
}

function exceedsBackfillPayload(event) {
  let plaintextLength;
  try {
    plaintextLength = Buffer.byteLength(JSON.stringify(event), "utf8");
  } catch {
    return true;
  }
  if (plaintextLength > MAX_PAYLOAD) return true;
  const ciphertextLength = 4 * Math.ceil((plaintextLength + 16) / 3);
  const envelopeLength = Buffer.byteLength(JSON.stringify({
    v: 1,
    dir: "s2c",
    seq: event.seq,
    nonce: "0".repeat(24),
    ciphertext: "",
  }), "utf8") + ciphertextLength;
  return envelopeLength > MAX_PAYLOAD;
}

function resolveFileServiceUrl(api, ctx) {
  const host = api?.zpwServiceMap?.file?.[0]
    ?? ctx?.zpwServiceMap?.file?.[0]
    ?? ctx?.loginInfo?.zpw_service_map_v3?.file?.[0];
  if (typeof host !== "string" || !host) {
    throw new Error("Missing Zalo file service URL");
  }
  return host.replace(/\/$/, "");
}

export async function sendGifAttachment({ api, ctx, utils, props }) {
  const filePath = props?.path;
  const threadId = props?.threadId;
  const threadType = props?.threadType;
  const width = Number(props?.width);
  const height = Number(props?.height);
  const totalSize = Number(props?.totalSize);
  if (typeof filePath !== "string" || !filePath || typeof threadId !== "string" || !threadId
    || !Number.isSafeInteger(width) || width <= 0 || !Number.isSafeInteger(height) || height <= 0
    || !Number.isSafeInteger(totalSize) || totalSize <= 0) {
    throw new Error("Invalid GIF attachment metadata");
  }
  const buffer = await readFile(filePath);
  if (buffer.length !== totalSize) throw new Error("GIF attachment size changed before upload");
  const fileName = basename(filePath);
  const fileService = resolveFileServiceUrl(api, ctx);
  const uploadBase = `${fileService}/api/${threadType === ThreadType.Group ? "group" : "message"}/`;
  const thumbBase = `${fileService}/api/message/`;

  const thumbForm = new FormData();
  thumbForm.append("fileContent", buffer, { filename: "blob.gif", contentType: "image/gif" });
  const thumbParams = utils.encodeAES(JSON.stringify({ clientId: Date.now(), imei: ctx.imei }));
  if (!thumbParams) throw new Error("Failed to encrypt GIF thumbnail request");
  const thumbResponse = await utils.request(
    utils.makeURL(`${thumbBase}upthumb`, { params: thumbParams }),
    { method: "POST", headers: thumbForm.getHeaders(), body: thumbForm.getBuffer() },
  );
  const thumb = await utils.resolve(thumbResponse);
  if (!thumb?.url) throw new Error("Zalo did not return a GIF thumbnail URL");

  const gifForm = new FormData();
  gifForm.append("chunkContent", buffer, { filename: fileName, contentType: "image/gif" });
  const params = {
    clientId: Date.now().toString(),
    fileName,
    totalSize,
    width,
    height,
    msg: typeof props.msg === "string" ? props.msg : "",
    type: 1,
    ttl: 0,
    visibility: threadType === ThreadType.Group ? 0 : undefined,
    toid: threadType === ThreadType.Group ? undefined : threadId,
    grid: threadType === ThreadType.Group ? threadId : undefined,
    thumb: thumb.url,
    checksum: createHash("md5").update(buffer).digest("hex"),
    totalChunk: 1,
    chunkId: 1,
  };
  const encryptedParams = utils.encodeAES(JSON.stringify(params));
  if (!encryptedParams) throw new Error("Failed to encrypt GIF message");
  const response = await utils.request(
    utils.makeURL(`${uploadBase}gif`, { params: encryptedParams, type: "1" }),
    { method: "POST", headers: gifForm.getHeaders(), body: gifForm.getBuffer() },
  );
  return utils.resolve(response);
}

function installGifSender(api) {
  if (!api) return false;
  if (typeof api.sendGifAttachment === "function" || gifSenderInstalled.has(api)) return true;
  if (typeof api.custom !== "function") return false;
  api.custom("sendGifAttachment", (args) => sendGifAttachment({ ...args, api }));
  gifSenderInstalled.add(api);
  return true;
}

/**
 * Send an image message that Zalo renders and reuses like a sticker.
 *
 * Mirrors photo_url custom-sticker messages: the animated WebP is used for the
 * original/HD slot, a PNG is used as the thumbnail and jcp.pStickerType marks
 * the message as a sticker so Zalo PC keeps it in Recent stickers.
 */
export async function sendCustomSticker({ api, ctx, utils, props, logger }) {
  const threadId = props?.threadId;
  const threadType = props?.threadType;
  const animationUrl = props?.animationUrl;
  const thumbUrl = props?.thumbUrl;
  const width = Number(props?.width);
  const height = Number(props?.height);
  if (typeof threadId !== "string" || !threadId) throw new Error("Invalid custom sticker thread");
  if (typeof animationUrl !== "string" || !/^https:\/\/\S+$/.test(animationUrl)) {
    throw new Error("Invalid custom sticker animation URL");
  }
  if (typeof thumbUrl !== "string" || !/^https:\/\/\S+$/.test(thumbUrl)) {
    throw new Error("Invalid custom sticker thumbnail URL");
  }
  if (!Number.isSafeInteger(width) || width <= 0 || !Number.isSafeInteger(height) || height <= 0) {
    throw new Error("Invalid custom sticker size");
  }
  const log = typeof logger === "function" ? logger : () => {};
  const isGroupMessage = threadType === ThreadType.Group;
  const clientId = Date.now();
  const params = {
    clientId,
    title: "",
    oriUrl: animationUrl,
    thumbUrl,
    hdUrl: animationUrl,
    width,
    height,
    properties: JSON.stringify({
      subType: 0,
      color: -1,
      size: -1,
      type: 3,
      ext: JSON.stringify({ sSrcStr: "", sSrcType: -1 }),
    }),
    contentId: clientId,
    jcp: JSON.stringify({ pStickerType: 1 }),
    thumb_height: height,
    thumb_width: width,
    webp: JSON.stringify({ width, height, url: animationUrl }),
    zsource: -1,
    ttl: 0,
    toId: isGroupMessage ? undefined : threadId,
    visibility: isGroupMessage ? 0 : undefined,
    grid: isGroupMessage ? threadId : undefined,
  };
  for (const key of Object.keys(params)) {
    if (params[key] === undefined) delete params[key];
  }
  log("sendCustomSticker-params", JSON.stringify(params));
  const encryptedParams = utils.encodeAES(JSON.stringify(params));
  if (!encryptedParams) throw new Error("Failed to encrypt custom sticker params");
  const fileService = resolveFileServiceUrl(api, ctx);
  const photoUrlUrl = `${fileService}/api/${isGroupMessage ? "group" : "message"}/photo_url`;
  log("sendCustomSticker-photo_url", photoUrlUrl);
  const response = await utils.request(
    utils.makeURL(photoUrlUrl, { nretry: "0" }),
    { method: "POST", body: new URLSearchParams({ params: encryptedParams }) },
  );
  const resolved = await utils.resolve(response);
  log("sendCustomSticker-photo_url-response", JSON.stringify(resolved));
  return resolved;
}

const customStickerSenderInstalled = new WeakSet();

function installCustomStickerSender(api) {
  if (!api) return false;
  if (typeof api.sendCustomSticker === "function" || customStickerSenderInstalled.has(api)) return true;
  if (typeof api.custom !== "function") return false;
  api.custom("sendCustomSticker", (args) => sendCustomSticker({ ...args, api }));
  customStickerSenderInstalled.add(api);
  return true;
}

const MIME_BY_EXTENSION = new Map([
  [".jpg", "image/jpeg"],
  [".jpeg", "image/jpeg"],
  [".png", "image/png"],
  [".webp", "image/webp"],
  [".gif", "image/gif"],
  [".mp4", "video/mp4"],
]);

function defaultDataRoot(env = process.env) {
  return env.NOTISTALKER_DATA_DIR
    || (env.LOCALAPPDATA
      ? join(env.LOCALAPPDATA, "Notistalker")
      : join(homedir(), ".local", "share", "Notistalker"));
}

export function defaultOutboundAttachmentRoot(env = process.env) {
  return resolve(defaultDataRoot(env), "media", "outbound");
}

function positiveDimension(value) {
  return Number.isSafeInteger(value) && value > 0 && value <= 0x7fffffff;
}

export async function sha256File(filePath) {
  const handle = await open(filePath, "r");
  const hash = createHash("sha256");
  try {
    const buffer = Buffer.allocUnsafe(1024 * 1024);
    while (true) {
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, null);
      if (!bytesRead) break;
      hash.update(buffer.subarray(0, bytesRead));
    }
    return hash.digest("hex");
  } finally {
    await handle.close();
  }
}

export async function readImageMetadata(filePath) {
  if (typeof filePath !== "string" || !filePath || filePath.includes("\0")) return null;
  let handle;
  try {
    handle = await open(filePath, "r");
    const info = await handle.stat();
    if (!info.isFile() || info.size <= 0) return null;
    const readLength = Math.min(info.size, 1024 * 1024);
    const buffer = Buffer.allocUnsafe(readLength);
    const { bytesRead } = await handle.read(buffer, 0, readLength, 0);
    const header = buffer.subarray(0, bytesRead);
    let width = null;
    let height = null;

    if (header.length >= 24
      && header[0] === 0x89
      && header.toString("ascii", 1, 8) === "PNG\r\n\u001a\n"
      && header.readUInt32BE(8) === 13
      && header.toString("ascii", 12, 16) === "IHDR") {
      width = header.readUInt32BE(16);
      height = header.readUInt32BE(20);
    } else if (header.length >= 10
      && (header.toString("ascii", 0, 6) === "GIF87a" || header.toString("ascii", 0, 6) === "GIF89a")) {
      width = header.readUInt16LE(6);
      height = header.readUInt16LE(8);
    } else if (header.length >= 30
      && header.toString("ascii", 0, 4) === "RIFF"
      && header.toString("ascii", 8, 12) === "WEBP") {
      let offset = 12;
      while (offset + 8 <= header.length) {
        const chunk = header.toString("ascii", offset, offset + 4);
        const size = header.readUInt32LE(offset + 4);
        const data = offset + 8;
        if (data + size > header.length) return null;
        if (chunk === "VP8X" && size >= 10) {
          width = 1 + header.readUIntLE(data + 4, 3);
          height = 1 + header.readUIntLE(data + 7, 3);
          break;
        }
        if (chunk === "VP8 " && size >= 10
          && (header[data] & 1) === 0
          && header[data + 3] === 0x9d
          && header[data + 4] === 0x01
          && header[data + 5] === 0x2a) {
          width = header.readUInt16LE(data + 6) & 0x3fff;
          height = header.readUInt16LE(data + 8) & 0x3fff;
          break;
        }
        if (chunk === "VP8L" && size >= 5 && header[data] === 0x2f) {
          const bits = header.readUInt32LE(data + 1);
          width = (bits & 0x3fff) + 1;
          height = ((bits >>> 14) & 0x3fff) + 1;
          break;
        }
        offset = data + size + (size & 1);
      }
    } else if (header.length >= 26
      && header.toString("ascii", 0, 2) === "BM"
      && header.readUInt32LE(14) >= 40) {
      width = Math.abs(header.readInt32LE(18));
      height = Math.abs(header.readInt32LE(22));
    } else if (header.length >= 4 && header[0] === 0xff && header[1] === 0xd8) {
      let offset = 2;
      while (offset + 1 < header.length) {
        while (offset < header.length && header[offset] === 0xff) offset += 1;
        if (offset >= header.length) break;
        const marker = header[offset];
        offset += 1;
        if (marker === 0xd9 || marker === 0xda) break;
        if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue;
        if (offset + 2 > header.length) break;
        const segmentLength = header.readUInt16BE(offset);
        if (segmentLength < 2 || offset + segmentLength > header.length) break;
        const isStartOfFrame = marker >= 0xc0 && marker <= 0xcf
          && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc;
        if (isStartOfFrame) {
          if (segmentLength < 8) return null;
          height = header.readUInt16BE(offset + 3);
          width = header.readUInt16BE(offset + 5);
          break;
        }
        offset += segmentLength;
      }
    }

    if (!positiveDimension(width) || !positiveDimension(height)) return null;
    return { width, height, size: info.size };
  } catch {
    return null;
  } finally {
    await handle?.close().catch(() => {});
  }
}

export class RateLimiter {
  constructor({
    minIntervalMs = OUTBOUND_MIN_INTERVAL_MS,
    maxPerMinute = OUTBOUND_MAX_PER_MINUTE,
    now = Date.now,
    setTimer = setTimeout,
  } = {}) {
    if (!Number.isSafeInteger(minIntervalMs) || minIntervalMs < 3_000
      || !Number.isSafeInteger(maxPerMinute) || maxPerMinute < 1 || maxPerMinute > 20) {
      throw new CommandError("invalid_request");
    }
    this.minIntervalMs = minIntervalMs;
    this.maxPerMinute = maxPerMinute;
    this.now = now;
    this.setTimer = setTimer;
    this.lastStartedAt = null;
    this.sentTimestamps = [];
    this.queue = [];
    this.processing = false;
    this.closed = false;
  }

  schedule(task) {
    if (this.closed || typeof task !== "function") {
      return Promise.reject(new CommandError(this.closed ? "shutdown" : "invalid_request"));
    }
    return new Promise((resolvePromise, rejectPromise) => {
      this.queue.push({ task, resolve: resolvePromise, reject: rejectPromise });
      void this.processQueue();
    });
  }

  async waitMs(ms) {
    if (ms <= 0) return;
    await new Promise((resolvePromise) => {
      const timer = this.setTimer(resolvePromise, ms);
      timer?.unref?.();
    });
  }

  async waitForSlot() {
    while (!this.closed) {
      const now = this.now();
      this.sentTimestamps = this.sentTimestamps.filter((timestamp) => now - timestamp < 60_000);
      const intervalWait = this.lastStartedAt === null
        ? 0
        : Math.max(0, this.lastStartedAt + this.minIntervalMs - now);
      const minuteWait = this.sentTimestamps.length >= this.maxPerMinute
        ? Math.max(0, this.sentTimestamps[0] + 60_000 - now)
        : 0;
      const wait = Math.max(intervalWait, minuteWait);
      if (wait === 0) return true;
      await this.waitMs(wait);
    }
    return false;
  }

  async processQueue() {
    if (this.processing) return;
    this.processing = true;
    try {
      while (!this.closed && this.queue.length > 0) {
        if (!await this.waitForSlot()) break;
        const item = this.queue.shift();
        if (!item) break;
        const startedAt = this.now();
        this.lastStartedAt = startedAt;
        this.sentTimestamps.push(startedAt);
        try {
          item.resolve(await item.task());
        } catch (error) {
          item.reject(error);
        }
      }
    } finally {
      this.processing = false;
      if (this.closed) {
        for (const item of this.queue.splice(0)) item.reject(new CommandError("shutdown"));
      }
    }
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    for (const item of this.queue.splice(0)) item.reject(new CommandError("shutdown"));
  }
}

function createDefaultZalo(options) {
  return new Zalo({
    selfListen: true,
    logging: false,
    checkUpdate: false,
    imageMetadataGetter: readImageMetadata,
    ...options,
  });
}

function validId(value, maxLength = 128) {
  return typeof value === "string"
    && value.length > 0
    && value.length <= maxLength
    && value.trim() === value
    && !/[\u0000-\u001f\u007f]/.test(value);
}

function opaqueId(value) {
  if (validId(value)) return value;
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return String(value);
  return null;
}

function numericId(value) {
  if (typeof value === "string" && /^\d+$/.test(value)) return value;
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return String(value);
  return null;
}

function normalizeMentions(value, threadKind, text) {
  if (value === undefined) return [];
  if (!Array.isArray(value) || value.length > 100) throw new CommandError("invalid_request");
  if (threadKind !== "group" && value.length > 0) throw new CommandError("invalid_request");
  const mentions = [];
  let totalLength = 0;
  for (const item of value) {
    if (!isObject(item)
      || !validId(item.uid)
      || !Number.isSafeInteger(item.pos)
      || item.pos < 0
      || !Number.isSafeInteger(item.len)
      || item.len <= 0
      || item.pos + item.len > text.length
      || (item.type !== undefined && item.type !== 0 && item.type !== 1)) {
      throw new CommandError("invalid_request");
    }
    totalLength += item.len;
    if (totalLength > text.length) throw new CommandError("invalid_request");
    mentions.push({ uid: item.uid, pos: item.pos, len: item.len, type: item.type ?? 0 });
  }
  return mentions;
}

function normalizeSticker(value) {
  if (!isObject(value)) throw new CommandError("invalid_sticker");
  const id = numericId(value.id);
  const cateId = numericId(value.cateId);
  const type = typeof value.type === "string" && /^\d+$/.test(value.type)
    ? Number(value.type)
    : value.type;
  const numericStickerId = id === null ? null : Number(id);
  const numericCateId = cateId === null ? null : Number(cateId);
  if (numericStickerId === null || !Number.isSafeInteger(numericStickerId) || numericStickerId <= 0
    || numericCateId === null || !Number.isSafeInteger(numericCateId)
    || !Number.isSafeInteger(type) || type <= 0) {
    throw new CommandError("invalid_sticker");
  }
  return { id: numericStickerId, cateId: numericCateId, type };
}

function normalizeOutboundQuote(value, { threadId, threadKind, now }) {
  if (value === undefined || value === null) return null;
  if (!isObject(value)) throw new CommandError("invalid_request");
  const messageId = opaqueId(value.msgId ?? value.messageId ?? value.globalMsgId ?? value.gMsgID);
  const cliMsgId = opaqueId(value.cliMsgId ?? value.clientMessageId);
  const senderId = opaqueId(value.uidFrom ?? value.senderId ?? value.ownerId)
    ?? (threadKind === "user" ? threadId : null);
  if (!messageId || messageId === "0" || !cliMsgId || cliMsgId === "0" || !senderId) {
    throw new CommandError("invalid_request");
  }
  const contentValue = value.content ?? value.text ?? value.msg;
  let content;
  if (typeof contentValue === "string") {
    if (contentValue.length > MAX_OUTBOUND_TEXT_LENGTH) throw new CommandError("invalid_request");
    content = contentValue;
  } else if (isObject(contentValue)) {
    content = safeRaw(contentValue);
  } else {
    throw new CommandError("invalid_request");
  }
  const contentKind = isObject(contentValue) ? String(contentValue.type ?? contentValue.kind ?? "").toLowerCase() : "";
  const inferredMsgType = contentKind.includes("photo") || contentKind.includes("image")
    ? "chat.photo"
    : (contentKind.includes("video")
      ? "chat.video"
      : (contentKind.includes("file") ? "chat.file" : "webchat"));
  const msgType = value.msgType ?? (typeof contentValue === "string" ? "webchat" : inferredMsgType);
  if (typeof msgType !== "string" || !msgType || msgType.length > 64 || /[\u0000-\u001f\u007f]/.test(msgType)) {
    throw new CommandError("invalid_request");
  }
  const propertyExt = value.propertyExt ?? {};
  if (!isObject(propertyExt)) throw new CommandError("invalid_request");
  const tsValue = value.ts ?? now;
  const ts = typeof tsValue === "string" && /^\d+$/.test(tsValue) ? Number(tsValue) : tsValue;
  if (!Number.isSafeInteger(ts) || ts < 0) throw new CommandError("invalid_request");
  const senderName = typeof value.senderName === "string"
    ? value.senderName.slice(0, 255)
    : (typeof value.displayName === "string"
      ? value.displayName.slice(0, 255)
      : (typeof value.dName === "string" ? value.dName.slice(0, 255) : ""));
  const quoted = normalizeMessage({ data: { content, msgType } });
  return {
    api: {
      content,
      msgType,
      propertyExt: safeRaw(propertyExt),
      uidFrom: senderId,
      msgId: messageId,
      cliMsgId,
      ts,
      ttl: 0,
    },
    normalized: {
      messageId,
      cliMsgId,
      senderId,
      senderName,
      text: quoted.text,
      media: quoted.media,
    },
  };
}

function pathIsWithin(root, candidate) {
  const pathFromRoot = relative(root, candidate);
  return pathFromRoot !== "" && pathFromRoot !== ".." && !pathFromRoot.startsWith(`..${sep}`) && !isAbsolute(pathFromRoot);
}

function responseId(value) {
  if (!isObject(value)) return null;
  const direct = opaqueId(value.msgId ?? value.messageId);
  if (direct && direct !== "0") return direct;
  for (const nested of [value.data, value.message]) {
    if (!isObject(nested)) continue;
    const id = opaqueId(nested.msgId ?? nested.messageId);
    if (id && id !== "0") return id;
  }
  return null;
}

function responseClientId(value) {
  if (!isObject(value)) return null;
  const direct = opaqueId(value.cliMsgId ?? value.clientMsgId ?? value.clientMessageId);
  if (direct && direct !== "0") return direct;
  for (const nested of [value.data, value.message]) {
    if (!isObject(nested)) continue;
    const id = opaqueId(nested.cliMsgId ?? nested.clientMsgId ?? nested.clientMessageId);
    if (id && id !== "0") return id;
  }
  return null;
}

function sendResponseParts(response, attachment) {
  if (Array.isArray(response)) return response;
  if (!isObject(response)) return [];
  if (attachment) {
    const attachments = response.attachment ?? response.attachments;
    if (Array.isArray(attachments)) return attachments;
    if (isObject(attachments)) return [attachments];
    if (response.message === null || response.message === undefined) return [response];
    return [];
  }
  if (response.message !== null && response.message !== undefined) return [response.message];
  return [response];
}

function stickerCollection(value, depth = 0) {
  if (depth > 5) return [];
  if (Array.isArray(value)) return value;
  if (typeof value === "number" || typeof value === "string") return [value];
  if (!isObject(value)) return [];
  for (const key of ["items", "stickers", "suggestions", "sugg_sticker", "data_list", "data", "results"]) {
    if (value[key] !== undefined) {
      const found = stickerCollection(value[key], depth + 1);
      if (found.length > 0) return found;
    }
  }
  return [];
}

function plainLabel(value) {
  return typeof value === "string"
    ? value.replace(/[\u0000-\u001f\u007f]+/g, " ").trim().slice(0, 255)
    : "";
}

function remoteUrl(value) {
  if (typeof value !== "string" || value.length > 2048) return "";
  try {
    const parsed = new URL(value);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? value : "";
  } catch {
    return "";
  }
}

const INVALID_MEMBER_IDS = new Set([
  "", "0", "none", "null", "undefined", "n/a", "na", "unknown", "nil",
  "false", "true", "nan", "infinity", "+infinity", "-infinity",
]);
const NUMERIC_MEMBER_ID = /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?$/i;

function normalizeMemberId(value) {
  if (typeof value !== "string" && typeof value !== "number") return "";
  if (typeof value === "number" && (!Number.isSafeInteger(value) || value <= 0)) return "";
  const id = String(value).trim();
  const lower = id.toLowerCase();
  if (INVALID_MEMBER_IDS.has(lower)) return "";
  if (NUMERIC_MEMBER_ID.test(id) && (!/^[0-9]+$/.test(id) || !id.replace(/0/g, ""))) return "";
  return id;
}

function memberIdFrom(member) {
  if (!isObject(member)) return "";
  for (const key of ["id", "uid", "userId", "user_id"]) {
    const id = normalizeMemberId(member[key]);
    if (id) return id;
  }
  return "";
}

function normalizeRosterMemberId(value) {
  const id = normalizeMemberId(value);
  if (!id) return "";
  const withoutVersion = id.replace(/_\d+$/, "");
  if (withoutVersion === id) return id;
  return normalizeMemberId(withoutVersion);
}

function validMemberLabel(value) {
  if (typeof value !== "string") return "";
  const label = value.replace(/[\u0000-\u001f\u007f]+/g, " ").trim().slice(0, 255);
  return INVALID_MEMBER_IDS.has(label.toLowerCase()) ? "" : label;
}

function keyedProfileMap(value) {
  const profiles = {};
  if (!isObject(value)) return profiles;
  for (const [key, profile] of Object.entries(value)) {
    if (!isObject(profile)) continue;
    const id = memberIdFrom(profile) || normalizeMemberId(key);
    if (!id) continue;
    profiles[id] = profile;
    const normalizedKey = normalizeMemberId(key);
    if (normalizedKey) profiles[normalizedKey] = profile;
    if (normalizedKey.endsWith("_0")) profiles[normalizedKey.slice(0, -2)] = profile;
  }
  return profiles;
}

function rosterArray(value) {
  if (Array.isArray(value)) return value;
  if (isObject(value)) {
    if (memberIdFrom(value)) return [value];
    return Object.entries(value).map(([key, item]) => {
      if (isObject(item)) return memberIdFrom(item) ? item : { ...item, id: key };
      if (typeof item === "string" && normalizeMemberId(item)) return item;
      return key;
    });
  }
  if (typeof value !== "string") return [];
  try {
    const parsed = JSON.parse(value);
    if (Array.isArray(parsed)) return parsed;
    if (isObject(parsed)) return rosterArray(parsed);
  } catch {
    return [];
  }
  return [];
}

function groupRosterInfo(response, threadId) {
  let root = response;
  for (let depth = 0; depth < 3 && isObject(root?.data); depth += 1) root = root.data;
  const grid = isObject(root?.gridInfoMap)
    ? root.gridInfoMap
    : (isObject(root?.grid_info_map) ? root.grid_info_map : null);
  let info = null;
  if (isObject(grid)) {
    const matchingKey = Object.keys(grid).find((key) => key === threadId || key.startsWith(`${threadId}_`));
    info = matchingKey === undefined ? null : grid[matchingKey];
    if (typeof info === "string") {
      try {
        info = JSON.parse(info);
      } catch {
        info = null;
      }
    }
  }
  if (!isObject(info)) {
    info = root?.groupInfo ?? root?.group_info ?? root?.[threadId] ?? null;
  }
  if (!isObject(info) && isObject(root) && [
    "memberIds", "member_ids", "memVerList", "mem_ver_list",
    "currentMems", "current_mems", "members", "admins",
  ].some((key) => Object.hasOwn(root, key))) {
    info = root;
  }
  const hasRoster = isObject(info) && [
    "memberIds", "member_ids", "memVerList", "mem_ver_list",
    "currentMems", "current_mems", "members", "admins",
  ].some((key) => Object.hasOwn(info, key) && (
    Array.isArray(info[key]) || isObject(info[key]) || typeof info[key] === "string"
  ));
  if (!hasRoster) return null;
  const currentMems = [
    ...rosterArray(info.currentMems ?? info.current_mems),
    ...rosterArray(info.members),
    ...rosterArray(info.admins),
  ].filter(isObject);
  const memberIds = [...new Set([
    ...rosterArray(info.memberIds ?? info.member_ids).map((item) => normalizeRosterMemberId(item) || memberIdFrom(item)),
    ...rosterArray(info.memVerList ?? info.mem_ver_list).map((item) => normalizeRosterMemberId(item) || memberIdFrom(item)),
    ...currentMems.map(memberIdFrom),
  ])].filter(Boolean);
  const adminIds = new Set([
    ...rosterArray(info.adminIds ?? info.admin_ids).map((item) => normalizeMemberId(item) || memberIdFrom(item)),
    ...currentMems.filter((member) => member.isAdmin || member.is_admin).map(memberIdFrom),
  ].filter(Boolean));
  const creatorId = normalizeMemberId(info.creatorId ?? info.creator_id);
  if (creatorId) adminIds.add(creatorId);
  const reportedTotal = Number(info.totalMember ?? info.total_member ?? info.memberCount ?? info.member_count);
  const rawRosterCount = [
    info.memberIds ?? info.member_ids,
    info.memVerList ?? info.mem_ver_list,
    info.currentMems ?? info.current_mems,
    info.members,
    info.admins,
  ].reduce((count, roster) => count + rosterArray(roster).length, 0);
  return {
    ...info,
    currentMems,
    memberIds,
    adminIds: [...adminIds],
    rawRosterCount,
    totalMember: Number.isFinite(reportedTotal) && reportedTotal > 0 ? reportedTotal : memberIds.length,
  };
}

function normalizeStickerItem(value) {
  if (!isObject(value)) return null;
  const id = numericId(value.id ?? value.stickerId ?? value.sticker_id);
  if (!id || id === "0") return null;
  const cateId = numericId(value.cateId ?? value.cate_id ?? value.catId ?? value.categoryId) ?? "";
  const nameValue = value.name ?? value.text ?? value.title;
  const urlValue = value.stickerWebpUrl ?? value.stickerUrl ?? value.url ?? value.uri;
  const typeValue = value.type;
  return {
    id,
    cateId,
    name: plainLabel(nameValue),
    url: remoteUrl(urlValue),
    type: Number.isSafeInteger(typeValue) ? typeValue : 0,
  };
}

function stickerImageUrl(id, cateId) {
  const stickerId = numericId(id);
  if (!stickerId || stickerId === "0") return "";
  const query = new URLSearchParams({ eid: stickerId });
  const categoryId = numericId(cateId);
  if (categoryId && categoryId !== "0") query.set("cid", categoryId);
  return `https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?${query.toString()}`;
}

function normalizeStickerCategory(value) {
  if (!isObject(value)) return null;
  const id = numericId(value.id ?? value.cateId ?? value.cate_id ?? value.cid ?? value.categoryId);
  if (!id) return null;
  return {
    id,
    name: plainLabel(value.name ?? value.title ?? value.text),
    iconUrl: remoteUrl(value.iconUrl ?? value.icon_url ?? value.icon),
    previewUrl: remoteUrl(value.iconPreview ?? value.icon_preview ?? value.thumbUrl ?? value.thumb_url),
  };
}

function normalizeGiphyCategory(value) {
  if (!isObject(value)) return null;
  const id = opaqueId(value.id ?? value.cateId ?? value.cate_id);
  if (!id) return null;
  const keywords = Array.isArray(value.keywords)
    ? value.keywords.filter((keyword) => typeof keyword === "string").map(plainLabel).filter(Boolean).slice(0, 12)
    : [];
  return {
    id,
    name: plainLabel(value.name ?? value.enName ?? value.en_name ?? value.title),
    iconUrl: remoteUrl(value.icon ?? value.iconUrl ?? value.icon_url),
    keywords,
  };
}

function giphyMediaUrl(value) {
  return isObject(value) ? remoteUrl(value.url) : "";
}

function normalizeGiphyItem(value) {
  if (!isObject(value)) return null;
  const id = opaqueId(value.id ?? value.gifId ?? value.gif_id);
  const original = isObject(value.original) ? value.original : {};
  const normal = isObject(value.normal) ? value.normal : {};
  const hd = isObject(value.hd) ? value.hd : {};
  const preview = isObject(value.preview) ? value.preview : {};
  const url = giphyMediaUrl(original) || giphyMediaUrl(hd) || giphyMediaUrl(normal);
  if (!id || !url) return null;
  const dimensions = original.width > 0 && original.height > 0 ? original : normal;
  return {
    source: "giphy",
    id,
    name: plainLabel(value.name ?? value.title ?? value.text),
    url,
    previewUrl: giphyMediaUrl(preview) || giphyMediaUrl(normal) || giphyMediaUrl(hd) || url,
    width: Number.isSafeInteger(dimensions.width) && dimensions.width > 0 ? dimensions.width : 0,
    height: Number.isSafeInteger(dimensions.height) && dimensions.height > 0 ? dimensions.height : 0,
  };
}

export class SessionManager {
  constructor({
    accountId,
    createZalo = createDefaultZalo,
    emit = async () => {},
    emitProgress = null,
    archive = async () => {},
    onDiagnostic = () => {},
    now = Date.now,
    random = Math.random,
    setTimer = setTimeout,
    clearTimer = clearTimeout,
    attachmentRoot,
    attachmentRoots = null,
    uploadTimeoutMs = OUTBOUND_UPLOAD_TIMEOUT_MS,
    sendTimeoutMs = OUTBOUND_SEND_TIMEOUT_MS,
    historyTimeoutMs = HISTORY_TIMEOUT_MS,
    rateLimiter = null,
  } = {}) {
    this.accountId = accountId;
    this.createZalo = createZalo;
    this.emit = emit;
    this.emitProgress = emitProgress ?? emit;
    this.archive = archive;
    this.onDiagnostic = onDiagnostic;
    this.now = now;
    this.random = random;
    this.setTimer = setTimer;
    this.clearTimer = clearTimer;
    if (!Number.isSafeInteger(uploadTimeoutMs) || uploadTimeoutMs <= 0
      || !Number.isSafeInteger(sendTimeoutMs) || sendTimeoutMs <= 0
      || !Number.isSafeInteger(historyTimeoutMs) || historyTimeoutMs <= 0) {
      throw new CommandError("invalid_request");
    }
    this.uploadTimeoutMs = uploadTimeoutMs;
    this.sendTimeoutMs = sendTimeoutMs;
    this.historyTimeoutMs = historyTimeoutMs;
    const configuredRoots = attachmentRoots ?? [attachmentRoot ?? defaultOutboundAttachmentRoot()];
    if (!Array.isArray(configuredRoots) || configuredRoots.length === 0
      || configuredRoots.some((root) => typeof root !== "string" || !root)) {
      throw new CommandError("invalid_request");
    }
    this.attachmentRoots = configuredRoots.map((root) => resolve(root));
    this.rateLimiter = rateLimiter ?? new RateLimiter({ now, setTimer });
    this.zalo = createZalo({
      selfListen: true,
      logging: false,
      checkUpdate: false,
      imageMetadataGetter: readImageMetadata,
    });
    this.session = null;
    this.expectedUid = null;
    this.loggedInUid = null;
    this.displayName = null;
    this.listener = null;
    this.epoch = 0;
    this.reconnectTimer = null;
    this.reconnectAttempt = 0;
    this.lastDisconnectedAtMs = null;
    this.capture = null;
    this.pendingStart = null;
    this.qr = null;
    this.stopped = false;
    this.shuttingDown = false;
    this.groupCache = new Map();
    this.userCache = new Map();
    this.knownThreads = new Map();
    this.pendingGroupLookups = new Map();
    this.pendingUserLookups = new Map();
    this.failedLookupUntil = new Map();
    this.metadataCooldownUntil = 0;
    this.activeBackfill = null;
  }

  async status(state, message) {
    const event = { type: "status", state };
    if (message) event.message = message;
    await this.emit(event);
  }

  cancelBackfill() {
    this.backfillJob = null;
  }

  beginOperation() {
    this.cancelBackfill();
    this.epoch += 1;
    this.pendingStart = null;
    if (this.reconnectTimer !== null) {
      this.clearTimer(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.stopListener();
    return this.epoch;
  }

  stopListener() {
    const listener = this.listener;
    this.listener = null;
    if (!listener) return;
    try {
      listener.stop();
    } catch {
      this.onDiagnostic("listener_stop_failed");
    }
  }

  async restore(command) {
    const requestId = requestIdOf(command);
    if (command.accountId !== this.accountId) throw new CommandError("invalid_request");
    if (command.zaloUidExpected !== null && typeof command.zaloUidExpected !== "string") {
      throw new CommandError("invalid_request");
    }
    if (!isObject(command.session)) {
      this.expectedUid = command.zaloUidExpected;
      await this.startQr({ requestId });
      return;
    }
    if (this.qr?.running) this.cancelQrInternal();

    const epoch = this.beginOperation();
    this.resetDirectory();
    this.session = command.session;
    this.expectedUid = command.zaloUidExpected;
    this.loggedInUid = null;
    this.displayName = null;
    this.reconnectAttempt = 0;
    await this.status("restoring", "Restoring the saved Zalo session.");

    let api;
    try {
      api = await this.zalo.login(this.session);
    } catch (error) {
      if (epoch !== this.epoch || this.shuttingDown) throw new CommandError("operation_cancelled");
      if (isSessionInvalid(error)) {
        this.session = null;
        await this.status("needs_qr", "The saved Zalo session is no longer valid.");
        throw new CommandError("session_invalid");
      }
      await this.status("reconnecting", "Zalo login is temporarily unavailable.");
      this.scheduleReconnect(epoch);
      throw new CommandError("login_unavailable");
    }
    if (epoch !== this.epoch || this.shuttingDown) throw new CommandError("operation_cancelled");

    try {
      const identity = this.verifyIdentity(api, this.session);
      this.loggedInUid = identity.uid;
      this.displayName = identity.displayName;
      await this.prepareListener(api, epoch, requestId);
    } catch (error) {
      if (error instanceof SessionError) {
        this.session = null;
        await this.status("needs_qr", "The saved Zalo session could not be verified.");
        throw new CommandError(error.code);
      }
      throw error;
    }
  }

  verifyIdentity(api, session) {
    const context = api?.listener?.ctx;
    const uidValue = context?.uid ?? api?.uid ?? session?.uid;
    const uid = uidValue === undefined || uidValue === null ? "" : String(uidValue);
    if (!uid) throw new SessionError("session_invalid");
    if (this.expectedUid !== null && uid !== this.expectedUid) throw new SessionError("uid_mismatch");
    const displayNameValue = context?.loginInfo?.displayName
      ?? context?.loginInfo?.zalo_name
      ?? context?.loginInfo?.name
      ?? session?.displayName
      ?? this.displayName;
    return {
      uid,
      displayName: displayNameValue === undefined || displayNameValue === null ? uid : String(displayNameValue),
    };
  }

  async startQr(command) {
    const requestId = requestIdOf(command);
    if (this.listener) throw new CommandError("already_logged_in");
    if (this.qr?.running) throw new CommandError("qr_in_progress");
    if (this.qr) this.cancelQrInternal();

    const epoch = this.beginOperation();
    this.resetDirectory();
    this.session = null;
    this.loggedInUid = null;
    this.displayName = null;
    this.reconnectAttempt = 0;
    const qr = {
      epoch,
      requestId,
      running: true,
      actions: null,
      scannedName: null,
      savePromise: null,
      saveResolve: null,
      saveReject: null,
      saveRequestId: null,
      declined: false,
    };
    this.qr = qr;
    await this.status("qr_pending", "Waiting for Zalo QR login.");

    try {
      const api = await this.zalo.loginQR({}, (event) => {
        void this.handleQrEvent(qr, event).catch(() => this.failQr(qr));
      });
      if (!qr.running || epoch !== this.epoch || this.shuttingDown) throw new CommandError("qr_cancelled");
      if (qr.savePromise) await qr.savePromise;
      if (!qr.running || epoch !== this.epoch || this.shuttingDown) throw new CommandError("qr_cancelled");
      const identity = this.verifyIdentity(api, { displayName: qr.scannedName });
      this.loggedInUid = identity.uid;
      this.displayName = identity.displayName;
      await this.prepareListener(api, epoch, requestId);
      qr.running = false;
    } catch (error) {
      qr.running = false;
      if (epoch !== this.epoch || this.shuttingDown) throw new CommandError("operation_cancelled");
      if (qr.declined) {
        await this.status("needs_qr", "QR login was declined.");
        throw new CommandError("qr_declined");
      }
      if (error instanceof SessionError) {
        await this.status("needs_qr", "The logged-in Zalo account could not be verified.");
        throw new CommandError(error.code);
      }
      if (error instanceof CommandError && error.code === "qr_cancelled") throw error;
      await this.status("needs_qr", "QR login is unavailable.");
      throw new CommandError("qr_unavailable");
    }
  }

  async handleQrEvent(qr, event) {
    if (!qr.running || this.qr !== qr) return;
    qr.actions = event?.actions ?? qr.actions;
    const name = eventName(event);
    if (name === "generated") {
      const image = await qrImage(event?.data);
      await this.emit({ type: "qr.update", state: "generated", image });
      return;
    }
    if (name === "scanned") {
      qr.scannedName = typeof event?.data?.display_name === "string" ? event.data.display_name : null;
      await this.emit({ type: "qr.update", state: "scanned" });
      return;
    }
    if (name === "expired") {
      await this.emit({ type: "qr.update", state: "expired" });
      return;
    }
    if (name === "declined") {
      qr.declined = true;
      await this.emit({ type: "qr.update", state: "expired" });
      return;
    }
    if (name === "login") {
      if (qr.savePromise) return;
      qr.saveRequestId = randomUUID();
      qr.savePromise = new Promise((resolve, reject) => {
        qr.saveResolve = resolve;
        qr.saveReject = reject;
      });
      qr.savePromise.catch(() => {});
      await this.emit({ type: "session.save_request", requestId: qr.saveRequestId, session: event?.data });
      return;
    }
    this.onDiagnostic("qr_event_ignored");
  }

  failQr(qr) {
    if (!qr?.running) return;
    qr.running = false;
    try {
      qr.actions?.abort?.();
    } catch {
      this.onDiagnostic("qr_abort_failed");
    }
    this.onDiagnostic("qr_event_failed");
  }

  cancelQrInternal() {
    const qr = this.qr;
    if (!qr) return;
    qr.running = false;
    try {
      qr.actions?.abort?.();
    } catch {
      this.onDiagnostic("qr_abort_failed");
    }
    qr.saveReject?.(new CommandError("qr_cancelled"));
  }

  async cancelQr(command) {
    requestIdOf(command);
    if (!this.qr?.running) return;
    this.epoch += 1;
    this.cancelQrInternal();
    await this.status("needs_qr", "QR login was cancelled.");
  }

  async sessionSaved(command) {
    const requestId = requestIdOf(command);
    const qr = this.qr;
    if (!qr?.savePromise || qr.saveRequestId !== requestId || !qr.saveResolve) {
      throw new CommandError("save_not_pending");
    }
    const resolve = qr.saveResolve;
    qr.saveResolve = null;
    qr.saveReject = null;
    resolve();
  }

  async beginCapture(command) {
    requestIdOf(command);
    if (!Number.isSafeInteger(command.captureStartedAtMs)
      || command.captureStartedAtMs < 0
      || (command.lastDisconnectedAtMs !== null && !Number.isSafeInteger(command.lastDisconnectedAtMs))
      || typeof command.isFirstCapture !== "boolean") {
      throw new CommandError("invalid_request");
    }
    this.capture = {
      captureStartedAtMs: command.captureStartedAtMs,
      lastDisconnectedAtMs: command.lastDisconnectedAtMs,
      isFirstCapture: command.isFirstCapture,
      firstPending: command.isFirstCapture,
    };
    if (this.listener) {
      this.activeGeneration.cutoffMs = command.isFirstCapture
        ? command.captureStartedAtMs - 5_000
        : disconnectionCutoff(command.lastDisconnectedAtMs);
    }
    const pending = this.pendingStart;
    if (pending && pending.epoch === this.epoch) {
      this.pendingStart = null;
      await this.startListener(pending.api, pending.epoch, pending.requestId);
    }
  }

  async prepareListener(api, epoch, requestId) {
    this.pendingStart = { api, epoch, requestId };
    await this.emit({
      type: "account.ready",
      ...(requestId === undefined ? {} : { requestId }),
      zaloUid: this.loggedInUid,
      displayName: this.displayName,
    });
    if (this.capture && this.pendingStart?.epoch === epoch) {
      this.pendingStart = null;
      await this.startListener(api, epoch, requestId);
    }
  }

  cutoffForGeneration() {
    if (this.capture?.firstPending) {
      this.capture.firstPending = false;
      return this.capture.captureStartedAtMs - 5_000;
    }
    return disconnectionCutoff(this.lastDisconnectedAtMs ?? this.capture?.lastDisconnectedAtMs);
  }

  async startListener(api, epoch, requestId) {
    const listener = api?.listener;
    if (!listener || typeof listener.start !== "function" || typeof listener.stop !== "function") {
      throw new SessionError("session_invalid");
    }
    const generation = {
      connectionId: randomUUID(),
      epoch,
      seq: 0,
      cutoffMs: this.cutoffForGeneration(),
      listener,
      api,
    };
    this.activeGeneration = generation;
    this.listener = listener;
    listener.on("message", (message) => {
      void this.handleMessage(generation, message);
    });
    listener.on("undo", (undo) => {
      void this.handleUndo(generation, undo);
    });
    listener.on("reaction", (reaction) => {
      void this.handleReaction(generation, reaction);
    });
    listener.on("group_event", (event) => {
      void this.handleGroupEvent(generation, event);
    });
    listener.on("connected", () => {
      if (!this.isCurrent(generation)) return;
      this.reconnectAttempt = 0;
      void this.status("listening", "Listening for incoming Zalo messages.").catch(() => this.onDiagnostic("status_failed"));
      void this.syncDirectoryMetadata(api, generation);
    });
    listener.on("error", () => {
      if (!this.isCurrent(generation)) return;
      this.onDiagnostic("listener_error");
      this.lastDisconnectedAtMs = this.now();
      this.dropListener(generation);
      this.scheduleReconnect(epoch);
    });
    listener.on("disconnected", () => {
      this.disconnectListener(generation);
    });
    listener.on("closed", () => {
      this.disconnectListener(generation);
    });

    await this.status("connecting", "Starting the Zalo listener.");
    if (!this.isCurrent(generation)) throw new CommandError("operation_cancelled");
    try {
      listener.start({ retryOnClose: false });
    } catch (error) {
      this.dropListener(generation);
      if (isSessionInvalid(error)) throw new SessionError("session_invalid");
      this.scheduleReconnect(epoch);
      throw new CommandError("login_unavailable");
    }
  }

  isCurrent(generation) {
    return !this.stopped
      && !this.shuttingDown
      && generation.epoch === this.epoch
      && this.listener === generation.listener
      && this.activeGeneration === generation;
  }

  dropListener(generation) {
    if (this.listener !== generation.listener) return;
    this.listener = null;
    try {
      generation.listener.stop();
    } catch {
      this.onDiagnostic("listener_stop_failed");
    }
  }

  disconnectListener(generation) {
    if (!this.isCurrent(generation)) return;
    this.lastDisconnectedAtMs = this.now();
    this.dropListener(generation);
    void this.status("reconnecting", "The Zalo listener disconnected.").catch(() => this.onDiagnostic("status_failed"));
    this.scheduleReconnect(generation.epoch);
  }

  scheduleReconnect(epoch) {
    if (this.stopped || this.shuttingDown || epoch !== this.epoch || !this.session || this.listener || this.reconnectTimer !== null) return;
    const delay = reconnectDelayMs(this.reconnectAttempt, this.random);
    this.reconnectAttempt += 1;
    this.reconnectTimer = this.setTimer(() => {
      this.reconnectTimer = null;
      void this.reconnect(epoch);
    }, delay);
    this.reconnectTimer.unref?.();
  }

  async reconnect(epoch) {
    if (this.stopped || this.shuttingDown || epoch !== this.epoch || !this.session || this.listener) return;
    let api;
    try {
      api = await this.zalo.login(this.session);
      if (epoch !== this.epoch || this.shuttingDown) return;
      const identity = this.verifyIdentity(api, this.session);
      this.loggedInUid = identity.uid;
      this.displayName = identity.displayName;
      await this.startListener(api, epoch);
    } catch (error) {
      if (epoch !== this.epoch || this.shuttingDown) return;
      if (isSessionInvalid(error)) {
        this.session = null;
        await this.status("needs_qr", "The saved Zalo session is no longer valid.").catch(() => this.onDiagnostic("status_failed"));
        return;
      }
      await this.status("reconnecting", "Waiting to reconnect to Zalo.").catch(() => this.onDiagnostic("status_failed"));
      this.scheduleReconnect(epoch);
    }
  }

  resetDirectory() {
    this.groupCache.clear();
    this.userCache.clear();
    this.knownThreads.clear();
    this.pendingGroupLookups.clear();
    this.pendingUserLookups.clear();
    this.failedLookupUntil.clear();
    this.metadataCooldownUntil = 0;
    this.backfillJob = null;
  }

  rememberThread(threadId, threadKind, info = null) {
    if (!threadId || (threadKind !== "user" && threadKind !== "group")) return;
    const existing = this.knownThreads.get(threadId);
    this.knownThreads.set(threadId, { ...(existing || {}), ...(info || {}), kind: threadKind });
    if (this.knownThreads.size > 5_000) {
      const oldest = this.knownThreads.keys().next().value;
      if (oldest !== undefined) this.knownThreads.delete(oldest);
    }
  }

  isKnownThread(threadId, threadKind) {
    const known = this.knownThreads.get(threadId);
    if (known) return known.kind === threadKind;
    if (threadKind === "group") return this.groupCache.has(threadId);
    return this.userCache.has(threadId);
  }

  setCachedGroup(groupId, info) {
    if (!groupId || !info) return;
    this.rememberThread(groupId, "group", info);
    if (this.groupCache.size >= 500 && !this.groupCache.has(groupId)) {
      const oldestKey = this.groupCache.keys().next().value;
      if (oldestKey !== undefined) this.groupCache.delete(oldestKey);
    }
    this.groupCache.set(groupId, info);
  }

  setCachedUser(userId, info) {
    if (!userId || !info) return;
    if (this.userCache.size >= 2000 && !this.userCache.has(userId)) {
      const oldestKey = this.userCache.keys().next().value;
      if (oldestKey !== undefined) this.userCache.delete(oldestKey);
    }
    const existing = this.userCache.get(userId);
    this.userCache.set(userId, {
      name: info.name || existing?.name || "",
      avatar: info.avatar || existing?.avatar || "",
      updatedAt: this.now(),
    });
  }

  extractGroupEntry(groupId, info) {
    if (!isObject(info)) return null;
    const name = typeof info.name === "string" ? info.name.trim() : "";
    const avatar = typeof info.fullAvt === "string" && info.fullAvt
      ? info.fullAvt
      : (typeof info.avt === "string" ? info.avt : "");
    const rawMems = Array.isArray(info.currentMems) ? info.currentMems : [];
    const memberAvatars = [];
    for (const mem of rawMems) {
      if (!isObject(mem)) continue;
      const uid = mem.id !== undefined && mem.id !== null ? String(mem.id) : "";
      const memName = typeof mem.dName === "string" && mem.dName
        ? mem.dName
        : (typeof mem.zaloName === "string" ? mem.zaloName : "");
      const memAvatar = typeof mem.avatar === "string" && mem.avatar
        ? mem.avatar
        : (typeof mem.avatar_25 === "string" ? mem.avatar_25 : "");
      if (uid && (memName || memAvatar)) {
        this.setCachedUser(uid, { name: memName, avatar: memAvatar });
      }
      if (memAvatar && memberAvatars.length < 4 && !memberAvatars.includes(memAvatar)) {
        memberAvatars.push(memAvatar);
      }
    }
    const adminSet = new Set();
    if (info.creatorId !== undefined && info.creatorId !== null && String(info.creatorId)) {
      adminSet.add(String(info.creatorId));
    }
    if (Array.isArray(info.adminIds)) {
      for (const id of info.adminIds) {
        if (id !== undefined && id !== null && String(id)) adminSet.add(String(id));
      }
    }
    const memberCount = Number(info.totalMember || info.memberIds?.length || rawMems.length || 0);
    return {
      threadId: String(groupId),
      name,
      avatar,
      memberCount: Number.isFinite(memberCount) ? memberCount : 0,
      memberAvatars,
      adminIds: [...adminSet],
      updatedAt: this.now(),
    };
  }

  async emitMetadataUpdate({ accountAvatar = "", users = [], conversations = [] } = {}) {
    if (!accountAvatar && users.length === 0 && conversations.length === 0) return;
    try {
      await this.emit({
        type: "metadata.update",
        ...(accountAvatar ? { accountAvatar } : {}),
        ...(users.length > 0 ? { users } : {}),
        ...(conversations.length > 0 ? { conversations } : {}),
      });
    } catch {
      this.onDiagnostic("metadata_emit_failed");
    }
  }

  async waitMs(ms) {
    await new Promise((resolve) => {
      const timer = this.setTimer(resolve, ms);
      timer?.unref?.();
    });
  }

  async raceTimeout(promise, ms, fallback) {
    let timer;
    try {
      return await Promise.race([
        promise,
        new Promise((resolve) => {
          timer = this.setTimer(() => resolve(typeof fallback === "function" ? fallback() : fallback), ms);
          timer?.unref?.();
        }),
      ]);
    } finally {
      if (timer !== undefined) this.clearTimer(timer);
    }
  }

  setFailedLookupUntil(key, until) {
    if (this.failedLookupUntil.size >= 2000 && !this.failedLookupUntil.has(key)) {
      const oldestKey = this.failedLookupUntil.keys().next().value;
      if (oldestKey !== undefined) this.failedLookupUntil.delete(oldestKey);
    }
    this.failedLookupUntil.set(key, until);
  }

  async syncDirectoryMetadata(api, generation) {
    if (!api || !this.isCurrent(generation)) return;
    try {
      if (typeof api.fetchAccountInfo === "function") {
        try {
          const res = await api.fetchAccountInfo();
          if (!this.isCurrent(generation)) return;
          const profile = res?.profile || res?.data?.profile || res?.data || res;
          const avatar = typeof profile?.avatar === "string" ? profile.avatar : "";
          if (avatar) {
            if (this.loggedInUid) {
              this.setCachedUser(this.loggedInUid, { name: this.displayName || "", avatar });
            }
            await this.emitMetadataUpdate({ accountAvatar: avatar });
          }
        } catch {
          this.onDiagnostic("account_info_failed");
        }
      }

      if (typeof api.getAllFriends === "function") {
        try {
          const friends = await api.getAllFriends();
          if (!this.isCurrent(generation)) return;
          if (Array.isArray(friends) && friends.length > 0) {
            const users = [];
            const conversations = [];
            for (const friend of friends) {
              if (!isObject(friend)) continue;
              const uid = String(friend.userId || friend.uid || friend.id || "");
              if (!uid) continue;
              const name = String(friend.displayName || friend.zaloName || friend.name || "").trim();
              const avatar = String(friend.avatar || friend.avatarUrl || "").trim();
              this.rememberThread(uid, "user", { name, avatar });
              if (!name && !avatar) continue;
              this.setCachedUser(uid, { name, avatar });
              users.push({ userId: uid, displayName: name, avatarUrl: avatar });
              conversations.push({ threadId: uid, kind: "user", name, avatarUrl: avatar });
            }
            for (let idx = 0; idx < users.length; idx += 100) {
              if (!this.isCurrent(generation)) return;
              await this.emitMetadataUpdate({
                users: users.slice(idx, idx + 100),
                conversations: conversations.slice(idx, idx + 100),
              });
            }
          }
        } catch {
          this.onDiagnostic("friends_sync_failed");
        }
      }

      if (typeof api.getAllGroups === "function") {
        try {
          const groupsRes = await api.getAllGroups();
          if (!this.isCurrent(generation)) return;
          const groupMap = isObject(groupsRes?.gridVerMap) ? groupsRes.gridVerMap : (isObject(groupsRes) ? groupsRes : {});
          const groupIds = Object.keys(groupMap).filter(Boolean);
          for (const groupId of groupIds) this.rememberThread(groupId, "group");
          if (groupIds.length > 0 && typeof api.getGroupInfo === "function") {
            for (let idx = 0; idx < groupIds.length; idx += 20) {
              if (!this.isCurrent(generation)) return;
              const batch = groupIds.slice(idx, idx + 20);
              try {
                const infoRes = await api.getGroupInfo(batch);
                if (!this.isCurrent(generation)) return;
                const gridInfoMap = isObject(infoRes?.gridInfoMap) ? infoRes.gridInfoMap : {};
                const conversations = [];
                const users = [];
                const seenUids = new Set();
                for (const gid of batch) {
                  const rawInfo = gridInfoMap[gid];
                  const entry = this.extractGroupEntry(gid, rawInfo);
                  if (!entry) continue;
                  this.setCachedGroup(gid, entry);
                  conversations.push({
                    threadId: gid,
                    kind: "group",
                    name: entry.name,
                    avatarUrl: entry.avatar,
                    memberCount: entry.memberCount,
                    memberAvatars: entry.memberAvatars,
                    adminIds: entry.adminIds,
                  });
                  const rawMems = Array.isArray(rawInfo?.currentMems) ? rawInfo.currentMems : [];
                  for (const mem of rawMems) {
                    if (!isObject(mem) || mem.id === undefined || mem.id === null) continue;
                    const uid = String(mem.id);
                    if (seenUids.has(uid)) continue;
                    seenUids.add(uid);
                    const cachedMem = this.userCache.get(uid);
                    if (cachedMem && (cachedMem.name || cachedMem.avatar)) {
                      users.push({ userId: uid, displayName: cachedMem.name, avatarUrl: cachedMem.avatar });
                    }
                  }
                }
                if (conversations.length > 0 || users.length > 0) {
                  await this.emitMetadataUpdate({ conversations, users: users.slice(0, 200) });
                }
              } catch {
                this.onDiagnostic("group_batch_sync_failed");
              }
              if (idx + 20 < groupIds.length) {
                await this.waitMs(350);
              }
            }
          }
        } catch {
          this.onDiagnostic("groups_sync_failed");
        }
      }
    } catch {
      this.onDiagnostic("metadata_sync_failed");
    }
  }

  async resolveGroupInfo(api, generation, groupId) {
    if (!groupId || !api || typeof api.getGroupInfo !== "function" || !this.isCurrent(generation)) return null;
    const cached = this.groupCache.get(groupId);
    if (cached && this.now() - cached.updatedAt < 10 * 60_000) return cached;
    const failedUntil = this.failedLookupUntil.get(`g:${groupId}`) || 0;
    if (this.now() < failedUntil) return cached || null;
    if (this.pendingGroupLookups.has(groupId)) return this.pendingGroupLookups.get(groupId);

    const promise = (async () => {
      try {
        const res = await api.getGroupInfo(groupId);
        if (!this.isCurrent(generation)) return null;
        const info = res?.gridInfoMap?.[groupId];
        const entry = this.extractGroupEntry(groupId, info);
        if (!entry) {
          this.setFailedLookupUntil(`g:${groupId}`, this.now() + 10 * 60_000);
          return null;
        }
        this.setCachedGroup(groupId, entry);
        const users = [];
        const rawMems = Array.isArray(info?.currentMems) ? info.currentMems : [];
        for (const mem of rawMems) {
          if (!isObject(mem) || mem.id === undefined || mem.id === null) continue;
          const uid = String(mem.id);
          const cachedMem = this.userCache.get(uid);
          if (cachedMem && (cachedMem.name || cachedMem.avatar)) {
            users.push({ userId: uid, displayName: cachedMem.name, avatarUrl: cachedMem.avatar });
          }
        }
        await this.emitMetadataUpdate({
          users: users.slice(0, 100),
          conversations: [{
            threadId: groupId,
            kind: "group",
            name: entry.name,
            avatarUrl: entry.avatar,
            memberCount: entry.memberCount,
            memberAvatars: entry.memberAvatars,
            adminIds: entry.adminIds,
          }],
        });
        return entry;
      } catch {
        this.setFailedLookupUntil(`g:${groupId}`, this.now() + 10 * 60_000);
        return null;
      } finally {
        this.pendingGroupLookups.delete(groupId);
      }
    })();
    this.pendingGroupLookups.set(groupId, promise);
    return promise;
  }

  async resolveUserInfo(api, generation, userId, threadId = null) {
    if (!userId || !api || typeof api.getUserInfo !== "function" || !this.isCurrent(generation)) return null;
    const cached = this.userCache.get(userId);
    if (cached && cached.avatar && this.now() - cached.updatedAt < 30 * 60_000) return cached;
    const failedUntil = this.failedLookupUntil.get(`u:${userId}`) || 0;
    if (this.now() < failedUntil) return cached || null;
    if (this.pendingUserLookups.has(userId)) return this.pendingUserLookups.get(userId);

    const now = this.now();
    const slot = Math.max(now, this.metadataCooldownUntil);
    this.metadataCooldownUntil = slot + 500;
    const promise = (async () => {
      try {
        if (slot > now) await this.waitMs(slot - now);
        if (!this.isCurrent(generation)) return null;
        const res = await api.getUserInfo(userId);
        if (!this.isCurrent(generation)) return null;
        const profile = res?.changed_profiles?.[userId] || res?.changed_profiles?.[`${userId}_0`];
        const name = typeof profile?.displayName === "string" && profile.displayName
          ? profile.displayName
          : (typeof profile?.zaloName === "string" ? profile.zaloName : "");
        const avatar = typeof profile?.avatar === "string" ? profile.avatar : "";
        if (!name && !avatar) {
          this.setFailedLookupUntil(`u:${userId}`, this.now() + 10 * 60_000);
          return null;
        }
        this.setCachedUser(userId, { name, avatar });
        if (threadId && threadId === userId) this.rememberThread(userId, "user", { name, avatar });
        const conversations = [];
        if (threadId && threadId === userId) {
          conversations.push({ threadId: userId, kind: "user", name, avatarUrl: avatar });
        }
        await this.emitMetadataUpdate({
          users: [{ userId, displayName: name, avatarUrl: avatar }],
          conversations,
        });
        return this.userCache.get(userId);
      } catch {
        this.setFailedLookupUntil(`u:${userId}`, this.now() + 10 * 60_000);
        return null;
      } finally {
        this.pendingUserLookups.delete(userId);
      }
    })();
    this.pendingUserLookups.set(userId, promise);
    return promise;
  }

  async validateAttachment(item, index) {
    if (!isObject(item)
      || !["image", "video", "file"].includes(item.kind)
      || typeof item.path !== "string"
      || !item.path
      || item.path.length > 4096
      || item.path.includes("\0")
      || /^[a-z][a-z0-9+.-]*:\/\//i.test(item.path)
      || /^file:/i.test(item.path)
      || !isAbsolute(item.path)) {
      throw new CommandError("invalid_attachment");
    }
    if (item.originalName !== undefined
      && (typeof item.originalName !== "string"
        || !item.originalName
        || item.originalName.length > 255
        || item.originalName === "."
        || item.originalName === ".."
        || /[\\/\u0000-\u001f\u007f]/.test(item.originalName))) {
      throw new CommandError("invalid_attachment");
    }
    if (item.sha256 !== undefined
      && (typeof item.sha256 !== "string" || !/^[0-9a-f]{64}$/i.test(item.sha256))) {
      throw new CommandError("invalid_attachment");
    }
    if (item.declaredMime !== undefined
      && (typeof item.declaredMime !== "string"
        || item.declaredMime.length > 255
        || !/^[a-z0-9!#$&^_.+-]+\/[a-z0-9!#$&^_.+-]+$/i.test(item.declaredMime))) {
      throw new CommandError("invalid_attachment");
    }
    let declaredSize = null;
    if (item.declaredSize !== undefined) {
      declaredSize = numericId(item.declaredSize);
      if (declaredSize === null) throw new CommandError("invalid_attachment");
      declaredSize = Number(declaredSize);
      if (!Number.isSafeInteger(declaredSize) || declaredSize < 0) throw new CommandError("invalid_attachment");
    }

    let roots;
    let filePath;
    let info;
    try {
      roots = await Promise.all(this.attachmentRoots.map((root) => realpath(root)));
      filePath = await realpath(resolve(item.path));
      info = await stat(filePath);
    } catch {
      throw new CommandError("invalid_attachment");
    }
    const root = roots.find((candidate) => pathIsWithin(candidate, filePath));
    if (!root || !info.isFile() || info.size <= 0) throw new CommandError("invalid_attachment");
    if (info.size > MAX_OUTBOUND_ATTACHMENT_BYTES) throw new CommandError("attachment_too_large");
    if (declaredSize !== null && declaredSize !== info.size) throw new CommandError("invalid_attachment");
    const digest = await sha256File(filePath);
    if (item.sha256 !== undefined && digest.toLowerCase() !== item.sha256.toLowerCase()) {
      throw new CommandError("invalid_attachment");
    }

    const extension = extname(filePath).toLowerCase();
    if (!extension) throw new CommandError("invalid_attachment");
    const detectedKind = IMAGE_EXTENSIONS.has(extension) ? "image" : (extension === ".mp4" ? "video" : "file");
    if (detectedKind !== item.kind) throw new CommandError("invalid_attachment");
    let imageMetadata = null;
    if (item.kind === "image") {
      imageMetadata = await readImageMetadata(filePath);
      if (!imageMetadata || imageMetadata.size !== info.size) throw new CommandError("invalid_attachment");
    }

    return {
      kind: item.kind,
      path: filePath.replace(/\\/g, "/"),
      extension,
      originalName: item.originalName ?? basename(filePath),
      declaredMime: item.declaredMime ?? MIME_BY_EXTENSION.get(extension) ?? "application/octet-stream",
      declaredSize: info.size,
      sha256: digest,
      localRelativePath: relative(dirname(root), filePath).split(sep).join("/"),
      metadata: imageMetadata ? { width: imageMetadata.width, height: imageMetadata.height } : {},
      index,
    };
  }

  async callWithTimeout(promise, timeoutMs, code) {
    let timer;
    try {
      return await Promise.race([
        promise,
        new Promise((resolvePromise, rejectPromise) => {
          timer = this.setTimer(() => rejectPromise(new CommandError(code)), timeoutMs);
          timer?.unref?.();
        }),
      ]);
    } finally {
      if (timer !== undefined) this.clearTimer(timer);
    }
  }

  async sendApi(generation, method, args, timeoutMs, log = null) {
    if (!this.isCurrent(generation)) throw new CommandError("operation_cancelled");
    if (typeof generation.api?.[method] !== "function") throw new CommandError("session_required");
    try {
      return await this.callWithTimeout(
        Promise.resolve().then(() => generation.api[method](...args)),
        timeoutMs,
        "send_timeout",
      );
    } catch (error) {
      if (error instanceof CommandError) throw error;
      const detail = safeSendError(error);
      this.onDiagnostic(Number.isSafeInteger(error?.code) ? `outbound_send_failed_${error.code}` : "outbound_send_failed");
      if (typeof log === "function") log("sendApi-error", JSON.stringify({ method, detail, error: error?.message }));
      throw new CommandError("send_failed", detail ? `Zalo could not send the message: ${detail}` : undefined);
    }
  }

  outboundMediaItem(attachment) {
    return {
      kind: attachment.kind,
      scope: "message",
      ordinal: attachment.index,
      candidates: [],
      originalName: attachment.originalName,
      declaredMime: attachment.declaredMime,
      declaredSize: attachment.declaredSize,
      sha256: attachment.sha256,
      localRelativePath: attachment.localRelativePath,
      metadata: attachment.metadata,
    };
  }

  async archiveSentResponse(generation, command, normalizedRequest, response, { attachment = false, sticker = null } = {}) {
    const parts = sendResponseParts(response, attachment);
    const orderedAttachments = sticker
      ? []
      : [...normalizedRequest.attachments].sort((left, right) => Number(left.extension === ".gif") - Number(right.extension === ".gif"));
    const messageIds = [];
    for (let index = 0; index < parts.length; index += 1) {
      const part = parts[index];
      const messageId = responseId(part);
      if (!messageId) continue;
      const item = attachment ? orderedAttachments[index] : null;
      if (attachment && !item) continue;
      const includeText = !attachment || (normalizedRequest.attachments.length === 1 && normalizedRequest.combinedCaption);
      const media = sticker
        ? [{
          kind: "sticker",
          scope: "message",
          ordinal: 0,
          candidates: [`https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?eid=${encodeURIComponent(String(sticker.id))}&cid=${encodeURIComponent(String(sticker.cateId))}`],
          originalName: null,
          declaredMime: "image/webp",
          declaredSize: null,
          metadata: { id: String(sticker.id), cateId: String(sticker.cateId), type: sticker.type },
        }]
        : (item ? [this.outboundMediaItem(item)] : []);
      const senderName = this.displayName || this.loggedInUid || "";
      const selfProfile = this.userCache.get(this.loggedInUid);
      const occurredAtMs = this.now();
      const normalized = {
        messageId,
        cliMsgId: responseClientId(part),
        threadId: command.threadId,
        threadKind: command.threadKind,
        senderId: this.loggedInUid,
        senderName,
        displayName: senderName,
        ...(selfProfile?.avatar ? { senderAvatar: selfProfile.avatar } : {}),
        isSelf: true,
        serverTsMs: occurredAtMs,
        kind: sticker ? "sticker" : (item?.kind ?? "text"),
        text: includeText ? command.text : "",
        quote: includeText ? normalizedRequest.quote?.normalized ?? null : null,
        mentions: includeText ? normalizedRequest.mentions : [],
        media,
        origin: "outbound",
        deliveryStatus: "sent",
        clientRequestId: command.requestId,
      };
      await this.archiveMessage(
        generation,
        "message",
        normalized,
        safeRaw({ command, response: part }),
        occurredAtMs,
        "outbound",
      );
      messageIds.push(messageId);
    }
    return messageIds;
  }

  async sendOutbound(command) {
    const requestId = requestIdOf(command);
    if (command.accountId !== this.accountId
      || !validId(command.threadId)
      || (command.threadKind !== "user" && command.threadKind !== "group")) {
      throw new CommandError("invalid_request");
    }
    const text = command.text === undefined ? "" : command.text;
    if (typeof text !== "string" || text.length > MAX_OUTBOUND_TEXT_LENGTH) throw new CommandError("invalid_request");
    const mentions = normalizeMentions(command.mentions, command.threadKind, text);
    const hasSticker = command.sticker !== undefined && command.sticker !== null;
    const customSticker = command.customSticker === undefined || command.customSticker === null
      ? null
      : command.customSticker;
    const hasAttachments = command.attachments !== undefined;
    if (hasAttachments && !Array.isArray(command.attachments)) throw new CommandError("invalid_request");
    const attachmentCount = hasAttachments ? command.attachments.length : 0;
    if (attachmentCount > MAX_OUTBOUND_ATTACHMENTS) throw new CommandError("attachment_too_large");
    if ((hasSticker && (text || mentions.length > 0 || command.quote || attachmentCount > 0))
      || (!text && attachmentCount === 0 && !hasSticker && !customSticker)
      || (command.quote && !text)
      || (customSticker && (hasSticker || attachmentCount > 0 || text || mentions.length > 0 || command.quote))) {
      throw new CommandError("invalid_request");
    }
    const sticker = hasSticker ? normalizeSticker(command.sticker) : null;
    const quote = normalizeOutboundQuote(command.quote, {
      threadId: command.threadId,
      threadKind: command.threadKind,
      now: this.now(),
    });
    const attachments = [];
    let totalSize = 0;
    for (let index = 0; index < (command.attachments?.length ?? 0); index += 1) {
      const attachment = await this.validateAttachment(command.attachments[index], index);
      totalSize += attachment.declaredSize;
      if (totalSize > MAX_OUTBOUND_ATTACHMENT_TOTAL_BYTES) throw new CommandError("attachment_too_large");
      attachments.push(attachment);
    }

    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !this.loggedInUid || !generation.api) {
      throw new CommandError("session_required");
    }
    if (!this.isKnownThread(command.threadId, command.threadKind)) throw new CommandError("unknown_thread");
    const threadType = command.threadKind === "group" ? ThreadType.Group : ThreadType.User;
    const normalizedRequest = { attachments, mentions, quote, combinedCaption: false };
    const messageIds = [];

    if (customSticker) {
      if (!isObject(customSticker)
        || typeof customSticker.animationPath !== "string"
        || typeof customSticker.thumbPath !== "string") {
        throw new CommandError("invalid_request");
      }
      const animation = await this.validateAttachment({ path: customSticker.animationPath, kind: "image" }, 0);
      const thumb = await this.validateAttachment({ path: customSticker.thumbPath, kind: "image" }, 1);
      if (!installCustomStickerSender(generation.api) || typeof generation.api.sendCustomSticker !== "function") {
        throw new CommandError("send_failed");
      }
      const requestedWidth = Number(customSticker.width);
      const requestedHeight = Number(customSticker.height);
      const width = Number.isSafeInteger(requestedWidth) && requestedWidth > 0
        ? requestedWidth
        : Number(animation.metadata?.width);
      const height = Number.isSafeInteger(requestedHeight) && requestedHeight > 0
        ? requestedHeight
        : Number(animation.metadata?.height);
      if (!Number.isSafeInteger(width) || width <= 0 || !Number.isSafeInteger(height) || height <= 0) {
        throw new CommandError("invalid_request");
      }
      let uploaded;
      try {
        uploaded = await this.callWithTimeout(
          Promise.resolve().then(() => generation.api.uploadAttachment(
            [thumb.path, animation.path],
            command.threadId,
            threadType,
          )),
          this.uploadTimeoutMs,
          "send_timeout",
        );
      } catch (error) {
        if (error instanceof CommandError) throw error;
        throw new CommandError("send_failed", safeSendError(error));
      }
      const [thumbResult, animationResult] = Array.isArray(uploaded) ? uploaded : [];
      this.onDiagnostic("custom_sticker_upload_result", JSON.stringify({ thumbResult, animationResult }));
      if (!thumbResult?.normalUrl || !animationResult?.normalUrl) {
        throw new CommandError("send_failed", "Zalo không trả URL ảnh để gửi sticker.");
      }
      const response = await this.rateLimiter.schedule(async () => {
        const result = await this.sendApi(
          generation,
          "sendCustomSticker",
          [{
            threadId: command.threadId,
            threadType,
            animationUrl: String(animationResult.normalUrl),
            thumbUrl: String(thumbResult.normalUrl),
            width,
            height,
          }],
          this.uploadTimeoutMs,
          (name, value) => this.onDiagnostic(name, value),
        );
        const messageId = responseId(result);
        return messageId ? [messageId] : [];
      });
      messageIds.push(...response);
      return { requestId, messageIds };
    }

    if (sticker) {
      const response = await this.rateLimiter.schedule(async () => {
        const result = await this.sendApi(generation, "sendSticker", [sticker, command.threadId, threadType], this.sendTimeoutMs);
        return this.archiveSentResponse(generation, command, normalizedRequest, result, { sticker });
      });
      messageIds.push(...response);
      return { requestId, messageIds };
    }

    const textPayload = { msg: text };
    if (mentions.length > 0) textPayload.mentions = mentions;
    if (quote) textPayload.quote = quote.api;
    const canCombineCaption = attachments.length === 1
      && attachments[0].kind === "image"
      && attachments[0].extension !== ".gif"
      && text.length <= 1000
      && !quote;
    normalizedRequest.combinedCaption = canCombineCaption;

    if (attachments.length === 0) {
      const response = await this.rateLimiter.schedule(async () => {
        const result = await this.sendApi(generation, "sendMessage", [textPayload, command.threadId, threadType], this.sendTimeoutMs);
        return this.archiveSentResponse(generation, command, normalizedRequest, result);
      });
      messageIds.push(...response);
      return { requestId, messageIds };
    }

    if (!canCombineCaption && text) {
      const response = await this.rateLimiter.schedule(async () => {
        const result = await this.sendApi(generation, "sendMessage", [textPayload, command.threadId, threadType], this.sendTimeoutMs);
        return this.archiveSentResponse(generation, command, normalizedRequest, result);
      });
      messageIds.push(...response);
    }

    const attachmentPayload = {
      msg: canCombineCaption ? text : "",
      attachments: attachments.map((attachment) => attachment.path),
    };
    if (canCombineCaption && mentions.length > 0) attachmentPayload.mentions = mentions;
    const response = await this.rateLimiter.schedule(async () => {
      const singleGif = attachments.length === 1 && attachments[0].extension === ".gif";
      if (singleGif && installGifSender(generation.api) && typeof generation.api.sendGifAttachment === "function") {
        const attachment = attachments[0];
        const result = await this.sendApi(
          generation,
          "sendGifAttachment",
          [{
            path: attachment.path,
            threadId: command.threadId,
            threadType,
            width: attachment.metadata.width,
            height: attachment.metadata.height,
            totalSize: attachment.declaredSize,
            msg: canCombineCaption ? text : "",
          }],
          this.uploadTimeoutMs,
        );
        return this.archiveSentResponse(generation, command, normalizedRequest, result, { attachment: true });
      }
      const result = await this.sendApi(
        generation,
        "sendMessage",
        [attachmentPayload, command.threadId, threadType],
        this.uploadTimeoutMs,
      );
      return this.archiveSentResponse(generation, command, normalizedRequest, result, { attachment: true });
    });
    messageIds.push(...response);
    return { requestId, messageIds };
  }

  /**
   * Shared gate for the message-interaction commands: validates the account,
   * thread and presence of the required Zalo API methods.
   */
  interactionContext(command, { methods = [] } = {}) {
    const requestId = requestIdOf(command);
    const threadId = validId(command.threadId) ? command.threadId : null;
    const kind = command.threadKind;
    if (command.accountId !== this.accountId
      || !threadId
      || (kind !== "user" && kind !== "group")) {
      throw new CommandError("invalid_request");
    }
    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api || !this.loggedInUid) {
      throw new CommandError("session_required");
    }
    const api = generation.api;
    if (!methods.every((name) => typeof api[name] === "function")) {
      throw new CommandError("interaction_unavailable");
    }
    if (!this.isKnownThread(threadId, kind)) throw new CommandError("unknown_thread");
    const threadType = kind === "group" ? ThreadType.Group : ThreadType.User;
    return { requestId, threadId, kind, threadType, generation, api };
  }

  async reactMessage(command) {
    const { requestId, threadId, kind, threadType, generation, api } = this.interactionContext(command, {
      methods: ["addReaction"],
    });
    const messageId = opaqueId(command.messageId);
    const cliMsgId = opaqueId(command.cliMsgId) ?? messageId;
    if (!messageId || messageId === "0" || !cliMsgId || cliMsgId === "0") {
      throw new CommandError("invalid_request");
    }
    const hasRemove = command.remove === true;
    const hasIcon = typeof command.icon === "string" && command.icon.length > 0;
    if (!hasRemove && !hasIcon) throw new CommandError("invalid_request");
    if (hasIcon && command.icon.length > 32) throw new CommandError("invalid_request");
    const icon = hasRemove ? REACTIONS_NONE : command.icon;
    try {
      const result = await this.sendApi(generation, "addReaction", [icon, {
        data: { msgId: String(messageId), cliMsgId: String(cliMsgId) },
        threadId,
        type: threadType,
      }], this.sendTimeoutMs);
      const messageIds = Array.isArray(result?.msgIds) ? result.msgIds.map((value) => String(value)) : [];
      await this.emit({
        type: "message.reaction_sent",
        requestId,
        threadId,
        threadKind: kind,
        messageId: String(messageId),
        cliMsgId: String(cliMsgId),
        icon: hasRemove ? "" : icon,
        removed: hasRemove,
        messageIds,
      });
      return { requestId, messageIds };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async undoMessage(command) {
    const { requestId, threadId, kind, threadType, generation } = this.interactionContext(command, {
      methods: ["undo"],
    });
    const messageId = opaqueId(command.messageId);
    const cliMsgId = opaqueId(command.cliMsgId) ?? messageId;
    if (!messageId || messageId === "0" || !cliMsgId || cliMsgId === "0") {
      throw new CommandError("invalid_request");
    }
    try {
      await this.sendApi(generation, "undo", [{ msgId: messageId, cliMsgId }, threadId, threadType], this.sendTimeoutMs);
      await this.emit({
        type: "message.undone",
        requestId,
        threadId,
        threadKind: kind,
        messageId: String(messageId),
        cliMsgId: String(cliMsgId),
        occurredAtMs: this.now(),
      });
      return { requestId };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async deleteMessage(command) {
    const { requestId, threadId, kind, threadType, generation } = this.interactionContext(command, {
      methods: ["deleteMessage"],
    });
    const messageId = opaqueId(command.messageId);
    const cliMsgId = opaqueId(command.cliMsgId) ?? messageId;
    const senderId = opaqueId(command.senderId) ?? (kind === "user" ? threadId : null);
    if (!messageId || messageId === "0" || !cliMsgId || cliMsgId === "0" || !senderId) {
      throw new CommandError("invalid_request");
    }
    try {
      await this.sendApi(generation, "deleteMessage", [{
        data: { msgId: String(messageId), cliMsgId: String(cliMsgId), uidFrom: String(senderId) },
        threadId,
        type: threadType,
      }, true], this.sendTimeoutMs);
      await this.emit({
        type: "message.deleted",
        requestId,
        threadId,
        threadKind: kind,
        messageId: String(messageId),
        cliMsgId: String(cliMsgId),
        onlyMe: true,
      });
      return { requestId };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async forwardMessage(command) {
    const requestId = requestIdOf(command);
    if (command.accountId !== this.accountId) throw new CommandError("invalid_request");
    if (!Array.isArray(command.targets) || command.targets.length === 0 || command.targets.length > 10) {
      throw new CommandError("invalid_request");
    }
    const messageId = opaqueId(command.messageId);
    const cliMsgId = opaqueId(command.cliMsgId);
    const referenceId = messageId && messageId !== "0" ? String(messageId) : null;
    if (!referenceId && !cliMsgId) throw new CommandError("invalid_request");
    const ts = Number.isSafeInteger(Number(command.ts)) && Number(command.ts) > 0 ? Number(command.ts) : this.now();
    const reference = referenceId
      ? { id: referenceId, ts, logSrcType: 1, fwLvl: 1 }
      : undefined;

    const groups = new Map();
    for (const rawTarget of command.targets) {
      if (!isObject(rawTarget)) throw new CommandError("invalid_request");
      const targetId = validId(rawTarget.threadId) ? rawTarget.threadId : null;
      const targetKind = rawTarget.threadKind;
      if (!targetId || (targetKind !== "user" && targetKind !== "group")) {
        throw new CommandError("invalid_request");
      }
      if (!this.isKnownThread(targetId, targetKind)) throw new CommandError("unknown_thread");
      const key = targetKind;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(targetId);
    }

    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api) {
      throw new CommandError("session_required");
    }
    if (typeof generation.api.forwardMessage !== "function") {
      throw new CommandError("interaction_unavailable");
    }
    const fallbackText = typeof command.text === "string" ? command.text.slice(0, MAX_OUTBOUND_TEXT_LENGTH) : "";
    const payload = reference
      ? { message: fallbackText, reference }
      : { message: fallbackText };
    const success = [];
    const fail = [];
    for (const [kind, threadIds] of groups) {
      if (!this.isCurrent(generation)) throw new CommandError("operation_cancelled");
      const threadType = kind === "group" ? ThreadType.Group : ThreadType.User;
      try {
        const result = await this.rateLimiter.schedule(() => this.sendApi(
          generation,
          "forwardMessage",
          [payload, threadIds, threadType],
          this.sendTimeoutMs,
        ));
        const infos = Array.isArray(result?.data?.msgInfos)
          ? result.data.msgInfos
          : (Array.isArray(result?.msgInfos) ? result.msgInfos : []);
        const byTarget = new Map(
          infos
            .filter(isObject)
            .map((item) => [String(item.grid ?? item.toUid ?? item.threadId ?? ""), item]),
        );
        for (const targetId of threadIds) {
          const info = byTarget.get(targetId) ?? {};
          success.push({
            threadId: targetId,
            threadKind: kind,
            messageId: String(info.msgId ?? info.globalMsgId ?? ""),
            cliMsgId: String(info.cliMsgId ?? info.clientId ?? ""),
          });
        }
      } catch (error) {
        if (error instanceof CommandError && error.code === "operation_cancelled") throw error;
        const code = error instanceof CommandError ? error.code : "interaction_failed";
        for (const targetId of threadIds) fail.push({ threadId: targetId, threadKind: kind, code });
      }
    }
    await this.emit({ type: "message.forwarded", requestId, messageId: messageId || null, success, fail });
    return { requestId, success, fail };
  }

  async seenThread(command) {
    const { requestId, threadId, kind, threadType, generation, api } = this.interactionContext(command, {
      methods: ["sendSeenEvent"],
    });
    const rawMessages = Array.isArray(command.messages) ? command.messages : [];
    if (rawMessages.length === 0 || rawMessages.length > 50) throw new CommandError("invalid_request");
    const selfUid = String(this.loggedInUid);
    const messages = [];
    for (const raw of rawMessages) {
      if (!isObject(raw)) throw new CommandError("invalid_request");
      const msgId = opaqueId(raw.messageId ?? raw.msgId);
      const cliMsgId = opaqueId(raw.cliMsgId) ?? msgId;
      const uidFrom = kind === "user"
        ? threadId
        : (opaqueId(raw.senderId ?? raw.uidFrom) ?? selfUid);
      if (!msgId || msgId === "0" || !cliMsgId || cliMsgId === "0") continue;
      const ts = Number.isFinite(Number(raw.ts)) ? Number(raw.ts) : this.now();
      messages.push({
        msgId: String(msgId),
        cliMsgId: String(cliMsgId),
        uidFrom: String(uidFrom),
        idTo: kind === "group" ? threadId : selfUid,
        msgType: typeof raw.msgType === "string" && raw.msgType ? raw.msgType.slice(0, 64) : "webchat",
        st: 0,
        at: 0,
        cmd: 0,
        ts,
      });
    }
    if (messages.length === 0) throw new CommandError("invalid_request");
    try {
      await this.sendApi(generation, "sendSeenEvent", [messages, threadType], this.sendTimeoutMs);
      await this.emit({ type: "thread.seen", requestId, threadId, threadKind: kind, messageIds: messages.map((item) => item.msgId) });
      return { requestId, seen: messages.length };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async typingThread(command) {
    const { requestId, threadId, kind, threadType, generation } = this.interactionContext(command, {
      methods: ["sendTypingEvent"],
    });
    try {
      await this.sendApi(generation, "sendTypingEvent", [threadId, threadType], this.sendTimeoutMs);
      return { requestId };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async pinConversation(command) {
    const { requestId, threadId, kind, threadType, generation } = this.interactionContext(command, {
      methods: ["setPinnedConversations"],
    });
    if (typeof command.pinned !== "boolean") throw new CommandError("invalid_request");
    try {
      await this.sendApi(generation, "setPinnedConversations", [command.pinned, threadId, threadType], this.sendTimeoutMs);
      return { requestId, pinned: command.pinned, threadId, threadKind: kind };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async muteConversation(command) {
    const { requestId, threadId, kind, threadType, generation } = this.interactionContext(command, {
      methods: ["setMute"],
    });
    const muted = command.muted;
    if (typeof muted !== "boolean") throw new CommandError("invalid_request");
    let params;
    if (muted) {
      const duration = command.duration === undefined ? -1 : Number(command.duration);
      if (!Number.isSafeInteger(duration) || duration === 0 || duration < -1) {
        throw new CommandError("invalid_request");
      }
      params = { duration, action: 1 };
    } else {
      params = { action: 3 };
    }
    try {
      await this.sendApi(generation, "setMute", [params, threadId, threadType], this.sendTimeoutMs);
      return { requestId, muted, threadId, threadKind: kind };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async archiveConversation(command) {
    const { requestId, threadId, kind, threadType, generation } = this.interactionContext(command, {
      methods: ["updateArchivedChatList"],
    });
    if (typeof command.archived !== "boolean") throw new CommandError("invalid_request");
    try {
      await this.sendApi(generation, "updateArchivedChatList", [
        command.archived,
        { id: threadId, type: threadType },
      ], this.sendTimeoutMs);
      return { requestId, archived: command.archived, threadId, threadKind: kind };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async markUnread(command) {
    const { requestId, threadId, kind, threadType, generation, api } = this.interactionContext(command, {
      methods: ["addUnreadMark", "removeUnreadMark"],
    });
    if (typeof command.marked !== "boolean") throw new CommandError("invalid_request");
    const method = command.marked ? "addUnreadMark" : "removeUnreadMark";
    try {
      await this.sendApi(generation, method, [threadId, threadType], this.sendTimeoutMs);
      return { requestId, marked: command.marked, threadId, threadKind: kind };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async deleteConversation(command) {
    const { requestId, threadId, kind, threadType, generation } = this.interactionContext(command, {
      methods: ["deleteChat"],
    });
    const last = isObject(command.lastMessage) ? command.lastMessage : {};
    const ownerId = opaqueId(last.ownerId ?? last.senderId);
    const globalMsgId = opaqueId(last.globalMsgId ?? last.messageId);
    const cliMsgId = opaqueId(last.cliMsgId) ?? globalMsgId;
    if (!ownerId || !globalMsgId || globalMsgId === "0" || !cliMsgId) {
      throw new CommandError("invalid_request");
    }
    try {
      await this.sendApi(generation, "deleteChat", [{
        ownerId: String(ownerId),
        cliMsgId: String(cliMsgId),
        globalMsgId: String(globalMsgId),
      }, threadId, threadType], this.sendTimeoutMs);
      await this.emit({ type: "conversation.deleted", requestId, threadId, threadKind: kind });
      return { requestId };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async updateConversationLabels(command) {
    const { requestId, threadId, kind, generation } = this.interactionContext(command, {
      methods: ["getLabels", "updateLabels"],
    });
    if (!Array.isArray(command.labelIds)) throw new CommandError("invalid_request");
    const selected = new Set(command.labelIds.map((value) => String(value)));
    try {
      const current = await this.sendApi(generation, "getLabels", [], this.sendTimeoutMs);
      const labelData = (Array.isArray(current?.labelData) ? current.labelData : [])
        .filter(isObject)
        .map((label) => {
          const conversations = new Set((Array.isArray(label.conversations) ? label.conversations : []).map(String));
          if (selected.has(String(label.id))) conversations.add(threadId);
          else conversations.delete(threadId);
          return { ...label, conversations: [...conversations] };
        });
      const version = Number(current?.version) || 0;
      await this.sendApi(generation, "updateLabels", [{ labelData, version }], this.sendTimeoutMs);
      await this.emit({
        type: "conversation.labels_updated",
        requestId,
        threadId,
        threadKind: kind,
        labelIds: [...selected],
      });
      return { requestId };
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("interaction_failed", safeSendError(error));
    }
  }

  async conversationState(command) {
    const requestId = requestIdOf(command);
    if (command.accountId !== this.accountId) throw new CommandError("invalid_request");
    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api) throw new CommandError("session_required");
    const api = generation.api;
    const methods = [
      "getPinConversations",
      "getMute",
      "getHiddenConversations",
      "getArchivedChatList",
      "getUnreadMark",
      "getLabels",
    ];
    if (methods.every((name) => typeof api[name] !== "function")) {
      throw new CommandError("conversation_state_unavailable");
    }
    try {
      const results = await this.rateLimiter.schedule(() => this.callWithTimeout(
        Promise.all(methods.map((name) => typeof api[name] === "function"
          ? Promise.resolve().then(() => api[name]()).then((value) => ({ name, value }), (error) => ({ name, error: safeSendError(error) }))
          : Promise.resolve({ name, error: "unsupported" }))),
        this.sendTimeoutMs,
        "conversation_state_failed",
      ));
      const byName = new Map(results.map((result) => [result.name, result]));
      const valueOf = (name) => byName.get(name)?.value;
      const errors = results.filter((result) => result.error).map((result) => ({ method: result.name, message: result.error }));
      const snapshot = {
        pinned: Array.isArray(valueOf("getPinConversations")?.conversations) ? valueOf("getPinConversations").conversations : [],
        muted: [
          ...(Array.isArray(valueOf("getMute")?.chatEntries) ? valueOf("getMute").chatEntries : []),
          ...(Array.isArray(valueOf("getMute")?.groupChatEntries) ? valueOf("getMute").groupChatEntries : []),
        ],
        hidden: Array.isArray(valueOf("getHiddenConversations")?.threads) ? valueOf("getHiddenConversations").threads : [],
        archived: Array.isArray(valueOf("getArchivedChatList")?.items) ? valueOf("getArchivedChatList").items : [],
        unreadMark: valueOf("getUnreadMark") ?? {},
        labels: Array.isArray(valueOf("getLabels")?.labelData) ? valueOf("getLabels").labelData : [],
        errors,
      };
      await this.emit({ type: "conversation.state", requestId, snapshot: safeRaw(snapshot) });
      return snapshot;
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("conversation_state_failed", safeSendError(error));
    }
  }

  async groupMembers(command) {
    const requestId = requestIdOf(command);
    const threadId = validId(command.threadId) ? command.threadId : null;
    if (command.accountId !== this.accountId || !threadId || command.threadKind !== "group") {
      throw new CommandError("invalid_request");
    }
    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api) throw new CommandError("session_required");
    if (!this.isKnownThread(threadId, "group")) throw new CommandError("unknown_thread");
    const api = generation.api;
    if (typeof api.getGroupInfo !== "function" || typeof api.getGroupMembersInfo !== "function") {
      throw new CommandError("group_members_unavailable");
    }

    const profileBatchSize = 50;
    const runApi = (name, args) => this.rateLimiter.schedule(() => this.callWithTimeout(
      Promise.resolve().then(() => api[name](...args)),
      this.sendTimeoutMs,
      "group_members_failed",
    ));
    const runOptional = async (name, args, fallback) => {
      if (typeof api[name] !== "function") return { available: false, value: fallback };
      try {
        return { available: true, value: await runApi(name, args) };
      } catch (error) {
        this.onDiagnostic(`group_members_${name}_failed`);
        return { available: false, value: fallback };
      }
    };
    const detailFor = (method, error) => {
      const code = Number.isSafeInteger(error?.code) ? ` (${error.code})` : "";
      return `${method}${code}: ${safeSendError(error)}`;
    };

    try {
      const result = await this.callWithTimeout(
        (async () => {
          let groupResponse;
          try {
            groupResponse = await runApi("getGroupInfo", [threadId]);
          } catch (error) {
            if (error instanceof CommandError) throw error;
            throw new CommandError("group_members_failed", detailFor("getGroupInfo", error));
          }
          if (!this.isCurrent(generation)) throw new CommandError("operation_cancelled");
          const info = groupRosterInfo(groupResponse, threadId);
          if (!info) {
            this.onDiagnostic("group_members_roster_missing");
            throw new CommandError("group_members_unavailable", "Zalo did not return group roster data.");
          }

          const currentMems = info.currentMems;
          const memberIds = info.memberIds;
          const memberCount = Number(info.totalMember) || memberIds.length;
          if (memberIds.length === 0 && (memberCount > 0 || info.rawRosterCount > 0)) {
            this.onDiagnostic("group_members_roster_invalid");
            throw new CommandError("group_members_unavailable", "Zalo returned group roster data but no valid member IDs.");
          }
          const adminIds = new Set(info.adminIds);

          const batches = [];
          for (let index = 0; index < memberIds.length; index += profileBatchSize) {
            batches.push(memberIds.slice(index, index + profileBatchSize));
          }
          const profileResults = await Promise.allSettled(
            batches.map((batch) => runApi("getGroupMembersInfo", [batch])),
          );
          if (!this.isCurrent(generation)) throw new CommandError("operation_cancelled");
          const profiles = {};
          profileResults.forEach((profileResult, index) => {
            const batch = batches[index];
            if (profileResult.status === "fulfilled" && isObject(profileResult.value?.profiles)) {
              Object.assign(profiles, keyedProfileMap(profileResult.value.profiles));
              return;
            }
            this.onDiagnostic(`group_members_profile_batch_${index + 1}_${batch.length}_failed`);
          });

          const missingProfileIds = memberIds.filter((id) => !isObject(profiles[id]));
          const miniBatches = [];
          for (let index = 0; index < missingProfileIds.length; index += profileBatchSize) {
            miniBatches.push(missingProfileIds.slice(index, index + profileBatchSize));
          }
          const miniResults = typeof api.getMiniProfiles === "function"
            ? await Promise.allSettled(miniBatches.map((batch) => runApi("getMiniProfiles", [batch])))
            : [];
          if (!this.isCurrent(generation)) throw new CommandError("operation_cancelled");
          const minis = {};
          miniResults.forEach((miniResult, index) => {
            const batch = miniBatches[index];
            if (miniResult.status === "fulfilled" && isObject(miniResult.value)) {
              Object.assign(minis, keyedProfileMap(miniResult.value));
              return;
            }
            this.onDiagnostic(`group_members_mini_batch_${index + 1}_${batch.length}_failed`);
          });

          const [pendingResult, extraResult, aliasResult] = await Promise.all([
            runOptional("getPendingGroupMembers", [threadId], { users: [] }),
            runOptional("getExtraGroupInfo", [threadId], {}),
            runOptional("getAliasList", [], { items: [] }),
          ]);
          if (!this.isCurrent(generation)) throw new CommandError("operation_cancelled");
          const pendingResponse = pendingResult.value;
          const extraResponse = extraResult.value;
          const aliasResponse = aliasResult.value;
          const pendingAvailable = pendingResult.available && Array.isArray(pendingResponse?.users);

          const aliases = new Map((Array.isArray(aliasResponse?.items) ? aliasResponse.items : [])
            .filter(isObject)
            .map((item) => [normalizeMemberId(item.userId), String(item.alias || "")])
            .filter(([id]) => id));
          const currentById = new Map(currentMems
            .map((member) => [memberIdFrom(member), member])
            .filter(([id]) => id));
          const members = memberIds.map((id) => {
            const profile = isObject(profiles[id]) ? profiles[id] : {};
            const mini = isObject(minis[id]) ? minis[id] : {};
            const current = currentById.get(id) ?? {};
            return {
              id,
              displayName: [
                profile.displayName,
                current.dName,
                current.dpn,
                current.displayName,
                current.zaloName,
                mini.zaloName,
              ].map(validMemberLabel).find(Boolean) || id,
              zaloName: validMemberLabel(profile.zaloName || current.zaloName || mini.zaloName),
              avatar: String(profile.avatar || current.avatar || mini.avatar || ""),
              alias: aliases.get(id) || "",
              isAdmin: adminIds.has(id),
              accountStatus: Number(profile.accountStatus) || 0,
              type: Number(profile.type ?? mini.type) || 0,
            };
          });
          const pending = (Array.isArray(pendingResponse?.users) ? pendingResponse.users : [])
            .filter(isObject)
            .map((user) => ({
              id: memberIdFrom(user),
              displayName: validMemberLabel(user.dName || user.dpn || user.displayName || user.zaloName),
              avatar: String(user.avatar || ""),
            }))
            .filter((user) => user.id);
          const extra = isObject(extraResponse?.[threadId]) ? extraResponse[threadId] : {};
          return {
            threadId,
            members,
            pending,
            extra: {
              purpose: String(extra.purpose || info.desc || ""),
              roles: Array.isArray(extra.role) ? extra.role.map(String) : [],
              memberCount,
              hasMoreMember: Number(info.hasMoreMember ?? info.has_more_member) || 0,
              pendingAvailable,
            },
          };
        })(),
        240_000,
        "group_members_failed",
      );
      await this.emit({ type: "group.members", requestId, ...result });
      return result;
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("group_members_failed", safeSendError(error));
    }
  }

  async listBoard(command) {
    const requestId = requestIdOf(command);
    const threadId = validId(command.threadId) ? command.threadId : null;
    if (command.accountId !== this.accountId || !threadId || command.threadKind !== "group") {
      throw new CommandError("invalid_request");
    }
    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api) throw new CommandError("session_required");
    if (!this.isKnownThread(threadId, "group")) throw new CommandError("unknown_thread");
    const api = generation.api;
    if (typeof api.getListBoard !== "function" || typeof api.getListReminder !== "function") {
      throw new CommandError("board_unavailable");
    }
    const page = Number.isSafeInteger(command.page) && command.page > 0 ? command.page : 1;
    const count = Number.isSafeInteger(command.count) ? Math.max(1, Math.min(command.count, 50)) : 20;
    try {
      const [board, reminders] = await this.rateLimiter.schedule(() => this.callWithTimeout(
        Promise.all([
          Promise.resolve().then(() => api.getListBoard({ page, count }, threadId)),
          Promise.resolve().then(() => api.getListReminder({ page, count }, threadId, ThreadType.Group)),
        ]),
        this.sendTimeoutMs,
        "board_failed",
      ));
      const items = [];
      for (const item of board?.items ?? []) {
        const data = isObject(item?.data) ? item.data : {};
        const kind = { 1: "note", 2: "pin", 3: "poll" }[item?.boardType];
        const id = data.id ?? data.poll_id ?? data.eventId;
        if (!kind || id === undefined || id === null || id === "") continue;
        items.push({
          id: String(id),
          kind,
          payload: safeRaw(data),
          updatedAt: Number(data.editTime ?? data.updatedTime ?? data.updateTime ?? data.updated_time) || 0,
        });
      }
      for (const reminder of Array.isArray(reminders) ? reminders : []) {
        const id = reminder?.id ?? reminder?.reminderId ?? reminder?.eventId;
        if (id === undefined || id === null || id === "") continue;
        items.push({
          id: String(id),
          kind: "reminder",
          payload: safeRaw(reminder),
          updatedAt: Number(reminder?.editTime ?? reminder?.updateTime ?? reminder?.updated_time) || 0,
        });
      }
      await this.emit({ type: "board.snapshot", requestId, threadId, items });
      return items;
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("board_failed", safeSendError(error));
    }
  }

  async handleGroupEvent(generation, event) {
    if (!this.isCurrent(generation) || !isObject(event)) return;
    await this.emit({
      type: "board.event",
      threadId: String(event.threadId ?? event.data?.groupId ?? event.data?.group_id ?? ""),
      eventType: String(event.type ?? ""),
      data: safeRaw(event.data ?? {}),
    });
  }

  async listStickers(command) {
    const requestId = requestIdOf(command);
    if (command.accountId !== this.accountId) throw new CommandError("invalid_request");
    const keyword = command.keyword ?? command.query;
    const cateId = command.cateId === undefined || command.cateId === null ? null : numericId(command.cateId);
    if ((cateId === null && (typeof keyword !== "string" || !keyword.trim() || keyword.length > 100))
      || (cateId !== null && (keyword !== undefined || !Number.isSafeInteger(Number(cateId))))) {
      throw new CommandError("invalid_request");
    }
    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api) throw new CommandError("session_required");
    const search = typeof generation.api.getStickers === "function"
      ? generation.api.getStickers
      : (typeof generation.api.searchStickers === "function" ? generation.api.searchStickers : null);
    const category = typeof generation.api.getStickerCategoryDetail === "function"
      ? generation.api.getStickerCategoryDetail
      : null;
    const loader = cateId !== null ? category : search;
    if (!loader) throw new CommandError("sticker_unavailable");

    let raw;
    try {
      raw = await this.callWithTimeout(
        Promise.resolve().then(() => cateId !== null
          ? loader.call(generation.api, Number(cateId))
          : loader.call(generation.api, keyword.trim())),
        this.sendTimeoutMs,
        "sticker_unavailable",
      );
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("sticker_unavailable");
    }
    const rawItems = stickerCollection(raw);
    const detailIds = [];
    for (const item of rawItems) {
      const id = isObject(item) ? numericId(item.id ?? item.stickerId ?? item.sticker_id) : numericId(item);
      if (id && !detailIds.includes(id)) detailIds.push(id);
    }
    const details = new Map();
    if (cateId === null && detailIds.length > 0 && typeof generation.api.getStickersDetail === "function") {
      for (let offset = 0; offset < Math.min(detailIds.length, 200); offset += 50) {
        const batch = detailIds.slice(offset, offset + 50).map((id) => {
          const numeric = Number(id);
          return Number.isSafeInteger(numeric) ? numeric : id;
        });
        try {
          const result = await this.callWithTimeout(
            Promise.resolve().then(() => generation.api.getStickersDetail(batch)),
            this.sendTimeoutMs,
            "sticker_unavailable",
          );
          for (const detail of stickerCollection(result)) {
            const normalized = normalizeStickerItem(detail);
            if (normalized) details.set(normalized.id, normalized);
          }
        } catch {
          this.onDiagnostic("sticker_detail_unavailable");
        }
      }
    }

    const items = [];
    const seen = new Set();
    for (const rawItem of rawItems.slice(0, 200)) {
      const normalized = normalizeStickerItem(rawItem);
      const id = normalized?.id ?? numericId(rawItem);
      if (!id || seen.has(id)) continue;
      seen.add(id);
      const item = details.get(id) ?? normalized ?? { id, cateId: "", name: "", url: "", type: 0 };
      if (cateId !== null && !item.cateId) item.cateId = String(cateId);
      if (!item.url) item.url = stickerImageUrl(item.id, item.cateId);
      items.push(item);
    }
    await this.emit({ type: "sticker.catalog", requestId, items });
    return items;
  }

  async discoverStickers(command) {
    const requestId = requestIdOf(command);
    if (command.accountId !== this.accountId) throw new CommandError("invalid_request");
    if (command.keyword !== undefined && typeof command.keyword !== "string") throw new CommandError("invalid_request");
    const keyword = typeof command.keyword === "string" ? command.keyword.trim() : "";
    if (keyword.length > 100) throw new CommandError("invalid_request");
    const offset = Number.isSafeInteger(command.offset) && command.offset >= 0 ? Math.min(command.offset, 1000) : 0;
    const limit = Number.isSafeInteger(command.limit) ? Math.max(1, Math.min(command.limit, 30)) : 20;
    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api) throw new CommandError("session_required");
    const api = generation.api;
    const requests = [
      ["sticker_categories", typeof api.getStickerCategories === "function" ? () => api.getStickerCategories() : null],
      ["sticker_keywords", typeof api.getStickerSuggestedKeywords === "function" ? () => api.getStickerSuggestedKeywords() : null],
      ["gif_categories", typeof api.getGiphyCategories === "function" ? () => api.getGiphyCategories(0, 20) : null],
      ["gifs", keyword
        ? (typeof api.searchGiphyGif === "function" ? () => api.searchGiphyGif(keyword, offset, limit) : null)
        : (typeof api.getGiphyGifTrending === "function" ? () => api.getGiphyGifTrending(offset, limit) : null)],
    ];
    if (requests.every(([, call]) => call === null)) throw new CommandError("sticker_discovery_unavailable");
    const results = await Promise.all(requests.map(async ([name, call]) => {
      if (call === null) return { name, value: null, error: "unavailable" };
      try {
        const value = await this.callWithTimeout(
          Promise.resolve().then(call),
          this.sendTimeoutMs,
          "sticker_discovery_failed",
        );
        return { name, value, error: "" };
      } catch (error) {
        if (error instanceof CommandError && error.code === "operation_cancelled") throw error;
        this.onDiagnostic("sticker_discovery_partial_failure");
        return { name, value: null, error: "failed" };
      }
    }));
    if (results.every((result) => result.value === null)) throw new CommandError("sticker_discovery_failed");
    const byName = Object.fromEntries(results.map((result) => [result.name, result]));
    const stickerCategories = [];
    const seenStickerCategories = new Set();
    for (const rawItem of stickerCollection(byName.sticker_categories.value).slice(0, 100)) {
      const item = normalizeStickerCategory(rawItem);
      if (!item || seenStickerCategories.has(item.id)) continue;
      seenStickerCategories.add(item.id);
      stickerCategories.push(item);
    }
    const keywordValue = byName.sticker_keywords.value;
    const rawKeywords = Array.isArray(keywordValue)
      ? keywordValue
      : (isObject(keywordValue) && Array.isArray(keywordValue.keywords) ? keywordValue.keywords : []);
    const keywords = [...new Set(rawKeywords
      .filter((value) => typeof value === "string")
      .map(plainLabel)
      .filter(Boolean)
      .slice(0, 40))];
    const gifCategories = [];
    const seenGifCategories = new Set();
    for (const rawItem of stickerCollection(byName.gif_categories.value).slice(0, 50)) {
      const item = normalizeGiphyCategory(rawItem);
      if (!item || seenGifCategories.has(item.id)) continue;
      seenGifCategories.add(item.id);
      gifCategories.push(item);
    }
    const items = [];
    const seenGifs = new Set();
    for (const rawItem of stickerCollection(byName.gifs.value).slice(0, limit)) {
      const item = normalizeGiphyItem(rawItem);
      if (!item || seenGifs.has(item.id)) continue;
      seenGifs.add(item.id);
      items.push(item);
    }
    const snapshot = {
      keyword,
      offset,
      keywords,
      stickerCategories,
      gifCategories,
      items,
      errors: results.filter((result) => result.error).map((result) => result.name),
    };
    await this.emit({ type: "sticker.discovery", requestId, snapshot });
    return snapshot;
  }

  async backfillHistory(command) {
    const requestId = requestIdOf(command);
    const threadId = validId(command.threadId) ? command.threadId : null;
    const threadKind = command.threadKind === "group" ? "group" : command.threadKind === "user" ? "user" : null;
    const mode = command.mode ?? (threadKind === "group" ? "cloud" : "phone");
    if (command.accountId !== this.accountId || !threadId || !threadKind || !["cloud", "phone"].includes(mode)) {
      throw new CommandError("invalid_request");
    }
    if (this.backfillJob) throw new CommandError("backfill_in_progress");
    const generation = this.activeGeneration;
    if (!generation || !this.isCurrent(generation) || !generation.api) throw new CommandError("session_required");
    if (!this.isKnownThread(threadId, threadKind)) throw new CommandError("unknown_thread");
    if (mode === "cloud" && (threadKind !== "group" || typeof generation.api.getCloudMessage !== "function")) {
      throw new CommandError("history_unavailable");
    }
    if (mode === "phone" && typeof generation.api.syncMessages !== "function") {
      throw new CommandError("history_unavailable");
    }
    const maxMessages = Number.isSafeInteger(command.maxMessages)
      ? Math.max(1, Math.min(command.maxMessages, 5000))
      : 500;
    const from = Number.isSafeInteger(command.from) && command.from >= 0 ? command.from : undefined;
    const job = { requestId, generation };
    this.backfillJob = job;
    const isCancelled = () => this.backfillJob !== job || !this.isCurrent(generation);
    let archived = 0;
    try {
      if (mode === "cloud") {
        const limitedApi = {
          getCloudMessage: (...args) => this.rateLimiter.schedule(() => this.callWithTimeout(
            Promise.resolve().then(() => generation.api.getCloudMessage(...args)),
            this.sendTimeoutMs,
            "history_timeout",
          )),
        };
        const result = await collectCloudHistory(limitedApi, threadId, {
          maxMessages,
          maxPages: Math.ceil(maxMessages / 50),
          from,
          shouldCancel: isCancelled,
          onPage: async (info) => {
            for (const message of info.messages) {
              if (isCancelled()) throw new CommandError("operation_cancelled");
              if (isDeleteMessage(message)) {
                archived += await this.archiveUndoEvent(generation, message, {
                  origin: "backfill",
                  strict: true,
                  backfillRequestId: requestId,
                });
                continue;
              }
              const normalized = normalizeCloudHistoryMessage(message, {
                accountId: this.accountId,
                selfUid: this.loggedInUid,
              });
              normalized.threadId = threadId;
              normalized.threadKind = threadKind;
              if (normalized.isSelf) {
                normalized.senderId = this.loggedInUid || normalized.senderId;
                normalized.senderName = normalized.senderName || this.displayName || this.loggedInUid || "";
              }
              this.rememberThread(threadId, threadKind, { name: normalized.threadName || "", avatar: normalized.threadAvatar || "" });
              await this.archiveMessage(
                generation,
                "message",
                normalized,
                safeRaw(message),
                normalized.serverTsMs ?? this.now(),
                "backfill",
                true,
                requestId,
              );
              archived += 1;
            }
            await this.emit({
              type: "backfill.progress",
              requestId,
              threadId,
              mode,
              phase: "fetching",
              page: info.pages,
              fetched: info.total,
              archived,
              expected: null,
              hasMore: info.hasMore,
            });
          },
        });
        await this.emit({
          type: "backfill.progress",
          requestId,
          threadId,
          mode,
          phase: "fetch_complete",
          page: result.pages,
          fetched: result.total,
          archived,
          expected: result.total,
          hasMore: false,
        });
      } else {
        const result = await this.rateLimiter.schedule(() => this.callWithTimeout(
          Promise.resolve().then(() => generation.api.syncMessages({
            from,
            onProgress: (progress) => {
              if (!isCancelled()) {
                void this.emit({
                  type: "backfill.progress",
                  requestId,
                  threadId,
                  mode,
                  phase: "fetching",
                  page: 0,
                  fetched: Number(progress.messages) || 0,
                  archived,
                  expected: null,
                  hasMore: true,
                });
              }
            },
          })),
          Math.max(this.uploadTimeoutMs, 180_000),
          "history_timeout",
        ));
        const conversation = (result.conversations ?? []).find((item) => String(item.threadId ?? "") === threadId);
        if (!conversation) throw new CommandError("history_unavailable");
        const normalizedMessages = normalizeSyncHistoryConversation(conversation, {
          accountId: this.accountId,
          selfUid: this.loggedInUid,
        });
        let fetched = 0;
        for (let index = 0; index < normalizedMessages.length && fetched < maxMessages; index += 1) {
          if (isCancelled()) throw new CommandError("operation_cancelled");
          const rawMessage = conversation.messages[index];
          const rawData = rawMessage?.data ?? rawMessage ?? {};
          const undoInput = {
            threadId,
            isGroup: threadKind === "group",
            data: { ...rawData, content: parseContent(rawData.content) },
          };
          if (isDeleteMessage(undoInput)) {
            archived += await this.archiveUndoEvent(generation, undoInput, {
              origin: "backfill",
              strict: true,
              backfillRequestId: requestId,
            });
            fetched += 1;
            continue;
          }
          const normalized = normalizedMessages[index];
          normalized.threadId = threadId;
          normalized.threadKind = threadKind;
          if (normalized.isSelf) {
            normalized.senderId = this.loggedInUid || normalized.senderId;
            normalized.senderName = normalized.senderName || this.displayName || this.loggedInUid || "";
          }
          this.rememberThread(threadId, threadKind, { name: normalized.threadName || "", avatar: normalized.threadAvatar || "" });
          await this.archiveMessage(
            generation,
            "message",
            normalized,
            safeRaw(conversation.messages[index]),
            normalized.serverTsMs ?? this.now(),
            "backfill",
            true,
            requestId,
          );
          fetched += 1;
          archived += 1;
          await this.emit({
            type: "backfill.progress",
            requestId,
            threadId,
            mode,
            phase: "fetching",
            page: 0,
            fetched,
            archived,
            expected: null,
            hasMore: fetched < normalizedMessages.length,
          });
        }
        await this.emit({
          type: "backfill.progress",
          requestId,
          threadId,
          mode,
          phase: "fetch_complete",
          page: 0,
          fetched,
          archived,
          expected: fetched,
          hasMore: false,
        });
      }
    } catch (error) {
      if (error instanceof CommandError) throw error;
      throw new CommandError("history_failed", safeSendError(error));
    } finally {
      if (this.backfillJob === job) this.backfillJob = null;
    }
  }

  async handleMessage(generation, message) {
    if (!this.isCurrent(generation)) return;
    if (isDeleteMessage(message)) {
      await this.archiveUndoEvent(generation, message);
      return;
    }
    const normalized = normalizeMessage(message, { accountId: this.accountId, selfUid: this.loggedInUid });
    if (normalized.kind !== "unknown"
      && normalized.serverTsMs !== null
      && generation.cutoffMs !== null
      && normalized.serverTsMs < generation.cutoffMs) return;

    if (normalized.isSelf) {
      normalized.senderId = this.loggedInUid || normalized.senderId;
      normalized.senderName = normalized.senderName || this.displayName || this.loggedInUid || "";
      normalized.displayName = this.displayName || normalized.senderName;
    }
    this.rememberThread(normalized.threadId, normalized.threadKind, {
      name: normalized.threadName || "",
      avatar: normalized.threadAvatar || "",
    });

    const api = generation.api;
    const threadId = normalized.threadId;
    const senderId = normalized.senderId;

    if (threadId && normalized.threadKind === "group") {
      let groupInfo = this.groupCache.get(threadId);
      if (!groupInfo && api && typeof api.getGroupInfo === "function") {
        groupInfo = await this.raceTimeout(
          this.resolveGroupInfo(api, generation, threadId),
          350,
          null,
        );
      }
      if (groupInfo) {
        if (groupInfo.name) normalized.threadName = groupInfo.name;
        if (groupInfo.avatar) normalized.threadAvatar = groupInfo.avatar;
        if (groupInfo.memberCount > 0) normalized.threadMemberCount = groupInfo.memberCount;
        if (groupInfo.memberAvatars?.length) normalized.threadMemberAvatars = groupInfo.memberAvatars;
        if (groupInfo.adminIds?.length) normalized.threadAdminIds = groupInfo.adminIds;
        if (senderId && groupInfo.adminIds?.includes(senderId)) normalized.senderIsAdmin = true;
      }
    }

    if (senderId) {
      let userInfo = this.userCache.get(senderId);
      if ((!userInfo || !userInfo.avatar) && api && typeof api.getUserInfo === "function") {
        userInfo = await this.raceTimeout(
          this.resolveUserInfo(api, generation, senderId, normalized.threadKind === "user" ? threadId : null),
          250,
          () => this.userCache.get(senderId) || null,
        );
      }
      if (userInfo) {
        if (!normalized.senderName && userInfo.name) normalized.senderName = userInfo.name;
        if (userInfo.avatar) normalized.senderAvatar = userInfo.avatar;
        if (normalized.threadKind === "user" && threadId === senderId) {
          if (userInfo.name) normalized.threadName = userInfo.name;
          if (userInfo.avatar) normalized.threadAvatar = userInfo.avatar;
        }
      }
    }

    const mentions = extractMentions(message);
    if (mentions.length > 0) {
      normalized.mentions = mentions;
    }

    await this.archiveMessage(generation, "message", normalized, safeRaw(message), normalized.serverTsMs ?? this.now());
  }

  async handleReaction(generation, reaction) {
    if (!this.isCurrent(generation)) return;
    const normalized = normalizeReaction(reaction, { selfUid: this.loggedInUid });
    if (!normalized.messageId) return;
    await this.archiveMessage(generation, "reaction", normalized, safeRaw(reaction), normalized.occurredAtMs);
  }

  async handleUndo(generation, undo) {
    if (!this.isCurrent(generation)) return;
    await this.archiveUndoEvent(generation, undo);
  }

  async archiveUndoEvent(generation, undo, options = {}) {
    if (!this.isCurrent(generation)) return 0;
    const normalized = normalizeUndo(undo, { accountId: this.accountId, selfUid: this.loggedInUid });
    const origin = options.origin || "live";
    if (origin === "live" && generation.cutoffMs !== null && normalized.occurredAtMs < generation.cutoffMs) return 0;
    const targets = Array.isArray(normalized.targets) && normalized.targets.length > 0
      ? normalized.targets
      : [{ messageId: normalized.messageId, cliMsgId: normalized.cliMsgId }];
    let archived = 0;
    for (const target of targets) {
      if (!target.messageId && !target.cliMsgId) continue;
      await this.archiveMessage(
        generation,
        "undo",
        { ...normalized, messageId: target.messageId, cliMsgId: target.cliMsgId, targets: [target] },
        safeRaw(undo),
        normalized.occurredAtMs,
        origin,
        Boolean(options.strict),
        options.backfillRequestId || null,
      );
      archived += 1;
    }
    return archived;
  }

  async archiveMessage(
    generation,
    eventType,
    normalized,
    raw,
    occurredAtMs,
    origin = "live",
    strict = false,
    backfillRequestId = null,
  ) {
    if (origin !== "outbound" && !this.isCurrent(generation)) {
      if (strict) throw new CommandError("operation_cancelled");
      return;
    }
    if (!Number.isSafeInteger(generation.seq)) {
      this.onDiagnostic("event_sequence_exhausted");
      if (strict) throw new CommandError("history_failed");
      return;
    }
    const seq = generation.seq;
    generation.seq += 1;
    const event = {
      type: "event",
      eventId: randomUUID(),
      connectionId: generation.connectionId,
      seq,
      eventType,
      accountId: this.accountId,
      occurredAtMs,
      origin,
      parserVersion: 1,
      normalized,
      raw,
    };
    if (backfillRequestId) event.backfillRequestId = backfillRequestId;
    if (strict && Buffer.byteLength(JSON.stringify(event), "utf8") > MAX_PAYLOAD) {
      throw new CommandError("history_failed");
    }
    try {
      const stored = await this.archive(event);
      if (strict && !stored) throw new CommandError("history_failed");
    } catch (error) {
      this.onDiagnostic("event_archive_failed");
      if (strict) throw error;
    }
  }

  async shutdown() {
    if (this.shuttingDown) return;
    this.shuttingDown = true;
    this.epoch += 1;
    if (this.reconnectTimer !== null) {
      this.clearTimer(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.cancelQrInternal();
    this.stopListener();
    this.rateLimiter.close();
    try {
      await this.status("stopped", "Zalo listener stopped.");
    } catch {
      this.onDiagnostic("status_failed");
    }
    this.stopped = true;
    this.session = null;
  }
}

function disconnectionCutoff(value) {
  return Number.isSafeInteger(value) ? value - 5_000 : null;
}

async function qrImage(data) {
  if (typeof data?.image === "string" && data.image) {
    return data.image.startsWith("data:image/") ? data.image : `data:image/png;base64,${data.image}`;
  }
  if (typeof data?.code === "string" && data.code) return toDataURL(data.code, { margin: 2, width: 320 });
  throw new CommandError("qr_unavailable");
}

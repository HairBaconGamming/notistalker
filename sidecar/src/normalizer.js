import { createHash } from "node:crypto";

const MEDIA_KINDS = new Set(["image", "sticker", "file", "video", "audio"]);
const MAX_RAW_DEPTH = 80;

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function own(object, key) {
  return Object.prototype.hasOwnProperty.call(object, key);
}

function firstValue(object, keys) {
  for (const key of keys) {
    if (own(object, key) && object[key] !== undefined && object[key] !== null && object[key] !== "") {
      return object[key];
    }
  }
  return undefined;
}

function idValue(value) {
  if (typeof value === "string") return value || null;
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  if (typeof value === "bigint") return String(value);
  return null;
}

function textValue(value) {
  return typeof value === "string" ? value : null;
}

function lower(value) {
  return typeof value === "string" ? value.toLowerCase() : "";
}

export function safeRaw(value) {
  const seen = new WeakSet();

  function visit(current, depth) {
    if (current === null || typeof current === "string" || typeof current === "boolean") return current;
    if (typeof current === "undefined") return null;
    if (typeof current === "number") return Number.isFinite(current) ? current : null;
    if (typeof current === "bigint") return String(current);
    if (typeof current === "symbol") return `[Symbol:${current.description ?? ""}]`;
    if (typeof current === "function") return "[Function]";
    if (typeof current !== "object") return `[${typeof current}]`;
    if (depth >= MAX_RAW_DEPTH) return "[DepthLimit]";
    if (seen.has(current)) return "[Circular]";
    if (current instanceof Date) {
      try {
        return current.toISOString();
      } catch {
        return "[InvalidDate]";
      }
    }

    seen.add(current);
    try {
      if (Array.isArray(current)) {
        return Array.from({ length: current.length }, (_, index) => {
          try {
            return visit(current[index], depth + 1);
          } catch {
            return "[Unreadable]";
          }
        });
      }

      const result = {};
      let keys;
      try {
        keys = Object.keys(current).sort();
      } catch {
        return "[Unreadable]";
      }
      for (const key of keys) {
        let descriptor;
        try {
          descriptor = Object.getOwnPropertyDescriptor(current, key);
        } catch {
          result[key] = "[Unreadable]";
          continue;
        }
        if (!descriptor?.enumerable) continue;
        if (!own(descriptor, "value")) {
          result[key] = "[Accessor]";
          continue;
        }
        try {
          result[key] = visit(descriptor.value, depth + 1);
        } catch {
          result[key] = "[Unreadable]";
        }
      }
      return result;
    } catch {
      return "[Unserializable]";
    } finally {
      seen.delete(current);
    }
  }

  try {
    return visit(value, 0);
  } catch {
    return "[Unserializable]";
  }
}

function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (isObject(value)) {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function fallbackMessageId({ accountId, threadId, cliMsgId, senderId, timestamp, raw }) {
  const material = canonicalJson([
    accountId ?? "",
    threadId ?? "",
    cliMsgId ?? "",
    senderId ?? "",
    timestamp ?? "",
    raw,
  ]);
  return createHash("sha256").update(material, "utf8").digest("hex");
}

export function normalizeTimestamp(value) {
  let numeric = value;
  if (typeof numeric === "string") {
    const trimmed = numeric.trim();
    if (!/^[+-]?\d+(?:\.\d+)?$/.test(trimmed)) return null;
    numeric = Number(trimmed);
  }
  if (typeof numeric !== "number" || !Number.isFinite(numeric)) return null;
  const milliseconds = Math.abs(numeric) < 100_000_000_000 ? numeric * 1000 : numeric;
  if (!Number.isSafeInteger(Math.round(milliseconds))) return null;
  return Math.round(milliseconds);
}

function dataOf(input) {
  return isObject(input) && isObject(input.data) ? input.data : {};
}

function threadOf(input, data) {
  const explicit = idValue(firstValue(isObject(input) ? input : {}, ["threadId", "thread_id", "conversationId", "chatId"]));
  if (explicit) return explicit;
  const group = isGroupInput(input, data);
  if (group) {
    return idValue(firstValue(data, ["idTo", "threadId", "thread_id", "conversationId", "chatId"]));
  }
  const sender = idValue(firstValue(data, ["uidFrom", "senderId", "fromId", "fromUid", "userId"]));
  if (sender === "0") {
    return idValue(firstValue(data, ["idTo", "threadId", "thread_id", "conversationId", "chatId"]));
  }
  return sender
    ?? idValue(firstValue(data, ["idTo", "threadId", "thread_id", "conversationId", "chatId"]));
}

function isGroupInput(input, data) {
  if (!isObject(input)) return false;
  if (input.isGroup === true) return true;
  if (input.type === 1 || lower(input.type) === "group" || lower(input.threadKind) === "group") return true;
  return lower(firstValue(data, ["destType", "threadKind", "threadType"])) === "group" || firstValue(data, ["destType"]) === 1;
}

function senderOf(input, data, selfUid) {
  const sender = idValue(firstValue(data, ["uidFrom", "senderId", "fromId", "fromUid", "userId"]));
  if ((sender === "0" || sender === null) && selfUid) return String(selfUid);
  return sender;
}

export function isDeleteMessage(input) {
  const data = dataOf(input);
  if (lower(firstValue(data, ["msgType", "messageType"])) === "chat.delete") return true;
  if (Array.isArray(data.content)) {
    return data.content.some((item) => isObject(item)
      && firstValue(item, ["globalDelMsgId", "clientDelMsgId"]) !== undefined);
  }
  return isObject(data.content) && (
    own(data.content, "deleteMsg")
    || firstValue(data.content, ["globalDelMsgId", "clientDelMsgId"]) !== undefined
  );
}

export function isSelfInput(input, selfUid) {
  if (!isObject(input)) return false;
  if (input.isSelf === true) return true;
  const data = dataOf(input);
  if (data.uidFrom === "0" || data.uidFrom === 0) return true;
  const sender = idValue(firstValue(data, ["uidFrom", "senderId", "fromId", "fromUid", "userId"]));
  return Boolean(selfUid && sender && String(selfUid) === sender);
}

function inferMediaKind(value, fallback = null) {
  if (!isObject(value)) return fallback;
  const explicit = lower(firstValue(value, ["mediaKind", "kind", "type", "msgType"]));
  if (MEDIA_KINDS.has(explicit)) return explicit;
  if (explicit.includes("sticker")) return "sticker";
  if (["photo", "image", "picture", "doodle"].includes(explicit) || explicit.includes("photo") || explicit.includes("image")) return "image";
  if (explicit.includes("voice") || explicit.includes("audio")) return "audio";
  if (explicit.includes("video")) return "video";
  if (explicit.includes("file") || explicit === "document") return "file";
  return fallback;
}

const STICKER_URL_PATTERN = /\/api\/emoticon\/sticker\//i;

function stickerIdsFromUrl(value) {
  if (typeof value !== "string" || !STICKER_URL_PATTERN.test(value)) return null;
  try {
    const url = new URL(value);
    const id = idValue(url.searchParams.get("eid") ?? url.searchParams.get("stickerId"));
    const catId = idValue(url.searchParams.get("cid") ?? url.searchParams.get("cateId"));
    if (id && catId) return { id, catId };
  } catch {
    return null;
  }
  return null;
}

/**
 * Recover Zalo sticker identity from message content, even when the client
 * labels the message as a photo. Only an id + category pair counts.
 */
function stickerIdentity(value, depth = 0) {
  if (typeof value === "string") return stickerIdsFromUrl(value);
  if (!isObject(value) || depth > 2) return null;
  const rawId = firstValue(value, ["stickerId", "sticker_id", "eid", "id"]);
  const rawCat = firstValue(value, ["catId", "cat_id", "cateId", "categoryId", "cid"]);
  if (rawId !== undefined && rawCat !== undefined) {
    const id = idValue(rawId);
    const catId = idValue(rawCat);
    if (id && catId) return { id, catId };
  }
  for (const key of ["sticker", "content", "url", "stickerUrl", "imageUrl", "hdUrl", "normalUrl", "href", "thumb", "fileUrl"]) {
    const found = stickerIdentity(value[key], depth + 1);
    if (found) return found;
  }
  return null;
}

/**
 * Zalo delivers many stickers as chat.photo: the image itself is the sticker and
 * the payload carries no id. Sticker photos are small and square-ish, they carry
 * a tracking source/contentId, and they never carry the HD variants real photos do.
 */
function stickerPhotoContent(content) {
  if (!isObject(content)) return false;
  const params = parseAttach(content.params);
  if (!isObject(params)) return false;
  const tracking = parseAttach(params.tracking);
  if (isObject(tracking) && Number(tracking.source) === 7) return true;
  if (idValue(params.contentId)) return true;
  if (firstValue(params, ["rawUrl", "raw_url", "hd", "convertible"]) !== undefined) return false;
  const width = declaredSize(params.width);
  const height = declaredSize(params.height);
  if (!width || !height || Math.max(width, height) > 512) return false;
  return Math.min(width, height) * 2 >= Math.max(width, height);
}

function mediaKindFromUrl(value) {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!/^(?:https?:\/\/|\/storage\/|\/sdcard\/)/i.test(trimmed)) return null;
  const path = trimmed.split(/[?#]/, 1)[0].toLowerCase();
  if (/\.(?:jpe?g|png|webp|gif|bmp)$/.test(path)) return "image";
  if (/\.(?:aac|m4a|mp3|wav|ogg)$/.test(path)) return "audio";
  if (/\.(?:mp4|mov|webm|mkv|avi)$/.test(path)) return "video";
  return null;
}

function kindOfMessage(input, data) {
  const content = data.content;
  const msgType = lower(firstValue(data, ["msgType", "messageType", "type"]));
  const contentKind = inferMediaKind(isObject(content) ? content : {});
  if (msgType.includes("sticker") || contentKind === "sticker") return "sticker";
  if (stickerIdentity(content)) return "sticker";
  if (msgType.includes("photo") && stickerPhotoContent(content)) return "sticker";
  if (typeof content === "string") {
    const inferred = mediaKindFromUrl(content);
    if (inferred) return inferred;
  }
  if (msgType.includes("gif") || msgType.includes("photo") || msgType.includes("image") || msgType.includes("doodle") || contentKind === "image") return "image";
  if (msgType.includes("voice") || msgType.includes("audio") || contentKind === "audio") return "audio";
  if (msgType.includes("video") || contentKind === "video") return "video";
  if (msgType.includes("file") || contentKind === "file") return "file";
  if (typeof content === "string") return "text";
  if (isObject(content) && firstValue(content, ["text", "message", "caption", "title", "description"]) !== undefined) return "text";
  if (isObject(input) && firstValue(input, ["text", "message"]) !== undefined) return "text";
  return "unknown";
}

const CANDIDATE_KEYS = {
  image: ["hdUrl", "normalUrl", "url", "href", "thumb", "fileUrl"],
  sticker: ["url", "stickerUrl", "imageUrl", "hdUrl", "normalUrl", "href", "thumb", "fileUrl"],
  file: ["fileUrl", "downloadUrl", "url", "href", "attachmentUrl", "tUrl"],
  video: ["videoUrl", "hdUrl", "normalUrl", "url", "href", "fileUrl"],
  audio: ["audioUrl", "voiceUrl", "url", "href", "fileUrl"],
};

const EXTRA_CANDIDATE_KEYS = [
  "hd_url", "hdurl", "normal_url", "normalurl", "file_url", "src", "image", "photo",
  "download_url", "video_url", "audio_url", "voice_url", "mediaUrl", "media_url",
  "attachmentUrl", "attachment_url", "urls",
];

function keyLookup(object, wanted) {
  if (own(object, wanted)) return object[wanted];
  const lowered = wanted.toLowerCase();
  for (const key of Object.keys(object)) {
    if (key.toLowerCase() === lowered) return object[key];
  }
  return undefined;
}

function appendCandidate(candidates, value) {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value.trim())) return;
  const candidate = value.trim();
  if (!candidates.includes(candidate)) candidates.push(candidate);
}

function collectCandidates(value, kind, direct = false) {
  const candidates = [];
  if (typeof value === "string") {
    appendCandidate(candidates, value);
    return candidates;
  }
  if (!isObject(value)) return candidates;

  const prioritized = [...CANDIDATE_KEYS[kind], ...EXTRA_CANDIDATE_KEYS];
  for (const key of prioritized) {
    const field = keyLookup(value, key);
    if (Array.isArray(field)) {
      for (const item of field) appendCandidate(candidates, item);
    } else {
      appendCandidate(candidates, field);
    }
  }

  if (direct && candidates.length === 0 && kind === "sticker") {
    const stickerId = idValue(firstValue(value, ["stickerId", "sticker_id", "eid", "id"]));
    const categoryId = idValue(firstValue(value, ["catId", "cat_id", "cateId", "categoryId", "cid"]));
    if (stickerId && categoryId) {
      appendCandidate(candidates, `https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?eid=${encodeURIComponent(stickerId)}&cid=${encodeURIComponent(categoryId)}`);
    }
  }
  return candidates;
}

function declaredSize(value) {
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return value;
  if (typeof value === "string" && /^\d+$/.test(value)) {
    const parsed = Number(value);
    if (Number.isSafeInteger(parsed)) return parsed;
  }
  return null;
}

function mediaItem(value, kind, scope, ordinal) {
  const source = isObject(value) ? value : {};
  const candidates = collectCandidates(value, kind, true);
  const originalName = idValue(firstValue(source, ["originalName", "fileName", "filename"]))
    ?? (kind === "file" ? idValue(firstValue(source, ["name", "title"])) : null);
  const mime = textValue(firstValue(source, ["declaredMime", "mimeType", "mime", "contentType"]));
  const size = declaredSize(firstValue(source, ["declaredSize", "fileSize", "size"]));
  const metadata = safeRaw(source);
  if (kind === "sticker") {
    const identity = stickerIdentity(value);
    if (identity) {
      metadata.stickerId = metadata.stickerId ?? identity.id;
      metadata.catId = metadata.catId ?? identity.catId;
      if (metadata.type === undefined) metadata.type = 1;
    } else if (stickerPhotoContent(value)) {
      metadata.stickerPhoto = true;
    }
  }
  return {
    kind,
    scope,
    ordinal,
    candidates,
    originalName,
    declaredMime: mime,
    declaredSize: size,
    metadata,
  };
}

function mediaSignature(item) {
  return canonicalJson([item.kind, item.candidates, item.originalName]);
}

function addMedia(target, value, forcedKind, scope, seen) {
  const kind = forcedKind ?? inferMediaKind(value);
  if (!kind || !MEDIA_KINDS.has(kind)) return;
  if (!isObject(value) && typeof value !== "string") return;
  const item = mediaItem(value, kind, scope, target.length);
  const signature = mediaSignature(item);
  if (seen.has(signature)) return;
  seen.add(signature);
  target.push(item);
}

function parseAttach(value) {
  if (isObject(value)) return value;
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return null;
  try {
    const parsed = JSON.parse(trimmed);
    return parsed;
  } catch {
    return null;
  }
}

function mediaCollections(value) {
  if (!isObject(value)) return [];
  const collections = [];
  for (const key of ["media", "attachments", "files", "images", "videos", "audios"]) {
    if (Array.isArray(value[key])) collections.push(value[key]);
  }
  return collections;
}

function normalizeQuote(data) {
  const quote = firstValue(data, ["quote", "quotedMessage"]);
  if (!isObject(quote)) return null;
  const attach = parseAttach(firstValue(quote, ["attach", "content", "media"]));
  const quoteMedia = [];
  const seen = new Set();
  const forcedKind = inferMediaKind(quote) ?? inferMediaKind(attach);
  for (const collection of mediaCollections(quote)) {
    for (const item of collection) addMedia(quoteMedia, item, inferMediaKind(item), "quote", seen);
  }
  if (attach) addMedia(quoteMedia, attach, forcedKind, "quote", seen);
  if (typeof attach === "string" && forcedKind) addMedia(quoteMedia, attach, forcedKind, "quote", seen);

  return {
    messageId: idValue(firstValue(quote, ["msgId", "messageId", "globalMsgId", "id"])),
    cliMsgId: idValue(firstValue(quote, ["cliMsgId", "clientMessageId"])),
    senderId: idValue(firstValue(quote, ["ownerId", "uidFrom", "senderId", "fromId"])),
    senderName: textValue(firstValue(quote, ["dName", "senderName", "displayName", "fromD"])),
    text: textValue(firstValue(quote, ["msg", "text", "message"])) ?? (typeof attach === "string" ? attach : null),
    media: quoteMedia,
  };
}

function normalizeMedia(input, data, kind) {
  const media = [];
  const seen = new Set();
  const content = data.content;
  if (MEDIA_KINDS.has(kind)) addMedia(media, content, kind, "message", seen);
  for (const collection of mediaCollections(content)) {
    for (const item of collection) addMedia(media, item, inferMediaKind(item) ?? (MEDIA_KINDS.has(kind) ? kind : null), "message", seen);
  }
  for (const collection of mediaCollections(data)) {
    for (const item of collection) addMedia(media, item, inferMediaKind(item) ?? (MEDIA_KINDS.has(kind) ? kind : null), "message", seen);
  }
  return media;
}

function messageText(data) {
  if (typeof data.content === "string") return data.content;
  if (isObject(data.content)) {
    return textValue(firstValue(data.content, ["text", "message", "caption", "title", "description"]));
  }
  return textValue(firstValue(data, ["text", "message"]));
}

export function normalizeMessage(input, { accountId = null, selfUid = null } = {}) {
  const data = dataOf(input);
  const threadId = threadOf(input, data);
  const cliMsgId = idValue(firstValue(data, ["cliMsgId", "clientMessageId", "cmid"]));
  const senderId = senderOf(input, data, selfUid);
  const serverTsMs = normalizeTimestamp(firstValue(data, ["serverTsMs", "ts", "timestamp", "time", "createdAt", "created_at"]));
  const providedMessageId = idValue(firstValue(data, ["msgId", "messageId"]))
    ?? (isObject(input) ? idValue(firstValue(input, ["msgId", "messageId"])) : null);
  const messageId = providedMessageId ?? fallbackMessageId({
    accountId,
    threadId,
    cliMsgId,
    senderId,
    timestamp: serverTsMs,
    raw: safeRaw(input),
  });
  const kind = kindOfMessage(input, data);

  return {
    messageId,
    cliMsgId,
    threadId,
    threadKind: isGroupInput(input, data) ? "group" : "user",
    senderId,
    senderName: textValue(firstValue(data, ["dName", "senderName", "displayName", "name"])),
    isSelf: isSelfInput(input, selfUid),
    serverTsMs,
    kind,
    text: messageText(data),
    quote: normalizeQuote(data),
    media: normalizeMedia(input, data, kind),
  };
}

export function normalizeUndo(input, { accountId = null, selfUid = null } = {}) {
  const data = dataOf(input);
  const content = isObject(data.content) ? data.content : {};
  const threadId = threadOf(input, data);
  const senderId = senderOf(input, data, selfUid);
  const timestamp = normalizeTimestamp(firstValue(data, ["serverTsMs", "ts", "timestamp", "time", "createdAt"]));
  const targets = [];
  if (Array.isArray(data.content)) {
    for (const item of data.content) {
      if (!isObject(item)) continue;
      const messageId = idValue(firstValue(item, ["globalDelMsgId", "globalMsgId", "gMsgID", "msgId"]));
      const cliMsgId = idValue(firstValue(item, ["clientDelMsgId", "cliMsgId", "clientMessageId"]));
      if (messageId || cliMsgId) targets.push({ messageId, cliMsgId });
    }
  }
  if (targets.length === 0) {
    const realMsgId = idValue(firstValue(data, ["realMsgId"]));
    const messageId = idValue(firstValue(content, ["globalDelMsgId", "globalMsgId", "gMsgID", "gMsgId"]))
      ?? (realMsgId && realMsgId !== "0" ? realMsgId : null);
    const cliMsgId = idValue(firstValue(content, ["clientDelMsgId", "cliMsgId", "clientMessageId"]))
      ?? idValue(firstValue(data, ["cliMsgId", "clientMessageId"]));
    if (messageId || cliMsgId) targets.push({ messageId, cliMsgId });
  }
  if (targets.length === 0) {
    const messageId = idValue(firstValue(data, ["msgId", "messageId"]))
      ?? (isObject(input) ? idValue(firstValue(input, ["msgId", "messageId"])) : null)
      ?? idValue(firstValue(data, ["cliMsgId", "clientMessageId"]));
    const cliMsgId = idValue(firstValue(data, ["cliMsgId", "clientMessageId"]));
    if (messageId || cliMsgId) targets.push({ messageId, cliMsgId });
  }
  const primary = targets[0] || { messageId: null, cliMsgId: null };
  const messageId = primary.messageId ?? primary.cliMsgId ?? fallbackMessageId({
    accountId,
    threadId,
    cliMsgId: primary.cliMsgId,
    senderId,
    timestamp,
    raw: safeRaw(input),
  });
  return {
    messageId,
    cliMsgId: primary.cliMsgId,
    targets,
    threadId,
    threadKind: isGroupInput(input, data) ? "group" : "user",
    senderId,
    senderName: textValue(firstValue(data, ["dName", "senderName", "displayName", "name"])),
    isSelf: isSelfInput(input, selfUid),
    occurredAtMs: timestamp ?? Date.now(),
  };
}

const REACTION_EMOJI_MAP = {
  "/-heart": "❤️",
  "/-strong": "👍",
  ":>": "😂",
  ":))": "🤣",
  ":o": "😮",
  ":-o": "😮",
  ":-((": "😭",
  ":((": "😢",
  ":-h": "😡",
  ":-*": "😘",
  ":')": "🥲",
  "/-shit": "💩",
  "/-rose": "🌹",
  "/-break": "💔",
  "/-weak": "👎",
  ";xx": "😍",
  "/-ok": "👌",
  "/-v": "✌️",
  "/-thanks": "🙏",
  "/-loveu": "🥰",
  "/-bd": "🎂",
  "/-beer": "🍻",
  ":handclap": "👏",
};

export function mapReactionIcon(icon) {
  if (typeof icon !== "string") return "";
  const trimmed = icon.trim();
  if (!trimmed) return "";
  return REACTION_EMOJI_MAP[trimmed] || trimmed;
}

export function extractMentions(input) {
  const data = dataOf(input);
  const rawMentions = Array.isArray(data.mentions)
    ? data.mentions
    : (Array.isArray(input?.mentions) ? input.mentions : []);
  const mentions = [];
  for (const item of rawMentions) {
    if (!isObject(item)) continue;
    const uid = idValue(item.uid ?? item.userId);
    const pos = Number.isInteger(item.pos) ? item.pos : null;
    const len = Number.isInteger(item.len) ? item.len : null;
    if (pos === null || len === null || len <= 0) continue;
    mentions.push({
      uid: uid || "",
      pos,
      len,
      type: Number.isInteger(item.type) ? item.type : 0,
    });
  }
  return mentions;
}

export function normalizeReaction(input, { selfUid = null } = {}) {
  const data = dataOf(input);
  const content = isObject(data.content) ? data.content : {};
  const rMsgList = Array.isArray(content.rMsg) ? content.rMsg : [];
  const firstRef = isObject(rMsgList[0]) ? rMsgList[0] : {};
  const messageId = idValue(firstValue(firstRef, ["gMsgID", "gMsgId", "msgId", "messageId"]))
    ?? idValue(firstValue(data, ["msgId", "messageId"]));
  const rawIcon = textValue(firstValue(content, ["rIcon"])) ?? textValue(firstValue(data, ["rIcon"])) ?? "";
  const emoji = mapReactionIcon(rawIcon);
  const rType = typeof content.rType === "number" ? content.rType : 0;
  const senderId = senderOf(input, data, selfUid) ?? "";
  const threadId = threadOf(input, data) ?? "";
  const occurredAtMs = normalizeTimestamp(firstValue(data, ["serverTsMs", "ts", "timestamp", "time", "createdAt"])) ?? Date.now();
  const isRemove = !rawIcon || rType < 0;
  return {
    messageId,
    threadId,
    senderId,
    senderName: textValue(firstValue(data, ["dName", "senderName", "displayName"])) ?? "",
    icon: emoji,
    rawIcon,
    isRemove,
    isSelf: isSelfInput(input, selfUid),
    occurredAtMs,
  };
}

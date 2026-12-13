import { ThreadType } from "zca-js";
import { extractMentions, normalizeMessage, normalizeTimestamp } from "./normalizer.js";

const MSG_TYPE_BY_NUMBER = new Map([
  [1, "webchat"],
  [31, "chat.voice"],
  [32, "chat.photo"],
  [36, "chat.sticker"],
  [37, "chat.doodle"],
  [38, "chat.recommended"],
  [43, "chat.location.new"],
  [44, "chat.video.msg"],
  [46, "share.file"],
  [49, "chat.gif"],
]);

export function parseContent(content) {
  if (typeof content !== "string") return content;
  const trimmed = content.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return content;
  try {
    return JSON.parse(trimmed);
  } catch {
    return content;
  }
}

export function normalizeCloudHistoryMessage(message, options = {}) {
  const normalized = normalizeMessage(message, options);
  const mentions = extractMentions(message);
  if (mentions.length > 0) normalized.mentions = mentions;
  return normalized;
}

export async function collectCloudHistory(
  api,
  groupId,
  { maxPages = 50, maxMessages, from, localMsgIds = [], onPage, shouldCancel } = {},
) {
  const pageLimit = Math.max(1, Math.min(Number(maxPages) || 50, 200));
  const messageLimit = Number.isSafeInteger(maxMessages) && maxMessages >= 0 ? maxMessages : Infinity;
  const fromMs = Number.isSafeInteger(from) && from >= 0 ? from : undefined;
  const messages = [];
  const seen = new Set();
  let cursor;
  let isOld = false;
  let pages = 0;
  let hasMore = false;
  while (pages < pageLimit && messages.length < messageLimit) {
    if (shouldCancel?.()) break;
    const page = await api.getCloudMessage(groupId, cursor, { isOld, localMsgIds });
    if (shouldCancel?.()) break;
    const pageMessages = Array.isArray(page?.groupMsgs) ? page.groupMsgs : [];
    const unique = [];
    for (const message of pageMessages) {
      if (messages.length + unique.length >= messageLimit) break;
      const data = message?.data ?? message ?? {};
      const msgId = data.msgId;
      const key = String((msgId !== undefined && msgId !== null && String(msgId) !== "0" ? msgId : data.cliMsgId) ?? "");
      if (!key || seen.has(key)) continue;
      const timestamp = normalizeTimestamp(data.serverTsMs ?? data.ts ?? data.timestamp ?? data.time);
      if (fromMs !== undefined && timestamp !== null && timestamp < fromMs) continue;
      seen.add(key);
      unique.push(message);
    }
    messages.push(...unique);
    pages += 1;
    const nextCursor = page?.lastMsgId ?? cursor;
    const canAdvance = Boolean(nextCursor) && nextCursor !== cursor
      && !(unique.length === 0 && page?.isFiltered);
    hasMore = Boolean(page?.hasMore) && canAdvance;
    isOld = Boolean(page?.isOld);
    await onPage?.({
      page,
      messages: unique,
      total: messages.length,
      pages,
      cursor: nextCursor,
      hasMore,
    });
    if (!hasMore) break;
    cursor = nextCursor;
  }
  return { messages, total: messages.length, pages, lastMsgId: cursor ?? null, isOld, hasMore };
}

export async function collectPhoneHistory(api, options = {}) {
  const progress = [];
  const result = await api.syncMessages({
    ...options,
    onProgress: (event) => {
      progress.push(event);
      options.onProgress?.(event);
    },
  });
  return { ...result, progress };
}

export function normalizeSyncHistoryConversation(conversation, options = {}) {
  const threadId = conversation.threadId ? String(conversation.threadId) : "";
  const threadKind = conversation.type === ThreadType.Group ? "group" : "user";
  const messages = [];
  for (const message of conversation.messages ?? []) {
    const msgId = message.msgId && message.msgId !== "0" ? String(message.msgId) : undefined;
    const data = {
      msgId,
      cliMsgId: message.cliMsgId ? String(message.cliMsgId) : undefined,
      uidFrom: message.uidFrom ?? undefined,
      idTo: threadId || undefined,
      ts: message.ts,
      msgType: MSG_TYPE_BY_NUMBER.get(Number(message.msgType)) ?? String(message.msgType ?? ""),
      content: parseContent(message.content),
      mentions: message.meta?.mentions,
      quote: message.meta?.quote,
      attachments: Array.isArray(message.meta?.attachs) ? message.meta.attachs : undefined,
    };
    const normalized = normalizeMessage(
      {
        threadId: threadId || undefined,
        isGroup: threadKind === "group",
        data,
      },
      options,
    );
    normalized.threadId = threadId;
    normalized.threadKind = threadKind;
    normalized.cliMsgId = data.cliMsgId ?? null;
    const mentions = extractMentions({ data });
    if (mentions.length > 0) normalized.mentions = mentions;
    messages.push(normalized);
  }
  return messages;
}

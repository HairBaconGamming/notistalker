import assert from "node:assert/strict";
import test from "node:test";
import { extractMentions, isDeleteMessage, normalizeMessage, normalizeReaction, normalizeTimestamp, normalizeUndo, safeRaw } from "../src/normalizer.js";

function incoming(data, extra = {}) {
  return {
    type: 0,
    threadId: data.uidFrom === "0" ? data.idTo : data.uidFrom,
    isSelf: data.uidFrom === "0",
    data,
    ...extra,
  };
}

test("normalizer preserves text and core message fields", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-1",
    cliMsgId: "c-1",
    uidFrom: "user-2",
    idTo: "user-1",
    dName: "Alice",
    ts: "1700000000",
    msgType: "webchat",
    content: "Hello world",
  }), { accountId: "account-1", selfUid: "user-1" });

  assert.deepEqual(normalized, {
    messageId: "m-1",
    cliMsgId: "c-1",
    threadId: "user-2",
    threadKind: "user",
    senderId: "user-2",
    senderName: "Alice",
    isSelf: false,
    serverTsMs: 1_700_000_000_000,
    kind: "text",
    text: "Hello world",
    quote: null,
    media: [],
  });
});

test("normalizer preserves HD image candidate order and metadata", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-image",
    uidFrom: "user-2",
    ts: 1_700_000_000_123,
    msgType: "chat.photo",
    content: {
      title: "Photo",
      hdUrl: "https://media.example/hd.jpg",
      normalUrl: "https://media.example/normal.jpg",
      url: "https://media.example/url.jpg",
      href: "https://media.example/href.jpg",
      thumb: "https://media.example/thumb.jpg",
      fileUrl: "https://media.example/file.jpg",
      width: 1920,
      height: 1080,
    },
  }));

  assert.equal(normalized.kind, "image");
  assert.equal(normalized.text, "Photo");
  assert.equal(normalized.media.length, 1);
  assert.deepEqual(normalized.media[0], {
    kind: "image",
    scope: "message",
    ordinal: 0,
    candidates: [
      "https://media.example/hd.jpg",
      "https://media.example/normal.jpg",
      "https://media.example/url.jpg",
      "https://media.example/href.jpg",
      "https://media.example/thumb.jpg",
      "https://media.example/file.jpg",
    ],
    originalName: null,
    declaredMime: null,
    declaredSize: null,
    metadata: {
      fileUrl: "https://media.example/file.jpg",
      hdUrl: "https://media.example/hd.jpg",
      height: 1080,
      href: "https://media.example/href.jpg",
      normalUrl: "https://media.example/normal.jpg",
      thumb: "https://media.example/thumb.jpg",
      title: "Photo",
      url: "https://media.example/url.jpg",
      width: 1920,
    },
  });
});

test("normalizer handles direct and constructed sticker URLs", () => {
  const direct = normalizeMessage(incoming({
    msgId: "m-direct",
    uidFrom: "user-2",
    msgType: "chat.sticker",
    content: { stickerId: "s-1", catId: "c-1", url: "https://media.example/sticker.webp" },
  }));
  assert.deepEqual(direct.media[0].candidates, ["https://media.example/sticker.webp"]);

  const constructed = normalizeMessage(incoming({
    msgId: "m-constructed",
    uidFrom: "user-2",
    msgType: "chat.sticker",
    content: { stickerId: "sticker id", catId: "cat/1" },
  }));
  assert.deepEqual(constructed.media[0].candidates, [
    "https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?eid=sticker%20id&cid=cat%2F1",
  ]);
  assert.equal(constructed.media[0].metadata.stickerId, "sticker id");
});

test("normalizer recovers sticker identity when the client labels it as a photo", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-photo-sticker",
    uidFrom: "user-2",
    msgType: "chat.photo",
    content: {
      stickerId: "12",
      catId: "34",
      url: "https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?eid=12&cid=34",
    },
  }));
  assert.equal(normalized.kind, "sticker");
  assert.equal(normalized.media[0].kind, "sticker");
  assert.equal(normalized.media[0].metadata.stickerId, "12");
  assert.equal(normalized.media[0].metadata.catId, "34");
});

test("normalizer derives sticker identity from a Zalo sticker URL", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-url-sticker",
    uidFrom: "user-2",
    msgType: "chat.photo",
    content: { url: "https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?eid=99&cid=88" },
  }));
  assert.equal(normalized.kind, "sticker");
  assert.equal(normalized.media[0].kind, "sticker");
  assert.equal(String(normalized.media[0].metadata.stickerId), "99");
  assert.equal(String(normalized.media[0].metadata.catId), "88");
});

test("normalizer keeps regular photos as images", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-photo",
    uidFrom: "user-2",
    msgType: "chat.photo",
    content: { photoId: "p-1", url: "https://media.example/photo.jpg" },
  }));
  assert.equal(normalized.kind, "image");
  assert.equal(normalized.media[0].kind, "image");
});

test("normalizer treats a Zalo sticker photo as a sticker", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-sticker-photo",
    uidFrom: "user-2",
    msgType: "chat.photo",
    content: {
      href: "https://photo-stal-26.zdn.vn/no/x/sticker.jpg",
      thumb: "https://photo-stal-26.zdn.vn/no/x/sticker.jpg",
      params: JSON.stringify({
        width: 349,
        height: 361,
        contentId: "18424539bd4d054c4aea1dc5ac1ee96e",
        tracking: JSON.stringify({ source: 7, contentID: "18424539bd4d054c4aea1dc5ac1ee96e" }),
      }),
    },
  }));
  assert.equal(normalized.kind, "sticker");
  assert.equal(normalized.media[0].kind, "sticker");
  assert.equal(normalized.media[0].metadata.stickerPhoto, true);
  assert.deepEqual(normalized.media[0].candidates, ["https://photo-stal-26.zdn.vn/no/x/sticker.jpg"]);
});

test("normalizer treats a small square photo without HD variants as a sticker", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-small-square",
    uidFrom: "user-2",
    msgType: "chat.photo",
    content: {
      href: "https://photo-stal-20.zdn.vn/no/x/small.jpg",
      params: JSON.stringify({ width: 374, height: 335 }),
    },
  }));
  assert.equal(normalized.kind, "sticker");
  assert.equal(normalized.media[0].metadata.stickerPhoto, true);
});

test("normalizer keeps a large photo with HD variants as an image", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-large-photo",
    uidFrom: "user-2",
    msgType: "chat.photo",
    content: {
      href: "https://photo-stal-1.zdn.vn/no/x/big.jpg",
      params: JSON.stringify({
        sendSource: 301,
        rawUrl: "https://photo-stal-1.zdn.vn/no/x/big.jpg",
        hd: "https://photo-stal-1.zdn.vn/no/x/big.jpg",
        width: 1672,
        height: 941,
      }),
    },
  }));
  assert.equal(normalized.kind, "image");
  assert.equal(normalized.media[0].kind, "image");
  assert.equal(normalized.media[0].metadata.stickerPhoto, undefined);
});

test("normalizer preserves file, video, and audio candidates and declarations", () => {
  const file = normalizeMessage(incoming({
    msgId: "m-file",
    uidFrom: "user-2",
    msgType: "share.file",
    content: {
      fileName: "report.pdf",
      fileUrl: "https://media.example/report.pdf",
      href: "https://media.example/report-alt.pdf",
      mimeType: "application/pdf",
      fileSize: "2048",
    },
  }));
  assert.equal(file.kind, "file");
  assert.equal(file.media[0].originalName, "report.pdf");
  assert.equal(file.media[0].declaredMime, "application/pdf");
  assert.equal(file.media[0].declaredSize, 2048);
  assert.deepEqual(file.media[0].candidates, [
    "https://media.example/report.pdf",
    "https://media.example/report-alt.pdf",
  ]);

  const video = normalizeMessage(incoming({
    msgId: "m-video",
    uidFrom: "user-2",
    msgType: "chat.video.msg",
    content: {
      videoUrl: "https://media.example/video.mp4",
      hdUrl: "https://media.example/video-hd.mp4",
      normalUrl: "https://media.example/video-normal.mp4",
      url: "https://media.example/video-url.mp4",
      href: "https://media.example/video-href.mp4",
      fileUrl: "https://media.example/video-file.mp4",
      thumb: "https://media.example/video.jpg",
      duration: 12,
    },
  }));
  assert.equal(video.kind, "video");
  assert.deepEqual(video.media[0].candidates, [
    "https://media.example/video.mp4",
    "https://media.example/video-hd.mp4",
    "https://media.example/video-normal.mp4",
    "https://media.example/video-url.mp4",
    "https://media.example/video-href.mp4",
    "https://media.example/video-file.mp4",
  ]);
  assert.equal(video.media[0].metadata.thumb, "https://media.example/video.jpg");

  const audio = normalizeMessage(incoming({
    msgId: "m-audio",
    uidFrom: "user-2",
    msgType: "chat.voice",
    content: {
      audioUrl: "https://media.example/voice.aac",
      voiceUrl: "https://media.example/voice-alt.aac",
      url: "https://media.example/voice-url.aac",
      href: "https://media.example/voice-href.aac",
      fileUrl: "https://media.example/voice-file.aac",
    },
  }));
  assert.equal(audio.kind, "audio");
  assert.deepEqual(audio.media[0].candidates, [
    "https://media.example/voice.aac",
    "https://media.example/voice-alt.aac",
    "https://media.example/voice-url.aac",
    "https://media.example/voice-href.aac",
    "https://media.example/voice-file.aac",
  ]);
});

test("normalizer preserves quoted text and quoted media", () => {
  const normalized = normalizeMessage(incoming({
    msgId: "m-quote",
    uidFrom: "user-2",
    ts: "1700000001",
    msgType: "webchat",
    content: "Reply",
    quote: {
      ownerId: "user-3",
      globalMsgId: "q-global",
      cliMsgId: 42,
      msg: "Quoted text",
      attach: JSON.stringify({
        type: "image",
        hdUrl: "https://media.example/quote-hd.jpg",
        normalUrl: "https://media.example/quote-normal.jpg",
        url: "https://media.example/quote.jpg",
      }),
    },
  }));

  assert.equal(normalized.quote.messageId, "q-global");
  assert.equal(normalized.quote.cliMsgId, "42");
  assert.equal(normalized.quote.senderId, "user-3");
  assert.equal(normalized.quote.text, "Quoted text");
  assert.equal(normalized.quote.media[0].scope, "quote");
  assert.equal(normalized.quote.media[0].ordinal, 0);
  assert.deepEqual(normalized.quote.media[0].candidates, [
    "https://media.example/quote-hd.jpg",
    "https://media.example/quote-normal.jpg",
    "https://media.example/quote.jpg",
  ]);
});

test("normalizer marks malformed events unknown without dropping fields", () => {
  assert.equal(normalizeMessage(null).kind, "unknown");
  const normalized = normalizeMessage({ data: { msgId: "m-bad", uidFrom: "user-2", content: 17 } });
  assert.equal(normalized.kind, "unknown");
  assert.equal(normalized.messageId, "m-bad");
  assert.equal(normalized.text, null);
  assert.deepEqual(normalized.media, []);
});

test("normalizer detects self messages and normalizes timestamp units", () => {
  const byFlag = normalizeMessage(incoming({
    msgId: "m-self-flag",
    uidFrom: "user-2",
    ts: "1700000000",
    content: "self",
  }, { isSelf: true }));
  assert.equal(byFlag.isSelf, true);

  const byUid = normalizeMessage(incoming({
    msgId: "m-self-uid",
    uidFrom: "user-1",
    ts: 1_700_000_000_999,
    content: "self",
  }), { selfUid: "user-1" });
  assert.equal(byUid.isSelf, true);
  assert.equal(byUid.serverTsMs, 1_700_000_000_999);
  assert.equal(normalizeTimestamp("1700000000"), 1_700_000_000_000);
  assert.equal(normalizeTimestamp(1_700_000_000_000), 1_700_000_000_000);
  assert.equal(normalizeTimestamp("not-a-time"), null);
  assert.equal(normalizeMessage(incoming({ msgId: "m-no-ts", uidFrom: "user-2", content: "accepted" })).serverTsMs, null);
});

test("normalizer creates a deterministic fallback message ID", () => {
  const first = normalizeMessage({
    threadId: "thread-1",
    data: { cliMsgId: "cli-1", uidFrom: "user-2", ts: "1700000000", content: { b: 2, a: 1 } },
  }, { accountId: "account-1" });
  const second = normalizeMessage({
    data: { content: { a: 1, b: 2 }, ts: "1700000000", uidFrom: "user-2", cliMsgId: "cli-1" },
    threadId: "thread-1",
  }, { accountId: "account-1" });

  assert.match(first.messageId, /^[0-9a-f]{64}$/);
  assert.equal(first.messageId, second.messageId);
  assert.equal(first.kind, "unknown");
  const withRealId = normalizeMessage({ data: { realMsgId: "not-the-msg-id", cliMsgId: "cli-1", uidFrom: "user-2", ts: "1700000000", content: { a: 1, b: 2 } } }, { accountId: "account-1" });
  assert.match(withRealId.messageId, /^[0-9a-f]{64}$/);
  assert.notEqual(withRealId.messageId, "not-the-msg-id");
});

test("normalizer preserves raw input safely and normalizes undo", () => {
  const raw = { data: { content: "raw" }, extra: 1n };
  raw.self = raw;
  const preserved = safeRaw(raw);
  assert.equal(preserved.data.content, "raw");
  assert.equal(preserved.extra, "1");
  assert.equal(preserved.self, "[Circular]");
  assert.doesNotThrow(() => JSON.stringify(preserved));

  const undo = normalizeUndo({
    threadId: "thread-1",
    isGroup: true,
    isSelf: false,
    data: {
      msgId: "undo-event-1",
      cliMsgId: "undo-client-1",
      uidFrom: "user-2",
      dName: "Người gửi",
      ts: "1700000005",
      content: { globalMsgId: "original-1", cliMsgId: "original-client-1", deleteMsg: 0 },
    },
  }, { accountId: "account-1", selfUid: "self-1" });
  assert.equal(undo.messageId, "original-1");
  assert.equal(undo.cliMsgId, "original-client-1");
  assert.equal(undo.threadId, "thread-1");
  assert.equal(undo.threadKind, "group");
  assert.equal(undo.senderId, "user-2");
  assert.equal(undo.senderName, "Người gửi");
  assert.equal(undo.isSelf, false);
  assert.equal(undo.occurredAtMs, 1_700_000_005_000);
  assert.deepEqual(undo.targets, [{ messageId: "original-1", cliMsgId: "original-client-1" }]);
});

test("normalizer resolves undo target IDs before notification IDs", () => {
  const selfMessage = normalizeMessage({
    data: { msgId: "self-direct", uidFrom: "0", idTo: "peer-1", ts: "1700000000", content: "self" },
  }, { selfUid: "self-1" });
  assert.equal(selfMessage.threadId, "peer-1");
  assert.equal(selfMessage.senderId, "self-1");
  assert.equal(selfMessage.isSelf, true);

  const primary = normalizeUndo({
    data: { msgId: "notification-1", cliMsgId: "notification-client-1", content: { globalMsgId: "global-1", gMsgID: "global-2", cliMsgId: "target-client-1" } },
  });
  assert.equal(primary.messageId, "global-1");
  assert.equal(primary.cliMsgId, "target-client-1");
  assert.equal(normalizeUndo({ data: { content: { globalMsgId: 99, gMsgID: 100, cliMsgId: "client-2" } } }).messageId, "99");
  assert.equal(normalizeUndo({ data: { content: { gMsgID: "global-2", cliMsgId: "client-2" } } }).messageId, "global-2");
  assert.equal(normalizeUndo({ data: { cliMsgId: "client-1", content: { cliMsgId: "client-2" } } }).messageId, "client-2");
  assert.equal(normalizeUndo({ data: { content: { cliMsgId: "client-2" } } }).messageId, "client-2");
});

test("normalizer treats chat.delete placeholders as undo events with original targets", () => {
  const input = {
    threadId: "group-1",
    data: {
      msgId: "delete-placeholder-1",
      cliMsgId: "delete-placeholder-client-1",
      uidFrom: "admin-1",
      ts: "1700000011",
      msgType: "chat.delete",
      content: [{
        globalDelMsgId: "original-1",
        clientDelMsgId: "original-client-1",
        destId: "group-1",
        uidTo: "group-1",
      }],
    },
  };
  assert.equal(isDeleteMessage(input), true);
  const normalized = normalizeUndo(input, { selfUid: "self-1" });
  assert.equal(normalized.messageId, "original-1");
  assert.equal(normalized.cliMsgId, "original-client-1");
  assert.equal(normalized.threadId, "group-1");
  assert.equal(normalized.senderId, "admin-1");
  assert.deepEqual(normalized.targets, [{ messageId: "original-1", cliMsgId: "original-client-1" }]);
});

test("normalizer preserves object-form admin delete target IDs", () => {
  const input = {
    threadId: "group-1",
    data: {
      msgId: "delete-notification-1",
      cliMsgId: "delete-notification-client-1",
      msgType: "chat.delete",
      content: { globalDelMsgId: "original-1", clientDelMsgId: "original-client-1" },
    },
  };
  assert.equal(isDeleteMessage(input), true);
  const normalized = normalizeUndo(input);
  assert.equal(normalized.messageId, "original-1");
  assert.equal(normalized.cliMsgId, "original-client-1");
  assert.deepEqual(normalized.targets, [{ messageId: "original-1", cliMsgId: "original-client-1" }]);
});

test("normalizer extracts mentions and maps reactions", () => {
  const mentions = extractMentions({
    data: {
      mentions: [
        { uid: "u-1", pos: 0, len: 9, type: 0 },
        { uid: "u-2", pos: 10, len: 0, type: 0 },
      ],
    },
  });
  assert.deepEqual(mentions, [{ uid: "u-1", pos: 0, len: 9, type: 0 }]);

  const reaction = normalizeReaction({
    threadId: "group-1",
    isGroup: true,
    isSelf: false,
    data: {
      uidFrom: "user-2",
      dName: "Nguyễn Minh Anh",
      ts: "1700000010",
      content: {
        rMsg: [{ gMsgID: "msg-100", cMsgID: "c-100", msgType: 1 }],
        rIcon: "/-heart",
        rType: 5,
      },
    },
  }, { selfUid: "self-1" });
  assert.equal(reaction.messageId, "msg-100");
  assert.equal(reaction.icon, "❤️");
  assert.equal(reaction.isRemove, false);
  assert.equal(reaction.senderId, "user-2");
});

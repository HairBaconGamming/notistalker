import assert from "node:assert/strict";
import test from "node:test";
import { ThreadType } from "zca-js";
import { collectCloudHistory, normalizeCloudHistoryMessage, normalizeSyncHistoryConversation } from "../src/history.js";

test("cloud history messages reuse the live normalizer", () => {
  const normalized = normalizeCloudHistoryMessage({
    type: ThreadType.Group,
    threadId: "group-1",
    isGroup: true,
    data: {
      msgId: "cloud-1",
      cliMsgId: "client-1",
      uidFrom: "user-2",
      idTo: "group-1",
      ts: "1700000000",
      msgType: "chat.photo",
      content: { title: "Ảnh", href: "https://photo.example/image.jpg", thumb: "https://photo.example/thumb.jpg" },
    },
  }, { accountId: "account-1", selfUid: "self-1" });
  assert.equal(normalized.messageId, "cloud-1");
  assert.equal(normalized.threadId, "group-1");
  assert.equal(normalized.threadKind, "group");
  assert.equal(normalized.kind, "image");
  assert.deepEqual(normalized.media[0].candidates, ["https://photo.example/image.jpg", "https://photo.example/thumb.jpg"]);
});

test("cloud collection paginates, deduplicates and respects limits", async () => {
  const pages = [
    { groupMsgs: [{ data: { msgId: "1", ts: "1700000000" } }, { data: { msgId: "2", ts: "1700000001" } }], lastMsgId: "2", hasMore: 1, isOld: 0 },
    { groupMsgs: [{ data: { msgId: "2", ts: "1700000001" } }, { data: { msgId: "3", ts: "1700000002" } }], lastMsgId: "3", hasMore: 0, isOld: 1 },
  ];
  const calls = [];
  const result = await collectCloudHistory({
    getCloudMessage: async (groupId, cursor, options) => {
      calls.push({ groupId, cursor, options });
      return pages[cursor ? 1 : 0];
    },
  }, "group-1", { maxMessages: 1, from: 1700000001000 });
  assert.equal(result.total, 1);
  assert.equal(result.messages[0].data.msgId, "2");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].options.isOld, false);
});

test("phone sync normalizes text, media, GIF, mentions and quote", () => {
  const messages = normalizeSyncHistoryConversation({
    threadId: "group-1",
    type: ThreadType.Group,
    messages: [
      { msgId: "100", cliMsgId: "200", uidFrom: "user-2", ts: 1700000000000, msgType: 1, content: "Xin chào" },
      {
        msgId: "101",
        cliMsgId: "201",
        uidFrom: "self-1",
        ts: 1700000001000,
        msgType: 32,
        content: JSON.stringify({ title: "Ảnh", href: "https://photo.example/image.jpg", thumb: "https://photo.example/thumb.jpg" }),
        meta: {
          mentions: [{ uid: "user-3", pos: 0, len: 5, type: 0 }],
          quote: { ownerId: "user-2", globalMsgId: 99, cliMsgId: 199, msg: "Trích dẫn", attach: "" },
        },
      },
      {
        msgId: "102",
        cliMsgId: "202",
        uidFrom: "user-2",
        ts: 1700000002000,
        msgType: 49,
        content: JSON.stringify({ href: "https://photo.example/animation.gif", thumb: "https://photo.example/animation.jpg" }),
      },
    ],
  }, { accountId: "account-1", selfUid: "self-1" });
  assert.equal(messages.length, 3);
  assert.equal(messages[0].kind, "text");
  assert.equal(messages[0].text, "Xin chào");
  assert.equal(messages[1].kind, "image");
  assert.equal(messages[1].isSelf, true);
  assert.deepEqual(messages[1].mentions, [{ uid: "user-3", pos: 0, len: 5, type: 0 }]);
  assert.equal(messages[1].quote.messageId, "99");
  assert.equal(messages[2].kind, "image");
  assert.deepEqual(messages[2].media[0].candidates, ["https://photo.example/animation.gif", "https://photo.example/animation.jpg"]);
});

test("phone sync recovers image URLs from attachs and never treats photos as voice", () => {
  const messages = normalizeSyncHistoryConversation({
    threadId: "group-1",
    type: ThreadType.Group,
    messages: [
      {
        msgId: "301",
        cliMsgId: "401",
        uidFrom: "user-2",
        ts: 1700000003000,
        msgType: 31,
        content: "/storage/emulated/0/Android/data/com.zing.zalo/cache/zalo/downloads/temp_file/photo.png",
        meta: {
          attachs: [
            {
              href: "https://photo-stal-26.zdn.vn/no/photo.jpg",
              thumb: "https://photo-stal-26.zdn.vn/no/thumb.jpg",
              params: "{\"width\":349,\"height\":361}",
            },
          ],
        },
      },
      {
        msgId: "302",
        cliMsgId: "402",
        uidFrom: "user-2",
        ts: 1700000004000,
        msgType: 31,
        content: "https://photo-stal-20.zdn.vn/no/direct.jpg",
      },
    ],
  }, { accountId: "account-1", selfUid: "self-1" });

  assert.equal(messages[0].kind, "image");
  assert.deepEqual(messages[0].media[0].candidates, [
    "https://photo-stal-26.zdn.vn/no/photo.jpg",
    "https://photo-stal-26.zdn.vn/no/thumb.jpg",
  ]);
  assert.ok(!messages[0].media[0].candidates.some((url) => url.startsWith("/storage/")));
  assert.equal(messages[1].kind, "image");
  assert.deepEqual(messages[1].media[0].candidates, ["https://photo-stal-20.zdn.vn/no/direct.jpg"]);
});

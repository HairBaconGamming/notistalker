import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { mkdtemp, mkdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { RateLimiter, SessionManager } from "../src/session.js";

function harness() {
  const state = { apis: [], active: new Set() };

  class FakeListener extends EventEmitter {
    constructor() {
      super();
      this.ctx = { uid: "self-1", loginInfo: { displayName: "Self Account" } };
      this.started = false;
    }

    start() {
      if (this.started) return;
      this.started = true;
      state.active.add(this);
    }

    stop() {
      this.started = false;
      state.active.delete(this);
    }
  }

  class FakeZalo {
    async login() {
      return this.api();
    }

    api() {
      const api = { listener: new FakeListener() };
      state.apis.push(api);
      return api;
    }
  }

  return { FakeZalo, state };
}

function virtualRateLimiter() {
  let clock = 1_700_000_000_000;
  const limiter = new RateLimiter({
    now: () => clock,
    setTimer: (callback, delay) => {
      clock += delay;
      queueMicrotask(callback);
      return null;
    },
  });
  return { limiter, now: () => clock };
}

function setApiMethod(api, name, implementation) {
  Object.defineProperty(api, name, { value: implementation, configurable: true, writable: true });
}

async function fixtureFor(t) {
  const root = await mkdtemp(join(tmpdir(), "notistalker-interaction-"));
  const attachmentRoot = join(root, "outbound");
  await mkdir(attachmentRoot);
  const { FakeZalo, state } = harness();
  const timing = virtualRateLimiter();
  const emitted = [];
  const archived = [];
  const manager = new SessionManager({
    accountId: "account-1",
    createZalo: () => new FakeZalo(),
    emit: async (event) => emitted.push(event),
    archive: async (event) => archived.push(event),
    attachmentRoot,
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => manager.shutdown());
  t.after(() => rm(root, { recursive: true, force: true }));
  await manager.beginCapture({
    requestId: "capture",
    captureStartedAtMs: timing.now(),
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  manager.rememberThread("user-2", "user");
  manager.rememberThread("group-1", "group");
  return { manager, api: state.apis[0], emitted, archived };
}

test("message.react sends the icon and remove sends the NONE reaction", async (t) => {
  const { manager, api, emitted } = await fixtureFor(t);
  const calls = [];
  setApiMethod(api, "addReaction", async (icon, dest) => {
    calls.push({ icon, dest });
    return { msgIds: [42] };
  });

  const reacted = await manager.reactMessage({
    requestId: "react-1",
    accountId: "account-1",
    threadId: "user-2",
    threadKind: "user",
    messageId: "9001",
    cliMsgId: "9000",
    icon: "/-heart",
  });
  assert.deepEqual(reacted.messageIds, ["42"]);
  assert.equal(calls[0].icon, "/-heart");
  assert.deepEqual(calls[0].dest, {
    data: { msgId: "9001", cliMsgId: "9000" },
    threadId: "user-2",
    type: 0,
  });
  const event = emitted.find((item) => item.type === "message.reaction_sent");
  assert.equal(event.icon, "/-heart");
  assert.equal(event.removed, false);

  await manager.reactMessage({
    requestId: "react-2",
    accountId: "account-1",
    threadId: "group-1",
    threadKind: "group",
    messageId: "9001",
    icon: "/-heart",
    remove: true,
  });
  assert.equal(calls[1].icon, "");
  assert.equal(calls[1].dest.data.cliMsgId, "9001");
  assert.equal(calls[1].dest.type, 1);

  await assert.rejects(
    manager.reactMessage({
      requestId: "react-3",
      accountId: "account-1",
      threadId: "user-2",
      threadKind: "user",
      messageId: "9001",
    }),
    (error) => error.code === "invalid_request",
  );
});

test("message.undo and message.delete call the matching APIs with validated ids", async (t) => {
  const { manager, api, emitted } = await fixtureFor(t);
  const undoArgs = [];
  const deleteArgs = [];
  setApiMethod(api, "undo", async (...args) => {
    undoArgs.push(args);
    return { status: 0 };
  });
  setApiMethod(api, "deleteMessage", async (...args) => {
    deleteArgs.push(args);
    return { status: 0 };
  });

  await manager.undoMessage({
    requestId: "undo-1",
    accountId: "account-1",
    threadId: "group-1",
    threadKind: "group",
    messageId: "7001",
    cliMsgId: "7000",
  });
  assert.deepEqual(undoArgs[0], [{ msgId: "7001", cliMsgId: "7000" }, "group-1", 1]);
  assert.ok(emitted.some((item) => item.type === "message.undone" && item.messageId === "7001"));

  await manager.deleteMessage({
    requestId: "delete-1",
    accountId: "account-1",
    threadId: "user-2",
    threadKind: "user",
    messageId: "7101",
    cliMsgId: "7100",
    senderId: "friend-9",
  });
  assert.deepEqual(deleteArgs[0], [{
    data: { msgId: "7101", cliMsgId: "7100", uidFrom: "friend-9" },
    threadId: "user-2",
    type: 0,
  }, true]);
  assert.ok(emitted.some((item) => item.type === "message.deleted" && item.onlyMe === true));

  await assert.rejects(
    manager.undoMessage({
      requestId: "undo-2",
      accountId: "account-1",
      threadId: "group-1",
      threadKind: "group",
      messageId: "",
      cliMsgId: "7000",
    }),
    (error) => error.code === "invalid_request",
  );
});

test("message.forward groups targets by thread kind and reports per-target results", async (t) => {
  const { manager, api, emitted } = await fixtureFor(t);
  const calls = [];
  setApiMethod(api, "forwardMessage", async (payload, threadIds, type) => {
    calls.push({ payload, threadIds, type });
    return {
      data: {
        msgInfos: threadIds.map((threadId, index) => ({
          grid: type === 1 ? threadId : undefined,
          toUid: type === 0 ? threadId : undefined,
          msgId: 5000 + index,
          cliMsgId: 6000 + index,
        })),
      },
    };
  });

  const result = await manager.forwardMessage({
    requestId: "forward-1",
    accountId: "account-1",
    messageId: "8001",
    ts: 1_700_000_500_000,
    targets: [
      { threadId: "user-2", threadKind: "user" },
      { threadId: "group-1", threadKind: "group" },
    ],
  });
  assert.equal(calls.length, 2);
  const userCall = calls.find((call) => call.type === 0);
  assert.deepEqual(userCall.threadIds, ["user-2"]);
  assert.deepEqual(userCall.payload.reference, { id: "8001", ts: 1_700_000_500_000, logSrcType: 1, fwLvl: 1 });
  assert.equal(result.success.length, 2);
  assert.deepEqual(result.fail, []);
  assert.ok(emitted.some((item) => item.type === "message.forwarded" && item.success.length === 2));

  await assert.rejects(
    manager.forwardMessage({
      requestId: "forward-2",
      accountId: "account-1",
      messageId: "8001",
      targets: [{ threadId: "stranger-1", threadKind: "user" }],
    }),
    (error) => error.code === "unknown_thread",
  );
  await assert.rejects(
    manager.forwardMessage({ requestId: "forward-3", accountId: "account-1", targets: [] }),
    (error) => error.code === "invalid_request",
  );
});

test("thread.seen forwards message metadata and thread.typing pings the thread", async (t) => {
  const { manager, api, emitted } = await fixtureFor(t);
  const seenCalls = [];
  const typingCalls = [];
  setApiMethod(api, "sendSeenEvent", async (...args) => {
    seenCalls.push(args);
    return { status: 0 };
  });
  setApiMethod(api, "sendTypingEvent", async (...args) => {
    typingCalls.push(args);
    return { status: 0 };
  });

  const seen = await manager.seenThread({
    requestId: "seen-1",
    accountId: "account-1",
    threadId: "group-1",
    threadKind: "group",
    messages: [
      { messageId: "11", cliMsgId: "10", senderId: "friend-9", ts: 1_700_000_000_000, msgType: "webchat" },
      { messageId: "0", cliMsgId: "0" },
    ],
  });
  assert.equal(seen.seen, 1);
  const [messages, type] = seenCalls[0];
  assert.equal(type, 1);
  assert.deepEqual(messages, [{
    msgId: "11",
    cliMsgId: "10",
    uidFrom: "friend-9",
    idTo: "group-1",
    msgType: "webchat",
    st: 0,
    at: 0,
    cmd: 0,
    ts: 1_700_000_000_000,
  }]);
  assert.ok(emitted.some((item) => item.type === "thread.seen" && item.messageIds[0] === "11"));

  await manager.typingThread({
    requestId: "typing-1",
    accountId: "account-1",
    threadId: "user-2",
    threadKind: "user",
  });
  assert.deepEqual(typingCalls[0], ["user-2", 0]);

  await assert.rejects(
    manager.seenThread({
      requestId: "seen-2",
      accountId: "account-1",
      threadId: "group-1",
      threadKind: "group",
      messages: [],
    }),
    (error) => error.code === "invalid_request",
  );
});

test("conversation pin, mute, archive and unread call their Zalo APIs", async (t) => {
  const { manager, api } = await fixtureFor(t);
  const calls = {};
  const record = (name) => async (...args) => {
    calls[name] = calls[name] ?? [];
    calls[name].push(args);
    return "";
  };
  for (const name of [
    "setPinnedConversations",
    "setMute",
    "updateArchivedChatList",
    "addUnreadMark",
    "removeUnreadMark",
  ]) {
    setApiMethod(api, name, record(name));
  }

  assert.equal((await manager.pinConversation({
    requestId: "pin-1", accountId: "account-1", threadId: "group-1", threadKind: "group", pinned: true,
  })).pinned, true);
  assert.deepEqual(calls.setPinnedConversations[0], [true, "group-1", 1]);

  await manager.muteConversation({
    requestId: "mute-1", accountId: "account-1", threadId: "user-2", threadKind: "user", muted: true, duration: 3600,
  });
  assert.deepEqual(calls.setMute[0], [{ duration: 3600, action: 1 }, "user-2", 0]);
  await manager.muteConversation({
    requestId: "mute-2", accountId: "account-1", threadId: "user-2", threadKind: "user", muted: false,
  });
  assert.deepEqual(calls.setMute[1], [{ action: 3 }, "user-2", 0]);

  await manager.archiveConversation({
    requestId: "archive-1", accountId: "account-1", threadId: "group-1", threadKind: "group", archived: true,
  });
  assert.deepEqual(calls.updateArchivedChatList[0], [true, { id: "group-1", type: 1 }]);

  await manager.markUnread({
    requestId: "unread-1", accountId: "account-1", threadId: "user-2", threadKind: "user", marked: true,
  });
  await manager.markUnread({
    requestId: "unread-2", accountId: "account-1", threadId: "user-2", threadKind: "user", marked: false,
  });
  assert.deepEqual(calls.addUnreadMark[0], ["user-2", 0]);
  assert.deepEqual(calls.removeUnreadMark[0], ["user-2", 0]);

  await assert.rejects(
    manager.muteConversation({
      requestId: "mute-3", accountId: "account-1", threadId: "user-2", threadKind: "user", muted: true, duration: 0,
    }),
    (error) => error.code === "invalid_request",
  );
  await assert.rejects(
    manager.pinConversation({
      requestId: "pin-2", accountId: "account-1", threadId: "user-2", threadKind: "user",
    }),
    (error) => error.code === "invalid_request",
  );
});

test("interaction commands reject unsupported APIs and unknown threads", async (t) => {
  const { manager, api } = await fixtureFor(t);
  await assert.rejects(
    manager.reactMessage({
      requestId: "react-x", accountId: "account-1", threadId: "user-2", threadKind: "user", messageId: "1", icon: "/-heart",
    }),
    (error) => error.code === "interaction_unavailable",
  );
  setApiMethod(api, "addReaction", async () => ({ msgIds: [] }));
  await assert.rejects(
    manager.reactMessage({
      requestId: "react-y", accountId: "account-1", threadId: "stranger-1", threadKind: "user", messageId: "1", icon: "/-heart",
    }),
    (error) => error.code === "unknown_thread",
  );
  await assert.rejects(
    manager.typingThread({
      requestId: "typing-x", accountId: "other-account", threadId: "user-2", threadKind: "user",
    }),
    (error) => error.code === "invalid_request",
  );
});

test("conversation.delete requires last message ids and calls deleteChat", async (t) => {
  const { manager, api, emitted } = await fixtureFor(t);
  const calls = [];
  setApiMethod(api, "deleteChat", async (...args) => {
    calls.push(args);
    return { status: 0 };
  });
  await manager.deleteConversation({
    requestId: "delete-chat-1",
    accountId: "account-1",
    threadId: "user-2",
    threadKind: "user",
    lastMessage: { ownerId: "friend-9", cliMsgId: "7200", globalMsgId: "7201" },
  });
  assert.deepEqual(calls[0], [{
    ownerId: "friend-9",
    cliMsgId: "7200",
    globalMsgId: "7201",
  }, "user-2", 0]);
  assert.ok(emitted.some((item) => item.type === "conversation.deleted" && item.threadId === "user-2"));

  await assert.rejects(
    manager.deleteConversation({
      requestId: "delete-chat-2",
      accountId: "account-1",
      threadId: "user-2",
      threadKind: "user",
      lastMessage: {},
    }),
    (error) => error.code === "invalid_request",
  );
});

test("conversation.labels merges checked ids into getLabels output", async (t) => {
  const { manager, api, emitted } = await fixtureFor(t);
  const updates = [];
  setApiMethod(api, "getLabels", async () => ({
    labelData: [
      { id: 1, text: "Khách", color: "#f00", conversations: ["user-9"] },
      { id: 2, text: "VIP", color: "#0f0", conversations: [] },
    ],
    version: 7,
  }));
  setApiMethod(api, "updateLabels", async (payload) => {
    updates.push(payload);
    return { status: 0 };
  });
  await manager.updateConversationLabels({
    requestId: "labels-1",
    accountId: "account-1",
    threadId: "user-2",
    threadKind: "user",
    labelIds: ["2"],
  });
  assert.deepEqual(updates[0], {
    labelData: [
      { id: 1, text: "Khách", color: "#f00", conversations: ["user-9"] },
      { id: 2, text: "VIP", color: "#0f0", conversations: ["user-2"] },
    ],
    version: 7,
  });
  assert.ok(emitted.some((item) => item.type === "conversation.labels_updated" && item.labelIds[0] === "2"));

  await assert.rejects(
    manager.updateConversationLabels({
      requestId: "labels-2",
      accountId: "account-1",
      threadId: "user-2",
      threadKind: "user",
      labelIds: "2",
    }),
    (error) => error.code === "invalid_request",
  );
});

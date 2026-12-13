import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { EventEmitter } from "node:events";
import { mkdir, mkdtemp, rm, truncate, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { API, ThreadType } from "zca-js";
import { CommandError } from "../src/protocol.js";
import {
  MAX_OUTBOUND_ATTACHMENTS,
  MAX_OUTBOUND_ATTACHMENT_BYTES,
  OUTBOUND_MAX_PER_MINUTE,
  OUTBOUND_MIN_INTERVAL_MS,
  RateLimiter,
  readImageMetadata,
  reconnectDelayMs,
  sendCustomSticker,
  sendGifAttachment,
  SessionManager,
} from "../src/session.js";

function fakeZaloHarness({ uid = "self-1", loginError = null } = {}) {
  const state = {
    options: [],
    sessions: [],
    apis: [],
    active: new Set(),
    startCount: 0,
    forbiddenCalls: [],
    loginError,
  };

  class FakeListener extends EventEmitter {
    constructor(context) {
      super();
      this.ctx = context;
      this.started = false;
    }

    start() {
      if (this.started) throw new Error("duplicate listener start");
      this.started = true;
      state.startCount += 1;
      state.active.add(this);
    }

    stop() {
      if (!this.started) return;
      this.started = false;
      state.active.delete(this);
    }
  }

  class FakeZalo {
    constructor(options) {
      state.options.push(options);
    }

    async login(session) {
      state.sessions.push(session);
      if (state.loginError) throw state.loginError;
      return this.api();
    }

    async loginQR(options, callback) {
      state.qrOptions = options;
      state.qrCallback = callback;
      return this.api();
    }

    api() {
      const listener = new FakeListener({ uid, loginInfo: { displayName: "Self Account" } });
      const api = { listener };
      for (const name of ["sendMessage", "requestOldMessages", "old_messages"]) {
        Object.defineProperty(api, name, {
          value: () => {
            state.forbiddenCalls.push(name);
            throw new Error("forbidden API call");
          },
          configurable: true,
        });
      }
      Object.defineProperty(listener, "requestOldMessages", {
        value: () => {
          state.forbiddenCalls.push("requestOldMessages");
          throw new Error("forbidden listener call");
        },
      });
      state.apis.push(api);
      return api;
    }
  }

  return { FakeZalo, state };
}

function managerFor(FakeZalo, state, overrides = {}) {
  const emitted = [];
  const archived = [];
  const diagnostics = [];
  const manager = new SessionManager({
    accountId: "account-1",
    createZalo: (options) => new FakeZalo(options),
    emit: async (event) => emitted.push(event),
    archive: async (event) => archived.push(event),
    onDiagnostic: (code) => diagnostics.push(code),
    ...overrides,
  });
  return { manager, emitted, archived, diagnostics, state };
}

async function immediate() {
  await new Promise((resolve) => setImmediate(resolve));
}

const ONE_PIXEL_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z6ZkAAAAASUVORK5CYII=",
  "base64",
);
const TWO_FRAME_GIF = Buffer.from(
  "R0lGODlhAgACAIEAAP8AAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQACAAAACwAAAAAAgACAAAIBgABCAQQEAAh+QQBDAABACwAAAAAAgACAIEAAP8AAAAAAAAAAAAIBgABCAQQEAA7",
  "base64",
);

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

async function outboundFixture(t, overrides = {}) {
  const root = await mkdtemp(join(tmpdir(), "notistalker-outbound-"));
  const attachmentRoot = join(root, "outbound");
  await mkdir(attachmentRoot);
  const imagePath = join(attachmentRoot, "pixel.png");
  const filePath = join(attachmentRoot, "report.pdf");
  const videoPath = join(attachmentRoot, "clip.mp4");
  await writeFile(imagePath, ONE_PIXEL_PNG);
  await writeFile(filePath, Buffer.from("%PDF-1.4\ntest"));
  await writeFile(videoPath, Buffer.from("00000018667479706d703432"));
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const fixture = managerFor(FakeZalo, state, {
    attachmentRoot,
    now: timing.now,
    rateLimiter: timing.limiter,
    ...overrides,
  });
  t.after(() => fixture.manager.shutdown());
  t.after(() => rm(root, { recursive: true, force: true }));
  await fixture.manager.beginCapture({
    requestId: "capture-outbound",
    captureStartedAtMs: timing.now(),
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await fixture.manager.restore({
    requestId: "restore-outbound",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  fixture.manager.rememberThread("user-2", "user");
  fixture.manager.rememberThread("group-1", "group");
  return {
    ...fixture,
    root,
    attachmentRoot,
    imagePath,
    filePath,
    videoPath,
    api: state.apis[0],
    timing,
  };
}

function outboundCommand(extra = {}) {
  return {
    type: "message.send",
    requestId: "send-1",
    accountId: "account-1",
    threadId: "user-2",
    threadKind: "user",
    text: "hello",
    ...extra,
  };
}

function setApiMethod(api, name, implementation) {
  Object.defineProperty(api, name, { value: implementation, configurable: true, writable: true });
}

test("fake Zalo session archives self and new messages, drops old messages, and never calls history APIs", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const { manager, archived, emitted } = managerFor(FakeZalo, state);
  t.after(() => manager.shutdown());

  await manager.beginCapture({
    requestId: "capture-1",
    captureStartedAtMs: 1_700_000_000_000,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore-1",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });

  assert.equal(state.options.length, 1);
  assert.equal(state.options[0].selfListen, true);
  assert.equal(state.options[0].logging, false);
  assert.equal(state.options[0].checkUpdate, false);
  assert.equal(typeof state.options[0].imageMetadataGetter, "function");
  assert.equal(state.startCount, 1);
  assert.equal(state.active.size, 1);
  assert.ok(emitted.some((event) => event.type === "account.ready" && event.zaloUid === "self-1"));
  const listener = state.apis[0].listener;

  listener.emit("message", {
    type: 0,
    threadId: "thread-1",
    isSelf: true,
    data: { msgId: "self", uidFrom: "0", ts: "1700000000", content: "self text" },
  });
  listener.emit("message", {
    type: 0,
    threadId: "thread-1",
    data: { msgId: "old", uidFrom: "user-2", ts: "1699999994", content: "old text" },
  });
  listener.emit("message", {
    type: 0,
    threadId: "thread-1",
    data: { msgId: "catch-up", uidFrom: "user-2", ts: "1699999995", content: "catch-up text" },
  });
  listener.emit("message", {
    type: 0,
    threadId: "thread-1",
    data: { msgId: "missing-ts", uidFrom: "user-2", content: "accepted" },
  });
  listener.emit("message", {
    type: 0,
    threadId: "thread-1",
    data: { msgId: "malformed", uidFrom: "user-2", ts: "1600000000", content: 17 },
  });
  listener.emit("old_messages", [{ data: { content: "history" } }], 0);
  await immediate();

  assert.deepEqual(archived.map((event) => event.normalized.messageId), ["self", "catch-up", "missing-ts", "malformed"]);
  assert.deepEqual(archived.map((event) => event.seq), [0, 1, 2, 3]);
  assert.equal(archived[0].normalized.isSelf, true);
  assert.equal(archived[0].normalized.senderId, "self-1");
  assert.equal(archived[0].normalized.threadId, "thread-1");
  assert.equal(archived[3].normalized.kind, "unknown");
  assert.equal(new Set(archived.map((event) => event.connectionId)).size, 1);
  assert.deepEqual(state.forbiddenCalls, []);
  assert.equal(listener.eventNames().includes("old_messages"), false);

  await manager.restore({
    requestId: "restore-2",
    accountId: "account-1",
    session: { imei: "imei-2", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  assert.equal(state.apis[0].listener.started, false);
  assert.equal(state.apis[1].listener.started, true);
  assert.equal(state.active.size, 1);
  assert.equal(state.startCount, 2);
});

test("missing saved session starts QR login automatically", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const { manager, emitted } = managerFor(FakeZalo, state);
  t.after(() => manager.shutdown());

  await manager.restore({
    requestId: "restore-empty",
    accountId: "account-1",
    session: null,
    zaloUidExpected: null,
  });
  assert.equal(typeof state.qrCallback, "function");
  assert.ok(emitted.some((event) => event.type === "status" && event.state === "qr_pending"));
  assert.ok(emitted.some((event) => event.type === "account.ready"));
  assert.equal(state.startCount, 0);
});

test("fake Zalo session fails closed on UID mismatch", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness({ uid: "other-account" });
  const { manager, emitted } = managerFor(FakeZalo, state);
  t.after(() => manager.shutdown());

  await assert.rejects(manager.restore({
    requestId: "restore-mismatch",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "expected-account",
  }), (error) => error instanceof CommandError && error.code === "uid_mismatch");
  assert.equal(state.startCount, 0);
  assert.equal(state.active.size, 0);
  assert.ok(emitted.some((event) => event.type === "status" && event.state === "needs_qr"));
});

test("listener reconnects with exponential backoff and a disconnect cutoff", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const timers = new Map();
  let nextTimer = 1;
  let now = 1_700_000_000_000;
  const { manager, archived } = managerFor(FakeZalo, state, {
    now: () => now,
    random: () => 0,
    setTimer: (callback, delay) => {
      const id = nextTimer++;
      timers.set(id, { callback, delay });
      return id;
    },
    clearTimer: (id) => timers.delete(id),
  });
  t.after(() => manager.shutdown());

  assert.deepEqual([0, 1, 2, 3, 4, 5, 6, 20].map((attempt) => reconnectDelayMs(attempt, () => 0)), [
    1_000, 2_000, 4_000, 8_000, 16_000, 32_000, 60_000, 60_000,
  ]);
  await manager.beginCapture({
    requestId: "capture-reconnect",
    captureStartedAtMs: now,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore-reconnect",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  const first = state.apis[0].listener;
  now += 10_000;
  first.emit("disconnected", 1006, "closed");
  assert.equal(state.active.size, 0);
  assert.equal(timers.size, 1);
  const retry = [...timers.values()][0];
  assert.equal(retry.delay, 1_000);
  timers.clear();
  retry.callback();
  await immediate();
  await immediate();
  assert.equal(state.startCount, 2);
  assert.equal(state.active.size, 1);

  const second = state.apis[1].listener;
  second.emit("message", {
    type: 0,
    threadId: "thread-1",
    data: { msgId: "before-cutoff", uidFrom: "user-2", ts: now - 5_001, content: "old" },
  });
  second.emit("message", {
    type: 0,
    threadId: "thread-1",
    data: { msgId: "after-cutoff", uidFrom: "user-2", ts: now - 5_000, content: "kept" },
  });
  await immediate();
  assert.deepEqual(archived.map((event) => event.normalized.messageId), ["after-cutoff"]);
});

test("QR login waits for session.saved before starting the listener", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const qrSession = { cookie: [{ name: "session", value: "secret" }], imei: "imei", userAgent: "ua" };
  const originalLoginQR = FakeZalo.prototype.loginQR;
  FakeZalo.prototype.loginQR = async function loginQR(options, callback) {
    state.qrOptions = options;
    callback({ type: 0, data: { code: "private-qr-payload" }, actions: { abort() {} } });
    callback({ type: 2, data: { display_name: "Scanned Name" }, actions: { abort() {} } });
    callback({ type: 4, data: qrSession, actions: null });
    return originalLoginQR.call(this, options, callback);
  };
  const { manager, emitted } = managerFor(FakeZalo, state);
  t.after(() => manager.shutdown());

  const starting = manager.startQr({ requestId: "qr-start-1" });
  starting.catch(() => {});
  let save;
  for (let index = 0; index < 20 && !save; index += 1) {
    await immediate();
    save = emitted.find((event) => event.type === "session.save_request");
  }
  assert.ok(save);
  assert.deepEqual(save.session, qrSession);
  assert.deepEqual(state.qrOptions, {});
  assert.equal(state.startCount, 0);

  await manager.sessionSaved({ requestId: save.requestId });
  await starting;
  assert.equal(state.startCount, 0);
  assert.equal(state.active.size, 0);
  const ready = emitted.find((event) => event.type === "account.ready");
  assert.equal(ready.requestId, "qr-start-1");
  assert.equal(ready.displayName, "Self Account");
  await manager.beginCapture({
    requestId: "capture-qr",
    captureStartedAtMs: 1_700_000_000_000,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  assert.equal(state.startCount, 1);
  assert.equal(state.active.size, 1);
  let qr;
  const qrDeadline = Date.now() + 2_000;
  while (!qr && Date.now() < qrDeadline) {
    await new Promise((resolve) => setTimeout(resolve, 10));
    qr = emitted.find((event) => event.type === "qr.update" && event.state === "generated");
  }
  assert.ok(qr, "generated QR update was not emitted");
  assert.equal(qr.state, "generated");
  assert.match(qr.image, /^data:image\/png;base64,/);
  assert.equal(JSON.stringify(emitted).includes("private-qr-payload"), false);
});

test("session enriches group names, avatars, member counts, and reactions when metadata APIs exist", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const originalApi = FakeZalo.prototype.api;
  FakeZalo.prototype.api = function apiWithMetadata() {
    const api = originalApi.call(this);
    api.getAllFriends = async () => [
      { userId: "user-2", displayName: "Phạm Tuấn Kiệt", avatar: "https://s120-ava-talk.zadn.vn/u2.jpg" },
    ];
    api.getAllGroups = async () => ({ gridVerMap: { "group-1": "1" } });
    api.getGroupInfo = async () => ({
      gridInfoMap: {
        "group-1": {
          groupId: "group-1",
          name: "Quý ông Sigma",
          avt: "https://ava-grp-talk.zadn.vn/g1.jpg",
          totalMember: 36,
          creatorId: "user-2",
          adminIds: ["user-2"],
          currentMems: [
            { id: "user-2", dName: "Phạm Tuấn Kiệt", avatar: "https://s120-ava-talk.zadn.vn/u2.jpg" },
            { id: "user-3", dName: "Nguyễn Minh Anh", avatar: "https://s120-ava-talk.zadn.vn/u3.jpg" },
          ],
        },
      },
    });
    return api;
  };
  t.after(() => {
    FakeZalo.prototype.api = originalApi;
  });

  const { manager, archived, emitted } = managerFor(FakeZalo, state);
  t.after(() => manager.shutdown());

  await manager.beginCapture({
    requestId: "capture-meta",
    captureStartedAtMs: 1_700_000_000_000,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore-meta",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  const listener = state.apis[0].listener;
  listener.emit("connected");
  for (let i = 0; i < 20 && !emitted.some((e) => e.type === "metadata.update"); i += 1) {
    await immediate();
  }
  assert.ok(emitted.some((e) => e.type === "metadata.update"));

  listener.emit("message", {
    type: 1,
    threadId: "group-1",
    data: {
      msgId: "g-msg-1",
      uidFrom: "user-2",
      dName: "Phạm Tuấn Kiệt",
      ts: "1700000001",
      content: "@Nguyễn Minh Anh duma ktra hết",
      mentions: [{ uid: "user-3", pos: 0, len: "@Nguyễn Minh Anh".length, type: 0 }],
    },
  });
  listener.emit("reaction", {
    type: 1,
    threadId: "group-1",
    isGroup: true,
    isSelf: false,
    data: {
      uidFrom: "user-3",
      ts: "1700000002",
      content: { rMsg: [{ gMsgID: "g-msg-1" }], rIcon: "/-heart", rType: 5 },
    },
  });
  for (let i = 0; i < 20 && archived.length < 2; i += 1) {
    await immediate();
  }
  assert.equal(archived.length, 2);
  assert.equal(archived[0].normalized.threadName, "Quý ông Sigma");
  assert.equal(archived[0].normalized.threadAvatar, "https://ava-grp-talk.zadn.vn/g1.jpg");
  assert.equal(archived[0].normalized.threadMemberCount, 36);
  assert.equal(archived[0].normalized.senderAvatar, "https://s120-ava-talk.zadn.vn/u2.jpg");
  assert.equal(archived[0].normalized.senderIsAdmin, true);
  assert.equal(archived[0].normalized.mentions.length, 1);
  assert.equal(archived[1].eventType, "reaction");
  assert.equal(archived[1].normalized.icon, "❤️");
});

test("self messages, reactions, and undo events are archived while old self messages stay cut off", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const { manager, archived } = managerFor(FakeZalo, state);
  t.after(() => manager.shutdown());
  await manager.beginCapture({
    requestId: "capture-self",
    captureStartedAtMs: 1_700_000_000_000,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore-self",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  const listener = state.apis[0].listener;
  listener.emit("message", {
    data: { msgId: "old-self", uidFrom: "0", idTo: "user-2", ts: 1_699_999_994_000, content: "old" },
  });
  listener.emit("message", {
    data: { msgId: "new-self", uidFrom: "0", idTo: "user-2", ts: 1_699_999_995_000, content: "new" },
  });
  listener.emit("reaction", {
    data: {
      uidFrom: "0",
      idTo: "user-2",
      ts: 1_700_000_001_000,
      content: { rMsg: [{ gMsgID: "new-self" }], rIcon: "/-heart", rType: 1 },
    },
  });
  listener.emit("undo", {
    data: { uidFrom: "0", idTo: "user-2", ts: 1_700_000_002_000, content: { globalMsgId: "new-self" } },
  });
  for (let index = 0; index < 20 && archived.length < 3; index += 1) await immediate();
  assert.deepEqual(archived.map((event) => event.eventType), ["message", "reaction", "undo"]);
  assert.equal(archived[0].normalized.messageId, "new-self");
  assert.equal(archived[0].normalized.threadId, "user-2");
  assert.equal(archived[0].normalized.senderId, "self-1");
  assert.equal(archived[0].normalized.isSelf, true);
  assert.equal(archived[1].normalized.isSelf, true);
  assert.equal(archived[2].normalized.messageId, "new-self");
});

test("chat.delete message events archive as undo without blank placeholder messages", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const { manager, archived } = managerFor(FakeZalo, state);
  t.after(() => manager.shutdown());
  await manager.beginCapture({
    requestId: "capture-delete",
    captureStartedAtMs: 1_700_000_000_000,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore-delete",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  manager.rememberThread("group-1", "group");
  const listener = state.apis[0].listener;
  listener.emit("message", {
    threadId: "group-1",
    isGroup: true,
    data: { msgId: "original-1", uidFrom: "user-2", idTo: "group-1", ts: 1_700_000_001_000, msgType: "webchat", content: "Nội dung gốc" },
  });
  listener.emit("message", {
    threadId: "group-1",
    isGroup: true,
    data: {
      msgId: "delete-placeholder-1",
      uidFrom: "admin-1",
      idTo: "group-1",
      ts: 1_700_000_002_000,
      msgType: "chat.delete",
      content: [{ globalDelMsgId: "original-1", clientDelMsgId: "original-client-1" }],
    },
  });
  for (let index = 0; index < 30 && archived.length < 2; index += 1) await immediate();
  assert.deepEqual(archived.map((event) => event.eventType), ["message", "undo"]);
  assert.equal(archived[1].normalized.messageId, "original-1");
  assert.equal(archived[1].normalized.cliMsgId, "original-client-1");
  assert.equal(archived.some((event) => event.normalized.messageId === "delete-placeholder-1"), false);
});

test("message backfill archives history with origin and request correlation", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const { manager, archived, emitted } = managerFor(FakeZalo, state, {
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => manager.shutdown());
  await manager.beginCapture({
    requestId: "capture-backfill",
    captureStartedAtMs: 1_700_000_000_000,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore-backfill",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  manager.rememberThread("group-1", "group");
  setApiMethod(state.apis[0], "getCloudMessage", async () => ({
    groupMsgs: [
      { data: { msgId: "history-1", cliMsgId: "client-1", uidFrom: "user-2", idTo: "group-1", ts: "1600000000", msgType: "webchat", content: "Tin cũ" } },
    ],
    lastMsgId: "history-1",
    hasMore: 0,
    isOld: 0,
  }));
  await manager.backfillHistory({
    type: "message.backfill",
    requestId: "backfill-1",
    accountId: "account-1",
    threadId: "group-1",
    threadKind: "group",
    mode: "cloud",
    maxMessages: 10,
  });
  assert.equal(archived.length, 1);
  assert.equal(archived[0].origin, "backfill");
  assert.equal(archived[0].backfillRequestId, "backfill-1");
  assert.equal(archived[0].normalized.messageId, "history-1");
  assert.equal(archived[0].normalized.serverTsMs, 1_600_000_000_000);
  const completed = emitted.find((event) => event.type === "backfill.progress" && event.phase === "fetch_complete");
  assert.equal(completed.expected, 1);
  assert.equal(completed.archived, 1);
});

test("phone backfill archives top-level delete placeholders as undo", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const { manager, archived } = managerFor(FakeZalo, state, {
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => manager.shutdown());
  await manager.beginCapture({
    requestId: "capture-phone-backfill",
    captureStartedAtMs: 1_700_000_000_000,
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await manager.restore({
    requestId: "restore-phone-backfill",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  manager.rememberThread("user-2", "user");
  setApiMethod(state.apis[0], "syncMessages", async () => ({
    conversations: [{
      threadId: "user-2",
      type: ThreadType.User,
      messages: [{
        msgId: "delete-placeholder-1",
        cliMsgId: "delete-placeholder-client-1",
        uidFrom: "user-2",
        idTo: "user-2",
        ts: "1600000000",
        msgType: "chat.delete",
        content: { globalDelMsgId: "original-1", clientDelMsgId: "original-client-1" },
      }],
    }],
  }));
  await manager.backfillHistory({
    requestId: "phone-backfill-1",
    accountId: "account-1",
    threadId: "user-2",
    threadKind: "user",
    mode: "phone",
    maxMessages: 10,
  });
  assert.equal(archived.length, 1);
  assert.equal(archived[0].eventType, "undo");
  assert.equal(archived[0].origin, "backfill");
  assert.equal(archived[0].normalized.messageId, "original-1");
  assert.equal(archived[0].normalized.cliMsgId, "original-client-1");
});

test("message backfill reports archive failures as command errors", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const { manager } = managerFor(FakeZalo, state, {
    now: timing.now,
    rateLimiter: timing.limiter,
    archive: async () => undefined,
  });
  t.after(() => manager.shutdown());
  await manager.beginCapture({ requestId: "capture-backfill", captureStartedAtMs: 1_700_000_000_000, lastDisconnectedAtMs: null, isFirstCapture: true });
  await manager.restore({ requestId: "restore-backfill", accountId: "account-1", session: { imei: "imei", cookie: [], userAgent: "ua" }, zaloUidExpected: "self-1" });
  manager.rememberThread("group-1", "group");
  setApiMethod(state.apis[0], "getCloudMessage", async () => ({
    groupMsgs: [{ data: { msgId: "history-1", uidFrom: "user-2", idTo: "group-1", ts: "1600000000", content: "Tin cũ" } }],
    lastMsgId: "history-1",
    hasMore: 0,
    isOld: 0,
  }));
  await assert.rejects(
    manager.backfillHistory({ requestId: "backfill-2", accountId: "account-1", threadId: "group-1", threadKind: "group", mode: "cloud" }),
    (error) => error instanceof CommandError && error.code === "history_failed",
  );
});

test("outbound text passes mentions and a dual-ID quote and archives the real response ID", async (t) => {
  const fixture = await outboundFixture(t);
  const calls = [];
  setApiMethod(fixture.api, "sendMessage", async (...args) => {
    calls.push(args);
    return { message: { msgId: "real-text-id", cliMsgId: "real-client-id" } };
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    threadId: "group-1",
    threadKind: "group",
    text: "@Alice hello",
    attachments: [],
    mentions: [{ uid: "user-3", pos: 0, len: 6, type: 0 }],
    sticker: null,
    quote: {
      msgId: "quoted-server-id",
      cliMsgId: "quoted-client-id",
      uidFrom: "user-2",
      senderName: "Alice",
      content: "earlier",
      msgType: "webchat",
      ts: 1_700_000_000_001,
    },
  }));

  assert.deepEqual(result.messageIds, ["real-text-id"]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][1], "group-1");
  assert.equal(calls[0][2], ThreadType.Group);
  assert.equal(calls[0][0].msg, "@Alice hello");
  assert.deepEqual(calls[0][0].mentions, [{ uid: "user-3", pos: 0, len: 6, type: 0 }]);
  assert.equal(calls[0][0].quote.msgId, "quoted-server-id");
  assert.equal(calls[0][0].quote.cliMsgId, "quoted-client-id");
  assert.notEqual(calls[0][0].quote.cliMsgId, calls[0][0].quote.msgId);
  assert.equal(fixture.archived.length, 1);
  assert.equal(fixture.archived[0].origin, "outbound");
  assert.deepEqual(
    {
      messageId: fixture.archived[0].normalized.messageId,
      cliMsgId: fixture.archived[0].normalized.cliMsgId,
      senderId: fixture.archived[0].normalized.senderId,
      senderName: fixture.archived[0].normalized.senderName,
      displayName: fixture.archived[0].normalized.displayName,
      isSelf: fixture.archived[0].normalized.isSelf,
      deliveryStatus: fixture.archived[0].normalized.deliveryStatus,
      clientRequestId: fixture.archived[0].normalized.clientRequestId,
    },
    {
      messageId: "real-text-id",
      cliMsgId: "real-client-id",
      senderId: "self-1",
      senderName: "Self Account",
      displayName: "Self Account",
      isSelf: true,
      deliveryStatus: "sent",
      clientRequestId: "send-1",
    },
  );
});

test("one image caption and group mentions use the supported combined zca-js payload", async (t) => {
  const fixture = await outboundFixture(t);
  const calls = [];
  setApiMethod(fixture.api, "sendMessage", async (...args) => {
    calls.push(args);
    return { message: null, attachment: [{ msgId: "real-image-id" }] };
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    threadId: "group-1",
    threadKind: "group",
    text: "@Alice look",
    mentions: [{ uid: "user-3", pos: 0, len: 6 }],
    attachments: [{ kind: "image", path: fixture.imagePath, originalName: "photo.png" }],
  }));
  assert.deepEqual(result.messageIds, ["real-image-id"]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0].msg, "@Alice look");
  assert.equal(calls[0][0].attachments.length, 1);
  assert.match(calls[0][0].attachments[0], /pixel\.png$/);
  assert.deepEqual(calls[0][0].mentions, [{ uid: "user-3", pos: 0, len: 6, type: 0 }]);
  const media = fixture.archived[0].normalized.media[0];
  assert.equal(media.kind, "image");
  assert.equal(media.originalName, "photo.png");
  assert.equal(media.declaredMime, "image/png");
  assert.equal(media.declaredSize, ONE_PIXEL_PNG.length);
  assert.match(media.sha256, /^[0-9a-f]{64}$/);
  assert.deepEqual(media.candidates, []);
  assert.match(media.localRelativePath, /^outbound\//);
  assert.deepEqual(media.metadata, { width: 1, height: 1 });
});

test("animated GIF attachments use the ordinary image send path", async (t) => {
  const fixture = await outboundFixture(t);
  const gifPath = join(fixture.attachmentRoot, "sticker.gif");
  await writeFile(gifPath, TWO_FRAME_GIF);
  const calls = [];
  setApiMethod(fixture.api, "sendMessage", async (...args) => {
    calls.push(args);
    return { message: null, attachment: [{ msgId: "real-gif-id" }] };
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    text: "",
    attachments: [{ kind: "image", path: gifPath, originalName: "sticker.gif" }],
  }));
  assert.deepEqual(result.messageIds, ["real-gif-id"]);
  assert.equal(calls.length, 1);
  assert.match(calls[0][0].attachments[0], /sticker\.gif$/);
  const media = fixture.archived[0].normalized.media[0];
  assert.equal(media.kind, "image");
  assert.equal(media.originalName, "sticker.gif");
  assert.equal(media.declaredMime, "image/gif");
  assert.equal(media.declaredSize, TWO_FRAME_GIF.length);
  assert.deepEqual(media.metadata, { width: 2, height: 2 });
});

test("custom GIF sender uses GIF MIME and preserves Zalo error details", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "notistalker-gif-sender-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const gifPath = join(root, "sonic-devil.gif");
  await writeFile(gifPath, TWO_FRAME_GIF);
  const calls = [];
  const ctx = { zpwServiceMap: { file: ["https://file.example"] }, imei: "imei-test" };
  const utils = {
    encodeAES: (value) => `encrypted:${value}`,
    makeURL: (base, params) => `${base}?${new URLSearchParams(params).toString()}`,
    request: async (url, options) => {
      calls.push({ url, options });
      return calls.length;
    },
    resolve: async (index) => index === 1 ? { url: "https://thumb.example/preview.png" } : { msgId: "gif-message-id" },
  };
  const result = await sendGifAttachment({
    ctx,
    utils,
    props: {
      path: gifPath,
      threadId: "user-2",
      threadType: ThreadType.User,
      width: 2,
      height: 2,
      totalSize: TWO_FRAME_GIF.length,
      msg: "",
    },
  });
  assert.deepEqual(result, { msgId: "gif-message-id" });
  assert.equal(calls.length, 2);
  assert.match(calls[0].url, /\/api\/message\/upthumb\?/);
  assert.match(calls[0].options.headers["content-type"], /multipart\/form-data/);
  assert.ok(calls[0].options.body.includes(Buffer.from('filename="blob.gif"')));
  assert.ok(calls[0].options.body.includes(Buffer.from("Content-Type: image/gif")));
  assert.match(calls[1].url, /\/api\/message\/gif\?/);
  assert.ok(calls[1].options.body.includes(Buffer.from('filename="sonic-devil.gif"')));
  assert.ok(calls[1].options.body.includes(Buffer.from("Content-Type: image/gif")));
});

test("single GIF outbound uses the fixed GIF sender when available", async (t) => {
  const fixture = await outboundFixture(t);
  const gifPath = join(fixture.attachmentRoot, "fixed.gif");
  await writeFile(gifPath, TWO_FRAME_GIF);
  const calls = [];
  setApiMethod(fixture.api, "custom", (name) => {
    Object.defineProperty(fixture.api, name, {
      value: async (props) => {
        calls.push(props);
        return { msgId: "fixed-gif-id" };
      },
      configurable: true,
    });
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    text: "",
    attachments: [{ kind: "image", path: gifPath, originalName: "fixed.gif" }],
  }));
  assert.deepEqual(result.messageIds, ["fixed-gif-id"]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].threadId, "user-2");
  assert.equal(calls[0].width, 2);
  assert.equal(calls[0].height, 2);
  assert.equal(calls[0].totalSize, TWO_FRAME_GIF.length);
  assert.match(calls[0].path, /fixed\.gif$/);
});

test("long image captions are sent separately from the attachment", async (t) => {
  const fixture = await outboundFixture(t);
  const calls = [];
  setApiMethod(fixture.api, "sendMessage", async (...args) => {
    calls.push(args);
    return calls.length === 1
      ? { message: { msgId: "real-long-caption" }, attachment: [] }
      : { message: null, attachment: [{ msgId: "real-long-image" }] };
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    text: "x".repeat(1001),
    attachments: [{ kind: "image", path: fixture.imagePath }],
  }));
  assert.deepEqual(result.messageIds, ["real-long-caption", "real-long-image"]);
  assert.equal(calls.length, 2);
  assert.equal(calls[0][0].msg.length, 1001);
  assert.equal(calls[0][0].attachments, undefined);
  assert.equal(calls[1][0].msg, "");
  assert.equal(calls[1][0].attachments.length, 1);
});

test("multi-file outbound sends caption separately and archives only actual per-file IDs", async (t) => {
  const fixture = await outboundFixture(t);
  const calls = [];
  setApiMethod(fixture.api, "sendMessage", async (...args) => {
    calls.push(args);
    if (calls.length === 1) return { message: { msgId: "real-caption-id" }, attachment: [] };
    return {
      message: null,
      attachment: [{ msgId: "real-pdf-id" }, { msgId: "real-second-id" }],
    };
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    text: "caption",
    attachments: [
      { kind: "image", path: fixture.imagePath },
      { kind: "file", path: fixture.filePath, declaredSize: 13 },
    ],
  }));
  assert.deepEqual(result.messageIds, ["real-caption-id", "real-pdf-id", "real-second-id"]);
  assert.equal(calls.length, 2);
  assert.equal(calls[0][0].msg, "caption");
  assert.equal(calls[1][0].msg, "");
  assert.equal(calls[1][0].attachments.length, 2);
  assert.deepEqual(fixture.archived.map((event) => event.normalized.messageId), result.messageIds);
  assert.deepEqual(fixture.archived.map((event) => event.normalized.kind), ["text", "image", "file"]);
  assert.equal(fixture.archived[1].normalized.text, "");
  assert.equal(fixture.archived[2].normalized.text, "");
  assert.equal(fixture.archived[2].normalized.media[0].declaredSize, 13);
  assert.equal(fixture.archived[2].normalized.media[0].localRelativePath, "outbound/report.pdf");
});

test("attachment responses without an ID are not given synthetic archive IDs", async (t) => {
  const fixture = await outboundFixture(t);
  setApiMethod(fixture.api, "sendMessage", async () => ({
    message: null,
    attachment: [{ msgId: "only-real-id" }, {}],
  }));
  const result = await fixture.manager.sendOutbound(outboundCommand({
    text: "",
    attachments: [
      { kind: "image", path: fixture.imagePath },
      { kind: "file", path: fixture.filePath },
    ],
  }));
  assert.deepEqual(result.messageIds, ["only-real-id"]);
  assert.equal(fixture.archived.length, 1);
  assert.equal(fixture.archived[0].normalized.messageId, "only-real-id");
});

test("local video attachments always pass an empty msg and archive the returned ID", async (t) => {
  const fixture = await outboundFixture(t);
  const calls = [];
  setApiMethod(fixture.api, "sendMessage", async (...args) => {
    calls.push(args);
    return { message: null, attachment: [{ msgId: "real-video-id" }] };
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    text: "",
    attachments: [{ kind: "video", path: fixture.videoPath, originalName: "clip.mp4" }],
  }));
  assert.deepEqual(result.messageIds, ["real-video-id"]);
  assert.equal(calls[0][0].msg, "");
  assert.equal(calls[0][2], ThreadType.User);
  assert.equal(fixture.archived[0].normalized.kind, "video");
  assert.equal(fixture.archived[0].normalized.media[0].declaredMime, "video/mp4");
  assert.deepEqual(fixture.archived[0].normalized.media[0].candidates, []);
});

test("stickers use sendSticker and archive a canonical self sticker event", async (t) => {
  const fixture = await outboundFixture(t);
  const calls = [];
  setApiMethod(fixture.api, "sendSticker", async (...args) => {
    calls.push(args);
    return { msgId: "real-sticker-id" };
  });
  const result = await fixture.manager.sendOutbound(outboundCommand({
    text: "",
    sticker: { id: "12", cateId: "34", type: "1" },
  }));
  assert.deepEqual(result.messageIds, ["real-sticker-id"]);
  assert.deepEqual(calls, [[{ id: 12, cateId: 34, type: 1 }, "user-2", ThreadType.User]]);
  assert.equal(fixture.archived[0].normalized.kind, "sticker");
  assert.equal(fixture.archived[0].normalized.media[0].kind, "sticker");
  assert.deepEqual(fixture.archived[0].normalized.media[0].candidates, [
    "https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?eid=12&cid=34",
  ]);
});

test("custom sticker sends multiple times using api.zpwServiceMap and resolves response once", async (t) => {
  const secretKey = Buffer.from("0123456789abcdef0123456789abcdef").toString("base64");
  const root = await mkdtemp(join(tmpdir(), "notistalker-custom-sticker-"));
  const attachmentRoot = join(root, "outbound");
  await mkdir(attachmentRoot);
  const thumbPath = join(attachmentRoot, "custom-sticker-thumb.png");
  const animationPath = join(attachmentRoot, "custom-sticker.webp");
  await writeFile(thumbPath, ONE_PIXEL_PNG);
  await writeFile(animationPath, ONE_PIXEL_PNG);
  const { createContext } = await import("../node_modules/zca-js/dist/context.js");
  const { decodeAES, encodeAES } = await import("../node_modules/zca-js/dist/utils.js");
  const { CookieJar } = await import("tough-cookie");
  const requests = [];
  const ctx = createContext();
  ctx.uid = "self-1";
  ctx.imei = "imei-test";
  ctx.cookie = new CookieJar();
  ctx.userAgent = "ua-test";
  ctx.secretKey = secretKey;
  ctx.loginInfo = { uid: "self-1", displayName: "Self Account", zpw_service_map_v3: { file: ["https://file.example"] } };
  ctx.settings = {
    features: {
      sharefile: { max_file: 10, max_size_share_file_v3: 50, restricted_ext_file: [], chunk_size_file: 1024 * 1024 },
      socket: { retries: {} },
    },
  };
  let nextMsgId = 9001;
  ctx.options = {
    selfListen: true,
    checkUpdate: false,
    logging: false,
    imageMetadataGetter: readImageMetadata,
    polyfill: async (url, options) => {
      requests.push({ url, options });
      if (url.includes("/photo_url")) {
        const params = new URLSearchParams(options.body).get("params");
        const decoded = JSON.parse(decodeAES(secretKey, params));
        requests[requests.length - 1].decodedParams = decoded;
        const payload = encodeAES(secretKey, JSON.stringify({ error_code: 0, data: { msgId: nextMsgId++ } }));
        return new Response(JSON.stringify({ error_code: 0, data: payload }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      throw new Error(`Unexpected URL: ${url}`);
    },
  };
  const zpwServiceMap = new Proxy(
    { file: ["https://file.example"] },
    { get: (target, prop) => (prop in target ? target[prop] : ["https://service.example"]) },
  );
  const realApi = new API(ctx, zpwServiceMap, ["wss://ws.example"]);
  realApi.listener = Object.assign(new EventEmitter(), {
    ctx,
    start() {},
    stop() {},
  });
  assert.equal(ctx.zpwServiceMap, undefined);
  const uploadCalls = [];
  setApiMethod(realApi, "uploadAttachment", async (paths, threadId, threadType) => {
    uploadCalls.push({ paths, threadId, threadType });
    return [
      { normalUrl: "https://cdn.example/thumb.png" },
      { normalUrl: "https://cdn.example/anim.webp" },
    ];
  });
  class RealApiZalo {
    async login() {
      return realApi;
    }
  }
  const timing = virtualRateLimiter();
  const fixture = managerFor(RealApiZalo, {}, {
    attachmentRoot,
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => fixture.manager.shutdown());
  t.after(() => rm(root, { recursive: true, force: true }));
  await fixture.manager.beginCapture({
    requestId: "capture-cs",
    captureStartedAtMs: timing.now(),
    lastDisconnectedAtMs: null,
    isFirstCapture: true,
  });
  await fixture.manager.restore({
    requestId: "restore-cs",
    accountId: "account-1",
    session: { imei: "imei", cookie: [], userAgent: "ua" },
    zaloUidExpected: "self-1",
  });
  fixture.manager.rememberThread("user-2", "user");
  fixture.manager.rememberThread("group-1", "group");

  const first = await fixture.manager.sendOutbound(outboundCommand({
    requestId: "cs-1",
    text: "",
    customSticker: { animationPath, thumbPath, width: 256, height: 256 },
  }));
  const second = await fixture.manager.sendOutbound(outboundCommand({
    requestId: "cs-2",
    threadId: "group-1",
    threadKind: "group",
    text: "",
    customSticker: { animationPath, thumbPath, width: 256, height: 256 },
  }));

  assert.deepEqual(first.messageIds, ["9001"]);
  assert.deepEqual(second.messageIds, ["9002"]);
  assert.equal(uploadCalls.length, 2);
  assert.equal(requests.length, 2);
  assert.match(requests[0].url, /^https:\/\/file\.example\/api\/message\/photo_url\?/);
  assert.equal(requests[0].decodedParams.toId, "user-2");
  assert.equal(requests[0].decodedParams.oriUrl, "https://cdn.example/anim.webp");
  assert.equal(requests[0].decodedParams.hdUrl, "https://cdn.example/anim.webp");
  assert.equal(requests[0].decodedParams.thumbUrl, "https://cdn.example/thumb.png");
  assert.deepEqual(JSON.parse(requests[0].decodedParams.jcp), { pStickerType: 1 });
  assert.deepEqual(JSON.parse(requests[0].decodedParams.webp), {
    width: 256,
    height: 256,
    url: "https://cdn.example/anim.webp",
  });
  assert.match(requests[1].url, /^https:\/\/file\.example\/api\/group\/photo_url\?/);
  assert.equal(requests[1].decodedParams.grid, "group-1");
  assert.equal(requests[1].decodedParams.visibility, 0);

  let resolveCount = 0;
  const singleUseResolved = await sendCustomSticker({
    ctx: { loginInfo: { zpw_service_map_v3: { file: ["https://fallback.example/"] } } },
    utils: {
      encodeAES: (v) => `enc:${v}`,
      makeURL: (base, p) => `${base}?${new URLSearchParams(p).toString()}`,
      request: async (url) => ({ url }),
      resolve: async () => {
        resolveCount += 1;
        if (resolveCount > 1) throw new Error("Body already used");
        return { msgId: "single-resolve" };
      },
    },
    props: {
      threadId: "user-2",
      threadType: ThreadType.User,
      animationUrl: "https://cdn.example/anim.webp",
      thumbUrl: "https://cdn.example/thumb.png",
      width: 256,
      height: 256,
    },
  });
  assert.deepEqual(singleUseResolved, { msgId: "single-resolve" });
  assert.equal(resolveCount, 1);
});

test("RateLimiter serializes sends with 3000ms spacing and at most 20 starts per minute", async () => {
  let clock = 0;
  let active = 0;
  let maxActive = 0;
  const starts = [];
  const limiter = new RateLimiter({
    now: () => clock,
    setTimer: (callback, delay) => {
      clock += delay;
      queueMicrotask(callback);
      return null;
    },
  });
  const tasks = Array.from({ length: OUTBOUND_MAX_PER_MINUTE + 1 }, () => limiter.schedule(async () => {
    active += 1;
    maxActive = Math.max(maxActive, active);
    starts.push(clock);
    await Promise.resolve();
    active -= 1;
  }));
  await Promise.all(tasks);
  assert.equal(limiter.minIntervalMs, OUTBOUND_MIN_INTERVAL_MS);
  assert.equal(limiter.maxPerMinute, OUTBOUND_MAX_PER_MINUTE);
  assert.equal(maxActive, 1);
  assert.equal(starts.length, 21);
  for (let index = 1; index < 20; index += 1) assert.ok(starts[index] - starts[index - 1] >= 3000);
  assert.equal(starts[20], 60_000);
  assert.equal(starts.slice(1).filter((timestamp) => timestamp - starts[0] < 60_000).length, 19);
});

test("outbound validation rejects malformed, unsafe, oversized, and unknown-thread requests before sending", async (t) => {
  const fixture = await outboundFixture(t);
  let calls = 0;
  setApiMethod(fixture.api, "sendMessage", async () => {
    calls += 1;
    return { message: { msgId: "should-not-send" } };
  });
  const outsidePath = join(fixture.root, "outside.pdf");
  const largePath = join(fixture.attachmentRoot, "large.bin");
  await writeFile(outsidePath, Buffer.from("outside"));
  await writeFile(largePath, Buffer.alloc(0));
  await truncate(largePath, MAX_OUTBOUND_ATTACHMENT_BYTES + 1);
  const invalid = [
    [outboundCommand({ requestId: "" }), "invalid_request"],
    [outboundCommand({ accountId: "other" }), "invalid_request"],
    [outboundCommand({ threadId: "" }), "invalid_request"],
    [outboundCommand({ threadKind: "channel" }), "invalid_request"],
    [outboundCommand({ text: "x".repeat(20_001) }), "invalid_request"],
    [outboundCommand({ text: null }), "invalid_request"],
    [outboundCommand({ attachments: null }), "invalid_request"],
    [outboundCommand({ mentions: [{ uid: "user-3", pos: 0, len: 2 }] }), "invalid_request"],
    [outboundCommand({ threadId: "unknown", threadKind: "user" }), "unknown_thread"],
    [outboundCommand({ attachments: [{ kind: "file", path: "https://example.com/a.pdf" }] }), "invalid_attachment"],
    [outboundCommand({ attachments: [{ kind: "file", path: outsidePath }] }), "invalid_attachment"],
    [outboundCommand({ attachments: [{ kind: "file", path: largePath }] }), "attachment_too_large"],
    [outboundCommand({ attachments: [{ kind: "file", path: fixture.filePath, declaredSize: 999 }] }), "invalid_attachment"],
    [outboundCommand({ attachments: Array.from({ length: MAX_OUTBOUND_ATTACHMENTS + 1 }, () => ({ kind: "file", path: fixture.filePath })) }), "attachment_too_large"],
    [outboundCommand({ text: "", sticker: { id: 1, cateId: 2, type: 0 } }), "invalid_sticker"],
    [outboundCommand({ quote: { msgId: "q", content: "old" } }), "invalid_request"],
  ];
  for (const [command, code] of invalid) {
    await assert.rejects(fixture.manager.sendOutbound(command), (error) => error instanceof CommandError && error.code === code);
  }
  assert.equal(calls, 0);
  assert.equal(fixture.archived.length, 0);
});

test("attachment uploads have an imposed timeout and API failures remain ordinary command errors", async (t) => {
  const fixture = await outboundFixture(t, { uploadTimeoutMs: 5, sendTimeoutMs: 5 });
  setApiMethod(fixture.api, "sendMessage", () => new Promise(() => {}));
  await assert.rejects(
    fixture.manager.sendOutbound(outboundCommand({ attachments: [{ kind: "image", path: fixture.imagePath }] })),
    (error) => error instanceof CommandError && error.code === "send_timeout",
  );
  setApiMethod(fixture.api, "sendMessage", async () => { throw new Error("remote failure details"); });
  await assert.rejects(
    fixture.manager.sendOutbound(outboundCommand()),
    (error) => error instanceof CommandError
      && error.code === "send_failed"
      && error.message.includes("remote failure details"),
  );
  assert.equal(fixture.archived.length, 0);
});

test("image metadata uses real headers and rejects malformed image data", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "notistalker-image-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const png = join(root, "real.png");
  const malformed = join(root, "malformed.png");
  await writeFile(png, ONE_PIXEL_PNG);
  await writeFile(malformed, Buffer.from("not an image"));
  assert.deepEqual(await readImageMetadata(png), { width: 1, height: 1, size: ONE_PIXEL_PNG.length });
  assert.equal(await readImageMetadata(malformed), null);
});

test("conversation state snapshot keeps partial API results", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const { manager, emitted } = managerFor(FakeZalo, state, {
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => manager.shutdown());
  await manager.beginCapture({ requestId: "capture-state", captureStartedAtMs: 1_700_000_000_000, lastDisconnectedAtMs: null, isFirstCapture: true });
  await manager.restore({ requestId: "restore-state", accountId: "account-1", session: { imei: "imei", cookie: [], userAgent: "ua" }, zaloUidExpected: "self-1" });
  const api = state.apis[0];
  setApiMethod(api, "getPinConversations", async () => ({ conversations: ["group-1", "user-2"], version: 1 }));
  setApiMethod(api, "getMute", async () => ({ chatEntries: [{ id: "user-2", duration: 0 }], groupChatEntries: [] }));
  setApiMethod(api, "getHiddenConversations", async () => ({ pin: "1234", threads: [{ thread_id: "user-3", is_group: 0 }] }));
  setApiMethod(api, "getArchivedChatList", async () => ({ items: [{ id: "group-2", type: 1 }], version: 1 }));
  setApiMethod(api, "getUnreadMark", async () => ({ data: { convsGroup: [{ id: 7 }], convsUser: [] }, status: 1 }));
  setApiMethod(api, "getLabels", async () => ({ labelData: [{ id: 1, text: "Công việc", conversations: ["group-1"] }], version: 1 }));
  await manager.conversationState({ requestId: "state-1", accountId: "account-1" });
  const snapshot = emitted.find((event) => event.type === "conversation.state").snapshot;
  assert.deepEqual(snapshot.pinned, ["group-1", "user-2"]);
  assert.equal(snapshot.muted[0].id, "user-2");
  assert.equal(snapshot.hidden[0].thread_id, "user-3");
  assert.equal(snapshot.archived[0].id, "group-2");
  assert.equal(snapshot.labels[0].text, "Công việc");
});

test("group member snapshot combines profiles aliases pending and extra info", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const { manager, emitted } = managerFor(FakeZalo, state, {
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => manager.shutdown());
  await manager.beginCapture({ requestId: "capture-members", captureStartedAtMs: 1_700_000_000_000, lastDisconnectedAtMs: null, isFirstCapture: true });
  await manager.restore({ requestId: "restore-members", accountId: "account-1", session: { imei: "imei", cookie: [], userAgent: "ua" }, zaloUidExpected: "self-1" });
  manager.rememberThread("group-1", "group");
  const api = state.apis[0];
  setApiMethod(api, "getGroupInfo", async () => ({ gridInfoMap: { "group-1": { memberIds: ["u1", "u2"], currentMems: [{ id: "u1", dpn: "Alice" }], adminIds: ["u1"], creatorId: "u1", totalMember: 2, desc: "Nhóm dự án" } } }));
  setApiMethod(api, "getGroupMembersInfo", async () => ({ profiles: { u1: { displayName: "Alice", zaloName: "alice", avatar: "https://avatar.example/u1.png", accountStatus: 1, type: 0 }, u2: { displayName: "Bob", avatar: "https://avatar.example/u2.png" } } }));
  setApiMethod(api, "getPendingGroupMembers", async () => ({ users: [{ uid: "u3", dpn: "Carol", avatar: "https://avatar.example/u3.png" }] }));
  setApiMethod(api, "getExtraGroupInfo", async () => ({ "group-1": { purpose: "Học tập", role: ["admin"] } }));
  setApiMethod(api, "getAliasList", async () => ({ items: [{ userId: "u2", alias: "Bobby" }] }));
  setApiMethod(api, "getMiniProfiles", async () => ({ u1: { zaloName: "alice", type: 0 }, u2: { zaloName: "bob", type: 0 } }));
  const result = await manager.groupMembers({ requestId: "members-1", accountId: "account-1", threadId: "group-1", threadKind: "group" });
  assert.equal(result.members.length, 2);
  assert.equal(result.members[0].displayName, "Alice");
  assert.equal(result.members[0].isAdmin, true);
  assert.equal(result.members[1].alias, "Bobby");
  assert.equal(result.pending[0].displayName, "Carol");
  assert.equal(result.extra.purpose, "Học tập");
  assert.ok(emitted.some((event) => event.type === "group.members" && event.requestId === "members-1"));
});

async function groupMemberHarness(t, memberIds, groupInfo) {
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const { manager, emitted, diagnostics } = managerFor(FakeZalo, state, {
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => manager.shutdown());
  await manager.beginCapture({ requestId: "capture-members-batch", captureStartedAtMs: 1_700_000_000_000, lastDisconnectedAtMs: null, isFirstCapture: true });
  await manager.restore({ requestId: "restore-members-batch", accountId: "account-1", session: { imei: "imei", cookie: [], userAgent: "ua" }, zaloUidExpected: "self-1" });
  manager.rememberThread("group-1", "group");
  const api = state.apis[0];
  setApiMethod(api, "getGroupInfo", async () => ({
    gridInfoMap: {
      "group-1": groupInfo || { memberIds, currentMems: [], totalMember: memberIds.length },
    },
  }));
  setApiMethod(api, "getGroupMembersInfo", async (ids) => ({
    profiles: Object.fromEntries(ids.map((id) => [id, { displayName: `Name ${id}` }])),
  }));
  return { manager, api, emitted, diagnostics };
}

test("group member profiles are batched at 50 UIDs without truncating large groups", async (t) => {
  for (const count of [51, 120, 1000]) {
    const memberIds = Array.from({ length: count }, (_, index) => `user-${index + 1}`);
    const { manager, api } = await groupMemberHarness(t, memberIds);
    const profileCalls = [];
    setApiMethod(api, "getGroupMembersInfo", async (ids) => {
      profileCalls.push([...ids]);
      return { profiles: Object.fromEntries(ids.map((id) => [id, { displayName: `Name ${id}` }])) };
    });
    setApiMethod(api, "getPendingGroupMembers", async () => ({ users: [] }));
    setApiMethod(api, "getExtraGroupInfo", async () => ({ "group-1": {} }));
    setApiMethod(api, "getAliasList", async () => ({ items: [] }));

    const result = await manager.groupMembers({ requestId: `members-batch-${count}`, accountId: "account-1", threadId: "group-1", threadKind: "group" });

    assert.equal(result.members.length, count);
    assert.deepEqual(result.members.map((member) => member.id), memberIds);
    assert.ok(profileCalls.every((ids) => ids.length > 0 && ids.length <= 50));
    assert.deepEqual(profileCalls.flat(), memberIds);
    assert.equal(profileCalls.length, Math.ceil(count / 50));
    await manager.shutdown();
  }
});

test("group member profile and optional failures degrade without discarding the roster", async (t) => {
  const memberIds = Array.from({ length: 120 }, (_, index) => `user-${index + 1}`);
  const { manager, api, diagnostics } = await groupMemberHarness(t, memberIds);
  let profileBatch = 0;
  setApiMethod(api, "getGroupMembersInfo", async (ids) => {
    profileBatch += 1;
    if (profileBatch === 2) throw Object.assign(new Error("Tham số không hợp lệ"), { code: 114 });
    return { profiles: Object.fromEntries(ids.map((id) => [id, { displayName: `Name ${id}` }])) };
  });
  setApiMethod(api, "getMiniProfiles", async (ids) => Object.fromEntries(ids.map((id) => [id, { zaloName: `Mini ${id}` }])));
  setApiMethod(api, "getPendingGroupMembers", async () => { throw new Error("pending failed"); });
  setApiMethod(api, "getExtraGroupInfo", async () => { throw new Error("extra failed"); });
  setApiMethod(api, "getAliasList", async () => { throw new Error("alias failed"); });

  const result = await manager.groupMembers({ requestId: "members-partial", accountId: "account-1", threadId: "group-1", threadKind: "group" });

  assert.equal(result.members.length, 120);
  assert.equal(result.members[50].displayName, "Mini user-51");
  assert.deepEqual(result.pending, []);
  assert.equal(result.extra.pendingAvailable, false);
  assert.deepEqual(result.extra.roles, []);
  assert.ok(diagnostics.includes("group_members_profile_batch_2_50_failed"));
  assert.ok(diagnostics.includes("group_members_getPendingGroupMembers_failed"));
  assert.ok(diagnostics.includes("group_members_getExtraGroupInfo_failed"));
  assert.ok(diagnostics.includes("group_members_getAliasList_failed"));
  assert.ok(diagnostics.every((code) => !code.includes("user-")));
});

test("group member roster validates IDs and uses currentMems dName fallback", async (t) => {
  const { manager, api } = await groupMemberHarness(t, [], {
    memberIds: [
      "u1", null, "", "null", "undefined", "none", "N/A", {}, false, "0", "u1",
      "false", "true", "-1", "1.5", "NaN", "Infinity", "1e3", "00",
    ],
    currentMems: [{ id: "u2", dName: "Tên từ nhóm" }],
    totalMember: 2,
  });
  setApiMethod(api, "getGroupMembersInfo", async () => ({ profiles: {} }));
  setApiMethod(api, "getMiniProfiles", async () => ({}));
  setApiMethod(api, "getPendingGroupMembers", async () => ({ users: [] }));
  setApiMethod(api, "getExtraGroupInfo", async () => ({ "group-1": {} }));
  setApiMethod(api, "getAliasList", async () => ({ items: [] }));

  const result = await manager.groupMembers({ requestId: "members-normalized", accountId: "account-1", threadId: "group-1", threadKind: "group" });

  assert.deepEqual(result.members.map((member) => member.id), ["u1", "u2"]);
  assert.equal(result.members[0].displayName, "u1");
  assert.equal(result.members[1].displayName, "Tên từ nhóm");
});

test("group member roster rejects placeholders and normalizes profile keys", async (t) => {
  const { manager, api } = await groupMemberHarness(t, [], {
    memberIds: ["u1", "none", "null", {}, false, "0"],
    currentMems: [
      { id: "none", dName: "none" },
      { uid: "u2", dName: "none" },
    ],
    totalMember: 2,
  });
  setApiMethod(api, "getGroupMembersInfo", async (ids) => ({
    profiles: Object.fromEntries(ids.map((id, index) => [
      `${id}_0`,
      { id, displayName: index === 0 ? "Alice" : "none", zaloName: index === 0 ? "alice" : "bob" },
    ])),
  }));
  setApiMethod(api, "getMiniProfiles", async () => ({}));
  setApiMethod(api, "getPendingGroupMembers", async () => ({ users: [] }));
  setApiMethod(api, "getExtraGroupInfo", async () => ({ "group-1": {} }));
  setApiMethod(api, "getAliasList", async () => ({ items: [] }));

  const result = await manager.groupMembers({ requestId: "members-placeholders", accountId: "account-1", threadId: "group-1", threadKind: "group" });

  assert.deepEqual(result.members.map((member) => member.id), ["u1", "u2"]);
  assert.equal(result.members[0].displayName, "Alice");
  assert.equal(result.members[1].displayName, "u2");
  assert.equal(result.members[1].zaloName, "bob");
  assert.equal(result.extra.memberCount, 2);
  await manager.shutdown();
});

test("group member roster accepts nested snake_case and map-shaped responses", async (t) => {
  const { manager, api } = await groupMemberHarness(t, []);
  const info = JSON.stringify({
    member_ids: [{ uid: "u1" }, "u2", null, "none"],
    current_mems: { u1: { dName: "Map Member" } },
    admin_ids: ["u1"],
    creator_id: "u1",
    total_member: 2,
    has_more_member: 1,
  });
  setApiMethod(api, "getGroupInfo", async () => ({
    data: { data: { grid_info_map: { "group-1_0": info } } },
  }));
  setApiMethod(api, "getGroupMembersInfo", async () => ({ profiles: {} }));
  const result = await manager.groupMembers({
    requestId: "members-snake-case",
    accountId: "account-1",
    threadId: "group-1",
    threadKind: "group",
  });
  assert.deepEqual(result.members.map((member) => member.id), ["u1", "u2"]);
  assert.equal(result.members[0].displayName, "Map Member");
  assert.equal(result.members[0].isAdmin, true);
  assert.equal(result.extra.memberCount, 2);
  assert.equal(result.extra.hasMoreMember, 1);
  await manager.shutdown();
});

test("group member roster reads memVerList when member IDs are absent", async (t) => {
  const { manager, api, diagnostics } = await groupMemberHarness(t, [], {
    memberCount: 3,
    memVerList: ["u1_0", "u2_7", "none_0", "0_1"],
  });
  setApiMethod(api, "getGroupMembersInfo", async (ids) => ({
    profiles: Object.fromEntries(ids.map((id) => [id, { displayName: `Name ${id}` }])),
  }));

  const result = await manager.groupMembers({
    requestId: "members-mem-ver-list",
    accountId: "account-1",
    threadId: "group-1",
    threadKind: "group",
  });

  assert.deepEqual(result.members.map((member) => member.id), ["u1", "u2"]);
  assert.equal(result.members[0].displayName, "Name u1");
  assert.equal(result.extra.memberCount, 3);
  assert.equal(diagnostics.includes("group_members_roster_invalid"), false);
  await manager.shutdown();
});

test("group member roster accepts direct info and rejects count without valid IDs", async (t) => {
  const direct = await groupMemberHarness(t, []);
  setApiMethod(direct.api, "getGroupInfo", async () => ({
    memberIds: ["u1"],
    currentMems: [{ id: "u1", dName: "Direct Member" }],
    totalMember: 1,
  }));
  setApiMethod(direct.api, "getGroupMembersInfo", async () => ({ profiles: {} }));
  setApiMethod(direct.api, "getMiniProfiles", async () => ({}));
  setApiMethod(direct.api, "getPendingGroupMembers", async () => ({ users: [] }));
  setApiMethod(direct.api, "getExtraGroupInfo", async () => ({}));
  setApiMethod(direct.api, "getAliasList", async () => ({ items: [] }));

  const result = await direct.manager.groupMembers({ requestId: "members-direct", accountId: "account-1", threadId: "group-1", threadKind: "group" });
  assert.equal(result.members[0].displayName, "Direct Member");
  await direct.manager.shutdown();

  const invalid = await groupMemberHarness(t, [], {
    currentMems: [{ id: "none", dName: "none" }],
    totalMember: 12,
  });
  await assert.rejects(
    invalid.manager.groupMembers({ requestId: "members-invalid", accountId: "account-1", threadId: "group-1", threadKind: "group" }),
    (error) => error.code === "group_members_unavailable" && error.message.includes("no valid member IDs"),
  );
  assert.ok(invalid.diagnostics.includes("group_members_roster_invalid"));
  await invalid.manager.shutdown();

  const invalidWithoutTotal = await groupMemberHarness(t, [], {
    currentMems: [{ id: "none", dName: "none" }],
  });
  await assert.rejects(
    invalidWithoutTotal.manager.groupMembers({ requestId: "members-invalid-no-total", accountId: "account-1", threadId: "group-1", threadKind: "group" }),
    (error) => error.code === "group_members_unavailable" && error.message.includes("no valid member IDs"),
  );
  assert.ok(invalidWithoutTotal.diagnostics.includes("group_members_roster_invalid"));
  await invalidWithoutTotal.manager.shutdown();

  const invalidJson = await groupMemberHarness(t, [], {
    member_ids: JSON.stringify(["none", "0"]),
  });
  await assert.rejects(
    invalidJson.manager.groupMembers({ requestId: "members-invalid-json", accountId: "account-1", threadId: "group-1", threadKind: "group" }),
    (error) => error.code === "group_members_unavailable" && error.message.includes("no valid member IDs"),
  );
  assert.ok(invalidJson.diagnostics.includes("group_members_roster_invalid"));
  await invalidJson.manager.shutdown();
});

test("group member missing roster and API errors retain useful diagnostics", async (t) => {
  const missing = await groupMemberHarness(t, [], { currentMems: [] });
  setApiMethod(missing.api, "getGroupInfo", async () => ({}));
  await assert.rejects(
    missing.manager.groupMembers({ requestId: "members-missing", accountId: "account-1", threadId: "group-1", threadKind: "group" }),
    (error) => error.code === "group_members_unavailable",
  );
  assert.ok(missing.diagnostics.includes("group_members_roster_missing"));
  await missing.manager.shutdown();

  const failed = await groupMemberHarness(t, ["u1"]);
  setApiMethod(failed.api, "getGroupInfo", async () => {
    throw Object.assign(new Error("Tham số không hợp lệ"), { code: 114 });
  });
  await assert.rejects(
    failed.manager.groupMembers({ requestId: "members-failed", accountId: "account-1", threadId: "group-1", threadKind: "group" }),
    (error) => error.code === "group_members_failed" && error.message.includes("getGroupInfo (114)"),
  );
});

test("group member empty roster object is not treated as an authoritative empty list", async (t) => {
  const { manager, api, emitted, diagnostics } = await groupMemberHarness(t, []);
  setApiMethod(api, "getGroupInfo", async () => ({ gridInfoMap: { "group-1": {} } }));

  await assert.rejects(
    manager.groupMembers({ requestId: "members-empty-roster", accountId: "account-1", threadId: "group-1", threadKind: "group" }),
    (error) => error.code === "group_members_unavailable",
  );
  assert.ok(diagnostics.includes("group_members_roster_missing"));
  assert.equal(emitted.some((event) => event.type === "group.members"), false);
});

test("group board snapshot normalizes notes pins polls reminders and live events", async (t) => {
  const { FakeZalo, state } = fakeZaloHarness();
  const timing = virtualRateLimiter();
  const { manager, emitted } = managerFor(FakeZalo, state, {
    now: timing.now,
    rateLimiter: timing.limiter,
  });
  t.after(() => manager.shutdown());
  await manager.beginCapture({ requestId: "capture-board", captureStartedAtMs: 1_700_000_000_000, lastDisconnectedAtMs: null, isFirstCapture: true });
  await manager.restore({ requestId: "restore-board", accountId: "account-1", session: { imei: "imei", cookie: [], userAgent: "ua" }, zaloUidExpected: "self-1" });
  manager.rememberThread("group-1", "group");
  setApiMethod(state.apis[0], "getListBoard", async () => ({
    items: [
      { boardType: 1, data: { id: "note-1", params: { title: "Ghi chú" }, editTime: 10 } },
      { boardType: 2, data: { id: "pin-1", params: { title: "Tin ghim" }, editTime: 11 } },
      { boardType: 3, data: { poll_id: 20, question: "Poll?", options: [], editTime: 12 } },
    ],
  }));
  setApiMethod(state.apis[0], "getListReminder", async () => [
    { id: "reminder-1", params: { title: "Nhắc họp" }, startTime: 100 },
  ]);
  await manager.listBoard({ requestId: "board-1", accountId: "account-1", threadId: "group-1", threadKind: "group" });
  const snapshot = emitted.find((event) => event.type === "board.snapshot");
  assert.deepEqual(snapshot.items.map((item) => item.kind), ["note", "pin", "poll", "reminder"]);
  assert.equal(snapshot.items[2].id, "20");

  state.apis[0].listener.emit("group_event", {
    type: "update_board",
    threadId: "group-1",
    data: { sourceId: "self-1", id: "note-1" },
  });
  for (let index = 0; index < 20 && !emitted.some((event) => event.type === "board.event"); index += 1) await immediate();
  const update = emitted.find((event) => event.type === "board.event");
  assert.equal(update.threadId, "group-1");
  assert.equal(update.eventType, "update_board");
});

test("sticker.list defensively normalizes search IDs and detail API responses", async (t) => {
  const fixture = await outboundFixture(t);
  const searches = [];
  const details = [];
  setApiMethod(fixture.api, "getStickers", async (keyword) => {
    searches.push(keyword);
    return [12, 13];
  });
  setApiMethod(fixture.api, "getStickersDetail", async (ids) => {
    details.push(ids);
    return {
      data: [
        { sticker_id: 12, cate_id: 3, text: "Hello", stickerWebpUrl: "https://example.com/12.webp", type: 1 },
        { id: 13, cateId: 4, name: "Wave", stickerUrl: "https://example.com/13.webp", type: 2 },
      ],
    };
  });
  const items = await fixture.manager.listStickers({ requestId: "catalog-1", accountId: "account-1", keyword: "hello" });
  assert.deepEqual(searches, ["hello"]);
  assert.deepEqual(details, [[12, 13]]);
  assert.deepEqual(items, [
    { id: "12", cateId: "3", name: "Hello", url: "https://example.com/12.webp", type: 1 },
    { id: "13", cateId: "4", name: "Wave", url: "https://example.com/13.webp", type: 2 },
  ]);
  assert.deepEqual(fixture.emitted.find((event) => event.type === "sticker.catalog"), {
    type: "sticker.catalog",
    requestId: "catalog-1",
    items,
  });
});

test("sticker.list loads a category through getStickerCategoryDetail", async (t) => {
  const fixture = await outboundFixture(t);
  const categories = [];
  let detailCalls = 0;
  setApiMethod(fixture.api, "getStickersDetail", async () => {
    detailCalls += 1;
    throw new Error("category details should not be hydrated again");
  });
  setApiMethod(fixture.api, "getStickerCategoryDetail", async (cateId) => {
    categories.push(cateId);
    return {
      data: [
        { id: 21, cateId, type: 3, text: "Mèo", stickerWebpUrl: "https://example.com/21.webp" },
        { id: 22, cateId, type: 3, text: "Cún", stickerUrl: "https://example.com/22.webp" },
      ],
    };
  });
  const items = await fixture.manager.listStickers({
    requestId: "category-1",
    accountId: "account-1",
    cateId: "9",
  });
  assert.deepEqual(categories, [9]);
  assert.equal(detailCalls, 0);
  assert.deepEqual(items.map((item) => item.id), ["21", "22"]);
  await assert.rejects(
    fixture.manager.listStickers({ requestId: "category-2", accountId: "account-1", cateId: 9, keyword: "cats" }),
    (error) => error instanceof CommandError && error.code === "invalid_request",
  );
});

test("sticker.list fills category stickers with a webpc image URL", async (t) => {
  const fixture = await outboundFixture(t);
  setApiMethod(fixture.api, "getStickerCategoryDetail", async (cateId) => ({
    data: [{ id: 31 }, { id: 32, cateId, stickerUrl: "https://example.com/32.webp" }],
  }));
  const items = await fixture.manager.listStickers({ requestId: "category-url", accountId: "account-1", cateId: "9" });
  assert.deepEqual(items, [
    { id: "31", cateId: "9", name: "", url: "https://zalo-api.zadn.vn/api/emoticon/sticker/webpc?eid=31&cid=9", type: 0 },
    { id: "32", cateId: "9", name: "", url: "https://example.com/32.webp", type: 0 },
  ]);
});

test("sticker.discovery normalizes categories keywords and trending or searched Giphy GIFs", async (t) => {
  const fixture = await outboundFixture(t);
  const trendingOffsets = [];
  const searches = [];
  setApiMethod(fixture.api, "getStickerCategories", async () => ({
    data: [
      { id: 5, name: "Động vật", icon: "https://example.com/category.png", thumbUrl: "https://example.com/category-preview.png" },
      { id: 5, name: "Trùng lặp" },
      { id: 6, name: "Khác", icon: "javascript:alert(1)" },
    ],
  }));
  setApiMethod(fixture.api, "getStickerSuggestedKeywords", async () => ({ keywords: ["mèo cười", "mèo cười", "  mèo con  ", ""] }));
  setApiMethod(fixture.api, "getGiphyCategories", async () => ({
    data_list: [{ id: 1, name: "Reactions", enName: "Reactions", keywords: ["wow", "happy"] }],
  }));
  setApiMethod(fixture.api, "getGiphyGifTrending", async (offset, limit) => {
    trendingOffsets.push([offset, limit]);
    return { data_list: [giphyGif("trending-1")], has_more: 1 };
  });
  setApiMethod(fixture.api, "searchGiphyGif", async (keyword, offset, limit) => {
    searches.push([keyword, offset, limit]);
    if (keyword === "lỗi") throw new Error("upstream unavailable");
    return { data_list: [giphyGif("search-1")] };
  });

  const trending = await fixture.manager.discoverStickers({ requestId: "discover-1", accountId: "account-1" });
  assert.deepEqual(trendingOffsets, [[0, 20]]);
  assert.deepEqual(trending.keywords, ["mèo cười", "mèo con"]);
  assert.deepEqual(trending.stickerCategories, [
    { id: "5", name: "Động vật", iconUrl: "https://example.com/category.png", previewUrl: "https://example.com/category-preview.png" },
    { id: "6", name: "Khác", iconUrl: "", previewUrl: "" },
  ]);
  assert.deepEqual(trending.gifCategories, [
    { id: "1", name: "Reactions", iconUrl: "", keywords: ["wow", "happy"] },
  ]);
  assert.equal(trending.items[0].id, "trending-1");
  assert.equal(trending.items[0].previewUrl, "https://example.com/preview.gif");
  assert.equal(trending.items[0].url, "https://example.com/original.gif");
  assert.deepEqual(trending.errors, []);

  const searched = await fixture.manager.discoverStickers({
    requestId: "discover-2",
    accountId: "account-1",
    keyword: "  vui  ",
    offset: 10,
    limit: 100,
  });
  assert.deepEqual(searches, [["vui", 10, 30]]);
  assert.equal(searched.items[0].id, "search-1");
  const partial = await fixture.manager.discoverStickers({ requestId: "discover-3", accountId: "account-1", keyword: "lỗi" });
  assert.deepEqual(partial.items, []);
  assert.ok(partial.errors.includes("gifs"));
  assert.equal(fixture.emitted.filter((event) => event.type === "sticker.discovery").length, 3);
});

function giphyGif(id) {
  return {
    id,
    original: { width: 480, height: 320, url: "https://example.com/original.gif" },
    normal: { width: 320, height: 213, url: "https://example.com/normal.gif" },
    hd: { width: 640, height: 427, url: "https://example.com/hd.gif" },
    preview: { width: 120, height: 80, url: "https://example.com/preview.gif" },
  };
}

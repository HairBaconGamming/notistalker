import assert from "node:assert/strict";
import { randomBytes, randomUUID } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { EncryptedSpool, SpoolError } from "../src/spool.js";

const testDirectory = fileURLToPath(new URL(".", import.meta.url));

function temporaryDirectory(t) {
  const directory = mkdtempSync(join(testDirectory, ".tmp-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  return directory;
}

function event(index = 0) {
  return {
    type: "event",
    eventId: randomUUID(),
    connectionId: randomUUID(),
    seq: index,
    eventType: "message",
    accountId: randomUUID(),
    occurredAtMs: 1_700_000_000_000 + index,
    parserVersion: 1,
    normalized: {
      messageId: `message-${index}`,
      kind: "text",
      text: `private-message-${index}`,
    },
    raw: { private: `https://signed.example/${index}?token=secret` },
  };
}

test("spool appends encrypted fsynced lines and replays pending events", async (t) => {
  const directory = temporaryDirectory(t);
  const filePath = join(directory, "events.jsonl.enc");
  const key = randomBytes(32);
  const first = event(0);
  const second = event(1);
  const spool = new EncryptedSpool({ filePath, key });

  await spool.append(first);
  await spool.append(second);
  const stored = readFileSync(filePath, "utf8");
  assert.equal(stored.split("\n").filter(Boolean).length, 2);
  assert.equal(stored.includes("private-message"), false);
  assert.equal(stored.includes("signed.example"), false);
  assert.deepEqual(spool.pending(), [first, second]);

  const replay = new EncryptedSpool({ filePath, key });
  assert.deepEqual(replay.pending(), [first, second]);
  await replay.ack(first.eventId);
  assert.deepEqual(replay.pending(), [second]);
  await replay.ack(first.eventId);
  assert.deepEqual(replay.pending(), [second]);

  const afterAck = new EncryptedSpool({ filePath, key });
  assert.deepEqual(afterAck.pending(), [second]);
  await afterAck.ack(second.eventId);
  await afterAck.close();
  assert.deepEqual(new EncryptedSpool({ filePath, key }).pending(), []);
});

test("spool accepts reaction events", async (t) => {
  const directory = temporaryDirectory(t);
  const filePath = join(directory, "events.jsonl.enc");
  const key = randomBytes(32);
  const reaction = { ...event(3), eventType: "reaction", normalized: { messageId: "message-1", senderId: "user-2", icon: "❤️", occurredAtMs: 1_700_000_001_000 } };
  const spool = new EncryptedSpool({ filePath, key });
  await spool.append(reaction);
  assert.deepEqual(spool.pending(), [reaction]);
});

test("spool duplicate event IDs are idempotent", async (t) => {
  const directory = temporaryDirectory(t);
  const filePath = join(directory, "events.jsonl.enc");
  const key = randomBytes(32);
  const item = event();
  const spool = new EncryptedSpool({ filePath, key });
  await spool.append(item);
  await spool.append(item);
  assert.equal(spool.pending().length, 1);
  assert.equal(readFileSync(filePath, "utf8").split("\n").filter(Boolean).length, 1);
  await assert.rejects(spool.append({ ...item, seq: item.seq + 1 }), (error) => error instanceof SpoolError && error.code === "spool_corrupt");
});

test("spool rejects tampered ciphertext and wrong keys", async (t) => {
  const directory = temporaryDirectory(t);
  const filePath = join(directory, "events.jsonl.enc");
  const key = randomBytes(32);
  const spool = new EncryptedSpool({ filePath, key });
  await spool.append(event());

  const lines = readFileSync(filePath, "utf8").trim().split("\n");
  const envelope = JSON.parse(lines[0]);
  envelope.ciphertext = `${envelope.ciphertext[0] === "A" ? "B" : "A"}${envelope.ciphertext.slice(1)}`;
  lines[0] = JSON.stringify(envelope);
  writeFileSync(filePath, `${lines.join("\n")}\n`, "utf8");

  assert.throws(() => new EncryptedSpool({ filePath, key }), (error) => error instanceof SpoolError && error.code === "spool_corrupt");
  assert.throws(() => new EncryptedSpool({ filePath, key: randomBytes(32) }), (error) => error instanceof SpoolError && error.code === "spool_corrupt");
});

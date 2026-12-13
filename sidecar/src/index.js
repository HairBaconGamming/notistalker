import { createInterface } from "node:readline";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { CommandError, diagnostic, fatalEvent, IpcServer } from "./protocol.js";
import { SessionManager, defaultOutboundAttachmentRoot } from "./session.js";
import { EncryptedSpool, SpoolError } from "./spool.js";

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isHex(value) {
  return typeof value === "string" && value.length === 64 && /^[0-9a-f]+$/i.test(value);
}

function isUuid(value) {
  return typeof value === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
}

function validateBootstrap(value) {
  if (!isObject(value)
    || !isHex(value.token)
    || !isHex(value.ipcKey)
    || !isHex(value.spoolKey)
    || !isUuid(value.accountId)
    || value.protocolVersion !== 1) {
    throw new CommandError("invalid_request");
  }
  return {
    token: value.token,
    ipcKey: value.ipcKey,
    spoolKey: value.spoolKey,
    accountId: value.accountId,
    protocolVersion: 1,
  };
}

async function readBootstrap(input) {
  const reader = createInterface({ input, crlfDelay: Infinity });
  try {
    for await (const line of reader) {
      if (Buffer.byteLength(line, "utf8") > 65_536) throw new CommandError("invalid_request");
      let parsed;
      try {
        parsed = JSON.parse(line);
      } catch {
        throw new CommandError("invalid_request");
      }
      return validateBootstrap(parsed);
    }
    throw new CommandError("invalid_request");
  } finally {
    reader.close();
  }
}

function spoolPathFor(accountId, env) {
  const root = env.NOTISTALKER_DATA_DIR
    || (env.LOCALAPPDATA
      ? join(env.LOCALAPPDATA, "Notistalker")
      : join(homedir(), ".local", "share", "Notistalker"));
  return join(root, "spool", `${accountId}.jsonl.enc`);
}

export async function runSidecar({
  stdin = process.stdin,
  stdout = process.stdout,
  stderr = process.stderr,
  env = process.env,
  createZalo,
} = {}) {
  const bootstrap = await readBootstrap(stdin);
  if (stdin === process.stdin) process.stdin.destroy();
  const writeDiagnostic = (code) => stderr.write(diagnostic(code));
  const spool = new EncryptedSpool({
    filePath: spoolPathFor(bootstrap.accountId, env),
    key: Buffer.from(bootstrap.spoolKey, "hex"),
  });

  let ipc;
  let manager;
  let shutdownResolve;
  const shutdownDone = new Promise((resolvePromise) => {
    shutdownResolve = resolvePromise;
  });
  let shutdownScheduled = false;

  const sendDirect = async (event) => {
    await ipc.sendEvent(event);
  };

  const requestShutdown = () => {
    if (shutdownScheduled) return;
    shutdownScheduled = true;
    setImmediate(() => {
      void (async () => {
        try {
          await manager.shutdown();
        } catch {
          writeDiagnostic("listener_shutdown_failed");
        }
        try {
          await ipc.drain(2_000);
        } catch {
          writeDiagnostic("ipc_drain_failed");
        }
        try {
          await spool.close();
        } catch (error) {
          writeDiagnostic(error instanceof SpoolError ? error.code : "spool_compact_failed");
        }
        try {
          await ipc.close();
        } catch {
          writeDiagnostic("ipc_close_failed");
        }
        shutdownResolve();
      })();
    });
  };

  const archiveAndSend = async (event) => {
    let stored;
    try {
      stored = await spool.append(event);
    } catch (error) {
      writeDiagnostic(error instanceof SpoolError ? error.code : "spool_write_failed");
      try {
        await sendDirect(fatalEvent("spool_write_failed"));
      } catch {
        writeDiagnostic("fatal_send_failed");
      }
      requestShutdown();
      return;
    }
    try {
      await sendDirect(stored);
    } catch (error) {
      if (error?.message === "payload_too_large") {
        writeDiagnostic("event_too_large");
        try {
          await sendDirect(fatalEvent("event_too_large"));
        } catch {
          writeDiagnostic("fatal_send_failed");
        }
        requestShutdown();
      } else {
        writeDiagnostic("ipc_event_send_failed");
      }
    }
    return stored;
  };

  manager = new SessionManager({
    accountId: bootstrap.accountId,
    ...(createZalo ? { createZalo } : {}),
    emit: sendDirect,
    archive: archiveAndSend,
    attachmentRoot: defaultOutboundAttachmentRoot(env),
    onDiagnostic: writeDiagnostic,
  });

  const handleCommand = async (command) => {
    switch (command.type) {
      case "account.restore":
        await manager.restore(command);
        return;
      case "qr.start":
        await manager.startQr(command);
        return;
      case "qr.cancel":
        await manager.cancelQr(command);
        return;
      case "capture.begin":
        await manager.beginCapture(command);
        return;
      case "session.saved":
        await manager.sessionSaved(command);
        return;
      case "message.send":
        await manager.sendOutbound(command);
        return;
      case "message.react":
        await manager.reactMessage(command);
        return;
      case "message.undo":
        await manager.undoMessage(command);
        return;
      case "message.delete":
        await manager.deleteMessage(command);
        return;
      case "message.forward":
        await manager.forwardMessage(command);
        return;
      case "thread.seen":
        await manager.seenThread(command);
        return;
      case "thread.typing":
        await manager.typingThread(command);
        return;
      case "conversation.pin":
        await manager.pinConversation(command);
        return;
      case "conversation.mute":
        await manager.muteConversation(command);
        return;
      case "conversation.archive":
        await manager.archiveConversation(command);
        return;
      case "conversation.unread":
        await manager.markUnread(command);
        return;
      case "conversation.delete":
        await manager.deleteConversation(command);
        return;
      case "conversation.labels":
        await manager.updateConversationLabels(command);
        return;
      case "sticker.list":
        await manager.listStickers(command);
        return;
      case "sticker.discovery":
        await manager.discoverStickers(command);
        return;
      case "message.backfill":
        await manager.backfillHistory(command);
        return;
      case "board.list":
        await manager.listBoard(command);
        return;
      case "conversation.state":
        await manager.conversationState(command);
        return;
      case "group.members":
        await manager.groupMembers(command);
        return;
      case "event.ack":
        if (typeof command.eventId !== "string" || !command.eventId || command.eventId.length > 128) {
          throw new CommandError("invalid_request");
        }
        try {
          await spool.ack(command.eventId);
        } catch (error) {
          if (error instanceof SpoolError) throw new CommandError(error.code);
          throw error;
        }
        return;
      case "heartbeat":
        return;
      case "shutdown":
        requestShutdown();
        return;
      default:
        throw new CommandError("unknown_command");
    }
  };

  ipc = new IpcServer({
    token: bootstrap.token,
    ipcKey: bootstrap.ipcKey,
    onCommand: handleCommand,
    onAuthenticated: async () => {
      for (const event of spool.pending()) {
        try {
          await sendDirect(event);
        } catch {
          writeDiagnostic("ipc_replay_failed");
          break;
        }
      }
    },
    onDisconnect: () => {
      writeDiagnostic("ipc_disconnected");
      requestShutdown();
    },
    onDiagnostic: writeDiagnostic,
  });

  const onSignal = () => requestShutdown();
  process.once("SIGINT", onSignal);
  process.once("SIGTERM", onSignal);
  try {
    const port = await ipc.start();
    stdout.write(`${JSON.stringify({ type: "ready", port, protocolVersion: 1 })}\n`);
    await shutdownDone;
  } finally {
    process.off("SIGINT", onSignal);
    process.off("SIGTERM", onSignal);
  }
}

async function main() {
  try {
    await runSidecar();
    process.exit(0);
  } catch (error) {
    const code = error instanceof SpoolError
      ? error.code
      : "startup_failed";
    process.stderr.write(diagnostic(code), () => process.exit(1));
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  void main();
}

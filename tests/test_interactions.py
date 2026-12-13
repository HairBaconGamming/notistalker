from __future__ import annotations

from PySide6.QtCore import QObject

from notistalker.app import Controller
from notistalker.paths import AppPaths


class FakeSupervisor(QObject):
    def __init__(self):
        super().__init__()
        self.reactions = []
        self.undos = []
        self.deletes = []
        self.forwards = []
        self.pins = []
        self.mutes = []
        self.archives = []
        self.typings = []
        self.seens = []

    def is_connected(self):
        return True

    def react_message(self, thread_id, thread_kind, message_id, cli_msg_id=None, *, icon=None, remove=False):
        self.reactions.append((thread_id, thread_kind, message_id, cli_msg_id, icon, remove))
        return "react-1"

    def undo_message(self, thread_id, thread_kind, message_id, cli_msg_id=None):
        self.undos.append((thread_id, thread_kind, message_id, cli_msg_id))
        return "undo-1"

    def delete_message(self, thread_id, thread_kind, message_id, cli_msg_id=None, sender_id=None):
        self.deletes.append((thread_id, thread_kind, message_id, cli_msg_id, sender_id))
        return "delete-1"

    def forward_message(self, targets, message_id=None, cli_msg_id=None, text="", ts=None):
        self.forwards.append((targets, message_id, cli_msg_id, text, ts))
        return "forward-1"

    def pin_conversation(self, thread_id, thread_kind, pinned):
        self.pins.append((thread_id, thread_kind, pinned))
        return "pin-1"

    def mute_conversation(self, thread_id, thread_kind, muted, duration=None):
        self.mutes.append((thread_id, thread_kind, muted, duration))
        return "mute-1"

    def archive_conversation(self, thread_id, thread_kind, archived):
        self.archives.append((thread_id, thread_kind, archived))
        return "archive-1"

    def typing_thread(self, thread_id, thread_kind):
        self.typings.append((thread_id, thread_kind))
        return "typing-1"

    def seen_thread(self, thread_id, thread_kind, messages):
        self.seens.append((thread_id, thread_kind, messages))
        return "seen-1"

    def update_conversation_labels(self, thread_id, thread_kind, label_ids):
        self.label_updates = getattr(self, "label_updates", [])
        self.label_updates.append((thread_id, thread_kind, label_ids))
        return "labels-1"

    def delete_conversation(self, thread_id, thread_kind, last_message):
        self.deletions = getattr(self, "deletions", [])
        self.deletions.append((thread_id, thread_kind, last_message))
        return "delete-chat-1"

    def mark_unread(self, thread_id, thread_kind, marked):
        self.unread_marks = getattr(self, "unread_marks", [])
        self.unread_marks.append((thread_id, thread_kind, marked))
        return "unread-1"

    def get_conversation_state(self, request_id=None):
        return request_id or "state-1"

    def stop(self):
        return None


def _stored_conversation(controller, thread_id="thread-interact", kind="user"):
    controller.storage.apply_event(
        {
            "eventId": f"event-{thread_id}",
            "connectionId": f"connection-{thread_id}",
            "seq": 1,
            "eventType": "message",
            "accountId": controller.account_id,
            "normalized": {
                "messageId": f"message-{thread_id}",
                "threadId": thread_id,
                "threadKind": kind,
                "senderId": "sender-1",
                "senderName": "Người gửi",
                "serverTsMs": 1_700_000_000_000,
                "kind": "text",
                "text": "Tin nhắn cũ",
                "media": [],
            },
            "raw": {},
        }
    )
    return next(
        conversation
        for conversation in controller.storage.list_conversations(controller.account_id)
        if conversation["thread_id"] == thread_id
    )


def _make_controller(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller)
    return controller, supervisor, conversation


def test_reaction_undo_delete_forward(qtbot, tmp_path):
    controller, supervisor, _ = _make_controller(qtbot, tmp_path)
    try:
        payload = {
            "threadId": "thread-interact",
            "threadKind": "user",
            "messageId": "message-thread-interact",
            "cliMsgId": "message-thread-interact",
            "senderId": "sender-1",
            "text": "Tin nhắn cũ",
            "isSelf": False,
            "ts": 1_700_000_000_000,
        }
        controller._on_react_requested({**payload, "icon": "/-heart"})
        assert supervisor.reactions == [
            ("thread-interact", "user", "message-thread-interact", "message-thread-interact", "/-heart", False)
        ]
        controller._on_react_requested({**payload, "remove": True})
        assert supervisor.reactions[-1][4:] == ("", True)
        controller._on_undo_requested(payload)
        assert supervisor.undos == [("thread-interact", "user", "message-thread-interact", "message-thread-interact")]
        controller._on_delete_requested(payload)
        assert supervisor.deletes == [
            ("thread-interact", "user", "message-thread-interact", "message-thread-interact", "sender-1")
        ]
        targets = [{"threadId": "thread-interact", "threadKind": "user"}]
        controller._on_forward_requested({**payload, "targets": targets})
        assert supervisor.forwards == [
            (targets, "message-thread-interact", "message-thread-interact", "Tin nhắn cũ", 1_700_000_000_000)
        ]
    finally:
        controller.supervisor = None
        controller.close()


def test_conversation_pin_mute_archive(qtbot, tmp_path):
    controller, supervisor, _ = _make_controller(qtbot, tmp_path)
    try:
        controller._on_conversation_action_requested(
            {"action": "pin", "threadId": "thread-interact", "threadKind": "user", "value": True}
        )
        assert supervisor.pins == [("thread-interact", "user", True)]
        controller._on_conversation_action_requested(
            {"action": "mute", "threadId": "thread-interact", "threadKind": "user", "value": False}
        )
        assert supervisor.mutes == [("thread-interact", "user", False, None)]
        controller._on_conversation_action_requested(
            {"action": "archive", "threadId": "thread-interact", "threadKind": "user", "value": True}
        )
        assert supervisor.archives == [("thread-interact", "user", True)]
    finally:
        controller.supervisor = None
        controller.close()


def test_labels_delete_unread_commands(qtbot, tmp_path):
    controller, supervisor, _ = _make_controller(qtbot, tmp_path)
    try:
        controller._on_conversation_action_requested({
            "action": "labels",
            "threadId": "thread-interact",
            "threadKind": "user",
            "labelIds": ["1", "2"],
        })
        assert supervisor.label_updates == [("thread-interact", "user", ["1", "2"])]
        controller._on_conversation_action_requested({
            "action": "unread",
            "threadId": "thread-interact",
            "threadKind": "user",
            "value": True,
        })
        assert supervisor.unread_marks == [("thread-interact", "user", True)]
        controller._on_conversation_action_requested({
            "action": "delete",
            "threadId": "thread-interact",
            "threadKind": "user",
        })
        assert len(supervisor.deletions) == 1
        thread_id, thread_kind, last_message = supervisor.deletions[0]
        assert (thread_id, thread_kind) == ("thread-interact", "user")
        assert last_message["globalMsgId"] == "message-thread-interact"
        assert last_message["ownerId"] == "sender-1"
    finally:
        controller.supervisor = None
        controller.close()


def test_typing_throttle(qtbot, tmp_path):
    controller, supervisor, _ = _make_controller(qtbot, tmp_path)
    try:
        controller._on_typing_ping("thread-interact")
        assert supervisor.typings == [("thread-interact", "user")]
        controller._on_typing_ping("thread-interact")
        assert len(supervisor.typings) == 1
        controller._typing_last_sent["thread-interact"] = 0
        controller._on_typing_ping("thread-interact")
        assert len(supervisor.typings) == 2
    finally:
        controller.supervisor = None
        controller.close()


def test_seen_ping_sends_recent_incoming(qtbot, tmp_path):
    controller, supervisor, _ = _make_controller(qtbot, tmp_path)
    try:
        controller._on_seen_ping("thread-interact")
        assert len(supervisor.seens) == 1
        thread_id, thread_kind, messages = supervisor.seens[0]
        assert thread_id == "thread-interact"
        assert thread_kind == "user"
        assert len(messages) == 1
        assert messages[0]["messageId"] == "message-thread-interact"
        assert messages[0]["msgType"] == "webchat"
        controller._on_seen_ping("thread-interact")
        assert len(supervisor.seens) == 1
    finally:
        controller.supervisor = None
        controller.close()

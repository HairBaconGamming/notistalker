from __future__ import annotations

from notistalker.ai import AiSettings
from notistalker.app import Controller
from notistalker.paths import AppPaths


def _seed_conversation(controller: Controller, thread_id: str, name: str) -> None:
    controller.storage.connection.execute(
        "INSERT INTO conversations(account_id, thread_id, kind, name, last_event_at_ms) "
        "VALUES (?, ?, 'group', ?, 0)",
        (controller.account_id, thread_id, name),
    )
    controller.storage.connection.commit()


def _memory_tools(controller: Controller, settings: AiSettings, *, sender_id: str = "user-1"):
    return controller._chat_memory_tools_for_reply(
        thread_id="thread-memory",
        thread_kind="group",
        message_id="message-1",
        sender_id=sender_id,
        sender_name="An",
        conv={"name": "Nhóm ký ức"},
        settings=settings,
    )


def test_memory_tools_search_update_forget_with_scope_guard(qtbot, tmp_path):
    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)
    try:
        _seed_conversation(controller, "thread-memory", "Nhóm ký ức")
        _seed_conversation(controller, "thread-other", "Nhóm khác")
        storage = controller.storage
        member_memory = storage.upsert_ai_memory(
            controller.account_id,
            {
                "thread_id": "thread-memory",
                "user_id": "user-1",
                "scope": "member",
                "memory_type": "preference",
                "content": "Thích cà phê sữa đá",
            },
        )
        thread_memory = storage.upsert_ai_memory(
            controller.account_id,
            {
                "thread_id": "thread-memory",
                "scope": "thread",
                "memory_type": "fact",
                "content": "Nhóm họp vào thứ hai",
            },
        )
        other_memory = storage.upsert_ai_memory(
            controller.account_id,
            {
                "thread_id": "thread-other",
                "user_id": "user-2",
                "scope": "member",
                "memory_type": "preference",
                "content": "Thích cà phê đen",
            },
        )

        settings = AiSettings(memory_enabled=True, memory_ai_edit_enabled=True)
        tools, executor = _memory_tools(controller, settings)
        names = {str(item.get("name")) for item in tools}
        assert {"search_memory", "update_memory", "forget_memory"} <= names

        searched = executor("search_memory", {"query": "cà phê", "scope": "auto", "limit": 20})
        assert searched["ok"]
        found_ids = {item["memory_id"] for item in searched["memories"]}
        assert member_memory["memory_id"] in found_ids
        assert other_memory["memory_id"] not in found_ids
        assert executor("search_memory", {"query": "họp", "scope": "thread"})["ok"]

        updated = executor(
            "update_memory",
            {"memory_id": member_memory["memory_id"], "content": "Thích cà phê đá"},
        )
        assert updated["ok"]
        stored = storage.get_ai_memory(controller.account_id, member_memory["memory_id"])
        assert stored and stored["content"] == "Thích cà phê đá"

        denied = executor(
            "update_memory",
            {"memory_id": other_memory["memory_id"], "content": "Nội dung bị đổi"},
        )
        assert not denied["ok"]

        forgotten = executor("forget_memory", {"memory_id": thread_memory["memory_id"]})
        assert forgotten["ok"]
        deleted = storage.get_ai_memory(
            controller.account_id,
            thread_memory["memory_id"],
            include_deleted=True,
        )
        assert deleted and deleted["status"] == "deleted"
    finally:
        controller.close()


def test_sender_member_memory_is_loaded_across_threads(qtbot, tmp_path):
    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)
    try:
        _seed_conversation(controller, "thread-memory", "Nhóm ký ức")
        _seed_conversation(controller, "thread-other", "Nhóm khác")
        controller.storage.upsert_ai_memory(
            controller.account_id,
            {
                "thread_id": "thread-other",
                "user_id": "user-1",
                "scope": "member",
                "memory_type": "preference",
                "content": "Thích cà phê sữa đá",
            },
        )
        settings = AiSettings(
            memory_enabled=True,
            memory_group_member_replies=False,
            memory_limit=20,
        )
        contexts = controller._memory_context_for_reply(
            "thread-memory",
            "user-1",
            settings,
            query="cà phê",
        )
        assert any("cà phê" in str(item.get("content") or "").casefold() for item in contexts)
    finally:
        controller.close()


def test_memory_edit_tools_are_hidden_when_toggle_is_off(qtbot, tmp_path):
    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)
    try:
        _seed_conversation(controller, "thread-memory", "Nhóm ký ức")
        settings = AiSettings(memory_enabled=True, memory_ai_edit_enabled=False)
        tools, executor = _memory_tools(controller, settings)
        names = {str(item.get("name")) for item in tools}
        assert "search_memory" in names
        assert "update_memory" not in names
        assert "forget_memory" not in names
        assert executor("update_memory", {"memory_id": "x", "content": "x"})["ok"] is False
    finally:
        controller.close()

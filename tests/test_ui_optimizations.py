from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QPushButton, QWidget

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.animated_image import AnimatedImageLabel
from notistalker.ui.chat_view import (
    INITIAL_PAGE_SIZE,
    INFINITE_SCROLL_THRESHOLD,
    SYNC_RENDER_BATCH,
    ChatView,
    ImagePreviewDialog,
    MediaCardWidget,
    MediaGridWidget,
    MediaTileWidget,
    MessageCardWidget,
    MessageRowWidget,
    VideoPlayerWidget,
    _PixmapCache,
    infer_media_filename,
    sanitize_filename,
)
from notistalker.ui.icons import _load_circular_avatar_pixmap, render_icon
from notistalker.ui.style import APP_STYLE, build_stylesheet


def _png(path: Path, color: str = "#0068FF", size: int = 16) -> None:
    image = QImage(size, size, QImage.Format_RGBA8888)
    image.fill(color)
    assert image.save(str(path), "PNG")


def _event(index: int, thread_id: str = "thread-1") -> dict:
    return {
        "eventId": f"event-{index}",
        "connectionId": "connection-1",
        "seq": index,
        "eventType": "message",
        "accountId": "account-1",
        "normalized": {
            "messageId": f"msg-{index}",
            "threadId": thread_id,
            "threadKind": "user",
            "senderId": "sender-1",
            "senderName": "Người gửi",
            "serverTsMs": 1_700_000_000_000 + index * 1000,
            "kind": "text",
            "text": f"Tin nhắn {index}",
            "media": [],
        },
        "raw": {},
    }


def test_avatar_and_icon_caches_are_ram_first(qtbot, tmp_path, monkeypatch):
    path = tmp_path / "avatar.png"
    _png(path)
    pixmap = _load_circular_avatar_pixmap(path, 32)
    assert not pixmap.isNull()
    icon = render_icon("chat", "#0068FF", 18)

    def unexpected_stat(_self):
        raise AssertionError("cache hit must not stat the filesystem")

    monkeypatch.setattr(Path, "is_file", unexpected_stat)
    assert _load_circular_avatar_pixmap(path, 32) is pixmap
    assert render_icon("chat", "#0068FF", 18) is icon
    assert build_stylesheet("light") is build_stylesheet("light")
    assert APP_STYLE == build_stylesheet("light")


def test_thumbnail_cache_is_async_and_byte_limited(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    cache = _PixmapCache(max_bytes=20_000, max_items=3)
    received = []
    for index in range(3):
        path = paths.media_dir / f"thumb-{index}.png"
        _png(path, size=64)
        cache.request_scaled(path, 64, 64, received.append)
    qtbot.waitUntil(lambda: len(received) == 3, timeout=3000)
    assert all(not pixmap.isNull() for pixmap in received)
    assert cache._total_bytes <= cache.max_bytes
    assert len(cache._store) <= cache.max_items

    media_path = paths.media_dir / "card.png"
    _png(media_path, size=32)
    card = MediaCardWidget(
        paths,
        {
            "media_id": "media-1",
            "state": "downloaded",
            "kind": "image",
            "relative_path": media_path.name,
            "original_name": media_path.name,
        },
        cache,
        lambda _value: None,
        lambda _value: None,
        lambda _value: None,
        lambda _value, _media: None,
    )
    qtbot.addWidget(card)
    placeholder = card.findChild(QLabel, "MediaThumbPlaceholder")
    assert placeholder is not None
    assert placeholder.text() == "Đang tải ảnh…"
    qtbot.waitUntil(lambda: not placeholder.pixmap().isNull(), timeout=3000)


def test_message_paging_prepend_and_version_shortcuts(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(INITIAL_PAGE_SIZE + 35):
        storage.apply_event(_event(index))

    version = [0]
    monkeypatch.setattr(storage, "data_version", lambda: (0, version[0]))
    monkeypatch.setattr(storage, "thread_version", lambda _thread_id: (0, version[0], 0))

    def unexpected_count(*_args, **_kwargs):
        raise AssertionError("message pagination must use keyset pages, not COUNT(*)")

    monkeypatch.setattr(storage, "count_thread_messages", unexpected_count)
    view = ChatView(paths, storage, "account-1")
    qtbot.addWidget(view)
    assert not view._message_cards
    view.show()
    qtbot.waitUntil(lambda: len(view._message_cards) >= SYNC_RENDER_BATCH, timeout=3000)
    assert SYNC_RENDER_BATCH <= len(view._message_cards) <= INITIAL_PAGE_SIZE
    qtbot.waitUntil(lambda: not view._pending_prepend_messages, timeout=3000)
    assert len(view._message_cards) == INITIAL_PAGE_SIZE

    existing_rows = dict(view._message_rows)
    view._load_older_messages()
    qtbot.waitUntil(lambda: len(view._message_cards) == INITIAL_PAGE_SIZE * 2 and not view._loading_older, timeout=3000)
    assert view._has_more_messages
    view._load_older_messages()
    qtbot.waitUntil(lambda: len(view._message_cards) == INITIAL_PAGE_SIZE + 35 and not view._loading_older, timeout=3000)
    assert view._load_more_btn is None
    assert all(view._message_rows[message_id] is row for message_id, row in existing_rows.items())
    assert [message["message_id"] for message in view._rendered_messages] == [
        f"msg-{index}" for index in range(INITIAL_PAGE_SIZE + 35)
    ]

    item = view.conversation_list.item(0)
    version[0] += 1
    view.refresh()
    assert view.conversation_list.item(0) is item
    rows_before_theme = dict(view._message_rows)
    view.set_theme("dark")
    assert all(view._message_rows[message_id] is row for message_id, row in rows_before_theme.items())

    def unexpected_message_query(*_args, **_kwargs):
        raise AssertionError("unchanged thread_version must avoid message SQL")

    monkeypatch.setattr(storage, "list_messages", unexpected_message_query)
    view.refresh_messages()

    def unexpected_conversation_query(*_args, **_kwargs):
        raise AssertionError("unchanged data_version must avoid conversation SQL")

    monkeypatch.setattr(storage, "list_conversations", unexpected_conversation_query)
    view.refresh()
    view.close()
    storage.close()


def test_new_messages_append_without_rebuilding_and_preserve_scroll(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(INITIAL_PAGE_SIZE + 5):
        storage.apply_event(_event(index))
    version = [0]
    monkeypatch.setattr(storage, "data_version", lambda: (0, version[0]))
    monkeypatch.setattr(storage, "thread_version", lambda _thread_id: (0, version[0], 0))
    view = ChatView(paths, storage, "account-1")
    view.resize(800, 320)
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: len(view._message_cards) == INITIAL_PAGE_SIZE, timeout=3000)
    existing_rows = dict(view._message_rows)
    scrollbar = view.scroll.verticalScrollBar()
    scrollbar.setValue(10)
    assert scrollbar.maximum() - scrollbar.value() > 90

    storage.apply_event(_event(INITIAL_PAGE_SIZE + 5))
    version[0] += 1
    view.refresh_messages()
    qtbot.wait(20)
    assert len(view._message_cards) == INITIAL_PAGE_SIZE + 1
    assert all(view._message_rows[message_id] is row for message_id, row in existing_rows.items())
    assert view._rendered_messages[-1]["message_id"] == f"msg-{INITIAL_PAGE_SIZE + 5}"
    assert scrollbar.value() <= 20
    view.close()
    storage.close()


def test_lazy_message_children_and_object_name_styles(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event(0))
    storage.mark_thread_read("account-1", "thread-1")
    view = ChatView(paths, storage, "account-1")
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: bool(view._message_cards), timeout=3000)
    card = next(iter(view._message_cards.values()))
    assert card.recall_banner is None
    assert card.reactions_host is None
    assert card.read_dot is None
    assert card.read_tag is None
    assert all(not label.styleSheet() for label in card.findChildren(QLabel))
    view.close()
    storage.close()


def test_message_card_children_never_become_top_level_windows(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    message = {
        "message_id": "msg-parent-check",
        "sender_id": "sender-1",
        "sender_name": "Người gửi",
        "received_at_ms": 1_700_000_000_000,
        "kind": "text",
        "text": "Tin nhắn chưa đọc",
        "is_read": 0,
        "is_recalled": 1,
        "recalled_at_ms": 1_700_000_001_000,
        "quote": {"senderName": "Trích dẫn", "text": "Nội dung trích dẫn"},
        "reactions": [{"icon": "❤️", "count": 1}],
    }
    card = MessageCardWidget(
        paths,
        message,
        [],
        _PixmapCache(),
        True,
        True,
        "light",
        lambda _value: None,
        lambda _value: None,
        lambda _value: None,
        lambda _value, _media: None,
    )
    qtbot.addWidget(card)
    top_levels = set(QApplication.topLevelWidgets())
    assert card.read_dot is not None and card.read_tag is not None
    assert card.recall_banner is not None and card.reactions_host is not None
    for child in card.findChildren(QWidget):
        assert child.parentWidget() is not None
        assert not child.isWindow()
        assert child not in top_levels
    card.close()


def test_thread_page_stash_restores_widget_identity_and_prefetches(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for thread_id, base in (("thread-1", 0), ("thread-2", 1000), ("thread-3", 2000)):
        for index in range(base, base + 10):
            storage.apply_event(_event(index, thread_id))
    view = ChatView(paths, storage, "account-1")
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: view._rendered_thread == "thread-3", timeout=3000)
    qtbot.waitUntil(
        lambda: any(key[1] == "thread-2" for key in view._thread_data_cache),
        timeout=3000,
    )

    original_host = view.messages_host
    original_cards = dict(view._message_cards)

    def select_thread(thread_id: str) -> None:
        for row in range(view.conversation_list.count()):
            item = view.conversation_list.item(row)
            if item and str(item.data(Qt.UserRole)["thread_id"]) == thread_id:
                view.conversation_list.setCurrentRow(row)
                return
        raise AssertionError(f"Không tìm thấy {thread_id}")

    select_thread("thread-2")
    qtbot.waitUntil(lambda: view._rendered_thread == "thread-2", timeout=3000)
    select_thread("thread-3")
    qtbot.waitUntil(lambda: view._rendered_thread == "thread-3", timeout=3000)
    assert view.messages_host is original_host
    assert all(view._message_cards[message_id] is card for message_id, card in original_cards.items())
    assert view.content_stack.currentWidget() is view.scroll
    view.close()
    storage.close()


def test_conversation_search_uses_single_storage_query(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event(0, "thread-search-me"))
    view = ChatView(paths, storage, "account-1")
    qtbot.addWidget(view)

    def unexpected_query(*_args, **_kwargs):
        raise AssertionError("search must not run a second matching-thread query")

    monkeypatch.setattr(storage, "matching_threads_for_query", unexpected_query)
    view._thread_search = "thread-search-me"
    view.refresh()
    assert view.conversation_list.count() == 1
    assert view.conversation_list.item(0).data(Qt.UserRole)["thread_id"] == "thread-search-me"
    view.close()
    storage.close()


def test_media_filename_inference_and_sanitizing():
    assert sanitize_filename(r"C:\folder\bad:name?.JPG") == "bad_name_.JPG"
    assert sanitize_filename("CON.txt") == "_CON.txt"
    assert infer_media_filename({"original_name": "photo.JPEG", "detected_mime": "image/png"}) == "photo.JPEG"
    assert infer_media_filename(
        {"original_name": "report", "detected_mime": "image/webp", "declared_mime": "image/jpeg"}
    ) == "report.webp"
    assert infer_media_filename({"original_name": "..", "media_id": "abc", "declared_mime": "application/pdf"}) == "media-abc.pdf"
    assert infer_media_filename({"media_id": "fallback", "kind": "file"}) == "media-fallback.bin"


def test_media_download_emits_media_id_signal(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    blob = paths.media_dir / "original.bin"
    blob.write_bytes(b"original bytes")
    view = ChatView(paths, storage, "account-1")
    qtbot.addWidget(view)
    saved = []
    view.saveMedia.connect(saved.append)
    message = {"message_id": "msg-file", "sender_id": "sender-1", "kind": "file", "text": "", "is_read": 1}
    media = {
        "media_id": "media-file",
        "message_id": "msg-file",
        "scope": "message",
        "kind": "file",
        "state": "downloaded",
        "relative_path": blob.name,
        "original_name": "original.bin",
    }
    row = view._build_message_row(message, [media], False)
    view.messages_layout.addWidget(row)
    download = next(button for button in row.findChildren(QPushButton) if button.text() == "Tải")
    download.click()
    assert saved == ["media-file"]
    assert blob.read_bytes() == b"original bytes"
    assert not any(button.text() in {"Mở tệp", "Mở ứng dụng ngoài"} for button in row.findChildren(QPushButton))
    view.close()
    storage.close()


def test_message_image_grid_is_responsive_and_lazy(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    items = []
    for index in range(3):
        path = paths.media_dir / f"grid-{index}.png"
        _png(path, size=48)
        items.append(
            {
                "media_id": f"grid-media-{index}",
                "scope": "message",
                "kind": "image",
                "state": "downloaded",
                "relative_path": path.name,
                "original_name": path.name,
            }
        )
    message = {"message_id": "grid-message", "sender_id": "sender-1", "kind": "image", "text": "", "is_read": 1}
    card = MessageCardWidget(
        paths,
        message,
        items,
        _PixmapCache(),
        False,
        False,
        "light",
        lambda _value: None,
        lambda _value: None,
        lambda _value: None,
        lambda _value, _media: None,
        on_save=lambda _value: None,
        auto_request_thumbnails=False,
    )
    qtbot.addWidget(card)
    card.show()
    grid = card.media_grids[0]
    assert isinstance(grid, MediaGridWidget)
    assert len(grid.tiles) == 3
    assert all(isinstance(tile, MediaTileWidget) for tile in grid.tiles.values())
    assert not card.findChildren(MediaCardWidget)
    grid.resize(420, 300)
    qtbot.waitUntil(lambda: max(tile.width() for tile in grid.tiles.values()) < 260, timeout=1000)
    assert grid._columns == 2
    assert grid.height() > 0
    multi_width = max(tile.width() for tile in grid.tiles.values())
    assert all(tile._thumbnail_request is not None for tile in grid.tiles.values())
    grid.activate_thumbnails()
    qtbot.waitUntil(lambda: all(not tile._image_label.pixmap().isNull() for tile in grid.tiles.values()), timeout=3000)

    single = MessageCardWidget(
        paths,
        message,
        [items[0]],
        _PixmapCache(),
        False,
        False,
        "light",
        lambda _value: None,
        lambda _value: None,
        lambda _value: None,
        lambda _value, _media: None,
        on_save=lambda _value: None,
        auto_request_thumbnails=False,
    )
    qtbot.addWidget(single)
    single.show()
    single_grid = single.media_grids[0]
    single_grid.resize(420, 300)
    assert single_grid._columns == 1
    assert next(iter(single_grid.tiles.values())).width() > multi_width
    card.close()
    single.close()


def test_outgoing_row_right_alignment_delivery_and_reply(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    view = ChatView(paths, storage, "account-1")
    qtbot.addWidget(view)
    message = {
        "message_id": "msg-self",
        "thread_id": "thread-1",
        "sender_id": "self-1",
        "sender_name": "Tôi",
        "is_self": 1,
        "direction": "outgoing",
        "is_read": 0,
        "delivery_status": "sending",
        "cli_msg_id": "cli-1",
        "client_request_id": "request-1",
        "kind": "text",
        "text": "Tin gửi đi",
    }
    row = view._build_message_row(message, [], True)
    view.messages_layout.addWidget(row)
    assert isinstance(row, MessageRowWidget)
    assert row.is_self
    assert row.avatar_widget is None
    assert not row.show_header
    assert bool(row.layout().itemAt(1).alignment() & Qt.AlignRight)
    row.resize(600, row.sizeHint().height())
    row.layout().activate()
    QApplication.processEvents()
    assert row.card.x() + row.card.width() == row.width()
    assert row.card.x() > row.width() // 2
    assert row.card.objectName() == "MessageCardSelf"
    assert not row.card.findChildren(QLabel, "MsgSender")
    assert row.card.read_dot is None and row.card.read_tag is None
    assert row.card.delivery_state_lbl.text() == "Đang gửi"
    assert "msg-self" not in view._session_unread_ids
    row.card.set_delivery_status("failed")
    assert row.card.delivery_state_lbl.text() == "Gửi thất bại"
    assert row.card.property("deliveryStatus") == "failed"

    replies = []
    view.replyRequested.connect(replies.append)

    monkeypatch.setattr(row.card, "_exec_context_menu", lambda menu, _position: menu.actions()[0])
    row.card.customContextMenuRequested.emit(QPoint(4, 4))
    assert replies
    assert replies[0]["messageId"] == "msg-self"
    assert replies[0]["cliMsgId"] == "cli-1"
    assert replies[0]["text"] == "Tin gửi đi"
    view.close()
    storage.close()


def test_infinite_scroll_loads_once_and_preserves_visible_anchor(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(INITIAL_PAGE_SIZE + 10):
        storage.apply_event(_event(index))
    view = ChatView(paths, storage, "account-1")
    view.resize(800, 320)
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: len(view._message_cards) == INITIAL_PAGE_SIZE, timeout=3000)
    qtbot.waitUntil(lambda: not view._pending_prepend_messages and view._pending_scroll_mode is None, timeout=3000)
    view._auto_read_timer.stop()
    original_list = storage.list_messages
    older_queries = []

    def tracked_list(*args, **kwargs):
        if kwargs.get("before") is not None:
            older_queries.append(kwargs["before"])
        return original_list(*args, **kwargs)

    monkeypatch.setattr(storage, "list_messages", tracked_list)
    scrollbar = view.scroll.verticalScrollBar()
    scrollbar.setValue(0)
    assert view._loading_older
    anchor = view._older_anchor
    assert anchor is not None
    anchor_row, anchor_viewport_y, _content_y, _scroll_value = anchor
    view._on_scroll_changed(0)
    qtbot.waitUntil(lambda: len(view._message_cards) == INITIAL_PAGE_SIZE + 10 and not view._loading_older, timeout=3000)
    assert len(older_queries) == 1
    assert not view._loading_older
    assert not view._has_more_messages
    assert view._load_more_btn is None
    assert abs(anchor_row.mapTo(view.scroll.viewport(), QPoint(0, 0)).y() - anchor_viewport_y) <= 2
    assert INFINITE_SCROLL_THRESHOLD == 100
    view.close()
    storage.close()


def test_older_row_recall_refresh_and_filtered_rebuild(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(INITIAL_PAGE_SIZE + 35):
        storage.apply_event(_event(index))
    storage.mark_thread_read("account-1", "thread-1")
    original_list = storage.list_messages

    def targeted_message(account_id, message_id):
        return next(
            (
                item
                for item in original_list(account_id, "thread-1", limit=1000)
                if str(item.get("message_id")) == message_id
            ),
            None,
        )

    monkeypatch.setattr(storage, "get_message", targeted_message, raising=False)
    view = ChatView(paths, storage, "account-1")
    view.resize(800, 420)
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: len(view._message_cards) == INITIAL_PAGE_SIZE, timeout=3000)
    qtbot.waitUntil(lambda: not view._pending_prepend_messages, timeout=3000)
    view._auto_read_timer.stop()
    view._load_older_messages()
    qtbot.waitUntil(lambda: "msg-15" in view._message_cards, timeout=3000)
    qtbot.waitUntil(lambda: not view._loading_older, timeout=3000)
    assert "msg-15" in view._message_cards

    storage.apply_event(
        {
            "eventId": "undo-15",
            "connectionId": "connection-1",
            "seq": 1000,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {"messageId": "msg-15", "occurredAtMs": 1_700_000_100_000},
            "raw": {},
        }
    )
    view.refresh_message("msg-15")
    assert view._message_cards["msg-15"].recall_banner is not None
    assert view._message_cards["msg-15"]._message["is_recalled"] == 1

    view._on_recall_only_toggled(True)
    qtbot.waitUntil(lambda: view._rendered_filter == (True, "") and "msg-15" in view._message_cards, timeout=3000)
    assert [item["message_id"] for item in view._rendered_messages] == ["msg-15"]

    # A second older recall arrives while the filtered page is already open.
    # Incremental latest-page merging would miss it; the filtered page must rebuild.
    storage.apply_event(
        {
            "eventId": "undo-20",
            "connectionId": "connection-1",
            "seq": 1001,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {"messageId": "msg-20", "occurredAtMs": 1_700_000_101_000},
            "raw": {},
        }
    )
    view.refresh_message("msg-20")
    qtbot.waitUntil(lambda: "msg-20" in view._message_cards, timeout=3000)
    assert [item["message_id"] for item in view._rendered_messages] == ["msg-15", "msg-20"]
    view.close()
    storage.close()


def test_animated_sticker_tile_uses_shared_cacheless_movie_and_retains_source(qtbot, tmp_path):
    from PIL import Image

    paths = AppPaths(tmp_path)
    paths.ensure()
    first = Image.new("RGBA", (32, 32), (255, 0, 0, 255))
    second = Image.new("RGBA", (32, 32), (0, 255, 0, 255))
    buffer = tmp_path / "sticker.gif"
    first.save(buffer, save_all=True, append_images=[second], duration=80, loop=0)
    digest = hashlib.sha256(buffer.read_bytes()).hexdigest()
    sticker = paths.blob_path(digest)
    sticker.parent.mkdir(parents=True, exist_ok=True)
    sticker.write_bytes(buffer.read_bytes())
    tile = MediaTileWidget(
        paths,
        {
            "media_id": "sticker-media",
            "kind": "sticker",
            "state": "downloaded",
            "relative_path": paths.blob_relative_path(digest),
            "original_name": "sticker.gif",
            "detected_mime": "image/gif",
        },
        _PixmapCache(),
        lambda _value: None,
        lambda _value: None,
        lambda _path, _media: None,
        auto_request_thumbnails=False,
    )
    qtbot.addWidget(tile)
    tile.show()
    assert isinstance(tile._animated_label, AnimatedImageLabel)
    assert tile._movie is not None
    assert tile._movie.isValid()
    assert tile._movie.cacheMode() == tile._movie.CacheMode.CacheNone
    tile.activate_thumbnails()
    qtbot.waitUntil(lambda: tile._movie.state() == tile._movie.MovieState.Running, timeout=3000)
    tile.deactivate()
    assert tile._movie.state() == tile._movie.MovieState.NotRunning
    assert tile._animated_label.source_path == sticker
    tile.activate_thumbnails()
    qtbot.waitUntil(lambda: tile._movie.state() == tile._movie.MovieState.Running, timeout=3000)
    assert all(child.parentWidget() is not None and not child.isWindow() for child in tile.findChildren(QWidget))
    tile.cleanup()
    tile.close()


def test_animated_fullscreen_preview_plays_and_cleans_up(qtbot, tmp_path):
    from PIL import Image

    paths = AppPaths(tmp_path)
    paths.ensure()
    source = tmp_path / "preview.gif"
    first = Image.new("RGB", (48, 24), "red")
    second = Image.new("RGB", (48, 24), "blue")
    source.write_bytes(b"")
    first.save(source, format="GIF", save_all=True, append_images=[second], duration=90, loop=0)
    media = {
        "media_id": "preview-media",
        "kind": "image",
        "original_name": "preview.gif",
        "detected_mime": "image/gif",
        "size_bytes": source.stat().st_size,
    }
    dialog = ImagePreviewDialog(source, media, lambda _value: None, lambda _value: None)
    qtbot.addWidget(dialog)
    dialog.show()
    assert isinstance(dialog._animated_label, AnimatedImageLabel)
    qtbot.waitUntil(
        lambda: dialog._animated_label.movie is not None
        and dialog._animated_label.movie.state() == dialog._animated_label.movie.MovieState.Running,
        timeout=3000,
    )
    assert all(button.isHidden() for button in dialog.findChildren(QPushButton) if button.text() in {"Thu nhỏ", "Vừa khung", "Phóng to"})
    dialog.accept()
    assert dialog._animated_label.movie is None


def test_video_player_source_is_lazy_and_cleanup_clears_it(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    blob = paths.media_dir / "video.mp4"
    blob.write_bytes(b"not-a-playable-video")
    player = VideoPlayerWidget(
        paths,
        {
            "media_id": "video-media",
            "kind": "video",
            "state": "downloaded",
            "relative_path": blob.name,
            "original_name": "video.mp4",
        },
        _PixmapCache(),
        lambda _value: None,
    )
    qtbot.addWidget(player)
    player.show()
    assert player.player.source().isEmpty()
    assert not player.video_widget.isWindow()
    player.activate_thumbnails()
    assert not player.player.source().isEmpty()
    player.deactivate()
    assert player.player.source().isEmpty()
    player.close()


def test_video_player_uses_non_native_sink_and_pauses_other_players(qtbot, tmp_path):
    from PySide6.QtGui import QImage
    from PySide6.QtMultimedia import QVideoFrame

    paths = AppPaths(tmp_path)
    paths.ensure()
    blob = paths.media_dir / "video.mp4"
    blob.write_bytes(b"not-a-playable-video")
    media = {
        "media_id": "video-media-1",
        "kind": "video",
        "state": "downloaded",
        "detected_mime": "video/mp4",
        "relative_path": blob.name,
        "original_name": "video.mp4",
    }
    first = VideoPlayerWidget(paths, media, _PixmapCache(), lambda _value: None)
    second = VideoPlayerWidget(paths, {**media, "media_id": "video-media-2"}, _PixmapCache(), lambda _value: None)
    qtbot.addWidget(first)
    qtbot.addWidget(second)
    first.show()
    second.show()

    # Feed a frame through the video sink and verify non-native surface stores it cleanly.
    img = QImage(32, 32, QImage.Format_ARGB32)
    img.fill(0xFF112233)
    first._on_video_frame(QVideoFrame(img))
    assert not first.video_widget._frame_image.isNull()

    # Starting playback on one player pauses any other tracked active player.
    class FakeState:
        def __init__(self, playing):
            self.playing = playing
            self.paused = False

    from PySide6.QtMultimedia import QMediaPlayer

    paused_calls = []
    first.player.playbackState = lambda: QMediaPlayer.PlayingState
    first.player.pause = lambda: paused_calls.append("paused")
    VideoPlayerWidget._active_players.add(first)
    second._pause_other_players()
    assert paused_calls == ["paused"]

    first.cleanup()
    second.cleanup()
    assert first.video_widget._frame_image.isNull()

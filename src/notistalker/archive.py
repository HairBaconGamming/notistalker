from __future__ import annotations

import queue
import threading
import time
from typing import Any, Callable

from .storage import Storage


class ArchiveService:
    def __init__(
        self,
        storage: Storage,
        media_ids_callback: Callable[[list[str]], None],
        committed_callback: Callable[[dict[str, Any]], None],
        ack_callback: Callable[[str], None],
        error_callback: Callable[[str], None],
        avatar_urls_callback: Callable[[list[str]], None] | None = None,
    ):
        self.storage = storage
        self.media_ids_callback = media_ids_callback
        self.committed_callback = committed_callback
        self.ack_callback = ack_callback
        self.error_callback = error_callback
        self.avatar_urls_callback = avatar_urls_callback
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="notistalker-archive", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, event: dict[str, Any]) -> None:
        self._validate(event)
        self._queue.put(event)

    @staticmethod
    def _validate(event: dict[str, Any]) -> None:
        for field in ("eventId", "connectionId", "accountId", "eventType", "seq"):
            if field not in event:
                raise ValueError(f"Thiếu trường {field}")
        if event["eventType"] not in {"message", "undo", "reaction"}:
            raise ValueError("Loại sự kiện không hợp lệ")
        normalized = event.get("normalized")
        if not isinstance(normalized, dict):
            raise ValueError("Thiếu dữ liệu chuẩn hóa")
        media = normalized.get("media") or []
        if not isinstance(media, list) or len(media) > 50:
            raise ValueError("Danh sách media không hợp lệ")
        for item in media:
            candidates = item.get("candidates") or []
            if not isinstance(candidates, list) or len(candidates) > 10:
                raise ValueError("Danh sách URL media không hợp lệ")

    def _run(self) -> None:
        while True:
            first = self._queue.get()
            if first is None:
                self._queue.task_done()
                return
            batch = [first]
            stop_after = False
            while len(batch) < 32:
                try:
                    nxt = self._queue.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    stop_after = True
                    break
                batch.append(nxt)

            try:
                now_ms = time.time_ns() // 1_000_000
                for ev in batch:
                    ev["receivedAtMs"] = int(ev.get("receivedAtMs") or now_ms)

                all_media_ids: list[str] = []
                all_avatar_urls: list[str] = []
                results: list[tuple[str, str, dict[str, Any]]] = []

                if hasattr(self.storage, "apply_events_batch"):
                    batch_results = self.storage.apply_events_batch(batch)
                    if len(batch_results) != len(batch):
                        raise RuntimeError("Số kết quả batch không khớp số sự kiện")
                    for ev, res in zip(batch, batch_results):
                        results.append((str(ev["eventId"]), str(ev["eventType"]), res))
                        all_media_ids.extend(res.get("mediaIds") or ())
                        all_avatar_urls.extend(res.get("avatarUrls") or ())
                else:
                    for ev in batch:
                        res = self.storage.apply_event(ev)
                        results.append((str(ev["eventId"]), str(ev["eventType"]), res))
                        all_media_ids.extend(res.get("mediaIds") or ())
                        all_avatar_urls.extend(res.get("avatarUrls") or ())

                if all_media_ids:
                    self.media_ids_callback(all_media_ids)
                if all_avatar_urls and self.avatar_urls_callback:
                    self.avatar_urls_callback(list(dict.fromkeys(all_avatar_urls)))
                for _event_id, event_type, res in results:
                    committed = dict(res)
                    committed["eventType"] = event_type
                    self.committed_callback(committed)
                for event_id, _event_type, _res in results:
                    self.ack_callback(event_id)
            except Exception:
                # A bad event must not discard its neighbours. The batch transaction
                # has rolled back, so retry each event with its own transaction.
                for ev in batch:
                    try:
                        res = self.storage.apply_event(ev)
                        if res.get("mediaIds"):
                            self.media_ids_callback(res["mediaIds"])
                        if res.get("avatarUrls") and self.avatar_urls_callback:
                            self.avatar_urls_callback(res["avatarUrls"])
                        committed = dict(res)
                        committed["eventType"] = str(ev["eventType"])
                        self.committed_callback(committed)
                        self.ack_callback(str(ev["eventId"]))
                    except Exception as inner_err:
                        self.error_callback(type(inner_err).__name__)
            finally:
                for _ in range(len(batch) + (1 if stop_after else 0)):
                    self._queue.task_done()
            if stop_after:
                return

    def stop(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=10)

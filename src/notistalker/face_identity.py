from __future__ import annotations

import concurrent.futures
import hashlib
import threading
from pathlib import Path
from typing import Any

from .face_engine import DEFAULT_FACE_MODEL_SPECS, FaceModelManager
from .face_identity_observer import FaceIdentityObserver
from .face_repository import DEFAULT_FACE_MARGIN, DEFAULT_FACE_THRESHOLD, FACE_MODEL_VERSION, FaceRepository


class FaceIdentityService:
    def __init__(self, storage: Any, paths: Any, *, engine: Any = None, model_manager: Any = None, observer: Any = None):
        self.storage = storage
        self.paths = paths
        self.repository = FaceRepository(storage)
        self.model_manager = model_manager or FaceModelManager(paths.face_models_dir, DEFAULT_FACE_MODEL_SPECS)
        self._engine = engine
        self.observer = observer or FaceIdentityObserver(self.repository)
        self._enabled = False
        self._auto_label = True
        self._threshold = DEFAULT_FACE_THRESHOLD
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="notistalker-face")
        self._jobs: set[concurrent.futures.Future] = set()
        self._jobs_lock = threading.RLock()
        self._closed = False

    def status(self) -> dict[str, Any]:
        model = self.model_manager.status()
        return {
            **model,
            "enabled": self._enabled,
            "auto_label": self._auto_label,
            "similarity_threshold": self._threshold,
            "runner_up_margin": DEFAULT_FACE_MARGIN,
            "queued_jobs": len(self._jobs),
        }

    def set_threshold(self, value: Any) -> float:
        try:
            threshold = float(value)
        except (TypeError, ValueError) as error:
            raise ValueError("Ngưỡng so khớp không hợp lệ.") from error
        if not 0.0 <= threshold <= 0.99:
            raise ValueError("Ngưỡng so khớp phải từ 0.0 đến 0.99.")
        self._threshold = threshold
        return threshold

    def set_auto_label(self, enabled: bool) -> None:
        self._auto_label = bool(enabled)

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("Face AI đã đóng.")
        if not enabled:
            self._enabled = False
            return self.status()
        if self._enabled:
            return self.status()
        self._submit(self._enable_models)
        return self.status()

    def _enable_models(self) -> None:
        try:
            if self._engine is None:
                self._engine = self.model_manager.engine()
            self._enabled = True
        except Exception:
            self._enabled = False

    def _submit(self, function, *args):
        with self._jobs_lock:
            if self._closed or len(self._jobs) >= 16:
                raise RuntimeError("Hàng đợi Face AI đang đầy hoặc đã đóng.")
            future = self._executor.submit(function, *args)
            self._jobs.add(future)
            future.add_done_callback(self._forget_job)
            return future

    def _forget_job(self, future: concurrent.futures.Future) -> None:
        with self._jobs_lock:
            self._jobs.discard(future)

    def process_media(
        self,
        account_id: str,
        media_id: str,
        image_bytes: bytes,
        source_message: dict[str, Any],
        *,
        wait: bool = True,
        timeout_s: float = 25.0,
    ) -> dict[str, Any]:
        if not self._enabled:
            return {"status": "disabled", "face_count": 0, "labels": []}
        if self._engine is None:
            return {**self.model_manager.status(), "face_count": 0, "labels": []}
        future = self._submit(self._process_media, account_id, media_id, image_bytes, source_message)
        if not wait:
            return {"status": "queued"}
        return future.result(timeout=timeout_s)

    def _process_media(self, account_id: str, media_id: str, image_bytes: bytes, source_message: dict[str, Any]) -> dict[str, Any]:
        try:
            detected = self._engine.analyze(image_bytes)
            observations = []
            for index, face in enumerate(detected):
                crop_name = f"{hashlib.sha256(media_id.encode('utf-8')).hexdigest()[:20]}_{index}.png"
                crop_path = self.paths.face_crops_dir / crop_name
                crop_path.parent.mkdir(parents=True, exist_ok=True)
                crop_path.write_bytes(face.crop_png)
                observations.append({
                    "face_index": index,
                    "embedding": face.embedding,
                    "bbox": face.bbox,
                    "crop_relative_path": crop_name,
                    "thread_id": source_message.get("thread_id") or "",
                    "message_id": source_message.get("message_id") or "",
                    "sender_id": source_message.get("sender_id") or "",
                    "sender_name": source_message.get("sender_name") or "",
                    "created_at_ms": source_message.get("event_at_ms") or source_message.get("received_at_ms") or 0,
                })
            result = self.repository.record_analysis(
                account_id,
                media_id,
                observations,
                model_version=FACE_MODEL_VERSION,
                threshold=self._threshold,
            )
            labels = result["labels"]
            result["observer"] = self.observer.observe(account_id, source_message, labels) if self._auto_label else {"status": "disabled"}
            labels = self.repository.labels_for_media(account_id, media_id)
            result["labels"] = labels
            result["context"] = f"[Ảnh có mặt: {', '.join(self.repository.context_label(label) for label in labels)}]" if labels else ""
            return result
        except Exception as error:
            self.repository.record_analysis(account_id, media_id, [], status="error", error=str(error))
            return {"status": "error", "error": str(error), "face_count": 0, "labels": []}

    def context_for_messages(self, account_id: str, message_ids: list[str]) -> dict[str, str]:
        return self.repository.context_for_messages(account_id, message_ids)

    def list_clusters(self, account_id: str, **kwargs) -> dict[str, Any]:
        return self.repository.list_clusters(account_id, **kwargs)

    def get_cluster(self, account_id: str, cluster_id: int) -> dict[str, Any] | None:
        return self.repository.get_cluster(account_id, cluster_id)

    def label_cluster(self, account_id: str, cluster_id: int, user_id: str, display_name: str) -> dict[str, Any]:
        return self.repository.label_cluster(account_id, cluster_id, user_id, display_name, source="manual")

    def resolve_suggestion(self, account_id: str, suggestion_id: str, accept: bool) -> dict[str, Any]:
        return self.repository.resolve_suggestion(account_id, suggestion_id, accept)

    def delete_cluster(self, account_id: str, cluster_id: int) -> dict[str, Any]:
        crop_names = self.repository.delete_cluster(account_id, cluster_id)
        for name in crop_names:
            self._safe_crop(name).unlink(missing_ok=True)
        return {"deleted": True, "cluster_id": int(cluster_id)}

    def delete_account_data(self, account_id: str) -> dict[str, Any]:
        crop_names = self.repository.delete_account_data(account_id)
        for name in crop_names:
            self._safe_crop(name).unlink(missing_ok=True)
        return {"deleted": True, "account_id": account_id, "crop_count": len(crop_names)}

    def _safe_crop(self, relative_name: str) -> Path:
        name = str(relative_name or "")
        if not name or name != Path(name).name or name in {".", ".."}:
            raise ValueError("Đường dẫn crop không hợp lệ.")
        root = self.paths.face_crops_dir.resolve()
        candidate = (root / name).resolve()
        if candidate.parent != root:
            raise ValueError("Đường dẫn crop không hợp lệ.")
        return candidate

    def crop_file(self, account_id: str, observation_id: str) -> Path:
        return self._safe_crop(self.repository.crop_path(account_id, observation_id))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._enabled = False
        self._executor.shutdown(wait=True, cancel_futures=False)

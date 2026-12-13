from __future__ import annotations

import hashlib

import httpx

from notistalker.face_engine import DetectedFace, FaceModelManager, FaceModelSpec
from notistalker.face_identity import FaceIdentityService
from notistalker.face_identity_observer import FaceIdentityObserver
from notistalker.face_repository import FACE_MODEL_VERSION, FaceRepository, cosine_similarity
from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import SCHEMA_VERSION, Storage


def _storage(tmp_path, account="account-1"):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key(), paths=paths)
    storage.ensure_account(account)
    return storage


def _event(seq, message_id, text, *, timestamp=1_700_000_000_000, sender="user-1", name="Trần Nam", kind="text", mentions=None):
    return {
        "eventId": f"event-{seq}", "connectionId": "connection-1", "seq": seq,
        "eventType": "message", "accountId": "account-1",
        "normalized": {
            "messageId": message_id, "threadId": "thread-1", "threadKind": "group",
            "senderId": sender, "senderName": name, "serverTsMs": timestamp,
            "kind": kind, "text": text, "media": [], "mentions": mentions or [],
        },
        "raw": {},
    }


def _observation(vector, index=0, **kwargs):
    return {
        "face_index": index, "embedding": vector, "thread_id": "thread-1", "message_id": "m-image",
        "sender_id": "user-1", "sender_name": "Trần Nam", "created_at_ms": 1_700_000_000_000,
        **kwargs,
    }


def test_face_schema_and_incremental_clustering(tmp_path):
    storage = _storage(tmp_path)
    try:
        assert SCHEMA_VERSION == 18
        tables = {row[0] for row in storage.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"face_clusters", "face_observations", "face_image_analyses", "face_identity_suggestions"} <= tables
        repo = FaceRepository(storage)
        first = repo.record_analysis("account-1", "media-1", [_observation([1.0, 0.0])])
        assert first["labels"][0]["label"] == "unknown_01"
        second = repo.record_analysis("account-1", "media-2", [_observation([0.99, 0.01], message_id="m-2")])
        assert second["labels"][0]["cluster_id"] == first["labels"][0]["cluster_id"]
        assert second["labels"][0]["sample_count"] == 2
        third = repo.record_analysis("account-1", "media-3", [_observation([0.0, 1.0], message_id="m-3")])
        assert third["labels"][0]["label"] == "unknown_02"
        idempotent = repo.record_analysis("account-1", "media-1", [_observation([1.0, 0.0])])
        assert idempotent["idempotent"] is True
        contexts = repo.context_for_messages("account-1", ["m-image", "m-2", "m-3"])
        assert contexts["m-image"] == "[Ảnh có mặt: Ngườii lạ #01]"
        assert contexts["m-3"] == "[Ảnh có mặt: Ngườii lạ #02]"
        detail = repo.get_cluster("account-1", first["labels"][0]["cluster_id"])
        assert len(detail["samples"]) == 2
        assert "embedding" not in detail["samples"][0]
    finally:
        storage.close()


def test_face_multi_face_and_account_isolation(tmp_path):
    storage = _storage(tmp_path)
    try:
        storage.ensure_account("account-2")
        repo = FaceRepository(storage)
        multi = repo.record_analysis("account-1", "media-multi", [_observation([1, 0], 0), _observation([0, 1], 1)])
        assert multi["face_count"] == 2 and len(multi["labels"]) == 2
        other = repo.record_analysis("account-2", "media-other", [_observation([1, 0])])
        assert other["labels"][0]["account_id"] == "account-2"
        assert other["labels"][0]["cluster_id"] not in {item["cluster_id"] for item in multi["labels"]}
        assert cosine_similarity([0, 0], [1, 0]) == 0.0
    finally:
        storage.close()


def test_face_observer_only_promotes_direct_single_face_evidence(tmp_path):
    storage = _storage(tmp_path)
    try:
        storage.apply_event(_event(1, "m-image", "đây là mình", kind="image"))
        repo = FaceRepository(storage)
        analysis = repo.record_analysis("account-1", "media-1", [_observation([1, 0])])
        source = storage.get_message("account-1", "m-image")
        result = FaceIdentityObserver(repo).observe("account-1", source, analysis["labels"])
        assert result["status"] == "auto-accepted"
        assert result["cluster"]["user_id"] == "user-1"
        assert result["cluster"]["display_name"] == "Trần Nam"
        multi = repo.record_analysis("account-1", "media-2", [_observation([0, 1], 0), _observation([-1, 0], 1)])
        review = FaceIdentityObserver(repo).observe("account-1", source, multi["labels"])
        assert review["status"] == "review-required"
    finally:
        storage.close()


def test_face_service_saves_crops_and_labels(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key(), paths=paths)
    storage.ensure_account("account-1")
    storage.apply_event(_event(1, "m-image", "đây là mình", kind="image"))

    class FakeEngine:
        def analyze(self, _bytes):
            return [DetectedFace([1.0, 0.0], [1, 2, 30, 40], b"fake-png", 0.99)]

    class ReadyManager:
        def status(self):
            return {"state": "ready", "progress": 100, "error": "", "model_version": FACE_MODEL_VERSION}

    service = FaceIdentityService(storage, paths, engine=FakeEngine(), model_manager=ReadyManager())
    try:
        service._enable_models()
        source = storage.get_message("account-1", "m-image")
        result = service.process_media("account-1", "media-1", b"image", source)
        assert result["status"] == "completed"
        assert result["context"] == "[Ảnh có mặt: Trần Nam]"
        cluster = result["labels"][0]
        detail = service.get_cluster("account-1", cluster["cluster_id"])
        crop = service.crop_file("account-1", detail["samples"][0]["observation_id"])
        assert crop.read_bytes() == b"fake-png"
        deleted = service.delete_cluster("account-1", cluster["cluster_id"])
        assert deleted["deleted"] is True and not crop.exists()
    finally:
        service.close()
        storage.close()


def test_face_model_download_verifies_checksum(tmp_path):
    content = b"verified-onnx-model"
    url = "https://raw.githubusercontent.com/opencv/opencv_zoo/model.onnx"

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == url
        return httpx.Response(200, content=content)

    spec = FaceModelSpec("model.onnx", url, hashlib.sha256(content).hexdigest(), "test")
    manager = FaceModelManager(tmp_path, [spec], client_factory=lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs))
    manager.ensure_models()
    assert (tmp_path / "model.onnx").read_bytes() == content
    assert manager.status()["state"] == "ready"


def test_face_v17_to_v18_migration_preserves_messages(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key(), paths=paths)
    storage.ensure_account("account-1")
    storage.apply_event(_event(1, "m-legacy", "legacy"))
    for table in ("face_identity_suggestions", "face_observations", "face_image_analyses", "face_clusters"):
        storage.connection.execute(f"DROP TABLE IF EXISTS {table}")
    storage.connection.execute("PRAGMA user_version=17")
    storage.connection.commit()
    storage.close()
    migrated = Storage(paths.database, new_key(), paths=paths)
    try:
        assert migrated.connection.execute("PRAGMA user_version").fetchone()[0] == 18
        assert migrated.get_message("account-1", "m-legacy")["text"] == "legacy"
        migrated.connection.execute("SELECT COUNT(*) FROM face_clusters").fetchone()
    finally:
        migrated.close()

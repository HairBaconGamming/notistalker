from __future__ import annotations

import json
import math
import sqlite3
import struct
import time
import uuid
from typing import Any

FACE_MODEL_VERSION = "yunet-sface-v1"
DEFAULT_FACE_THRESHOLD = 0.60
DEFAULT_FACE_MARGIN = 0.05


def now_ms() -> int:
    return int(time.time() * 1000)


def normalize_embedding(values: Any) -> list[float]:
    vector = [float(item) for item in values]
    norm = math.sqrt(sum(item * item for item in vector))
    return [item / norm for item in vector] if norm > 0 else []


def encode_embedding(values: Any) -> bytes:
    vector = normalize_embedding(values)
    if not vector:
        raise ValueError("Embedding khuôn mặt không hợp lệ.")
    return struct.pack(f"<{len(vector)}f", *vector)


def decode_embedding(blob: Any, dimensions: int) -> list[float]:
    if not blob or dimensions <= 0:
        return []
    try:
        return list(struct.unpack(f"<{dimensions}f", bytes(blob)))
    except (struct.error, TypeError, ValueError):
        return []


def cosine_similarity(left: Any, right: Any) -> float:
    a = normalize_embedding(left)
    b = normalize_embedding(right)
    if not a or not b or len(a) != len(b):
        return 0.0
    return max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))


def _public_cluster(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "cluster_id": int(row["cluster_id"]),
        "account_id": row["account_id"],
        "label": row["label"],
        "user_id": row["user_id"],
        "display_name": row["display_name"],
        "status": row["status"],
        "sample_count": int(row["sample_count"]),
        "model_version": row["model_version"],
        "created_at_ms": int(row["created_at_ms"]),
        "updated_at_ms": int(row["updated_at_ms"]),
        "last_seen_at_ms": int(row["last_seen_at_ms"]),
    }


def _unknown_display(label: str) -> str:
    suffix = label.rsplit("_", 1)[-1] if label else "01"
    return f"Ngườii lạ #{suffix}"


class FaceRepository:
    def __init__(self, storage: Any):
        self.storage = storage

    @property
    def db(self):
        return self.storage.connection

    def _cluster(self, account_id: str, cluster_id: int) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM face_clusters WHERE account_id = ? AND cluster_id = ?",
            (account_id, int(cluster_id)),
        ).fetchone()

    def _insert_observation(self, cluster_id: int, observation: dict[str, Any]) -> None:
        self.db.execute(
            """
            INSERT INTO face_observations(
                observation_id, cluster_id, account_id, thread_id, message_id, media_id,
                face_index, embedding, dimensions, crop_relative_path, bbox_json,
                model_version, sender_id, sender_name, created_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(observation.get("observation_id") or uuid.uuid4()),
                int(cluster_id), observation["account_id"], str(observation.get("thread_id") or ""),
                str(observation.get("message_id") or ""), observation["media_id"], int(observation["face_index"]),
                encode_embedding(observation["embedding"]), len(observation["embedding"]),
                str(observation.get("crop_relative_path") or ""), json.dumps(observation.get("bbox") or []),
                observation["model_version"], str(observation.get("sender_id") or ""),
                str(observation.get("sender_name") or ""), int(observation.get("created_at_ms") or now_ms()),
            ),
        )

    def _recompute_centroid(self, account_id: str, cluster_id: int, timestamp: int) -> None:
        rows = self.db.execute(
            "SELECT embedding, dimensions FROM face_observations WHERE account_id = ? AND cluster_id = ?",
            (account_id, int(cluster_id)),
        ).fetchall()
        vectors = [decode_embedding(row["embedding"], row["dimensions"]) for row in rows]
        vectors = [vector for vector in vectors if vector]
        if not vectors:
            return
        dimensions = len(vectors[0])
        if any(len(vector) != dimensions for vector in vectors):
            raise ValueError("Kích thước embedding không đồng nhất trong cụm.")
        centroid = normalize_embedding([sum(values) / len(vectors) for values in zip(*vectors)])
        self.db.execute(
            """
            UPDATE face_clusters SET centroid = ?, dimensions = ?, sample_count = ?,
                updated_at_ms = ?, last_seen_at_ms = MAX(last_seen_at_ms, ?)
            WHERE account_id = ? AND cluster_id = ?
            """,
            (encode_embedding(centroid), dimensions, len(vectors), timestamp, timestamp, account_id, int(cluster_id)),
        )

    def record_analysis(
        self,
        account_id: str,
        media_id: str,
        observations: list[dict[str, Any]],
        *,
        model_version: str = FACE_MODEL_VERSION,
        threshold: float = DEFAULT_FACE_THRESHOLD,
        margin: float = DEFAULT_FACE_MARGIN,
        status: str = "completed",
        error: str = "",
    ) -> dict[str, Any]:
        threshold = max(0.0, min(0.99, float(threshold)))
        margin = max(0.0, min(0.5, float(margin)))
        timestamp = now_ms()
        with self.storage._lock:
            existing = self.db.execute(
                "SELECT status, face_count FROM face_image_analyses WHERE account_id = ? AND media_id = ? AND model_version = ?",
                (account_id, media_id, model_version),
            ).fetchone()
            if existing and existing["status"] == "completed":
                return {"status": "completed", "face_count": int(existing["face_count"]), "labels": self.labels_for_media(account_id, media_id), "idempotent": True}
            self.db.execute("BEGIN IMMEDIATE")
            try:
                labels: list[dict[str, Any]] = []
                if status == "completed":
                    clusters = self.db.execute(
                        "SELECT * FROM face_clusters WHERE account_id = ? AND model_version = ?",
                        (account_id, model_version),
                    ).fetchall()
                    for observation in observations[:5]:
                        observation = {**observation, "account_id": account_id, "media_id": media_id, "model_version": model_version}
                        duplicate = self.db.execute(
                            "SELECT cluster_id FROM face_observations WHERE account_id = ? AND media_id = ? AND face_index = ? AND model_version = ?",
                            (account_id, media_id, int(observation["face_index"]), model_version),
                        ).fetchone()
                        if duplicate:
                            cluster = self._cluster(account_id, duplicate["cluster_id"])
                            if cluster:
                                labels.append(_public_cluster(cluster))
                            continue
                        vector = normalize_embedding(observation["embedding"])
                        if not vector:
                            raise ValueError("Embedding khuôn mặt không hợp lệ.")
                        scored = sorted(
                            ((cosine_similarity(vector, decode_embedding(row["centroid"], row["dimensions"])), row) for row in clusters),
                            key=lambda item: item[0], reverse=True,
                        )
                        best_score = scored[0][0] if scored else -1.0
                        second_score = scored[1][0] if len(scored) > 1 else -1.0
                        if scored and best_score >= threshold and best_score - second_score >= margin and len(vector) == scored[0][1]["dimensions"]:
                            cluster = scored[0][1]
                        else:
                            now = int(observation.get("created_at_ms") or timestamp)
                            cursor = self.db.execute(
                                """
                                INSERT INTO face_clusters(account_id, label, centroid, dimensions, sample_count, model_version, created_at_ms, updated_at_ms, last_seen_at_ms)
                                VALUES (?, '__pending__', ?, ?, 0, ?, ?, ?, ?)
                                """,
                                (account_id, encode_embedding(vector), len(vector), model_version, now, now, now),
                            )
                            cluster_id = int(cursor.lastrowid)
                            label = f"unknown_{cluster_id:02d}"
                            self.db.execute("UPDATE face_clusters SET label = ? WHERE cluster_id = ?", (label, cluster_id))
                            cluster = self._cluster(account_id, cluster_id)
                            clusters.append(cluster)
                        self._insert_observation(cluster["cluster_id"], observation)
                        self._recompute_centroid(account_id, cluster["cluster_id"], int(observation.get("created_at_ms") or timestamp))
                        labels.append(_public_cluster(self._cluster(account_id, cluster["cluster_id"])))
                self.db.execute(
                    """
                    INSERT INTO face_image_analyses(account_id, media_id, model_version, status, face_count, last_error, created_at_ms, updated_at_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, media_id, model_version) DO UPDATE SET
                        status = excluded.status, face_count = excluded.face_count,
                        last_error = excluded.last_error, updated_at_ms = excluded.updated_at_ms
                    """,
                    (account_id, media_id, model_version, status, len(observations) if status == "completed" else 0, error, timestamp, timestamp),
                )
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return {"status": status, "face_count": len(observations) if status == "completed" else 0, "labels": labels, "idempotent": False, "error": error}

    def labels_for_media(self, account_id: str, media_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            """
            SELECT c.* FROM face_observations o JOIN face_clusters c ON c.cluster_id = o.cluster_id
            WHERE o.account_id = ? AND o.media_id = ? ORDER BY o.face_index
            """,
            (account_id, media_id),
        ).fetchall()
        return [_public_cluster(row) for row in rows]

    @staticmethod
    def context_label(cluster: dict[str, Any]) -> str:
        if cluster.get("status") in {"manual", "auto-confirmed"} and (cluster.get("display_name") or cluster.get("user_id")):
            return str(cluster.get("display_name") or cluster.get("user_id"))
        return _unknown_display(str(cluster.get("label") or "unknown_01"))

    def context_for_messages(self, account_id: str, message_ids: list[str]) -> dict[str, str]:
        ids = [str(item) for item in dict.fromkeys(message_ids) if str(item)]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        rows = self.db.execute(
            f"""
            SELECT o.message_id, o.face_index, c.label, c.user_id, c.display_name, c.status
            FROM face_observations o JOIN face_clusters c ON c.cluster_id = o.cluster_id
            WHERE o.account_id = ? AND o.message_id IN ({placeholders})
            ORDER BY o.message_id, o.face_index
            """,
            (account_id, *ids),
        ).fetchall()
        grouped: dict[str, list[str]] = {}
        for row in rows:
            grouped.setdefault(row["message_id"], []).append(self.context_label(dict(row)))
        return {message_id: f"[Ảnh có mặt: {', '.join(names)}]" for message_id, names in grouped.items()}

    def list_clusters(self, account_id: str, *, search: str = "", filter_name: str = "all", limit: int = 50, offset: int = 0) -> dict[str, Any]:
        where = ["account_id = ?"]
        params: list[Any] = [account_id]
        if search.strip():
            where.append("(label LIKE ? OR display_name LIKE ? OR user_id LIKE ?)")
            term = f"%{search.strip()}%"
            params.extend([term, term, term])
        if filter_name == "unknown":
            where.append("status = 'unknown'")
        elif filter_name == "confirmed":
            where.append("status IN ('manual', 'auto-confirmed')")
        elif filter_name == "pending":
            where.append("EXISTS (SELECT 1 FROM face_identity_suggestions s WHERE s.cluster_id = face_clusters.cluster_id AND s.status = 'pending')")
        sql = f"SELECT * FROM face_clusters WHERE {' AND '.join(where)} ORDER BY updated_at_ms DESC LIMIT ? OFFSET ?"
        params.extend([max(1, min(200, int(limit))), max(0, int(offset))])
        rows = self.db.execute(sql, params).fetchall()
        items = []
        for row in rows:
            item = _public_cluster(row)
            item["prompt_label"] = self.context_label(item)
            item["pending_count"] = self.db.execute(
                "SELECT COUNT(*) FROM face_identity_suggestions WHERE cluster_id = ? AND status = 'pending'",
                (row["cluster_id"],),
            ).fetchone()[0]
            items.append(item)
        total = self.db.execute(f"SELECT COUNT(*) FROM face_clusters WHERE {' AND '.join(where)}", params[:-2]).fetchone()[0]
        return {"items": items, "total": int(total)}

    def get_cluster(self, account_id: str, cluster_id: int) -> dict[str, Any] | None:
        row = self._cluster(account_id, cluster_id)
        if not row:
            return None
        observations = self.db.execute(
            """
            SELECT observation_id, media_id, message_id, thread_id, face_index, crop_relative_path,
                   bbox_json, sender_id, sender_name, created_at_ms FROM face_observations
            WHERE account_id = ? AND cluster_id = ? ORDER BY created_at_ms DESC
            """,
            (account_id, int(cluster_id)),
        ).fetchall()
        suggestions = self.list_suggestions(account_id, cluster_id=cluster_id)
        return {"cluster": {**_public_cluster(row), "prompt_label": self.context_label(dict(row))}, "samples": [dict(item) for item in observations], "suggestions": suggestions}

    def create_suggestion(self, account_id: str, cluster_id: int, proposed: dict[str, Any], *, conflict: bool = False) -> dict[str, Any]:
        timestamp = now_ms()
        status = str(proposed.get("status") or ("conflict" if conflict else "pending"))
        suggestion = {
            "suggestion_id": uuid.uuid4().hex,
            "cluster_id": int(cluster_id),
            "account_id": account_id,
            "proposed_user_id": str(proposed.get("user_id") or ""),
            "proposed_display_name": str(proposed.get("display_name") or ""),
            "evidence_message_id": str(proposed.get("evidence_message_id") or ""),
            "evidence_text": str(proposed.get("evidence_text") or "")[:1000],
            "rule_version": str(proposed.get("rule_version") or "direct-evidence-v1"),
            "confidence": max(0.0, min(1.0, float(proposed.get("confidence") or 0.0))),
            "status": status,
            "created_at_ms": timestamp,
            "updated_at_ms": timestamp,
            "resolved_at_ms": timestamp if status in {"auto-accepted", "accepted", "rejected"} else 0,
        }
        with self.storage._lock:
            self.db.execute(
                """
                INSERT INTO face_identity_suggestions(suggestion_id, cluster_id, account_id, proposed_user_id,
                    proposed_display_name, evidence_message_id, evidence_text, rule_version, confidence,
                    status, created_at_ms, updated_at_ms, resolved_at_ms)
                VALUES (:suggestion_id, :cluster_id, :account_id, :proposed_user_id, :proposed_display_name,
                    :evidence_message_id, :evidence_text, :rule_version, :confidence, :status,
                    :created_at_ms, :updated_at_ms, :resolved_at_ms)
                """,
                suggestion,
            )
            self.db.commit()
        return suggestion

    def list_suggestions(self, account_id: str, *, cluster_id: int | None = None, status: str = "") -> list[dict[str, Any]]:
        where = ["account_id = ?"]
        params: list[Any] = [account_id]
        if cluster_id is not None:
            where.append("cluster_id = ?")
            params.append(int(cluster_id))
        if status:
            where.append("status = ?")
            params.append(status)
        rows = self.db.execute(
            f"SELECT * FROM face_identity_suggestions WHERE {' AND '.join(where)} ORDER BY created_at_ms DESC",
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def label_cluster(self, account_id: str, cluster_id: int, user_id: str, display_name: str, *, source: str = "manual", allow_merge: bool = True) -> dict[str, Any]:
        user_id = str(user_id or "").strip()
        display_name = " ".join(str(display_name or "").split())[:160]
        if not user_id or not display_name:
            raise ValueError("Cần user_id và tên hiển thị hợp lệ.")
        with self.storage._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                cluster = self._cluster(account_id, cluster_id)
                if not cluster:
                    raise ValueError("Cụm khuôn mặt không tồn tại.")
                target = self.db.execute(
                    """
                    SELECT * FROM face_clusters WHERE account_id = ? AND user_id = ? AND cluster_id != ?
                      AND status IN ('manual', 'auto-confirmed') ORDER BY sample_count DESC LIMIT 1
                    """,
                    (account_id, user_id, int(cluster_id)),
                ).fetchone()
                target_id = int(cluster_id)
                if target and allow_merge:
                    target_id = int(target["cluster_id"])
                    self.db.execute(
                        "UPDATE face_observations SET cluster_id = ? WHERE account_id = ? AND cluster_id = ?",
                        (target_id, account_id, int(cluster_id)),
                    )
                    self.db.execute("DELETE FROM face_clusters WHERE account_id = ? AND cluster_id = ?", (account_id, int(cluster_id)))
                status = "manual" if source == "manual" else "auto-confirmed"
                timestamp = now_ms()
                self.db.execute(
                    """
                    UPDATE face_clusters SET user_id = ?, display_name = ?, status = ?, updated_at_ms = ?
                    WHERE account_id = ? AND cluster_id = ?
                    """,
                    (user_id, display_name, status, timestamp, account_id, target_id),
                )
                self._recompute_centroid(account_id, target_id, timestamp)
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return _public_cluster(self._cluster(account_id, target_id))

    def resolve_suggestion(self, account_id: str, suggestion_id: str, accept: bool) -> dict[str, Any]:
        rows = self.list_suggestions(account_id, status="pending") + self.list_suggestions(account_id, status="conflict")
        suggestion = next((row for row in rows if row["suggestion_id"] == suggestion_id), None)
        if not suggestion:
            raise ValueError("Gợi ý không tồn tại hoặc đã được xử lý.")
        if accept:
            cluster = self.label_cluster(
                account_id, suggestion["cluster_id"], suggestion["proposed_user_id"], suggestion["proposed_display_name"], source="observer" if suggestion["status"] == "auto-accepted" else "manual",
            )
        else:
            cluster = self._cluster(account_id, suggestion["cluster_id"])
        with self.storage._lock:
            self.db.execute(
                "UPDATE face_identity_suggestions SET status = ?, updated_at_ms = ?, resolved_at_ms = ? WHERE suggestion_id = ?",
                ("accepted" if accept else "rejected", now_ms(), now_ms(), suggestion_id),
            )
            self.db.commit()
        return {"cluster": _public_cluster(cluster), "suggestion_id": suggestion_id, "accepted": accept}

    def delete_cluster(self, account_id: str, cluster_id: int) -> list[str]:
        with self.storage._lock:
            rows = self.db.execute(
                "SELECT crop_relative_path FROM face_observations WHERE account_id = ? AND cluster_id = ?",
                (account_id, int(cluster_id)),
            ).fetchall()
            cursor = self.db.execute("DELETE FROM face_clusters WHERE account_id = ? AND cluster_id = ?", (account_id, int(cluster_id)))
            self.db.commit()
        if cursor.rowcount == 0:
            raise ValueError("Cụm khuôn mặt không tồn tại.")
        return [str(row["crop_relative_path"]) for row in rows if row["crop_relative_path"]]

    def delete_account_data(self, account_id: str) -> list[str]:
        with self.storage._lock:
            rows = self.db.execute(
                "SELECT crop_relative_path FROM face_observations WHERE account_id = ?",
                (account_id,),
            ).fetchall()
            self.db.execute("DELETE FROM face_clusters WHERE account_id = ?", (account_id,))
            self.db.execute("DELETE FROM face_image_analyses WHERE account_id = ?", (account_id,))
            self.db.commit()
        return [str(row["crop_relative_path"]) for row in rows if row["crop_relative_path"]]

    def crop_path(self, account_id: str, observation_id: str) -> str:
        row = self.db.execute(
            "SELECT crop_relative_path FROM face_observations WHERE account_id = ? AND observation_id = ?",
            (account_id, observation_id),
        ).fetchone()
        if not row or not row["crop_relative_path"]:
            raise ValueError("Ảnh crop không tồn tại.")
        return str(row["crop_relative_path"])

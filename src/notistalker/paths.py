from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    root: Path

    @classmethod
    def default(cls) -> "AppPaths":
        configured = os.environ.get("NOTISTALKER_DATA_DIR")
        if configured:
            return cls(Path(configured).expanduser().resolve())
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / ".local" / "share"
        return cls((base / "Notistalker").resolve())

    @property
    def archive_dir(self) -> Path:
        return self.root / "archive"

    @property
    def database(self) -> Path:
        return self.archive_dir / "notistalker.sqlite3"

    @property
    def sessions_dir(self) -> Path:
        return self.root / "sessions"

    @property
    def media_dir(self) -> Path:
        return self.root / "media"

    @property
    def blobs_dir(self) -> Path:
        return self.media_dir / "blobs"

    @property
    def media_tmp_dir(self) -> Path:
        return self.media_dir / "tmp"

    @property
    def stickers_blobs_dir(self) -> Path:
        return self.media_dir / "stickers" / "blobs"

    @property
    def stickers_tmp_dir(self) -> Path:
        return self.media_dir / "stickers" / "tmp"

    @property
    def avatars_dir(self) -> Path:
        return self.media_dir / "avatars"

    @property
    def face_models_dir(self) -> Path:
        return self.root / "models" / "faces"

    @property
    def face_crops_dir(self) -> Path:
        return self.media_dir / "faces" / "crops"

    @property
    def spool_dir(self) -> Path:
        return self.root / "spool"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def config_file(self) -> Path:
        return self.root / "settings.json"

    @property
    def lock_file(self) -> Path:
        return self.root / "app.lock"

    @property
    def master_key_file(self) -> Path:
        return self.sessions_dir / "master.key"

    @property
    def project_dir(self) -> Path:
        return Path(__file__).resolve().parents[2]

    @property
    def sidecar_dir(self) -> Path:
        configured = os.environ.get("NOTISTALKER_SIDECAR_DIR")
        if configured:
            return Path(configured).expanduser().resolve()
        if getattr(sys, "frozen", False):
            return Path(sys._MEIPASS) / "sidecar"
        return self.project_dir / "sidecar"

    @property
    def cloudflared_binary(self) -> Path | None:
        configured = os.environ.get("NOTISTALKER_CLOUDFLARED")
        if configured:
            return Path(configured).expanduser().resolve()
        candidates = [
            self.project_dir / "runtime" / ("cloudflared.exe" if os.name == "nt" else "cloudflared"),
        ]
        if getattr(sys, "frozen", False):
            candidates.insert(0, Path(sys._MEIPASS) / "runtime" / ("cloudflared.exe" if os.name == "nt" else "cloudflared"))
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        found = shutil.which("cloudflared")
        return Path(found) if found else None

    @property
    def bundled_node(self) -> Path:
        configured = os.environ.get("NOTISTALKER_NODE")
        if configured:
            return Path(configured).expanduser().resolve()
        candidates = [
            self.project_dir / "runtime" / "node.exe",
            self.project_dir / "runtime" / "bin" / "node",
        ]
        if getattr(sys, "frozen", False):
            candidates.insert(0, Path(sys._MEIPASS) / "runtime" / ("node.exe" if os.name == "nt" else "node"))
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        found = shutil.which("node")
        if not found:
            raise RuntimeError("Không tìm thấy Node.js. Cài Node >= 22.5 hoặc đặt NOTISTALKER_NODE.")
        return Path(found)

    def ensure(self) -> None:
        for directory in (
            self.root,
            self.archive_dir,
            self.sessions_dir,
            self.media_dir,
            self.blobs_dir,
            self.media_tmp_dir,
            self.stickers_blobs_dir,
            self.stickers_tmp_dir,
            self.avatars_dir,
            self.face_models_dir,
            self.face_crops_dir,
            self.spool_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def session_file(self, account_id: str) -> Path:
        return self.sessions_dir / f"{account_id}.session"

    def spool_file(self, account_id: str) -> Path:
        return self.spool_dir / f"{account_id}.jsonl.enc"

    def blob_path(self, digest: str) -> Path:
        return self.blobs_dir / digest[:2] / digest

    def blob_relative_path(self, digest: str) -> str:
        return (Path("blobs") / digest[:2] / digest).as_posix()

    def sticker_blob_path(self, digest: str) -> Path:
        return self.stickers_blobs_dir / digest[:2] / digest

    def sticker_blob_relative_path(self, digest: str) -> str:
        return (Path("stickers") / "blobs" / digest[:2] / digest).as_posix()

    def avatar_path(self, digest: str) -> Path:
        return self.avatars_dir / f"{digest}.img"

    def avatar_relative_path(self, digest: str) -> str:
        return (Path("avatars") / f"{digest}.img").as_posix()

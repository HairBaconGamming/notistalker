from __future__ import annotations



import hashlib

import json

import logging

import os

import re

import shutil

import sys

import threading

import time

from datetime import datetime

import unicodedata

import uuid

from dataclasses import replace

from pathlib import Path

from typing import Any



import httpx

from PySide6.QtCore import QLockFile, QObject, QProcess, QRunnable, QThreadPool, QTimer, QUrl, Signal

from PySide6.QtGui import QDesktopServices

from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox, QVBoxLayout



from .ai import (

    ALLOWED_IMAGE_MIME_TYPES,

    CHAT_CONTEXT_TOOLS,

    CHAT_MEMORY_EDIT_TOOLS,

    CHAT_MEMORY_TOOLS,

    CURATED_MODELS,

    MAX_IMAGE_BYTES,

    MAX_IMAGE_COUNT,

    MAX_STICKERS_PER_REPLY,

    MAX_TOTAL_IMAGE_BYTES,

    STICKER_TOOL_NAME,

    WEAKNESS_PHOTO_TOOL_SAVE,

    WEAKNESS_PHOTO_TOOL_SEND,

    WEAKNESS_PHOTO_TOOLS,

    AiEngine,

    AiProviderError,

    AiSecretsStore,

    AiSettings,

    AiStreamCancelled,

    build_sticker_tool,

    compile_system_prompt,

    extract_ai_command,

    format_commands,

    is_key_compatible,

    mask_api_key,

    should_search_web,

)

from .ai_alerts import evaluate_local_importance, is_quiet_hour

from .prompt_store import (
    append_prompt_history,
    normalize_prompt_history,
    render_system_prompt,
    snapshot_from_settings,
)

from .ai_companion import (

    MediaCatalog,

    ModelRouter,

    ParsedCompanionReply,

    RoomAbortController,

    RoomSessionManager,

    ShadowProfilerTracker,

    apply_shadow_profiler_result,

    build_memory_packet,

    build_shadow_profiler_evidence,

    build_passive_profile_card,

    format_shadow_profiler_transcript,

    is_passive_profile_source,

    merge_shadow_transcript_entries,

    shadow_profiler_clean_text,

    should_track_shadow_message,

    SHADOW_PROFILER_MAX_MESSAGES,

    SHADOW_PROFILER_RECOVERY_LIMIT,

    compute_debounce_ms,

    compute_typing_delay_ms,

    format_multi_speaker_transcript,

    should_retrieve_episodic_memory,

    resolve_time_range_ms,

)

from .ai_memory import (

    MemberTraitCandidate,

    build_memory_query,

    MemoryCandidate,

    compress_context,

    consolidate_candidates,

    extract_local_memories,

    is_sensitive_text,

    merge_member_profile,

    select_memory_context,

)

from .ai_search import validate_query_plan

from .archive import ArchiveService

from .cloudflare import CloudflareTunnel

from .conversation_export import (

    ConversationExportError,

    SUPPORTED_FORMATS,

    default_export_filename,

    export_conversation,

)

from .face_identity import FaceIdentityService
from .media import MediaExportError, MediaService, MediaSettings, export_media_blob, validate_media_url

from .media_understanding import (

    ExtractionLimits,

    MediaUnderstandingError,

    RuntimeUnavailableError,

    SUPPORTED_MEDIA_SUFFIXES,

    UnsupportedMediaError,

    extract_text,

)

from .paths import AppPaths

from .remote_access import RemoteAccessService

from .security import SecretsStore, SessionStore, atomic_write, restrict_path_permissions

from .sidecar import SidecarSupervisor

from .stickers import StickerConversionError, StickerLimits, StickerService, fold_emotion

from .storage import Storage

from .ui.chat_view import ChatView, infer_media_filename, sanitize_filename

from .ui.composer import StickerPicker

from .ui.icons import brand_app_icon

from .ui.main_window import MainWindow

from .ui.sticker_creator import StickerCreator

from .ui.style import build_stylesheet





LOG = logging.getLogger("notistalker")



_ATTACHMENT_MIME_PATTERN = re.compile(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+", re.IGNORECASE)

_ATTACHMENT_MIME_BY_SUFFIX = {

    ".png": "image/png",

    ".jpg": "image/jpeg",

    ".jpeg": "image/jpeg",

    ".webp": "image/webp",

    ".gif": "image/gif",

}





_IMAGE_FORMAT_SPECS: dict[str, tuple[str, str]] = {

    "JPEG": (".jpg", "image/jpeg"),

    "PNG": (".png", "image/png"),

    "WEBP": (".webp", "image/webp"),

    "GIF": (".gif", "image/gif"),

}





def _detect_image_spec(path: Path) -> tuple[str, str, str] | None:

    """Return ``(PIL_FORMAT, suffix, mime)`` from image bytes, or None."""

    try:

        from PIL import Image



        with Image.open(path) as img:

            fmt = str(img.format or "").upper()

    except Exception:

        return None

    if fmt in _IMAGE_FORMAT_SPECS:

        suffix, mime = _IMAGE_FORMAT_SPECS[fmt]

        return fmt, suffix, mime

    return fmt or "UNKNOWN", "", ""





def _image_attachment(path: Path, *, original_name: Any, mime_hint: Any = None) -> dict[str, Any]:

    """Build an outbound image attachment the sidecar accepts.



    Empty or stale MIME/sha256 declarations or extensionless cache names are

    rejected as ``invalid_attachment``, so extension, MIME and sha256 are

    normalized against the actual file on disk.

    """

    spec = _detect_image_spec(path)

    mime = str(mime_hint or "").strip()

    if spec and spec[2]:

        mime = spec[2]

    elif not _ATTACHMENT_MIME_PATTERN.fullmatch(mime):

        mime = _ATTACHMENT_MIME_BY_SUFFIX.get(path.suffix.lower(), "image/jpeg")



    valid_suffix = (

        (spec[1] if spec and spec[1] else "")

        or (path.suffix.lower() if path.suffix.lower() in _ATTACHMENT_MIME_BY_SUFFIX else "")

        or next((sfx for sfx, m in _ATTACHMENT_MIME_BY_SUFFIX.items() if m == mime.lower()), ".jpg")

    )



    name = str(original_name or "").strip()

    if not name or len(name) > 255 or name in {".", ".."} or re.search(r"[\\/\x00-\x1f\x7f]", name):

        name = f"image{valid_suffix}"

    else:

        cur_suffix = Path(name).suffix.lower()

        suffix_matches = (

            cur_suffix in _ATTACHMENT_MIME_BY_SUFFIX

            and (

                not (spec and spec[1])

                or cur_suffix == spec[1]

                or (cur_suffix == ".jpeg" and spec[1] == ".jpg")

            )

        )

        if not suffix_matches:

            stem = Path(name).stem.strip(" .") or "image"

            name = f"{stem[:200]}{valid_suffix}"



    digest = hashlib.sha256()

    with path.open("rb") as handle:

        for chunk in iter(lambda: handle.read(1024 * 1024), b""):

            digest.update(chunk)

    return {

        "path": str(path),

        "kind": "image",

        "originalName": name,

        "declaredMime": mime,

        "declaredSize": path.stat().st_size,

        "sha256": digest.hexdigest(),

    }





STATE_MESSAGES = {

    "starting": "Đang khởi động bộ thu Zalo...",

    "restoring": "Đang khôi phục phiên Zalo...",

    "qr_pending": "Đang chờ quét mã QR",

    "qr_wait": "Đang chờ quét mã QR",

    "qr_scanned": "Đã quét QR, đang chờ xác nhận",

    "authenticating": "Đang đăng nhập Zalo...",

    "connecting": "Đang kết nối bộ thu Zalo...",

    "listening": "Đang lưu tin nhắn mới",

    "online": "Đang lưu tin nhắn mới",

    "reconnecting": "Đang kết nối lại...",

    "needs_qr": "Cần đăng nhập lại bằng QR",

    "stopping": "Đang ngắt kết nối...",

    "stopped": "Đã ngắt kết nối",

    "fatal": "Sidecar gặp lỗi nghiêm trọng",

}



RECOVERABLE_QR_CODES = {

    "session_invalid",

    "invalid_session",

    "qr_declined",

    "qr_cancelled",

    "qr_unavailable",

}



BACKFILL_MAX_MESSAGES = 500

BACKFILL_TIMEOUT_MS = 300_000

MAX_ZALO_STICKER_BYTES = 10 * 1024 * 1024

_PLAYGROUND_ATTACHMENT_LIMIT = 4

_PLAYGROUND_ATTACHMENT_TEXT_CHARS = 1200

_PLAYGROUND_IMAGE_SUFFIXES = frozenset({

    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".avif", ".heic", ".heif",

})

_PLAYGROUND_VISION_MIME_TYPES = {

    ".png": "image/png",

    ".jpg": "image/jpeg",

    ".jpeg": "image/jpeg",

    ".gif": "image/gif",

    ".webp": "image/webp",

}

_ASK_STOPWORDS = frozenset({

    "a", "ah", "ai", "anh", "ba", "ban", "bac", "chi", "cho", "co", "cua", "dc", "duoc",

    "em", "gi", "ham", "hay", "ho", "hj", "j", "khong", "la", "lam", "lm", "minh", "mk",

    "nao", "nay", "nhe", "nho", "o", "ong", "qua", "roi", "sao", "the", "toi", "va", "voi",

})



_GROUP_MEMBER_TIMEOUT_SECONDS = 25.0

_GROUP_MEMBER_AUTO_REFRESH_COOLDOWN_SECONDS = 300.0

_GROUP_PROFILE_BATCH_SIZE = 50





def _normalize_zalo_uid(raw_id: Any) -> str:

    """Chuẩn hóa userId Zalo, loại bỏ hậu tố phiên bản dạng '<uid>_<ver>' từ memVerList hoặc changed_profiles."""

    value = str(raw_id or "").strip()

    if not value or value == "0":

        return ""

    if "_" in value:

        head, tail = value.split("_", 1)

        if head.isdigit() and tail.isdigit():

            return "" if head == "0" else head

    return value





def _strip_group_thread_prefix(thread_id: str) -> str:

    """Loại bỏ tiền tố 'g_' hoặc 'group_' nếu có để đối chiếu khóa trong gridInfoMap."""

    cleaned = str(thread_id or "").strip()

    for prefix in ("group_", "g_"):

        if cleaned.startswith(prefix):

            return cleaned[len(prefix) :]

    return cleaned





def _merge_non_empty_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:

    """Gộp từ điển ưu tiên giá trị thực, không để trường rỗng ([], {}, '', None, 0) ghi đè dữ liệu thật."""

    merged: dict[str, Any] = dict(base)

    for key, value in override.items():

        if key not in merged:

            merged[key] = value

            continue

        existing = merged[key]

        if value in (None, "", [], {}, ()):

            continue

        if isinstance(existing, dict) and isinstance(value, dict):

            merged[key] = _merge_non_empty_dict(existing, value)

        else:

            merged[key] = value

    return merged





def _resolve_best_member_name(

    user_id: str,

    *candidates: Any,

    fallback_to_id: bool = True,

) -> str:

    """Chọn tên hiển thị hợp lệ đầu tiên, tránh dùng raw numeric user_id khi còn tên thật."""

    for raw in candidates:

        cleaned = " ".join(str(raw or "").split()).strip()

        if cleaned and cleaned != user_id:

            return cleaned

    return user_id if fallback_to_id else ""





def _extract_group_member_entries(

    raw_members: Any,

    profiles_map: Any = None,

    unchanged_ids: Any = None,

    *,

    creator_id: str = "",

    admin_ids: set[str] | None = None,

) -> list[dict[str, Any]]:

    """Hợp nhất danh sách thành viên từ nhiều định dạng zca-js (memVerList, memberIds, profiles, unchangeds_profile)."""

    normalized_profiles: dict[str, dict[str, Any]] = {}

    if isinstance(profiles_map, dict):

        for key, profile in profiles_map.items():

            if not isinstance(profile, dict):

                continue

            uid = _normalize_zalo_uid(

                profile.get("id")

                or profile.get("uid")

                or profile.get("userId")

                or profile.get("user_id")

                or profile.get("memberId")

                or key

            )

            if uid:

                normalized_profiles[uid] = profile

    elif isinstance(profiles_map, (list, tuple, set)):

        for profile in profiles_map:

            if not isinstance(profile, dict):

                continue

            uid = _normalize_zalo_uid(

                profile.get("id")

                or profile.get("uid")

                or profile.get("userId")

                or profile.get("user_id")

                or profile.get("memberId")

            )

            if uid:

                normalized_profiles[uid] = profile



    raw_items: list[Any] = []

    if isinstance(raw_members, dict):

        for key, value in raw_members.items():

            if isinstance(value, dict):

                raw_items.append({"id": key, **value})

            else:

                raw_items.append(key)

    elif isinstance(raw_members, (list, tuple, set)):

        raw_items.extend(raw_members)



    if isinstance(unchanged_ids, (list, tuple, set)):

        raw_items.extend(unchanged_ids)



    effective_admins = set(admin_ids or ())

    if creator_id:

        effective_admins.add(creator_id)



    by_id: dict[str, dict[str, Any]] = {}

    order: list[str] = []



    def upsert(uid: str, item: dict[str, Any]) -> None:

        if not uid or uid == "0":

            return

        prof = normalized_profiles.get(uid) or {}

        merged_src = {**prof, **item}

        existing = by_id.get(uid)

        is_creator = bool(

            merged_src.get("isCreator") or merged_src.get("is_creator") or (creator_id and uid == creator_id)

        )

        is_admin = bool(

            merged_src.get("isAdmin")

            or merged_src.get("is_admin")

            or is_creator

            or (uid in effective_admins)

        )

        if existing is None:

            order.append(uid)

            by_id[uid] = {

                "id": uid,

                "globalId": str(merged_src.get("globalId") or merged_src.get("global_id") or "").strip(),

                "displayName": str(

                    merged_src.get("displayName")

                    or merged_src.get("display_name")

                    or merged_src.get("dName")

                    or merged_src.get("name")

                    or merged_src.get("fullName")

                    or ""

                ).strip(),

                "zaloName": str(

                    merged_src.get("zaloName")

                    or merged_src.get("zalo_name")

                    or merged_src.get("userName")

                    or merged_src.get("username")

                    or ""

                ).strip(),

                "avatar": str(

                    merged_src.get("avatar")

                    or merged_src.get("avatar_url")

                    or merged_src.get("avatarUrl")

                    or merged_src.get("avt")

                    or merged_src.get("fullAvt")

                    or ""

                ).strip(),

                "alias": str(merged_src.get("alias") or "").strip(),

                "isAdmin": is_admin,

                "isCreator": is_creator,

                "accountStatus": merged_src.get("accountStatus", 0),

                "type": merged_src.get("type", 0),

                "lastUpdateTime": int(merged_src.get("lastUpdateTime") or 0),

            }

            return

        for field_name, candidate_keys in (

            ("globalId", ("globalId", "global_id")),

            ("displayName", ("displayName", "display_name", "dName", "name", "fullName")),

            ("zaloName", ("zaloName", "zalo_name", "userName", "username")),

            ("avatar", ("avatar", "avatar_url", "avatarUrl", "avt", "fullAvt")),

            ("alias", ("alias",)),

        ):

            val = ""

            for k in candidate_keys:

                raw_v = str(merged_src.get(k) or "").strip()

                if raw_v:

                    val = raw_v

                    break

            if val and (not existing.get(field_name) or existing.get(field_name) == uid):

                existing[field_name] = val

        if is_admin:

            existing["isAdmin"] = True

        if is_creator:

            existing["isCreator"] = True

            existing["isAdmin"] = True

        last_update = int(merged_src.get("lastUpdateTime") or 0)

        if last_update > int(existing.get("lastUpdateTime") or 0):

            existing["lastUpdateTime"] = last_update



    for entry in raw_items:

        if isinstance(entry, dict):

            uid = _normalize_zalo_uid(

                entry.get("id")

                or entry.get("uid")

                or entry.get("userId")

                or entry.get("user_id")

                or entry.get("memberId")

            )

            upsert(uid, entry)

        elif isinstance(entry, (str, int)):

            uid = _normalize_zalo_uid(entry)

            upsert(uid, {"id": uid})



    for uid, prof in normalized_profiles.items():

        if uid not in by_id:

            upsert(uid, prof)



    return [by_id[uid] for uid in order]





def _unpack_group_members_payload(

    thread_id: str,

    payload: object,

    rest: tuple[Any, ...] = (),

) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], bool, str]:

    """Chuẩn hóa mọi cấu trúc phản hồi từ zca-js: GroupInfoResponse (gridInfoMap/memVerList) và GetGroupMembersInfoResponse."""

    raw_sources: list[Any] = []

    profiles_map: dict[str, Any] = {}

    unchanged_ids: list[Any] = []

    raw_pending: list[Any] = []

    extra: dict[str, Any] = {}

    pending_available = False

    payload_error = ""



    if isinstance(payload, str):

        stripped = payload.strip()

        if stripped.startswith(("{", "[")):

            try:

                payload = json.loads(stripped)

            except Exception:

                pass



    if isinstance(payload, dict):

        merged_payload: dict[str, Any] = dict(payload)

        for _depth in range(3):

            for wrapper_key in ("data", "result", "groupInfo", "group"):

                nested = merged_payload.get(wrapper_key)

                if isinstance(nested, dict):

                    merged_payload = _merge_non_empty_dict(nested, merged_payload)



        grid_map = merged_payload.get("gridInfoMap") or merged_payload.get("grid_info_map")

        if isinstance(grid_map, dict):

            stripped_tid = _strip_group_thread_prefix(thread_id)

            normalized_tid = _normalize_zalo_uid(stripped_tid)

            grid_entry = (

                grid_map.get(thread_id)

                or grid_map.get(stripped_tid)

                or grid_map.get(normalized_tid)

            )

            if not isinstance(grid_entry, dict) and normalized_tid:

                for key, val in grid_map.items():

                    if (

                        isinstance(val, dict)

                        and _normalize_zalo_uid(_strip_group_thread_prefix(str(key))) == normalized_tid

                    ):

                        grid_entry = val

                        break

            if not isinstance(grid_entry, dict) and len(grid_map) == 1:

                only_val = next(iter(grid_map.values()))

                if isinstance(only_val, dict):

                    grid_entry = only_val

            if isinstance(grid_entry, dict):

                merged_payload = _merge_non_empty_dict(grid_entry, merged_payload)



        payload_error = str(merged_payload.get("error") or merged_payload.get("message") or "").strip()



        for list_key in (

            "members",

            "currentMems",

            "current_mems",

            "memberIds",

            "member_ids",

            "memVerList",

            "mem_ver_list",

            "mems",

            "memberList",

            "member_list",

            "participants",

            "users",

            "subMems",

            "sub_mems",

            "updateMems",

            "update_mems",

        ):

            val = merged_payload.get(list_key)

            if val:

                raw_sources.append(val)



        # Hỗ trợ cả GetGroupMembersInfoResponse.profiles và GetUserInfoResponse.changed_profiles

        for prof_key in ("profiles", "changed_profiles", "changedProfiles", "memberProfiles", "userInfos"):

            prof_val = merged_payload.get(prof_key)

            if isinstance(prof_val, dict):

                profiles_map.update(prof_val)

            elif isinstance(prof_val, (list, tuple, set)):

                raw_sources.append(prof_val)



        for unch_key in ("unchangeds_profile", "unchanged_profiles", "unchangedsProfile"):

            unch_val = merged_payload.get(unch_key)

            if isinstance(unch_val, (list, tuple, set)):

                unchanged_ids.extend(unch_val)



        pending_src = merged_payload.get("pending") or merged_payload.get("pendingMembers")

        if isinstance(pending_src, (list, tuple, set)):

            raw_pending.extend(pending_src)

        elif isinstance(pending_src, dict):

            raw_pending.append(pending_src)



        # GroupInfo.pendingApprove: { time: number, uids: string[] | null }

        pending_approve = merged_payload.get("pendingApprove") or merged_payload.get("pending_approve")

        if isinstance(pending_approve, dict):

            pending_available = True

            pending_uids = pending_approve.get("uids") or pending_approve.get("members")

            if isinstance(pending_uids, (list, tuple, set)):

                raw_pending.extend(pending_uids)



        if isinstance(merged_payload.get("extra"), dict):

            extra = dict(merged_payload["extra"])

        for key in (

            "purpose",

            "desc",

            "description",

            "creatorId",

            "creator_id",

            "adminIds",

            "admin_ids",

            "roles",

            "memberCount",

            "totalMember",

            "total_member",

            "lockViewMember",

            "lock_view_member",

            "setting",

        ):

            if key in merged_payload and (key not in extra or extra.get(key) in (None, "", [], {})):

                extra[key] = merged_payload[key]



        pending_available = pending_available or bool(

            merged_payload.get("pendingAvailable")

            or ("pending" in merged_payload)

            or ("pendingMembers" in merged_payload)

        )

    elif isinstance(payload, (list, tuple)):

        raw_sources.append(list(payload))

        if len(rest) >= 1 and isinstance(rest[0], (list, tuple)):

            raw_pending.extend(rest[0])

            pending_available = True

        if len(rest) >= 2 and isinstance(rest[1], dict):

            extra = dict(rest[1])



    # Bổ sung creatorId và adminIds vào danh sách thành viên để không bao giờ bỏ sót quản trị viên

    creator_uid = _normalize_zalo_uid(extra.get("creatorId") or extra.get("creator_id"))

    admin_uid_set: set[str] = set()

    raw_admins = extra.get("adminIds") or extra.get("admin_ids")

    if isinstance(raw_admins, (list, tuple, set)):

        for admin_raw in raw_admins:

            admin_uid = _normalize_zalo_uid(admin_raw)

            if admin_uid:

                admin_uid_set.add(admin_uid)

    leader_ids: list[str] = []

    if creator_uid:

        leader_ids.append(creator_uid)

        admin_uid_set.add(creator_uid)

    leader_ids.extend(sorted(admin_uid_set))

    if leader_ids:

        raw_sources.append(leader_ids)



    combined_raw_members: list[Any] = []

    for source in raw_sources:

        if isinstance(source, dict):

            for key, value in source.items():

                if isinstance(value, dict):

                    combined_raw_members.append({"id": key, **value})

                else:

                    combined_raw_members.append(key)

        elif isinstance(source, (list, tuple, set)):

            combined_raw_members.extend(source)



    normalized_members = _extract_group_member_entries(

        combined_raw_members,

        profiles_map,

        unchanged_ids,

        creator_id=creator_uid,

        admin_ids=admin_uid_set,

    )

    normalized_pending = _extract_group_member_entries(raw_pending)

    return normalized_members, normalized_pending, extra, pending_available, payload_error





class _MediaExportTask(QRunnable):

    def __init__(self, paths: AppPaths, media: dict[str, Any], destination: Path, finished):

        super().__init__()

        self._paths = paths

        self._media = media

        self._destination = destination

        self._finished = finished



    def run(self) -> None:

        media_id = str(self._media.get("id") or self._media.get("media_id") or "")

        try:

            export_media_blob(self._paths, self._media, self._destination)

        except MediaExportError as error:

            self._finished(media_id, error.code, "")

        except Exception:

            LOG.exception("Không thể xuất tệp media")

            self._finished(media_id, "copy_failed", "")

        else:

            self._finished(media_id, "", str(self._destination))





class _ConversationExportTask(QRunnable):

    def __init__(

        self,

        storage: Storage,

        account_id: str,

        thread_id: str,

        destination: Path,

        export_format: str,

        finished,

    ):

        super().__init__()

        self._storage = storage

        self._account_id = account_id

        self._thread_id = thread_id

        self._destination = destination

        self._export_format = export_format

        self._finished = finished



    def run(self) -> None:

        try:

            export_conversation(

                self._storage,

                self._account_id,

                self._thread_id,

                self._destination,

                self._export_format,

            )

        except ConversationExportError as error:

            self._finished(self._thread_id, error.code, "")

        except Exception:

            LOG.exception("Không thể xuất hội thoại")

            self._finished(self._thread_id, "export_failed", "")

        else:

            self._finished(self._thread_id, "", str(self._destination))





def _staging_directory(paths: AppPaths, request_id: str) -> Path:

    """Return the staging folder for one outbound request.



    AI requests use ids such as ``ai:<uuid>``; a colon is not a valid character in a

    Windows path segment, so the folder name is sanitized instead of reusing the id.

    """

    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", str(request_id or "")).strip("-.") or "request"

    return (paths.media_dir / "outbound" / safe).resolve()





class _OutboundStageTask(QRunnable):

    def __init__(self, paths: AppPaths, request_id: str, attachments: list[dict[str, Any]], finished):

        super().__init__()

        self._paths = paths

        self._request_id = request_id

        self._attachments = attachments

        self._finished = finished



    def run(self) -> None:

        request_id = self._request_id

        staging_root = _staging_directory(self._paths, request_id)

        try:

            staging_root.relative_to((self._paths.media_dir / "outbound").resolve())

        except ValueError:

            self._finished(request_id, None, "invalid_path")

            return

        try:

            staging_root.mkdir(parents=True, exist_ok=True)

            restrict_path_permissions(staging_root)

            staged: list[dict[str, Any]] = []

            for index, item in enumerate(self._attachments):

                source = Path(str(item.get("path") or "")).expanduser().resolve()

                if not source.is_file():

                    raise ValueError("missing")

                size = source.stat().st_size

                if size <= 0 or size != int(item.get("declaredSize") or 0):

                    raise ValueError("size_mismatch")

                original_name = sanitize_filename(item.get("originalName") or source.name, fallback=f"file-{index}")

                destination = staging_root / f"{index:02d}-{original_name}"

                temporary = staging_root / f".{destination.name}.part"

                expected_hash = str(item.get("sha256") or "").strip().lower()

                digest = hashlib.sha256()

                try:

                    with source.open("rb") as input_file, temporary.open("wb") as output_file:

                        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):

                            output_file.write(chunk)

                            digest.update(chunk)

                        output_file.flush()

                        os.fsync(output_file.fileno())

                    actual_hash = digest.hexdigest()

                    if expected_hash and actual_hash != expected_hash:

                        raise ValueError("checksum_mismatch")

                    os.replace(temporary, destination)

                finally:

                    temporary.unlink(missing_ok=True)

                staged.append(

                    {

                        "path": str(destination),

                        "kind": str(item.get("kind") or "file"),

                        "originalName": str(item.get("originalName") or source.name),

                        "declaredMime": str(item.get("declaredMime") or "application/octet-stream"),

                        "declaredSize": size,

                        "sha256": digest.hexdigest(),

                    }

                )

            self._finished(request_id, staged, "")

        except ValueError as error:

            self._finished(request_id, None, str(error) or "copy_failed")

        except OSError:

            self._finished(request_id, None, "copy_failed")





class _CustomStickerStageTask(QRunnable):

    """Render one library sticker into the staging folder for a custom-sticker send."""



    def __init__(

        self,

        paths: AppPaths,

        request_id: str,

        sticker_service: StickerService,

        item: dict[str, Any],

        finished,

    ):

        super().__init__()

        self._paths = paths

        self._request_id = request_id

        self._sticker_service = sticker_service

        self._item = item

        self._finished = finished



    def run(self) -> None:

        try:

            staging = _staging_directory(self._paths, self._request_id)

            staging.mkdir(parents=True, exist_ok=True)

            restrict_path_permissions(staging)

            parts = self._sticker_service.export_custom_sticker_files(self._item, staging)

        except Exception as error:

            self._finished(self._request_id, None, str(error) or "custom_sticker_failed")

            return

        self._finished(self._request_id, parts, "")





class _AiCallableTask(QRunnable):

    def __init__(self, fn):

        super().__init__()

        self._fn = fn



    def run(self) -> None:

        self._fn()





def _download_zalo_sticker_image(url: str) -> bytes:

    """Download one Zalo sticker image, reusing the media host allowlist."""

    parsed = validate_media_url(url)

    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(20.0), trust_env=False) as client:

        response = client.get(str(parsed))

    if response.status_code != 200:

        raise ValueError("sticker_download_failed")

    data = response.content

    if not data:

        raise ValueError("sticker_download_failed")

    if len(data) > MAX_ZALO_STICKER_BYTES:

        raise ValueError("sticker_too_large")

    return data





class _ZaloStickerDownloadTask(QRunnable):

    def __init__(self, url: str, payload: dict[str, Any], finished):

        super().__init__()

        self._url = url

        self._payload = payload

        self._finished = finished



    def run(self) -> None:

        try:

            data = _download_zalo_sticker_image(self._url)

        except Exception as error:

            code = str(getattr(error, "code", "") or error or "sticker_download_failed")

            self._finished(None, self._payload, code)

            return

        self._finished(data, self._payload, "")





class Controller(QObject):

    mediaUpdated = Signal(str, str)

    avatarUpdated = Signal(str)

    archiveCommitted = Signal()

    backfillArchiveCommitted = Signal(object)

    _archiveMediaCommitted = Signal()

    archiveError = Signal(str)

    messageRefreshRequested = Signal(str)

    verificationDone = Signal(int, object)

    diskUsageComputed = Signal(int)

    mediaExportFinished = Signal(str, str, str)

    conversationExportFinished = Signal(str, str, str)

    outboundStaged = Signal(str, object, str)

    customStickerStaged = Signal(str, object, str)

    zaloStickerDownloaded = Signal(object, object, str)

    aiTriggerRequested = Signal(object)

    aiReplyReady = Signal(str, str, object, object)

    aiReplyFailed = Signal(str, str)

    aiStreamStarted = Signal(str, dict)

    aiStreamDelta = Signal(str, str)

    aiStreamFlushRequested = Signal(str)

    aiStreamFinished = Signal(str, bool, str)

    aiToolStatus = Signal(str, dict)

    aiJobsDispatchRequested = Signal()

    aiPingFinished = Signal(bool, bool, str)

    aiModelsScanned = Signal(bool, object, bool)

    aiSimulationFinished = Signal(bool, str)

    aiAlertCreated = Signal(object)

    aiSearchFinished = Signal(object, object, str)

    aiMemoryChanged = Signal()

    roomSessionFlushed = Signal(str, object)



    def __init__(self, paths: AppPaths):

        super().__init__()

        self.paths = paths

        self.paths.ensure()

        for directory in (

            paths.root,

            paths.archive_dir,

            paths.sessions_dir,

            paths.media_dir,

            paths.blobs_dir,

            paths.stickers_blobs_dir,

            paths.stickers_tmp_dir,

            paths.media_tmp_dir,

            paths.spool_dir,

            paths.logs_dir,

        ):

            restrict_path_permissions(directory)

        self.secrets = SecretsStore(paths)

        self.data_key = self.secrets.key("archive-data")

        self.storage = Storage(paths.database, self.data_key, paths=paths)

        self.session_store = SessionStore(paths, self.secrets)

        self.config = self._load_config()

        accounts = self.storage.list_accounts()

        known_ids = {str(row["account_id"]) for row in accounts}

        configured_id = str(self.config.get("active_account_id") or "")

        if configured_id in known_ids:

            self.account_id = configured_id

        elif accounts:

            self.account_id = str(accounts[0]["account_id"])

        else:

            self.account_id = str(uuid.uuid4())

            self.storage.ensure_account(self.account_id)

        if configured_id != self.account_id:

            self.config["active_account_id"] = self.account_id

            self._save_config()

        self.media_settings = MediaSettings.from_dict(self.config)

        self.ai_settings = AiSettings.from_dict(self.config.get("ai"))

        self.ai_secrets = AiSecretsStore(self.paths, self.secrets)

        self.ai_engine = AiEngine()

        self.face_identity = FaceIdentityService(self.storage, self.paths)
        self.face_identity.set_threshold(self.ai_settings.face_similarity_threshold)
        self.face_identity.set_auto_label(self.ai_settings.face_auto_label)
        if self.ai_settings.face_enabled:
            self.face_identity.set_enabled(True)

        theme = str(self.config.get("theme") or "light")

        self._capture_state = {"state": "stopped", "message": "Chưa kết nối"}

        self.tunnel: CloudflareTunnel | None = None

        self.remote = RemoteAccessService(

            self.paths,

            self.secrets,

            self.storage,

            self.account_id,

            lambda: self.media_settings,

            lambda: self._capture_state,

            lambda: self.tunnel.url if self.tunnel else "",

            self,

        )

        self.sticker_service = StickerService(paths, self.storage, lambda: self.account_id)

        self.sticker_service.prune_orphans()

        self.chat_view = ChatView(paths, self.storage, self.account_id, sticker_service=self.sticker_service)

        self.window = MainWindow(paths, self.chat_view, theme=theme)

        self.supervisor: SidecarSupervisor | None = None

        self._disk_usage_running = False

        self._last_disk_scan_at = 0.0

        self._last_disk_usage_total = 0

        self._closed = False

        self._export_pool = QThreadPool(self)

        self._export_pool.setMaxThreadCount(2)

        self._exporting_media: set[str] = set()

        self._exporting_conversations: set[str] = set()

        self.mediaExportFinished.connect(self._on_media_export_finished)

        self.conversationExportFinished.connect(self._on_conversation_export_finished)

        self._outbound_pool = QThreadPool(self)

        self._outbound_pool.setMaxThreadCount(2)

        self._pending_outbound: dict[str, dict[str, Any]] = {}

        self.outboundStaged.connect(self._on_outbound_staged)

        self.customStickerStaged.connect(self._on_custom_sticker_staged)

        self.zaloStickerDownloaded.connect(self._on_zalo_sticker_downloaded)

        self._backfill_lock = threading.RLock()

        self._backfill_job: dict[str, Any] | None = None

        self._board_requests: dict[str, str] = {}

        self._board_pending_thread: str | None = None

        self._member_requests: dict[str, str] = {}

        self._member_request_started_at: dict[str, float] = {}

        self._member_last_fetched_at: dict[str, float] = {}

        self._member_fallback_attempted: set[str] = set()

        self._member_profile_requests: dict[str, tuple[str, list[str], str]] = {}

        self._member_profile_attempted: dict[str, set[str]] = {}

        self._member_pending_thread: str | None = None

        self._member_refresh_timer = QTimer(self)

        self._member_refresh_timer.setSingleShot(True)

        self._member_refresh_timer.setInterval(300)

        self._member_refresh_timer.timeout.connect(self._flush_member_refresh)

        self._board_refresh_timer = QTimer(self)

        self._board_refresh_timer.setSingleShot(True)

        self._board_refresh_timer.setInterval(300)

        self._board_refresh_timer.timeout.connect(self._flush_board_refresh)

        self._conversation_state_request: str | None = None

        self._sticker_catalog_request: str | None = None

        self._sticker_discovery_request: str | None = None

        self._sticker_discovery_keyword = ""

        self._sticker_discovery_snapshot: dict[str, Any] = {}

        self._zalo_import_picker: StickerPicker | None = None

        self._zalo_import_catalog_request: str | None = None

        self._zalo_import_discovery_request: str | None = None

        self._conversation_state_timer = QTimer(self)

        self._conversation_state_timer.setInterval(60_000)

        self._conversation_state_timer.timeout.connect(self.request_conversation_state)

        self._typing_last_sent: dict[str, float] = {}
        self._seen_last_sent: dict[str, float] = {}

        self.backfillArchiveCommitted.connect(self._on_backfill_archive_committed)



        self._ai_pool = QThreadPool(self)

        self._ai_pool.setMaxThreadCount(4)

        self._ai_background_pool = QThreadPool(self)

        self._ai_background_pool.setMaxThreadCount(1)

        self._media_understanding_pool = QThreadPool(self)

        self._media_understanding_pool.setMaxThreadCount(1)

        self._ai_jobs_in_flight: set[str] = set()

        self._ai_job_timer = QTimer(self)

        self._ai_job_timer.setInterval(5000)

        self._ai_job_timer.timeout.connect(self._dispatch_pending_ai_jobs)

        self._ai_max_age_ms = 300_000

        self._ai_answered_msg_ids: set[str] = set()

        self._ai_cooldowns: dict[tuple[str, str], float] = {}

        self._ai_alert_last_notification: dict[str, int] = {}

        self._pending_ai_outbound: set[str] = set()

        self._ai_outbound_threads: dict[str, str] = {}

        self._ai_active_counts: dict[str, int] = {}

        self._ai_stream_cancelled: set[str] = set()

        self._ai_stream_pending: dict[str, list[str]] = {}

        self._ai_stream_last_emit: dict[str, float] = {}

        self._ai_stream_lock = threading.Lock()

        self._ai_stream_threads: set[str] = set()

        self._ai_queued_triggers: dict[str, dict[str, Any]] = {}

        self._ai_turn_stickers: dict[str, list[dict[str, Any]]] = {}

        self._ai_turn_sticker_history: dict[str, list[str]] = {}

        self._ai_turn_weakness_photos: dict[str, list[dict[str, Any]]] = {}

        self._ai_turn_companion_meta: dict[str, dict[str, Any]] = {}

        self._humanizer_timers: list[QTimer] = []

        self._room_sessions = RoomSessionManager(

            on_flush=lambda tid, batch: self.roomSessionFlushed.emit(tid, batch) if not self._closed else None,

            base_debounce_ms=self.ai_settings.companion_debounce_ms,

        )

        self._shadow_profiler = ShadowProfilerTracker(

            on_trigger=lambda tid, batch: self._enqueue_shadow_profiler_job(tid, batch) if not self._closed else None,

        )

        self._ai_page_reload_timer = QTimer(self)

        self._ai_page_reload_timer.setSingleShot(True)

        self._ai_page_reload_timer.setInterval(250)

        self._ai_page_reload_timer.timeout.connect(self._flush_ai_memory_views)

        self._ai_page_reload_pending = False

        self._ai_page_reload_scope = ""

        self.aiTriggerRequested.connect(self._on_ai_trigger_requested)

        self.roomSessionFlushed.connect(self._on_room_session_flushed)

        self.aiReplyReady.connect(self._on_ai_reply_ready)

        self.aiReplyFailed.connect(self._on_ai_reply_failed)

        self.aiStreamFinished.connect(self._on_ai_stream_finished)

        self.aiPingFinished.connect(self._on_ai_ping_finished)

        self.aiModelsScanned.connect(self._on_ai_models_scanned)

        self.aiSimulationFinished.connect(self._on_ai_simulation_finished)

        self.messageRefreshRequested.connect(self.chat_view.refresh_message)

        self.aiJobsDispatchRequested.connect(self._dispatch_pending_ai_jobs)

        self.aiStreamFlushRequested.connect(self._flush_ai_stream_delta)

        self.window.stack.currentChanged.connect(self._on_main_page_changed)



        self._refresh_timer = QTimer(self)

        self._refresh_timer.setSingleShot(True)

        self._refresh_timer.setInterval(200)

        self._refresh_timer.timeout.connect(self._refresh_views)



        self._counts_timer = QTimer(self)

        self._counts_timer.setSingleShot(True)

        self._counts_timer.setInterval(300)

        self._counts_timer.timeout.connect(self._refresh_media_counts)



        self.media_service = MediaService(

            paths,

            self.storage,

            self.media_settings,

            self.mediaUpdated.emit,

            self.avatarUpdated.emit,

        )

        self.archive_service = ArchiveService(

            self.storage,

            self.media_service.enqueue,

            self._on_archive_committed,

            self.supervisor_ack,

            self.archiveError.emit,

            self.media_service.enqueue_avatars,

        )

        self.media_service.start()

        self.archive_service.start()

        self._connect_ui()

        self._dispatch_pending_ai_jobs()

        QTimer.singleShot(1000, self._queue_initial_media_understanding)

        self._ai_job_timer.start()

        try:

            self.remote.start()

        except Exception as error:

            LOG.error("Không mở được cổng remote: %s", type(error).__name__)

            self.window.remote_page.set_status("error", self.remote.unavailable_message or "Không thể mở kết nối điện thoại trên máy này.")



    def _load_config(self) -> dict[str, Any]:

        if not self.paths.config_file.exists():

            return {}

        try:

            value = json.loads(self.paths.config_file.read_text(encoding="utf-8"))

            return value if isinstance(value, dict) else {}

        except Exception:

            LOG.warning("Không đọc được settings.json; dùng cấu hình mặc định.")

            return {}



    def _save_config(self) -> None:

        atomic_write(self.paths.config_file, json.dumps(self.config, ensure_ascii=False, indent=2).encode())



    def _connect_ui(self) -> None:

        connection = self.window.connection_page

        connection.connectRequested.connect(self.connect_zalo)

        connection.disconnectRequested.connect(self.disconnect_zalo)

        connection.logoutRequested.connect(self.logout)

        connection.retryQrRequested.connect(self.retry_qr)

        connection.cancelQrRequested.connect(self.cancel_qr)

        connection.accountSwitchRequested.connect(lambda account_id: self.switch_account(account_id))

        connection.addAccountRequested.connect(self.add_account)



        self._wire_chat_view()

        self.window.windowActivated.connect(self._on_window_activated)



        ai_page = self.window.ai_page

        self._reload_ai_page()

        ai_page.settingsSaved.connect(self.apply_ai_settings)
        ai_page.promptLibrarySaved.connect(self.apply_ai_settings)

        ai_page.testConnectionRequested.connect(self.test_ai_connection)

        ai_page.scanModelsRequested.connect(self.scan_ai_models)

        ai_page.simulateRequested.connect(self.simulate_ai)

        ai_page.scopeChanged.connect(self._on_ai_scope_changed)

        ai_page.scopeResetRequested.connect(self._on_reset_ai_scope)

        ai_page.memoryAddRequested.connect(self._on_add_ai_memory)

        ai_page.memoryEditRequested.connect(self._on_edit_ai_memory)

        ai_page.memoryDeleteRequested.connect(lambda item: self.delete_ai_memory(str(item.get("memory_id") or item.get("id") or "")))

        ai_page.memoryPinRequested.connect(

            lambda item, pinned: self.update_ai_memory(

                str(item.get("memory_id") or item.get("id") or ""),

                {"is_pinned": pinned},

            )

        )

        ai_page.memorySourceRequested.connect(self._on_view_memory_source)

        ai_page.memoryForgetRequested.connect(self._on_forget_memory_scope)

        ai_page.memberProfileSaveRequested.connect(self._on_save_member_profile)

        ai_page.memberProfileForgetRequested.connect(self._on_forget_member_profile)

        ai_page.memberTraitApproveRequested.connect(self._on_approve_member_trait)

        ai_page.memberTraitDeleteRequested.connect(self._on_delete_member_trait)

        ai_page.memberSourceRequested.connect(self.open_ai_source)

        ai_page.weaknessPhotoDeleteRequested.connect(self._on_delete_weakness_photo)

        ai_page.contextPreviewRequested.connect(

            lambda: self.window.ai_page.show_context_summary(

                self.preview_ai_context_compression(ai_page.current_scope())

            )

        )

        ai_page.contextSettingsChanged.connect(

            lambda threshold, recent: self._on_feature_settings_changed({

                "context_compression_threshold": threshold,

                "context_recent_messages": recent,

            })

        )

        ai_page.googleConfigureRequested.connect(

            lambda api_key, cx, enabled: self.configure_google_search({

                "apiKey": api_key,

                "cx": cx,

                "enabled": enabled,

            })

        )

        ai_page.alertOpenSourceRequested.connect(self.open_ai_source)

        ai_page.alertDismissRequested.connect(

            lambda item: self.dismiss_ai_alert(str(item.get("alert_id") or item.get("id") or ""))

        )

        ai_page.alertRetryRequested.connect(

            lambda item: self.retry_ai_alert(str(item.get("alert_id") or item.get("id") or ""))

        )

        ai_page.alertMarkAllReadRequested.connect(self._on_mark_all_ai_alerts_read)

        ai_page.archiveSearchRequested.connect(

            lambda query: self.search_archive(

                query,

                ai_page.current_scope(),

                ask_ai=True,

            )

        )

        ai_page.archiveQuickSearchRequested.connect(

            lambda query: self.search_archive(

                query,

                ai_page.current_scope(),

                ask_ai=False,

            )

        )

        ai_page.archiveSourceRequested.connect(self.open_ai_source)

        ai_page.archiveRebuildIndexRequested.connect(self.rebuild_archive_index)

        ai_page.archiveClearOcrRequested.connect(self.clear_ocr_data)

        ai_page.stickerAddRequested.connect(self._on_add_ai_sticker_file)

        ai_page.stickerCreateRequested.connect(lambda: self._on_open_sticker_editor(None))

        ai_page.stickerEditRequested.connect(self._on_open_sticker_editor)

        ai_page.stickerZaloImportRequested.connect(self._on_open_zalo_sticker_import)

        ai_page.stickerDeleteRequested.connect(self._on_delete_ai_sticker)

        ai_page.stickerChanged.connect(self._on_ai_sticker_changed)

        ai_page.featureSettingsChanged.connect(self._on_feature_settings_changed)
        ai_page.faceEnabledChanged.connect(lambda value: self._face_action(self.set_face_enabled, value))
        ai_page.faceThresholdChanged.connect(lambda value: self._face_action(self.set_face_threshold, value))
        ai_page.faceAutoLabelChanged.connect(lambda value: self._face_action(self.set_face_auto_label, value))
        ai_page.faceRefreshRequested.connect(self._refresh_face_views)
        ai_page.faceClusterRequested.connect(lambda cluster_id: ai_page.face_page.set_cluster_detail(self.get_face_cluster(cluster_id)))
        ai_page.faceLabelRequested.connect(lambda cluster_id, uid, name: self._face_action(self.label_face_cluster, cluster_id, uid, name))
        ai_page.faceSuggestionRequested.connect(lambda suggestion_id, accept: self._face_action(self.resolve_face_suggestion, suggestion_id, accept))
        ai_page.faceDeleteRequested.connect(lambda cluster_id: self._face_action(self.delete_face_cluster, cluster_id))
        ai_page.faceCropRequested.connect(lambda observation_id: ai_page.face_page.set_crop_preview(self.face_crop_path(observation_id)))

        self.aiAlertCreated.connect(self._on_ai_alert_created)

        self.aiSearchFinished.connect(self._on_ai_search_finished)

        self.aiMemoryChanged.connect(self._on_ai_memory_changed)



        settings = self.window.settings_page

        settings.load_settings(self.media_settings)

        settings.settingsChanged.connect(self.apply_settings)

        settings.retryRequested.connect(self.retry_media)

        settings.verifyRequested.connect(self.verify_archive)

        settings.openDataDirRequested.connect(self.open_data_dir)



        remote_page = self.window.remote_page

        remote_page.enableRequested.connect(self.enable_remote)

        remote_page.disableRequested.connect(self.disable_remote)

        remote_page.refreshPairingRequested.connect(self.refresh_remote_pairing)

        remote_page.revokeAllRequested.connect(self.revoke_all_remote)

        remote_page.copyLinkRequested.connect(self.copy_remote_link)

        remote_page.revokeDeviceRequested.connect(self.revoke_remote_device)

        self.remote.devicesChanged.connect(remote_page.set_devices)

        self.remote.readStateChanged.connect(self._on_read_state_changed)

        self.remote.mediaDownloadRequested.connect(self._on_remote_media_download)

        self.remote.commandRequested.connect(self._on_remote_command)

        self.remote.settingsRequested.connect(self._on_remote_settings)

        self.remote.serverError.connect(lambda message: self.window.show_toast(message, "error"))

        remote_page.set_devices(self.remote.devices())



        self.window.themeChanged.connect(self._on_theme_changed)

        self.mediaUpdated.connect(self._on_media_updated)

        self.avatarUpdated.connect(self._on_avatar_updated)

        self.archiveCommitted.connect(self._schedule_refresh)

        self._archiveMediaCommitted.connect(self._schedule_media_counts)

        self.archiveError.connect(self._on_archive_error)

        self.verificationDone.connect(self._on_verification_done)

        self.diskUsageComputed.connect(self.window.settings_page.set_disk_usage)



        self._refresh_views()

        self._refresh_account_ui()

        self._refresh_media_counts(initial=True)
        self._refresh_face_views()



    def _on_archive_committed(self, result: dict[str, Any]) -> None:

        if result.get("mediaIds"):

            self._archiveMediaCommitted.emit()

        if result.get("eventType") == "message" and result.get("inserted") and result.get("messageId"):

            self._index_committed_message(str(result["messageId"]))

        if result.get("origin") == "backfill":

            # ArchiveService runs on a worker thread. Queue the correlated result

            # back to the GUI thread and defer all view work until the job drains.

            self.backfillArchiveCommitted.emit(dict(result))

            return

        if result.get("eventType") == "undo" and result.get("messageId"):

            message_id = str(result["messageId"])

            self._index_committed_message(message_id, include_media=False)

            self.messageRefreshRequested.emit(message_id)

        if (

            not self._closed

            and result.get("eventType") == "message"

            and result.get("inserted")

            and not result.get("isSelf")

            and result.get("origin") == "live"

            and result.get("threadId")

        ):

            if result.get("text"):

                self._learn_message_memory(

                    str(result["messageId"]),

                    str(result["threadId"]),

                    str(result.get("senderId") or ""),

                )

            self._auto_collect_weakness_from_committed(dict(result))

            self._evaluate_important_alert(dict(result))

            live_tid = str(result.get("threadId") or "")

            live_settings = self._effective_ai_settings(live_tid)

            if (

                result.get("text")

                and not (result.get("isSelf") or result.get("is_self"))

                and live_settings.memory_enabled

                and live_settings.companion_shadow_profiler_enabled

            ):

                self._track_shadow_profiler_message(dict(result), live_settings)

            self._maybe_refresh_unknown_group_sender(live_tid, str(result.get("senderId") or ""))

            if result.get("text") or result.get("mediaIds"):

                self._enqueue_or_trigger_live_ai(dict(result), live_settings)

        self.archiveCommitted.emit()





    def _track_shadow_profiler_message(self, committed: dict[str, Any], settings: AiSettings) -> None:

        """Chỉ đưa tin nhóm sạch (không phải lệnh AI, không nhạy cảm) vào buffer Observer."""

        if self._closed:

            return

        thread_id = str(committed.get("threadId") or "").strip()

        if not thread_id:

            return

        if str(committed.get("threadKind") or "").strip().casefold() != "group":

            return

        if not committed.get("inserted") or committed.get("isSelf"):

            return

        if str(committed.get("origin") or "live") != "live":

            return

        if self._is_ai_command_message(committed, settings):

            return

        if not should_track_shadow_message(committed):

            return

        text = shadow_profiler_clean_text(committed.get("text"))

        if not text:

            return

        try:

            event_at_ms = int(committed.get("serverTsMs") or committed.get("receivedAtMs") or 0)

        except (TypeError, ValueError):

            event_at_ms = 0

        message_id = str(committed.get("messageId") or "").strip()

        self._shadow_profiler.record_message(

            thread_id,

            {

                "sender_id": str(committed.get("senderId") or "").strip(),

                "sender_name": str(committed.get("senderName") or "").strip(),

                "text": text,

                "message_id": message_id,

                "message_ids": [message_id] if message_id else [],

                "message_count": 1,

                "event_at_ms": event_at_ms,

            },

        )

    def _index_committed_message(self, message_id: str, *, include_media: bool = True) -> None:

        try:

            message = self.storage.get_message(self.account_id, message_id)

            if not isinstance(message, dict):

                return

            settings = self._effective_ai_settings(str(message.get("thread_id") or ""))

            if not settings.archive_search_auto_index:

                return

            self.storage.upsert_search_document(

                self.account_id,

                {"source_type": "message", "source_id": message_id},

            )

            if not include_media:

                return

            for media in self.storage.list_media_for_message(self.account_id, message_id):

                name = str(media.get("original_name") or "")

                self.storage.upsert_search_document(

                    self.account_id,

                    {

                        "source_type": "media",

                        "source_id": str(media["media_id"]),

                        "title": name,

                        "text": name,

                    },

                )

        except Exception:

            LOG.exception("Không thể đưa tin %s vào index tìm kiếm", message_id)



    def _is_ai_command_message(self, message: dict[str, Any], settings: AiSettings) -> bool:

        text = str(message.get("text") or "")

        return bool(text and extract_ai_command(text, settings.commands, message.get("mentions"), allow_empty=True) is not None)



    @staticmethod

    def _fold_search_text(text: str) -> str:

        folded = unicodedata.normalize("NFKD", str(text or "").casefold())

        return "".join(char for char in folded if not unicodedata.combining(char))



    @staticmethod

    def _ask_search_terms(query: str) -> list[str]:

        folded = unicodedata.normalize("NFKD", str(query or "").casefold())

        folded = "".join(char for char in folded if not unicodedata.combining(char))

        terms: list[str] = []

        for token in re.findall(r"[^\W_]+", folded, flags=re.UNICODE):

            if len(token) < 2 or token in _ASK_STOPWORDS or token in terms:

                continue

            terms.append(token)

            if len(terms) == 6:

                break

        return terms



    def _ask_context_query(

        self,

        query: str,

        recent: list[dict[str, Any]],

        quote: dict[str, Any] | None = None,

    ) -> str:

        raw_query = str(query or "").strip()

        terms = self._ask_search_terms(raw_query)

        followup_markers = {

            "con", "nua", "them", "sao", "roi", "the", "ay", "do", "chung",

            "khac", "tiep", "tuc", "nay", "kia", "full",

        }

        needs_expansion = (

            not terms

            or bool(followup_markers & set(terms))

            or "..." in raw_query

            or "…" in raw_query

        )

        parts = [raw_query]

        if isinstance(quote, dict):

            q_text = str(quote.get("text") or quote.get("title") or "").strip()

            if q_text:

                parts.append(q_text)

        if needs_expansion:

            human_recent = [item for item in recent if not item.get("is_self")]

            source_items = human_recent[-4:] if human_recent else recent[-4:]

            for item in reversed(source_items):

                text = str(item.get("text") or "").strip()

                if text and text not in parts:

                    parts.append(text)

        return " ".join(part for part in parts if part)



    @staticmethod

    def _fold_name_tokens(text: str) -> list[str]:

        folded = Controller._fold_search_text(text)

        return [tok for tok in re.findall(r"[^\W_]+", folded, flags=re.UNICODE) if tok]



    def _collect_thread_members(

        self,

        thread_id: str,

        thread_kind: str,

        recent_messages: list[dict[str, Any]] | None = None,

    ) -> tuple[str, list[dict[str, str]]]:

        """Collect group purpose and known member roster for prompt context and lookup."""

        members_by_id: dict[str, dict[str, str]] = {}

        group_purpose = ""

        roles: dict[str, str] = {}

        if thread_kind == "group":

            extra = self.storage.get_group_member_extra(self.account_id, thread_id) or {}

            group_purpose = str(extra.get("purpose") or "").strip()

            if isinstance(extra.get("roles"), dict):

                roles = {_normalize_zalo_uid(k): str(v) for k, v in extra["roles"].items() if k and v}

            for row in self.storage.list_group_members(self.account_id, thread_id):

                uid = _normalize_zalo_uid(row.get("user_id"))

                if not uid:

                    continue

                raw_display = str(row.get("display_name") or "").strip()

                zalo_name = str(row.get("zalo_name") or "").strip()

                alias = str(row.get("alias") or "").strip()

                display = _resolve_best_member_name(uid, alias, raw_display, zalo_name)

                role = roles.get(uid) or ("Quản trị viên" if row.get("is_admin") else "")

                members_by_id[uid] = {

                    "user_id": uid,

                    "display_name": display,

                    "zalo_name": zalo_name,

                    "alias": alias,

                    "role": role,

                }

        source_messages = list(recent_messages or [])

        if thread_kind == "group" and not members_by_id and thread_id:

            source_messages.extend(self.storage.list_messages(self.account_id, thread_id, limit=150))

        for msg in source_messages:

            if msg.get("is_self"):

                continue

            uid = _normalize_zalo_uid(msg.get("sender_id"))

            if not uid:

                continue

            name = _resolve_best_member_name(

                uid,

                msg.get("resolved_sender_name"),

                msg.get("sender_name"),

                fallback_to_id=False,

            )

            existing = members_by_id.get(uid)

            if existing is None:

                members_by_id[uid] = {

                    "user_id": uid,

                    "display_name": name or uid,

                    "zalo_name": name,

                    "alias": "",

                    "role": roles.get(uid, ""),

                }

            elif name and existing.get("display_name") in ("", uid):

                existing["display_name"] = name

                if not existing.get("zalo_name"):

                    existing["zalo_name"] = name

        return group_purpose, list(members_by_id.values())



    def _thread_board_context(self, thread_id: str, thread_kind: str) -> list[str]:

        """Summarize pinned messages, notes, polls and reminders from the group board."""

        if thread_kind != "group" or not thread_id:

            return []

        kind_labels = {

            "pin": "Ghim",

            "note": "Ghi chú",

            "poll": "Bình chọn",

            "reminder": "Nhắc hẹn",

        }

        items = self.storage.list_board_items(self.account_id, thread_id) or []

        summaries: list[str] = []

        for item in items[:15]:

            if not isinstance(item, dict):

                continue

            kind = str(item.get("kind") or "board").strip().casefold()

            label = kind_labels.get(kind, kind)

            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}

            main_text = str(

                payload.get("title")

                or payload.get("question")

                or payload.get("content")

                or payload.get("text")

                or payload.get("message")

                or payload.get("desc")

                or ""

            ).strip()

            options = payload.get("options") if isinstance(payload.get("options"), list) else []

            opt_texts = [

                str(opt.get("content") or opt.get("text") or "").strip()

                for opt in options[:6]

                if isinstance(opt, dict) and str(opt.get("content") or opt.get("text") or "").strip()

            ]

            if opt_texts:

                main_text = f"{main_text} (Lựa chọn: {', '.join(opt_texts)})".strip()

            if main_text:

                summaries.append(f"[{label}] {' '.join(main_text.split())[:260]}")

        return summaries



    def _resolve_member_matches(

        self,

        query: str,

        participants: list[dict[str, str]] | None = None,

        *,

        thread_id: str = "",

        thread_kind: str = "group",

    ) -> list[dict[str, str]]:

        """Find members matching a full name, alias, partial token, or user_id."""

        roster = participants

        if roster is None:

            _purpose, roster = self._collect_thread_members(thread_id, thread_kind)

        if not roster and thread_id:

            for profile in self.storage.list_ai_member_profiles(self.account_id, limit=100):

                uid = _normalize_zalo_uid(profile.get("user_id"))

                if uid:

                    roster.append({

                        "user_id": uid,

                        "display_name": str(profile.get("display_name") or uid),

                        "zalo_name": "",

                        "alias": "",

                        "role": "",

                    })

        raw = str(query or "").strip().lstrip("@").strip()

        if not raw or not roster:

            return []

        normalized_raw_id = _normalize_zalo_uid(raw)

        folded_query = self._fold_search_text(raw)

        q_tokens = [tok for tok in self._fold_name_tokens(raw) if len(tok) >= 2]

        scored: list[tuple[int, dict[str, str]]] = []

        for member in roster:

            uid = _normalize_zalo_uid(member.get("user_id"))

            names = [

                str(member.get("display_name") or "").strip(),

                str(member.get("zalo_name") or "").strip(),

                str(member.get("alias") or "").strip(),

            ]

            if uid and (uid == raw or uid == normalized_raw_id):

                scored.append((100, member))

                continue

            best = 0

            for candidate_name in names:

                if not candidate_name:

                    continue

                folded_name = self._fold_search_text(candidate_name)

                if folded_name == folded_query:

                    best = max(best, 90)

                elif folded_query and (folded_query in folded_name or folded_name in folded_query):

                    best = max(best, 70)

                name_tokens = self._fold_name_tokens(candidate_name)

                if q_tokens and name_tokens:

                    overlap = sum(

                        1 for qt in q_tokens

                        if any(nt == qt or nt.startswith(qt) or qt.startswith(nt) for nt in name_tokens)

                    )

                    if overlap:

                        best = max(best, 30 + overlap * 15)

            if best > 0:

                scored.append((best, member))

        scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("display_name") or "")))

        return [pair[1] for pair in scored]



    @staticmethod

    def _is_weakness_roast_signal(text: str, caption: str = "") -> bool:

        folded_text = Controller._fold_search_text(text)

        folded_cap = Controller._fold_search_text(caption)

        text_cues = (

            "anh dim", "dim hang", "dim", "diem yeu", "xau ho", "boc phot",

            "chup len", "mat dan", "ngu gat", "tau hai", "kho do", "be boi",

            "xau qua", "ngao", "lay loi", "meme cua", "luu anh dim",

        )

        if any(re.search(rf"(?<!\w){re.escape(cue)}(?!\w)", folded_text) for cue in text_cues):

            return True

        if folded_cap and any(

            cue in folded_cap

            for cue in (

                "anh dim", "chup len", "ngu gat", "bieu cam hai", "mat hai huoc",

                "nhan mat", "ha mieng", "le luoi", "mat nham", "tro mat", "kho do",

            )

        ):

            return True

        return False



    def _infer_weakness_target(

        self,

        *,

        thread_id: str,

        thread_kind: str,

        text: str,

        mentions: Any = None,

        quote: dict[str, Any] | None = None,

        fallback_sender_id: str = "",

        fallback_sender_name: str = "",

    ) -> tuple[str, str]:

        _purpose, participants = self._collect_thread_members(thread_id, thread_kind)

        if isinstance(mentions, list):

            for mention in mentions:

                if isinstance(mention, dict):

                    uid = str(mention.get("uid") or mention.get("userId") or mention.get("id") or "").strip()

                    if uid and uid != fallback_sender_id:

                        matched = next((m for m in participants if m.get("user_id") == uid), None)

                        name = str(

                            (matched or {}).get("display_name")

                            or mention.get("name")

                            or mention.get("displayName")

                            or uid

                        )

                        return uid, name

        if text:

            matches = self._resolve_member_matches(text, participants, thread_id=thread_id, thread_kind=thread_kind)

            # Prefer a mentioned/named member distinct from the uploader when possible

            for candidate in matches:

                if candidate.get("user_id") and candidate.get("user_id") != fallback_sender_id:

                    return str(candidate["user_id"]), str(candidate.get("display_name") or candidate["user_id"])

            if matches:

                return str(matches[0]["user_id"]), str(matches[0].get("display_name") or matches[0]["user_id"])

        if isinstance(quote, dict):

            q_uid = str(quote.get("senderId") or quote.get("sender_id") or "").strip()

            q_name = str(quote.get("senderName") or quote.get("sender_name") or "").strip()

            if q_uid:

                return q_uid, q_name or q_uid

        if fallback_sender_id:

            matched = next((m for m in participants if m.get("user_id") == fallback_sender_id), None)

            return fallback_sender_id, str((matched or {}).get("display_name") or fallback_sender_name or fallback_sender_id)

        if thread_kind == "user" and thread_id:

            conv = self.storage.get_conversation(self.account_id, thread_id) or {}

            return thread_id, str(conv.get("name") or thread_id)

        return "", ""



    def _collect_weakness_photo_for_media(

        self,

        *,

        media_id: str,

        message: dict[str, Any],

        caption: str = "",

        force_text: str = "",

    ) -> dict[str, Any] | None:

        if not media_id or not message:

            return None

        thread_id = str(message.get("thread_id") or "")

        if not thread_id:

            return None

        conv = self.storage.get_conversation(self.account_id, thread_id) or {}

        thread_kind = "group" if conv.get("kind") == "group" else "user"

        text = force_text or str(message.get("text") or "")

        if not self._is_weakness_roast_signal(text, caption):

            return None

        quote = message.get("quote") if isinstance(message.get("quote"), dict) else None

        mentions = message.get("mentions")

        uploader_id = str(message.get("sender_id") or "")

        uploader_name = str(message.get("resolved_sender_name") or message.get("sender_name") or "")

        target_id, target_name = self._infer_weakness_target(

            thread_id=thread_id,

            thread_kind=thread_kind,

            text=text,

            mentions=mentions,

            quote=quote,

            fallback_sender_id=uploader_id,

            fallback_sender_name=uploader_name,

        )

        if not target_id:

            return None

        note = " ".join(str(force_text or text or caption or "Ảnh dìm trong hội thoại").split())[:300]

        if is_sensitive_text(note) or is_sensitive_text(caption):

            return None

        saved = self.storage.save_weakness_photo(

            self.account_id,

            {

                "thread_id": thread_id,

                "media_id": media_id,

                "target_user_id": target_id,

                "target_name": target_name or target_id,

                "uploader_user_id": uploader_id,

                "uploader_name": uploader_name,

                "source_message_id": str(message.get("message_id") or ""),

                "description": caption[:500] if caption else "",

                "weakness_note": note,

            },

        )

        if not self._closed:

            self.aiMemoryChanged.emit()

        return saved



    def _auto_collect_weakness_from_committed(self, committed: dict[str, Any]) -> None:

        thread_id = str(committed.get("threadId") or "")

        message_id = str(committed.get("messageId") or "")

        text = str(committed.get("text") or "")

        if not thread_id or not message_id:

            return

        media_ids = list(committed.get("mediaIds") or [])

        if media_ids and text and self._is_weakness_roast_signal(text):

            msg = self.storage.get_message(self.account_id, message_id) or {}

            for mid in media_ids:

                media = self.storage.get_media(str(mid)) or {}

                if str(media.get("kind") or "").casefold() == "image" or str(

                    media.get("detected_mime") or media.get("declared_mime") or ""

                ).casefold().startswith("image/"):

                    self._collect_weakness_photo_for_media(media_id=str(mid), message=msg)

            return

        if not text or not self._is_weakness_roast_signal(text):

            return

        # If text calls out an ảnh dìm on a quoted or immediately preceding image message

        msg = self.storage.get_message(self.account_id, message_id) or {}

        quote = msg.get("quote") if isinstance(msg.get("quote"), dict) else None

        target_msg: dict[str, Any] | None = None

        if quote:

            q_mid = str(quote.get("messageId") or quote.get("msgId") or "").strip()

            if q_mid:

                target_msg = self.storage.get_message(self.account_id, q_mid)

        if target_msg is None:

            recent = self.storage.list_messages(self.account_id, thread_id, limit=4)

            for item in reversed(recent):

                if str(item.get("message_id") or "") == message_id:

                    continue

                if any(

                    str(m.get("kind") or "").casefold() == "image"

                    for m in self.storage.list_media_for_message(self.account_id, str(item.get("message_id") or ""))

                ):

                    target_msg = item

                    break

        if target_msg:

            for media in self.storage.list_media_for_message(self.account_id, str(target_msg.get("message_id") or "")):

                if str(media.get("kind") or "").casefold() == "image":

                    mu = self.storage.get_media_understanding(self.account_id, str(media.get("media_id") or "")) or {}

                    self._collect_weakness_photo_for_media(

                        media_id=str(media["media_id"]),

                        message=target_msg,

                        caption=str(mu.get("caption") or ""),

                        force_text=text,

                    )

                    break



    def _ask_local_evidence(

        self,

        thread_id: str,

        query: str,

        settings: AiSettings,

        exclude_message_id: str,

        *,

        recent_message_ids: set[str] | None = None,

        before: tuple[int, int, str] | None = None,

    ) -> list[dict[str, str]]:

        if not settings.archive_search_enabled:

            return []

        terms = self._ask_search_terms(query)

        time_range = resolve_time_range_ms(query)

        if not terms:

            if time_range is None:

                return []

            return self._ask_time_window_evidence(

                thread_id,

                time_range,

                settings,

                exclude_message_id,

            )

        limit = max(3, min(int(settings.archive_search_limit), 8))

        excluded = set(recent_message_ids or ())

        excluded.add(str(exclude_message_id or ""))

        rows_by_source: dict[tuple[str, str], dict[str, Any]] = {}

        search_queries = list(dict.fromkeys([" ".join(terms), *terms]))

        for search_query in search_queries:

            rows = self.storage.search_documents(

                self.account_id,

                search_query,

                thread_id=thread_id,

                include_hidden=settings.archive_search_include_hidden,

                include_archived=settings.archive_search_include_archived,

                limit=limit * 2,

            )

            for row in rows:

                source_type = str(row.get("source_type") or "")

                source_id = str(row.get("source_id") or "")

                message_id = str(row.get("message_id") or "")

                if source_type == "message":

                    message_id = source_id

                if message_id in excluded:

                    continue

                message = self.storage.get_message(self.account_id, message_id) or {}

                if not message or self._is_ai_command_message(message, settings):

                    continue

                if before is not None and self._message_sort_key(message) >= before:

                    continue

                if message.get("is_recalled") and not settings.archive_search_include_archived:

                    continue

                rows_by_source[(source_type, source_id)] = row

            if len(rows_by_source) >= limit:

                break

        if len(rows_by_source) < limit:

            for term in terms:

                result = self.storage.search_thread_messages(

                    self.account_id,

                    thread_id,

                    term,

                    cursor=before,

                    limit=limit,

                )

                for message in result.get("messages") or []:

                    message_id = str(message.get("message_id") or "")

                    if message_id in excluded or self._is_ai_command_message(message, settings):

                        continue

                    if message.get("is_recalled") and not settings.archive_search_include_archived:

                        continue

                    rows_by_source[("message", message_id)] = {

                        "source_type": "message",

                        "source_id": message_id,

                        "message_id": message_id,

                        "text": message.get("text") or "",

                        "sender_name": message.get("resolved_sender_name") or message.get("sender_name") or "",

                        "sender_id": message.get("sender_id") or "",

                    }

                if len(rows_by_source) >= limit:

                    break

        scored_rows: list[tuple[int, dict[str, Any]]] = []

        for row in rows_by_source.values():

            message_id = str(row.get("message_id") or row.get("source_id") or "")

            message = self.storage.get_message(self.account_id, message_id) or {}

            haystack = self._fold_search_text(" ".join([

                str(row.get("text") or ""),

                str(message.get("text") or ""),

                str(row.get("title") or ""),

                str(row.get("sender_name") or message.get("resolved_sender_name") or message.get("sender_name") or ""),

            ]))

            score = sum(

                1 for term in terms

                if re.search(rf"(?<!\w){re.escape(term)}\w*", haystack, flags=re.UNICODE)

            )

            scored_rows.append((score, row))

        best_score = max((score for score, _row in scored_rows), default=0)

        evidence: list[dict[str, str]] = []

        for score, row in scored_rows:

            if score < best_score:

                continue

            source_type = str(row.get("source_type") or "")

            source_id = str(row.get("source_id") or "")

            message_id = str(row.get("message_id") or "")

            if source_type == "message":

                message_id = source_id

            message = self.storage.get_message(self.account_id, message_id) or {}

            if not message or self._is_ai_command_message(message, settings):

                continue

            if str(message.get("message_id") or "") == exclude_message_id:

                continue

            text = " ".join(str(row.get("text") or "").split())[:1000]

            if not text:

                continue

            sender_name = str(

                row.get("sender_name")

                or message.get("resolved_sender_name")

                or message.get("sender_name")

                or ""

            )

            sender_id = str(row.get("sender_id") or message.get("sender_id") or "")

            if source_type == "media":

                title = str(row.get("title") or "")

                content = (

                    (f"Tệp: {title}\n" if title else "")

                    + f"Người gửi: {sender_name or 'không rõ'}\n"

                    + f"ID người gửi: {sender_id or 'không rõ'}\n"

                    + f"OCR/caption: {text}"

                )

                locator = str(row.get("media_id") or source_id)

            else:

                content = (

                    f"Người gửi: {sender_name or 'không rõ'}\n"

                    f"ID người gửi: {sender_id or 'không rõ'}\n"

                    f"Nội dung: {text}"

                )

                locator = message_id

            evidence.append({

                "source": f"{source_type}:{source_id}",

                "locator": locator,

                "content": content,

            })

            if len(evidence) >= limit:

                break

        if time_range is not None:

            extra = self._ask_time_window_evidence(

                thread_id,

                time_range,

                settings,

                exclude_message_id,

            )

            seen_sources = {item.get("source") for item in evidence}

            evidence.extend(item for item in extra if item.get("source") not in seen_sources)

        return evidence

    def _ask_time_window_evidence(

        self,

        thread_id: str,

        time_range: tuple[int, int],

        settings: AiSettings,

        exclude_message_id: str,

    ) -> list[dict[str, str]]:

        """Lấy tin nhắn thật trong khoảng thời gian được hỏi (vd "năm ngoái", "3 tháng trước")."""

        after_ms, before_ms = time_range

        messages = self.storage.list_messages_in_range(

            self.account_id,

            thread_id,

            after_ms=after_ms,

            before_ms=before_ms,

            limit=20,

        )

        evidence: list[dict[str, str]] = []

        for message in messages:

            if not isinstance(message, dict):

                continue

            message_id = str(message.get("message_id") or "")

            if not message_id or message_id == str(exclude_message_id or ""):

                continue

            if self._is_ai_command_message(message, settings):

                continue

            text = " ".join(str(message.get("text") or "").split())[:1000]

            if not text:

                continue

            sender_name = str(

                message.get("resolved_sender_name") or message.get("sender_name") or ""

            )

            event_at = message.get("server_ts_ms")

            if event_at is None:

                event_at = message.get("received_at_ms") or 0

            when = ""

            if event_at:

                when = time.strftime("%d/%m/%Y %H:%M", time.localtime(int(event_at) / 1000))

            evidence.append({

                "source": f"message:{message_id}",

                "locator": message_id,

                "content": (

                    (f"Thời điểm: {when}\n" if when else "")

                    + f"Người gửi: {sender_name or 'không rõ'}\n"

                    + f"ID người gửi: {message.get('sender_id') or 'không rõ'}\n"

                    + f"Nội dung: {text}"

                ),

            })

        return evidence

    @staticmethod

    def _member_profile_source_ids(profile: dict[str, Any]) -> set[str]:

        source_ids = {

            str(item) for item in profile.get("suppressed_source_message_ids", [])

            if str(item)

        }

        for trait in profile.get("traits", []):

            if not isinstance(trait, dict):

                continue

            for source in trait.get("sources", []):

                if isinstance(source, dict) and str(source.get("message_id") or ""):

                    source_ids.add(str(source["message_id"]))

        return source_ids



    def _delete_preference_memories_for_sources(self, source_ids: set[str]) -> None:

        if not source_ids:

            return

        for memory in self.storage.list_ai_memories(self.account_id, status="active", limit=1000):

            if memory.get("memory_type") != "preference":

                continue

            sources = self.storage.list_ai_memory_sources(self.account_id, str(memory["memory_id"]))

            if any(str(source.get("message_id") or "") in source_ids for source in sources):

                self.storage.delete_ai_memory(self.account_id, str(memory["memory_id"]))



    def _learn_message_memory(self, message_id: str, thread_id: str, sender_id: str) -> None:

        settings = self._effective_ai_settings(thread_id)

        if not settings.memory_enabled or not settings.memory_auto_learn:

            return

        source_message = self.storage.get_message(self.account_id, message_id) or {}

        if self._is_ai_command_message(source_message, settings):

            return

        recent = [

            item for item in self.storage.list_messages(self.account_id, thread_id, limit=40)

            if not self._is_ai_command_message(item, settings)

        ]

        if not any(str(item.get("message_id") or "") == message_id for item in recent):

            return

        conversation = self.storage.get_conversation(self.account_id, thread_id) or {}

        is_group = conversation.get("kind") == "group"

        candidates = [

            item for item in extract_local_memories(recent, thread_id=thread_id)

            if not (is_group and item.kind == "preference")

        ]

        if is_group and sender_id:

            member_messages = [

                item for item in recent

                if str(item.get("sender_id") or "") == sender_id

            ]

            candidates.extend(

                item for item in extract_local_memories(member_messages, thread_id=thread_id, member_id=sender_id)

                if item.kind != "preference"

            )

        changed = False

        for candidate in consolidate_candidates(candidates):

            saved = self.storage.upsert_ai_memory(

                self.account_id,

                {

                    "thread_id": thread_id,

                    "user_id": candidate.subject_id if candidate.subject_type == "member" else None,

                    "scope": candidate.subject_type,

                    "memory_type": candidate.kind,

                    "memory_key": candidate.kind,

                    "content": candidate.content,

                    "confidence": candidate.confidence,

                    "status": "active",

                },

            )

            if saved.get("status") == "active":

                self.storage.link_ai_memory_source(

                    self.account_id,

                    str(saved["memory_id"]),

                    {

                        "message_id": candidate.source_message_id,

                        "start_offset": 0,

                        "end_offset": len(candidate.content),

                        "evidence": candidate.content,

                    },

                )

                changed = True

        # Ghi nhớ cục bộ đồng bộ; không auto-enqueue memory_learning cho từng tin nữa.

        if changed:

            self.aiMemoryChanged.emit()



    def _memory_context_for_reply(

        self,

        thread_id: str,

        sender_id: str,

        settings: AiSettings,

        *,

        recent_messages: list[dict[str, Any]] | None = None,

        query: str = "",

        extra_user_ids: list[str] | None = None,

    ) -> list[dict[str, Any]]:

        if not settings.memory_enabled:

            return []

        memories = self.storage.list_ai_memories(

            self.account_id,

            thread_id=thread_id,

            status="active",

            limit=settings.memory_limit,

        )

        conversation = self.storage.get_conversation(self.account_id, thread_id) or {}

        is_group = conversation.get("kind") == "group"

        thread_kind = "group" if is_group else "user"

        _purpose, participants = self._collect_thread_members(thread_id, thread_kind, recent_messages)



        target_member_ids: list[str] = []

        primary_uid = sender_id if is_group else (sender_id or thread_id)

        if primary_uid:

            target_member_ids.append(primary_uid)

        for uid in extra_user_ids or ():

            clean_uid = str(uid or "").strip()

            if clean_uid and clean_uid not in target_member_ids:

                target_member_ids.append(clean_uid)

        if is_group and settings.memory_group_member_replies:

            lookup_text = " ".join(

                part

                for part in [

                    query,

                    *(str(item.get("text") or "") for item in (recent_messages or [])[-4:]),

                ]

                if part

            )

            for match in self._resolve_member_matches(lookup_text, participants, thread_id=thread_id, thread_kind="group"):

                uid = str(match.get("user_id") or "").strip()

                if uid and uid not in target_member_ids:

                    target_member_ids.append(uid)

            for participant in participants:

                uid = str(participant.get("user_id") or "").strip()

                if uid and uid not in target_member_ids:

                    target_member_ids.append(uid)

                if len(target_member_ids) >= 8:

                    break

        target_member_ids = target_member_ids[:8]



        if is_group:

            if not settings.memory_group_member_replies:

                memories = [item for item in memories if item.get("scope") == "thread"]

            else:

                collected_member_memories: list[dict[str, Any]] = []

                seen_mem_ids: set[str] = set()

                for uid in target_member_ids:

                    member_memories = self.storage.list_ai_memories(

                        self.account_id,

                        thread_id=thread_id,

                        user_id=uid,

                        status="active",

                        limit=settings.memory_limit,

                    )

                    for item in member_memories:

                        mid = str(item.get("memory_id") or "")

                        if mid and mid not in seen_mem_ids:

                            seen_mem_ids.add(mid)

                            collected_member_memories.append(item)

                memories = collected_member_memories + [item for item in memories if item.get("scope") == "thread"]



        # Ký ức dài hạn theo thành viên: lấy cả memory scope=member ở các hội thoại khác,

        # không chỉ trong thread hiện tại. Chỉ mở rộng cho người đang nói khi nhóm đang

        # tắt memory_group_member_replies để tránh lộ hồ sơ người khác.

        long_term_member_ids: list[str] = [primary_uid] if primary_uid else []

        if is_group and settings.memory_group_member_replies:

            long_term_member_ids = list(target_member_ids)

        seen_memory_ids = {str(item.get("memory_id") or "") for item in memories}

        cross_thread_memories: list[dict[str, Any]] = []

        for uid in long_term_member_ids:

            clean_uid = str(uid or "").strip()

            if not clean_uid:

                continue

            for item in self.storage.list_ai_memories(

                self.account_id,

                user_id=clean_uid,

                scope="member",

                status="active",

                limit=settings.memory_limit,

            ):

                memory_id = str(item.get("memory_id") or "")

                if memory_id and memory_id not in seen_memory_ids:

                    seen_memory_ids.add(memory_id)

                    cross_thread_memories.append(item)

        memories = cross_thread_memories + memories



        prepared = []

        for memory in memories:

            sources = self.storage.list_ai_memory_sources(self.account_id, str(memory["memory_id"]))

            source_message_id = str(sources[0]["message_id"]) if sources else ""

            if not source_message_id and memory.get("memory_key") == "user-note":

                source_message_id = "user-note"

            prepared.append(

                {

                    "subject_type": memory.get("scope"),

                    "subject_id": memory.get("user_id") or thread_id,

                    "kind": memory.get("memory_type"),

                    "content": memory.get("content"),

                    "source_message_id": source_message_id,

                    "confidence": memory.get("confidence"),

                }

            )

        profile_context: list[dict[str, Any]] = []

        if not is_group or settings.memory_group_member_replies:

            for profile_user_id in target_member_ids:

                profile = self.storage.get_ai_member_profile(self.account_id, profile_user_id) or {}

                if profile.get("status") == "active":

                    summary = str(profile.get("summary") or "").strip()

                    if summary and profile.get("summary_source", "auto") == "user":

                        profile_context.append({

                            "subject_type": "member",

                            "subject_id": profile_user_id,

                            "kind": "personality",

                            "content": summary,

                            "source_message_id": "user-edit",

                            "confidence": profile.get("confidence"),

                        })

                    for trait in profile.get("traits", []):

                        if not isinstance(trait, dict) or trait.get("status") != "active":

                            continue

                        sources = trait.get("sources") if isinstance(trait.get("sources"), list) else []

                        source_id = str(sources[0].get("message_id") or "") if sources and isinstance(sources[0], dict) else ""

                        if str(profile_user_id) != str(primary_uid or "") and is_passive_profile_source(source_id):

                            continue

                        profile_context.append({

                            "subject_type": "member",

                            "subject_id": profile_user_id,

                            "kind": "personality",

                            "content": str(trait.get("content") or trait.get("label") or ""),

                            "source_message_id": source_id or "user-edit",

                            "confidence": trait.get("confidence"),

                        })

        # Surface collected ảnh dìm (weakness photos) for members in scope

        weakness_by_id: dict[str, dict[str, Any]] = {}

        for wp in self.storage.list_weakness_photos(self.account_id, thread_id=thread_id, status="active", limit=20):

            weakness_by_id[str(wp["photo_id"])] = wp

        for uid in target_member_ids[:6]:

            for wp in self.storage.list_weakness_photos(self.account_id, target_user_id=uid, status="active", limit=8):

                weakness_by_id[str(wp["photo_id"])] = wp

        for wp in weakness_by_id.values():

            target_id = str(wp.get("target_user_id") or thread_id)

            target_name = str(wp.get("target_name") or target_id)

            note = str(wp.get("weakness_note") or wp.get("description") or "Ảnh dìm đã thu thập").strip()

            profile_context.append({

                "subject_type": "member",

                "subject_id": target_id,

                "kind": "weakness_photo",

                "content": f"Ảnh dìm của {target_name} [photo_id: {wp['photo_id']}]: {note}",

                "source_message_id": str(wp.get("source_message_id") or f"weakness:{wp['photo_id']}"),

                "confidence": 0.9,

            })

        return select_memory_context(profile_context + prepared, limit=settings.memory_limit)



    def _chat_sticker_tools_for_reply(

        self,

        *,

        thread_id: str,

        settings: AiSettings,

    ) -> tuple[tuple[dict[str, Any], ...] | None, Any]:

        """Build the per-turn emotion sticker tool from the user's own library."""

        if not settings.sticker_enabled:

            return None, None

        labels: dict[str, str] = {}

        for item in self.storage.list_ai_stickers(self.account_id, enabled_only=True):

            display = " ".join(str(item.get("emotion") or "").split())[:60]

            if display:

                labels.setdefault(fold_emotion(display), display)

        if not labels:

            return None, None

        ordered = list(dict.fromkeys(labels.values()))[:20]

        limit = max(1, min(int(settings.sticker_max_per_reply), MAX_STICKERS_PER_REPLY))

        queue: list[dict[str, Any]] = []

        self._ai_turn_stickers[thread_id] = queue

        tool = build_sticker_tool(ordered, limit)



        def execute(name: str, args: dict[str, Any]) -> dict[str, Any]:

            if name != STICKER_TOOL_NAME:

                return {"ok": False, "error": f"Công cụ không hợp lệ: {name}"}

            if not settings.sticker_enabled:

                return {"ok": False, "error": "Sticker đang tắt."}

            emotion = labels.get(fold_emotion(args.get("emotion")))

            if not emotion:

                return {"ok": False, "error": "Cảm xúc này chưa có sticker nào cho AI dùng."}

            try:

                count = int(args.get("count") or 1)

            except (TypeError, ValueError, OverflowError):

                count = 1

            count = max(1, min(count, MAX_STICKERS_PER_REPLY))

            remaining = limit - len(queue)

            if remaining <= 0:

                return {"ok": False, "error": "Đã đạt giới hạn sticker của lượt này."}

            count = min(count, remaining)

            history = self._ai_turn_sticker_history.setdefault(thread_id, [])

            item = self.sticker_service.pick_for_emotion(emotion, exclude_ids=history)

            if item is None:

                return {"ok": False, "error": "Không còn sticker khả dụng cho cảm xúc này."}

            queue.extend({"item": item, "emotion": emotion} for _ in range(count))

            sticker_id = str(item.get("sticker_id") or "")

            if sticker_id:

                history.append(sticker_id)

                del history[:-4]

                self.storage.mark_sticker_used(self.account_id, sticker_id)

            return {

                "ok": True,

                "queued": count,

                "emotion": emotion,

                "remaining": limit - len(queue),

            }



        return (tool,), execute



    def _chat_memory_tools_for_reply(

        self,

        *,

        thread_id: str,

        thread_kind: str,

        message_id: str,

        sender_id: str,

        sender_name: str,

        conv: dict[str, Any],

        settings: AiSettings,

    ) -> tuple[tuple[dict[str, Any], ...] | None, Any]:

        """Build per-turn chat tools for saving member traits and important memories."""

        if not settings.memory_enabled or not settings.memory_auto_learn:

            return None, None

        target_user_id = sender_id or (thread_id if thread_kind == "user" else "")

        resolved_name = sender_name

        if not resolved_name and thread_kind == "group" and target_user_id:

            member = next(

                (

                    item

                    for item in self.storage.list_group_members(self.account_id, thread_id)

                    if str(item.get("user_id") or "") == target_user_id

                ),

                None,

            )

            if member:

                resolved_name = str(member.get("display_name") or member.get("zalo_name") or "")

        if not resolved_name:

            resolved_name = str(conv.get("name") or conv.get("resolved_name") or target_user_id)

        turn_trait_msg_ids: set[str] = set()

        turn_searched_memory_ids: set[str] = set()

        generic_labels = {

            "xu hướng giao tiếp",

            "tính cách",

            "đặc điểm",

            "thành viên",

            "chưa đủ dữ liệu",

        }

        allowed_kinds = {

            "interesting",

            "important",

            "fact",

            "decision",

            "commitment",

            "deadline",

            "preference",

            "note",

        }



        def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:

            if name == "search_memory":

                query = " ".join(str(args.get("query") or "").split())[:300]

                if not query:

                    return {"ok": False, "error": "Cần từ khóa để tra cứu ký ức."}

                raw_scope = str(args.get("scope") or "auto").strip().casefold()

                scope = raw_scope if raw_scope in {"auto", "thread", "member"} else "auto"

                if scope == "member" and not target_user_id:

                    return {"ok": False, "error": "Không xác định được thành viên để tra cứu."}

                try:

                    limit = int(args.get("limit") or 8)

                except (TypeError, ValueError, OverflowError):

                    limit = 8

                limit = max(1, min(20, limit))

                candidates: list[dict[str, Any]] = []

                if scope in {"auto", "thread"}:

                    candidates.extend(

                        self.storage.list_ai_memories(

                            self.account_id,

                            thread_id=thread_id,

                            scope="thread",

                            status="active",

                            limit=max(limit * 4, 20),

                        )

                    )

                if scope in {"auto", "member"} and target_user_id:

                    candidates.extend(

                        self.storage.list_ai_memories(

                            self.account_id,

                            user_id=target_user_id,

                            scope="member",

                            status="active",

                            limit=max(limit * 4, 20),

                        )

                    )

                seen_memory_ids: set[str] = set()

                unique_candidates: list[dict[str, Any]] = []

                for memory in candidates:

                    memory_id = str(memory.get("memory_id") or "")

                    if memory_id and memory_id not in seen_memory_ids:

                        seen_memory_ids.add(memory_id)

                        unique_candidates.append(memory)

                folded_query = self._fold_search_text(query)

                query_tokens = {token for token in folded_query.split() if len(token) >= 2}

                def _memory_score(memory: dict[str, Any]) -> tuple[float, int]:

                    content = self._fold_search_text(str(memory.get("content") or ""))

                    content_tokens = {token for token in content.split() if len(token) >= 2}

                    overlap = len(query_tokens & content_tokens) / max(1, len(query_tokens | content_tokens))

                    if folded_query and folded_query in content:

                        overlap += 0.35

                    if memory.get("is_pinned"):

                        overlap += 0.2

                    return overlap, int(memory.get("updated_at_ms") or 0)

                ranked_all = sorted(unique_candidates, key=_memory_score, reverse=True)

                ranked = [memory for memory in ranked_all if _memory_score(memory)[0] > 0][:limit]

                memories = []

                for memory in ranked:

                    memory_id = str(memory.get("memory_id") or "")

                    if memory_id:

                        turn_searched_memory_ids.add(memory_id)

                    sources = self.storage.list_ai_memory_sources(self.account_id, memory_id) if memory_id else []

                    source_message_id = ""

                    if sources and isinstance(sources[0], dict):

                        source_message_id = str(sources[0].get("message_id") or "")

                    memories.append(

                        {

                            "memory_id": memory_id,

                            "content": str(memory.get("content") or ""),

                            "kind": str(memory.get("memory_type") or "fact"),

                            "scope": str(memory.get("scope") or "thread"),

                            "thread_id": str(memory.get("thread_id") or ""),

                            "source_message_id": source_message_id,

                            "updated_at_ms": int(memory.get("updated_at_ms") or 0),

                            "is_pinned": bool(memory.get("is_pinned")),

                        }

                    )

                return {"ok": True, "query": query, "memories": memories}

            if name in {"update_memory", "forget_memory"}:

                if not settings.memory_ai_edit_enabled:

                    return {"ok": False, "error": "Tính năng cho AI sửa/xóa ký ức đang tắt."}

                memory_id = str(args.get("memory_id") or "").strip()

                if not memory_id:

                    return {"ok": False, "error": "Thiếu memory_id."}

                if memory_id not in turn_searched_memory_ids:

                    return {"ok": False, "error": "Hãy gọi search_memory và dùng memory_id từ kết quả trong cùng lượt."}

                memory = self.storage.get_ai_memory(self.account_id, memory_id) or {}

                if not memory or str(memory.get("status") or "active") != "active":

                    return {"ok": False, "error": "Ký ức không tồn tại hoặc đã bị xóa."}

                allowed_scope = str(memory.get("thread_id") or "") == thread_id or (

                    str(memory.get("scope") or "") == "member"

                    and str(memory.get("user_id") or "") == str(target_user_id or "")

                )

                if not allowed_scope:

                    return {"ok": False, "error": "Chỉ được sửa/xóa ký ức của hội thoại này hoặc của chính người đang nói."}

                if name == "update_memory":

                    content = " ".join(str(args.get("content") or "").split())[:320]

                    if len(content) < 4:

                        return {"ok": False, "error": "Nội dung ký ức quá ngắn."}

                    if is_sensitive_text(content):

                        return {"ok": False, "error": "Không lưu thông tin nhạy cảm vào ký ức."}

                    updates: dict[str, Any] = {"content": content}

                    raw_kind = str(args.get("memory_type") or "").strip().casefold()

                    if raw_kind in allowed_kinds:

                        updates["memory_type"] = raw_kind

                        updates["memory_key"] = raw_kind

                    try:

                        updated = self.storage.update_ai_memory(

                            self.account_id,

                            memory_id,

                            updates,

                            expected_revision=memory.get("revision"),

                        )

                    except ValueError as error:

                        return {"ok": False, "error": str(error)}

                    if not updated:

                        return {"ok": False, "error": "Không cập nhật được ký ức."}

                    if not self._closed:

                        self.aiMemoryChanged.emit()

                    return {"ok": True, "updated": True, "memory_id": memory_id, "content": content}

                deleted = self.storage.delete_ai_memory(self.account_id, memory_id)

                if not deleted:

                    return {"ok": False, "error": "Không xóa được ký ức."}

                if not self._closed:

                    self.aiMemoryChanged.emit()

                return {"ok": True, "forgotten": True, "memory_id": memory_id}

            if name == "add_member_trait":

                if not target_user_id:

                    return {"ok": False, "error": "Không xác định được thành viên để lưu tính cách."}

                label = " ".join(str(args.get("label") or "").split())[:160]

                content = " ".join(str(args.get("content") or "").split())[:320]

                behavior_summary = " ".join(str(args.get("behavior_summary") or "").split())[:2000]

                if len(label) < 2 or label.casefold() in generic_labels:

                    return {"ok": False, "error": "Cần nhãn đặc điểm cụ thể bằng tiếng Việt."}

                if len(content) < 4:

                    return {"ok": False, "error": "Nội dung tính cách quá ngắn."}

                if is_sensitive_text(label) or is_sensitive_text(content) or is_sensitive_text(behavior_summary):

                    return {"ok": False, "error": "Không lưu thông tin nhạy cảm vào hồ sơ."}

                try:

                    confidence = float(args.get("confidence", 0.8))

                except (TypeError, ValueError, OverflowError):

                    confidence = 0.8

                confidence = max(0.55, min(0.95, confidence))



                existing_profile = (

                    self.storage.get_ai_member_profile(

                        self.account_id, target_user_id, include_deleted=True

                    )

                    or {}

                )

                if str(existing_profile.get("status") or "active") == "deleted":

                    return {"ok": False, "error": "Hồ sơ thành viên này đã bị xóa trước đó."}



                source_msg_id = str(message_id or "").strip() or "tool-chat"

                prior_suppressed = [

                    str(item)

                    for item in existing_profile.get("suppressed_source_message_ids", [])

                    if str(item)

                ]

                if source_msg_id in prior_suppressed and source_msg_id not in turn_trait_msg_ids:

                    return {"ok": False, "error": "Người dùng đã xóa hoặc chỉnh sửa đặc điểm từ tin nhắn này."}



                merge_base = dict(existing_profile)

                if source_msg_id in turn_trait_msg_ids:

                    merge_base["suppressed_source_message_ids"] = [

                        item for item in prior_suppressed if item != source_msg_id

                    ]

                candidate = MemberTraitCandidate(

                    subject_id=target_user_id,

                    label=label,

                    content=content,

                    source_message_id=source_msg_id,

                    confidence=confidence,

                    thread_id=thread_id,

                    origin="ai",

                )

                merged_profile = merge_member_profile(

                    merge_base,

                    [candidate],

                    display_name=resolved_name or str(existing_profile.get("display_name") or target_user_id),

                    analysis_summary=behavior_summary,

                )

                if prior_suppressed:

                    merged_profile["suppressed_source_message_ids"] = list(

                        dict.fromkeys([*prior_suppressed, *merged_profile.get("suppressed_source_message_ids", [])])

                    )[-500:]

                self.storage.upsert_ai_member_profile(

                    self.account_id,

                    target_user_id,

                    merged_profile,

                    expected_revision=existing_profile.get("revision"),

                )

                turn_trait_msg_ids.add(source_msg_id)

                if not self._closed:

                    self.aiMemoryChanged.emit()

                return {

                    "ok": True,

                    "saved": True,

                    "user_id": target_user_id,

                    "display_name": resolved_name or target_user_id,

                    "label": label,

                    "content": content,

                }



            if name == "add_memory":

                content = " ".join(str(args.get("content") or "").split())[:320]

                if len(content) < 4:

                    return {"ok": False, "error": "Nội dung ký ức quá ngắn."}

                if is_sensitive_text(content):

                    return {"ok": False, "error": "Không lưu thông tin nhạy cảm vào ký ức."}

                raw_kind = str(args.get("kind") or "fact").strip().casefold()

                kind = raw_kind if raw_kind in allowed_kinds else "fact"

                raw_scope = str(args.get("scope") or "thread").strip().casefold()

                scope = "member" if (raw_scope == "member" and target_user_id) else "thread"

                is_pinned = bool(args.get("is_pinned", False))

                confidence = 0.85 if kind in {"important", "decision", "deadline", "commitment"} else 0.8

                saved = self.storage.upsert_ai_memory(

                    self.account_id,

                    {

                        "thread_id": thread_id,

                        "user_id": target_user_id if scope == "member" else None,

                        "scope": scope,

                        "memory_type": kind,

                        "memory_key": kind,

                        "content": content,

                        "confidence": confidence,

                        "status": "active",

                        "is_pinned": is_pinned,

                    },

                )

                if saved.get("status") == "deleted":

                    return {"ok": False, "error": "Ký ức này đã bị người dùng xóa trước đó."}

                if message_id and self.storage.get_message(self.account_id, message_id) is not None:

                    self.storage.link_ai_memory_source(

                        self.account_id,

                        str(saved["memory_id"]),

                        {

                            "message_id": message_id,

                            "start_offset": 0,

                            "end_offset": len(content),

                            "evidence": content,

                        },

                    )

                if not self._closed:

                    self.aiMemoryChanged.emit()

                return {

                    "ok": True,

                    "saved": True,

                    "memory_id": str(saved.get("memory_id") or ""),

                    "scope": scope,

                    "kind": kind,

                    "content": content,

                }



            return {"ok": False, "error": f"Công cụ không hợp lệ: {name}"}



        tools = CHAT_MEMORY_TOOLS + (CHAT_MEMORY_EDIT_TOOLS if settings.memory_ai_edit_enabled else ())

        return tools, execute_tool



    @staticmethod

    def _message_sort_key(message: dict[str, Any]) -> tuple[int, int, str]:

        return (

            int(message.get("server_ts_ms") or message.get("received_at_ms") or 0),

            int(message.get("received_at_ms") or 0),

            str(message.get("message_id") or ""),

        )



    @staticmethod

    def _format_ai_history(

        history: list[dict[str, Any]],

        *,

        is_group: bool,

    ) -> list[dict[str, Any]]:

        kind_placeholders = {

            "image": "[Hình ảnh]",

            "photo": "[Hình ảnh]",

            "sticker": "[Sticker]",

            "gif": "[GIF]",

            "video": "[Video]",

            "voice": "[Tin nhắn thoại]",

            "audio": "[Tệp âm thanh]",

            "file": "[Tệp đính kèm]",

            "share": "[Liên kết chia sẻ]",

            "card": "[Danh thiếp]",

        }

        formatted: list[dict[str, Any]] = []

        for item in history:

            text = str(item.get("text") or "").strip()

            kind = str(item.get("kind") or "").strip().casefold()

            if not text:

                if kind in kind_placeholders:

                    text = kind_placeholders[kind]

                elif item.get("media"):

                    text = "[Tệp đính kèm]"

                else:

                    continue

            quote = item.get("quote")

            if isinstance(quote, dict):

                q_sender = " ".join(

                    str(quote.get("senderName") or quote.get("sender_name") or quote.get("senderId") or "").split()

                )[:80]

                q_text = " ".join(

                    str(quote.get("text") or quote.get("title") or "").split()

                )[:220]

                if q_sender or q_text:

                    q_prefix = f"(Trả lời {q_sender or 'tin nhắn'}: \"{q_text or '[Tệp đính kèm]'}\") "

                    text = f"{q_prefix}{text}"

            if not is_group:

                formatted.append({**item, "text": text})

                continue

            if item.get("is_self"):

                sender = "AI (bạn)"

            else:

                name = " ".join(

                    str(item.get("sender_name") or item.get("resolved_sender_name") or "Không rõ").split()

                )[:160]

                sender_id = str(item.get("sender_id") or "").strip()[:160]

                sender = f"{name} | ID: {sender_id}" if sender_id else name

            formatted.append({**item, "text": f"[{sender}]: {text}"})

        return formatted

    def _with_face_context(self, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not history or not self.ai_settings.face_enabled:
            return history
        message_ids = [str(item.get("message_id") or "") for item in history if item.get("message_id")]
        contexts = self.face_identity.context_for_messages(self.account_id, message_ids)
        latest = history[-1]
        latest_id = str(latest.get("message_id") or "")
        if latest_id and latest_id not in contexts:
            media_group = self.storage.list_media_for_messages(self.account_id, [latest_id]).get(latest_id, [])
            for media in media_group[:2]:
                if media.get("state") != "downloaded" or str(media.get("kind") or "") not in {"image", "photo"}:
                    continue
                try:
                    blob = (self.paths.media_dir / str(media.get("relative_path") or "")).resolve()
                    blob.relative_to(self.paths.media_dir.resolve())
                    if blob.is_file():
                        self.face_identity.process_media(
                            self.account_id,
                            str(media["media_id"]),
                            blob.read_bytes(),
                            {**latest, "event_at_ms": latest.get("server_ts_ms") or latest.get("received_at_ms") or 0},
                            wait=True,
                            timeout_s=8.0,
                        )
                except (OSError, ValueError, RuntimeError, TimeoutError) as error:
                    LOG.warning("Face AI chưa kịp phân tích %s: %s", latest_id, error)
            contexts = self.face_identity.context_for_messages(self.account_id, message_ids)
        enriched = []
        for item in history:
            message_id = str(item.get("message_id") or "")
            label = contexts.get(message_id, "")
            if label and label not in str(item.get("text") or ""):
                enriched.append({**item, "text": f"{label} {item.get('text') or ''}".strip()})
            else:
                enriched.append(item)
        return enriched

    def _chat_context_and_weakness_tools_for_reply(

        self,

        *,

        thread_id: str,

        thread_kind: str,

        message_id: str,

        sender_id: str,

        sender_name: str,

        recent_messages: list[dict[str, Any]],

        settings: AiSettings,

        allow_weakness_send: bool = True,

    ) -> tuple[tuple[dict[str, Any], ...], Any]:

        """Build read-only context lookup tools and ảnh dìm save/send tools for one reply turn."""

        weakness_queue: list[dict[str, Any]] = []

        if allow_weakness_send:

            self._ai_turn_weakness_photos[thread_id] = weakness_queue

        tools = CHAT_CONTEXT_TOOLS + (WEAKNESS_PHOTO_TOOLS if allow_weakness_send else (WEAKNESS_PHOTO_TOOLS[0],))



        def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:

            if name == "lookup_member_info":

                q = str(args.get("query") or "").strip()

                if not q:

                    return {"ok": False, "error": "Cần nhập tên hoặc ID thành viên cần tra cứu."}

                _purpose, participants = self._collect_thread_members(thread_id, thread_kind, recent_messages)

                matches = self._resolve_member_matches(q, participants, thread_id=thread_id, thread_kind=thread_kind)

                # Fallback across all stored profiles if not found in thread roster

                seen_ids = {m["user_id"] for m in matches if m.get("user_id")}

                folded_q = self._fold_search_text(q)

                for prof in self.storage.list_ai_member_profiles(self.account_id, limit=100):

                    uid = str(prof.get("user_id") or "").strip()

                    dname = str(prof.get("display_name") or "").strip()

                    if uid and uid not in seen_ids and (

                        uid == q or (folded_q and folded_q in self._fold_search_text(dname))

                    ):

                        seen_ids.add(uid)

                        matches.append({

                            "user_id": uid,

                            "display_name": dname or uid,

                            "zalo_name": "",

                            "alias": "",

                            "role": "",

                        })

                enriched: list[dict[str, Any]] = []

                for member in matches[:8]:

                    uid = str(member.get("user_id") or "")

                    prof = self.storage.get_ai_member_profile(self.account_id, uid) or {}

                    traits = [

                        f"{t.get('label')}: {t.get('content')}"

                        for t in (prof.get("traits") or [])

                        if isinstance(t, dict) and t.get("status") == "active"

                    ][:8]

                    mems = [

                        str(m.get("content") or "")

                        for m in self.storage.list_ai_memories(self.account_id, user_id=uid, status="active", limit=6)

                    ]

                    wphotos = [

                        {

                            "photo_id": wp["photo_id"],

                            "weakness_note": wp.get("weakness_note") or "",

                            "description": wp.get("description") or "",

                        }

                        for wp in self.storage.list_weakness_photos(

                            self.account_id, target_user_id=uid, status="active", limit=6

                        )

                    ]

                    enriched.append({

                        **member,

                        "summary": str(prof.get("summary") or "") if prof.get("status") == "active" else "",

                        "traits": traits,

                        "memories": mems,

                        "weakness_photos": wphotos,

                    })

                return {"ok": True, "count": len(enriched), "matches": enriched}



            if name == "search_conversation_context":

                q = str(args.get("query") or "").strip()

                if not q:

                    return {"ok": False, "error": "Cần từ khóa tìm kiếm."}

                try:

                    limit = max(1, min(int(args.get("limit") or 8), 20))

                except (TypeError, ValueError, OverflowError):

                    limit = 8

                results: list[dict[str, Any]] = []

                seen_keys: set[str] = set()

                for row in self.storage.search_documents(

                    self.account_id,

                    q,

                    thread_id=thread_id,

                    include_hidden=settings.archive_search_include_hidden,

                    include_archived=settings.archive_search_include_archived,

                    limit=limit,

                ):

                    key = f"{row.get('source_type')}:{row.get('source_id')}"

                    if key in seen_keys:

                        continue

                    seen_keys.add(key)

                    results.append({

                        "type": row.get("source_type"),

                        "sender_name": row.get("sender_name") or "",

                        "sender_id": row.get("sender_id") or "",

                        "text": " ".join(str(row.get("text") or "").split())[:500],

                    })

                if len(results) < limit:

                    for msg in self.storage.search_thread_messages(

                        self.account_id, thread_id, q, limit=limit

                    ).get("messages") or []:

                        mid = str(msg.get("message_id") or "")

                        key = f"message:{mid}"

                        if key in seen_keys:

                            continue

                        seen_keys.add(key)

                        results.append({

                            "type": "message",

                            "message_id": mid,

                            "sender_name": msg.get("resolved_sender_name") or msg.get("sender_name") or "",

                            "sender_id": msg.get("sender_id") or "",

                            "text": " ".join(str(msg.get("text") or "").split())[:500],

                        })

                        if len(results) >= limit:

                            break

                folded_q = self._fold_search_text(q)

                for board in self._thread_board_context(thread_id, thread_kind):

                    if folded_q in self._fold_search_text(board):

                        results.append({"type": "board", "text": board})

                return {"ok": True, "count": len(results), "results": results[:limit]}



            if name == WEAKNESS_PHOTO_TOOL_SAVE:

                target_query = str(args.get("target") or "").strip()

                weakness_note = " ".join(str(args.get("weakness_note") or "").split())[:300]

                if not target_query or not weakness_note:

                    return {"ok": False, "error": "Cần tên/ID thành viên và mô tả điểm yếu."}

                if is_sensitive_text(weakness_note):

                    return {"ok": False, "error": "Không lưu thông tin nhạy cảm làm ảnh dìm."}

                _purpose, participants = self._collect_thread_members(thread_id, thread_kind, recent_messages)

                matches = self._resolve_member_matches(target_query, participants, thread_id=thread_id, thread_kind=thread_kind)

                target_uid = str(matches[0]["user_id"]) if matches else target_query

                target_name = str(matches[0].get("display_name") or target_uid) if matches else target_query

                req_msg_id = str(args.get("message_id") or "").strip()

                candidate_msgs: list[dict[str, Any]] = []

                if req_msg_id:

                    found_msg = self.storage.get_message(self.account_id, req_msg_id)

                    if found_msg:

                        candidate_msgs.append(found_msg)

                current_msg = self.storage.get_message(self.account_id, message_id) if message_id else None

                if current_msg:

                    candidate_msgs.append(current_msg)

                    q_info = current_msg.get("quote") if isinstance(current_msg.get("quote"), dict) else None

                    q_mid = str((q_info or {}).get("messageId") or (q_info or {}).get("msgId") or "").strip()

                    if q_mid:

                        q_msg = self.storage.get_message(self.account_id, q_mid)

                        if q_msg:

                            candidate_msgs.append(q_msg)

                candidate_msgs.extend(reversed(recent_messages[-15:]))

                chosen_media: dict[str, Any] | None = None

                chosen_msg: dict[str, Any] | None = None

                for msg in candidate_msgs:

                    mid = str(msg.get("message_id") or "")

                    if not mid:

                        continue

                    for media in self.storage.list_media_for_message(self.account_id, mid):

                        mime = str(media.get("detected_mime") or media.get("declared_mime") or "").casefold()

                        if (str(media.get("kind") or "").casefold() == "image" or mime.startswith("image/")) and media.get("state") == "downloaded":

                            chosen_media = media

                            chosen_msg = msg

                            break

                    if chosen_media:

                        break

                if not chosen_media or not chosen_msg:

                    return {"ok": False, "error": "Không tìm thấy ảnh hợp lệ gần đây để lưu làm ảnh dìm."}

                mu = self.storage.get_media_understanding(self.account_id, str(chosen_media["media_id"])) or {}

                saved = self.storage.save_weakness_photo(

                    self.account_id,

                    {

                        "thread_id": thread_id,

                        "media_id": str(chosen_media["media_id"]),

                        "target_user_id": target_uid,

                        "target_name": target_name,

                        "uploader_user_id": str(chosen_msg.get("sender_id") or sender_id),

                        "uploader_name": str(chosen_msg.get("resolved_sender_name") or chosen_msg.get("sender_name") or sender_name),

                        "source_message_id": str(chosen_msg.get("message_id") or message_id),

                        "description": str(mu.get("caption") or ""),

                        "weakness_note": weakness_note,

                    },

                )

                if not self._closed:

                    self.aiMemoryChanged.emit()

                return {

                    "ok": True,

                    "saved": True,

                    "photo_id": saved["photo_id"],

                    "target_user_id": saved["target_user_id"],

                    "target_name": saved["target_name"],

                }



            if name == WEAKNESS_PHOTO_TOOL_SEND:

                if not allow_weakness_send:

                    return {"ok": False, "error": "Chế độ thử nghiệm không gửi ảnh trực tiếp ra Zalo."}

                photo_id = str(args.get("photo_id") or "").strip()

                if not photo_id:

                    return {"ok": False, "error": "Cần photo_id của ảnh dìm."}

                if len(weakness_queue) >= 1:

                    return {"ok": False, "error": "Chỉ gửi tối đa 1 ảnh dìm mỗi lượt."}

                photo = self.storage.get_weakness_photo(self.account_id, photo_id)

                if not photo or photo.get("status") != "active":

                    return {"ok": False, "error": "Không tìm thấy ảnh dìm đang hoạt động."}

                rel = str(photo.get("relative_path") or "").strip()

                if not rel or photo.get("media_state") != "downloaded":

                    return {"ok": False, "error": "Tệp ảnh dìm chưa tải về máy."}

                media_root = self.paths.media_dir.resolve()

                blob = (media_root / rel).resolve()

                try:

                    blob.relative_to(media_root)

                except ValueError:

                    return {"ok": False, "error": "Đường dẫn ảnh dìm không hợp lệ."}

                if not blob.is_file():

                    return {"ok": False, "error": "Tệp ảnh dìm không tồn tại trên đĩa."}

                weakness_queue.append(photo)

                self.storage.mark_weakness_photo_used(self.account_id, photo_id)

                return {

                    "ok": True,

                    "queued": True,

                    "photo_id": photo_id,

                    "target_name": photo.get("target_name") or photo.get("target_user_id") or "",

                }



            return {"ok": False, "error": f"Công cụ không hợp lệ: {name}"}



        return tools, execute_tool



    def _prepare_ai_context(

        self,

        thread_id: str,

        settings: AiSettings,

    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:

        if settings.context_compression_enabled:

            recent_limit = max(int(settings.context_recent_messages), 4)

        else:

            recent_limit = max(

                int(settings.history_limit) + 1 if settings.history_limit > 0 else int(settings.context_recent_messages),

                4,

            )

        recent = self.storage.list_messages(self.account_id, thread_id, limit=recent_limit)

        if not settings.context_compression_enabled:

            return recent, None

        conversation = self.storage.get_conversation(self.account_id, thread_id) or {}

        if int(conversation.get("message_count") or 0) <= int(settings.context_compression_threshold):

            return recent, None

        if not recent:

            return recent, None

        oldest_recent = recent[0]

        previous = self.storage.get_ai_context_summary(self.account_id, thread_id)

        coverage_key = (

            int(previous.get("coverage_event_at_ms") or 0),

            int(previous.get("coverage_received_at_ms") or 0),

            str(previous.get("coverage_message_id") or ""),

        ) if previous else None

        older: list[dict[str, Any]] = []

        cursor = self._message_sort_key(oldest_recent)

        while True:

            page = self.storage.list_messages(

                self.account_id,

                thread_id,

                limit=200,

                before=cursor,

            )

            if not page:

                break

            older = [*page, *older]

            next_cursor = self._message_sort_key(page[0])

            if next_cursor == cursor or (coverage_key is not None and next_cursor <= coverage_key):

                break

            cursor = next_cursor

        new_messages = [

            item for item in older

            if coverage_key is None or self._message_sort_key(item) > coverage_key

        ]

        if previous is not None and not new_messages:

            return recent, previous

        if not new_messages:

            return recent, previous

        summary, source_ids = compress_context(

            new_messages,

            previous_summary=str(previous.get("summary") or "") if previous else "",

        )

        if not summary:

            return recent, previous

        newest = max(new_messages, key=self._message_sort_key)

        event_at, received_at, message_id = self._message_sort_key(newest)

        previous_ids = previous.get("source_message_ids") if previous and isinstance(previous.get("source_message_ids"), list) else []

        source_ids = list(dict.fromkeys([*(str(item) for item in previous_ids if str(item)), *source_ids]))[:500]

        saved = self.storage.upsert_ai_context_summary(

            self.account_id,

            thread_id,

            summary,

            source_message_ids=source_ids,

            coverage_message_id=message_id,

            coverage_event_at_ms=event_at,

            coverage_received_at_ms=received_at,

        )

        return recent, saved



    def _google_search_evidence(self, query: str, settings: AiSettings) -> list[dict[str, str]]:

        if not should_search_web(query, settings):

            return []

        secrets_data = self.ai_secrets.load()

        api_key = str(secrets_data.get("googleApiKey") or "")

        cx = str(settings.google_search_cx or secrets_data.get("googleSearchCx") or "")

        if not api_key or not cx:

            return []

        try:

            results = self.ai_engine.search_google(

                api_key=api_key,

                cx=cx,

                query=query,

                limit=settings.google_search_limit,

            )

        except Exception as error:

            LOG.warning("Google Search thất bại: %s", type(error).__name__)

            return []

        return [

            {

                "source": str(item.get("url") or item.get("source") or ""),

                "content": (

                    str(item.get("content") or "").strip()

                    or f"{item.get('title') or ''}\n{item.get('snippet') or ''}".strip()

                ),

            }

            for item in results

            if str(item.get("url") or item.get("source") or "")

        ]



    def _ask_media_evidence(

        self,

        media_ids: Any,

        settings: AiSettings,

    ) -> tuple[list[dict[str, str]], list[tuple[bytes, str]]]:

        if not isinstance(media_ids, (list, tuple)):

            return [], []

        evidence: list[dict[str, str]] = []

        images: list[tuple[bytes, str]] = []

        total_bytes = 0

        deadline = time.monotonic() + 12.0

        for raw_media_id in media_ids[:MAX_IMAGE_COUNT]:

            media_id = str(raw_media_id or "").strip()

            if not media_id:

                continue

            media = self.storage.get_media(media_id) or {}

            if not media or str(media.get("account_id") or "") != self.account_id:

                continue

            while (

                media.get("state") != "downloaded"

                and media.get("state") not in {"failed", "expired", "missing", "skipped_too_large"}

                and time.monotonic() < deadline

            ):

                time.sleep(0.1)

                media = self.storage.get_media(media_id) or media

            if media.get("state") != "downloaded":

                evidence.append({

                    "source": f"media:{media_id}",

                    "locator": media_id,

                    "content": "Tệp đính kèm chưa tải xong hoặc không khả dụng; chưa thể phân tích nội dung.",

                })

                continue

            understanding = self.storage.get_media_understanding(self.account_id, media_id) or {}

            parts: list[str] = []

            caption = str(understanding.get("caption") or "").strip()

            if caption:

                parts.append(f"Caption: {caption}")

            pages = understanding.get("pages") if isinstance(understanding.get("pages"), list) else []

            for page in pages:

                if not isinstance(page, dict):

                    continue

                page_text = " ".join(str(page.get("text") or "").split()).strip()

                if page_text:

                    parts.append(f"Trang {page.get('page_number') or 1}: {page_text}")

            mime_type = str(media.get("detected_mime") or media.get("declared_mime") or "").split(";", 1)[0].strip().casefold()

            local_vision = self.ai_engine._is_local_endpoint(settings.provider, settings.base_url)

            can_use_vision = mime_type in ALLOWED_IMAGE_MIME_TYPES and (

                settings.allow_cloud_vision or local_vision

            )

            if can_use_vision and len(images) < MAX_IMAGE_COUNT:

                try:

                    media_root = self.paths.media_dir.resolve()

                    blob = (media_root / str(media.get("relative_path") or "")).resolve()

                    blob.relative_to(media_root)

                    size = blob.stat().st_size

                    if size <= 0 or size > MAX_IMAGE_BYTES or total_bytes + size > MAX_TOTAL_IMAGE_BYTES:

                        raise ValueError("Kích thước ảnh vượt giới hạn")

                    if int(media.get("size_bytes") or 0) not in {0, size}:

                        raise ValueError("Kích thước ảnh không khớp dữ liệu lưu")

                    image_bytes = blob.read_bytes()

                    if hashlib.sha256(image_bytes).hexdigest() != str(media.get("sha256") or ""):

                        raise ValueError("Checksum ảnh không khớp")

                    images.append((image_bytes, mime_type))

                    total_bytes += size

                    parts.append("Vision: ảnh được đính kèm trực tiếp để phân tích trong câu trả lời này.")

                except (OSError, ValueError) as error:

                    LOG.warning("Không thể đọc ảnh cho /ask %s: %s", media_id, type(error).__name__)

                    parts.append("Vision: không đọc được dữ liệu ảnh đã lưu; không được suy đoán nội dung ảnh.")

            elif mime_type in ALLOWED_IMAGE_MIME_TYPES:

                parts.append(

                    "Vision chưa được bật; chỉ dùng OCR/caption nếu có, không được nói là đã xem trực tiếp ảnh."

                )

            if not parts:

                status = str(understanding.get("status") or "chưa có")

                parts.append(f"Chưa có OCR/caption hoặc dữ liệu vision (trạng thái: {status}); không được bịa nội dung tệp.")

            evidence.append({

                "source": f"media:{media_id}",

                "locator": media_id,

                "content": "\n".join(parts)[:2400],

            })

        return evidence, images



    def _evaluate_important_alert(self, committed: dict[str, Any]) -> None:

        thread_id = str(committed.get("threadId") or "")

        message_id = str(committed.get("messageId") or "")

        if not thread_id or not message_id:

            return

        settings = self._effective_ai_settings(thread_id)

        if not settings.alerts_enabled:

            return

        message = self.storage.get_message(self.account_id, message_id)

        if not isinstance(message, dict) or self._is_ai_command_message(message, settings):

            return

        states = {

            str(item.get("thread_id") or ""): item

            for item in self.storage.list_conversation_states(self.account_id)

        }

        account = self.storage.get_account(self.account_id) or {}

        message["account_user_id"] = str(account.get("zalo_uid") or "")

        message["media"] = self.storage.list_media_for_message(self.account_id, message_id)

        rules = [

            {

                "kind": str(rule.get("rule_type") or ""),

                "value": rule.get("value"),

                "enabled": bool(rule.get("is_enabled")),

            }

            for rule in self.storage.list_ai_alert_rules(

                self.account_id,

                thread_id=thread_id,

                include_global=True,

                enabled_only=True,

            )

        ]

        rules.extend(

            {"kind": "keyword", "value": keyword, "enabled": True}

            for keyword in settings.alerts_keywords

            if str(keyword).strip()

        )

        candidate = evaluate_local_importance(

            message,

            rules=rules,

            muted=bool((states.get(thread_id) or {}).get("is_muted")),

        )

        if candidate is None:

            if settings.alerts_ai_classification:

                job = self.storage.enqueue_ai_job(

                    self.account_id,

                    {

                        "job_type": "alert_classification",

                        "dedupe_key": message_id,

                        "payload": {"message_id": message_id, "thread_id": thread_id},

                        "max_attempts": 5,

                    },

                )

                if job.get("enqueued"):

                    self._dispatch_pending_worker_jobs()

            return

        conversation = self.storage.get_conversation(self.account_id, thread_id) or {}

        title = str(conversation.get("name") or conversation.get("resolved_name") or thread_id)

        alert = self.storage.enqueue_ai_alert(

            self.account_id,

            {

                "message_id": message_id,

                "category": candidate.category,

                "title": title,

                "body": str(message.get("text") or "")[:500],

                "severity": "high" if candidate.score >= 0.9 else "normal",

            },

        )

        if alert.get("enqueued"):

            self.aiAlertCreated.emit(alert)



    def _on_ai_alert_created(self, alert: object) -> None:

        if self._closed or not isinstance(alert, dict):

            return

        alert_id = str(alert.get("alert_id") or "")

        if alert_id:

            self.storage.mark_ai_alert_delivered(self.account_id, alert_id)

        title = str(alert.get("title") or "Cảnh báo quan trọng")

        body = str(alert.get("body") or "")

        self.window.show_toast(f"{title}: {body}"[:240], "warning")

        settings = self._effective_ai_settings(str(alert.get("thread_id") or ""))

        thread_id = str(alert.get("thread_id") or "")

        now_ms = time.time_ns() // 1_000_000

        last_ms = self._ai_alert_last_notification.get(thread_id, 0)

        cooling_down = settings.alerts_cooldown_seconds > 0 and now_ms - last_ms < settings.alerts_cooldown_seconds * 1000

        if (

            settings.alerts_windows_notifications

            and self.chat_view.current_thread != thread_id

            and not cooling_down

            and not is_quiet_hour(now_ms, settings.alerts_quiet_hours)

        ):

            self.window.show_windows_notification(title, body[:240])

            self._ai_alert_last_notification[thread_id] = now_ms



    def _on_ai_memory_changed(self) -> None:

        if self._closed:

            return

        self._ai_page_reload_pending = True

        self._ai_page_reload_scope = self.window.ai_page.current_scope()

        if self.window.ai_page.isVisible() and not self._ai_page_reload_timer.isActive():

            self._ai_page_reload_timer.start()



    def _on_main_page_changed(self, index: int) -> None:

        if index == 4 and self._ai_page_reload_pending and not self._closed:

            self._ai_page_reload_timer.start()



    def _flush_ai_memory_views(self) -> None:

        if self._closed or not self._ai_page_reload_pending or not self.window.ai_page.isVisible():

            return

        thread_id = self._ai_page_reload_scope

        self._ai_page_reload_pending = False

        self._refresh_ai_memory_views(thread_id)



    def _refresh_ai_memory_views(self, thread_id: str) -> None:

        self.window.ai_page.set_memory_items(self._memory_items_for_page(thread_id))

        self.window.ai_page.set_member_profiles(

            self.storage.list_ai_member_profiles(self.account_id, limit=200)

        )

        self.window.ai_page.set_weakness_photos(

            self.storage.list_weakness_photos(self.account_id, status="active", limit=200)

        )

        self.window.ai_page.set_context_summary(

            self.storage.get_ai_context_summary(self.account_id, thread_id) if thread_id else None

        )

        self.window.ai_page.set_alert_items(

            self.storage.list_ai_alerts(

                self.account_id,

                thread_id=thread_id or None,

                include_dismissed=False,

                limit=200,

            )

        )



    def _on_ai_search_finished(self, meta: object, results: object, error: str) -> None:

        if self._closed:

            return

        result_list = list(results) if isinstance(results, list) else []

        self.window.ai_page.set_search_results(result_list)

        if error:

            self.window.ai_page.set_search_status(error)

            self.window.ai_page.set_search_answer(error)

            return

        if isinstance(meta, dict) and meta.get("rebuild"):

            self.window.ai_page.set_search_status("Đã cập nhật index tìm kiếm.")

            return

        if isinstance(meta, dict) and meta.get("media_job"):

            total = len(self.storage.downloaded_media_for_verify())

            completed = sum(

                1

                for item in self.storage.list_media_understanding(self.account_id, limit=1000)

                if item.get("status") == "completed"

            )

            progress = int(completed * 100 / total) if total else 0

            self.window.ai_page.search_panel.set_progress(progress)

            self.window.ai_page.set_search_status("Đã xử lý xong một tệp; kết quả đã vào index.")

            return

        if isinstance(meta, dict) and meta.get("fallback"):

            self.window.ai_page.set_search_status("AI chưa khả dụng; đang hiển thị kết quả tìm nhanh.")

        if isinstance(meta, dict) and meta.get("answer"):

            self.window.ai_page.set_search_answer(str(meta.get("answer") or ""))

            return

        if not result_list:

            self.window.ai_page.set_search_answer("Không tìm thấy nguồn phù hợp trong kho lưu trữ.")

        elif not (isinstance(meta, dict) and meta.get("ask_ai")):

            self.window.ai_page.set_search_answer(f"Tìm thấy {len(result_list)} nguồn phù hợp.")



    def _schedule_media_counts(self) -> None:

        if not self._closed:

            self._counts_timer.start()



    def _on_theme_changed(self, theme: str) -> None:

        self.config["theme"] = theme

        self._save_config()



    def _on_read_state_changed(self) -> None:

        if self._closed:

            return

        self._refresh_account_ui()

        self.chat_view.refresh()



    def _schedule_refresh(self) -> None:

        self._refresh_timer.start()



    def _refresh_media_counts(self, initial: bool = False) -> None:

        if self._closed:

            return

        self.window.settings_page.set_counts(self.storage.media_counts(self.account_id))

        self._compute_disk_usage_async(force_scan=initial)



    def _refresh_views(self) -> None:

        if self._closed:

            return

        self.chat_view.refresh()

        self._refresh_account_ui()



    def _refresh_account_ui(self) -> None:

        if self._closed:

            return

        account = self.storage.get_account(self.account_id) or {}

        has_session = self.paths.session_file(self.account_id).exists()

        summary = self.storage.archive_summary(self.account_id)

        avatar_rel = str(account.get("avatar_path") or "")

        avatar_file = (self.paths.media_dir / avatar_rel) if avatar_rel else None

        self.window.connection_page.set_account_info(account, has_session, summary, avatar_path=avatar_file)

        self.window.set_account_name(

            str(account.get("display_name") or ""),

            str(account.get("zalo_uid") or ""),

            avatar_path=avatar_file,

        )

        self.window.set_badge_counts(summary["messages"], summary["recalled"], self.storage.unread_count(self.account_id))

        self.window.connection_page.set_accounts(self._account_rows(), self.account_id)



    def _account_rows(self) -> list[dict[str, Any]]:

        rows: list[dict[str, Any]] = []

        for account in self.storage.list_accounts():

            account_id = str(account.get("account_id") or "")

            if not account_id:

                continue

            rows.append(

                {

                    "account_id": account_id,

                    "display_name": str(account.get("display_name") or ""),

                    "zalo_uid": str(account.get("zalo_uid") or ""),

                    "state": str(account.get("state") or ""),

                    "has_session": self.paths.session_file(account_id).exists(),

                }

            )

        return rows



    def _build_chat_view(self) -> ChatView:
        return ChatView(
            self.paths,
            self.storage,
            self.account_id,
            sticker_service=self.sticker_service,
            suppress_initial_selection=True,
        )



    def _wire_chat_view(self) -> None:

        view = self.chat_view

        view.openMedia.connect(self.open_media)

        view.openFolder.connect(self.open_media_folder)

        view.saveMedia.connect(self.save_media)

        view.exportConversationRequested.connect(self.export_conversation)

        view.retryMedia.connect(self.retry_one_media)

        view.sendMessage.connect(self.send_message)

        view.stickerSearchRequested.connect(self.search_stickers)

        view.stickerCategoryRequested.connect(lambda cate_id: self.search_stickers("", cate_id))

        view.stickerDiscoveryRequested.connect(self.discover_stickers)

        view.stickerImportRequested.connect(self._on_chat_sticker_import)

        view.readStateChanged.connect(self._on_read_state_changed)

        view.reactRequested.connect(self._on_react_requested)

        view.undoRequested.connect(self._on_undo_requested)

        view.deleteRequested.connect(self._on_delete_requested)

        view.forwardRequested.connect(self._on_forward_requested)

        view.conversationActionRequested.connect(self._on_conversation_action_requested)

        view.typingPingRequested.connect(self._on_typing_ping)

        view.seenPingRequested.connect(self._on_seen_ping)

        view.aiToggleRequested.connect(self._on_thread_ai_toggled)

        view.aiSettingsRequested.connect(self._on_ai_settings_requested)

        view.aiStreamStopRequested.connect(self.stop_ai_stream)

        self.aiStreamStarted.connect(view.begin_ai_stream)

        self.aiStreamDelta.connect(view.append_ai_stream)

        self.aiStreamFinished.connect(view.end_ai_stream)

        self.aiToolStatus.connect(view.set_ai_tool_status)

        view.backfillRequested.connect(self.start_backfill)

        view.boardRequested.connect(self.request_board)

        view.membersRequested.connect(self.request_group_members)

        view.set_ai_commands_hint(format_commands(self.ai_settings.commands))



    def _on_window_activated(self) -> None:

        self.chat_view.on_view_focused()



    def _dispose_chat_view(self, view: ChatView | None) -> None:

        if view is None:

            return

        try:

            view.blockSignals(True)

            view.close()

        except Exception:

            LOG.debug("Không đóng được giao diện hội thoại cũ.", exc_info=True)

        view.setParent(None)

        view.deleteLater()



    def _reset_account_runtime_state(self) -> None:

        self._board_refresh_timer.stop()

        self._board_requests.clear()

        self._board_pending_thread = None

        self._member_refresh_timer.stop()

        self._member_requests.clear()

        self._member_request_started_at.clear()

        self._member_last_fetched_at.clear()

        self._member_fallback_attempted.clear()

        self._member_profile_requests.clear()

        self._member_profile_attempted.clear()

        self._member_pending_thread = None

        self._conversation_state_timer.stop()

        self._conversation_state_request = None

        self._typing_last_sent.clear()

        self._seen_last_sent.clear()

        self._sticker_catalog_request = None

        self._sticker_discovery_request = None

        self._sticker_discovery_keyword = ""

        self._sticker_discovery_snapshot = {}

        self._pending_outbound.clear()

        self._pending_ai_outbound.clear()

        self._ai_outbound_threads.clear()

        self._ai_jobs_in_flight.clear()

        self._ai_answered_msg_ids.clear()

        self._ai_cooldowns.clear()

        self._ai_active_counts.clear()

        self._ai_stream_cancelled.clear()

        self._ai_stream_pending.clear()

        self._ai_stream_last_emit.clear()

        self._ai_alert_last_notification.clear()



    def switch_account(self, account_id: str, *, auto_connect: bool = True) -> bool:

        if self._closed:

            return False

        target_id = str(account_id or "").strip()

        if not target_id or target_id == self.account_id:

            return False

        account = self.storage.get_account(target_id)

        if account is None:

            self.window.show_toast("Không tìm thấy tài khoản này trong dữ liệu cục bộ.", "error")

            return False

        connection = self.window.connection_page

        connected = bool(self.supervisor and self.supervisor.is_connected())

        busy = self._capture_state.get("state") in {

            "starting",

            "restoring",

            "connecting",

            "authenticating",

            "qr_pending",

            "qr_wait",

            "qr_scanned",

            "reconnecting",

        }

        if connected or busy:

            answer = QMessageBox.question(

                self.window,

                "Chuyển tài khoản Zalo",

                "Chuyển tài khoản sẽ ngắt phiên đang kết nối. Tin nhắn và tệp đã lưu của tài khoản hiện tại vẫn được giữ nguyên.\n\nTiếp tục?",

                QMessageBox.Yes | QMessageBox.No,

                QMessageBox.No,

            )

            if answer != QMessageBox.Yes:

                return False

        self._interrupt_backfill("Đã chuyển tài khoản khi đang tải lịch sử.")

        if self.supervisor:

            self.supervisor.stop()

            self.supervisor.deleteLater()

            self.supervisor = None

        self._reset_account_runtime_state()

        previous_view = self.chat_view

        self.account_id = target_id

        self.storage.ensure_account(target_id)

        self.config["active_account_id"] = target_id

        self._save_config()

        self.remote.set_account(target_id)

        self._capture_state = {"state": "stopped", "message": "Chưa kết nối"}

        self.remote.set_capture_state("stopped", "Chưa kết nối")

        new_view = self._build_chat_view()
        new_view._suppress_initial_selection = True

        self.window.replace_chat_view(new_view)

        self.chat_view = new_view

        self._wire_chat_view()

        self._dispose_chat_view(previous_view)

        name = str(account.get("display_name") or account.get("zalo_uid") or "").strip()

        message = f"Đã chuyển sang {name}" if name else "Đã chuyển sang tài khoản mới"

        self.window.set_status("stopped", message)

        connection.set_status("stopped", message)

        self.window.ai_page.set_scope("")

        self.window.ai_page.set_conversation_options(self.storage.list_conversations(self.account_id))

        self._reload_ai_page()

        self.chat_view.refresh()

        self._refresh_account_ui()

        self.window.show_toast(f"{message}.", "info")

        if auto_connect and self.paths.session_file(target_id).exists():

            self.connect_zalo()

        return True



    def add_account(self) -> None:

        if self._closed:

            return

        account_id = str(uuid.uuid4())

        self.storage.ensure_account(account_id)

        if not self.switch_account(account_id, auto_connect=False):

            self.face_identity.delete_account_data(account_id)
            self.storage.delete_account(account_id)

            return

        self.window.connection_page.set_status("needs_qr", "Quét mã QR để đăng nhập tài khoản Zalo mới")

        self.retry_qr()



    def _compute_disk_usage_async(self, force_scan: bool = False) -> None:

        if self._disk_usage_running or self._closed:

            return

        self._disk_usage_running = True

        requested_at = time.monotonic()



        def worker() -> None:

            total = self._last_disk_usage_total



            def add_file_size(path: Path) -> None:

                nonlocal total

                try:

                    total += path.stat().st_size

                except OSError:

                    pass



            def scan_disk() -> None:

                nonlocal total

                total = 0

                for base in (self.paths.blobs_dir, self.paths.stickers_blobs_dir, self.paths.archive_dir):

                    if not base.exists():

                        continue

                    for root, _dirs, files in os.walk(base):

                        for name in files:

                            add_file_size(Path(root) / name)

                add_file_size(self.paths.database)

                add_file_size(Path(str(self.paths.database) + "-wal"))



            scan_due = self._last_disk_scan_at == 0.0 or requested_at - self._last_disk_scan_at >= 60.0

            downloaded_bytes = getattr(self.storage, "total_downloaded_media_bytes", None)

            if force_scan and scan_due:

                scan_disk()

                self._last_disk_scan_at = requested_at

            elif callable(downloaded_bytes):

                try:

                    total = int(downloaded_bytes() or 0)

                    total += int(self.storage.total_custom_sticker_bytes(self.account_id) or 0)

                    add_file_size(self.paths.database)

                    add_file_size(Path(str(self.paths.database) + "-wal"))

                except Exception:

                    if scan_due:

                        scan_disk()

                        self._last_disk_scan_at = requested_at

            elif scan_due:

                # Compatibility until Storage exposes total_downloaded_media_bytes().

                scan_disk()

                self._last_disk_scan_at = requested_at



            self._last_disk_usage_total = total

            self._disk_usage_running = False

            if not self._closed:

                self.diskUsageComputed.emit(total)



        threading.Thread(target=worker, name="notistalker-disk-usage", daemon=True).start()



    def _on_media_updated(self, media_id: str, state: str) -> None:

        if self._closed:

            return

        self.chat_view.update_media_item(media_id)

        self._counts_timer.start()

        if state == "downloaded":

            self._enqueue_media_understanding(media_id)
            self._enqueue_face_analysis(media_id)

    def _enqueue_face_analysis(self, media_id: str) -> None:
        if not self.ai_settings.face_enabled:
            return
        media = self.storage.get_media(media_id)
        if not media or media.get("account_id") != self.account_id or str(media.get("kind") or "") not in {"image", "photo"}:
            return
        message = self.storage.get_message(self.account_id, str(media.get("message_id") or ""))
        if not message or message.get("is_self") or str(message.get("origin") or "live") != "live":
            return
        relative_path = str(media.get("relative_path") or "")
        if not relative_path:
            return
        blob = (self.paths.media_dir / relative_path).resolve()
        try:
            blob.relative_to(self.paths.media_dir.resolve())
            if not blob.is_file():
                return
            image_bytes = blob.read_bytes()
            source = {**message, "event_at_ms": message.get("server_ts_ms") or message.get("received_at_ms") or 0}
            self.face_identity.process_media(self.account_id, media_id, image_bytes, source, wait=False)
        except (OSError, ValueError, RuntimeError) as error:
            LOG.warning("Không thể xếp ảnh %s vào Face AI: %s", media_id, error)

    def _on_avatar_updated(self, _url: str) -> None:

        if self._closed:

            return

        self.chat_view.refresh_member_avatars()

        self._schedule_refresh()



    def _capture_provider(self) -> tuple[int | None, int | None]:

        account = self.storage.get_account(self.account_id) or {}

        return account.get("capture_started_at_ms"), account.get("last_disconnected_at_ms")



    def _ensure_supervisor(self) -> SidecarSupervisor:

        if self.supervisor is None:

            self.supervisor = SidecarSupervisor(

                self.paths,

                self.account_id,

                self.secrets.key("sidecar-ipc"),

                self.secrets.key("sidecar-spool"),

                self._capture_provider,

                self.window,

            )

            self.supervisor.status.connect(self._on_status)

            self.supervisor.qr.connect(self.window.connection_page.set_qr)

            self.supervisor.sessionRequested.connect(self._on_session_requested)

            self.supervisor.accountReady.connect(self._on_account_ready)

            self.supervisor.eventReceived.connect(self._on_event)

            self.supervisor.metadataUpdated.connect(self._on_metadata_updated)

            self.supervisor.fatal.connect(self._on_fatal)

            self.supervisor.commandResult.connect(self._on_command_result)

            self.supervisor.backfillProgress.connect(self._on_backfill_progress)

            self.supervisor.boardSnapshot.connect(self._on_board_snapshot)

            self.supervisor.boardEvent.connect(self._on_board_event)

            self.supervisor.conversationState.connect(self._on_conversation_state)

            self.supervisor.groupMembers.connect(self._on_group_members)

            self.supervisor.connectionClosed.connect(self._on_connection_closed)

            self.supervisor.stickerCatalog.connect(self._on_sticker_catalog)

            self.supervisor.stickerDiscovery.connect(self._on_sticker_discovery)

        return self.supervisor



    def connect_zalo(self) -> None:

        account = self.storage.get_account(self.account_id) or {}

        try:

            session = self.session_store.load(self.account_id)

        except Exception as error:

            LOG.warning("Không thể giải mã phiên Zalo: %s", type(error).__name__)

            session = None

        supervisor = self._ensure_supervisor()

        supervisor.expected_uid = account.get("zalo_uid")

        supervisor.start(session, account.get("zalo_uid"))



    def disconnect_zalo(self) -> None:

        self._interrupt_backfill("Đã ngắt kết nối khi đang tải lịch sử.")

        if self.supervisor:

            self.supervisor.stop()

        else:

            self._on_status("stopped", "Đã ngắt kết nối.")



    def cancel_qr(self) -> None:

        if self.supervisor and self.supervisor.is_connected():

            self.supervisor.cancel_qr()

        elif self.supervisor:

            self.supervisor.stop()



    def retry_qr(self) -> None:

        if self.supervisor and self.supervisor.is_connected():

            self.supervisor.start_qr()

        else:

            account = self.storage.get_account(self.account_id) or {}

            supervisor = self._ensure_supervisor()

            supervisor.expected_uid = account.get("zalo_uid")

            supervisor.start(None, account.get("zalo_uid"))



    def logout(self) -> None:

        answer = QMessageBox.question(

            self.window,

            "Xóa phiên Zalo",

            "Xóa phiên đăng nhập trên máy này? Tin nhắn và tệp đã lưu sẽ không bị xóa.",

            QMessageBox.Yes | QMessageBox.No,

            QMessageBox.No,

        )

        if answer != QMessageBox.Yes:

            return

        self._interrupt_backfill("Đã ngắt kết nối khi đang tải lịch sử.")

        if self.supervisor:

            self.supervisor.stop()

            self.supervisor = None

        self.session_store.delete(self.account_id)

        self.storage.set_account_state(self.account_id, "logged_out")

        self.window.connection_page.set_status("stopped", "Đã xóa phiên trên máy")

        self.window.set_status("stopped", "Đã xóa phiên trên máy")

        self._refresh_account_ui()

        self.window.show_toast("Đã xóa phiên đăng nhập trên máy.", "info")



    def _on_status(self, state: str, message: str) -> None:

        if self._closed:

            return

        if (

            self.supervisor is not None

            and getattr(self.supervisor, "_intentional_stop", False)

            and state not in {"stopped", "logged_out", "needs_qr", "fatal"}

        ):

            return

        self._capture_state = {"state": state, "message": message}

        self.remote.set_capture_state(state, message)

        if state == "reconnecting":

            self.storage.mark_disconnected(self.account_id)

        elif state in {"online", "listening"}:

            self.storage.set_account_state(self.account_id, "online")

        elif state in {"needs_qr", "fatal"}:

            self.storage.set_account_state(self.account_id, state)

        display = STATE_MESSAGES.get(state, message or state)

        self.window.set_status(state, display)

        self.window.connection_page.set_status(state, display)

        self._refresh_account_ui()



    def _on_session_requested(self, request_id: str, session: Any) -> None:

        if session is None:

            self._on_fatal("invalid_session", "Sidecar gửi phiên đăng nhập không hợp lệ.")

            return

        try:

            self.session_store.save(self.account_id, session)

            if self.supervisor:

                self.supervisor.update_session(session)

                self.supervisor.session_saved(request_id)

            self._refresh_account_ui()

        except Exception as error:

            LOG.error("Không thể lưu phiên Zalo: %s", type(error).__name__)

            self._on_fatal("session_save_failed", "Không thể mã hóa và lưu phiên Zalo.")



    def _on_account_ready(self, request_id: str, zalo_uid: str, display_name: str) -> None:

        if not zalo_uid:

            self._on_fatal("missing_account_uid", "Không xác định được tài khoản Zalo.")

            return

        account = self.storage.get_account(self.account_id) or {}

        if account.get("zalo_uid") and account["zalo_uid"] != zalo_uid:

            self._on_fatal("account_mismatch", "Tài khoản Zalo không khớp với dữ liệu đã lưu.")

            if self.supervisor:

                self.supervisor.stop()

            return

        duplicate_id = next(

            (

                str(row["account_id"])

                for row in self.storage.list_accounts()

                if str(row["account_id"]) != self.account_id

                and str(row.get("zalo_uid") or "") == zalo_uid

            ),

            "",

        )

        if duplicate_id:

            self._merge_duplicate_account(duplicate_id, zalo_uid, display_name)

            return

        self.storage.set_zalo_identity(self.account_id, zalo_uid, display_name)

        if not account.get("capture_started_at_ms"):

            self.storage.begin_capture(self.account_id, time.time_ns() // 1_000_000)

        if self.supervisor:

            self.supervisor.on_account_ready(request_id, zalo_uid, display_name)

        self.request_conversation_state()

        self._refresh_account_ui()



    def _merge_duplicate_account(self, existing_id: str, zalo_uid: str, display_name: str) -> None:

        """Fold a freshly scanned login into the account row that already holds this Zalo UID."""

        placeholder_id = self.account_id

        session = self.supervisor.session if self.supervisor else None

        if session is not None:

            try:

                self.session_store.save(existing_id, session)

            except Exception as error:

                LOG.error("Không thể lưu phiên Zalo cho tài khoản đã có: %s", type(error).__name__)

                self._on_fatal("session_save_failed", "Không thể mã hóa và lưu phiên Zalo.")

                return

        if self.supervisor:

            self.supervisor.stop()

            self.supervisor.deleteLater()

            self.supervisor = None

        self.storage.set_zalo_identity(existing_id, zalo_uid, display_name)

        existing = self.storage.get_account(existing_id) or {}

        if not existing.get("capture_started_at_ms"):

            self.storage.begin_capture(existing_id, time.time_ns() // 1_000_000)

        self.session_store.delete(placeholder_id)

        self.face_identity.delete_account_data(placeholder_id)
        self.storage.delete_account(placeholder_id)

        self.window.show_toast(

            "Tài khoản Zalo này đã có trong dữ liệu cục bộ; phiên mới đã được gộp vào tài khoản đó.",

            "info",

        )

        self.switch_account(existing_id, auto_connect=True)



    def start_backfill(self, thread_id: str, mode: str) -> None:

        if self._closed:

            return

        thread_id = str(thread_id or "").strip()

        mode = str(mode or "").strip().lower()

        if not thread_id or mode not in {"cloud", "phone"}:

            self.window.show_toast("Yêu cầu tải lịch sử không hợp lệ.", "warning")

            return

        if not self.supervisor or not self.supervisor.is_connected():

            self.window.show_toast("Hãy kết nối Zalo trước khi tải lịch sử.", "warning")

            return

        with self._backfill_lock:

            if self._backfill_job is not None:

                self.window.show_toast("Một yêu cầu tải lịch sử đang chạy; hãy chờ hoàn tất.", "info")

                return

        conversation = self.storage.get_conversation(self.account_id, thread_id)

        if not isinstance(conversation, dict):

            self.window.show_toast("Hội thoại này không còn trong archive.", "error")

            return

        thread_kind = "group" if conversation.get("kind") == "group" else "user"

        if (mode == "cloud") != (thread_kind == "group"):

            self.window.show_toast("Chế độ tải lịch sử không phù hợp với loại hội thoại.", "warning")

            return

        request_id = str(uuid.uuid4())

        job = {

            "threadId": thread_id,

            "requestId": request_id,

            "expected": None,

            "submitted": 0,

            "committed": 0,

            "inserted": 0,

            "fetchDone": False,

            "error": None,

            "mode": mode,

        }

        with self._backfill_lock:

            if self._backfill_job is not None:

                self.window.show_toast("Một yêu cầu tải lịch sử đang chạy; hãy chờ hoàn tất.", "info")

                return

            self._backfill_job = job

        self.chat_view.set_backfill_state(thread_id, mode, True, "Đang bắt đầu tải lịch sử…")

        QTimer.singleShot(BACKFILL_TIMEOUT_MS, lambda rid=request_id: self._expire_backfill(rid))

        try:

            self.supervisor.backfill_messages(

                {

                    "threadId": thread_id,

                    "threadKind": thread_kind,

                    "mode": mode,

                    "maxMessages": BACKFILL_MAX_MESSAGES,

                },

                requestId=request_id,

            )

        except Exception as error:

            LOG.warning("Không gửi được yêu cầu tải lịch sử: %s", type(error).__name__)

            self._fail_backfill(request_id, "Không gửi được yêu cầu tải lịch sử.")



    def _record_backfill_submission(self, event: dict[str, Any]) -> None:

        if event.get("origin") != "backfill" or str(event.get("accountId") or "") != self.account_id:

            return

        request_id = str(event.get("backfillRequestId") or "")

        thread_id = str((event.get("normalized") or {}).get("threadId") or "")

        with self._backfill_lock:

            job = self._backfill_job

            if (

                job is not None

                and job["requestId"] == request_id

                and (not thread_id or job["threadId"] == thread_id)

            ):

                job["submitted"] += 1



    def _on_backfill_progress(self, payload: object) -> None:

        if self._closed or not isinstance(payload, dict):

            return

        request_id = str(payload.get("requestId") or "")

        thread_id = str(payload.get("threadId") or "")

        mode = str(payload.get("mode") or "")

        with self._backfill_lock:

            job = self._backfill_job

            if (

                job is None

                or job["requestId"] != request_id

                or job["threadId"] != thread_id

                or job["mode"] != mode

            ):

                return

            raw_expected = payload.get("expected")

            if raw_expected is not None:

                try:

                    expected = int(raw_expected)

                except (TypeError, ValueError):

                    expected = -1

                if expected >= 0:

                    job["expected"] = expected

            snapshot = dict(job)

        try:

            fetched = max(0, int(payload.get("fetched") or 0))

        except (TypeError, ValueError):

            fetched = 0

        expected = snapshot["expected"]

        if payload.get("phase") == "fetch_complete" or (expected is not None and fetched >= expected):

            total = expected if expected is not None else snapshot["submitted"]

            status = f"Đang lưu {snapshot['committed']}/{total} tin nhắn…" if total else "Đang chờ ghi tin nhắn…"

        elif expected is not None:

            status = f"Đang tải {fetched}/{expected} tin nhắn…"

        else:

            status = f"Đang tải {fetched} tin nhắn…"

        self.chat_view.set_backfill_state(thread_id, mode, True, status)

        self._maybe_finish_backfill(request_id)



    def _on_backfill_archive_committed(self, result: object) -> None:

        if self._closed or not isinstance(result, dict) or result.get("origin") != "backfill":

            return

        request_id = str(result.get("backfillRequestId") or "")

        with self._backfill_lock:

            job = self._backfill_job

            if job is None or job["requestId"] != request_id:

                return

            job["committed"] += 1

            if result.get("inserted"):

                job["inserted"] += 1

            snapshot = dict(job)

        total = snapshot["expected"] if snapshot["expected"] is not None else snapshot["submitted"]

        status = f"Đang lưu {snapshot['committed']}/{total} tin nhắn…" if total else "Đang lưu tin nhắn…"

        self.chat_view.set_backfill_state(snapshot["threadId"], snapshot["mode"], True, status)

        self._maybe_finish_backfill(request_id)



    def _maybe_finish_backfill(self, request_id: str) -> None:

        with self._backfill_lock:

            job = self._backfill_job

            if job is None or job["requestId"] != request_id:

                return

            completed = (

                job["fetchDone"]

                and job["expected"] is not None

                and job["submitted"] >= job["expected"]

                and job["committed"] >= job["submitted"]

            )

            failed_and_drained = bool(job["error"]) and job["committed"] >= job["submitted"]

            if not completed and not failed_and_drained:

                return

            snapshot = dict(job)

            self._backfill_job = None

        if self._closed:

            return

        inserted = snapshot["inserted"]

        if snapshot["error"]:

            if inserted:

                message = (

                    f"Đã lưu {inserted} tin nhắn mới "

                    f"({snapshot['committed']}/{snapshot['submitted']} sự kiện). {snapshot['error']}"

                )

            else:

                message = f"Chưa có tin nhắn mới được lưu. {snapshot['error']}"

            self.chat_view.set_backfill_state(

                snapshot["threadId"], snapshot["mode"], False, message, error=True

            )

        else:

            message = (

                f"Đã tải lịch sử: {inserted} tin nhắn mới."

                if inserted

                else "Đã kiểm tra lịch sử; không có tin nhắn mới."

            )

            self.chat_view.set_backfill_state(snapshot["threadId"], snapshot["mode"], False, message)

        is_current = self.chat_view.current_thread == snapshot["threadId"]

        self.chat_view.refresh(refresh_messages=False)

        if is_current:

            self.chat_view.refresh_messages(force_rebuild=True)

        self._refresh_account_ui()



    def _fail_backfill(self, request_id: str, error: str) -> None:

        with self._backfill_lock:

            job = self._backfill_job

            if job is None or job["requestId"] != request_id:

                return

            job["error"] = str(error or "Tải lịch sử chưa hoàn tất.")

            snapshot = dict(job)

        if self._closed:

            return

        if snapshot["committed"] < snapshot["submitted"]:

            self.chat_view.set_backfill_state(

                snapshot["threadId"],

                snapshot["mode"],

                True,

                f"Đang lưu phần đã tải {snapshot['committed']}/{snapshot['submitted']}…",

                error=True,

            )

        self._maybe_finish_backfill(request_id)



    def _interrupt_backfill(self, message: str) -> None:

        with self._backfill_lock:

            job = self._backfill_job

            request_id = str(job["requestId"]) if job is not None else ""

        if request_id:

            self._fail_backfill(request_id, message)



    def _expire_backfill(self, request_id: str) -> None:

        self._fail_backfill(request_id, "Tải lịch sử quá lâu không có phản hồi.")



    def _on_connection_closed(self, _generation: int) -> None:

        self._interrupt_backfill("Mất kết nối khi đang tải lịch sử.")

        self._conversation_state_request = None

        self._sticker_catalog_request = None

        self._sticker_discovery_request = None

        self._member_requests.clear()

        self._member_request_started_at.clear()

        self._member_fallback_attempted.clear()

        self._member_profile_requests.clear()

        self._member_profile_attempted.clear()

        self._member_pending_thread = None

        self._member_refresh_timer.stop()

        self._board_requests.clear()

        self._board_pending_thread = None

        self._board_refresh_timer.stop()

        if self.chat_view.member_panel.isVisible():

            self.chat_view.set_group_members_error(self.chat_view.current_thread or "", "Mất kết nối Zalo. Danh sách đã lưu vẫn được giữ.")

        if self.chat_view.board_panel.isVisible():

            self.chat_view.set_board_error(self.chat_view.current_thread or "", "Mất kết nối Zalo. Board đã lưu vẫn được giữ.")

        self._zalo_import_catalog_request = None

        self._zalo_import_discovery_request = None

        self.chat_view.set_sticker_discovery_error("Mất kết nối Zalo khi đang tải sticker và GIF.")

        self.chat_view.set_sticker_catalog_error("Mất kết nối Zalo khi đang tải sticker.")



    def _on_event(self, event: dict[str, Any]) -> None:

        if self._closed:

            return

        try:

            self.archive_service.submit(event)

        except Exception as error:

            LOG.error("Sự kiện Zalo không hợp lệ: %s", type(error).__name__)

            self._on_fatal("invalid_event", "Nhận được sự kiện Zalo không hợp lệ.")

            return

        self._record_backfill_submission(event)



    def request_conversation_state(self) -> None:

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            return

        if self._conversation_state_request is not None:

            return

        self._conversation_state_request = self.supervisor.get_conversation_state()

        if not self._conversation_state_timer.isActive():

            self._conversation_state_timer.start()



    def _on_conversation_state(self, request_id: str, snapshot: object) -> None:

        if request_id != self._conversation_state_request:

            return

        self._conversation_state_request = None

        if not isinstance(snapshot, dict):

            return

        try:

            self.storage.apply_conversation_state(self.account_id, snapshot)

        except Exception as error:

            LOG.warning("Không thể lưu trạng thái hội thoại: %s", type(error).__name__)

            return

        self.chat_view.refresh()



    # ------------------------------------------------------------------
    # Zalo interactions: reactions, undo, forward, typing, seen, flags
    # ------------------------------------------------------------------

    def _interaction_ready(self, show_error: bool = True) -> bool:
        if self._closed or not self.supervisor or not self.supervisor.is_connected():
            if show_error:
                self.window.show_toast("Hãy kết nối Zalo trước.", "warning")
            return False
        return True

    @staticmethod
    def _interaction_fields(payload: dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(payload.get("threadId") or ""),
            str(payload.get("threadKind") or ""),
            str(payload.get("messageId") or ""),
            str(payload.get("cliMsgId") or ""),
        )

    def _on_react_requested(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict) or not self._interaction_ready():
            return
        thread_id, thread_kind, message_id, cli_msg_id = self._interaction_fields(payload)
        if not message_id:
            return
        self.supervisor.react_message(
            thread_id,
            thread_kind,
            message_id,
            cli_msg_id or None,
            icon=str(payload.get("icon") or ""),
            remove=bool(payload.get("remove")),
        )

    def _on_undo_requested(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict) or not self._interaction_ready():
            return
        thread_id, thread_kind, message_id, cli_msg_id = self._interaction_fields(payload)
        if not message_id:
            return
        self.supervisor.undo_message(thread_id, thread_kind, message_id, cli_msg_id or None)

    def _on_delete_requested(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict) or not self._interaction_ready():
            return
        thread_id, thread_kind, message_id, cli_msg_id = self._interaction_fields(payload)
        if not message_id:
            return
        self.supervisor.delete_message(
            thread_id,
            thread_kind,
            message_id,
            cli_msg_id or None,
            str(payload.get("senderId") or "") or None,
        )

    def _on_forward_requested(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict) or not self._interaction_ready():
            return
        targets = [dict(item) for item in payload.get("targets") or [] if isinstance(item, dict)]
        if not targets:
            return
        self.supervisor.forward_message(
            targets,
            str(payload.get("messageId") or "") or None,
            str(payload.get("cliMsgId") or "") or None,
            str(payload.get("text") or ""),
            int(payload.get("ts") or 0) or None,
        )
        self.window.show_toast("Đang chuyển tiếp tin nhắn…", "info")

    def _on_conversation_action_requested(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        thread_id = str(payload.get("threadId") or "")
        thread_kind = str(payload.get("threadKind") or "")
        action = str(payload.get("action") or "")
        value = bool(payload.get("value"))
        if not thread_id or not self._interaction_ready(show_error=False):
            return
        if action == "pin":
            self.supervisor.pin_conversation(thread_id, thread_kind, value)
        elif action == "mute":
            self.supervisor.mute_conversation(thread_id, thread_kind, value, duration=-1 if value else None)
        elif action == "archive":
            self.supervisor.archive_conversation(thread_id, thread_kind, value)
        elif action == "unread":
            self.supervisor.mark_unread(thread_id, thread_kind, value)
            return
        elif action == "labels":
            label_ids = [str(item) for item in payload.get("labelIds") or []]
            self.supervisor.update_conversation_labels(thread_id, thread_kind, label_ids)
            self.request_conversation_state()
            self.window.show_toast("Đang cập nhật nhãn hội thoại…", "info")
            return
        elif action == "delete":
            self._delete_remote_conversation(thread_id, thread_kind)
            return
        else:
            return
        self.request_conversation_state()
        labels = {"pin": "Ghim", "mute": "Tắt thông báo", "archive": "Lưu trữ"}
        state_text = "bật" if value else "tắt"
        self.window.show_toast(f"Đã {state_text} {labels.get(action, action)} cho hội thoại.", "success")

    def _delete_remote_conversation(self, thread_id: str, thread_kind: str) -> None:
        try:
            messages = self.storage.list_messages(self.account_id, thread_id, limit=1)
        except Exception:
            messages = []
        if not messages:
            self.window.show_toast("Không tìm thấy tin nhắn cuối để xóa hội thoại.", "warning")
            return
        last = messages[-1]
        last_message = {
            "ownerId": str(last.get("sender_id") or ""),
            "cliMsgId": str(last.get("cli_msg_id") or last.get("message_id") or ""),
            "globalMsgId": str(last.get("message_id") or ""),
        }
        if not last_message["ownerId"] or not last_message["globalMsgId"]:
            self.window.show_toast("Tin nhắn cuối thiếu thông tin để xóa hội thoại.", "warning")
            return
        self.supervisor.delete_conversation(thread_id, thread_kind, last_message)
        self.window.show_toast("Đang xóa hội thoại trên Zalo…", "info")

    def _on_typing_ping(self, thread_id: str) -> None:
        thread_id = str(thread_id or "")
        if not thread_id or self._closed or not self.supervisor or not self.supervisor.is_connected():
            return
        now = time.monotonic()
        if now - self._typing_last_sent.get(thread_id, 0.0) < 5.0:
            return
        conversation = self.storage.get_conversation(self.account_id, thread_id)
        if not isinstance(conversation, dict):
            return
        self._typing_last_sent[thread_id] = now
        self.supervisor.typing_thread(thread_id, str(conversation.get("kind") or "user"))

    def _on_seen_ping(self, thread_id: str) -> None:
        thread_id = str(thread_id or "")
        if not thread_id or self._closed or not self.supervisor or not self.supervisor.is_connected():
            return
        now = time.monotonic()
        if now - self._seen_last_sent.get(thread_id, 0.0) < 8.0:
            return
        conversation = self.storage.get_conversation(self.account_id, thread_id)
        if not isinstance(conversation, dict):
            return
        thread_kind = str(conversation.get("kind") or "user")
        try:
            messages = self.storage.list_messages(self.account_id, thread_id, limit=50)
        except Exception:
            return
        seen_entries: list[dict[str, Any]] = []
        for message in reversed(messages):
            if bool(message.get("is_recalled")) or bool(message.get("is_self")):
                continue
            message_id = str(message.get("message_id") or "")
            if not message_id:
                continue
            seen_entries.append({
                "messageId": message_id,
                "cliMsgId": str(message.get("cli_msg_id") or ""),
                "senderId": str(message.get("sender_id") or ""),
                "msgType": {
                    "image": "chat.photo",
                    "sticker": "chat.sticker",
                    "video": "chat.video",
                    "file": "chat.file",
                    "audio": "chat.voice",
                }.get(str(message.get("kind") or ""), "webchat"),
                "ts": int(message.get("server_ts_ms") or message.get("received_at_ms") or 0),
            })
            if len(seen_entries) >= 20:
                break
        if not seen_entries:
            return
        self._seen_last_sent[thread_id] = now
        self.supervisor.seen_thread(thread_id, thread_kind, seen_entries)

    def request_board(self, thread_id: str) -> None:

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            self.chat_view.set_board_error(str(thread_id), "Hãy kết nối Zalo trước khi tải board.")

            return

        if thread_id in self._board_requests:

            return

        conversation = self.storage.get_conversation(self.account_id, thread_id)

        if not isinstance(conversation, dict) or conversation.get("kind") != "group":

            self.chat_view.set_board_error(str(thread_id), "Board chỉ khả dụng cho nhóm.")

            return

        request_id = self.supervisor.list_board(thread_id)

        self._board_requests[thread_id] = request_id

        self.chat_view.set_board_loading(thread_id)



    def _on_board_snapshot(self, request_id: str, thread_id: str, items: object) -> None:

        if self._board_requests.get(thread_id) != request_id:

            return

        self._board_requests.pop(thread_id, None)

        normalized = [dict(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []

        try:

            self.storage.sync_board_items(self.account_id, thread_id, normalized)

        except Exception as error:

            LOG.warning("Không thể lưu board nhóm: %s", type(error).__name__)

            self.chat_view.set_board_error(thread_id, "Không thể lưu board trên máy.")

            return

        self.chat_view.set_board_items(thread_id, normalized)



    def _on_board_event(self, payload: object) -> None:

        if self._closed or not isinstance(payload, dict):

            return

        thread_id = str(payload.get("threadId") or "")

        if not thread_id or thread_id != self.chat_view.current_thread:

            return

        member_events = {"join_request", "join", "leave", "remove_member", "block_member", "add_admin", "remove_admin", "update"}

        if str(payload.get("eventType") or "") in member_events and self.chat_view.member_panel.isVisible():

            self._member_pending_thread = thread_id

            self._member_refresh_timer.start()

        if not self.chat_view.board_panel.isVisible():

            return

        self._board_pending_thread = thread_id

        self._board_refresh_timer.start()



    def _flush_board_refresh(self) -> None:

        thread_id = self._board_pending_thread

        self._board_pending_thread = None

        if thread_id:

            self.request_board(thread_id)



    def request_group_members(self, thread_id: str, *, force: bool = False, silent: bool = False) -> None:

        thread_id = str(thread_id or "").strip()

        if not thread_id:

            return

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            if not silent:

                self.chat_view.set_group_members_error(thread_id, "Hãy kết nối Zalo trước khi tải thành viên.")

            return

        if force:

            self._member_fallback_attempted.discard(thread_id)

            self._member_profile_attempted.pop(thread_id, None)

        existing_req = self._member_requests.get(thread_id)

        if existing_req:

            started_at = self._member_request_started_at.get(thread_id, 0.0)

            if not force and (time.monotonic() - started_at) < _GROUP_MEMBER_TIMEOUT_SECONDS:

                return

            self._member_requests.pop(thread_id, None)

            self._member_request_started_at.pop(thread_id, None)

        conversation = self.storage.get_conversation(self.account_id, thread_id)

        if not isinstance(conversation, dict) or conversation.get("kind") != "group":

            if not silent:

                self.chat_view.set_group_members_error(thread_id, "Danh sách thành viên chỉ khả dụng cho nhóm.")

            return

        try:

            request_id = self.supervisor.get_group_members(thread_id)

        except Exception as error:

            LOG.warning("Không gửi được yêu cầu tải thành viên nhóm %s: %s", thread_id, type(error).__name__)

            if self._try_group_members_fallback(thread_id):

                if not silent:

                    self.chat_view.set_group_members_loading(thread_id)

                return

            if not silent:

                self._recover_group_members_from_local_state(

                    thread_id,

                    error_detail="Không gửi được yêu cầu tải danh sách thành viên.",

                )

            return

        self._member_requests[thread_id] = request_id

        self._member_request_started_at[thread_id] = time.monotonic()

        if not silent:

            self.chat_view.set_group_members_loading(thread_id)

        QTimer.singleShot(

            int(_GROUP_MEMBER_TIMEOUT_SECONDS * 1000),

            lambda tid=thread_id, rid=request_id, is_silent=silent: self._expire_group_members_request(

                tid, rid, silent=is_silent

            ),

        )



    def _expire_group_members_request(self, thread_id: str, request_id: str, *, silent: bool = False) -> None:

        if self._closed or self._member_requests.get(thread_id) != request_id:

            return

        self._member_requests.pop(thread_id, None)

        self._member_request_started_at.pop(thread_id, None)

        if self._try_group_members_fallback(thread_id):

            return

        if not silent:

            self._recover_group_members_from_local_state(

                thread_id,

                error_detail="Tải danh sách thành viên quá thời gian chờ; hãy thử lại.",

            )



    def _try_group_members_fallback(self, thread_id: str) -> bool:

        """Bước 1 dự phòng (zca-js getGroupInfo): lấy gridInfoMap[groupId].memVerList chứa UID toàn bộ thành viên."""

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            return False

        if thread_id in self._member_fallback_attempted:

            return False

        self._member_fallback_attempted.add(thread_id)

        fallback_fn = None

        for attr_name in ("get_group_info", "fetch_group_info", "refresh_group_info", "sync_group_info"):

            candidate = getattr(self.supervisor, attr_name, None)

            if callable(candidate):

                fallback_fn = candidate

                break

        if not callable(fallback_fn):

            return False

        request_id = None

        for candidate_tid in dict.fromkeys((thread_id, _strip_group_thread_prefix(thread_id))):

            if not candidate_tid:

                continue

            try:

                request_id = fallback_fn(candidate_tid)

                if request_id:

                    break

            except TypeError:

                try:

                    request_id = fallback_fn([candidate_tid])

                    if request_id:

                        break

                except Exception:

                    pass

            except Exception as error:

                LOG.debug(

                    "Fallback get_group_info thất bại cho nhóm %s: %s",

                    candidate_tid,

                    type(error).__name__,

                )

        if not request_id:

            return False

        self._member_requests[thread_id] = str(request_id)

        self._member_request_started_at[thread_id] = time.monotonic()

        QTimer.singleShot(

            int(_GROUP_MEMBER_TIMEOUT_SECONDS * 1000),

            lambda tid=thread_id, rid=str(request_id): self._expire_group_members_request(tid, rid, silent=False),

        )

        return True



    def _request_member_profiles_hydration(

        self,

        thread_id: str,

        members: list[dict[str, Any]],

        *,

        prefer_user_info: bool = False,

    ) -> None:

        """Bước 2 (zca-js getGroupMembersInfo / getUserInfo): tra cứu tên & avatar theo lô 50 UID."""

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            return

        attempted = self._member_profile_attempted.setdefault(thread_id, set())

        mode_tag = "user_info" if prefer_user_info else "group_members_info"

        unresolved_uids: list[str] = []

        for item in members:

            uid = _normalize_zalo_uid(item.get("id"))

            if not uid:

                continue

            attempt_key = f"{mode_tag}:{uid}"

            if attempt_key in attempted:

                continue

            has_name = bool(

                _resolve_best_member_name(

                    uid,

                    item.get("displayName"),

                    item.get("zaloName"),

                    fallback_to_id=False,

                )

            )

            if not has_name:

                unresolved_uids.append(uid)

        if not unresolved_uids:

            return



        group_members_info_fn = None

        for attr_name in ("get_group_members_info", "fetch_group_members_info", "get_members_info"):

            candidate = getattr(self.supervisor, attr_name, None)

            if callable(candidate):

                group_members_info_fn = candidate

                break



        user_info_fn = None

        for attr_name in ("get_user_info", "get_users_info", "fetch_user_info", "fetch_users_info"):

            candidate = getattr(self.supervisor, attr_name, None)

            if callable(candidate):

                user_info_fn = candidate

                break



        lookup_fn = (

            user_info_fn

            if (prefer_user_info and callable(user_info_fn))

            else (group_members_info_fn or user_info_fn)

        )

        effective_mode = "user_info" if lookup_fn is user_info_fn else "group_members_info"

        if not callable(lookup_fn):

            return



        for offset in range(0, len(unresolved_uids), _GROUP_PROFILE_BATCH_SIZE):

            batch = unresolved_uids[offset : offset + _GROUP_PROFILE_BATCH_SIZE]

            for uid in batch:

                attempted.add(f"{effective_mode}:{uid}")

            try:

                req_id = lookup_fn(batch)

            except Exception as error:

                LOG.debug(

                    "Không gửi được yêu cầu lấy hồ sơ thành viên nhóm %s: %s",

                    thread_id,

                    type(error).__name__,

                )

                break

            if req_id:

                rid = str(req_id)

                self._member_profile_requests[rid] = (thread_id, batch, effective_mode)

                QTimer.singleShot(

                    int(_GROUP_MEMBER_TIMEOUT_SECONDS * 1000),

                    lambda r=rid: self._member_profile_requests.pop(r, None),

                )



    def _enrich_members_from_local_sources(

        self,

        thread_id: str,

        members: list[dict[str, Any]],

        *,

        include_unlisted_local_senders: bool = False,

        creator_id: str = "",

        admin_ids: set[str] | None = None,

    ) -> list[dict[str, Any]]:

        """Bổ sung tên/avatar từ lịch sử tin nhắn, metadata hội thoại và tài khoản hiện tại."""

        effective_admins = set(admin_ids or ())

        if creator_id:

            effective_admins.add(creator_id)



        by_id: dict[str, dict[str, Any]] = {}

        order: list[str] = []

        for item in members:

            uid = _normalize_zalo_uid(item.get("id"))

            if not uid:

                continue

            entry = dict(item)

            entry["id"] = uid

            if uid in effective_admins:

                entry["isAdmin"] = True

            if creator_id and uid == creator_id:

                entry["isCreator"] = True

                entry["isAdmin"] = True

            by_id[uid] = entry

            order.append(uid)



        def apply_local_profile(uid: str, name: str, avatar: str = "", is_admin: bool = False) -> None:

            if not uid or uid == "0":

                return

            existing = by_id.get(uid)

            if existing is None:

                if not include_unlisted_local_senders:

                    return

                order.append(uid)

                by_id[uid] = {

                    "id": uid,

                    "displayName": name or uid,

                    "zaloName": name,

                    "avatar": avatar,

                    "alias": "",

                    "isAdmin": is_admin or (uid in effective_admins),

                    "isCreator": bool(creator_id and uid == creator_id),

                }

                return

            if name and existing.get("displayName") in ("", uid):

                existing["displayName"] = name

            if name and not existing.get("zaloName"):

                existing["zaloName"] = name

            if avatar and not existing.get("avatar"):

                existing["avatar"] = avatar

            if is_admin:

                existing["isAdmin"] = True



        self_uid = _normalize_zalo_uid(self.account_id)

        acct = self.storage.get_account(self.account_id) or {}

        if self_uid and acct:

            self_name = _resolve_best_member_name(

                self_uid,

                acct.get("display_name"),

                acct.get("zalo_name"),

                fallback_to_id=False,

            )

            apply_local_profile(self_uid, self_name, str(acct.get("avatar_url") or ""))



        conversation = self.storage.get_conversation(self.account_id, thread_id) or {}

        if isinstance(conversation, dict):

            for m_av in conversation.get("member_avatars") or []:

                if not isinstance(m_av, dict):

                    continue

                uid = _normalize_zalo_uid(m_av.get("user_id") or m_av.get("id") or m_av.get("uid"))

                if not uid:

                    continue

                m_name = _resolve_best_member_name(

                    uid,

                    m_av.get("display_name"),

                    m_av.get("displayName"),

                    m_av.get("name"),

                    fallback_to_id=False,

                )

                apply_local_profile(uid, m_name, str(m_av.get("avatar_url") or m_av.get("avatar") or ""))



            last_sid = _normalize_zalo_uid(conversation.get("last_sender_id"))

            if last_sid:

                last_sname = _resolve_best_member_name(

                    last_sid,

                    conversation.get("last_sender_name"),

                    fallback_to_id=False,

                )

                apply_local_profile(last_sid, last_sname)



        for msg in self.storage.list_messages(self.account_id, thread_id, limit=500):

            if msg.get("is_self"):

                continue

            uid = _normalize_zalo_uid(msg.get("sender_id"))

            if not uid:

                continue

            sender_name = _resolve_best_member_name(

                uid,

                msg.get("resolved_sender_name"),

                msg.get("sender_name"),

                fallback_to_id=False,

            )

            apply_local_profile(

                uid,

                sender_name,

                str(msg.get("sender_avatar") or ""),

                is_admin=bool(msg.get("sender_is_admin")),

            )



        return [by_id[uid] for uid in order]



    def _recover_group_members_from_local_state(

        self,

        thread_id: str,

        *,

        extra_override: dict[str, Any] | None = None,

        error_detail: str = "",

    ) -> bool:

        """Khôi phục danh sách thành viên từ cache cục bộ, thông tin hội thoại và lịch sử tin nhắn."""

        cached_members = self.storage.list_group_members(self.account_id, thread_id)

        cached_pending = self.storage.list_pending_group_members(self.account_id, thread_id)

        cached_extra = dict(self.storage.get_group_member_extra(self.account_id, thread_id) or {})

        if extra_override:

            cached_extra = _merge_non_empty_dict(cached_extra, extra_override)



        seed_members: list[dict[str, Any]] = []

        for row in cached_members:

            uid = _normalize_zalo_uid(row.get("user_id"))

            if not uid:

                continue

            seed_members.append(

                {

                    "id": uid,

                    "displayName": _resolve_best_member_name(

                        uid,

                        row.get("display_name"),

                        row.get("zalo_name"),

                        row.get("alias"),

                    ),

                    "zaloName": str(row.get("zalo_name") or "").strip(),

                    "avatar": str(row.get("avatar_url") or "").strip(),

                    "alias": str(row.get("alias") or "").strip(),

                    "isAdmin": bool(row.get("is_admin")),

                    "isCreator": False,

                }

            )



        creator_id = _normalize_zalo_uid(cached_extra.get("creatorId") or cached_extra.get("creator_id"))

        raw_admins = cached_extra.get("adminIds") or cached_extra.get("admin_ids") or []

        admin_ids = {_normalize_zalo_uid(uid) for uid in raw_admins if _normalize_zalo_uid(uid)}

        if creator_id:

            admin_ids.add(creator_id)



        known_ids = {item["id"] for item in seed_members}

        for uid in ([creator_id] if creator_id else []) + sorted(admin_ids):

            if uid and uid not in known_ids:

                known_ids.add(uid)

                seed_members.append(

                    {

                        "id": uid,

                        "displayName": uid,

                        "zaloName": "",

                        "avatar": "",

                        "alias": "",

                        "isAdmin": True,

                        "isCreator": uid == creator_id,

                    }

                )



        recovered_members = self._enrich_members_from_local_sources(

            thread_id,

            seed_members,

            include_unlisted_local_senders=True,

            creator_id=creator_id,

            admin_ids=admin_ids,

        )

        if not recovered_members:

            self.chat_view.set_group_members_error(

                thread_id,

                error_detail

                or "Zalo chưa trả về danh sách thành viên hợp lệ. Hãy thử lại hoặc kiểm tra quyền xem thành viên của nhóm.",

            )

            return False



        merged_members, merged_pending, merged_extra = self._merge_group_member_cache(

            thread_id,

            recovered_members,

            [],

            cached_extra,

            pending_available=not bool(cached_pending),

        )

        if not merged_extra.get("purpose"):

            merged_extra["purpose"] = "Đang hiển thị các thành viên đã đồng bộ và từng tương tác trong nhóm."



        try:

            self.storage.sync_group_members(

                self.account_id,

                thread_id,

                merged_members,

                merged_pending,

                merged_extra,

            )

        except Exception:

            LOG.debug(

                "Không thể lưu danh sách thành viên khôi phục cục bộ cho nhóm %s",

                thread_id,

                exc_info=True,

            )



        self.chat_view.set_group_members(thread_id, merged_members, merged_pending, merged_extra)

        self.chat_view.refresh(refresh_messages=False)

        self._request_member_profiles_hydration(thread_id, merged_members)

        return True



    def _apply_member_profile_batch_result(

        self,

        request_id: str,

        payload: object,

        rest: tuple[Any, ...] = (),

    ) -> bool:

        """Áp dụng kết quả tra cứu hồ sơ (getGroupMembersInfo / getUserInfo) cho một lô UID thành viên."""

        batch_info = self._member_profile_requests.pop(request_id, None)

        if batch_info is None:

            return False

        thread_id, batch_uids, mode_used = batch_info

        profile_entries, _pending, _extra, _avail, _err = _unpack_group_members_payload(

            thread_id,

            payload,

            rest,

        )

        profiles_by_id = {

            _normalize_zalo_uid(item.get("id")): item

            for item in profile_entries

            if _normalize_zalo_uid(item.get("id"))

        }



        cached_members = self.storage.list_group_members(self.account_id, thread_id)

        cached_pending = self.storage.list_pending_group_members(self.account_id, thread_id)

        cached_extra = dict(self.storage.get_group_member_extra(self.account_id, thread_id) or {})



        updated_seed: list[dict[str, Any]] = []

        resolved_count = 0

        for row in cached_members:

            uid = _normalize_zalo_uid(row.get("user_id"))

            if not uid:

                continue

            prof = profiles_by_id.get(uid) or {}

            best_display = _resolve_best_member_name(

                uid,

                row.get("alias"),

                prof.get("displayName"),

                prof.get("zaloName"),

                row.get("display_name"),

                row.get("zalo_name"),

            )

            best_zalo = _resolve_best_member_name(

                uid,

                prof.get("zaloName"),

                row.get("zalo_name"),

                best_display,

                fallback_to_id=False,

            )

            if uid in batch_uids and best_display != uid:

                resolved_count += 1

            updated_seed.append(

                {

                    "id": uid,

                    "displayName": best_display,

                    "zaloName": best_zalo,

                    "avatar": str(prof.get("avatar") or row.get("avatar_url") or "").strip(),

                    "alias": str(row.get("alias") or "").strip(),

                    "isAdmin": bool(row.get("is_admin")),

                    "isCreator": False,

                }

            )



        if updated_seed:

            merged_members, merged_pending, merged_extra = self._merge_group_member_cache(

                thread_id,

                updated_seed,

                [],

                cached_extra,

                pending_available=not bool(cached_pending),

            )

            try:

                self.storage.sync_group_members(

                    self.account_id,

                    thread_id,

                    merged_members,

                    merged_pending,

                    merged_extra,

                )

            except Exception:

                LOG.debug("Không thể lưu hồ sơ thành viên bổ sung cho nhóm %s", thread_id, exc_info=True)



            avatar_urls = [

                str(item["avatar"])

                for item in merged_members

                if item.get("id") and item.get("avatar")

            ]

            if avatar_urls:

                try:

                    self.media_service.enqueue_avatars(avatar_urls)

                except Exception:

                    pass



            self.chat_view.set_group_members(thread_id, merged_members, merged_pending, merged_extra)

            self.chat_view.refresh(refresh_messages=False)



            # Nếu getGroupMembersInfo bị hạn chế bởi lockViewMember, thử lại các UID chưa có tên bằng getUserInfo

            if mode_used == "group_members_info" and resolved_count < len(batch_uids):

                self._request_member_profiles_hydration(thread_id, merged_members, prefer_user_info=True)

        return True



    def _maybe_refresh_unknown_group_sender(self, thread_id: str, sender_id: str) -> None:

        """Tự động làm mới danh sách thành viên nhóm nếu có người gửi mới chưa có thông tin."""

        if self._closed or not thread_id or not sender_id:

            return

        if not self.supervisor or not self.supervisor.is_connected():

            return

        conv = self.storage.get_conversation(self.account_id, thread_id)

        if not isinstance(conv, dict) or conv.get("kind") != "group":

            return

        uid = _normalize_zalo_uid(sender_id)

        if not uid:

            return

        known = {

            _normalize_zalo_uid(row.get("user_id")): row

            for row in self.storage.list_group_members(self.account_id, thread_id)

        }

        existing = known.get(uid)

        if existing and _resolve_best_member_name(

            uid,

            existing.get("display_name"),

            existing.get("zalo_name"),

            existing.get("alias"),

            fallback_to_id=False,

        ):

            return

        now = time.monotonic()

        last_fetched = self._member_last_fetched_at.get(thread_id, 0.0)

        if now - last_fetched < _GROUP_MEMBER_AUTO_REFRESH_COOLDOWN_SECONDS:

            return

        self._member_last_fetched_at[thread_id] = now

        self.request_group_members(thread_id, silent=True)



    def _merge_group_member_cache(

        self,

        thread_id: str,

        members: list[dict[str, Any]],

        pending: list[dict[str, Any]],

        extra: dict[str, Any],

        pending_available: bool,

    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:

        cached_members = {

            _normalize_zalo_uid(item.get("user_id")): item

            for item in self.storage.list_group_members(self.account_id, thread_id)

            if _normalize_zalo_uid(item.get("user_id"))

        }

        cached_pending = {

            _normalize_zalo_uid(item.get("user_id")): item

            for item in self.storage.list_pending_group_members(self.account_id, thread_id)

            if _normalize_zalo_uid(item.get("user_id"))

        }

        cached_extra = self.storage.get_group_member_extra(self.account_id, thread_id) or {}



        # Thu thập tên người gửi từ lịch sử tin nhắn cục bộ để bù đắp khi profile Zalo thiếu displayName

        history_names: dict[str, str] = {}

        for msg in self.storage.list_messages(self.account_id, thread_id, limit=200):

            sid = _normalize_zalo_uid(msg.get("sender_id"))

            if sid and sid not in history_names:

                resolved = _resolve_best_member_name(

                    sid,

                    msg.get("resolved_sender_name"),

                    msg.get("sender_name"),

                    fallback_to_id=False,

                )

                if resolved:

                    history_names[sid] = resolved



        raw_admin_ids = extra.get("adminIds") if isinstance(extra.get("adminIds"), (list, tuple, set)) else cached_extra.get("admin_ids") or cached_extra.get("adminIds") or []

        admin_ids = {_normalize_zalo_uid(uid) for uid in raw_admin_ids if _normalize_zalo_uid(uid)}

        creator_id = _normalize_zalo_uid(

            extra.get("creatorId") or extra.get("creator_id") or cached_extra.get("creator_id") or cached_extra.get("creatorId")

        )

        if creator_id:

            admin_ids.add(creator_id)



        merged_members: list[dict[str, Any]] = []

        seen_member_ids: set[str] = set()

        for member in members:

            if not isinstance(member, dict):

                continue

            user_id = _normalize_zalo_uid(member.get("id") or member.get("uid") or member.get("userId"))

            if not user_id or user_id in seen_member_ids:

                continue

            seen_member_ids.add(user_id)

            cached = cached_members.get(user_id, {})

            zalo_name = _resolve_best_member_name(

                user_id,

                member.get("zaloName"),

                cached.get("zalo_name"),

                fallback_to_id=False,

            )

            alias = _resolve_best_member_name(

                user_id,

                member.get("alias"),

                cached.get("alias"),

                fallback_to_id=False,

            )

            display_name = _resolve_best_member_name(

                user_id,

                member.get("displayName"),

                cached.get("display_name"),

                cached.get("zalo_name"),

                zalo_name,

                alias,

                history_names.get(user_id),

            )

            is_creator = bool(member.get("isCreator")) or (bool(creator_id) and user_id == creator_id)

            is_admin = bool(member.get("isAdmin")) or bool(cached.get("is_admin")) or is_creator or (user_id in admin_ids)

            merged_members.append({

                **member,

                "id": user_id,

                "displayName": display_name,

                "zaloName": zalo_name,

                "avatar": str(member.get("avatar") or cached.get("avatar_url") or ""),

                "alias": alias,

                "isAdmin": is_admin,

                "isCreator": is_creator,

            })



        merged_pending: list[dict[str, Any]] = []

        if pending_available:

            pending_items = pending

        else:

            pending_items = [

                {

                    "id": user_id,

                    "displayName": str(cached.get("display_name") or user_id),

                    "avatar": str(cached.get("avatar_url") or ""),

                }

                for user_id, cached in cached_pending.items()

            ]

        seen_pending_ids: set[str] = set()

        for member in pending_items:

            if isinstance(member, (str, int)):

                member = {"id": str(member)}

            if not isinstance(member, dict):

                continue

            user_id = _normalize_zalo_uid(member.get("id") or member.get("uid") or member.get("userId"))

            if not user_id or user_id in seen_pending_ids or user_id in seen_member_ids:

                continue

            seen_pending_ids.add(user_id)

            cached = cached_pending.get(user_id, {})

            display_name = _resolve_best_member_name(

                user_id,

                member.get("displayName"),

                member.get("zaloName"),

                cached.get("display_name"),

                cached.get("zalo_name"),

                history_names.get(user_id),

            )

            merged_pending.append({

                **member,

                "id": user_id,

                "displayName": display_name,

                "avatar": str(member.get("avatar") or cached.get("avatar_url") or ""),

            })



        merged_roles: dict[str, str] = {}

        if isinstance(cached_extra.get("roles"), dict):

            merged_roles.update({_normalize_zalo_uid(k): str(v) for k, v in cached_extra["roles"].items() if k and v})

        if isinstance(extra.get("roles"), dict):

            merged_roles.update({_normalize_zalo_uid(k): str(v) for k, v in extra["roles"].items() if k and v})



        declared_count = int(extra.get("memberCount") or extra.get("totalMember") or 0)

        cached_count = int(cached_extra.get("member_count") or cached_extra.get("memberCount") or 0)

        merged_extra = {

            **cached_extra,

            **extra,

            "purpose": str(extra.get("purpose") or extra.get("desc") or cached_extra.get("purpose") or "").strip(),

            "creatorId": creator_id,

            "adminIds": sorted(admin_ids),

            "roles": merged_roles,

            "memberCount": max(len(merged_members), declared_count, cached_count if not merged_members else 0),

        }

        return merged_members, merged_pending, merged_extra



    def _on_group_members(

        self,

        request_id: str,

        thread_id: str,

        payload: object = None,

        *rest: Any,

    ) -> None:

        if request_id and request_id in self._member_profile_requests:

            self._apply_member_profile_batch_result(request_id, payload, rest)

            return



        thread_id = str(thread_id or "").strip()

        expected_req = self._member_requests.get(thread_id)

        if expected_req and request_id and expected_req != request_id:

            return

        if not expected_req and request_id:

            return

        self._member_requests.pop(thread_id, None)

        self._member_request_started_at.pop(thread_id, None)

        self._member_last_fetched_at[thread_id] = time.monotonic()



        normalized_members, normalized_pending, extra, pending_available, payload_error = (

            _unpack_group_members_payload(thread_id, payload, rest)

        )

        if isinstance(extra.get("pendingAvailable"), bool):

            pending_available = bool(extra.get("pendingAvailable"))



        if not normalized_members:

            if self._try_group_members_fallback(thread_id):

                return

            self._recover_group_members_from_local_state(

                thread_id,

                extra_override=extra,

                error_detail=payload_error,

            )

            return



        self._member_fallback_attempted.discard(thread_id)

        creator_uid = _normalize_zalo_uid(extra.get("creatorId") or extra.get("creator_id"))

        admin_uid_set = {

            _normalize_zalo_uid(uid)

            for uid in (extra.get("adminIds") or extra.get("admin_ids") or [])

            if _normalize_zalo_uid(uid)

        }

        enriched_members = self._enrich_members_from_local_sources(

            thread_id,

            normalized_members,

            include_unlisted_local_senders=False,

            creator_id=creator_uid,

            admin_ids=admin_uid_set,

        )

        merged_members, merged_pending, merged_extra = self._merge_group_member_cache(

            thread_id,

            enriched_members,

            normalized_pending,

            extra,

            pending_available,

        )



        try:

            self.storage.sync_group_members(

                self.account_id,

                thread_id,

                merged_members,

                merged_pending,

                merged_extra,

            )

        except Exception as error:

            LOG.warning("Không thể lưu danh sách thành viên nhóm %s: %s", thread_id, type(error).__name__)

            self.chat_view.set_group_members_error(thread_id, "Không thể lưu danh sách thành viên trên máy.")

            return



        avatar_urls = [

            str(item["avatar"])

            for item in (*merged_members, *merged_pending)

            if item.get("id") and item.get("avatar")

        ]

        if avatar_urls:

            try:

                self.media_service.enqueue_avatars(avatar_urls)

            except Exception:

                LOG.debug("Không xếp hàng tải avatar thành viên nhóm được.", exc_info=True)



        self.chat_view.set_group_members(thread_id, merged_members, merged_pending, merged_extra)

        self.chat_view.refresh(refresh_messages=False)

        # Bổ sung hồ sơ chi tiết (displayName, zaloName, avatar) cho các UID từ memVerList

        self._request_member_profiles_hydration(thread_id, merged_members)



    def _flush_member_refresh(self) -> None:

        thread_id = self._member_pending_thread

        self._member_pending_thread = None

        if thread_id:

            self.request_group_members(thread_id, force=True)



    def _on_metadata_updated(self, payload: dict[str, Any]) -> None:

        if self._closed or not isinstance(payload, dict):

            return

        try:

            queued = self.storage.apply_metadata_update(self.account_id, payload)

            if queued:

                self.media_service.enqueue_avatars(queued)

            self._schedule_refresh()

        except Exception as error:

            LOG.warning("Không thể cập nhật metadata Zalo: %s", type(error).__name__)



    def supervisor_ack(self, event_id: str) -> None:

        if self.supervisor:

            self.supervisor.ack_event(event_id)



    def _on_archive_error(self, error_code: str) -> None:

        LOG.error("Archive worker dừng xử lý một sự kiện: %s", error_code)

        msg = "Không thể ghi sự kiện vào archive; sidecar sẽ giữ lại để thử lại."

        self.window.set_status("archive_error", msg)

        self.window.show_toast(msg, "error")



    def _on_fatal(self, code: str, message: str) -> None:

        if code in RECOVERABLE_QR_CODES:

            LOG.info("Phiên/QR cần thao tác lại: %s", code)

            if self.supervisor:

                self.supervisor.update_session(None)

            msg = (

                "Phiên Zalo đã hết hạn. Vui lòng tạo mã QR mới để đăng nhập lại."

                if code in {"session_invalid", "invalid_session"}

                else "Đăng nhập QR chưa hoàn tất. Nhấn \"Tạo mã QR mới\" để thử lại."

            )

            self.window.set_status("needs_qr", msg)

            self.window.connection_page.set_status("needs_qr", msg)

            return

        if code == "login_unavailable":

            msg = "Máy chủ Zalo tạm thời không phản hồi; đang thử kết nối lại..."

            self.window.set_status("reconnecting", msg)

            self.window.connection_page.set_status("reconnecting", msg)

            return

        LOG.error("Lỗi sidecar %s", code)

        self.window.set_status("fatal", message or code)

        self.window.connection_page.set_status("fatal", message or code)

        self.window.show_toast(message or f"Lỗi kết nối ({code})", "error")



    def open_media(self, value: str) -> None:

        path = Path(value).resolve()

        try:

            path.relative_to(self.paths.root.resolve())

        except ValueError:

            return

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))



    def open_media_folder(self, value: str) -> None:

        path = Path(value).resolve()

        try:

            path.relative_to(self.paths.root.resolve())

        except ValueError:

            return

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))



    @staticmethod

    def _utf16_length(value: str) -> int:

        return len(value.encode("utf-16-le")) // 2



    def _prepare_outbound_payload(self, payload: dict[str, Any]) -> dict[str, Any] | None:

        conversation = self.chat_view._current_conversation

        thread_id = self.chat_view.current_thread

        if not isinstance(conversation, dict) or not thread_id:

            self.window.show_toast("Hãy chọn một hội thoại trước khi gửi tin.", "warning")

            return None

        if not self.storage.conversation_exists(self.account_id, thread_id):

            self.window.show_toast("Hội thoại này không còn trong archive.", "error")

            return None

        if not self.supervisor or not self.supervisor.is_connected():

            self.window.show_toast("Hãy kết nối Zalo trước khi gửi tin.", "warning")

            return None

        text = str(payload.get("text") or "")

        attachments = payload.get("attachments") or []

        if not isinstance(attachments, list) or len(attachments) > 10:

            self.window.show_toast("Tối đa 10 tệp đính kèm.", "error")

            return None

        total_size = 0

        for item in attachments:

            if not isinstance(item, dict):

                self.window.show_toast("Tệp đính kèm không hợp lệ.", "error")

                return None

            try:

                size = int(item.get("declaredSize") or 0)

            except (TypeError, ValueError):

                self.window.show_toast("Tệp đính kèm không hợp lệ.", "error")

                return None

            if size <= 0 or size > 50 * 1024 * 1024:

                self.window.show_toast("Mỗi tệp phải từ 1 byte đến 50 MB.", "error")

                return None

            total_size += size

        if total_size > 100 * 1024 * 1024:

            self.window.show_toast("Tổng dung lượng đính kèm không quá 100 MB.", "error")

            return None



        mentions: list[dict[str, Any]] = []

        for raw in payload.get("mentions") or []:

            if not isinstance(raw, dict):

                continue

            try:

                pos = int(raw.get("pos"))

                length = int(raw.get("len"))

            except (TypeError, ValueError):

                continue

            if pos < 0 or length <= 0 or pos + length > len(text):

                continue

            token = text[pos : pos + length]

            if not token.startswith("@"):

                continue

            mentions.append(

                {

                    "uid": str(raw.get("uid") or ""),

                    "pos": self._utf16_length(text[:pos]),

                    "len": self._utf16_length(token),

                    "type": int(raw.get("type") or 0),

                }

            )

        prepared = dict(payload)

        if prepared.get("sticker") is None:

            prepared.pop("sticker", None)

        prepared["text"] = text

        prepared["mentions"] = mentions

        prepared["attachments"] = [dict(item) for item in attachments]

        prepared["threadId"] = thread_id

        prepared["threadKind"] = "group" if conversation.get("kind") == "group" else "user"

        quote = payload.get("quote")

        if isinstance(quote, dict):

            normalized_quote = dict(quote)

            message_id = str(normalized_quote.get("messageId") or normalized_quote.get("message_id") or "")

            normalized_quote["messageId"] = message_id

            normalized_quote["msgId"] = message_id

            normalized_quote["cliMsgId"] = str(

                normalized_quote.get("cliMsgId") or normalized_quote.get("cli_msg_id") or message_id

            )

            normalized_quote["senderId"] = str(

                normalized_quote.get("senderId") or normalized_quote.get("sender_id") or ""

            )

            if not normalized_quote["senderId"] and prepared["threadKind"] == "user":

                normalized_quote["senderId"] = thread_id

            kind = str(normalized_quote.get("kind") or "text")

            normalized_quote["msgType"] = {

                "image": "chat.photo",

                "sticker": "chat.sticker",

                "video": "chat.video",

                "file": "chat.file",

            }.get(kind, "webchat")

            prepared["quote"] = normalized_quote

        return prepared



    def send_message(self, payload: dict[str, Any]) -> None:

        if self._closed:

            return

        prepared = self._prepare_outbound_payload(payload)

        if prepared is None:

            self.chat_view.restore_message_payload(payload)

            return

        request_id = str(uuid.uuid4())

        prepared["requestId"] = request_id

        attachments = prepared.get("attachments") or []

        if (

            len(attachments) == 1

            and not str(prepared.get("text") or "").strip()

            and not prepared.get("quote")

            and self._start_custom_sticker(request_id, prepared, attachments[0], payload=payload)

        ):

            self.chat_view.set_sending(True)

            QTimer.singleShot(

                180_000,

                lambda rid=request_id: self._finish_outbound_failure(rid, "Gửi tin quá lâu không có phản hồi."),

            )

            return

        self._pending_outbound[request_id] = {

            "payload": dict(payload),

            "prepared": prepared,

            "accountId": self.account_id,

        }

        self.chat_view.set_sending(True)

        QTimer.singleShot(180_000, lambda rid=request_id: self._finish_outbound_failure(rid, "Gửi tin quá lâu không có phản hồi."))

        attachments = prepared.get("attachments") or []

        if attachments:

            task = _OutboundStageTask(self.paths, request_id, attachments, self.outboundStaged.emit)

            self._outbound_pool.start(task)

            return

        if self.supervisor is None:

            self._finish_outbound_failure(request_id, "Chưa kết nối Zalo.")

            return

        self.supervisor.send_message(prepared)



    def _start_custom_sticker(

        self,

        request_id: str,

        prepared: dict[str, Any],

        attachment: dict[str, Any],

        *,

        payload: dict[str, Any] | None = None,

        ai_sticker: bool = False,

    ) -> bool:

        """Route a library sticker without Zalo ids through Zalo's custom-sticker payload."""

        sticker_id = str(attachment.get("customStickerId") or "") if isinstance(attachment, dict) else ""

        if not sticker_id:

            return False

        item = self.storage.get_custom_sticker(self.account_id, sticker_id)

        if item is None:

            return False

        if item.get("zalo_id") not in (None, "") and item.get("zalo_cate_id") not in (None, ""):

            return False

        command = dict(prepared)

        command.pop("attachments", None)

        command["attachments"] = []

        self._pending_outbound[request_id] = {

            "payload": dict(payload) if isinstance(payload, dict) else {},

            "prepared": command,

            "accountId": self.account_id,

            "aiSticker": ai_sticker,

        }

        self._outbound_pool.start(

            _CustomStickerStageTask(

                self.paths,

                request_id,

                self.sticker_service,

                item,

                self.customStickerStaged.emit,

            )

        )

        return True



    def _on_custom_sticker_staged(self, request_id: str, parts: object, error_code: str) -> None:

        pending = self._pending_outbound.get(request_id)

        if pending is None:

            return

        if error_code or not isinstance(parts, dict):

            self._finish_outbound_failure(request_id, "Không chuẩn bị được sticker để gửi.")

            return

        required = ("animationPath", "thumbPath", "width", "height")

        if not all(parts.get(key) not in (None, "") for key in required):

            LOG.warning(

                "Custom sticker staging trả phần thiếu: request=%s parts=%s",

                request_id,

                parts,

            )

            self._finish_outbound_failure(request_id, "Không chuẩn bị được sticker để gửi.")

            return

        prepared = dict(pending["prepared"])

        prepared["requestId"] = request_id

        prepared["attachments"] = []

        prepared["customSticker"] = parts

        if self.supervisor is None:

            self._finish_outbound_failure(request_id, "Chưa kết nối Zalo.")

            return

        self.supervisor.send_message(prepared)



    def _on_outbound_staged(self, request_id: str, staged: object, error_code: str) -> None:

        pending = self._pending_outbound.get(request_id)

        if pending is None:

            return

        if pending.get("accountId") not in (None, self.account_id):

            self._pending_outbound.pop(request_id, None)

            return

        if error_code or not isinstance(staged, list):

            self._finish_outbound_failure(request_id, "Không thể chuẩn bị tệp đính kèm.")

            return

        prepared = dict(pending["prepared"])

        prepared["requestId"] = request_id

        prepared["attachments"] = staged

        if self.supervisor is None:

            self._finish_outbound_failure(request_id, "Chưa kết nối Zalo.")

            return

        self.supervisor.send_message(prepared)



    def _on_command_result(self, request_id: str, success: bool, message: str) -> None:

        if request_id and request_id in self._member_profile_requests:

            self._member_profile_requests.pop(request_id, None)

            return

        if request_id == self._sticker_catalog_request:

            self._sticker_catalog_request = None

            if not success:

                self.chat_view.set_sticker_catalog_error(message or "Không tải được sticker.")

            return

        if request_id == self._sticker_discovery_request:

            self._sticker_discovery_request = None

            if not success:

                self.chat_view.set_sticker_discovery_error(message or "Không tải được gợi ý sticker và GIF.")

            return

        if request_id == self._conversation_state_request:

            self._conversation_state_request = None

            if not success:

                LOG.warning("Không đồng bộ được trạng thái hội thoại: %s", message)

            return

        failed_member_threads = [

            tid for tid, rid in list(self._member_requests.items()) if rid == request_id

        ]

        if failed_member_threads:

            for tid in failed_member_threads:

                self._member_requests.pop(tid, None)

                self._member_request_started_at.pop(tid, None)

            if not success:

                LOG.warning("Không tải được thành viên nhóm: %s", message)

                friendly = "Không tải được thành viên. Vui lòng thử lại."

                if "group_members_unavailable" in message.lower():

                    friendly = "Zalo chưa trả về danh sách thành viên hợp lệ. Hãy thử lại hoặc kiểm tra quyền xem thành viên của nhóm."

                for tid in failed_member_threads:

                    if self._try_group_members_fallback(tid):

                        continue

                    if self._recover_group_members_from_local_state(tid, error_detail=friendly):

                        continue

                    self.chat_view.set_group_members_error(tid, friendly, message)

            return

        board_thread = next((thread for thread, req in self._board_requests.items() if req == request_id), None)

        if board_thread is not None:

            self._board_requests.pop(board_thread, None)

            if not success:

                self.chat_view.set_board_error(board_thread, f"Không tải được board: {message}")

            return

        ai_sticker_pending = self._pending_outbound.get(request_id)

        if isinstance(ai_sticker_pending, dict) and (

            ai_sticker_pending.get("aiSticker") or ai_sticker_pending.get("aiAttachment")

        ):

            self._pending_outbound.pop(request_id, None)

            is_weakness = bool(ai_sticker_pending.get("aiAttachment"))

            prepared = ai_sticker_pending.get("prepared")

            sticker_thread = str(prepared.get("threadId") or "") if isinstance(prepared, dict) else ""

            self._end_thread_ai_activity(sticker_thread)

            if success:

                self._schedule_refresh()

            else:

                self._cleanup_failed_staging(request_id)

                label = "ảnh dìm" if is_weakness else "sticker"

                LOG.warning("Gửi %s AI thất bại (%s): %s", label, request_id, message)

                self.window.show_toast(f"AI gửi {label} thất bại: {message}", "error")

            return

        with self._backfill_lock:

            job = self._backfill_job

            is_backfill = bool(job is not None and job["requestId"] == request_id)

            if is_backfill and success:

                job["fetchDone"] = True

                snapshot = dict(job)

        if is_backfill:

            if not success:

                self._fail_backfill(request_id, f"Tải lịch sử chưa hoàn tất: {message or 'lệnh bị từ chối.'}")

                return

            total = snapshot["expected"] if snapshot["expected"] is not None else snapshot["submitted"]

            status = f"Đang lưu {snapshot['committed']}/{total} tin nhắn…" if total else "Đang chờ dữ liệu lịch sử…"

            self.chat_view.set_backfill_state(snapshot["threadId"], snapshot["mode"], True, status)

            self._maybe_finish_backfill(request_id)

            return

        if request_id in self._pending_ai_outbound:

            self._pending_ai_outbound.discard(request_id)

            ai_thread_id = self._ai_outbound_threads.pop(request_id, "")

            if ai_thread_id:

                self._end_thread_ai_activity(ai_thread_id)

            if success:

                self._schedule_refresh()

            else:

                LOG.warning("Gửi phản hồi AI thất bại (%s): %s", request_id, message)

                self.window.show_toast(f"AI gửi phản hồi thất bại: {message}", "error")

            return

        pending = self._pending_outbound.pop(request_id, None)

        if pending is None:

            return

        self.chat_view.set_sending(False)

        if success:

            self.window.show_toast("Đã gửi tin nhắn.", "success")

            self._schedule_refresh()

            return

        self._restore_failed_payload(pending)

        self._cleanup_failed_staging(request_id)

        self.window.show_toast(f"Gửi tin thất bại: {message}", "error")



    def _finish_outbound_failure(self, request_id: str, message: str) -> None:

        pending = self._pending_outbound.pop(request_id, None)

        if pending is None:

            return

        if pending.get("aiSticker") or pending.get("aiAttachment"):

            prepared = pending.get("prepared")

            sticker_thread = str(prepared.get("threadId") or "") if isinstance(prepared, dict) else ""

            self._end_thread_ai_activity(sticker_thread)

            self._cleanup_failed_staging(request_id)

            LOG.warning("Không gửi được tệp/sticker AI (%s): %s", request_id, message)

            self.window.show_toast(message, "error")

            return

        self.chat_view.set_sending(False)

        self._restore_failed_payload(pending)

        self._cleanup_failed_staging(request_id)

        self.window.show_toast(message, "error")



    def _restore_failed_payload(self, pending: dict[str, Any]) -> None:

        payload = pending.get("payload")

        prepared = pending.get("prepared")

        if not isinstance(payload, dict) or not isinstance(prepared, dict):

            return

        thread_id = str(prepared.get("threadId") or "")

        self.chat_view.restore_message_payload(payload, thread_id=thread_id)

        if self.chat_view.current_thread != thread_id:

            self.window.show_toast("Nội dung gửi thất bại được giữ trong bản nháp của hội thoại trước.", "warning")



    def _cleanup_failed_staging(self, request_id: str) -> None:

        staging = _staging_directory(self.paths, request_id)

        try:

            staging.relative_to((self.paths.media_dir / "outbound").resolve())

        except ValueError:

            return

        try:

            shutil.rmtree(staging)

        except OSError:

            pass



    def search_stickers(self, keyword: str, cate_id: int | str | None = None) -> None:

        cleaned = str(keyword or "").strip()

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            self._sticker_catalog_request = None

            return

        if cate_id is None and not cleaned:

            self._sticker_catalog_request = None

            self.chat_view.set_sticker_catalog([])

            return

        self._sticker_catalog_request = self.supervisor.list_stickers(cleaned, cate_id=cate_id)



    def _on_sticker_catalog(self, request_id: str, items: object) -> None:

        if request_id and request_id == self._zalo_import_catalog_request:

            self._zalo_import_catalog_request = None

            if self._zalo_import_picker is not None:

                if isinstance(items, list):

                    self._zalo_import_picker.set_items(items)

                else:

                    self._zalo_import_picker.set_catalog_error("Dữ liệu sticker không hợp lệ.")

            return

        if request_id != self._sticker_catalog_request:

            return

        self._sticker_catalog_request = None

        if isinstance(items, list):

            self.chat_view.set_sticker_catalog(items)

        else:

            self.chat_view.set_sticker_catalog_error("Dữ liệu sticker không hợp lệ.")



    def discover_stickers(self, keyword: str) -> None:

        cleaned = str(keyword or "").strip()

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            self._sticker_discovery_request = None

            self.chat_view.set_sticker_discovery_error("Chưa kết nối Zalo để tải sticker và GIF.")

            return

        self.chat_view.set_sticker_discovery_loading(bool(cleaned))

        self._sticker_discovery_keyword = cleaned

        self._sticker_discovery_request = self.supervisor.discover_stickers(cleaned)



    def _on_sticker_discovery(self, request_id: str, snapshot: object) -> None:

        if request_id and request_id == self._zalo_import_discovery_request:

            self._zalo_import_discovery_request = None

            if self._zalo_import_picker is not None:

                if isinstance(snapshot, dict):

                    self._zalo_import_picker.set_discovery(snapshot)

                else:

                    self._zalo_import_picker.set_discovery_error("Dữ liệu sticker không hợp lệ.")

            return

        if request_id != self._sticker_discovery_request:

            return

        self._sticker_discovery_request = None

        if not isinstance(snapshot, dict):

            self.chat_view.set_sticker_discovery_error("Dữ liệu sticker và GIF không hợp lệ.")

            return

        if str(snapshot.get("keyword") or "").strip() != self._sticker_discovery_keyword:

            self.chat_view.set_sticker_discovery_error("Kết quả sticker và GIF không khớp với từ khóa hiện tại.")

            return

        self._sticker_discovery_snapshot = dict(snapshot)

        self.chat_view.set_sticker_discovery(snapshot)



    def save_media(self, media_id: str) -> None:

        if self._closed:

            return

        media = self.storage.get_public_media(media_id, self.account_id)

        if not media or not media.get("available"):

            self.window.show_toast("Tệp chưa được tải về máy. Hãy thử lại tải trước.", "error")

            return

        if media_id in self._exporting_media:

            self.window.show_toast("Tệp này đang được lưu; vui lòng chờ hoàn tất.", "info")

            return

        download_dir = Path.home() / "Downloads"

        if not download_dir.is_dir():

            download_dir = Path.home()

        filename = infer_media_filename(media)

        selected, _filter = QFileDialog.getSaveFileName(

            self.window,

            "Lưu tệp về máy",

            str(download_dir / filename),

            "Tất cả tệp (*)",

        )

        if not selected:

            return

        destination = Path(selected)

        self._exporting_media.add(media_id)

        task = _MediaExportTask(self.paths, media, destination, self.mediaExportFinished.emit)

        self._export_pool.start(task)

        self.window.show_toast("Đang kiểm tra SHA-256 và lưu tệp thật…", "info")



    def _on_media_export_finished(self, media_id: str, error_code: str, destination: str) -> None:

        self._exporting_media.discard(media_id)

        if self._closed:

            return

        if not error_code:

            self.window.show_toast(f"Đã tải tệp về máy: {destination}", "success")

            return

        messages = {

            "not_available": "Tệp chưa sẵn sàng để lưu.",

            "missing": "Không tìm thấy tệp cục bộ trong archive.",

            "checksum_unavailable": "Không có SHA-256 để xác minh nên đã hủy lưu tệp.",

            "size_mismatch": "Kích thước tệp không khớp archive nên đã hủy lưu tệp.",

            "checksum_mismatch": "Nội dung tệp không khớp SHA-256 nên đã hủy; không ghi dữ liệu lỗi ra máy.",

            "invalid_path": "Đường dẫn tệp trong archive không hợp lệ nên đã hủy.",

            "invalid_destination": "Không thể lưu vào đường dẫn đã chọn.",

            "copy_failed": "Không ghi được tệp. Hãy kiểm tra quyền truy cập và dung lượng ổ đĩa.",

        }

        LOG.warning("Xuất tệp media thất bại: %s", error_code)

        self.window.show_toast(messages.get(error_code, "Không thể lưu tệp về máy."), "error")



    def export_conversation(self, thread_id: str) -> None:

        if self._closed:

            return

        thread_id = str(thread_id or "")

        conversation = self.storage.get_conversation(self.account_id, thread_id)

        if not isinstance(conversation, dict):

            self.window.show_toast("Không tìm thấy hội thoại trong archive.", "error")

            return

        if thread_id in self._exporting_conversations:

            self.window.show_toast("Hội thoại này đang được xuất; vui lòng chờ hoàn tất.", "info")

            return



        download_dir = Path.home() / "Downloads"

        if not download_dir.is_dir():

            download_dir = Path.home()

        filename = default_export_filename(str(conversation.get("name") or "Hội thoại"), "json")

        selected, selected_filter = QFileDialog.getSaveFileName(

            self.window,

            "Xuất hội thoại",

            str(download_dir / filename),

            "JSON (*.json);;Text (*.txt);;CSV (*.csv)",

        )

        if not selected:

            return

        destination = Path(selected)

        suffix = destination.suffix.lower().lstrip(".")

        if suffix in SUPPORTED_FORMATS:

            export_format = suffix

        elif "JSON" in selected_filter:

            export_format = "json"

        elif "Text" in selected_filter:

            export_format = "txt"

        elif "CSV" in selected_filter:

            export_format = "csv"

        else:

            self.window.show_toast("Hãy chọn định dạng JSON, TXT hoặc CSV.", "error")

            return

        if destination.suffix.lower() != f".{export_format}":

            destination = destination.with_suffix(f".{export_format}")



        self._exporting_conversations.add(thread_id)

        task = _ConversationExportTask(

            self.storage,

            self.account_id,

            thread_id,

            destination,

            export_format,

            self.conversationExportFinished.emit,

        )

        self._export_pool.start(task)

        self.window.show_toast("Đang xuất toàn bộ hội thoại từ archive cục bộ…", "info")



    def _on_conversation_export_finished(self, thread_id: str, error_code: str, destination: str) -> None:

        self._exporting_conversations.discard(thread_id)

        if self._closed:

            return

        if not error_code:

            self.window.show_toast(f"Đã xuất hội thoại: {destination}", "success")

            return

        messages = {

            "not_found": "Không tìm thấy hội thoại trong archive.",

            "invalid_format": "Định dạng xuất không được hỗ trợ.",

            "invalid_destination": "Không thể ghi vào đường dẫn đã chọn.",

            "write_failed": "Không ghi được tệp. Hãy kiểm tra quyền truy cập và dung lượng ổ đĩa.",

            "export_failed": "Không thể xuất hội thoại. Vui lòng thử lại.",

        }

        LOG.warning("Xuất hội thoại thất bại: %s", error_code)

        self.window.show_toast(messages.get(error_code, "Không thể xuất hội thoại."), "error")



    def open_data_dir(self) -> None:

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.root.resolve())))



    def retry_one_media(self, media_id: str) -> None:

        if self.media_service.retry_one(media_id):

            self.window.show_toast("Đã đưa tệp vào hàng đợi thử lại.", "info")

            self._counts_timer.start()



    def retry_media(self) -> None:

        count = self.media_service.retry_failed()

        self.window.show_toast(f"Đã đưa {count} tệp vào hàng đợi thử lại.", "info")

        self._counts_timer.start()



    def apply_settings(self, changes: dict[str, Any]) -> None:

        self.config.update(changes)

        self.media_settings.image_limit = int(changes["imageLimit"])

        self.media_settings.file_limit = int(changes["fileLimit"])

        self.media_settings.video_limit = int(changes["videoLimit"])

        self._save_config()

        self.window.show_toast("Đã lưu giới hạn tải media.", "info")



    def _on_remote_media_download(self, media_id: str) -> None:

        if self._closed:

            return

        if not self.media_service.retry_one(media_id):

            self.media_service.enqueue([media_id])

        self.window.show_toast("Đã nhận yêu cầu tải tệp về máy.", "info")



    def _on_remote_command(self, action: str) -> None:

        state = str(self._capture_state.get("state") or "stopped")

        supervisor_connected = bool(self.supervisor and self.supervisor.is_connected())

        active = supervisor_connected or state in {

            "online",

            "listening",

            "starting",

            "restoring",

            "connecting",

            "authenticating",

            "reconnecting",

        }

        if action == "connect" and not active:

            self.connect_zalo()

        elif action == "disconnect" and (active or state == "stopping"):

            self.disconnect_zalo()



    def _on_remote_settings(self, request: dict[str, Any]) -> None:

        try:

            self.apply_settings(request["changes"])

        except Exception as error:

            LOG.error("Không lưu được cài đặt remote: %s", type(error).__name__)

            self.remote.complete_settings(str(request["requestId"]), "Không thể ghi cài đặt trên máy Windows.")

            return

        self.remote.complete_settings(str(request["requestId"]))



    def enable_remote(self) -> None:

        if self.tunnel and self.tunnel.running:

            return

        if not self.remote.available:

            message = self.remote.unavailable_message

            self.window.remote_page.set_status("error", message)

            self.window.show_toast(message, "error")

            return

        binary = self.paths.cloudflared_binary

        if not binary:

            message = "Chưa tìm thấy cloudflared. Cài Cloudflare Tunnel hoặc đặt NOTISTALKER_CLOUDFLARED rồi thử lại."

            self.window.remote_page.set_status("error", message)

            self.window.show_toast(message, "error")

            return

        try:

            self.remote.start()

        except Exception as error:

            LOG.error("Không mở được cổng remote: %s", type(error).__name__)

            self.window.remote_page.set_status("error", self.remote.unavailable_message or "Không thể mở kết nối điện thoại trên máy này.")

            return

        tunnel = CloudflareTunnel(binary, self.remote.port, self)

        tunnel.urlReady.connect(self._on_tunnel_url)

        tunnel.statusChanged.connect(self.window.remote_page.set_status)

        tunnel.failed.connect(self._on_tunnel_failed)

        self.tunnel = tunnel

        self.window.remote_page.set_status("starting", "Đang tạo liên kết Cloudflare Quick Tunnel...")

        tunnel.start()



    def _on_tunnel_url(self, public_url: str) -> None:

        token = self.remote.create_pairing()

        pairing_url = self.remote.pairing_url(public_url, token)

        self.window.remote_page.set_pairing(pairing_url, self.remote.pairing_expires_at())

        self.window.remote_page.set_status("online", "Điện thoại có thể quét mã QR để kết nối.")

        self.window.show_toast("Đã tạo liên kết Cloudflare riêng tư.", "success")



    def _on_tunnel_failed(self, code: str, message: str) -> None:

        LOG.error("Cloudflare Tunnel dừng: %s", code)

        tunnel = self.tunnel

        self.tunnel = None

        if tunnel:

            process = tunnel.process

            if process and process.state() != QProcess.NotRunning:

                process.blockSignals(True)

                process.kill()

                process.waitForFinished(3000)

            tunnel.deleteLater()

        self.window.remote_page.clear_pairing()

        self.window.remote_page.set_status("error", message)

        self.window.show_toast(message, "error")



    def disable_remote(self) -> None:

        if self.tunnel:

            self.tunnel.stop()

            self.tunnel.deleteLater()

            self.tunnel = None

        self.window.remote_page.clear_pairing()

        self.window.remote_page.set_status("stopped", "Đã tắt truy cập từ điện thoại. Dữ liệu vẫn lưu cục bộ.")

        self.window.show_toast("Đã tắt truy cập từ điện thoại.", "info")



    def refresh_remote_pairing(self) -> None:

        if not self.tunnel or not self.tunnel.url:

            self.window.show_toast("Hãy bật truy cập điện thoại trước.", "warning")

            return

        token = self.remote.create_pairing()

        self.window.remote_page.set_pairing(

            self.remote.pairing_url(self.tunnel.url, token),

            self.remote.pairing_expires_at(),

        )

        self.window.show_toast("Đã tạo mã ghép mới.", "info")



    def copy_remote_link(self) -> None:

        page = self.window.remote_page

        url = str(getattr(page, "_pairing_url", "") or page.link_edit.text()).strip()

        if not url:

            self.window.show_toast("Chưa có liên kết để sao chép.", "warning")

            return

        QApplication.clipboard().setText(url)

        self.window.show_toast("Đã sao chép liên kết ghép thiết bị.", "info")



    def revoke_remote_device(self, device_id: str) -> None:

        if not device_id:

            return

        answer = QMessageBox.question(

            self.window,

            "Thu hồi thiết bị",

            "Thu hồi quyền truy cập của thiết bị này? Dữ liệu đã lưu sẽ không bị xóa.",

            QMessageBox.Yes | QMessageBox.No,

            QMessageBox.No,

        )

        if answer != QMessageBox.Yes:

            return

        self.remote.revoke(device_id)

        self.window.remote_page.set_devices(self.remote.devices())

        self.window.show_toast("Đã thu hồi thiết bị.", "info")



    def revoke_all_remote(self) -> None:

        answer = QMessageBox.question(

            self.window,

            "Thu hồi thiết bị",

            "Thu hồi quyền truy cập của tất cả điện thoại? Dữ liệu đã lưu sẽ không bị xóa.",

            QMessageBox.Yes | QMessageBox.No,

            QMessageBox.No,

        )

        if answer != QMessageBox.Yes:

            return

        self.remote.revoke_all()

        self.window.remote_page.clear_pairing()

        self.window.show_toast("Đã thu hồi tất cả thiết bị. Hãy tạo mã QR mới nếu cần.", "info")



    def _on_verification_done(self, count: int, problems: object) -> None:

        self.window.settings_page.set_verification(count, problems)

        self._compute_disk_usage_async(force_scan=True)



    def verify_archive(self) -> None:

        self.window.settings_page.verification_label.setText("Đang kiểm tra checksum...")



        def worker() -> None:

            try:

                count, problems = self.media_service.verify_archive()

                self.verificationDone.emit(count, problems)

            except Exception as error:

                self.verificationDone.emit(1, [type(error).__name__])



        threading.Thread(target=worker, name="notistalker-verify", daemon=True).start()



    def _effective_ai_settings(self, thread_id: str = "") -> AiSettings:

        if not thread_id:

            return self.ai_settings

        data = self.ai_settings.to_dict()

        data.pop("features", None)

        data.update(self._thread_feature_overrides(self.ai_settings))

        overrides = self.storage.get_ai_conversation_settings(self.account_id, thread_id)

        for key, value in overrides.items():

            if value is None:

                continue

            data[key] = value

            if "_" in key:

                head, *tail = key.split("_")

                camel = head + "".join(part[:1].upper() + part[1:] for part in tail if part)

                data[camel] = value

        return AiSettings.from_dict(data)



    @staticmethod

    def _thread_feature_overrides(settings: AiSettings) -> dict[str, Any]:

        return {

            "soul_prompt": settings.soul_prompt,

            "memory_prompt": settings.memory_prompt,

            "scope_prompt": settings.scope_prompt,

            "system_prompts": settings.system_prompts,

            "memory_enabled": settings.memory_enabled,

            "memory_auto_learn": settings.memory_auto_learn,

            "memory_group_member_replies": settings.memory_group_member_replies,

            "memory_limit": settings.memory_limit,

            "context_compression_enabled": settings.context_compression_enabled,

            "context_compression_threshold": settings.context_compression_threshold,

            "context_recent_messages": settings.context_recent_messages,

            "google_search_enabled": settings.google_search_enabled,

            "google_search_cx": settings.google_search_cx,

            "google_search_limit": settings.google_search_limit,

            "alerts_enabled": settings.alerts_enabled,

            "alerts_windows_notifications": settings.alerts_windows_notifications,

            "alerts_ai_classification": settings.alerts_ai_classification,

            "alerts_quiet_hours": settings.alerts_quiet_hours,

            "alerts_cooldown_seconds": settings.alerts_cooldown_seconds,

            "alerts_keywords": settings.alerts_keywords,

            "archive_search_enabled": settings.archive_search_enabled,

            "archive_search_auto_index": settings.archive_search_auto_index,

            "archive_search_include_archived": settings.archive_search_include_archived,

            "archive_search_include_hidden": settings.archive_search_include_hidden,

            "archive_search_limit": settings.archive_search_limit,

            "media_understanding_enabled": settings.media_understanding_enabled,

            "media_auto_ocr": settings.media_auto_ocr,

            "media_page_limit": settings.media_page_limit,

            "media_max_file_mb": settings.media_max_file_mb,

            "sticker_enabled": settings.sticker_enabled,

            "sticker_max_per_reply": settings.sticker_max_per_reply,

            "companion_mode": settings.companion_mode,

            "companion_debounce_ms": settings.companion_debounce_ms,

            "companion_humanizer_enabled": settings.companion_humanizer_enabled,

            "companion_shadow_profiler_enabled": settings.companion_shadow_profiler_enabled,

            "shadow_profiler_provider": settings.shadow_profiler_provider,

            "shadow_profiler_base_url": settings.shadow_profiler_base_url,

            "shadow_profiler_model": settings.shadow_profiler_model,

            "companion_strict_budget": settings.companion_strict_budget,

            "companion_budget_tokens": settings.companion_budget_tokens,

            "reasoning_model": settings.reasoning_model,

            "thinking_mode": settings.thinking_mode,

            "thinking_effort": settings.thinking_effort,

            "allow_cloud_text": settings.allow_cloud_text,

            "allow_cloud_vision": settings.allow_cloud_vision,

        }



    def _memory_items_for_page(self, thread_id: str) -> list[dict[str, Any]]:

        memories = self.storage.list_ai_memories(

            self.account_id,

            thread_id=thread_id or None,

            status="active",

            limit=200,

        )

        conversations = {

            str(item.get("thread_id") or ""): item

            for item in self.storage.list_conversations(self.account_id)

        }

        member_names: dict[tuple[str, str], str] = {}

        for memory in memories:

            memory_thread = str(memory.get("thread_id") or "")

            user_id = str(memory.get("user_id") or "")

            if user_id and (memory_thread, user_id) not in member_names:

                members = self.storage.list_group_members(self.account_id, memory_thread)

                member = next((item for item in members if str(item.get("user_id") or "") == user_id), None)

                if member:

                    member_names[(memory_thread, user_id)] = str(

                        member.get("display_name") or member.get("zalo_name") or user_id

                    )

        for memory in memories:

            memory_thread = str(memory.get("thread_id") or "")

            user_id = str(memory.get("user_id") or "")

            conversation = conversations.get(memory_thread) or {}

            memory["thread_name"] = str(conversation.get("name") or conversation.get("resolved_name") or memory_thread)

            memory["subject_name"] = member_names.get((memory_thread, user_id), user_id) if user_id else memory["thread_name"]

            sources = self.storage.list_ai_memory_sources(self.account_id, str(memory["memory_id"]))

            if sources:

                source = sources[0]

                memory["source"] = {"message_id": str(source.get("message_id") or "")}

                memory["source_message_id"] = str(source.get("message_id") or "")

            elif not memory.get("source_count"):

                memory["source"] = "Do người dùng thêm"

        return memories



    def _reload_ai_page(self, thread_id: str = "") -> None:

        secrets_data = self.ai_secrets.load()

        primary_key = secrets_data.get("apiKey", "")

        fallback_key = secrets_data.get("fallbackApiKey", "")

        shadow_key = secrets_data.get("shadowProfilerApiKey", "")

        settings = self._effective_ai_settings(thread_id)

        self.window.ai_page.load_settings(

            settings,

            has_api_key=bool(primary_key),

            masked_api_key=mask_api_key(primary_key),

            has_fallback_api_key=bool(fallback_key),

            masked_fallback_api_key=mask_api_key(fallback_key),

            has_shadow_api_key=bool(shadow_key),

            masked_shadow_api_key=mask_api_key(shadow_key),

        )

        self.window.set_windows_notifications_enabled(settings.alerts_windows_notifications)

        self._refresh_ai_memory_views(thread_id)

        self._refresh_ai_sticker_views()

        self.window.ai_page.set_google_settings(

            settings.google_search_enabled,

            bool(secrets_data.get("googleApiKey")),

            str(settings.google_search_cx or secrets_data.get("googleSearchCx") or ""),

        )


    def face_status(self) -> dict[str, Any]:
        return {**self.face_identity.status(), "configured_enabled": bool(self.ai_settings.face_enabled)}

    def set_face_enabled(self, enabled: bool) -> dict[str, Any]:
        self.apply_ai_settings({**self.ai_settings.to_dict(), "faceEnabled": bool(enabled)}, notify=False)
        return self.face_status()

    def set_face_threshold(self, value: Any) -> dict[str, Any]:
        threshold = self.face_identity.set_threshold(value)
        self.apply_ai_settings({**self.ai_settings.to_dict(), "faceSimilarityThreshold": threshold}, notify=False)
        return self.face_status()

    def set_face_auto_label(self, enabled: bool) -> dict[str, Any]:
        self.apply_ai_settings({**self.ai_settings.to_dict(), "faceAutoLabel": bool(enabled)}, notify=False)
        return self.face_status()

    def list_face_clusters(self, **kwargs) -> dict[str, Any]:
        return self.face_identity.list_clusters(self.account_id, **kwargs)

    def get_face_cluster(self, cluster_id: int) -> dict[str, Any] | None:
        return self.face_identity.get_cluster(self.account_id, cluster_id)

    def label_face_cluster(self, cluster_id: int, user_id: str, display_name: str) -> dict[str, Any]:
        return self.face_identity.label_cluster(self.account_id, cluster_id, user_id, display_name)

    def resolve_face_suggestion(self, suggestion_id: str, accept: bool) -> dict[str, Any]:
        return self.face_identity.resolve_suggestion(self.account_id, suggestion_id, accept)

    def delete_face_cluster(self, cluster_id: int) -> dict[str, Any]:
        return self.face_identity.delete_cluster(self.account_id, cluster_id)

    def face_crop_path(self, observation_id: str) -> Path:
        return self.face_identity.crop_file(self.account_id, observation_id)

    def _refresh_face_views(self) -> None:
        if not hasattr(self.window, "ai_page"):
            return
        page = self.window.ai_page.face_page
        page.set_status(self.face_status())
        page.set_clusters(self.list_face_clusters(
            search=page.search_input.text(),
            filter_name=page.filter_value(),
            limit=100,
            offset=0,
        ))
        if page.selected_cluster_id:
            page.set_cluster_detail(self.get_face_cluster(page.selected_cluster_id))

    def _face_action(self, action, *args) -> None:
        try:
            action(*args)
        except (OSError, ValueError, RuntimeError) as error:
            self.window.show_toast(f"Face AI: {error}", "error")
        self._refresh_face_views()

    def _resolve_ai_keys(self, payload: dict[str, Any] | None = None) -> tuple[str, str]:

        stored = self.ai_secrets.load()

        primary_key = stored.get("apiKey", "")

        fallback_key = stored.get("fallbackApiKey", "")

        if isinstance(payload, dict):

            if "apiKey" in payload:

                primary_key = str(payload.get("apiKey") or "").strip()

            if "fallbackApiKey" in payload:

                fallback_key = str(payload.get("fallbackApiKey") or "").strip()

        return primary_key, fallback_key



    def apply_ai_settings(self, payload: dict[str, Any], *, notify: bool = True) -> None:

        clean_payload = dict(payload)

        for camel, snake, current in (

            ("soulPrompt", "soul_prompt", self.ai_settings.soul_prompt),

            ("memoryPrompt", "memory_prompt", self.ai_settings.memory_prompt),

            ("scopePrompt", "scope_prompt", self.ai_settings.scope_prompt),

            ("systemPrompts", "system_prompts", self.ai_settings.system_prompts),

            ("promptPresets", "prompt_presets", self.ai_settings.prompt_presets),

            ("promptHistory", "prompt_history", self.ai_settings.prompt_history),

            ("activePromptPreset", "active_prompt_preset", self.ai_settings.active_prompt_preset),

        ):

            if camel not in clean_payload and snake not in clean_payload:

                clean_payload[camel] = current

        settings = AiSettings.from_dict(clean_payload)

        thread_id = str(clean_payload.get("scopeThreadId") or "")

        if thread_id:

            self.storage.set_ai_conversation_settings(

                self.account_id,

                thread_id,

                self._thread_feature_overrides(settings),

            )

            self._reload_ai_page(thread_id)

            if notify:

                self.window.show_toast("Đã lưu cấu hình AI cho hội thoại này.", "success")

            return



        before_snapshot = snapshot_from_settings(self.ai_settings)

        new_snapshot = snapshot_from_settings(settings)

        if new_snapshot != before_snapshot:

            settings.prompt_history = append_prompt_history(

                self.ai_settings.prompt_history or settings.prompt_history,

                before_snapshot,

                "Lưu thay đổi prompt",

            )

        else:

            settings.prompt_history = normalize_prompt_history(

                self.ai_settings.prompt_history or settings.prompt_history

            )

        self.ai_settings = settings

        self.config["ai"] = settings.to_dict()

        self._save_config()

        self.face_identity.set_threshold(settings.face_similarity_threshold)
        self.face_identity.set_auto_label(settings.face_auto_label)
        self.face_identity.set_enabled(settings.face_enabled)

        api_key_arg = str(clean_payload["apiKey"]) if "apiKey" in clean_payload else None

        fb_key_arg = str(clean_payload["fallbackApiKey"]) if "fallbackApiKey" in clean_payload else None

        google_key_arg = str(clean_payload["googleApiKey"]) if "googleApiKey" in clean_payload else None

        shadow_key_arg = (

            str(clean_payload["shadowProfilerApiKey"]) if "shadowProfilerApiKey" in clean_payload else None

        )

        if (

            api_key_arg is not None

            or fb_key_arg is not None

            or shadow_key_arg is not None

            or google_key_arg is not None

        ):

            self.ai_secrets.save(

                api_key=api_key_arg,

                fallback_api_key=fb_key_arg,

                shadow_profiler_api_key=shadow_key_arg,

                google_api_key=google_key_arg,

            )



        self._reload_ai_page()

        self.chat_view.set_ai_commands_hint(format_commands(settings.commands))

        if notify:

            self.window.show_toast("Đã lưu cấu hình Trợ lý AI.", "success")



    def _on_ai_scope_changed(self, thread_id: str) -> None:

        if self._closed:

            return

        self._reload_ai_page(thread_id)



    def _on_reset_ai_scope(self, thread_id: str) -> None:

        if self._closed or not thread_id:

            return

        self.storage.reset_ai_conversation_settings(self.account_id, thread_id)

        self._reload_ai_page(thread_id)

        self.window.show_toast("Đã trả cài đặt AI về mặc định toàn cục.", "success")



    def _on_ai_settings_requested(self, thread_id: str) -> None:

        if self._closed or not thread_id:

            return

        conversations = self.storage.list_conversations(self.account_id)

        self.window.ai_page.set_conversation_options(conversations)

        self.window.ai_page.set_scope(thread_id)

        self._reload_ai_page(thread_id)

        self.window.select_page(4)



    def _on_thread_ai_toggled(self, thread_id: str, enabled: bool) -> None:

        if self._closed or not thread_id:

            return

        self.storage.set_conversation_ai_enabled(self.account_id, thread_id, enabled)

        self.chat_view.set_conversation_ai_enabled(thread_id, enabled)

        cmds = format_commands(self.ai_settings.commands)

        if enabled:

            if not self.ai_settings.enabled:

                self.window.show_toast(

                    "Đã bật AI cho hội thoại này. Lưu ý: AI toàn cục trong tab Trợ lý AI đang TẮT.",

                    "warning",

                )

            else:

                self.window.show_toast(

                    f"Đã bật AI cho hội thoại (kích hoạt bằng: {cmds}).",

                    "success",

                )

        else:

            self.window.show_toast("Đã tắt AI cho hội thoại này.", "info")



    def test_ai_connection(self, payload: dict[str, Any]) -> None:

        if self._closed:

            return

        is_fallback = bool(payload.get("isFallback"))

        settings = AiSettings.from_dict(payload)

        primary_key, fallback_key = self._resolve_ai_keys(payload)

        provider = settings.fallback_provider if is_fallback else settings.provider

        model = settings.fallback_model if is_fallback else settings.model

        base_url = settings.fallback_base_url if is_fallback else settings.base_url

        if is_fallback:

            key = fallback_key

            if (not key or not is_key_compatible(key, provider)) and provider == settings.provider:

                if is_key_compatible(primary_key, provider):

                    key = primary_key

        else:

            key = primary_key



        ping_settings = replace(settings, provider=provider, model=model, base_url=base_url)



        def task() -> None:

            try:

                res = self.ai_engine.test_connection(settings=ping_settings, api_key=key)

                if not res.get("ok"):

                    if not self._closed:

                        self.aiPingFinished.emit(is_fallback, False, str(res.get("error") or "Kết nối thất bại."))

                    return

                msg = f"Kết nối OK ({res.get('latencyMs')}ms)"

                if not self._closed:

                    self.aiPingFinished.emit(is_fallback, True, msg)

            except Exception as error:

                if not self._closed:

                    self.aiPingFinished.emit(is_fallback, False, str(error))



        self._ai_pool.start(_AiCallableTask(task))



    def _on_ai_ping_finished(self, is_fallback: bool, ok: bool, message: str) -> None:

        if self._closed:

            return

        self.window.ai_page.set_ping_result(is_fallback, ok, "Thành công" if ok else "Lỗi")

        self.window.show_toast(message, "success" if ok else "error")



    def scan_ai_models(self, payload: dict[str, Any]) -> None:

        if self._closed:

            return

        is_fallback = bool(payload.get("isFallback"))

        settings = AiSettings.from_dict(payload)

        primary_key, fallback_key = self._resolve_ai_keys(payload)

        provider = settings.fallback_provider if is_fallback else settings.provider

        base_url = settings.fallback_base_url if is_fallback else settings.base_url

        key = fallback_key if is_fallback else primary_key

        if is_fallback and not key and provider == settings.provider:

            key = primary_key



        def task() -> None:

            result = self.ai_engine.fetch_models(provider=provider, api_key=key, base_url=base_url)

            if not self._closed:

                self.aiModelsScanned.emit(

                    is_fallback,

                    result.get("models") or CURATED_MODELS.get(provider, []),

                    bool(result.get("isLive", result.get("ok"))),

                )



        self._ai_pool.start(_AiCallableTask(task))



    def _on_ai_models_scanned(self, is_fallback: bool, models: object, is_live: bool) -> None:

        if self._closed:

            return

        model_list = list(models) if isinstance(models, list) else []

        self.window.ai_page.set_scanned_models(is_fallback, model_list, is_live)

        if is_live:

            self.window.show_toast(f"Đã tải {len(model_list)} model trực tiếp từ nhà cung cấp.", "success")

        else:

            self.window.show_toast("Đang hiển thị danh sách model mặc định.", "info")



    def _simulation_attachment_evidence(

        self,

        attachments: Any,

        settings: AiSettings,

    ) -> tuple[list[dict[str, str]], list[tuple[bytes, str]]]:

        if attachments is None:

            return [], []

        if not isinstance(attachments, (list, tuple)):

            raise ValueError("Danh sách tệp đính kèm không hợp lệ.")

        paths: list[Path] = []

        seen: set[str] = set()

        for raw_path in attachments:

            if not isinstance(raw_path, (str, os.PathLike)):

                raise ValueError("Đường dẫn tệp đính kèm không hợp lệ.")

            try:

                path = Path(raw_path).expanduser().resolve()

            except (OSError, RuntimeError, ValueError) as error:

                raise ValueError("Không thể đọc đường dẫn tệp đính kèm.") from error

            key = str(path).casefold()

            if key in seen:

                continue

            seen.add(key)

            paths.append(path)

        if len(paths) > _PLAYGROUND_ATTACHMENT_LIMIT:

            raise ValueError(f"Chỉ được đính kèm tối đa {_PLAYGROUND_ATTACHMENT_LIMIT} tệp mỗi lần.")



        limits = ExtractionLimits(

            max_bytes=settings.media_max_file_mb * 1024 * 1024,

            max_pages=settings.media_page_limit,

            max_ocr_pages=settings.media_page_limit,

        )

        local_vision = self._is_local_ai_endpoint(settings.provider, settings.base_url)

        evidence: list[dict[str, str]] = []

        images: list[tuple[bytes, str]] = []

        total_image_bytes = 0

        for path in paths:

            suffix = path.suffix.casefold()

            if suffix not in SUPPORTED_MEDIA_SUFFIXES:

                raise ValueError(f"{path.name}: định dạng chưa được hỗ trợ.")

            try:

                size = path.stat().st_size

            except OSError as error:

                raise ValueError(f"{path.name}: không thể đọc tệp.") from error

            if not path.is_file() or size <= 0:

                raise ValueError(f"{path.name}: tệp rỗng hoặc không phải tệp thường.")

            if size > limits.max_bytes:

                raise ValueError(f"{path.name}: vượt quá {settings.media_max_file_mb} MB.")



            vision_mime = _PLAYGROUND_VISION_MIME_TYPES.get(suffix, "")

            can_use_vision = vision_mime in ALLOWED_IMAGE_MIME_TYPES and (

                settings.allow_cloud_vision or local_vision

            )

            extracted_text = ""

            try:

                result = extract_text(

                    path,

                    limits=limits,

                    timeout_seconds=120.0,

                    enable_ocr=settings.media_auto_ocr,

                )

            except RuntimeUnavailableError as error:

                if not can_use_vision or error.runtime == "Pillow":

                    reason = (

                        "thiếu bộ OCR cục bộ. Hãy cài runtime OCR hoặc bật quyền cloud vision cho ảnh"

                        if suffix in _PLAYGROUND_IMAGE_SUFFIXES

                        else "thiếu bộ xử lý tài liệu cục bộ"

                    )

                    raise ValueError(f"{path.name}: {reason}.") from error

            except MediaUnderstandingError as error:

                reason = {

                    "unsupported_type": "định dạng chưa được hỗ trợ",

                    "input_too_large": "tệp vượt giới hạn",

                    "page_text_too_large": "nội dung vượt giới hạn",

                    "content_type_mismatch": "nội dung tệp không khớp định dạng",

                    "mime_extension_mismatch": "nội dung tệp không khớp định dạng",

                    "mime_mismatch": "nội dung tệp không khớp định dạng",

                    "invalid_image": "nội dung ảnh không hợp lệ",

                    "corrupt_input": "nội dung tệp không hợp lệ",

                }.get(error.code, "không thể trích xuất nội dung")

                raise ValueError(f"{path.name}: {reason}.") from error

            except OSError as error:

                raise ValueError(f"{path.name}: không thể đọc tệp.") from error

            else:

                page_parts: list[str] = []

                for page in result.pages:

                    page_text = str(page.text or "").strip()

                    if not page_text:

                        continue

                    label = f"Trang {page.page_number}: " if result.page_count > 1 else ""

                    page_parts.append(label + page_text)

                extracted_text = "\n".join(page_parts).strip()



            parts: list[str] = []

            if extracted_text:

                if len(extracted_text) > _PLAYGROUND_ATTACHMENT_TEXT_CHARS:

                    extracted_text = (

                        extracted_text[:_PLAYGROUND_ATTACHMENT_TEXT_CHARS]

                        + "\n[Nội dung tệp đã được rút gọn để vừa ngữ cảnh AI.]"

                    )

                parts.append(extracted_text)

            if can_use_vision:

                try:

                    image_bytes = path.read_bytes()

                except OSError as error:

                    raise ValueError(f"{path.name}: không thể đọc dữ liệu ảnh.") from error

                valid_image = (

                    (vision_mime == "image/png" and image_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

                    or (vision_mime == "image/jpeg" and image_bytes.startswith(b"\xff\xd8\xff"))

                    or (vision_mime == "image/gif" and image_bytes.startswith((b"GIF87a", b"GIF89a")))

                    or (

                        vision_mime == "image/webp"

                        and len(image_bytes) >= 12

                        and image_bytes.startswith(b"RIFF")

                        and image_bytes[8:12] == b"WEBP"

                    )

                )

                if not valid_image or len(image_bytes) != size:

                    raise ValueError(f"{path.name}: nội dung ảnh không hợp lệ.")

                if len(image_bytes) > MAX_IMAGE_BYTES or total_image_bytes + len(image_bytes) > MAX_TOTAL_IMAGE_BYTES:

                    parts.append("Ảnh vượt giới hạn vision; chỉ dùng OCR nếu có.")

                else:

                    images.append((image_bytes, vision_mime))

                    total_image_bytes += len(image_bytes)

                    parts.append("Vision: ảnh được đính kèm trực tiếp để phân tích.")

            elif vision_mime:

                parts.append("Vision chưa được bật; chỉ dùng OCR, không được nói là đã xem trực tiếp ảnh.")

            elif suffix in _PLAYGROUND_IMAGE_SUFFIXES:

                parts.append("Định dạng ảnh này chỉ hỗ trợ OCR cục bộ, không gửi vision trực tiếp.")

            if not parts:

                parts.append("Không trích xuất được văn bản từ tệp; không được bịa nội dung.")

            evidence.append({

                "source": f"attachment:{path.name}",

                "locator": path.name,

                "content": "\n".join(parts),

            })

        return evidence, images



    def simulate_ai(self, payload: dict[str, Any]) -> None:

        if self._closed:

            return

        settings = AiSettings.from_dict(payload)

        primary_key, fallback_key = self._resolve_ai_keys(payload)

        raw_message = str(payload.get("message") or "").strip()

        extracted = extract_ai_command(raw_message, settings.commands)

        query = extracted[1] if extracted else raw_message

        attachments = payload.get("attachments")

        scope_thread_id = str(payload.get("scopeThreadId") or "").strip()

        if not query.strip() and attachments:

            query = "Hãy phân tích các tệp đính kèm."



        def task() -> None:

            try:

                attachment_evidence, images = self._simulation_attachment_evidence(attachments, settings)

                evidence = [*attachment_evidence, *self._google_search_evidence(query, settings)]

                history: list[dict[str, Any]] = []

                memory_context: list[dict[str, Any]] | None = None

                customer_context: dict[str, Any] = {

                    "thread_name": "Thử nghiệm",

                    "is_group": False,

                    "sender_name": "Bạn",

                }

                if scope_thread_id:

                    conversation = self.storage.get_conversation(self.account_id, scope_thread_id) or {}

                    is_group = conversation.get("kind") == "group"

                    thread_kind = "group" if is_group else "user"

                    recent, context_summary = self._prepare_ai_context(scope_thread_id, settings)

                    history = list(recent)

                    if context_summary is None:

                        history = history[-settings.history_limit :] if settings.history_limit > 0 else []

                    history = self._with_face_context(self._format_ai_history(history, is_group=is_group))

                    recent_message_ids = {str(item.get("message_id") or "") for item in history}

                    retrieval_query = self._ask_context_query(query, history)

                    retrieval_before = self._message_sort_key(history[0]) if history else (

                        self._message_sort_key(recent[0]) if recent else None

                    )

                    group_purpose, participants = self._collect_thread_members(

                        scope_thread_id, thread_kind, recent

                    )

                    board_items = self._thread_board_context(scope_thread_id, thread_kind)

                    memory_context = self._memory_context_for_reply(

                        scope_thread_id,

                        "",

                        settings,

                        recent_messages=recent,

                        query=query,

                    )

                    customer_context = {

                        "thread_name": str(conversation.get("name") or scope_thread_id),

                        "is_group": is_group,

                        "sender_name": "Người thử nghiệm" if is_group else "Bạn",

                        "group_purpose": group_purpose,

                        "participants": participants,

                        "board_items": board_items,

                    }

                    if context_summary and context_summary.get("summary"):

                        evidence.insert(len(attachment_evidence), {

                            "source": f"context-summary:{scope_thread_id}",

                            "content": str(context_summary.get("summary") or ""),
                            "event_at_ms": context_summary.get("coverage_event_at_ms") or 0,
                            "received_at_ms": context_summary.get("coverage_received_at_ms") or 0,

                        })

                    evidence.extend(self._ask_local_evidence(

                        scope_thread_id,

                        retrieval_query,

                        settings,

                        "",

                        recent_message_ids=recent_message_ids,

                        before=retrieval_before,

                    ))

                    sim_tools, sim_executor = self._chat_context_and_weakness_tools_for_reply(

                        thread_id=scope_thread_id,

                        thread_kind=thread_kind,

                        message_id="",

                        sender_id="",

                        sender_name=str(customer_context["sender_name"]),

                        recent_messages=recent,

                        settings=settings,

                        allow_weakness_send=False,

                    )

                else:

                    sim_tools, sim_executor = None, None

                reply_result = self.ai_engine.generate_reply(

                    settings=settings,

                    api_key=primary_key,

                    fallback_api_key=fallback_key,

                    query=query,

                    history=history,

                    customer_context=customer_context,

                    memory_context=memory_context,

                    untrusted_evidence=evidence,

                    images=images,

                    allow_cloud=settings.allow_cloud_vision,

                    tools=sim_tools,

                    tool_executor=sim_executor,

                )

                if isinstance(reply_result, dict):

                    chunks = reply_result.get("chunks") or []

                else:

                    chunks = list(reply_result or [])

                reply = "\n\n".join(chunks) if chunks else "(AI không trả về nội dung)"

                if isinstance(reply_result, dict):

                    trace_lines = [
                        f"{event.get('name')} ({event.get('phase')})"
                        for event in (reply_result.get("tool_trace") or [])
                        if isinstance(event, dict) and event.get("phase") != "running"
                    ][:6]

                    warnings = [str(item) for item in (reply_result.get("prompt_warnings") or []) if str(item)]

                    prefix_parts: list[str] = []

                    if trace_lines:
                        prefix_parts.append("Tool: " + ", ".join(trace_lines))

                    if warnings:
                        prefix_parts.append("⚠️ " + " ".join(warnings))

                    if prefix_parts:
                        reply = "\n".join(prefix_parts) + "\n\n" + reply

                if not self._closed:
                    self.aiSimulationFinished.emit(True, reply)

            except Exception as error:

                if not self._closed:

                    self.aiSimulationFinished.emit(False, str(error))



        self._ai_pool.start(_AiCallableTask(task))



    def _on_ai_simulation_finished(self, ok: bool, text: str) -> None:

        if not self._closed:

            self.window.ai_page.append_simulation_result(ok, text)



    @staticmethod

    def _is_local_ai_endpoint(provider: str, base_url: str = "") -> bool:

        return AiEngine._is_local_endpoint(provider, base_url)



    def _local_text_settings(self, settings: AiSettings) -> AiSettings:

        if settings.allow_cloud_text:

            return settings

        if not self._is_local_ai_endpoint(settings.provider, settings.base_url):

            raise ValueError("Hãy bật quyền cloud text hoặc chọn Ollama/endpoint cục bộ để hỏi AI.")

        if settings.fallback_enabled and not self._is_local_ai_endpoint(

            settings.fallback_provider,

            settings.fallback_base_url,

        ):

            settings = replace(settings, fallback_enabled=False)

        return settings



    def _format_search_results(self, results: list[dict[str, Any]], query: str = "") -> list[dict[str, Any]]:

        def _fold(value: str) -> str:

            normalized = unicodedata.normalize("NFKD", str(value or ""))

            return "".join(ch for ch in normalized if not unicodedata.combining(ch)).casefold()



        terms = [term for term in (_fold(part) for part in str(query or "").split()) if len(term) >= 2]

        conversations = {

            str(item.get("thread_id") or ""): str(item.get("name") or item.get("resolved_name") or item.get("thread_id") or "")

            for item in self.storage.list_conversations(self.account_id)

        }

        formatted = []

        for result in results:

            item = dict(result)

            thread_id = str(item.get("thread_id") or "")

            sender = str(item.get("sender_name") or item.get("sender_id") or "Không rõ")

            event_at = int(item.get("event_at_ms") or 0)

            when = time.strftime("%d/%m %H:%M", time.localtime(event_at / 1000)) if event_at else ""

            title = " • ".join(part for part in (conversations.get(thread_id, thread_id), sender, when) if part)

            if item.get("source_type") == "media":

                item["kind"] = "Tài liệu"

                media_id = str(item.get("media_id") or item.get("source_id") or "")

                understanding = self.storage.get_media_understanding(self.account_id, media_id) or {}

                matched_page = next(

                    (

                        int(page.get("page_number") or 0)

                        for page in (understanding.get("pages") or [])

                        if terms and any(term in _fold(str(page.get("text") or "")) for term in terms)

                    ),

                    None,

                )

                if matched_page:

                    item["page"] = matched_page

                    item["citation"] = f"[{media_id}:trang {matched_page}]"

                else:

                    item["citation"] = f"[{media_id}]"

            else:

                item["kind"] = "Tin nhắn"

                item["citation"] = f"[{item.get('message_id') or item.get('source_id')}]"

            item["title"] = title

            formatted.append(item)

        return formatted



    def search_archive(self, query: str, thread_id: str = "", *, ask_ai: bool = False) -> None:

        if self._closed:

            return

        cleaned = str(query or "").strip()

        if not cleaned:

            self.aiSearchFinished.emit({"query": "", "ask_ai": ask_ai}, [], "Nhập câu hỏi cần tìm.")

            return

        settings = self._effective_ai_settings(thread_id)

        if not settings.archive_search_enabled:

            self.aiSearchFinished.emit({"query": cleaned, "ask_ai": ask_ai}, [], "Tìm kiếm kho đang tắt.")

            return

        if not ask_ai:

            results = self.storage.search_documents(

                self.account_id,

                cleaned,

                thread_id=thread_id or None,

                include_archived=settings.archive_search_include_archived,

                include_hidden=settings.archive_search_include_hidden,

                limit=settings.archive_search_limit,

            )

            self.aiSearchFinished.emit(

                {"query": cleaned, "ask_ai": False},

                self._format_search_results(results, cleaned),

                "",

            )

            return



        try:

            settings = self._local_text_settings(settings)

        except ValueError:

            results = self.storage.search_documents(

                self.account_id,

                cleaned,

                thread_id=thread_id or None,

                include_archived=settings.archive_search_include_archived,

                include_hidden=settings.archive_search_include_hidden,

                limit=settings.archive_search_limit,

            )

            self.aiSearchFinished.emit(

                {"query": cleaned, "ask_ai": False, "fallback": True},

                self._format_search_results(results, cleaned),

                "",

            )

            return

        primary_key, fallback_key = self._resolve_ai_keys()

        conversations = self.storage.list_conversations(self.account_id)

        allowed_threads = [str(item.get("thread_id") or "") for item in conversations]

        allowed_senders = set(allowed_threads)

        for conversation in conversations:

            if conversation.get("kind") == "group":

                for member in self.storage.list_group_members(

                    self.account_id,

                    str(conversation.get("thread_id") or ""),

                ):

                    allowed_senders.add(str(member.get("user_id") or ""))



        def task() -> None:

            try:

                plan_payload = self.ai_engine.generate_structured(

                    settings=settings,

                    api_key=primary_key,

                    fallback_api_key=fallback_key,

                    prompt=render_system_prompt(

                        "search_planner",

                        settings.system_prompts,

                        question=cleaned,

                    ),

                )

                plan = validate_query_plan(

                    plan_payload,

                    allowed_thread_ids=allowed_threads,

                    allowed_sender_ids=allowed_senders,

                )

                search_query = " ".join(plan.terms) or cleaned

                results = self.storage.search_documents(

                    self.account_id,

                    search_query,

                    thread_id=plan.thread_id or (thread_id or None),

                    sender_id=plan.sender_id,

                    source_type="media" if plan.media_kinds else None,

                    after_ms=plan.date_from_ms,

                    before_ms=plan.date_to_ms,

                    include_archived=settings.archive_search_include_archived,

                    include_hidden=settings.archive_search_include_hidden,

                    limit=plan.limit,

                )

                if results:

                    answer = self.ai_engine.call_with_fallback(

                        settings=settings,

                        api_key=primary_key,

                        fallback_api_key=fallback_key,

                        system_prompt=compile_system_prompt(

                            settings,

                            customer_context={"thread_name": "Kho lưu trữ", "is_group": False},

                            untrusted_evidence=results,

                        ),

                        history=[],

                        user_message=cleaned,

                    ).strip()

                else:

                    answer = "Không tìm thấy nguồn phù hợp trong kho lưu trữ."

                if not self._closed:

                    self.aiSearchFinished.emit(

                        {"query": cleaned, "ask_ai": True, "plan": plan.__dict__, "answer": answer},

                        self._format_search_results(results, search_query),

                        "",

                    )

            except Exception as error:

                if not self._closed:

                    self.aiSearchFinished.emit({"query": cleaned, "ask_ai": True}, [], str(error))



        self._ai_pool.start(_AiCallableTask(task))



    def _refresh_ai_sticker_views(self) -> None:

        if self._closed:

            return

        try:

            items = self.sticker_service.list_items()

        except Exception:

            LOG.debug("Không tải được danh sách sticker.", exc_info=True)

            return

        page = getattr(self.window, "ai_page", None)

        if page is not None:

            page.set_sticker_items(items)



    def _prompt_sticker_emotion(self, title: str) -> str | None:

        emotion, accepted = QInputDialog.getText(

            self.window,

            title,

            "Đặt tên cảm xúc cho sticker (có thể để trống và bật sau):",

        )

        return " ".join(emotion.split())[:60] if accepted else None



    def _on_add_ai_sticker_file(self) -> None:

        if self._closed:

            return

        path, _filter = QFileDialog.getOpenFileName(

            self.window,

            "Thêm sticker cho AI",

            "",

            "Sticker (*.png *.jpg *.jpeg *.webp *.gif)",

        )

        if not path:

            return

        emotion = self._prompt_sticker_emotion("Thêm sticker")

        if emotion is None:

            return

        source_path = Path(path)

        page = getattr(self.window, "ai_page", None)

        sticker_panel = getattr(page, "sticker_panel", None)

        no_bg_check = getattr(sticker_panel, "no_bg_check", None)

        remove_background = bool(no_bg_check.isChecked()) if no_bg_check is not None else True

        try:

            try:

                converted = self.sticker_service.convert(

                    source_path,

                    self.paths.stickers_tmp_dir,

                    remove_background=remove_background,

                )

                saved = self.sticker_service.commit(converted)

            except StickerConversionError as error:

                if error.code == "animated_not_supported" and source_path.suffix.lower() == ".webp":

                    saved = self.sticker_service.import_image(

                        source_path.read_bytes(),

                        source_path.name,

                        source="custom",

                        emotion=emotion,

                        ai_enabled=bool(emotion),

                    )

                else:

                    raise

            self.sticker_service.set_ai(

                str(saved["sticker_id"]),

                emotion=emotion,

                ai_enabled=bool(emotion),

            )

        except Exception as error:

            self.window.show_toast(str(error) or "Không thêm được sticker.", "error")

            return

        self._refresh_ai_sticker_views()

        self.chat_view.refresh_custom_stickers()

        self.window.show_toast("Đã thêm sticker.", "success")



    def _on_open_sticker_editor(self, item: dict[str, Any] | None = None) -> None:

        """Open the 1:1 sticker crop/resize editor dialog for creating or editing a sticker."""

        if self._closed:

            return

        dialog = QDialog(self.window)

        dialog.setWindowTitle("Chỉnh sửa sticker (1:1)" if isinstance(item, dict) else "Tạo & Cắt sticker (1:1)")

        dialog.setModal(True)

        dialog.resize(620, 480)

        layout = QVBoxLayout(dialog)

        layout.setContentsMargins(14, 14, 14, 14)



        creator = StickerCreator(

            self.sticker_service.convert,

            self.paths.stickers_tmp_dir,

            dialog,

        )

        creator.back_button.setText("Đóng")

        creator.set_commit_label("Lưu sticker" if isinstance(item, dict) else "Thêm vào thư viện")

        creator.cancelled.connect(dialog.reject)

        layout.addWidget(creator)



        def on_ready(converted: object) -> None:

            try:

                saved = self.sticker_service.commit(converted)

                if isinstance(item, dict):

                    old_id = str(item.get("sticker_id") or "")

                    emotion = str(item.get("emotion") or "")

                    ai_enabled = bool(item.get("ai_enabled"))

                    new_id = str(saved.get("sticker_id") or "")

                    if emotion or ai_enabled:

                        self.sticker_service.set_ai(new_id, emotion=emotion, ai_enabled=ai_enabled)

                    if old_id and old_id != new_id:

                        self.sticker_service.delete(old_id)

                else:

                    emotion = self._prompt_sticker_emotion("Gán cảm xúc cho sticker")

                    if emotion:

                        self.sticker_service.set_ai(

                            str(saved["sticker_id"]),

                            emotion=emotion,

                            ai_enabled=True,

                        )

            except Exception as error:

                self.window.show_toast(str(error) or "Không lưu được sticker.", "error")

                return

            self._refresh_ai_sticker_views()

            self.chat_view.refresh_custom_stickers()

            self.window.show_toast("Đã lưu sticker 1:1.", "success")

            dialog.accept()



        creator.stickerReady.connect(on_ready)

        if isinstance(item, dict):

            try:

                source_path = self.sticker_service.path_for(item)

            except Exception:

                source_path = Path()

            if source_path.is_file():

                side = StickerLimits.send_side(item.get("width"), item.get("height"))

                creator.load_source(source_path, size=side)

            else:

                self.window.show_toast("Không tìm thấy tệp gốc của sticker này.", "warning")

        dialog.exec()



    def _on_ai_sticker_changed(self, sticker_id: str, emotion: str, ai_enabled: bool) -> None:

        if self._closed or not sticker_id:

            return

        item = self.sticker_service.set_ai(

            sticker_id,

            emotion=emotion,

            ai_enabled=ai_enabled,

        )

        if item is None:

            return

        self._refresh_ai_sticker_views()

        self.chat_view.refresh_custom_stickers()



    def _on_delete_ai_sticker(self, sticker_id: str) -> None:

        if self._closed or not sticker_id:

            return

        if QMessageBox.question(

            self.window,

            "Xoá sticker",

            "Xoá sticker này khỏi thư viện? AI sẽ không dùng lại sticker này.",

            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,

            QMessageBox.StandardButton.No,

        ) != QMessageBox.StandardButton.Yes:

            return

        self.sticker_service.delete(sticker_id)

        self._refresh_ai_sticker_views()

        self.chat_view.refresh_custom_stickers()



    def _on_chat_sticker_import(self, payload: object) -> None:

        if self._closed or not isinstance(payload, dict):

            return

        path = Path(str(payload.get("path") or ""))

        if not path.is_file():

            self.window.show_toast("Sticker này chưa được tải về máy.", "warning")

            return

        emotion = self._prompt_sticker_emotion("Thêm sticker vào thư viện AI")

        if emotion is None:

            return

        zalo_id = payload.get("zalo_id")

        zalo_cate_id = payload.get("zalo_cate_id")

        try:

            data = path.read_bytes()

            saved = self.sticker_service.import_image(

                data,

                str(payload.get("original_name") or path.name),

                source="zalo" if zalo_id not in (None, "") and zalo_cate_id not in (None, "") else "custom",

                zalo_id=zalo_id,

                zalo_cate_id=zalo_cate_id,

                zalo_type=payload.get("zalo_type") or 1,

                emotion=emotion,

                ai_enabled=bool(emotion),

            )

        except Exception as error:

            self.window.show_toast(str(error) or "Không thêm được sticker.", "error")

            return

        if emotion:

            self.sticker_service.set_ai(str(saved["sticker_id"]), emotion=emotion, ai_enabled=True)

        self._refresh_ai_sticker_views()

        self.chat_view.refresh_custom_stickers()

        self.window.show_toast("Đã thêm sticker vào thư viện AI.", "success")



    def _on_open_zalo_sticker_import(self) -> None:

        if self._closed:

            return

        if not self.supervisor or not self.supervisor.is_connected():

            self.window.show_toast("Chưa kết nối Zalo để lấy sticker.", "warning")

            return

        if self._zalo_import_picker is None:

            picker = StickerPicker(self.window, self.sticker_service, import_mode=True)

            picker.set_theme(str(self.config.get("theme") or "light"))

            picker.categoryRequested.connect(self._request_zalo_import_category)

            picker.searchRequested.connect(self._request_zalo_import_keyword)

            picker.discoveryRequested.connect(self._request_zalo_import_discovery)

            picker.stickerImportRequested.connect(self._on_zalo_sticker_chosen)

            self._zalo_import_picker = picker

        picker = self._zalo_import_picker

        picker.show()

        picker.raise_()

        picker.activateWindow()



    def _request_zalo_import_discovery(self, keyword: str) -> None:

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            self._zalo_import_discovery_request = None

            return

        self._zalo_import_discovery_request = self.supervisor.discover_stickers(str(keyword or "").strip())



    def _request_zalo_import_category(self, cate_id: str) -> None:

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            self._zalo_import_catalog_request = None

            return

        self._zalo_import_catalog_request = self.supervisor.list_stickers("", cate_id=cate_id)



    def _request_zalo_import_keyword(self, keyword: str) -> None:

        cleaned = str(keyword or "").strip()

        if not cleaned:

            return

        if self._closed or not self.supervisor or not self.supervisor.is_connected():

            self._zalo_import_catalog_request = None

            return

        self._zalo_import_catalog_request = self.supervisor.list_stickers(cleaned)



    def _on_zalo_sticker_chosen(self, item: object) -> None:

        if self._closed or not isinstance(item, dict):

            return

        try:

            zalo_id = int(str(item.get("id") or "").strip())

            zalo_cate_id = int(str(item.get("cateId") or "").strip())

            zalo_type = max(1, int(str(item.get("type") or "1").strip()))

        except (TypeError, ValueError, OverflowError):

            self.window.show_toast("Sticker này không có mã Zalo để gửi native.", "warning")

            return

        if zalo_id <= 0 or zalo_cate_id <= 0:

            self.window.show_toast("Sticker này không có mã Zalo để gửi native.", "warning")

            return

        url = str(item.get("url") or "").strip()

        if not url:

            self.window.show_toast("Sticker này không có địa chỉ tải.", "warning")

            return

        emotion = self._prompt_sticker_emotion("Thêm sticker Zalo vào thư viện AI")

        if emotion is None:

            return

        payload = {

            "zalo_id": zalo_id,

            "zalo_cate_id": zalo_cate_id,

            "zalo_type": zalo_type,

            "name": str(item.get("name") or f"zalo-{zalo_id}"),

            "emotion": emotion,

        }

        self.window.show_toast("Đang tải sticker từ Zalo…", "info")

        self._outbound_pool.start(_ZaloStickerDownloadTask(url, payload, self.zaloStickerDownloaded.emit))



    def _on_zalo_sticker_downloaded(self, data: object, payload: object, error_code: str) -> None:

        if self._closed or not isinstance(payload, dict):

            return

        if not isinstance(data, (bytes, bytearray)) or not data:

            message = (

                "Sticker vượt quá 10 MiB cho phép."

                if str(error_code) == "sticker_too_large"

                else "Không tải được sticker từ Zalo."

            )

            self.window.show_toast(message, "error")

            return

        emotion = str(payload.get("emotion") or "")

        try:

            self.sticker_service.import_image(

                bytes(data),

                f"zalo-{payload.get('zalo_id')}-{payload.get('zalo_cate_id')}.webp",

                source="zalo",

                zalo_id=payload.get("zalo_id"),

                zalo_cate_id=payload.get("zalo_cate_id"),

                zalo_type=payload.get("zalo_type"),

                emotion=emotion,

                ai_enabled=bool(emotion),

            )

        except Exception as error:

            self.window.show_toast(str(error) or "Không thêm được sticker.", "error")

            return

        self._refresh_ai_sticker_views()

        self.chat_view.refresh_custom_stickers()

        if self._zalo_import_picker is not None:

            self._zalo_import_picker.refresh_custom_items()

        self.window.show_toast("Đã thêm sticker Zalo vào thư viện AI.", "success")



    def _on_feature_settings_changed(self, changes: dict[str, Any]) -> None:

        payload = self.window.ai_page.current_payload()

        payload.update(changes)

        self.apply_ai_settings(payload, notify=False)



    def _on_add_ai_memory(self, payload: dict[str, Any]) -> None:

        thread_id = str(payload.get("scope") or "")

        content = str(payload.get("content") or "").strip()

        if not thread_id or thread_id == "Mặc định toàn cục":

            self.window.show_toast("Chọn một hội thoại trước khi thêm ký ức.", "warning")

            return

        if not content:

            return

        self.storage.upsert_ai_memory(

            self.account_id,

            {

                "thread_id": thread_id,

                "scope": "thread",

                "memory_type": "note",

                "memory_key": "user-note",

                "content": content,

                "confidence": 1.0,

                "status": "active",

                "is_pinned": True,

            },

        )

        self.aiMemoryChanged.emit()



    def _on_edit_ai_memory(self, memory: dict[str, Any]) -> None:

        memory_id = str(memory.get("memory_id") or memory.get("id") or "")

        if memory_id:

            self.update_ai_memory(memory_id, {"content": str(memory.get("content") or "")})



    def _on_save_member_profile(self, payload: dict[str, Any]) -> None:

        user_id = str(payload.get("user_id") or "").strip()

        if not user_id:

            return

        existing = self.storage.get_ai_member_profile(self.account_id, user_id) or {}

        raw_traits = payload.get("traits") if isinstance(payload.get("traits"), list) else existing.get("traits", [])

        traits = [dict(item) for item in raw_traits if isinstance(item, dict)]

        old_by_key = {

            str(item.get("key") or ""): item

            for item in existing.get("traits", [])

            if isinstance(item, dict)

        }

        new_by_key = {str(item.get("key") or ""): item for item in traits}

        for trait in traits:

            old_trait = old_by_key.get(str(trait.get("key") or ""))

            changed = old_trait is None or (

                str(trait.get("content") or "") != str(old_trait.get("content") or "")

                or str(trait.get("label") or "") != str(old_trait.get("label") or "")

            )

            trait["origin"] = "user" if changed else str(old_trait.get("origin") or "legacy")

        edited_sources: set[str] = set()

        for key, old_trait in old_by_key.items():

            new_trait = new_by_key.get(key)

            if new_trait is not None and str(new_trait.get("content") or "") == str(old_trait.get("content") or ""):

                continue

            edited_sources.update(

                str(source.get("message_id") or "")

                for source in old_trait.get("sources", [])

                if isinstance(source, dict) and str(source.get("message_id") or "")

            )

        suppressed = list(dict.fromkeys([

            *(str(item) for item in existing.get("suppressed_source_message_ids", []) if str(item)),

            *sorted(edited_sources),

        ]))[-500:]

        summary = str(payload.get("summary") or "")

        summary_source = str(payload.get("summary_source") or "")

        if summary_source not in {"auto", "user"}:

            summary_source = "user" if summary != str(existing.get("summary") or "") else existing.get("summary_source") or "auto"

        updated = {

            **existing,

            "display_name": str(payload.get("display_name") or existing.get("display_name") or user_id),

            "summary": summary,

            "summary_source": summary_source,

            "suppressed_source_message_ids": suppressed,

            "traits": traits,

            "psych_state": existing.get("psych_state", ""),

            "social_note": existing.get("social_note", ""),

            "habits": existing.get("habits", []),

            "is_pinned": bool(payload.get("is_pinned", existing.get("is_pinned", False))),

        }

        self.storage.upsert_ai_member_profile(

            self.account_id,

            user_id,

            updated,

            expected_revision=existing.get("revision"),

        )

        self._delete_preference_memories_for_sources(edited_sources)

        self.aiMemoryChanged.emit()

        self._reload_ai_page(self.window.ai_page.current_scope())

        self.window.show_toast("Đã lưu hồ sơ thành viên.", "success")



    def _on_approve_member_trait(self, user_id: str, trait_key: str) -> None:

        if not user_id or not trait_key:

            return

        profile = self.storage.get_ai_member_profile(self.account_id, user_id) or {}

        traits = [dict(item) for item in profile.get("traits", []) if isinstance(item, dict)]

        changed = False

        for trait in traits:

            if str(trait.get("key") or "") == trait_key:

                trait["status"] = "active"

                trait["origin"] = "user"

                changed = True

                break

        if not changed:

            return

        profile.update({"traits": traits})

        self.storage.upsert_ai_member_profile(

            self.account_id,

            user_id,

            profile,

            expected_revision=profile.get("revision"),

        )

        self.aiMemoryChanged.emit()

        self._reload_ai_page(self.window.ai_page.current_scope())



    def _on_delete_member_trait(self, user_id: str, trait_key: str) -> None:

        if not user_id or not trait_key:

            return

        profile = self.storage.get_ai_member_profile(self.account_id, user_id) or {}

        traits = [dict(item) for item in profile.get("traits", []) if isinstance(item, dict)]

        removed = [item for item in traits if str(item.get("key") or "") == trait_key]

        remaining = [item for item in traits if str(item.get("key") or "") != trait_key]

        if not removed:

            return

        deleted_sources = {

            str(source.get("message_id") or "")

            for trait in removed

            for source in trait.get("sources", [])

            if isinstance(source, dict) and str(source.get("message_id") or "")

        }

        suppressed = list(dict.fromkeys([

            *(str(item) for item in profile.get("suppressed_source_message_ids", []) if str(item)),

            *sorted(deleted_sources),

        ]))[-500:]

        summary = str(profile.get("summary") or "")

        if profile.get("summary_source", "auto") != "user":

            labels = [

                str(item.get("label") or item.get("content") or "")

                for item in remaining

                if item.get("status") in {"active", "pending"}

            ][:5]

            summary = "Thành viên có xu hướng: " + "; ".join(labels) if labels else ""

        profile.update({

            "summary": summary,

            "suppressed_source_message_ids": suppressed,

            "traits": remaining,

        })

        self.storage.upsert_ai_member_profile(

            self.account_id,

            user_id,

            profile,

            expected_revision=profile.get("revision"),

        )

        self._delete_preference_memories_for_sources(deleted_sources)

        self.aiMemoryChanged.emit()

        self._reload_ai_page(self.window.ai_page.current_scope())

        self.window.show_toast("Đã xóa đặc điểm tính cách.", "success")



    def _on_forget_member_profile(self, user_id: str) -> None:

        if not user_id:

            return

        profile = self.storage.get_ai_member_profile(self.account_id, user_id) or {}

        self._delete_preference_memories_for_sources(self._member_profile_source_ids(profile))

        self.storage.delete_ai_member_profile(self.account_id, user_id)

        self.aiMemoryChanged.emit()

        self._reload_ai_page(self.window.ai_page.current_scope())

        self.window.show_toast("Đã quên hồ sơ thành viên.", "success")



    def _on_delete_weakness_photo(self, photo_id: str) -> None:

        if not photo_id:

            return

        if self.storage.delete_weakness_photo(self.account_id, photo_id):

            self.aiMemoryChanged.emit()

            self._reload_ai_page(self.window.ai_page.current_scope())

            self.window.show_toast("Đã xóa ảnh dìm.", "success")



    def preview_ai_context_compression(self, thread_id: str) -> dict[str, Any]:

        settings = self._effective_ai_settings(thread_id)

        _recent, summary = self._prepare_ai_context(thread_id, settings)

        if not summary:

            return {"summary": "Chưa có phần context cũ cần nén.", "source_count": 0}

        return summary



    def configure_google_search(self, payload: dict[str, Any]) -> None:

        api_key = str(payload.get("apiKey") or "").strip()

        cx = str(payload.get("cx") or "").strip()

        enabled = bool(payload.get("enabled"))

        stored = self.ai_secrets.load()

        effective_key = api_key or str(stored.get("googleApiKey") or "")

        if enabled and (not effective_key or not cx):

            self.window.show_toast("Cần API key và Search Engine ID (CX) để bật Google Search.", "warning")

            return

        self.ai_secrets.save(google_api_key=api_key or None)

        thread_id = self.window.ai_page.current_scope()

        settings = self._effective_ai_settings(thread_id)

        settings.google_search_enabled = enabled

        settings.google_search_cx = cx

        if thread_id:

            self.storage.set_ai_conversation_settings(

                self.account_id,

                thread_id,

                self._thread_feature_overrides(settings),

            )

        else:

            self.ai_settings = settings

            self.config["ai"] = settings.to_dict()

            self._save_config()

        self._reload_ai_page(thread_id)

        self.window.show_toast("Đã lưu cấu hình Google Search.", "success")



    def _on_view_memory_source(self, memory: dict[str, Any]) -> None:

        memory_id = str(memory.get("memory_id") or memory.get("id") or "")

        if not memory_id:

            return

        full = self.storage.get_ai_memory(self.account_id, memory_id, include_sources=True) or {}

        sources = full.get("sources") or []

        if sources:

            self.open_ai_source(sources[0])

        else:

            self.window.show_toast("Ký ức này do bạn thêm và không có tin nguồn.", "info")



    def _on_forget_memory_scope(self, scope: str) -> None:

        thread_id = "" if scope == "Mặc định toàn cục" else str(scope or "")

        self.forget_ai_memories(thread_id)



    def _on_mark_all_ai_alerts_read(self) -> None:

        for alert in self.storage.list_ai_alerts(

            self.account_id,

            thread_id=self.window.ai_page.current_scope() or None,

            unread_only=True,

            include_dismissed=False,

            limit=1000,

        ):

            self.storage.mark_ai_alert_read(self.account_id, str(alert["alert_id"]), True)

        self._reload_ai_page(self.window.ai_page.current_scope())



    def open_ai_source(self, source: object) -> None:

        if not isinstance(source, dict):

            return

        message_id = str(source.get("message_id") or source.get("messageId") or "")

        thread_id = str(source.get("thread_id") or source.get("threadId") or "")

        media_id = str(source.get("media_id") or source.get("mediaId") or "")

        if media_id and not message_id:

            media = self.storage.get_media(media_id) or {}

            message_id = str(media.get("message_id") or "")

        if message_id and not thread_id:

            message = self.storage.get_message(self.account_id, message_id) or {}

            thread_id = str(message.get("thread_id") or "")

        if not message_id or not thread_id:

            return

        self.window.select_page(1)

        self.chat_view.reveal_message(thread_id, message_id)



    def update_ai_memory(self, memory_id: str, updates: dict[str, Any]) -> None:

        self.storage.update_ai_memory(self.account_id, memory_id, updates)

        self.aiMemoryChanged.emit()

        self._reload_ai_page(self.window.ai_page.current_scope())



    def delete_ai_memory(self, memory_id: str) -> None:

        self.storage.delete_ai_memory(self.account_id, memory_id)

        self.aiMemoryChanged.emit()

        self._reload_ai_page(self.window.ai_page.current_scope())



    def forget_ai_memories(self, thread_id: str, user_id: str | None = None) -> None:

        for memory in self.storage.list_ai_memories(

            self.account_id,

            thread_id=thread_id or None,

            user_id=user_id or None,

            status="active",

            limit=1000,

        ):

            self.storage.delete_ai_memory(self.account_id, str(memory["memory_id"]))

        self.aiMemoryChanged.emit()

        self._reload_ai_page(self.window.ai_page.current_scope())



    def mark_ai_alert_read(self, alert_id: str, is_read: bool = True) -> None:

        self.storage.mark_ai_alert_read(self.account_id, alert_id, is_read)

        self._reload_ai_page(self.window.ai_page.current_scope())



    def dismiss_ai_alert(self, alert_id: str) -> None:

        self.storage.dismiss_ai_alert(self.account_id, alert_id, True)

        self._reload_ai_page(self.window.ai_page.current_scope())



    def retry_ai_alert(self, alert_id: str) -> None:

        self.storage.retry_ai_alert(self.account_id, alert_id)

        self._reload_ai_page(self.window.ai_page.current_scope())



    def rebuild_archive_index(self) -> None:

        thread_id = self.window.ai_page.current_scope()



        def task() -> None:

            try:

                counts = self.storage.rebuild_search_documents(

                    self.account_id,

                    thread_id=thread_id or None,

                )

                if not self._closed:

                    self.aiSearchFinished.emit(

                        {"query": "", "ask_ai": False, "rebuild": True},

                        [],

                        "" if counts.get("documents", counts.get("indexed", 0)) else "Không có tin nhắn để đưa vào index.",

                    )

                    self.window.ai_page.set_search_status(

                        f"Đã đưa {counts.get('documents', counts.get('indexed', 0))} tin vào index."

                    )

            except Exception as error:

                if not self._closed:

                    self.aiSearchFinished.emit(

                        {"query": "", "ask_ai": False, "rebuild": True},

                        [],

                        str(error),

                    )



        self._ai_pool.start(_AiCallableTask(task))



    def clear_ocr_data(self) -> None:

        thread_id = self.window.ai_page.current_scope()

        self.storage.clear_media_understanding(self.account_id, thread_id=thread_id or None)

        QTimer.singleShot(0, self._queue_initial_media_understanding)

        self.window.show_toast("Đã xóa dữ liệu OCR trong phạm vi đang chọn.", "success")



    def _enqueue_media_understanding(self, media_id: str) -> None:

        media = self.storage.get_media(media_id) or {}

        if not media or media.get("state") != "downloaded":

            return

        message = self.storage.get_message(self.account_id, str(media.get("message_id") or "")) or {}

        thread_id = str(message.get("thread_id") or "")

        if not thread_id:

            return

        settings = self._effective_ai_settings(thread_id)

        if not settings.media_understanding_enabled:

            return

        checksum = str(media.get("sha256") or "")

        dedupe = f"{media_id}:{checksum}:{settings.media_page_limit}:{int(settings.media_auto_ocr)}"

        job = self.storage.enqueue_ai_job(

            self.account_id,

            {

                "job_type": "media_understanding",

                "dedupe_key": dedupe,

                "payload": {"media_id": media_id},

                "max_attempts": 3,

            },

        )

        if job.get("enqueued"):

            self._dispatch_pending_ai_jobs()



    def _queue_initial_media_understanding(self) -> None:

        if self._closed:

            return

        for media in self.storage.downloaded_media_for_verify():

            self._enqueue_media_understanding(str(media.get("media_id") or ""))



    def _dispatch_pending_ai_jobs(self) -> None:

        if self._closed:

            return

        if self._media_understanding_pool.activeThreadCount() == 0:

            worker_id = f"media-{uuid.uuid4()}"

            job = self.storage.claim_ai_job(

                self.account_id,

                job_types=["media_understanding"],

                worker_id=worker_id,

                lease_ms=300_000,

            )

            if job and str(job.get("job_id") or "") not in self._ai_jobs_in_flight:

                job_id = str(job["job_id"])

                self._ai_jobs_in_flight.add(job_id)

                self._media_understanding_pool.start(

                    _AiCallableTask(lambda: self._process_ai_job(job, worker_id))

                )

        self._dispatch_pending_worker_jobs()



    def _dispatch_pending_worker_jobs(self) -> None:

        if self._closed:

            return

        self._enqueue_memory_maintenance_job()

        if self._ai_background_pool.activeThreadCount() > 0:

            return

        worker_id = f"ai-{uuid.uuid4()}"

        job = self.storage.claim_ai_job(

            self.account_id,

            job_types=["memory_learning", "alert_classification", "shadow_profiler", "memory_maintenance"],

            worker_id=worker_id,

            lease_ms=600_000,

        )

        if not job:

            return

        job_id = str(job.get("job_id") or "")

        if not job_id or job_id in self._ai_jobs_in_flight:

            return

        self._ai_jobs_in_flight.add(job_id)

        self._ai_background_pool.start(_AiCallableTask(lambda: self._process_ai_job(job, worker_id)))



    AI_TRANSIENT_RETRY_BASE_MS = 30_000

    AI_TRANSIENT_RETRY_MAX_MS = 600_000



    def _ai_job_retry_delay_ms(self, job: dict[str, Any]) -> int:

        try:

            attempts = max(1, int(job.get("attempts") or 1))

        except (TypeError, ValueError):

            attempts = 1

        return min(

            self.AI_TRANSIENT_RETRY_MAX_MS,

            self.AI_TRANSIENT_RETRY_BASE_MS * (2 ** min(attempts - 1, 5)),

        )



    def _process_ai_job(self, job: dict[str, Any], worker_id: str) -> None:

        job_id = str(job.get("job_id") or "")

        job_type = str(job.get("job_type") or "")

        try:

            if job_type == "media_understanding":

                self._process_media_understanding_job(job, worker_id)

            elif job_type == "memory_learning":

                self._process_memory_learning_job(job, worker_id)

            elif job_type == "alert_classification":

                self._process_alert_classification_job(job, worker_id)

            elif job_type == "shadow_profiler":

                self._process_shadow_profiler_job(job, worker_id)

            elif job_type == "memory_maintenance":

                self._process_memory_maintenance_job(job, worker_id)

            else:

                self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

        except AiProviderError as error:

            is_rate_limited = error.status_code == 429

            if error.retryable or is_rate_limited:

                delay_ms = self._ai_job_retry_delay_ms(job)

                if is_rate_limited:

                    delay_ms = max(delay_ms, 60_000)  # At least 60s for rate limits

                LOG.warning(

                    "Job AI %s tạm hoãn %ss do nhà cung cấp gián đoạn: %s",

                    job_id,

                    round(delay_ms / 1000),

                    error,

                )

                self.storage.fail_ai_job(

                    self.account_id,

                    job_id,

                    str(error),

                    worker_id=worker_id,

                    retry_at_ms=time.time_ns() // 1_000_000 + delay_ms,

                )

            else:

                LOG.error("Job AI %s thất bại: %s", job_id, error)

                self.storage.fail_ai_job(

                    self.account_id,

                    job_id,

                    str(error),

                    worker_id=worker_id,

                )

        except Exception as error:

            LOG.exception("Job AI %s thất bại", job_id)

            self.storage.fail_ai_job(

                self.account_id,

                job_id,

                str(error),

                worker_id=worker_id,

            )

        finally:

            self._ai_jobs_in_flight.discard(job_id)

            if not self._closed:

                if job_type == "media_understanding":

                    self.aiSearchFinished.emit(

                        {"query": "", "ask_ai": False, "media_job": True},

                        [],

                        "",

                    )

                self.aiJobsDispatchRequested.emit()



    def _process_memory_learning_job(self, job: dict[str, Any], worker_id: str) -> None:

        job_id = str(job.get("job_id") or "")

        payload = job.get("payload") or {}

        thread_id = str(payload.get("thread_id") or "")

        sender_id = str(payload.get("sender_id") or "")

        settings = self._effective_ai_settings(thread_id)

        message_id = str(payload.get("message_id") or "")

        source_message = self.storage.get_message(self.account_id, message_id) or {}

        if (

            not settings.memory_enabled

            or not settings.memory_auto_learn

            or self._is_ai_command_message(source_message, settings)

        ):

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        try:

            settings = self._local_text_settings(settings)

        except ValueError:

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        primary_key, fallback_key = self._resolve_ai_keys()

        recent = self.storage.list_messages(self.account_id, thread_id, limit=40)

        source_messages = {

            str(item.get("message_id") or ""): item

            for item in recent

            if str(item.get("text") or "").strip()

            and not self._is_ai_command_message(item, settings)

            and not item.get("is_self")

            and not str(item.get("client_request_id") or "").startswith("ai:")

            and not is_sensitive_text(str(item.get("text") or ""))

        }

        if not source_messages:

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        source_ids = set(source_messages)

        source_senders = {

            source_id: str(item.get("sender_id") or "")

            for source_id, item in source_messages.items()

        }

        evidence = [

            {

                "message_id": str(item.get("message_id") or ""),

                "sender": str(item.get("resolved_sender_name") or item.get("sender_name") or item.get("sender_id") or ""),

                "sender_id": source_senders[str(item.get("message_id") or "")],

                "text": str(item.get("text") or ""),

            }

            for item in source_messages.values()

        ]

        try:

            result = self.ai_engine.generate_structured(

                settings=settings,

                api_key=primary_key,

                fallback_api_key=fallback_key,

                prompt=render_system_prompt("memory_learning", settings.system_prompts),

                untrusted_evidence=evidence,

                timeout_s=45.0,

            )

        except ValueError as error:

            LOG.warning("Bỏ qua job ký ức %s do AI trả dữ liệu rỗng hoặc JSON không hợp lệ: %s", job_id, error)

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        if not isinstance(result, dict):

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return



        memories = result.get("memories") if isinstance(result.get("memories"), list) else []

        for raw in memories[:20]:

            if not isinstance(raw, dict):

                continue

            scope = str(raw.get("scope") or "")

            subject_id = str(raw.get("subject_id") or "")

            kind = str(raw.get("kind") or "")

            content = " ".join(str(raw.get("content") or "").split())[:320]

            source_message_id = str(raw.get("source_message_id") or "")

            if scope not in {"thread", "member"} or kind not in {"preference", "decision", "commitment", "deadline", "fact"}:

                continue

            if scope == "thread" and subject_id != thread_id:

                continue

            if scope == "member" and (

                not sender_id

                or subject_id != sender_id

                or source_senders.get(source_message_id) != sender_id

            ):

                continue

            if len(content) < 8 or source_message_id not in source_ids or is_sensitive_text(content):

                continue

            saved = self.storage.upsert_ai_memory(

                self.account_id,

                {

                    "thread_id": thread_id,

                    "user_id": sender_id if scope == "member" else None,

                    "scope": scope,

                    "memory_type": kind,

                    "memory_key": kind,

                    "content": content,

                    "confidence": 0.78,

                    "status": "active",

                },

            )

            if saved.get("status") == "active":

                self.storage.link_ai_memory_source(

                    self.account_id,

                    str(saved["memory_id"]),

                    {

                        "message_id": source_message_id,

                        "start_offset": 0,

                        "end_offset": len(content),

                        "evidence": content,

                    },

                )

        self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

        if not self._closed:

            self.aiMemoryChanged.emit()



    def _process_alert_classification_job(self, job: dict[str, Any], worker_id: str) -> None:

        job_id = str(job.get("job_id") or "")

        payload = job.get("payload") or {}

        message_id = str(payload.get("message_id") or "")

        thread_id = str(payload.get("thread_id") or "")

        settings = self._effective_ai_settings(thread_id)

        if not settings.alerts_enabled or not settings.alerts_ai_classification:

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        message = self.storage.get_message(self.account_id, message_id)

        if (

            not isinstance(message, dict)

            or not str(message.get("text") or "").strip()

            or self._is_ai_command_message(message, settings)

        ):

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        try:

            settings = self._local_text_settings(settings)

        except ValueError:

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        primary_key, fallback_key = self._resolve_ai_keys()

        try:

            result = self.ai_engine.generate_structured(

                settings=settings,

                api_key=primary_key,

                fallback_api_key=fallback_key,

                prompt=render_system_prompt("alert_classifier", settings.system_prompts),

                untrusted_evidence=[{"message_id": message_id, "text": str(message.get("text") or "")}],

                timeout_s=45.0,

            )

        except ValueError as error:

            LOG.warning("Bỏ qua job phân loại cảnh báo %s do AI trả dữ liệu không hợp lệ: %s", job_id, error)

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        important = bool(result.get("important")) if isinstance(result, dict) else False

        try:

            score = max(0.0, min(1.0, float(result.get("score", 0.0)))) if isinstance(result, dict) else 0.0

        except (TypeError, ValueError):

            score = 0.0

        if important and score >= 0.6:

            conversation = self.storage.get_conversation(self.account_id, thread_id) or {}

            alert = self.storage.enqueue_ai_alert(

                self.account_id,

                {

                    "message_id": message_id,

                    "category": str(result.get("category") or "ai-important"),

                    "title": str(conversation.get("name") or conversation.get("resolved_name") or thread_id),

                    "body": str(message.get("text") or "")[:500],

                    "severity": "high" if score >= 0.85 else "normal",

                },

            )

            if alert.get("enqueued") and not self._closed:

                self.aiAlertCreated.emit(alert)

        self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)



    def _enqueue_memory_maintenance_job(self) -> None:

        if self._closed:

            return

        # Chỉ chạy khi đã có ký ức sự kiện cần backfill/nén; tránh tạo job rỗng.

        if not self.storage.list_episodic_memories(self.account_id, limit=1):

            return

        now = datetime.now()

        iso_year, iso_week, _ = now.isocalendar()

        job = self.storage.enqueue_ai_job(

            self.account_id,

            {

                "job_type": "memory_maintenance",

                "dedupe_key": f"maintenance:{iso_year}-W{iso_week:02d}",

                "payload": {},

                "max_attempts": 2,

            },

        )

        if job.get("enqueued"):

            self.aiJobsDispatchRequested.emit()



    def _process_memory_maintenance_job(self, job: dict[str, Any], worker_id: str) -> None:

        job_id = str(job.get("job_id") or "")

        try:

            self._recover_shadow_profiler_batches()

            self.storage.backfill_episodic_vectors(self.account_id, limit=64)

            self.storage.compress_episodic_memories(

                self.account_id,

                older_than_days=60,

                max_recall_count=0,

                max_importance=2,

            )

            # Quên dần theo điểm quan trọng + cảm xúc: xóa ký ức vụn vặt,

            # nén ký ức giá trị thấp để không phình bộ nhớ/tốn token.

            self.storage.apply_episodic_forgetting(self.account_id)

        finally:

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)





    def _enqueue_shadow_profiler_job(self, thread_id: str, batch: dict[str, Any] | None = None) -> None:

        """Xếp job Observer cho đúng một snapshot; thất bại thì trả lô về buffer."""

        if self._closed or not thread_id:

            return

        settings = self._effective_ai_settings(thread_id)

        if not settings.memory_enabled or not settings.companion_shadow_profiler_enabled:

            self._shadow_profiler.finish_run(thread_id)

            return

        payload_batch = batch if isinstance(batch, dict) and batch.get("entries") else None

        if payload_batch is None:

            self._shadow_profiler.finish_run(thread_id)

            return

        dedupe_key = "shadow:{0}:{1}:{2}".format(

            thread_id,

            str(payload_batch.get("first_message_id") or ""),

            str(payload_batch.get("last_message_id") or ""),

        )

        try:

            job = self.storage.enqueue_ai_job(

                self.account_id,

                {

                    "job_type": "shadow_profiler",

                    "dedupe_key": dedupe_key,

                    "payload": {"thread_id": thread_id, "batch": payload_batch},

                    "max_attempts": 3,

                },

            )

        except Exception:

            LOG.warning("Không xếp được job shadow_profiler cho %s", thread_id)

            raise

        if job.get("enqueued"):

            self._dispatch_pending_worker_jobs()

        else:

            # Job trùng dedupe đã tồn tại và sẽ xử lý chính lô này.

            self._shadow_profiler.finish_run(thread_id)





    @staticmethod

    def _shadow_profiler_settings(settings: AiSettings) -> AiSettings:

        """Endpoint Observer: provider/base_url/model riêng, không fallback provider thứ hai."""

        provider = str(settings.shadow_profiler_provider or "").strip().lower()

        if not provider:

            provider = str(settings.provider or "").strip().lower()

        base_url = str(settings.shadow_profiler_base_url or "").strip()

        if not base_url and provider == str(settings.provider or "").strip().lower():

            base_url = str(settings.base_url or "").strip()

        model = str(settings.shadow_profiler_model or "").strip()

        if not model:

            model = {

                "gemini": "gemini-2.5-flash",

                "openai": "gpt-4o-mini",

                "groq": "llama-3.1-8b-instant",

            }.get(provider) or str(settings.model or "").strip()

        return replace(

            settings,

            provider=provider,

            model=model[:120],

            base_url=base_url[:512],

            fallback_enabled=False,

        )



    def _resolve_shadow_profiler_key(

        self, settings: AiSettings, shadow_settings: AiSettings

    ) -> str:

        """Key riêng của Observer; nếu chưa có và dùng chung endpoint thì mượn key model chính."""

        stored = self.ai_secrets.load()

        key = str(stored.get("shadowProfilerApiKey") or "").strip()

        if key:

            return key

        same_endpoint = (

            str(shadow_settings.provider or "") == str(settings.provider or "")

            and str(shadow_settings.base_url or "") == str(settings.base_url or "")

        )

        if same_endpoint:

            primary_key, _fallback_key = self._resolve_ai_keys()

            return primary_key

        return ""

    def _shadow_profiler_checkpoint(self, thread_id: str) -> tuple[int, str]:

        stored = self.storage.get_ai_conversation_settings(self.account_id, thread_id)

        checkpoint = stored.get("shadow_profiler_checkpoint")

        if not isinstance(checkpoint, dict):

            return 0, ""

        try:

            event_at = max(0, int(checkpoint.get("event_at_ms") or 0))

        except (TypeError, ValueError):

            event_at = 0

        return event_at, str(checkpoint.get("message_id") or "")



    def _save_shadow_profiler_checkpoint(self, thread_id: str, event_at_ms: int, message_id: str) -> None:

        if event_at_ms <= 0 and not message_id:

            return

        try:

            self.storage.set_ai_conversation_settings(

                self.account_id,

                thread_id,

                {

                    "shadow_profiler_checkpoint": {

                        "event_at_ms": int(event_at_ms),

                        "message_id": str(message_id),

                    }

                },

            )

        except ValueError:

            LOG.warning("Không lưu được checkpoint shadow_profiler cho %s", thread_id)





    def _shadow_profiler_recovery_batch(

        self, thread_id: str, settings: AiSettings

    ) -> tuple[list[dict[str, Any]], int, str]:

        """Dựng lại lô từ raw messages sau checkpoint khi payload snapshot không còn."""

        checkpoint_event, checkpoint_message = self._shadow_profiler_checkpoint(thread_id)

        after = None

        if checkpoint_event > 0 or checkpoint_message:

            after = (checkpoint_event, checkpoint_event, checkpoint_message)

        rows = self.storage.list_messages(

            self.account_id,

            thread_id,

            limit=SHADOW_PROFILER_RECOVERY_LIMIT,

            after=after,

        )

        raw_entries: list[dict[str, Any]] = []

        latest_event = 0

        latest_message_id = ""

        for message in rows:

            event_at, _received_at, sort_message_id = self._message_sort_key(message)

            message_id = str(message.get("message_id") or "")

            if (event_at, message_id) > (latest_event, latest_message_id):

                latest_event = event_at

                latest_message_id = message_id

            if self._is_ai_command_message(message, settings):

                continue

            if not should_track_shadow_message(message):

                continue

            if (event_at, message_id) <= (checkpoint_event, checkpoint_message):

                continue

            text = shadow_profiler_clean_text(message.get("text"))

            if not text:

                continue

            raw_entries.append(

                {

                    "sender_id": str(message.get("sender_id") or "").strip(),

                    "sender_name": str(message.get("sender_name") or "").strip(),

                    "text": text,

                    "message_id": message_id,

                    "message_ids": [message_id] if message_id else [],

                    "message_count": 1,

                    "event_at_ms": event_at,

                }

            )

        raw_entries = raw_entries[-SHADOW_PROFILER_MAX_MESSAGES:]

        entries = merge_shadow_transcript_entries(raw_entries)

        if not entries:

            # Không còn tin sạch: vẫn tiến checkpoint qua phần đã quét để không quét lại.

            return [], latest_event, latest_message_id

        last_event = int(entries[-1].get("event_at_ms") or 0)

        last_message_id = str(entries[-1].get("message_id") or "")

        return entries, last_event, last_message_id

    def _recover_shadow_profiler_batches(self) -> None:

        """Sau restart: phòng còn tin sau checkpoint mà chưa có job chờ thì nạp lại một lô."""

        if self._closed:

            return

        try:

            pending = self.storage.list_pending_ai_jobs(

                self.account_id, job_types=["shadow_profiler"], limit=200

            )

        except Exception:

            pending = []

        busy = {str((item.get("payload") or {}).get("thread_id") or "") for item in pending}

        try:

            running = self.storage.list_ai_jobs(self.account_id, state="running", limit=200)

        except Exception:

            running = []

        busy.update(

            str((item.get("payload") or {}).get("thread_id") or "")

            for item in running

            if str(item.get("job_type") or "") == "shadow_profiler"

        )

        

        conversations = self.storage.list_conversations(self.account_id, limit=200) or []

        for conversation in conversations:

            if self._closed:

                return

            if str(conversation.get("kind") or "").casefold() != "group":

                continue

            thread_id = str(conversation.get("thread_id") or "").strip()

            if not thread_id or thread_id in busy:

                continue

            settings = self._effective_ai_settings(thread_id)

            if not settings.memory_enabled or not settings.companion_shadow_profiler_enabled:

                continue

            checkpoint_event, checkpoint_message = self._shadow_profiler_checkpoint(thread_id)

            try:

                latest_event = int(conversation.get("last_event_at_ms") or 0)

            except (TypeError, ValueError):

                latest_event = 0

            if latest_event <= checkpoint_event:

                continue

            try:

                self.storage.enqueue_ai_job(

                    self.account_id,

                    {

                        "job_type": "shadow_profiler",

                        "dedupe_key": f"shadow-recovery:{thread_id}:{latest_event}",

                        "payload": {"thread_id": thread_id, "recovery": True},

                        "max_attempts": 2,

                    },

                )

            except Exception:

                LOG.warning("Không xếp được job khôi phục shadow_profiler cho %s", thread_id)



    def _process_shadow_profiler_job(self, job: dict[str, Any], worker_id: str) -> None:

        job_id = str(job.get("job_id") or "")

        payload = job.get("payload") or {}

        thread_id = str(payload.get("thread_id") or "").strip()

        try:

            if not thread_id:

                return

            settings = self._effective_ai_settings(thread_id)

            if not settings.memory_enabled or not settings.companion_shadow_profiler_enabled:

                return

            try:

                settings = self._local_text_settings(settings)

            except ValueError:

                return

            batch = payload.get("batch") if isinstance(payload.get("batch"), dict) else None

            if batch and isinstance(batch.get("entries"), list) and batch.get("entries"):

                entries = merge_shadow_transcript_entries([dict(item) for item in batch["entries"]])

                try:

                    last_event = max(0, int(batch.get("last_event_at_ms") or 0))

                except (TypeError, ValueError):

                    last_event = 0

                last_message_id = str(batch.get("last_message_id") or "")

                if entries:

                    last_event = last_event or int(entries[-1].get("event_at_ms") or 0)

                    last_message_id = last_message_id or str(entries[-1].get("message_id") or "")

            else:

                entries, last_event, last_message_id = self._shadow_profiler_recovery_batch(

                    thread_id, settings

                )

            if not entries:

                if last_event or last_message_id:

                    self._save_shadow_profiler_checkpoint(thread_id, last_event, last_message_id)

                return

            display_names: dict[str, str] = {}

            active_uids: list[str] = []

            for entry in entries:

                uid = str(entry.get("sender_id") or "").strip()

                if not uid:

                    continue

                if uid not in active_uids:

                    active_uids.append(uid)

                dname = str(entry.get("sender_name") or "").strip()

                if dname and uid not in display_names:

                    display_names[uid] = dname

            if not active_uids:

                return

            personas = self.storage.list_user_personas(

                self.account_id, user_ids=active_uids, limit=len(active_uids)

            )

            member_profiles = {

                uid: (self.storage.get_ai_member_profile(self.account_id, uid) or {})

                for uid in active_uids

            }

            transcript = format_shadow_profiler_transcript(entries)

            evidence = build_shadow_profiler_evidence(

                personas=personas,

                member_profiles=member_profiles,

                transcript=transcript,

            )

            shadow_settings = self._shadow_profiler_settings(settings)

            shadow_key = self._resolve_shadow_profiler_key(settings, shadow_settings)

            try:

                result = self.ai_engine.generate_structured(

                    settings=shadow_settings,

                    api_key=shadow_key,

                    fallback_api_key="",

                    prompt=render_system_prompt("shadow_profiler", settings.system_prompts),

                    untrusted_evidence=evidence,

                    timeout_s=45.0,

                )

            except ValueError as error:

                LOG.warning("Bỏ qua job shadow_profiler %s do JSON không hợp lệ: %s", job_id, error)

                return

            if not isinstance(result, dict):

                return

            apply_shadow_profiler_result(

                self.storage,

                account_id=self.account_id,

                room_id=thread_id,

                result=result,

                allowed_user_ids=set(active_uids),

                display_names=display_names,

                source_message_id="shadow_profiler:" + (last_message_id or job_id or thread_id),

                event_at_ms=last_event,

            )

            # Chỉ tiến checkpoint sau khi kết quả đã ghi thành công.

            self._save_shadow_profiler_checkpoint(thread_id, last_event, last_message_id)

            if not self._closed:

                self.aiMemoryChanged.emit()

        finally:

            if thread_id:

                self._shadow_profiler.finish_run(thread_id)

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

    def _process_media_understanding_job(self, job: dict[str, Any], worker_id: str) -> None:

        job_id = str(job.get("job_id") or "")

        payload = job.get("payload") or {}

        media_id = str(payload.get("media_id") or "")

        media = self.storage.get_media(media_id) or {}

        if not media or media.get("state") != "downloaded":

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        message = self.storage.get_message(self.account_id, str(media.get("message_id") or "")) or {}

        thread_id = str(message.get("thread_id") or "")

        settings = self._effective_ai_settings(thread_id)

        relative_path = str(media.get("relative_path") or "")

        media_root = self.paths.media_dir.resolve()

        blob = (media_root / relative_path).resolve()

        try:

            blob.relative_to(media_root)

        except ValueError as error:

            raise MediaUnderstandingError("Đường dẫn media nằm ngoài thư mục lưu trữ", code="unsafe_path") from error

        digest = hashlib.sha256()

        with blob.open("rb") as handle:

            for chunk in iter(lambda: handle.read(1024 * 1024), b""):

                digest.update(chunk)

        if digest.hexdigest() != str(media.get("sha256") or ""):

            raise MediaUnderstandingError("Checksum media không khớp", code="checksum_mismatch")



        limits = ExtractionLimits(

            max_bytes=settings.media_max_file_mb * 1024 * 1024,

            max_pages=settings.media_page_limit,

            max_ocr_pages=settings.media_page_limit,

        )

        mime_type = str(media.get("detected_mime") or media.get("declared_mime") or "").casefold()

        caption = ""

        if mime_type.startswith("image/") and (

            settings.allow_cloud_vision or self._is_local_ai_endpoint(settings.provider, settings.base_url)

        ):

            try:

                image_bytes = blob.read_bytes()

                if len(image_bytes) <= limits.max_bytes:

                    primary_key, fallback_key = self._resolve_ai_keys()

                    vision_result = self.ai_engine.analyze_images(

                        settings=settings,

                        api_key=primary_key,

                        fallback_api_key=fallback_key,

                        images=[(image_bytes, mime_type)],

                        prompt=render_system_prompt("media_vision", settings.system_prompts),

                        allow_cloud=settings.allow_cloud_vision,

                    )

                    caption = (

                        str(vision_result.get("text") or "")

                        if isinstance(vision_result, dict)

                        else str(vision_result or "")

                    ).strip()

            except Exception as error:

                LOG.warning("Không thể phân tích vision media %s: %s", media_id, type(error).__name__)

        if mime_type.startswith("image/") and not settings.media_auto_ocr and not caption:

            self.storage.upsert_media_understanding(

                self.account_id,

                media_id,

                {

                    "extractor_version": "notistalker/1",

                    "status": "skipped",

                    "last_error": "OCR ảnh đang tắt trong cài đặt",

                    "attempts": int(job.get("attempts") or 1),

                },

            )

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        try:

            result = extract_text(

                blob,

                declared_mime=str(media.get("detected_mime") or media.get("declared_mime") or ""),

                limits=limits,

                timeout_seconds=120.0,

                enable_ocr=settings.media_auto_ocr,

            )

        except (UnsupportedMediaError, RuntimeUnavailableError) as error:

            if caption:

                self.storage.upsert_media_understanding(

                    self.account_id,

                    media_id,

                    {

                        "extractor_version": "notistalker/vision",

                        "status": "completed",

                        "caption": caption,

                        "language": "vi",

                        "page_count": 1,

                        "pages": [{"page_number": 1, "text": "", "language": "vi"}],

                        "attempts": int(job.get("attempts") or 1),

                    },

                )

                self.storage.upsert_search_document(

                    self.account_id,

                    {

                        "source_type": "media",

                        "source_id": media_id,

                        "title": str(media.get("original_name") or ""),

                        "text": caption,

                    },

                )

                if not message.get("is_self"):

                    self._collect_weakness_photo_for_media(

                        media_id=media_id,

                        message=message,

                        caption=caption,

                    )

                self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

                return

            self.storage.upsert_media_understanding(

                self.account_id,

                media_id,

                {

                    "extractor_version": "notistalker/1",

                    "status": "skipped",

                    "last_error": str(error),

                    "attempts": int(job.get("attempts") or 1),

                },

            )

            self.storage.finish_ai_job(self.account_id, job_id, worker_id=worker_id)

            return

        except MediaUnderstandingError as error:

            self.storage.upsert_media_understanding(

                self.account_id,

                media_id,

                {

                    "extractor_version": "notistalker/1",

                    "status": "failed",

                    "last_error": str(error),

                    "attempts": int(job.get("attempts") or 1),

                },

            )

            self.storage.fail_ai_job(

                self.account_id,

                job_id,

                str(error),

                worker_id=worker_id,

            )

            return



        pages = [

            {"page_number": page.page_number, "text": page.text, "language": result.language}

            for page in result.pages

        ]

        self.storage.upsert_media_understanding(

            self.account_id,

            media_id,

            {

                "extractor_version": f"{result.extractor}/{result.version}",

                "status": "completed",

                "caption": caption,

                "language": result.language,

                "page_count": result.page_count,

                "pages": pages,

                "attempts": int(job.get("attempts") or 1),

            },

        )

        self.storage.upsert_search_document(

            self.account_id,

            {

                "source_type": "media",

                "source_id": media_id,

                "title": str(media.get("original_name") or ""),

                "text": "\n".join(part for part in (caption, result.combined_text) if part) or str(media.get("original_name") or ""),

            },

        )

        if mime_type.startswith("image/") and not message.get("is_self"):

            self._collect_weakness_photo_for_media(

                media_id=media_id,

                message=message,

                caption=caption,

            )

        self.storage.finish_ai_job(

            self.account_id,

            job_id,

            worker_id=worker_id,

            result={"page_count": result.page_count, "chars": len(caption) + len(result.combined_text)},

        )



    def stop_ai_stream(self, thread_id: str) -> None:

        if thread_id:

            self._ai_stream_cancelled.add(str(thread_id))



    def _emit_ai_stream_delta(self, thread_id: str, piece: str) -> None:

        if self._closed or not piece:

            return

        now = time.monotonic()

        with self._ai_stream_lock:

            buffer = self._ai_stream_pending.setdefault(thread_id, [])

            buffer.append(str(piece))

            should_flush = now - self._ai_stream_last_emit.get(thread_id, 0.0) >= 0.06

        if should_flush:

            self.aiStreamFlushRequested.emit(thread_id)



    def _flush_ai_stream_delta(self, thread_id: str) -> None:

        with self._ai_stream_lock:

            buffer = self._ai_stream_pending.pop(thread_id, None)

            self._ai_stream_last_emit[thread_id] = time.monotonic()

        if buffer and not self._closed:

            self.aiStreamDelta.emit(thread_id, "".join(buffer))



    def _on_ai_stream_finished(self, thread_id: str, ok: bool, error: str) -> None:

        if self._closed or not thread_id:

            return

        self._ai_stream_threads.discard(thread_id)

        if not ok:

            self._ai_stream_cancelled.discard(thread_id)

            self._ai_active_counts.pop(thread_id, None)

            self.chat_view.set_thread_ai_replying(thread_id, False)

        queued = self._ai_queued_triggers.pop(thread_id, None)

        if queued is not None:

            QTimer.singleShot(0, lambda committed=queued: self._on_ai_trigger_requested(committed))



    def _begin_thread_ai_activity(self, thread_id: str, sender_name: str = "") -> None:

        if self._closed or not thread_id:

            return

        self._ai_active_counts[thread_id] = self._ai_active_counts.get(thread_id, 0) + 1

        self.chat_view.set_thread_ai_replying(thread_id, True, sender_name)



    def _end_thread_ai_activity(self, thread_id: str) -> None:

        if not thread_id:

            return

        remaining = max(0, self._ai_active_counts.get(thread_id, 0) - 1)

        if remaining == 0:

            self._ai_active_counts.pop(thread_id, None)

            if not self._closed:

                self.chat_view.set_thread_ai_replying(thread_id, False)

        else:

            self._ai_active_counts[thread_id] = remaining



    def _enqueue_or_trigger_live_ai(self, committed: dict[str, Any], settings: AiSettings) -> None:

        thread_id = str(committed.get("threadId") or "")

        if not thread_id or not settings.enabled:

            return

        if not settings.companion_mode or settings.companion_debounce_ms <= 0:

            self.aiTriggerRequested.emit(committed)

            return

        text = str(committed.get("text") or "")

        conv = self.storage.get_conversation(self.account_id, thread_id) or {}

        thread_kind = "group" if (committed.get("threadKind") == "group" or conv.get("kind") == "group") else "user"

        has_cmd = extract_ai_command(

            text,

            settings.commands,

            committed.get("mentions"),

            allow_empty=True,

        ) is not None

        should_buffer = (

            thread_kind == "user"

            or has_cmd

            or bool(self._room_sessions.peek_pending(thread_id))

            or self._room_sessions.is_generating(thread_id)

        )

        if not should_buffer:

            return

        delay_ms = compute_debounce_ms(text, settings.companion_debounce_ms)

        info = self._room_sessions.enqueue_message(thread_id, committed, debounce_ms=delay_ms)

        if info.get("aborted_inflight"):

            self._ai_stream_cancelled.add(thread_id)



    def _on_room_session_flushed(self, thread_id: str, batch: object) -> None:

        if self._closed or not isinstance(batch, list) or not batch:

            return

        settings = self._effective_ai_settings(thread_id)

        if not settings.enabled:

            return

        conv = self.storage.get_conversation(self.account_id, thread_id) or {}

        is_group = conv.get("kind") == "group"

        chosen = None

        for item in reversed(batch):

            if not isinstance(item, dict):

                continue

            item_kind = "group" if (item.get("threadKind") == "group" or is_group) else "user"

            if item_kind == "user" or extract_ai_command(

                str(item.get("text") or ""),

                settings.commands,

                item.get("mentions"),

                allow_empty=True,

            ) is not None:

                chosen = dict(item)

                break

        if chosen is not None:

            self._on_ai_trigger_requested(chosen)



    def _build_companion_turn_payload(

        self,

        *,

        thread_id: str,

        settings: AiSettings,

        recent_messages: list[dict[str, Any]],

        query: str,

        sender_id: str = "",

    ) -> tuple[dict[str, Any], MediaCatalog]:

        db_stickers = self.storage.list_ai_stickers(self.account_id, enabled_only=True) if settings.sticker_enabled else []

        db_weakness = self.storage.list_weakness_photos(self.account_id, thread_id=thread_id, status="active", limit=20)

        catalog = MediaCatalog.load(db_stickers=db_stickers, db_weakness_photos=db_weakness)



        seen_uids: list[str] = []

        names_by_uid: dict[str, str] = {}

        for msg in recent_messages[-15:]:

            if not isinstance(msg, dict) or msg.get("is_self"):

                continue

            uid = str(msg.get("sender_id") or "").strip()

            if uid and uid not in seen_uids:

                seen_uids.append(uid)

            dname = " ".join(str(msg.get("resolved_sender_name") or msg.get("sender_name") or "").split()).strip()

            if uid and dname and uid not in names_by_uid:

                names_by_uid[uid] = dname





        cards: list[dict[str, Any]] = []

        invoker_uid = str(sender_id or "").strip()

        target_uids = [invoker_uid] if invoker_uid else seen_uids[:2]

        if target_uids:

            personas = {

                str(item["user_id"]): item

                for item in self.storage.list_user_personas(

                    self.account_id, user_ids=target_uids, limit=len(target_uids)

                )

            }

            for uid in target_uids:

                persona_entry = personas.get(uid)

                pj = (

                    persona_entry.get("persona")

                    if isinstance(persona_entry, dict) and isinstance(persona_entry.get("persona"), dict)

                    else {}

                )

                profile = self.storage.get_ai_member_profile(self.account_id, uid) or {}

                passive = build_passive_profile_card(profile, persona_entry)

                card: dict[str, Any] = {

                    "uid": uid,

                    "name": (persona_entry or {}).get("display_name")

                    or pj.get("name")

                    or names_by_uid.get(uid, uid),

                }

                if persona_entry:

                    try:

                        affection = int(persona_entry.get("affection_score", 50))

                    except (TypeError, ValueError):

                        affection = 50

                    card.update(

                        {

                            "affection_score": affection,

                            "vibe": pj.get("vibe", ""),

                            "roast_points": (pj.get("roast_points") or [])[:3],

                            "inside_jokes": (pj.get("inside_jokes") or [])[:2],

                            "communication_style": pj.get("communication_style", ""),

                        }

                    )

                if passive:

                    card["passive_profile"] = passive

                if persona_entry or passive:

                    cards.append(card)

        cards_json = json.dumps(cards, ensure_ascii=False, separators=(",", ":")) if cards else "[]"

        quote_hint = None

        for msg in reversed(recent_messages):

            if isinstance(msg, dict) and isinstance(msg.get("quote"), dict):

                quote_hint = msg["quote"]

                break

        retrieval_query = build_memory_query(query, recent_messages, quote_hint)

        episodic_hits = self.storage.search_episodic_memories_semantic(

            self.account_id, thread_id, retrieval_query, limit=5

        )

        packet = build_memory_packet(

            persona_cards_json=cards_json,

            episodic_memories=episodic_hits,

        )

        transcript = format_multi_speaker_transcript(recent_messages, limit=12)



        payload = {

            "persona_cards_json": packet["core_profile_json"],

            "episodic_memories": packet["episodic_memories"],

            "sticker_keys": catalog.format_sticker_keys(max_items=6),

            "meme_keys": catalog.format_meme_keys(max_items=6),

            "transcript": transcript,

            "budget_tokens": min(1000, int(settings.companion_budget_tokens or 1000)),

            "memory_tokens": packet["estimated_tokens"],

        }

        return payload, catalog



    def _on_ai_trigger_requested(self, committed: object) -> None:

        if self._closed or not isinstance(committed, dict):

            return

        settings = self.ai_settings

        if not settings.enabled:

            return

        if not self.supervisor or not self.supervisor.is_connected():

            return



        thread_id = str(committed.get("threadId") or "")

        message_id = str(committed.get("messageId") or "")

        text = str(committed.get("text") or "")

        if not thread_id or not message_id:

            return

        settings = self._effective_ai_settings(thread_id)

        if not settings.enabled:

            return

        if message_id in self._ai_answered_msg_ids:

            return



        # Skip stale replayed messages (e.g. from local spool on restart).

        now_ms = time.time_ns() // 1_000_000

        server_ts_ms = committed.get("serverTsMs")

        if server_ts_ms is not None:

            try:

                if now_ms - int(server_ts_ms) > self._ai_max_age_ms:

                    return

            except (TypeError, ValueError):

                pass



        if not self.storage.is_conversation_ai_enabled(self.account_id, thread_id):

            return



        conv = self.storage.get_conversation(self.account_id, thread_id) or {}

        thread_kind = "group" if (committed.get("threadKind") == "group" or conv.get("kind") == "group") else "user"

        extracted = extract_ai_command(

            text,

            settings.commands,

            committed.get("mentions"),

            allow_empty=True,

        )

        if extracted is not None:

            _matched_cmd, query = extracted

        elif thread_kind == "user":

            query = text.strip()

        else:

            return

        if not query:

            has_media = bool(

                committed.get("mediaIds")

                or self.storage.list_media_for_message(self.account_id, message_id)

            )

            if not has_media:

                return

            query = "Hãy phân tích tin nhắn hoặc tệp đính kèm này."



        if thread_id in self._ai_stream_threads:

            self._ai_queued_triggers[thread_id] = dict(committed)

            return



        sender_id = str(committed.get("senderId") or "")

        cooldown_key = (thread_id, sender_id)

        now_mono = time.monotonic()

        if settings.cooldown_seconds > 0:

            last_mono = self._ai_cooldowns.get(cooldown_key, 0.0)

            if now_mono - last_mono < settings.cooldown_seconds:

                return

            self._ai_cooldowns[cooldown_key] = now_mono

            if len(self._ai_cooldowns) > 1000:

                self._ai_cooldowns.clear()



        if len(self._ai_answered_msg_ids) > 2000:

            self._ai_answered_msg_ids.clear()

        self._ai_answered_msg_ids.add(message_id)

        self._ai_stream_threads.add(thread_id)



        sender_name = str(committed.get("senderName") or "").strip()

        cli_msg_id = str(committed.get("cliMsgId") or message_id).strip() or message_id

        self._begin_thread_ai_activity(thread_id, sender_name)



        def task() -> None:

            _room_mutex, abort_ctrl = self._room_sessions.begin_generation(thread_id)

            def should_cancel() -> bool:
                return thread_id in self._ai_stream_cancelled or abort_ctrl.aborted

            remaining_batch: list[dict[str, Any]] = []

            try:

                secrets_data = self.ai_secrets.load()

                primary_key = secrets_data.get("apiKey", "")

                fallback_key = secrets_data.get("fallbackApiKey", "")

                if settings.provider not in ("ollama", "custom") and not primary_key:

                    raise ValueError("Chưa cấu hình API Key cho AI.")

                if settings.provider == "custom" and not settings.base_url:

                    raise ValueError("Chưa cấu hình Base URL cho AI.")



                recent, context_summary = self._prepare_ai_context(thread_id, settings)

                history = [item for item in recent if str(item.get("message_id") or "") != message_id]

                if context_summary is None:

                    history = history[-settings.history_limit :] if settings.history_limit > 0 else []

                history = self._with_face_context(self._format_ai_history(history, is_group=thread_kind == "group"))

                recent_message_ids = {str(item.get("message_id") or "") for item in history}

                stored_trigger_msg = self.storage.get_message(self.account_id, message_id) or {}

                incoming_quote = committed.get("quote") or stored_trigger_msg.get("quote")

                quote_dict = incoming_quote if isinstance(incoming_quote, dict) else None

                retrieval_query = self._ask_context_query(query, history, quote=quote_dict)

                retrieval_before = self._message_sort_key(history[0]) if history else (

                    self._message_sort_key(recent[0]) if recent else None

                )



                quote_payload: dict[str, Any] | None = None

                if settings.quote_reply and message_id != "0" and cli_msg_id != "0":

                    quote_sender = sender_id or (thread_id if thread_kind == "user" else "")

                    if quote_sender:

                        quote_payload = {

                            "messageId": message_id,

                            "msgId": message_id,

                            "cliMsgId": cli_msg_id,

                            "senderId": quote_sender,

                            "senderName": sender_name or str(conv.get("name") or ""),

                            "content": text,

                            "msgType": "webchat",

                        }



                group_purpose, participants = self._collect_thread_members(

                    thread_id, thread_kind, recent

                )

                board_items = self._thread_board_context(thread_id, thread_kind)

                customer_context = {

                    "thread_name": str(conv.get("name") or thread_id),

                    "is_group": thread_kind == "group",

                    "sender_name": sender_name,

                    "sender_id": sender_id,

                    "group_purpose": group_purpose,

                    "participants": participants,

                    "board_items": board_items,

                }

                extra_user_ids: list[str] = []

                if quote_dict:

                    q_uid = str(quote_dict.get("senderId") or quote_dict.get("sender_id") or "").strip()

                    if q_uid:

                        extra_user_ids.append(q_uid)

                mentions = committed.get("mentions") or stored_trigger_msg.get("mentions")

                if isinstance(mentions, list):

                    for mention in mentions:

                        if isinstance(mention, dict):

                            muid = str(mention.get("uid") or mention.get("userId") or mention.get("id") or "").strip()

                            if muid:

                                extra_user_ids.append(muid)

                memory_context = self._memory_context_for_reply(

                    thread_id,

                    sender_id,

                    settings,

                    recent_messages=recent,

                    query=retrieval_query,

                    extra_user_ids=extra_user_ids,

                )

                chat_tools, chat_tool_executor = self._chat_memory_tools_for_reply(

                    thread_id=thread_id,

                    thread_kind=thread_kind,

                    message_id=message_id,

                    sender_id=sender_id,

                    sender_name=sender_name,

                    conv=conv,

                    settings=settings,

                )

                ctx_tools, ctx_tool_executor = self._chat_context_and_weakness_tools_for_reply(

                    thread_id=thread_id,

                    thread_kind=thread_kind,

                    message_id=message_id,

                    sender_id=sender_id,

                    sender_name=sender_name,

                    recent_messages=recent,

                    settings=settings,

                    allow_weakness_send=True,

                )

                sticker_tools, sticker_tool_executor = self._chat_sticker_tools_for_reply(

                    thread_id=thread_id,

                    settings=settings,

                )

                combined_tools = tuple(chat_tools or ()) + tuple(ctx_tools or ()) + tuple(sticker_tools or ())

                ctx_tool_names = {

                    str(t.get("name") or "") for t in (ctx_tools or ()) if isinstance(t, dict)

                }



                def run_chat_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:

                    if sticker_tool_executor is not None and name == STICKER_TOOL_NAME:

                        return sticker_tool_executor(name, args)

                    if ctx_tool_executor is not None and name in ctx_tool_names:

                        return ctx_tool_executor(name, args)

                    if chat_tool_executor is not None:

                        return chat_tool_executor(name, args)

                    return {"ok": False, "error": f"Công cụ không hợp lệ: {name}"}



                def run_inline_tool(name: str, argument: str) -> dict[str, Any]:

                    low = str(name or "").strip().casefold()

                    arg = str(argument or "").strip()

                    if low in {"search", "google", "web"}:

                        if settings.google_search_enabled:

                            hits = self._google_search_evidence(arg, settings)

                            if hits:

                                return {"ok": True, "source": "google", "results": hits}

                        return run_chat_tool("search_conversation_context", {"query": arg, "limit": 6})

                    if low in {"context", "history", "chat"}:

                        return run_chat_tool("search_conversation_context", {"query": arg, "limit": 8})

                    if low in {"member", "profile", "lookup"}:

                        return run_chat_tool("lookup_member_info", {"query": arg})

                    if low in {"time", "date", "clock"}:

                        return {"ok": True, "now": time.strftime("%Y-%m-%d %H:%M:%S")}

                    return {"ok": False, "error": f"Tool không hỗ trợ: {name}"}



                evidence: list[dict[str, str]] = []

                if quote_dict:

                    q_sender = str(quote_dict.get("senderName") or quote_dict.get("sender_name") or quote_dict.get("senderId") or "không rõ")

                    q_uid = str(quote_dict.get("senderId") or quote_dict.get("sender_id") or "")

                    q_text = str(quote_dict.get("text") or quote_dict.get("title") or "").strip()

                    q_mid = str(quote_dict.get("messageId") or quote_dict.get("msgId") or "").strip()

                    if q_text or q_sender:

                        evidence.append({

                            "source": f"quote:{q_mid or 'reply'}",

                            "locator": q_mid or message_id,

                            "content": (

                                f"Tin nhắn được trích dẫn bởi người hỏi:\n"

                                f"Người gửi gốc: {q_sender}" + (f" (ID: {q_uid})" if q_uid else "") + "\n"

                                f"Nội dung gốc: {q_text or '[Hình ảnh / Tệp đính kèm]'}"

                            ),

                        })

                if context_summary and context_summary.get("summary"):

                    evidence.append({

                        "source": f"context-summary:{thread_id}",

                        "content": str(context_summary.get("summary") or ""),
                        "event_at_ms": context_summary.get("coverage_event_at_ms") or 0,
                        "received_at_ms": context_summary.get("coverage_received_at_ms") or 0,

                    })

                evidence.extend(self._ask_local_evidence(

                    thread_id,

                    retrieval_query,

                    settings,

                    message_id,

                    recent_message_ids=recent_message_ids,

                    before=retrieval_before,

                ))

                committed_media_ids = committed.get("mediaIds")

                if not isinstance(committed_media_ids, (list, tuple)):

                    committed_media_ids = []

                stored_media_ids = [

                    str(item.get("media_id") or "")

                    for item in self.storage.list_media_for_message(self.account_id, message_id)

                ]

                quoted_media_ids: list[str] = []

                if quote_dict:

                    q_mid = str(quote_dict.get("messageId") or quote_dict.get("msgId") or "").strip()

                    if q_mid:

                        quoted_media_ids = [

                            str(item.get("media_id") or "")

                            for item in self.storage.list_media_for_message(self.account_id, q_mid)

                        ]

                media_ids = list(dict.fromkeys(

                    str(item or "").strip()

                    for item in [*committed_media_ids, *stored_media_ids, *quoted_media_ids]

                    if str(item or "").strip()

                ))

                media_evidence, ask_images = self._ask_media_evidence(media_ids, settings)

                effective_query = query

                if quote_dict:

                    q_sender = str(quote_dict.get("senderName") or quote_dict.get("sender_name") or "").strip()

                    q_text = " ".join(str(quote_dict.get("text") or quote_dict.get("title") or "").split())[:240]

                    if q_text:

                        effective_query = f"(Trả lời tin nhắn của {q_sender or 'ai đó'}: \"{q_text}\") {query}"

                evidence = [*media_evidence, *evidence, *self._google_search_evidence(query, settings)]



                route = ModelRouter.select_route(effective_query, settings)

                active_settings = settings

                active_primary_key = primary_key

                if route.provider != settings.provider or route.model != settings.model or route.base_url != settings.base_url:

                    active_settings = replace(

                        settings,

                        provider=route.provider,

                        model=route.model,

                        base_url=route.base_url,

                    )

                    if route.provider == settings.fallback_provider and fallback_key:

                        active_primary_key = fallback_key



                companion_kwargs: dict[str, Any] = {}

                if active_settings.companion_mode:

                    companion_ctx, media_catalog = self._build_companion_turn_payload(

                        thread_id=thread_id,

                        settings=active_settings,

                        recent_messages=recent,

                        query=retrieval_query,

                        sender_id=sender_id,

                    )

                    parsed_holder: dict[str, Any] = {

                        "catalog": media_catalog,

                        "humanizer_enabled": bool(active_settings.companion_humanizer_enabled),

                        "parsed": None,

                    }

                    self._ai_turn_companion_meta[thread_id] = parsed_holder



                    def on_companion_parsed(parsed: ParsedCompanionReply) -> None:

                        parsed_holder["parsed"] = parsed



                    companion_kwargs = {

                        "companion_context": companion_ctx,

                        "media_catalog": media_catalog,

                        "inline_tool_executor": run_inline_tool,

                        "on_companion_parsed": on_companion_parsed,

                    }



                self._ai_stream_cancelled.discard(thread_id)

                if not self._closed:

                    self.aiStreamStarted.emit(thread_id, {

                        "provider": active_settings.provider,

                        "model": active_settings.model,

                        "sender_name": sender_name,

                        "budget": int(active_settings.input_token_budget),

                    })



                def on_delta(piece: str) -> None:

                    if thread_id in self._ai_stream_cancelled or abort_ctrl.aborted:

                        raise AiStreamCancelled("Người dùng đã dừng phản hồi AI.")

                    self._emit_ai_stream_delta(thread_id, piece)



                reply_result = self.ai_engine.generate_reply(

                    settings=active_settings,

                    api_key=active_primary_key,

                    fallback_api_key=fallback_key,

                    query=effective_query,

                    history=history,

                    customer_context=customer_context,

                    memory_context=memory_context,

                    untrusted_evidence=evidence,

                    images=ask_images,

                    allow_cloud=active_settings.allow_cloud_vision,

                    on_delta=on_delta,

                    tools=combined_tools or None,

                    tool_executor=run_chat_tool if combined_tools else None,
                    should_cancel=should_cancel,
                    on_tool_event=lambda event: self.aiToolStatus.emit(thread_id, event),

                    **companion_kwargs,

                )

                chunks = reply_result.get("chunks") or [] if isinstance(reply_result, dict) else list(reply_result or [])

                if abort_ctrl.aborted:

                    raise AiStreamCancelled("Đã hủy lượt AI do có tin nhắn mới xen vào.")

                self.aiStreamFlushRequested.emit(thread_id)

                if not self._closed:

                    self.aiStreamFinished.emit(thread_id, True, "")

                    self.aiReplyReady.emit(thread_id, thread_kind, chunks, quote_payload)

            except AiStreamCancelled:

                self._ai_turn_stickers.pop(thread_id, None)

                self._ai_turn_weakness_photos.pop(thread_id, None)

                self._ai_turn_companion_meta.pop(thread_id, None)

                self.aiStreamFlushRequested.emit(thread_id)

                if not self._closed:

                    self.aiStreamFinished.emit(thread_id, False, "cancelled")

            except Exception as error:

                self._ai_turn_stickers.pop(thread_id, None)

                self._ai_turn_weakness_photos.pop(thread_id, None)

                self._ai_turn_companion_meta.pop(thread_id, None)

                self.aiStreamFlushRequested.emit(thread_id)

                LOG.warning("AI trả lời thất bại cho %s: %s", thread_id, error)

                if not self._closed:

                    self.aiStreamFinished.emit(thread_id, False, str(error))

                    self.aiReplyFailed.emit(thread_id, str(error))

            finally:

                self._ai_stream_cancelled.discard(thread_id)

                remaining_batch = self._room_sessions.end_generation(thread_id, abort_ctrl)

                if remaining_batch and not self._closed:

                    self.roomSessionFlushed.emit(thread_id, remaining_batch)



        self._ai_pool.start(_AiCallableTask(task))



    def _resolve_reply_quote(

        self,

        thread_id: str,

        thread_kind: str,

        parsed: ParsedCompanionReply | None,

        default_quote: object,

    ) -> dict[str, Any] | None:

        if parsed and parsed.reply_to_message_id:

            target_msg = self.storage.get_message(self.account_id, parsed.reply_to_message_id)

            if isinstance(target_msg, dict) and str(target_msg.get("thread_id") or "") == thread_id:

                sender_id = str(target_msg.get("sender_id") or (thread_id if thread_kind == "user" else ""))

                cli_mid = str(target_msg.get("cli_msg_id") or parsed.reply_to_message_id)

                if sender_id:

                    return {

                        "messageId": str(target_msg.get("message_id") or parsed.reply_to_message_id),

                        "msgId": str(target_msg.get("message_id") or parsed.reply_to_message_id),

                        "cliMsgId": cli_mid,

                        "senderId": sender_id,

                        "senderName": str(target_msg.get("resolved_sender_name") or target_msg.get("sender_name") or ""),

                        "content": str(target_msg.get("text") or ""),

                        "msgType": "webchat",

                    }

        return dict(default_quote) if isinstance(default_quote, dict) else None



    def _on_ai_reply_ready(self, thread_id: str, thread_kind: str, chunks: object, quote: object) -> None:

        companion_meta = self._ai_turn_companion_meta.pop(thread_id, None) or {}

        if self._closed or not self.storage.conversation_exists(self.account_id, thread_id):

            self._ai_turn_stickers.pop(thread_id, None)

            self._ai_turn_weakness_photos.pop(thread_id, None)

            self._end_thread_ai_activity(thread_id)

            return

        if not self.supervisor or not self.supervisor.is_connected():

            self._ai_turn_stickers.pop(thread_id, None)

            self._ai_turn_weakness_photos.pop(thread_id, None)

            self._end_thread_ai_activity(thread_id)

            return

        valid_chunks = [str(c or "").strip() for c in chunks] if isinstance(chunks, list) else []

        valid_chunks = [c for c in valid_chunks if c]

        queued_stickers = self._ai_turn_stickers.pop(thread_id, [])

        queued_weakness = self._ai_turn_weakness_photos.pop(thread_id, [])



        parsed: ParsedCompanionReply | None = companion_meta.get("parsed")

        catalog: MediaCatalog | None = companion_meta.get("catalog")

        if parsed is not None and catalog is not None:

            for s_key in parsed.sticker_keys:

                s_item = catalog.sticker_items_by_key.get(s_key)

                if s_item is None:

                    desc = catalog.stickers.get(s_key) or s_key

                    s_item = self.sticker_service.pick_for_emotion(desc) or self.sticker_service.pick_for_emotion(s_key)

                if isinstance(s_item, dict):

                    queued_stickers.append({"item": s_item, "emotion": s_key})

            for m_key in parsed.meme_keys:

                wp = catalog.meme_items_by_key.get(m_key) or self.storage.get_weakness_photo(self.account_id, m_key)

                if isinstance(wp, dict) and wp not in queued_weakness:

                    queued_weakness.append(wp)

                    if wp.get("photo_id"):

                        self.storage.mark_weakness_photo_used(self.account_id, str(wp["photo_id"]))



        if not valid_chunks and not queued_stickers and not queued_weakness:

            self._end_thread_ai_activity(thread_id)

            return



        effective_quote = self._resolve_reply_quote(thread_id, thread_kind, parsed, quote)



        def _send_text_bubble(text: str, attach_quote: bool) -> None:

            if self._closed or not self.supervisor or not self.supervisor.is_connected():

                return

            request_id = f"ai:{uuid.uuid4()}"

            self._pending_ai_outbound.add(request_id)

            self._ai_outbound_threads[request_id] = thread_id

            self._ai_active_counts[thread_id] = self._ai_active_counts.get(thread_id, 0) + 1

            command: dict[str, Any] = {

                "requestId": request_id,

                "threadId": thread_id,

                "threadKind": "group" if thread_kind == "group" else "user",

                "text": text,

                "mentions": [],

                "attachments": [],

            }

            if attach_quote and isinstance(effective_quote, dict):

                command["quote"] = dict(effective_quote)

            self.supervisor.send_message(command)

            QTimer.singleShot(30_000, lambda rid=request_id: self._expire_ai_outbound(rid))



        def _send_trailing_media() -> None:

            for entry in queued_stickers:

                sticker = entry.get("item") if isinstance(entry, dict) else None

                if isinstance(sticker, dict):

                    self._send_ai_sticker(thread_id, thread_kind, sticker)

            for photo in queued_weakness:

                if isinstance(photo, dict):

                    self._send_ai_weakness_photo(thread_id, thread_kind, photo)

            self._end_thread_ai_activity(thread_id)



        humanizer_enabled = bool(companion_meta.get("humanizer_enabled", False))

        if len(valid_chunks) <= 1 or not humanizer_enabled:

            for index, text in enumerate(valid_chunks):

                _send_text_bubble(text, index == 0)

            _send_trailing_media()

            return



        # Sequential human-like bubble dispatching with typing delay (non-blocking Qt timers)

        _send_text_bubble(valid_chunks[0], True)

        remaining_bubbles = list(valid_chunks[1:])



        def _dispatch_next_bubble() -> None:

            if self._closed or not remaining_bubbles:

                _send_trailing_media()

                return

            next_text = remaining_bubbles.pop(0)

            _send_text_bubble(next_text, False)

            if not remaining_bubbles:

                _send_trailing_media()

                return

            delay = compute_typing_delay_ms(remaining_bubbles[0])

            timer = QTimer(self)

            timer.setSingleShot(True)

            timer.setInterval(delay)

            self._humanizer_timers.append(timer)

            timer.timeout.connect(lambda t=timer: _on_timer_done(t))

            timer.start()



        def _on_timer_done(timer: QTimer) -> None:

            if timer in self._humanizer_timers:

                self._humanizer_timers.remove(timer)

            timer.deleteLater()

            _dispatch_next_bubble()



        first_delay = compute_typing_delay_ms(remaining_bubbles[0])

        first_timer = QTimer(self)

        first_timer.setSingleShot(True)

        first_timer.setInterval(first_delay)

        self._humanizer_timers.append(first_timer)

        first_timer.timeout.connect(lambda t=first_timer: _on_timer_done(t))

        first_timer.start()



    def _send_ai_weakness_photo(self, thread_id: str, thread_kind: str, photo: dict[str, Any]) -> None:

        """Stage and send one collected ảnh dìm image attachment for an AI reply."""

        if self._closed or not thread_id or not isinstance(photo, dict):

            return

        if not self.supervisor or not self.supervisor.is_connected():

            return

        rel = str(photo.get("relative_path") or "").strip()

        if not rel:

            return

        media_root = self.paths.media_dir.resolve()

        blob = (media_root / rel).resolve()

        try:

            blob.relative_to(media_root)

        except ValueError:

            return

        if not blob.is_file():

            return

        send_blob = blob

        spec = _detect_image_spec(blob)

        if spec is not None and spec[0] not in _IMAGE_FORMAT_SPECS:

            # Transcode unsupported image formats (e.g., BMP/TIFF/AVIF) to PNG

            # because sidecar validateAttachment only allows jpg/png/webp/gif.

            try:

                from PIL import Image



                self.paths.media_tmp_dir.mkdir(parents=True, exist_ok=True)

                converted_path = self.paths.media_tmp_dir / f"weakness-{uuid.uuid4().hex}.png"

                with Image.open(blob) as im:

                    im.convert("RGBA").save(converted_path, format="PNG")

                send_blob = converted_path

            except Exception:

                return

        try:

            attachment = _image_attachment(

                send_blob,

                original_name=photo.get("original_name") or "anh-dim",

                mime_hint=photo.get("detected_mime") or photo.get("declared_mime"),

            )

        except OSError:

            return

        if int(attachment["declaredSize"]) <= 0:

            return

        request_id = f"ai:{uuid.uuid4()}"

        command: dict[str, Any] = {

            "requestId": request_id,

            "threadId": thread_id,

            "threadKind": "group" if thread_kind == "group" else "user",

            "text": "",

            "mentions": [],

            "attachments": [attachment],

        }

        self._pending_outbound[request_id] = {

            "payload": {},

            "prepared": command,

            "accountId": self.account_id,

            "aiAttachment": True,

        }

        self._begin_thread_ai_activity(thread_id)

        QTimer.singleShot(

            180_000,

            lambda rid=request_id: self._finish_outbound_failure(

                rid, "Gửi ảnh dìm AI quá lâu không có phản hồi."

            ),

        )

        self._outbound_pool.start(

            _OutboundStageTask(self.paths, request_id, [attachment], self.outboundStaged.emit)

        )



    def _send_ai_sticker(self, thread_id: str, thread_kind: str, item: dict[str, Any]) -> None:

        """Send one sticker for an AI reply, either natively or as an image."""

        if self._closed or not thread_id or not isinstance(item, dict):

            return

        if not self.supervisor or not self.supervisor.is_connected():

            return

        request_id = f"ai:{uuid.uuid4()}"

        command: dict[str, Any] = {

            "requestId": request_id,

            "threadId": thread_id,

            "threadKind": "group" if thread_kind == "group" else "user",

            "text": "",

            "mentions": [],

            "attachments": [],

        }

        zalo_id = item.get("zalo_id")

        zalo_cate_id = item.get("zalo_cate_id")

        if zalo_id not in (None, "") and zalo_cate_id not in (None, ""):

            try:

                sticker_type = int(item.get("zalo_type") or 1)

            except (TypeError, ValueError, OverflowError):

                sticker_type = 1

            command["sticker"] = {

                "id": str(zalo_id),

                "cateId": str(zalo_cate_id),

                "type": str(max(1, sticker_type)),

            }

            self._pending_ai_outbound.add(request_id)

            self._ai_outbound_threads[request_id] = thread_id

            self._begin_thread_ai_activity(thread_id)

            self.supervisor.send_message(command)

            QTimer.singleShot(30_000, lambda rid=request_id: self._expire_ai_outbound(rid))

            return

        try:

            attachment = self.sticker_service.attachment_for(item)

        except Exception as error:

            LOG.warning("Không gửi được sticker AI %s: %s", item.get("sticker_id"), error)

            return

        if self._start_custom_sticker(request_id, command, attachment, ai_sticker=True):

            self._begin_thread_ai_activity(thread_id)

            QTimer.singleShot(

                180_000,

                lambda rid=request_id: self._finish_outbound_failure(

                    rid, "Gửi sticker AI quá lâu không có phản hồi."

                ),

            )

            return

        self._pending_outbound[request_id] = {

            "payload": {},

            "prepared": {**command, "attachments": [attachment]},

            "accountId": self.account_id,

            "aiSticker": True,

        }

        self._begin_thread_ai_activity(thread_id)

        QTimer.singleShot(

            180_000,

            lambda rid=request_id: self._finish_outbound_failure(

                rid, "Gửi sticker AI quá lâu không có phản hồi."

            ),

        )

        self._outbound_pool.start(

            _OutboundStageTask(self.paths, request_id, [attachment], self.outboundStaged.emit)

        )



    def _expire_ai_outbound(self, request_id: str) -> None:

        if request_id in self._pending_ai_outbound:

            self._pending_ai_outbound.discard(request_id)

            thread_id = self._ai_outbound_threads.pop(request_id, "")

            if thread_id:

                self._end_thread_ai_activity(thread_id)



    def _on_ai_reply_failed(self, thread_id: str, error_message: str) -> None:

        self._end_thread_ai_activity(thread_id)

        if not self._closed:

            self.window.show_toast(f"AI phản hồi lỗi: {error_message}", "error")



    def close(self) -> None:

        if self._closed:

            return

        self._closed = True

        self._interrupt_backfill("Đã đóng ứng dụng khi đang tải lịch sử.")

        self._board_refresh_timer.stop()

        self._board_requests.clear()

        self._member_refresh_timer.stop()

        self._member_requests.clear()

        self._conversation_state_timer.stop()

        self._conversation_state_request = None

        self._ai_job_timer.stop()

        self._ai_page_reload_timer.stop()

        self._room_sessions.close()

        self._shadow_profiler.close()

        for timer in list(self._humanizer_timers):

            try:

                timer.stop()

            except Exception:

                pass

        self._humanizer_timers.clear()

        self.chat_view._ai_anim_timer.stop()

        self._ai_stream_cancelled.update(self._ai_stream_threads)

        self._ai_pool.clear()

        self._ai_background_pool.clear()

        self._media_understanding_pool.clear()

        self._export_pool.waitForDone(1000)

        self._outbound_pool.waitForDone(1000)

        self._ai_pool.waitForDone(2000)

        self._ai_background_pool.waitForDone(2000)

        self._media_understanding_pool.waitForDone(1000)

        if self.tunnel:

            self.tunnel.stop()

            self.tunnel.deleteLater()

            self.tunnel = None

        if self.supervisor:

            self.supervisor.stop()

        self.archive_service.stop()

        self.media_service.stop()

        self.remote.stop()

        self.chat_view.composer.sticker_picker.shutdown()

        if self._zalo_import_picker is not None:

            self._zalo_import_picker.shutdown()

            self._zalo_import_picker.deleteLater()

            self._zalo_import_picker = None

        self.chat_view.composer.close()

        self.face_identity.close()

        self.storage.close()





def main() -> None:

    paths = AppPaths.default()

    paths.ensure()

    logging.basicConfig(

        level=logging.INFO,

        format="%(asctime)s %(levelname)s %(name)s %(message)s",

        handlers=[logging.FileHandler(paths.logs_dir / "notistalker.log", encoding="utf-8")],

    )

    restrict_path_permissions(paths.logs_dir / "notistalker.log")

    logging.getLogger("httpx").setLevel(logging.WARNING)

    logging.getLogger("httpcore").setLevel(logging.WARNING)

    if os.name == "nt":

        try:

            import ctypes



            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Notistalker.Desktop.App")

        except Exception:

            pass

    app = QApplication(sys.argv)

    app.setWindowIcon(brand_app_icon())

    lock = QLockFile(str(paths.lock_file))

    lock.setStaleLockTime(0)

    if not lock.tryLock(0):

        QMessageBox.critical(None, "Notistalker", "Notistalker đang chạy trong một phiên khác.")

        return

    app.setApplicationName("Notistalker")

    app.setOrganizationName("Notistalker")

    app.setStyleSheet(build_stylesheet("light"))

    try:

        controller = Controller(paths)

    except Exception as error:

        LOG.exception("Không thể khởi động Notistalker")

        QMessageBox.critical(None, "Notistalker", f"Không thể khởi động ứng dụng: {type(error).__name__}")

        return

    controller.window.show()

    app.aboutToQuit.connect(controller.close)

    if os.environ.get("NOTISTALKER_SMOKE_TEST") == "1":

        QTimer.singleShot(1200, app.quit)

    sys.exit(app.exec())


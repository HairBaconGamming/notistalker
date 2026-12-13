from __future__ import annotations

import base64
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .paths import AppPaths


def new_key() -> bytes:
    return secrets.token_bytes(32)


def new_token() -> str:
    return secrets.token_hex(32)


def derive_key(master_key: bytes, purpose: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"notistalker-v1",
        info=f"notistalker:{purpose}".encode(),
    ).derive(master_key)


def encrypt_bytes(key: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def decrypt_bytes(key: bytes, payload: bytes, aad: bytes = b"") -> bytes:
    if len(payload) < 13:
        raise ValueError("Dữ liệu mã hóa không hợp lệ")
    return AESGCM(key).decrypt(payload[:12], payload[12:], aad)


def encrypt_json(key: bytes, value: Any, aad: bytes = b"") -> bytes:
    plaintext = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return encrypt_bytes(key, plaintext, aad)


def decrypt_json(key: bytes, payload: bytes, aad: bytes = b"") -> Any:
    return json.loads(decrypt_bytes(key, payload, aad).decode())


def _restrict_windows_path(path: Path) -> None:
    if os.name != "nt":
        os.chmod(path, 0o700 if path.is_dir() else 0o600)
        return
    import win32api
    import win32file
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    try:
        user_sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()

    dacl = win32security.ACL()
    access = win32file.FILE_ALL_ACCESS
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, access, user_sid)
    descriptor = win32security.SECURITY_DESCRIPTOR()
    descriptor.SetSecurityDescriptorDacl(1, dacl, 0)
    win32security.SetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION, descriptor)


def restrict_path_permissions(path: Path) -> None:
    _restrict_windows_path(path)


def atomic_write(path: Path, data: bytes, private: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if private:
            _restrict_windows_path(temporary)
        os.replace(temporary, path)
        if private:
            _restrict_windows_path(path)
    finally:
        temporary.unlink(missing_ok=True)


class SecretsStore:
    def __init__(self, paths: AppPaths):
        self.paths = paths
        self.paths.ensure()
        self._master_key: bytes | None = None

    def _protect(self, data: bytes) -> bytes:
        if os.name != "nt":
            raise RuntimeError("Notistalker hiện yêu cầu Windows DPAPI để bảo vệ phiên Zalo.")
        import win32crypt

        result = win32crypt.CryptProtectData(data, "Notistalker master key", None, None, None, 0)
        if isinstance(result, tuple):
            candidates = [item for item in result if isinstance(item, (bytes, bytearray))]
            if len(candidates) != 1:
                raise RuntimeError("DPAPI trả về dữ liệu mã hóa không hợp lệ.")
            result = candidates[0]
        return bytes(result)

    def _unprotect(self, data: bytes) -> bytes:
        if os.name != "nt":
            raise RuntimeError("Notistalker hiện yêu cầu Windows DPAPI để bảo vệ phiên Zalo.")
        import win32crypt

        result = win32crypt.CryptUnprotectData(data, None, None, None, 0)
        candidates = list(result) if isinstance(result, tuple) else [result]
        byte_candidates = [bytes(item) for item in candidates if isinstance(item, (bytes, bytearray))]
        if len(byte_candidates) != 1:
            raise RuntimeError("DPAPI trả về khóa giải mã không hợp lệ.")
        return byte_candidates[0]

    def master_key(self) -> bytes:
        if self._master_key is not None:
            return self._master_key
        if self.paths.master_key_file.exists():
            protected = self.paths.master_key_file.read_bytes()
            master = self._unprotect(protected)
            if len(master) != 32:
                raise RuntimeError("Master key của Notistalker không hợp lệ.")
        else:
            master = new_key()
            atomic_write(self.paths.master_key_file, self._protect(master))
        self._master_key = master
        return master

    def key(self, purpose: str) -> bytes:
        return derive_key(self.master_key(), purpose)


class SessionStore:
    def __init__(self, paths: AppPaths, secrets_store: SecretsStore):
        self.paths = paths
        self.key = secrets_store.key("zalo-session")

    def save(self, account_id: str, session: Any) -> Path:
        envelope = {
            "version": 1,
            "createdAt": time.time_ns() // 1_000_000,
            "payload": base64.b64encode(encrypt_json(self.key, session, account_id.encode())).decode(),
        }
        path = self.paths.session_file(account_id)
        atomic_write(path, json.dumps(envelope, separators=(",", ":")).encode())
        return path

    def load(self, account_id: str) -> Any | None:
        path = self.paths.session_file(account_id)
        if not path.exists():
            return None
        envelope = json.loads(path.read_text(encoding="utf-8"))
        if envelope.get("version") != 1:
            raise RuntimeError("Phiên Zalo có phiên bản không được hỗ trợ.")
        payload = base64.b64decode(envelope["payload"], validate=True)
        return decrypt_json(self.key, payload, account_id.encode())

    def delete(self, account_id: str) -> None:
        self.paths.session_file(account_id).unlink(missing_ok=True)

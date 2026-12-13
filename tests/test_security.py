from __future__ import annotations

import pytest

from notistalker.paths import AppPaths
from notistalker.security import SecretsStore, SessionStore, decrypt_bytes, encrypt_bytes, new_key


def test_aes_gcm_roundtrip_and_tamper():
    key = new_key()
    payload = encrypt_bytes(key, b"tin nhan", b"account")
    assert decrypt_bytes(key, payload, b"account") == b"tin nhan"
    tampered = bytearray(payload)
    tampered[-1] ^= 1
    with pytest.raises(Exception):
        decrypt_bytes(key, bytes(tampered), b"account")


def test_dpapi_unprotect_accepts_either_tuple_order(tmp_path, monkeypatch):
    import win32crypt

    paths = AppPaths(tmp_path)
    store = SecretsStore(paths)
    key = b"k" * 32
    monkeypatch.setattr(win32crypt, "CryptUnprotectData", lambda *args, **kwargs: ("description", key))
    assert store._unprotect(b"encrypted") == key
    monkeypatch.setattr(win32crypt, "CryptUnprotectData", lambda *args, **kwargs: (key, "description"))
    assert store._unprotect(b"encrypted") == key


def test_session_store_uses_dpapi_and_encrypted_file(tmp_path):
    paths = AppPaths(tmp_path)
    secrets = SecretsStore(paths)
    store = SessionStore(paths, secrets)
    session = {"cookie": "bi-mat", "uid": "123"}
    path = store.save("account-1", session)
    assert path.exists()
    assert b"bi-mat" not in path.read_bytes()
    assert store.load("account-1") == session

    reloaded_secrets = SecretsStore(paths)
    reloaded_store = SessionStore(paths, reloaded_secrets)
    assert reloaded_secrets.master_key() == secrets.master_key()
    assert reloaded_store.load("account-1") == session

    store.delete("account-1")
    assert store.load("account-1") is None

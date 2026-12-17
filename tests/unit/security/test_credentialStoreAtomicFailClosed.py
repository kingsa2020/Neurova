# -*- coding: utf-8 -*-
"""secret_store 原子建钥与失败关闭（审计 C8 / F-09）。

缺陷实形：
- 读密钥文件 OSError 被吞后生成新钥写回（旧密文永久不可解）；
- 并发首建无锁/无 O_EXCL，多进程各自生成、后写覆盖；
- 加密异常回退明文，解密失败回原密文（故障静默）；
- `_KEY_FILE` 在 import 期由 dataPath 钉死，进程内切换数据根不生效。
"""

import secrets
import threading
from pathlib import Path

import pytest

from neurova.security import secret_store


def _useKeyFile(monkeypatch, tmp_path) -> Path:
    key_path = tmp_path / ".secret_key"
    monkeypatch.setattr(secret_store, "_KEY_FILE", str(key_path))
    return key_path


def test_read_failure_does_not_rotate_key(monkeypatch, tmp_path):
    key_path = _useKeyFile(monkeypatch, tmp_path)
    key_path.write_bytes(b"old-key")
    original = Path.read_bytes

    def failing_read(self):
        if self == key_path:
            raise OSError("locked by another process")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", failing_read)

    with pytest.raises(RuntimeError, match="读取密钥文件失败"):
        secret_store._load_or_create_key()
    assert open(key_path, "rb").read() == b"old-key", "读失败后覆盖了旧密钥"


def test_concurrent_first_creation_converges_to_one_key(monkeypatch, tmp_path):
    key_path = _useKeyFile(monkeypatch, tmp_path)
    counter = iter(range(1, 1000))
    counter_lock = threading.Lock()

    def uniqueToken(_nbytes=32):
        with counter_lock:
            return f"key-{next(counter)}"

    monkeypatch.setattr(secrets, "token_urlsafe", uniqueToken)

    barrier = threading.Barrier(8)
    results, errors = [], []

    def worker():
        barrier.wait()
        try:
            results.append(secret_store._load_or_create_key())
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发建钥异常：{errors}"
    assert len(set(results)) == 1, f"并发首建返回不同密钥：{set(results)}"
    assert open(key_path, "rb").read() == results[0]


def test_encrypt_failure_never_returns_plaintext(monkeypatch):
    def broken():
        raise RuntimeError("no key material")

    monkeypatch.setattr(secret_store, "_load_or_create_key", broken)
    with pytest.raises(RuntimeError, match="加密失败"):
        secret_store.encrypt_secret("PLAINTEXT-SECRET")


def test_decrypt_failure_never_returns_ciphertext(monkeypatch, tmp_path):
    key_path = _useKeyFile(monkeypatch, tmp_path)
    key_path.write_bytes(b"key-one")
    sealed = secret_store.encrypt_secret("S3CRET")
    assert sealed.startswith(secret_store._ENC_PREFIX)
    key_path.write_bytes(b"key-two")
    with pytest.raises(RuntimeError, match="解密失败"):
        secret_store.decrypt_secret(sealed)


def test_key_file_path_follows_injected_data_root(monkeypatch, tmp_path):
    monkeypatch.delenv("NEUROVA_SECRET_KEY", raising=False)
    monkeypatch.setattr(secret_store, "_KEY_FILE", None)
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "deploy_a"))
    entry_a = secret_store._keyringEntry()
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "deploy_b"))
    entry_b = secret_store._keyringEntry()
    assert entry_a != entry_b, "密钥路径仍在 import 期钉死，数据根切换不生效"
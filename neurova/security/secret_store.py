# -*- coding: utf-8 -*-
"""密钥静态加密存储。

- 配置树内凡 `CREDENTIAL_KEY_NAMES` 命中的键（provider `api_key`、渠道 token、
  MCP `oauth.client_secret` 等同族）一律由 `sealSecrets`/`unsealSecrets` 单通道
  递归封存——读侧解密、写侧加密，存量明文兼容（无前缀值原样透传，下次保存自动
  迁移为密文）。此前另有只认 `api_key` 一个键名的窄通道与它并存，导致同一份磁盘
  文件里"哪些字段算凭据"有两个答案；窄通道已退役，集合是唯一出处。
- 密钥通道三级：env NEUROVA_SECRET_KEY → keyring（服务名 "Neurova"）→
  data/.secret_key 文件（自动生成；POSIX chmod 0600，Windows 无 POSIX 权限位，
- 密钥文件只许原子首建（O_CREAT|O_EXCL）：并发进程读到先建者的密钥，
  不各自生成后互相覆盖；读失败/空文件显式上抛，绝不静默换钥；
- 任何加解密异常显式上抛（fail-closed）：拒绝把明文当密文落盘、拒绝把
  密文当明文返回——配置读写方据此可见故障，而不是拿到假值。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional

from neurova.core.logger import get_logger
from neurova.core.data_root import dataPath

logger = get_logger(__name__)

_ENC_PREFIX = "enc:v1:"
#: 测试/特殊部署可 monkeypatch 成显式路径；生产留 None -> 调用期 dataPath。
#: 不在 import 期钉死数据根：NEUROVA_DATA_DIR 在进程内切换时必须跟着走。
_KEY_FILE: Optional[str] = None
_KEYRING_SERVICE = "Neurova"
_KEYRING_ENTRY = "config-secret-key"

#: 首建密钥的并发重试次数与间隔（等待另一个进程把密钥写完整）。
_KEY_FILE_CREATE_RETRIES = 20
_KEY_FILE_CREATE_RETRY_SECONDS = 0.05


def _keyFilePath() -> Path:
    """密钥文件路径（调用期解析；`_KEY_FILE` 显式覆盖测试/特殊部署）。"""
    return Path(_KEY_FILE) if _KEY_FILE else Path(dataPath(".secret_key"))


class _IncompleteKeyFile(RuntimeError):
    """密钥文件存在但为空/尚未写完整（并发首建的短暂窗口）。"""


def _readKeyFile(path: Path) -> bytes:
    """读既有密钥；IO 失败显式上抛，禁止生成新钥覆盖。"""
    try:
        data = path.read_bytes().strip()
    except OSError as exc:
        raise RuntimeError(
            f"读取密钥文件失败（拒绝生成新钥覆盖既有密文）: {path}: {exc}"
        ) from exc
    if not data:
        raise _IncompleteKeyFile(f"密钥文件为空或写入未完成: {path}")
    return data


def _keyringEntry() -> str:
    """keyring 条目名按**数据根**哈希派生。

    同机多部署（不同 data 根）互不覆盖彼此的 keyring 条目；锚是数据根
    （部署身份）而非进程安装路径——key 跟数据走，不跟代码目录走。
    旧固定条目 `_KEYRING_ENTRY` 保留为灰度迁移源（见 `_load_or_create_key`）。
    """
    try:
        root = str(_keyFilePath().resolve().parent)
    except Exception:  # noqa: BLE001 - 解析失败退回旧固定条目
        return _KEYRING_ENTRY
    digest = hashlib.sha256(root.encode("utf-8")).hexdigest()[:12]
    return f"{_KEYRING_ENTRY}-{digest}"


def _load_or_create_key() -> bytes:
    """密钥获取链：env → keyring（按数据根派生条目，旧条目灰度迁移）→ 文件（自动生成）。"""
    env_key = os.environ.get("NEUROVA_SECRET_KEY", "")
    if env_key:
        return env_key.encode("utf-8")
    try:
        import keyring

        entry = _keyringEntry()
        stored = keyring.get_password(_KEYRING_SERVICE, entry)
        if not stored and entry != _KEYRING_ENTRY:
            # 灰度迁移：旧固定条目仍命中则回填派生条目（旧值保留，双读期安全）
            legacy = keyring.get_password(_KEYRING_SERVICE, _KEYRING_ENTRY)
            if legacy:
                stored = legacy
                try:
                    keyring.set_password(_KEYRING_SERVICE, entry, legacy)
                except Exception:  # noqa: BLE001 - 回填失败不影响本次读取
                    pass
        if stored:
            return stored.encode("utf-8")
    except Exception:  # noqa: BLE001 - keyring 不可用走文件
        pass
    path = _keyFilePath()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"密钥目录创建失败: {path.parent}: {exc}") from exc

    for attempt in range(_KEY_FILE_CREATE_RETRIES):
        if path.is_file():
            try:
                return _readKeyFile(path)
            except _IncompleteKeyFile as exc:
                if attempt >= _KEY_FILE_CREATE_RETRIES - 1:
                    raise RuntimeError(str(exc)) from exc
                time.sleep(_KEY_FILE_CREATE_RETRY_SECONDS)
                continue

        new_key = secrets.token_urlsafe(32).encode("utf-8")
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            # 另一个进程先建：下一轮读它的密钥（不覆盖）
            if attempt >= _KEY_FILE_CREATE_RETRIES - 1:
                raise RuntimeError(
                    f"密钥文件并发首建超过重试上限仍未可读: {path}"
                )
            time.sleep(_KEY_FILE_CREATE_RETRY_SECONDS)
            continue
        except OSError as exc:
            raise RuntimeError(f"密钥文件原子创建失败: {path}: {exc}") from exc

        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(new_key)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise RuntimeError(f"密钥文件写入失败: {path}: {exc}") from exc
        try:
            os.chmod(path, 0o600)
        except OSError:  # noqa: BLE001 - Windows 无 POSIX 权限位
            pass
        return new_key

    raise RuntimeError(f"密钥文件首建失败（重试耗尽）: {path}")


def encrypt_secret(value: str) -> str:
    """明文 → "enc:v1:<fernet>"；空值原样返回，异常显式上抛（不落明文）。"""
    text = str(value or "")
    if not text or text.startswith(_ENC_PREFIX):
        return text
    try:
        from cryptography.fernet import Fernet
        import base64

        key = _load_or_create_key()
        # token_urlsafe 密钥长度不定 → sha256 派生 Fernet 合规 32B key
        digest = __import__("hashlib").sha256(key).digest()
        fernet = Fernet(base64.urlsafe_b64encode(digest))
        return _ENC_PREFIX + fernet.encrypt(text.encode("utf-8")).decode("utf-8")
    except Exception as e:  # noqa: BLE001 - 加密层故障必须显式失败
        logger.error("密钥加密失败（拒绝明文落盘）: %s", e)
        raise RuntimeError(f"密钥加密失败（拒绝明文落盘）: {e}") from e


def decrypt_secret(value: str) -> str:
    """"enc:v1:..." → 明文；无前缀（存量明文/空值）原样返回；
    带前缀但解密失败显式上抛（不把密文当明文返回）。"""
    text = str(value or "")
    if not text.startswith(_ENC_PREFIX):
        return text
    try:
        from cryptography.fernet import Fernet
        import base64

        key = _load_or_create_key()
        digest = hashlib.sha256(key).digest()
        fernet = Fernet(base64.urlsafe_b64encode(digest))
        return fernet.decrypt(text[len(_ENC_PREFIX):].encode("utf-8")).decode("utf-8")
    except Exception as e:  # noqa: BLE001 - 解密层故障必须显式失败
        logger.error("密钥解密失败（拒绝把密文当明文返回）: %s", e)
        raise RuntimeError(f"密钥解密失败（拒绝把密文当明文返回）: {e}") from e


#: 需要封存落盘的凭据键名（值形如 `enc:v1:<fernet>`）。
#:
#: 与前端 `NeurUI/src/config/channelFields.ts` 里标为 `type: 'password'` 的字段
#: 是同一份事实的两个语言面：前端那一份管「渲染成密码框」，本集合管「落盘要封」。
#: 两面不许各改各的 —— 守卫 `tests/unit/api/test_channel_credential_sealing_290.py`
#: 逐名比对（前端新增一个密码字段而本集合没收，即红），并带反向控制
#: （身份/路径/开关类键名不得混进来，防「把集合塞满」式的假通过）。
CREDENTIAL_KEY_NAMES = frozenset({
    # 前端字段表声明的密码字段
    "access_token", "app_secret", "bot_token", "client_secret", "dashscope_api_key",
    "encrypt_key", "password", "secret_key", "sip_password", "verification_token",
    # 后端装配链真读、但未进前端字段表的同族键（扫码回填 / 平台专有）
    "callback_token", "encoding_aes_key", "secret", "token", "webhook_token",
    # 收口进来的存量键：`api_key`（LLM provider 密钥）此前只由本模块另一套窄通道
    # （只认这一个键名）封存。窄通道退役后它必须由集合接手，否则 provider 密钥
    # 从"密文"退化成"明文"——存量密文读侧仍可解（`decrypt_secret` 对 enc:v1: 通用）。
    "api_key",
})


def _sealWalk(value: Any, transform: "Any") -> Any:
    """按**键名**递归改写字符串值，返回新结构（不改原对象）。

    只吃 `dict` / `list` / `str`：`bool`、数字、`None` 原样透传 ——
    `secret: false` 这类开关字段不是凭据，加密它们只会造出无法判真值的怪值。
    """
    if isinstance(value, dict):
        return {
            key: (transform(item) if isinstance(item, str) and key in CREDENTIAL_KEY_NAMES
                  else _sealWalk(item, transform))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_sealWalk(item, transform) for item in value]
    return value


def sealSecrets(config: Any) -> Any:
    """配置树内所有凭据字段 → 密文（返回新树；非凭据字段与明文兼容不动）。"""
    return _sealWalk(config, encrypt_secret)


def unsealSecrets(config: Any) -> Any:
    """配置树内所有密文凭据 → 明文（返回新树；存量明文原样透传）。"""
    return _sealWalk(config, decrypt_secret)

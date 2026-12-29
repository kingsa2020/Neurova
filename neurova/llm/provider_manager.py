"""
LLM 服务商配置管理器

文件路径: `neurova/llm/provider_manager.py`

职责
====
1. 管理多个服务商配置（API Key、Base URL、默认模型等）
2. 支持配置持久化（JSON 文件，默认落在数据根 `llm/providers.json`）
3. 提供服务商选择和模型切换能力
4. 健康检查、负载均衡、自动故障转移

主要组件
========
- `LoadBalancingStrategy`: 负载均衡策略枚举(ROUND_ROBIN/WEIGHTED_RANDOM/PRIORITY_FIRST/...)
- `ProviderConfig`: 服务商配置 dataclass(id/name/provider/base_url/api_key/models/...)
- `LLMProviderManager`: 服务商管理器主体类(继承 Module),管理 `_providers` 字典

单例管理(线程安全)
==================
- `get_provider_manager(config_path=None) -> LLMProviderManager`
    获取单例。使用模块级 `_provider_manager_lock`(threading.Lock)+ 双重检查锁定,
    确保并发首次调用只创建一个实例。
    参照 `neurova.llm.providers.secret_store_clean.get_secret_store()` 的模式。
- `reset_provider_manager() -> None`
    清除模块级 `_provider_manager = None`,使下次 `get_provider_manager()` 重新创建实例。
    在 `_provider_manager_lock` 保护下清除,避免与并发 `get_provider_manager()` 竞态。

reset 链路(与 MultiModelLLMClient 协同)
========================================
`MultiModelLLMClient.reset()` 在清除自己状态后,会延迟导入并调用
`reset_provider_manager()`,确保 reset 链路穿透到 provider_manager 层。

场景:首次初始化时 api_key 解密失败(pycryptodome 缺失等),providers 缓存了空 api_key。
配置修复后,需 `MultiModelLLMClient.reset()` → `reset_provider_manager()` →
下次 `get_provider_manager()` 重新加载 providers,才能让 `_clients` 非空。

线程安全
========
- `LLMProviderManager._config_lock`(threading.RLock):保护 `_providers` 字典的读写
- `_provider_manager_lock`(threading.Lock):保护模块级 `_provider_manager` 单例的创建/清除

调用点
======
- `neurova/llm/multi_model_client.py`: `__init__` 通过 `get_provider_manager()` 获取单例;
  `reset()` 调用 `reset_provider_manager()` 穿透 reset 链路
- `neurova/agent_core.py:757`: `_load_api_keys` 延迟导入获取 provider 配置
- `neurova/api/app.py:217,219,271`: 启动时初始化并存入 app_state
- `neurova/api/deps.py:184` + `neurova/api/endpoints/__init__.py:57`:
  FastAPI 依赖从 app_state 读取(同名 wrapper,不直接调本模块)

测试
====
- `tests/unit/llm/test_provider_manager_reset.py`: reset 链路 + 线程安全测试
- `tests/unit/llm/test_provider_manager.py`: 基础功能测试
- `tests/unit/llm/test_multi_model_client_reinit.py`: MultiModelLLMClient reset 测试
"""

import inspect
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
import random
import re
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional
# 导入依赖
# 这六条原先各自包着一段 `except ImportError` 的同名 class/def 桩。按批 43 已裁口径它们**永不可达**
# （被包的模块其模块级闭包只碰 stdlib 与本仓），留着就是把"降级"写成第二套词汇/结构；而这一族比
# `X = None` 更坏——`None` 下一行就炸，桩能一路走下去：`encrypt_api_key(key): return key` 一旦真触发，
# 密钥加解密被静默做成透传；`get_preset_registry(): return None` 让预设整个失效而调用方以为有；
# `types` 那四条桩 dataclass 与真身字段各漂各的；而同一段兜底里连 `ProviderType` 都没补，
# 真触发时下一句就是 NameError。台账 §6-228。
from neurova.core.logger import get_logger
from neurova.core.module_system import Module
from neurova.llm.presets import LLMPresetRegistry, ModelPreset, get_preset_registry
from neurova.llm.providers.secret_store_clean import (
    SecretStore,
    decrypt_api_key,
    encrypt_api_key,
    get_master_key,
)
from pydantic import BaseModel, ValidationError
from neurova.llm.providers.types import (
    ConnectionResult,
    ModelInfo as PydanticModelInfo,
    ProbeResult,
    ProviderCapability,
    ProviderType,
)
from neurova.llm.provider_advanced_config import (
    coerceGenerationParams,
    normalizeAuthMethod,
    normalizeCustomHeaders,
    resolveAuthMethod,
)


logger = get_logger(__name__)


def _decryptProviderSecret(
    ciphertext: Any, masterKey: Optional[str] = None
) -> tuple[str, bool]:
    """解密 provider/credential 密文，返回 ``(明文, 是否由旧空口令密文迁移)``。

    P1-4 单一主密钥口径：优先用 ``get_master_key()``（NEUROVA_MASTER_KEY）解密；
    若主密钥非空但解不开，再尝试历史空口令（仅用于读取存量密文并标记迁移，
    调用方负责重新加密落盘）。主密钥错误/密文损坏时原样抛出主错误，绝不
    静默回落成空 key。
    """
    if masterKey is None:
        masterKey = get_master_key()
    if not ciphertext:
        return "", False
    try:
        return decrypt_api_key(ciphertext, master_key=masterKey), False
    except Exception as primaryError:
        if masterKey:
            try:
                return decrypt_api_key(ciphertext, master_key=""), True
            except Exception:
                pass
        raise primaryError

# 免 API Key 的服务商（本地免鉴权服务 + 免 key 免费网关）：发现、可联通标记、
# 运行面客户端构造统一放行。id 覆盖前端本地种子 lm-studio 这一存量形态。
KEYLESS_PROVIDER_IDS: frozenset = frozenset(
    {"opencode", "kilo-code", "lm-studio", "lm_studio", "ollama"}
)
KEYLESS_PROVIDER_TYPES: frozenset = frozenset(
    {"ollama", "lm_studio", "opencode", "kilo"}
)

# 仅模型发现可免 key 的服务商：openrouter 的 /models 是公开端点；
# openai 常指向免 key OpenAI 兼容网关。运行面仍需 key。
PUBLIC_MODELS_DISCOVERY_PROVIDER_IDS: frozenset = frozenset({"openrouter", "openai"})
NO_API_REQUIRED_PROVIDER_IDS: frozenset = (
    KEYLESS_PROVIDER_IDS | PUBLIC_MODELS_DISCOVERY_PROVIDER_IDS
)


def providerRequiresApiKey(provider: Any) -> bool:
    """该服务商运行面/配置面是否要求 API Key（全仓单一事实源）。

    免 key：本地服务（ollama / lm_studio）与免 key 免费网关（opencode / kilo-code）。
    openrouter / openai 仅发现模型可走公开端点，运行面仍需 key。
    """
    providerType = str(getattr(provider, "provider", "") or "").strip().lower()
    if providerType in KEYLESS_PROVIDER_TYPES:
        return False
    providerId = str(getattr(provider, "id", "") or "").strip().lower()
    return providerId not in KEYLESS_PROVIDER_IDS


def providerAllowsKeylessDiscovery(provider: Any) -> bool:
    """发现/连通预检是否允许无 key 触达上游（公开模型端点为例外）。"""
    if not providerRequiresApiKey(provider):
        return True
    providerId = str(getattr(provider, "id", "") or "").strip().lower()
    return providerId in PUBLIC_MODELS_DISCOVERY_PROVIDER_IDS


def providerCanBuildClient(provider: Any) -> bool:
    """服务商是否具备运行面建客户端的凭证条件（与 providerRequiresApiKey 同源）。"""
    return bool(getattr(provider, "api_key", None)) or not providerRequiresApiKey(provider)

# 内置服务商模板（P1-5 数据驱动化）：单一事实源 = config/llm_provider_templates.json。
# 与前端 ModelPage 种子卡片对齐；缺失时才补入，绝不覆盖用户配置。
# 读取即校验（必填字段 / base_url 形态 / id 唯一），仓库数据坏了显式报错——
# 静默少装一批内置 provider 就是「管理页看不到、日志里没有」的暗病。


class _ProviderTemplate(BaseModel):
    """config/llm_provider_templates.json 的单条模板。"""

    id: str
    name: str
    provider: str
    base_url: str
    api_key_prefix: str = ""
    # 模板声明的默认模型（D-R4 铺量起有 5 家声明）。缺这一个字段时 Pydantic
    # 静默丢弃输入里的同名字段，种子 ProviderConfig 的 default_model 恒 None，
    # 消费方 `default_model or models[0]` 于是回落到列表首项——配置里写的默认
    # 模型从未生效。校验只要求形态，不要求必填（无默认可配模型的服务商照旧）。
    default_model: Optional[str] = None
    models: List[str] = []
    note: str = ""


def _providerTemplatePath() -> Path:
    return (
        Path(__file__).resolve().parent.parent.parent / "config" / "llm_provider_templates.json"
    )


def builtinProviderDefs() -> tuple[dict, ...]:
    """内置服务商模板（读取即校验；文件极小、装载频次低，不设缓存）。"""
    path = _providerTemplatePath()
    try:
        providerTemplatePayload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise FileNotFoundError(f"内置服务商模板文件缺失: {path}") from e
    except json.JSONDecodeError as e:
        raise ValueError(f"内置服务商模板 JSON 损坏: {path}: {e}") from e
    entries = providerTemplatePayload.get("providers") if isinstance(providerTemplatePayload, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"内置服务商模板缺少非空 providers 列表: {path}")
    defs: List[dict] = []
    seen: set[str] = set()
    for idx, entry in enumerate(entries):
        try:
            tpl = _ProviderTemplate.model_validate(entry)
        except ValidationError as e:
            raise ValueError(f"内置服务商模板第 {idx} 条校验失败: {e}") from e
        if tpl.id in seen:
            raise ValueError(f"内置服务商模板 id 重复: {tpl.id}")
        seen.add(tpl.id)
        defs.append(tpl.model_dump())
    return tuple(defs)


def _classify_discovery_error_kind(exc: BaseException) -> str:
    """B1-1：发现失败 error_kind 细分。

    在 normalize_provider_error 五类之上细分：超时独立于网络（timeout）、
    403 独立于 401（authorization）。返回值 ∈ authentication / authorization /
    timeout / network / invalid_response / unsupported / provider_unavailable /
    configuration / rate_limited / provider_not_found。
    """
    from neurova.llm.providers.error_mapping import normalize_provider_error

    normalized = normalize_provider_error(exc)
    kind_map = {
        "auth_failed": "authentication",
        "connection_failed": "network",
        "service_unavailable": "provider_unavailable",
        "rate_limited": "rate_limited",
        "bad_request": "invalid_response",
        "timeout": "timeout",
    }
    kind = kind_map.get(normalized.category.value, "provider_unavailable")
    text = str(exc).lower()
    if kind == "authentication" and ("403" in text or "forbidden" in text):
        return "authorization"
    if kind == "network" and (
        "timeout" in text
        or "timed out" in text
        or isinstance(exc, (TimeoutError, asyncio.TimeoutError))
    ):
        return "timeout"
    return kind


class LoadBalancingStrategy(Enum):
    """负载均衡策略"""

    ROUND_ROBIN = "round_robin"
    WEIGHTED_RANDOM = "weighted_random"
    PRIORITY_FIRST = "priority_first"
    LEAST_ERRORS = "least_errors"
    FASTEST_RESPONSE = "fastest_response"


@dataclass
class ProviderCredential:
    """同服务商下的一条 API Key 凭据（S1 凭据池，方案 §4）。"""

    credential_id: str
    api_key: Optional[str] = None
    encrypted_api_key: Optional[str] = None
    label: str = ""
    enabled: bool = True
    priority: int = 0
    weight: float = 1.0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    def __post_init__(self):
        if not self.created_at:
            self.created_at = datetime.now().isoformat()
        if not self.updated_at:
            self.updated_at = datetime.now().isoformat()
        try:
            self.weight = max(0.0, float(self.weight))
        except (TypeError, ValueError):
            self.weight = 1.0

    @property
    def maskedApiKey(self) -> str:
        if not self.api_key:
            return ""
        if len(self.api_key) <= 8:
            return "***"
        return self.api_key[:4] + "***" + self.api_key[-4:]

    def to_dict(self, encrypt: bool = False) -> Dict[str, Any]:
        payload = asdict(self)
        if encrypt and self.api_key:
            payload["encrypted_api_key"] = encrypt_api_key(
                self.api_key, master_key=get_master_key()
            )
            payload["api_key"] = None
        return payload

    @classmethod
    def from_dict(cls, data: Dict[str, Any], decrypt: bool = False) -> "ProviderCredential":
        fields_in = dict(data or {})
        if decrypt and fields_in.get("encrypted_api_key"):
            try:
                plaintext, migrated = _decryptProviderSecret(fields_in["encrypted_api_key"])
                fields_in["api_key"] = plaintext
                if migrated:
                    logger.warning(
                        "凭据 %s 为旧空口令密文，已解码（保存时将按 NEUROVA_MASTER_KEY 重加密）",
                        fields_in.get("credential_id"),
                    )
            except Exception as e:  # noqa: BLE001
                logger.error("Failed to decrypt credential %s: %s", fields_in.get("credential_id"), e)
        fields_in.pop("encrypted_api_key", None)
        valid = {f.name for f in fields(cls)}
        for key in list(fields_in):
            if key not in valid:
                fields_in.pop(key)
        return cls(**fields_in)


@dataclass
class ProviderConfig:
    """服务商配置"""

    id: str
    name: str
    provider: str  # openai, anthropic, gemini, ollama, etc.
    base_url: str
    api_key: Optional[str] = None
    encrypted_api_key: Optional[str] = None
    api_key_prefix: str = ""
    credentials: List[ProviderCredential] = field(default_factory=list)
    owner_scope: str = "admin"
    shared_globally: bool = False
    shared_models: List[str] = field(default_factory=list)
    default_model: Optional[str] = None
    models: List[str] = field(default_factory=list)
    # 发现候选(与 models 分离):fetch 写入、merge 显式并入,持久化
    discovered_models: List[str] = field(default_factory=list)
    # 模型发现同步元数据:成功时间戳/最后一次失败原因,持久化
    models_last_synced_at: Optional[str] = None
    models_last_sync_error: Optional[str] = None
    # 模型元数据:model_id -> 模型档案(dict,含 capabilities/context_window/pricing 等)。
    # models 保持字符串列表契约以兼容存量消费者;元数据仅承载增强信息。
    model_metadata: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    enabled: bool = True
    # P1-13 真账单采集开关：
    # 显式置 true 后 /stats/provider-usage 才会拉取该 provider 后台账单
    usage_collection: bool = False
    # 服务商级读超时覆盖（秒）：思考模型经缓冲型网关的流内静默可达数分钟，
    # 个别服务商需单独放宽/收紧；None=走 LLMConfig 默认（读 300s/建连 15s）
    timeout: Optional[int] = None
    # compat 显式声明（字段名 = ProviderCompat 的字段）。消费侧一直按这个契约读
    # （multi_model_client 传 `compat_dict=getattr(provider, "compat_dict", None)`），
    # 但字段此前**不存在** ⇒ resolve_compat 的最高层恒为 None，"显式声明优先于静态表"
    # 只是文档；撞上新的低容忍网关只能改代码加 PROVIDER_COMPAT 行再发版。
    # 键名由 update_provider 校验（unknown 键拒绝），手改配置由 merged 点名后忽略。
    compat_dict: Dict[str, Any] = field(default_factory=dict)
    # P1-3：Provider 高级配置（前端「进阶配置」的读写同源落点）。
    # - auth_method：None=按协议默认（anthropic/gemini→api_key，其余→bearer）
    # - headers：附加到该服务商每次出站请求的自定义请求头
    # - config：生成参数（展开进生成请求的默认参数，显式请求参数仍优先）
    auth_method: Optional[str] = None
    headers: Dict[str, str] = field(default_factory=dict)
    config: Dict[str, Any] = field(default_factory=dict)
    priority: int = 0
    # D-R2（2026-11-22）：同优先级组内的流量份额（0=仅兜底，不参与日常分配）；
    # 经 register_provider_from_config 进 llm_router 选型。默认 1.0=各行使
    # 用既有确定性排序，行为不变。
    weight: float = 1.0
    # R11 收尾（2026-11-22）：服务商级嵌入模型声明——设置后 embeddings 通道
    # 以该服务商+模型启用远程向量（env 双键仍可全局覆盖）。None=不声明。
    embedding_model: Optional[str] = None
    is_builtin: bool = False
    icon: Optional[str] = None
    description: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    # 健康状态
    health_status: str = "unknown"
    last_health_check: Optional[str] = None
    consecutive_successes: int = 0
    consecutive_failures: int = 0
    current_requests: int = 0
    total_requests: int = 0
    total_response_time: float = 0.0
    health_check_enabled: bool = True

    def __post_init__(self):
        if not self.created_at:
            self.created_at = datetime.now().isoformat()
        if not self.updated_at:
            self.updated_at = datetime.now().isoformat()
        # P1-3：存量/手改配置里的高级字段做类型归一（不因脏值阻断整份加载）
        if self.auth_method is not None:
            try:
                self.auth_method = normalizeAuthMethod(self.auth_method)
            except ValueError:
                logger.warning("Provider %s 的 auth_method 非法，按协议默认处理", self.id)
                self.auth_method = None
        if isinstance(self.headers, dict):
            self.headers = {
                str(k).strip(): str(v)
                for k, v in self.headers.items()
                if str(k).strip()
            }
        else:
            self.headers = {}
        if isinstance(self.config, dict):
            self.config = dict(self.config)
        else:
            self.config = {}
        if not self.credentials and self.api_key:
            self.credentials = [ProviderCredential(credential_id="key-1", api_key=self.api_key, label="", enabled=True)]
        self._syncLegacyApiKey()

    def resolvedAuthMethod(self) -> str:
        """生效认证方式（显式配置优先，否则按协议默认）。"""
        return resolveAuthMethod(self.auth_method, self.provider)

    def _syncLegacyApiKey(self) -> None:
        for cred in self.credentials or []:
            if cred.enabled:
                self.api_key = cred.api_key
                return
        if self.credentials:
            self.api_key = self.credentials[0].api_key

    def firstEnabledCredential(self) -> Optional["ProviderCredential"]:
        for cred in self.credentials or []:
            if cred.enabled:
                return cred
        return self.credentials[0] if self.credentials else None

    def to_preset(self) -> "ModelPreset":
        """转换为 ModelPreset"""
        return ModelPreset(
            id=self.id,
            name=self.name,
            provider=self.provider,
            base_url=self.base_url,
            api_key=self.api_key,
            default_model=self.default_model,
            models=self.models,
            icon=self.icon,
            description=self.description,
        )

    def to_dict(self, encrypt: bool = False) -> Dict[str, Any]:
        """转换为字典（S1：凭据池为落盘事实源）"""
        configPayload = asdict(self)
        if encrypt:
            configPayload["credentials"] = [c.to_dict(encrypt=True) for c in (self.credentials or [])]
            if self.api_key:
                configPayload["encrypted_api_key"] = encrypt_api_key(
                    self.api_key, master_key=get_master_key()
                )
                configPayload["api_key"] = None
        # 移除内部字段
        for key in [
            "health_status",
            "last_health_check",
            "consecutive_successes",
            "consecutive_failures",
            "current_requests",
            "total_requests",
            "total_response_time",
            "health_check_enabled",
        ]:
            configPayload.pop(key, None)
        return configPayload
    @property
    def masked_api_key(self) -> str:
        """掩码 API Key"""
        if not self.api_key:
            return ""
        if len(self.api_key) <= 8:
            return "***"
        return self.api_key[:4] + "***" + self.api_key[-4:]

    @classmethod
    def from_dict(cls, data: Dict[str, Any], decrypt: bool = False) -> "ProviderConfig":
        """从字典创建"""
        providerConfigFields = data.copy()
        if decrypt and providerConfigFields.get("encrypted_api_key"):
            try:
                plaintext, migrated = _decryptProviderSecret(
                    providerConfigFields["encrypted_api_key"]
                )
                providerConfigFields["api_key"] = plaintext
                if migrated:
                    logger.warning(
                        "Provider %s 为旧空口令密文，已解码（保存时将按 NEUROVA_MASTER_KEY 重加密）",
                        providerConfigFields.get("name", "unknown"),
                    )
                logger.info("Decrypted API key for provider %s", providerConfigFields.get('name', 'unknown'))
            except Exception as e:
                # 使用 ERROR 级别(原为 WARNING):解密失败意味着 LLM 链路会瘫痪,
                # WARNING 在生产日志中容易被忽略,导致"Loaded N providers"误导性成功
                logger.error(
                    "Failed to decrypt API key for provider %s: %s",
                    providerConfigFields.get("name", "unknown"),
                    e,
                )
        rawCreds = providerConfigFields.get("credentials")
        if isinstance(rawCreds, list) and rawCreds:
            providerConfigFields["credentials"] = [
                ProviderCredential.from_dict(c, decrypt=decrypt) if isinstance(c, dict) else c
                for c in rawCreds
            ]
        elif rawCreds is not None:
            providerConfigFields.pop("credentials", None)
        # 移除不需要的字段
        providerConfigFields.pop("encrypted_api_key", None)
        # 未知字段容错:旧版本/外部工具写出的配置可能带已废弃字段
        # (如 metadata/weight/health_check_interval)。一个未知键曾让整份
        # 配置加载炸进异常分支 → 内置种子覆盖(2026-09-05 事故原始触发点)。
        valid_fields = {f.name for f in fields(cls)}
        unknown = set(providerConfigFields) - valid_fields
        if unknown:
            logger.warning(
                "Ignoring unknown/legacy fields for provider %s: %s",
                providerConfigFields.get("id", "?"),
                sorted(unknown),
            )
            for key in unknown:
                providerConfigFields.pop(key)
        return cls(**providerConfigFields)


def assertProviderBaseUrlAllowed(baseUrl: str) -> None:
    """A09-01：provider `base_url` 出网边界（与全仓 url_guard 单源）。

    空串放行（沿用实现默认地址）；http/https 公网地址放行；内网/回环/云元数据
    被拒；可信主机经 `NEUROVA_SSRF_ALLOWLIST` 放行。调用面：创建/更新端点与
    每次出站 fetch 前复检（防 DNS 重绑定）。
    """
    url = str(baseUrl or "").strip()
    if not url:
        return
    from neurova.security.url_guard import assert_public_url

    assert_public_url(url)


def _decryptProviderConfigsWithReport(
    providerEntries: List[Dict[str, Any]], masterKey: Optional[str] = None
) -> tuple[List[Dict[str, Any]], int]:
    """启动期批量解密 provider/credential 密文（并行 PBKDF2），返回 (entries, 迁移条数)。

    每个 enc:v2 密文有独立随机 salt，必须各自做 20 万次 PBKDF2 派生；串行
    25 个密文实测 1.76s。hashlib.pbkdf2_hmac 在 C 层释放 GIL，按密文数开
    线程并发可把核心装配这一段压到 ~0.4s。结果/失败日志按输入顺序落回，
    与逐条 `ProviderConfig.from_dict(decrypt=True)` 的错误口径一致：
    单条解密失败只记 ERROR，不阻断其余 provider 加载。

    P1-4：主密钥统一取 ``get_master_key()``；主密钥配置下仍能读出的旧空口令
    密文计入迁移条数，由 ``_load_config`` 立即重写为配置主密钥密文。
    """
    if masterKey is None:
        masterKey = get_master_key()
    entries: List[Dict[str, Any]] = []
    jobs: List[tuple] = []
    for index, raw in enumerate(providerEntries or []):
        if not isinstance(raw, dict):
            entries.append(raw)
            continue
        entry = dict(raw)
        rawCreds = entry.get("credentials")
        if isinstance(rawCreds, list):
            entry["credentials"] = [
                dict(cred) if isinstance(cred, dict) else cred for cred in rawCreds
            ]
        entries.append(entry)
        if entry.get("encrypted_api_key"):
            jobs.append((
                "provider", index, -1, entry.get("name", "unknown"),
                entry["encrypted_api_key"],
            ))
        creds = entry.get("credentials")
        if isinstance(creds, list):
            for credIndex, cred in enumerate(creds):
                if isinstance(cred, dict) and cred.get("encrypted_api_key"):
                    jobs.append((
                        "credential", index, credIndex, cred.get("credential_id"),
                        cred["encrypted_api_key"],
                    ))
    if not jobs:
        return entries, 0

    def _decryptOne(job: tuple) -> tuple:
        try:
            plaintext, migrated = _decryptProviderSecret(job[4], masterKey)
            return job, plaintext, migrated, None
        except Exception as exc:  # noqa: BLE001 - 单条失败不阻断整份配置加载
            return job, None, False, exc

    with ThreadPoolExecutor(
        max_workers=max(1, min(8, len(jobs))), thread_name_prefix="provider-decrypt"
    ) as pool:
        outcomes = list(pool.map(_decryptOne, jobs))

    migratedCount = 0
    for job, plaintext, migrated, error in outcomes:
        kind, providerIndex, credIndex, label, _cipher = job
        if error is not None:
            if kind == "provider":
                logger.error(
                    "Failed to decrypt API key for provider %s: %s", label, error,
                )
            else:
                logger.error("Failed to decrypt credential %s: %s", label, error)
            continue
        target = (
            entries[providerIndex]
            if kind == "provider"
            else entries[providerIndex]["credentials"][credIndex]
        )
        target["api_key"] = plaintext
        if migrated:
            migratedCount += 1
        if kind == "provider":
            logger.info("Decrypted API key for provider %s", label)
    if not masterKey:
        # P1-4 启动自检：未配置主密钥仍在用空口令派生密钥时点名告警
        logger.warning(
            "NEUROVA_MASTER_KEY 未配置：providers.json 中 %d 条密文按空口令派生密钥加密；"
            "配置主密钥并重启后将自动迁移",
            len(jobs),
        )
    elif migratedCount:
        logger.info(
            "检测到 %d 条旧空口令密文，将在本次加载后按 NEUROVA_MASTER_KEY 重加密",
            migratedCount,
        )
    return entries, migratedCount


def _decryptProviderConfigs(providerEntries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """兼容入口：批量解密并丢弃迁移计数（启动路径用带报告版本）。"""
    entries, _ = _decryptProviderConfigsWithReport(providerEntries)
    return entries


class LLMProviderManager(Module):
    """LLM 服务商配置管理器"""

    MODULE_ID = "llm_provider_manager"
    MODULE_NAME = "LLM Provider Manager"
    MODULE_VERSION = "1.0.0"

    # L-05: 保护 _provider_instances 缓存的读写（与 update_provider 失效逻辑
    # 同一把锁）。类级锁——合法构造契约含 `__new__` 绕过 __init__（如
    # test_provider_manager.TestDeleteModel），实例属性会在该路径下缺失。
    _PROVIDER_INSTANCES_LOCK = threading.RLock()

    def __init__(self, config=None, event_bus=None):
        super().__init__(config=config, event_bus=event_bus)
        self._preset_registry = get_preset_registry()
        self._config = config or {}
        # config_path 显式传入时优先(scope 化配置路径由此派发)
        self._scope = str(self._config.get("scope") or "admin")
        explicit_path = self._config.get("config_path")
        if explicit_path:
            self._config_path = Path(str(explicit_path))
        else:
            self._config_path = self._get_default_config_path()
        self._providers: Dict[str, ProviderConfig] = {}
        self._default_provider_id: Optional[str] = None
        self._config_lock = threading.RLock()
        self._provider_instances: Dict[str, Any] = {}

        # 加载配置
        self._load_config()

    def _on_init(self) -> None:
        self._log("info", "Initializing LLM Provider Manager")

    def _on_start(self) -> None:
        self._log("info", f"LLM Provider Manager started with {len(self._providers)} providers")

    def _get_default_config_path(self) -> Path:
        """默认配置路径——取模块级那一处推导，不在方法里再拼一遍落点。

        此前这里与 `_default_config_dir()` 各写一份 `Path.home()/.neurova/config`，
        同一个锚点两份算法，改一处就漏一处（教义第 6 条）。
        """
        return _default_config_dir() / "providers.json"

    def _routerSyncScope(self) -> str:
        return str(getattr(self, "_scope", "admin") or "admin")

    def _routerSyncActive(self) -> bool:
        """只有注册表里的作用域活动单例才驱动全局 LLMRouter。"""
        scope = self._routerSyncScope()
        if scope == "admin":
            return _provider_manager is self
        return any(mgr is self for mgr in _provider_managers.values())

    def _notifyRouterConfigChanged(self) -> None:
        """配置提交成功后刷新 LLMRouter（E-08：运行期增删改立即生效）。"""
        if not self._routerSyncActive():
            return
        try:
            from neurova.llm.llm_router import sync_llm_router

            sync_llm_router(self._routerSyncScope(), manager=self)
        except Exception as e:  # noqa: BLE001 — 路由同步失败不回滚已提交配置
            logger.warning("LLMRouter 运行期同步失败（配置已保存）: %s", e)

    def _load_config(self) -> None:
        """加载配置"""
        if not os.path.exists(self._config_path):
            logger.info("No config file found, loading built-in providers")
            self._load_builtin_providers()
            self._save_config()
            self._sync_persisted_output_limits()
            return

        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                configPayload = json.load(f)

            decryptedEntries, migratedSecrets = _decryptProviderConfigsWithReport(
                configPayload.get("providers", [])
            )
            for provider_data in decryptedEntries:
                provider = ProviderConfig.from_dict(provider_data, decrypt=False)
                self._providers[provider.id] = provider

            self._default_provider_id = configPayload.get("default_provider_id")
            logger.info("Loaded %s providers from %s", len(self._providers), self._config_path)
            # 存量配置补内置定义(仅缺失 id;覆盖在用户保存时持久化)
            self._merge_builtin_providers_if_missing()
            if migratedSecrets > 0:
                # P1-4：迁移旧空口令密文 → 配置主密钥（同一次加载内落盘，重启即完成）
                self._save_config()
                logger.info(
                    "Migrated %s legacy provider secret(s) to NEUROVA_MASTER_KEY",
                    migratedSecrets,
                )
        except Exception as e:
            # 配置文件损坏(半截 JSON/格式漂移)时,先转存原始字节再重建。
            # 绝不允许无备份覆盖:2026-09-05 事故中此处曾用内置种子直接
            # 覆盖真实配置,用户全部服务商配置不可逆丢失。
            corrupt_backup = Path(
                str(self._config_path)
                + f".corrupt-{datetime.now().strftime('%Y%m%d_%H%M%S')}.bak"
            )
            try:
                shutil.copy2(self._config_path, corrupt_backup)
                logger.error(
                    "Config file corrupted (%s); original preserved at %s",
                    e,
                    corrupt_backup,
                )
            except Exception as backup_err:
                logger.error(
                    "Config file corrupted (%s) AND backup failed: %s — refusing to overwrite",
                    e,
                    backup_err,
                )
                raise
            logger.error("Failed to load config: %s", e)
            self._load_builtin_providers()
            self._save_config()
        self._sync_persisted_output_limits()

    @staticmethod
    def _modelOutputCapabilityFromMetadata(meta: Any) -> Optional[int]:
        """从模型元数据提取输出能力（服务商声明优先，探测值兜底）。

        兼容三种落盘形态：
        - 外层 ``max_output_tokens``（模型管理探测结果，带 source）；
        - 服务商原始响应 ``metadata.max_output_tokens`` / ``metadata.max_completion_tokens``
          / ``metadata.top_provider.max_completion_tokens``（聚合网关如 OpenRouter 家族）；
        - 外层 ``max_tokens``（发现/预埋目录映射，4096 是 ModelInfo 占位哨兵要跳过）。

        探测被拒（``probed_rejected``）时服务商已给出真实上限，优先采用该值；
        探测只是「候选被接受」时不能当硬顶，只能作为能力候选之一（与服务商声明取高者）。
        """
        if not isinstance(meta, dict):
            return None

        def _posInt(value: Any) -> Optional[int]:
            if isinstance(value, bool) or value is None:
                return None
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                return None
            return parsed if parsed > 0 else None

        outerProbed = _posInt(meta.get("max_output_tokens"))
        source = str(meta.get("max_output_tokens_source") or "").strip().lower()
        if outerProbed is not None and (
            source.startswith("probed_rejected")
            or source in ("user_config", "user_override", "manual")
        ):
            return outerProbed

        declared: list[int] = []
        nested = meta.get("metadata")
        if isinstance(nested, dict):
            for key in ("max_output_tokens", "max_completion_tokens"):
                value = _posInt(nested.get(key))
                if value is not None:
                    declared.append(value)
            top = nested.get("top_provider")
            if isinstance(top, dict):
                value = _posInt(top.get("max_completion_tokens"))
                if value is not None:
                    declared.append(value)
        outerMaxTokens = _posInt(meta.get("max_tokens"))
        if outerMaxTokens is not None and outerMaxTokens != 4096:
            declared.append(outerMaxTokens)
        if declared:
            return max(declared)
        return outerProbed

    def _sync_persisted_output_limits(self) -> None:
        """把 providers.json 里的模型输出能力同步进 model_limits 的进程内镜像。

        不 clear：scope 化的 provider manager 可能先后加载同一份配置；逐条覆盖
        足以保持一致，清空会把别的 scope 刚写入的值抹掉。
        """
        from neurova.llm.model_limits import set_persisted_output_limit

        for provider in self._providers.values():
            for model_id, meta in (provider.model_metadata or {}).items():
                value = self._modelOutputCapabilityFromMetadata(meta)
                if value is not None and value > 0:
                    set_persisted_output_limit(provider.id, model_id, value)

    def _make_backup(self, reason: str = "backup") -> None:
        """创建配置备份"""
        try:
            import shutil

            if self._config_path.exists():
                backup_path = self._config_path.with_suffix(f".{datetime.now().strftime('%Y%m%d_%H%M%S')}.bak")
                shutil.copy2(self._config_path, backup_path)
                logger.info("Created backup: %s", backup_path)
        except Exception as e:
            logger.error("Failed to create backup: %s", e)

    def _save_config(self) -> None:
        """保存配置(原子写:临时文件 + os.replace,杜绝并发读读到半截 JSON)"""
        with self._config_lock:
            configPayload = {
                "providers": [p.to_dict(encrypt=True) for p in self._providers.values()],
                "default_provider_id": self._default_provider_id,
                "updated_at": datetime.now().isoformat(),
            }

            os.makedirs(self._config_path.parent, exist_ok=True)
            tmp_path = self._config_path.with_suffix(
                f".{datetime.now().strftime('%Y%m%d_%H%M%S%f')}.tmp"
            )
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(configPayload, f, indent=2, ensure_ascii=False)
                os.replace(tmp_path, self._config_path)
            except BaseException:
                # 写失败/中断时清掉半截临时文件;原配置文件未被触碰
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise

            logger.info("Saved config to %s", self._config_path)

    def _load_builtin_providers(self) -> None:
        """内置服务商种子:只补缺失 id,绝不覆盖用户已配置项。

        前端 ModelPage 的 BUILTIN_PROVIDERS 卡片(30+)本质是展示层;
        后端必须有对应实体才能让「配置/发现/筛选」工作 —— 这里提供与
        前端种子对齐的核心定义(openrouter/opencode/kilo/github-models)。
        无默认可配模型(models=[]):真实清单由发现流程填充。

        模板声明的 `default_model` 一并带进 ProviderConfig（此前模板类漏字段，
        该值被静默丢弃）。存量项的空 `default_model` 也按模板补齐：None 是
        「未设置」而不是用户选择（`update_provider` 传 None 即「不改」），
        不补齐则升级用户的默认模型永远不生效——审计 OPS-03 的故障面只对新装关闭。
        """
        for definition in builtinProviderDefs():
            declaredDefault = definition.get("default_model")
            existing = self._providers.get(definition["id"])
            if existing is not None:
                if declaredDefault and not existing.default_model:
                    existing.default_model = declaredDefault
                    logger.info(
                        "Backfilled default_model=%s for builtin provider %s",
                        declaredDefault,
                        definition["id"],
                    )
                continue
            self._providers[definition["id"]] = ProviderConfig(
                id=definition["id"],
                name=definition["name"],
                provider=definition["provider"],
                base_url=definition["base_url"],
                api_key_prefix=definition.get("api_key_prefix", ""),
                default_model=declaredDefault,
                models=list(definition.get("models", [])),
                is_builtin=True,
            )
        logger.info(
            "Merged built-in provider seeds: %s",
            ", ".join(
                d["id"]
                for d in builtinProviderDefs()
                if d["id"] in self._providers
            ),
        )

    def _merge_builtin_providers_if_missing(self) -> None:
        """既有配置加载后补内置定义(内存层;下次保存时随配置持久化)。"""
        self._load_builtin_providers()

    def add_provider(
        self,
        name: str,
        provider: str,
        base_url: str,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        models: Optional[List[str]] = None,
        weight: Optional[float] = None,
        embedding_model: Optional[str] = None,
        auth_method: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
        config: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> ProviderConfig:
        """添加服务商"""
        provider_id = self._generate_provider_id(name)
        # P1-3：高级配置与 update 同源校验（非法输入绝不静默落盘）
        normalizedAuth = normalizeAuthMethod(auth_method)
        normalizedHeaders = normalizeCustomHeaders(headers)
        normalizedConfig = coerceGenerationParams(config)

        provider_config = ProviderConfig(
            id=provider_id,
            name=name,
            provider=provider,
            base_url=base_url,
            api_key=api_key,
            default_model=default_model,
            models=models or [],
            weight=1.0 if weight is None else max(0.0, float(weight)),
            embedding_model=(
                (str(embedding_model).strip() or None)
                if embedding_model is not None
                else None
            ),
            auth_method=normalizedAuth,
            headers=normalizedHeaders,
            config=normalizedConfig,
            **kwargs,
        )

        with self._config_lock:
            self._providers[provider_id] = provider_config
            self._save_config()

        self._notifyRouterConfigChanged()
        logger.info("Added provider: %s (%s)", name, provider_id)
        return provider_config

    def update_provider(
        self,
        provider_id: str,
        name: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        models: Optional[List[str]] = None,
        enabled: Optional[bool] = None,
        priority: Optional[int] = None,
        base_url: Optional[str] = None,
        description: Optional[str] = None,
        usage_collection: Optional[bool] = None,
        compat_dict: Optional[Dict[str, Any]] = None,
        weight: Optional[float] = None,
        embedding_model: Optional[str] = None,
        provider_type: Optional[str] = None,
        shared_globally: Optional[bool] = None,
        shared_models: Optional[List[str]] = None,
        auth_method: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """更新服务商配置"""
        # 校验放在进锁之前：不认识键名就拒绝，既不半写配置也不碰磁盘。
        # 静默接受拼错的开关 = 声明被吞，与"没声明"长得一样（provider_compat 里
        # knownCompatKeys/unknownCompatKeys 是这个判断的唯一出处）。
        if compat_dict is not None:
            from neurova.llm.provider_compat import knownCompatKeys, unknownCompatKeys

            unknownKeys = unknownCompatKeys(compat_dict)
            if unknownKeys:
                raise ValueError(
                    "compat 声明含未登记的键 %s；可用键 = %s"
                    % ("/".join(unknownKeys), "/".join(knownCompatKeys()))
                )
        # P1-3：高级配置校验同样在进锁前完成（非法 auth_method/headers 抛 ValueError，
        # 由端点转 400 点名；拒绝时不得半写任何字段或落盘）。
        normalizedAuth = normalizeAuthMethod(auth_method)
        normalizedHeaders = normalizeCustomHeaders(headers) if headers is not None else None
        normalizedConfig = coerceGenerationParams(config) if config is not None else None

        with self._config_lock:
            if provider_id not in self._providers:
                logger.warning("Provider %s not found", provider_id)
                return False

            provider = self._providers[provider_id]

            if name is not None:
                provider.name = name
            if provider_type is not None:
                provider.provider = provider_type
            if api_key is not None:
                _creds = getattr(provider, "credentials", None)
                target = None
                if _creds:
                    target = next((c for c in _creds if getattr(c, "enabled", True)), _creds[0])
                if target is None:
                    if _creds is not None:
                        target = ProviderCredential(credential_id="key-1", api_key=api_key)
                        _creds.append(target)
                else:
                    target.api_key = api_key
                provider.api_key = api_key
            if default_model is not None:
                provider.default_model = default_model
            if models is not None:
                provider.models = models
                # 同步清理已删除模型的元数据残留(defensive)
                metadata = dict(provider.model_metadata or {})
                remaining = set(models)
                pruned = {
                    model_id: meta
                    for model_id, meta in metadata.items()
                    if model_id in remaining
                }
                if pruned != metadata:
                    provider.model_metadata = pruned
                # 删掉默认模型后不得留下悬空 default_model：否则运行态重建仍会
                # 为已删模型建客户端（删模型接口只传 models），默认值回落到首个剩余模型。
                if (
                    default_model is None
                    and provider.default_model
                    and provider.default_model not in remaining
                ):
                    provider.default_model = models[0] if models else None
            if enabled is not None:
                provider.enabled = enabled
            if priority is not None:
                provider.priority = priority
            if base_url is not None:
                provider.base_url = base_url
            if description is not None:
                provider.description = description
            # P1-13 断链修复: 真账单采集开关经 API 可达（复审断点②）
            if usage_collection is not None:
                provider.usage_collection = usage_collection
            # compat 声明位落地：读到什么就写什么（键名已在校验处过单源）
            if compat_dict is not None:
                provider.compat_dict = dict(compat_dict)
            # D-R2：同优先级组内流量份额（负值钳 0；0=仅兜底）
            if weight is not None:
                provider.weight = max(0.0, float(weight))
            if shared_globally is not None:
                provider.shared_globally = bool(shared_globally)
            if shared_models is not None:
                provider.shared_models = list(shared_models)
            # R11 收尾：服务商级嵌入模型声明（None=不改动；空串=清除回 None）
            if embedding_model is not None:
                provider.embedding_model = str(embedding_model).strip() or None
            # P1-3：Provider 高级配置（None=不改动；空 dict=清空）
            if normalizedAuth is not None:
                provider.auth_method = normalizedAuth
            if normalizedHeaders is not None:
                provider.headers = normalizedHeaders
            if normalizedConfig is not None:
                provider.config = normalizedConfig

            provider.updated_at = datetime.now().isoformat()

            self._save_config()

        # L-05: 失效该 provider 的实例缓存与运行态客户端，否则改了 api_key/base_url
        # 仍用旧实例(401)。两层缓存收口在同一方法，任何调用方都不漏刷。
        self._invalidateProviderConfigCaches(provider_id)

        self._notifyRouterConfigChanged()
        logger.info("Updated provider: %s", provider.name)
        return True

    # ── S1 凭据池 CRUD ──────────────────────────────────────────────
    def _invalidateCredentialInstance(self, provider_id: str, credential_id: Optional[str] = None) -> None:
        with LLMProviderManager._PROVIDER_INSTANCES_LOCK:
            instances = getattr(self, "_provider_instances", None)
            if instances is None:
                return
            if credential_id is None:
                for key in [k for k in instances if k == provider_id or k.startswith(provider_id + ":")]:
                    instances.pop(key, None)
            else:
                instances.pop(f"{provider_id}:{credential_id}", None)
                instances.pop(provider_id, None)

    def _refreshRuntimeProviderClients(self, provider_id: str) -> None:
        """配置提交后让运行态 ModelClient 跟着重建。

        `ModelClient` 烘了建请求时解析好的 `LLMConfig`（api_key/base_url/compat
        全在内），且写入口不止 provider 端点——model.py 删改模型、凭据池 CRUD、
        配置导入/重置都改 provider 配置；只在某个端点刷新会漏。跨 scope 清扫
        在 `multi_model_client.refreshProviderClients` 单源做，本方法只管"改完就刷"。
        重建失败不改写"配置已保存"这个事实，只在日志点名。
        """
        try:
            from neurova.llm.multi_model_client import refreshProviderClients

            refreshProviderClients(provider_id)
        except Exception as e:  # noqa: BLE001 - 重建失败不影响本次配置提交结果
            logger.warning("Provider %s 运行态客户端重建失败（配置已保存）: %s", provider_id, e)

    def _invalidateProviderConfigCaches(
        self, provider_id: str, credential_id: Optional[str] = None
    ) -> None:
        """同源失效 provider 配置两处缓存：manager 实例缓存 + 运行态客户端。"""
        self._invalidateCredentialInstance(provider_id, credential_id)
        self._refreshRuntimeProviderClients(provider_id)

    def add_credential(self, provider_id: str, api_key: Optional[str] = None,
                       label: str = "", priority: int = 0, weight: float = 1.0) -> Optional[ProviderCredential]:
        """给服务商池追加一条凭据并落盘；服务商不存在返回 None。"""
        with self._config_lock:
            provider = self._providers.get(provider_id)
            if provider is None:
                return None
            used = {c.credential_id for c in provider.credentials}
            n = 1
            while f"key-{n}" in used:
                n += 1
            cred = ProviderCredential(
                credential_id=f"key-{n}", api_key=api_key, label=label or "",
                enabled=True, priority=int(priority or 0),
                weight=max(0.0, float(weight if weight is not None else 1.0)),
            )
            provider.credentials.append(cred)
            provider._syncLegacyApiKey()
            provider.updated_at = datetime.now().isoformat()
            self._save_config()
        self._invalidateProviderConfigCaches(provider_id, cred.credential_id)
        return cred

    def update_credential(self, provider_id: str, credential_id: str,
                          api_key: Optional[str] = None, label: Optional[str] = None,
                          enabled: Optional[bool] = None, priority: Optional[int] = None,
                          weight: Optional[float] = None) -> bool:
        """更新一条凭据（None=不改；api_key 空=不改）。"""
        with self._config_lock:
            provider = self._providers.get(provider_id)
            if provider is None:
                return False
            cred = next((c for c in provider.credentials if c.credential_id == credential_id), None)
            if cred is None:
                return False
            if api_key:
                cred.api_key = api_key
            if label is not None:
                cred.label = label
            if enabled is not None:
                cred.enabled = bool(enabled)
            if priority is not None:
                cred.priority = int(priority)
            if weight is not None:
                cred.weight = max(0.0, float(weight))
            cred.updated_at = datetime.now().isoformat()
            provider._syncLegacyApiKey()
            provider.updated_at = datetime.now().isoformat()
            self._save_config()
        self._invalidateProviderConfigCaches(provider_id, credential_id)
        return True

    def remove_credential(self, provider_id: str, credential_id: str) -> bool:
        """删除一条凭据；删最后一条启用凭据拒绝。"""
        with self._config_lock:
            provider = self._providers.get(provider_id)
            if provider is None:
                return False
            cred = next((c for c in provider.credentials if c.credential_id == credential_id), None)
            if cred is None:
                return False
            enabled_after = [c for c in provider.credentials if c.credential_id != credential_id and c.enabled]
            if cred.enabled and not enabled_after:
                logger.warning("Refuse removing last enabled credential %s/%s", provider_id, credential_id)
                return False
            provider.credentials = [c for c in provider.credentials if c.credential_id != credential_id]
            provider._syncLegacyApiKey()
            provider.updated_at = datetime.now().isoformat()
            self._save_config()
        self._invalidateProviderConfigCaches(provider_id, credential_id)
        return True


    def rename_model_entry(
        self,
        provider_id: str,
        old_id: str,
        new_id: Optional[str] = None,
        name: Optional[str] = None,
    ) -> bool:
        """编辑模型条目:改模型 ID 或显示名称(内置/发现的条目同样可编辑)。

        - 改 ID:models 列表替换、model_metadata 键迁移、default_model 同步
        - 改名称:写入 model_metadata[model_id]["name"];无元数据条目时补建
        条目归属用户配置的 provider 实体,不影响内置种子(种子只补缺失 id,
        models 恒为空,删除/改名不会被种子覆盖)。
        """
        provider = self._providers.get(provider_id)
        if provider is None or old_id not in (provider.models or []):
            return False

        new_id = (new_id or old_id).strip() or old_id
        if new_id == old_id and not name:
            return False

        metadata = dict(provider.model_metadata or {})
        new_models: Optional[List[str]] = None
        new_default: Optional[str] = None

        if new_id != old_id:
            if old_id in metadata:
                meta = dict(metadata.pop(old_id))
                meta["id"] = new_id
                metadata.setdefault(new_id, meta)
            new_models = [new_id if m == old_id else m for m in provider.models]
            if provider.default_model == old_id:
                new_default = new_id

        if name:
            meta = metadata.get(new_id) or {"id": new_id}
            meta["name"] = name
            meta["name_source"] = "user_config"
            metadata[new_id] = meta

        provider.model_metadata = metadata
        return self.update_provider(
            provider_id,
            models=new_models,
            default_model=new_default,
        )

    def update_model_metadata(
        self,
        provider_id: str,
        model_id: str,
        patch: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """更新模型配置元数据（实现拆出于 model_admin，本处仅委托）。"""
        from neurova.llm.model_admin import updateModelMetadata

        return updateModelMetadata(self, provider_id, model_id, patch)

    def update_provider_metadata(self, provider_id: str, metadata: Dict[str, Any]) -> bool:
        """更新服务商元数据"""
        with self._config_lock:
            if provider_id not in self._providers:
                logger.warning("Provider %s not found", provider_id)
                return False

            provider = self._providers[provider_id]
        if not isinstance(metadata, dict):
            return False

        for key, value in metadata.items():
            if hasattr(provider, key):
                setattr(provider, key, value)

        # 元数据兜底写可能落到 api_key/base_url 等实例构造字段，同源清扫两层缓存。
        self._invalidateProviderConfigCaches(provider_id)
        provider.updated_at = datetime.now().isoformat()
        self._notifyRouterConfigChanged()
        return True

    def remove_provider(self, provider_id: str) -> bool:
        """移除服务商"""
        with self._config_lock:
            if provider_id not in self._providers:
                logger.warning("Provider %s not found", provider_id)
                return False

            provider = self._providers[provider_id]
        if provider.is_builtin:
            logger.warning("Cannot remove built-in provider: %s", provider.name)
            return False

        with self._config_lock:
            if self._default_provider_id == provider_id:
                self._default_provider_id = None
            del self._providers[provider_id]
            self._save_config()

        self._invalidateProviderConfigCaches(provider_id)
        self._notifyRouterConfigChanged()
        logger.info("Removed provider: %s", provider.name)
        return True

    def get_provider(self, provider_id: str) -> Optional[ProviderConfig]:
        """获取服务商配置（P0-B3：锁内读取，防并发增删时 dict 尺寸变更）"""
        with self._config_lock:
            return self._providers.get(provider_id)

    def list_providers(
        self,
        enabled_only: bool = False,
        builtin_only: bool = False,
        custom_only: bool = False,
    ) -> List[ProviderConfig]:
        """列出服务商（P0-B3：锁内快照，防并发增删时迭代异常）"""
        with self._config_lock:
            providers = list(self._providers.values())

        if enabled_only:
            providers = [p for p in providers if p.enabled]
        if builtin_only:
            providers = [p for p in providers if p.is_builtin]
        if custom_only:
            providers = [p for p in providers if not p.is_builtin]

        return sorted(providers, key=lambda p: (-p.priority, p.name))

    def get_default_provider(self) -> Optional[ProviderConfig]:
        """获取默认服务商"""
        if self._default_provider_id and self._default_provider_id in self._providers:
            return self._providers[self._default_provider_id]

        # 返回第一个启用的服务商
        providers = self.list_providers(enabled_only=True)
        return providers[0] if providers else None

    def set_default_provider(self, provider_id: str) -> bool:
        """设置默认服务商"""
        if provider_id not in self._providers:
            logger.warning("Provider %s not found", provider_id)
            return False

        self._default_provider_id = provider_id

        with self._config_lock:
            self._save_config()

        self._notifyRouterConfigChanged()
        logger.info("Default provider set to: %s", self._providers[provider_id].name)
        return True

    def enable_provider(self, provider_id: str) -> bool:
        """启用服务商"""
        return self.update_provider(provider_id, enabled=True)

    def disable_provider(self, provider_id: str) -> bool:
        """禁用服务商"""
        return self.update_provider(provider_id, enabled=False)

    def get_provider_for_model(self, model: str) -> Optional[ProviderConfig]:
        """根据模型查找服务商"""
        for provider in self.list_providers():
            if model in provider.models or model == provider.default_model:
                return provider
        return None

    def search_providers(self, query: str) -> List[ProviderConfig]:
        """搜索服务商"""
        query_lower = query.lower()
        results = []
        # P0-B3：锁内快照再遍历
        with self._config_lock:
            snapshot = list(self._providers.values())
        for provider in snapshot:
            if (
                query_lower in provider.name.lower()
                or query_lower in provider.provider.lower()
                or query_lower in (provider.description or "").lower()
                or any(query_lower in model.lower() for model in provider.models)
            ):
                results.append(provider)
        return results

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息"""
        providers = self.list_providers()
        return {
            "total_providers": len(providers),
            "enabled_providers": len([p for p in providers if p.enabled]),
            "builtin_providers": len([p for p in providers if p.is_builtin]),
            "default_provider": self._default_provider_id,
            "config_path": str(self._config_path),
        }

    def mark_provider_success(self, provider_id: str, response_time: float = 0.0) -> None:
        """标记服务商成功"""
        if provider_id not in self._providers:
            return

        provider = self._providers[provider_id]
        with self._config_lock:
            provider.consecutive_successes += 1
            provider.consecutive_failures = 0
            provider.current_requests = max(0, provider.current_requests - 1)
            provider.total_requests += 1
            provider.total_response_time += response_time
            provider.health_status = "healthy"

    def mark_provider_failure(self, provider_id: str) -> None:
        """标记服务商失败"""
        if provider_id not in self._providers:
            return

        provider = self._providers[provider_id]
        with self._config_lock:
            provider.consecutive_failures += 1
            provider.consecutive_successes = 0
            provider.current_requests = max(0, provider.current_requests - 1)
            provider.total_requests += 1
            provider.health_status = "unhealthy"

            if provider.consecutive_failures >= 3:
                logger.warning("Provider %s has %s consecutive failures", provider.name, provider.consecutive_failures)

    def get_healthy_providers(
        self, strategy: LoadBalancingStrategy = LoadBalancingStrategy.PRIORITY_FIRST
    ) -> List[ProviderConfig]:
        """获取健康的服务商"""
        providers = self.list_providers(enabled_only=True)
        healthy = [p for p in providers if p.health_status != "unhealthy"]

        if not healthy:
            logger.warning("No healthy providers available")
            return []

        if strategy == LoadBalancingStrategy.ROUND_ROBIN:
            return healthy
        elif strategy == LoadBalancingStrategy.WEIGHTED_RANDOM:
            # 按优先级排序，然后随机
            return sorted(healthy, key=lambda p: -p.priority)
        elif strategy == LoadBalancingStrategy.PRIORITY_FIRST:
            return sorted(healthy, key=lambda p: -p.priority)
        elif strategy == LoadBalancingStrategy.LEAST_ERRORS:
            return sorted(healthy, key=lambda p: p.consecutive_failures)
        else:
            return healthy

    def select_provider(
        self, model: Optional[str] = None, strategy: LoadBalancingStrategy = LoadBalancingStrategy.PRIORITY_FIRST
    ) -> Optional[ProviderConfig]:
        """选择服务商"""
        healthy_providers = self.get_healthy_providers(strategy)
        if not healthy_providers:
            logger.error("No providers available")
            return None

        # 如果指定了模型，查找支持该模型的服务商
        if model:
            for provider in healthy_providers:
                if model in provider.models or model == provider.default_model:
                    return provider

        # 按策略选择
        if strategy == LoadBalancingStrategy.WEIGHTED_RANDOM:
            # 加权随机选择
            weights = [p.priority + 1 for p in healthy_providers]
            total_weight = sum(weights)
            if total_weight > 0:
                rand = random.uniform(0, total_weight)
                cumulative = 0
                for provider, weight in zip(healthy_providers, weights):
                    cumulative += weight
                    if rand <= cumulative:
                        return provider

        # 默认返回第一个
        return healthy_providers[0]

    def auto_failover(self, current_provider_id: str) -> Optional[ProviderConfig]:
        """自动故障转移"""
        if current_provider_id not in self._providers:
            return None

        current_provider = self._providers[current_provider_id]
        self.mark_provider_failure(current_provider_id)

        # 选择下一个服务商
        strategy = LoadBalancingStrategy.PRIORITY_FIRST
        return self.select_provider(current_provider.default_model, strategy)

    def _generate_provider_id(self, name: str) -> str:
        """生成服务商 ID"""
        base_id = name.lower().replace(" ", "-").replace("_", "-")
        provider_id = base_id
        counter = 1
        while provider_id in self._providers:
            provider_id = f"{base_id}-{counter}"
            counter += 1
        return provider_id

    def reset_to_builtin(self) -> None:
        """重置为内置服务商"""
        with self._config_lock:
            previous_ids = list(self._providers)
            self._providers.clear()
            self._default_provider_id = None
            self._load_builtin_providers()
            self._save_config()
            current_ids = list(self._providers)
        for provider_id in dict.fromkeys([*previous_ids, *current_ids]):
            self._invalidateProviderConfigCaches(provider_id)
        self._notifyRouterConfigChanged()
        logger.info("Reset to built-in providers")

    def export_config(self, include_encrypted: bool = False) -> str:
        """导出配置"""
        configPayload = {
            "providers": [p.to_dict(encrypt=include_encrypted) for p in self._providers.values()],
            "default_provider_id": self._default_provider_id,
        }
        return json.dumps(configPayload, indent=2, ensure_ascii=False)

    def import_config(self, json_str: str) -> bool:
        """导入配置"""
        try:
            configPayload = json.loads(json_str)
            imported_ids: List[str] = []

            with self._config_lock:
                for provider_data in configPayload.get("providers", []):
                    provider = ProviderConfig.from_dict(provider_data)
                    self._providers[provider.id] = provider
                    imported_ids.append(provider.id)

                if "default_provider_id" in configPayload:
                    self._default_provider_id = configPayload["default_provider_id"]

                self._save_config()

            for provider_id in dict.fromkeys(imported_ids):
                self._invalidateProviderConfigCaches(provider_id)
            self._notifyRouterConfigChanged()
            logger.info("Imported %s providers", len(configPayload.get('providers', [])))
            return True
        except Exception as e:
            logger.error("Failed to import config: %s", e)
            return False

    def activate_model(self, provider_id: str, model_id: str) -> bool:
        """激活模型为系统默认（读写对称：激活哪对 (provider, model)，读回就是哪对）。

        读回 `get_active_model()` 走 `get_default_provider()`——激活若只改被指名
        provider 的 `default_model` 而不动 `_default_provider_id`，默认 provider
        指向别处（或未设回落第一个 enabled）时，读回的就是另一个 provider 的
        模型：界面提示保存成功、刷新后显示却不是保存的结果（用户报障形态，
        读/写各执一半）。故激活同时把默认 provider 切到该 provider，一次落盘；
        `set_default_provider` 的显式设默认能力保持不变（之后显式切换仍生效）。
        """
        if provider_id not in self._providers:
            logger.error("Provider %s not found", provider_id)
            return False

        provider = self._providers[provider_id]
        if not provider.enabled:
            logger.error("Provider %s is disabled", provider.name)
            return False

        if model_id not in provider.models and model_id != provider.default_model:
            logger.error("Model %s not found in provider %s", model_id, provider.name)
            return False

        provider.default_model = model_id
        provider.updated_at = datetime.now().isoformat()
        self._default_provider_id = provider_id

        with self._config_lock:
            self._save_config()

        self._notifyRouterConfigChanged()
        logger.info("Activated model %s in provider %s (default provider followed)",
                    model_id, provider.name)
        self.maybe_probe_multimodal(provider_id, model_id)
        return True

    def get_active_model(self) -> Optional[Dict[str, Any]]:
        """获取当前活跃模型"""
        provider = self.get_default_provider()
        if not provider:
            return None

        return {
            "provider_id": provider.id,
            "provider_name": provider.name,
            "model": provider.default_model,
            "base_url": provider.base_url,
        }

    @staticmethod
    def _generic_filter_models(
        models: List[PydanticModelInfo],
        providers: Optional[List[str]] = None,
        input_modalities: Optional[List[str]] = None,
        output_modalities: Optional[List[str]] = None,
        max_prompt_price: Optional[float] = None,
        is_free: Optional[bool] = None,
    ) -> List[PydanticModelInfo]:
        """通用四维过滤(不依赖 provider 特化 filter_models)。

        系列取自 model_id 前缀(openai/gpt-4o → openai),无前缀回退 provider 字段;
        modality 按 ProviderCapability 值匹配(OR 语义);价格为每 1M tokens 的 prompt 上限。
        """
        capability_index = {
            "text": "text",
            "image": "vision",
            "audio": "audio",
            "video": "video",
        }
        result = list(models)

        if providers:
            providers_lower = [p.lower() for p in providers]
            result = [
                m
                for m in result
                if (
                    (m.id.split("/", 1)[0].lower() in providers_lower
                     if "/" in m.id
                     else False)
                    or (not m.id.split("/", 1)[0] and (m.provider or "").lower() in providers_lower)
                )
            ]

        if input_modalities:
            wanted = {
                capability_index[mod]
                for mod in input_modalities
                if mod in capability_index
            }
            if wanted:
                result = [
                    m
                    for m in result
                    if any(
                        (getattr(cap, "value", cap) in wanted)
                        for cap in (m.capabilities or [])
                    )
                ]

        if max_prompt_price is not None:
            result = [
                m
                for m in result
                if (m.pricing or {}).get("input") is not None
                and (m.pricing or {}).get("input") <= max_prompt_price
            ]

        if is_free is True:
            result = [m for m in result if m.is_free]
        return result

    async def filter_provider_models(
        self,
        provider_id: str,
        providers: Optional[List[str]] = None,
        input_modalities: Optional[List[str]] = None,
        output_modalities: Optional[List[str]] = None,
        max_prompt_price: Optional[float] = None,
        is_free: Optional[bool] = None,
    ) -> List[PydanticModelInfo]:
        """

        优先复用 provider 特化的 filter_models(如 OpenRouter 的系列多态);
        无特化实现的实例(OpenCode/OpenAI 兼容等)走通用过滤。
        """
        provider = self.get_provider(provider_id)
        if provider is None:
            return []
        try:
            assertProviderBaseUrlAllowed(getattr(provider, "base_url", ""))
        except ValueError as exc:
            logger.warning("filter_provider_models 拒绝出站 %s: %s", provider_id, exc)
            raise
        instance = self._get_provider_instance(provider_id)
        if instance is None:
            return []
        models = await instance.fetch_models()
        filter_models = getattr(instance, "filter_models", None)
        if filter_models is not None:
            return filter_models(
                models,
                providers=providers,
                input_modalities=input_modalities,
                output_modalities=output_modalities,
                max_prompt_price=max_prompt_price,
                is_free=is_free,
            )
        return self._generic_filter_models(
            models,
            providers=providers,
            input_modalities=input_modalities,
            output_modalities=output_modalities,
            max_prompt_price=max_prompt_price,
            is_free=is_free,
        )

    def get_all_models(self, providers: Optional[List[ProviderConfig]] = None) -> List[PydanticModelInfo]:
        """获取所有服务商的模型列表(聚合,携带模型元数据)

        兜底:元数据缺 capabilities/context_window/max_tokens 时,即时推断能力、
        按预埋目录(model_limits 精确表优先)补限额 —— 检测尚未显式执行过也能在
        /models、/models/by-capability 响应中拿到完整模型档案。
        """
        from neurova.llm.capability_detector import (
            apply_preset_defaults,
            detect_model_capabilities,
        )
        all_models: List[PydanticModelInfo] = []
        for provider in self.list_providers():
            model_ids = list(getattr(provider, "models", None) or [])
            if provider.default_model and provider.default_model not in model_ids:
                model_ids.append(provider.default_model)
            for model_id in model_ids:
                meta = dict((provider.model_metadata or {}).get(model_id, {}) or {})
                if not (meta.get("capabilities") or []):
                    meta["capabilities"] = detect_model_capabilities(
                        model_id,
                        display_name=str(meta.get("name") or ""),
                    )
                # 三元组兜底合并（服务商已有值首选，仅补缺）
                meta = apply_preset_defaults(model_id, meta)
                view = self._build_model_view(provider, model_id)
                if view.context_window in (None, 0, 4096) and meta.get("context_window") not in (None, 0, 4096):
                    view.context_window = int(meta["context_window"])
                if view.max_tokens in (None, 0, 4096) and meta.get("max_tokens") not in (None, 0, 4096):
                    view.max_tokens = int(meta["max_tokens"])
                if not (view.capabilities or []):
                    view.capabilities = list(meta.get("capabilities") or [])
                all_models.append(view)
        return all_models

    def _build_model_view(
        self,
        provider: ProviderConfig,
        model_id: str,
    ) -> PydanticModelInfo:
        """构建 ModelInfo 视图:元数据优先,缺失时退回 id-as-name。"""
        meta = (provider.model_metadata or {}).get(model_id, {}) or {}
        try:
            provider_type = ProviderType(provider.provider)
        except ValueError:
            provider_type = ProviderType.OPENAI
        # 2026-09-15 D1 走查根因：meta 里的 capabilities 可能是枚举对象或
        # 历史脏串（'ProviderCapability.TEXT'）——pydantic List[ProviderCapability]
        # 构造遇脏串会单条抛错、经端点外层 try 放大为整批 /models 清零。
        # 构造层先按 value/类名前缀归一（capability_names 单源），保证永不带病构造。
        from neurova.llm.providers.types import capability_names

        capabilities = capability_names(meta.get("capabilities"))
        # 输出能力：探测值优先；未探测但服务商原始 metadata 声明了能力时一并透出
        # （运行期 get_model_max_tokens 读取的也是这份能力，读面与判据同源）。
        maxOutputTokens = (
            int(meta["max_output_tokens"])
            if str(meta.get("max_output_tokens") or "").strip().isdigit()
            else None
        )
        outputSource = str(meta.get("max_output_tokens_source") or "")
        if maxOutputTokens is None:
            declared = self._modelOutputCapabilityFromMetadata(meta)
            if declared is not None:
                maxOutputTokens = declared
                outputSource = outputSource or "provider_metadata"
        from neurova.llm.model_metadata import metadataView

        ext = metadataView(meta)
        return PydanticModelInfo(
            id=model_id,
            name=meta.get("name") or model_id,
            provider=provider.provider,
            provider_type=provider_type,
            capabilities=capabilities,
            max_tokens=int(meta.get("max_tokens", 4096) or 4096),
            context_window=int(meta.get("context_window", 4096) or 4096),
            max_output_tokens=maxOutputTokens,
            max_output_tokens_source=outputSource,
            max_output_tokens_probed_at=str(meta.get("max_output_tokens_probed_at") or ""),
            input_types=list(ext["input_types"]),
            structured_output=bool(ext["structured_output"]),
            native_web_search=bool(ext["native_web_search"]),
            system_messages=bool(ext["system_messages"]),
            reasoning_levels=list(ext["reasoning_levels"]),
            reasoning_param_map=dict(ext["reasoning_param_map"]),
            smart_config=bool(ext["smart_config"]),
            pricing=dict(meta.get("pricing") or {}),
            # 连通判定随模型透出（聊天模型切换器绿/灰点数据源）：
            # 服务商启用 + (已配置 key 或 本地/免 key 类型) + 健康检查未失败
            metadata={
                **dict(meta.get("metadata") or {}),
                "connectable": self._is_provider_connectable(provider),
            },
            owned_by=provider.id,
            is_free=bool(meta.get("is_free", False)),
        )

    def _requires_api_key_missing(self, provider: ProviderConfig) -> bool:
        """需 API Key 却未配置的服务商(发现/测试连接统一预检,单一事实源)。

        判定委托 `providerRequiresApiKey` / `providerAllowsKeylessDiscovery`：
        本地服务与免 key 网关放行，openrouter/openai 允许公开端点发现。
        """
        if provider.api_key:
            return False
        return not providerAllowsKeylessDiscovery(provider)

    def _is_provider_connectable(self, provider: ProviderConfig) -> bool:
        """服务商级可联通判定（与运行面凭证条件同源，单一事实源）。"""
        if not provider.enabled:
            return False
        if provider.health_status == "unhealthy":
            return False
        return providerCanBuildClient(provider)

    def _resolve_provider(
        self,
        model_id: str,
        provider_id: Optional[str] = None,
    ) -> Optional[ProviderConfig]:
        """按 model_id 定位服务商;显式 provider_id 优先但需归属一致。"""
        model_id = model_id.strip()
        if provider_id:
            provider = self.get_provider(provider_id)
            if provider is not None:
                if (
                    model_id in (provider.models or [])
                    or model_id == provider.default_model
                    or provider_id == provider.id
                ):
                    return provider
        for provider in self.list_providers():
            if model_id in (provider.models or []) or model_id == provider.default_model:
                return provider
        return None

    async def discover_provider_models(
        self,
        provider_id: str,
        merge: bool = True,
    ) -> Dict[str, Any]:
        """结构化模型发现。

        Returns:
            {"success", "models", "discovered_count", "last_synced_at",
             "used_static_fallback", "error_kind", "message"}
        - 失败不再静默空列表：error_kind 分类 + used_static_fallback
          （回退配置存量视图）；错误分类单一事实源为 error_mapping 五类。
        - 成功时 last_synced_at 持久化到 ProviderConfig.models_last_synced_at。
        - discovered_count = 本次新进入配置/候选的模型数。
        """
        provider = self.get_provider(provider_id)
        if not provider:
            return {
                "success": False,
                "models": [],
                "discovered_count": 0,
                "last_synced_at": None,
                "used_static_fallback": False,
                "error_kind": "provider_not_found",
                "message": f"Provider {provider_id} not found",
            }

        def _static_view() -> List[PydanticModelInfo]:
            return [
                self._build_model_view(provider, model_id)
                for model_id in getattr(provider, "models", [])
            ]

        # 无 key 预检(2026-09-14):需 key 未配置者不触上游——否则 provider 静态
        # 兜底列表会被当真数据返回,用户以为"获取模型"成功(实为假数据)。
        if self._requires_api_key_missing(provider):
            return {
                "success": False,
                "models": _static_view(),
                "discovered_count": 0,
                "last_synced_at": provider.models_last_synced_at,
                "used_static_fallback": True,
                "error_kind": "configuration",
                "message": "该服务商尚未配置 API Key，请先在设置中填写后再获取模型",
            }

        try:
            assertProviderBaseUrlAllowed(getattr(provider, "base_url", ""))
        except ValueError as exc:
            logger.warning("discover_provider_models 拒绝出站 %s: %s", provider_id, exc)
            return {
                "success": False,
                "models": _static_view(),
                "discovered_count": 0,
                "last_synced_at": provider.models_last_synced_at,
                "used_static_fallback": True,
                "error_kind": "configuration",
                "message": f"base_url 不允许: {exc}",
            }

        instance = self._get_provider_instance(provider_id)
        if instance is None:
            return {
                "success": False,
                "models": _static_view(),
                "discovered_count": 0,
                "last_synced_at": provider.models_last_synced_at,
                "used_static_fallback": True,
                "error_kind": "configuration",
                "message": "Provider instance unavailable, showing configured models",
            }

        try:
            models = await instance.fetch_models()
        except Exception as e:
            # B1-1：细分 error_kind（timeout/authorization 独立），单源委托
            error_kind = _classify_discovery_error_kind(e)
            with self._config_lock:
                provider.models_last_sync_error = str(e)[:300]
                self._save_config()
            return {
                "success": False,
                "models": _static_view(),
                "discovered_count": 0,
                "last_synced_at": provider.models_last_synced_at,
                "used_static_fallback": True,
                "error_kind": error_kind,
                "message": str(e),
            }

        if not models:
            # 空结果消歧：
            # 可能是真没有模型，也可能是请求失败被底层吞掉 — 拉连通性区分
            check = await self.check_provider_connection(provider_id)
            if not check.success:
                with self._config_lock:
                    provider.models_last_sync_error = check.error or "provider unreachable"
                    self._save_config()
                return {
                    "success": False,
                    "models": _static_view(),
                    "discovered_count": 0,
                    "last_synced_at": provider.models_last_synced_at,
                    "used_static_fallback": True,
                    "error_kind": "provider_unavailable",
                    "message": check.error or "Provider unreachable",
                }

        from neurova.llm.capability_detector import (
            apply_preset_defaults,
            detect_model_capabilities,
        )
        from neurova.llm.model_limits import resolve_max_output_length
        from neurova.llm.model_metadata import (
            isExplicitMetadataSource,
            mergeDiscoveredMetadata,
        )

        modelsAdded = False
        with self._config_lock:
            metadata = dict(provider.model_metadata or {})
            for model in models:
                old_entry = metadata.get(model.id, {}) or {}
                entry = model.to_dict()
                entry["owned_by"] = provider_id
                # P1-5：发现结果与既有元数据合并，保留用户显式配置与探测结果
                entry = mergeDiscoveredMetadata(old_entry, entry)
                # 自动检测能力标记:发现链路写入时缺 capabilities 则推断补齐并持久化
                if not (entry.get("capabilities") or []):
                    entry["capabilities"] = detect_model_capabilities(
                        model.id,
                        existing=old_entry.get("capabilities") or [],
                        display_name=str(model.name or old_entry.get("name") or ""),
                    )
                # 用户显式限额：apply_preset_defaults 把 4096 当占位，成功后须还原
                oldContextSource = str(old_entry.get("context_window_source") or "").strip().lower()
                lockedContext = (
                    old_entry.get("context_window")
                    if isExplicitMetadataSource(oldContextSource)
                    else None
                )
                oldOutSource = str(old_entry.get("max_output_tokens_source") or "").strip().lower()
                lockedMaxTokens = (
                    old_entry.get("max_tokens")
                    if oldOutSource in ("user_config", "user_override", "manual")
                    else None
                )
                # 限额三元组兜底:服务商返回的真实值首选,缺省(或 4096 占位)才按预埋补
                entry = apply_preset_defaults(model.id, entry)
                if lockedContext is not None:
                    entry["context_window"] = lockedContext
                if lockedMaxTokens is not None:
                    entry["max_tokens"] = lockedMaxTokens
                # B1-6（#7337）：输出能力上限与来源落元数据——用户显式覆盖
                # (source=user_override) 不被发现值覆盖；未知模型诚实不写
                if not isExplicitMetadataSource(entry.get("max_output_length_source")):
                    out_cap, out_source = resolve_max_output_length(
                        model.id, entry.get("max_output_length"),
                    )
                    if out_cap is not None:
                        entry["max_output_length"] = out_cap
                        entry["max_output_length_source"] = out_source
                metadata[model.id] = entry
            current_ids = set(provider.models or [])
            if merge:
                # 发现结果持久化:新模型追加进配置列表(前端"发现模型"刷新不丢失);
                # 已配置模型保持原有顺序,不重复追加。
                added_ids = [
                    model.id for model in models if model.id not in current_ids
                ]
                if added_ids:
                    provider.models = [*(provider.models or []), *added_ids]
                    modelsAdded = True
                provider.discovered_models = []
                discovered_count = len(added_ids)
            else:
                provider.discovered_models = [
                    model.id for model in models if model.id not in current_ids
                ]
                discovered_count = len(provider.discovered_models)
            provider.model_metadata = metadata
            synced_at = datetime.now().isoformat()
            provider.models_last_synced_at = synced_at
            provider.models_last_sync_error = None
            self._save_config()
        if modelsAdded:
            self._invalidateProviderConfigCaches(provider_id)
        self._sync_persisted_output_limits()
        self._notifyRouterConfigChanged()

        return {
            "success": True,
            "models": list(models),
            "discovered_count": discovered_count,
            "last_synced_at": synced_at,
            "used_static_fallback": False,
            "error_kind": None,
            "message": "",
        }

    async def fetch_provider_models(
        self,
        provider_id: str,
        merge: bool = True,
    ) -> List[PydanticModelInfo]:
        """发现服务商模型列表（薄壳：委托 discover_provider_models，
        保持旧 List 契约供 multi_model_client 404 重连等消费方使用）。"""
        result = await self.discover_provider_models(provider_id, merge=merge)
        return result["models"]

    def merge_discovered_models(
        self,
        provider_id: str,
        model_ids: Optional[List[str]] = None,
    ) -> int:
        """把发现候选并入配置列表(幂等),返回实际并入数量。

        - ``model_ids=None``:并入全部候选;否则仅并入选中 id。
        - 已在配置中的 id、不在候选中的 id 均被忽略。
        - 已选中的候选从 discovered_models 移除,未选中的保留。
        """
        provider = self.get_provider(provider_id)
        if provider is None:
            return 0
        configured = set(provider.models or [])
        candidates = [
            model_id
            for model_id in (provider.discovered_models or [])
            if model_id not in configured
        ]
        if model_ids is not None:
            chosen = [model_id for model_id in model_ids if model_id in candidates]
        else:
            chosen = candidates
        if not chosen:
            return 0
        with self._config_lock:
            provider.models = [*(provider.models or []), *chosen]
            chosen_set = set(chosen)
            configured = set(provider.models or [])
            provider.discovered_models = [
                model_id
                for model_id in (provider.discovered_models or [])
                if model_id not in chosen_set and model_id not in configured
            ]
            self._save_config()
        self._invalidateProviderConfigCaches(provider_id)
        self._notifyRouterConfigChanged()
        logger.info(
            "Merged %s discovered models into provider %s",
            len(chosen),
            provider.name,
        )
        return len(chosen)

    # ------------------------------------------------------------------
    # 模型能力自动检测与持久化(2026-09-03)
    # ------------------------------------------------------------------
    def set_model_output_limit(
        self,
        provider_id: str,
        model_id: str,
        value: int,
        *,
        source: str = "probed",
        probed_at: str = "",
    ) -> bool:
        """把一次探测得到的输出上限写入 providers.json 并同步进程镜像。

        与 `set_model_capabilities` 同一持久化面（`model_metadata` + `_save_config`）；
        不覆盖 `max_tokens`（目录/预埋值），只写 `max_output_tokens` 三元组。
        """
        provider = self.get_provider(provider_id)
        if provider is None:
            logger.warning("set_model_output_limit: provider %s not found", provider_id)
            return False
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return False
        if parsed <= 0:
            return False

        with self._config_lock:
            metadata = dict(provider.model_metadata or {})
            entry = dict(metadata.get(model_id, {}) or {})
            entry["max_output_tokens"] = parsed
            entry["max_output_tokens_source"] = str(source or "probed")
            entry["max_output_tokens_probed_at"] = str(
                probed_at or datetime.now(timezone.utc).isoformat()
            )
            metadata[model_id] = entry
            provider.model_metadata = metadata
            self._save_config()

        # 经统一能力提取同步镜像：探测「候选被接受」只是下界证据，服务商原始
        # metadata 已声明更大能力时不能被一次低候选探测把上限压小。
        self._sync_persisted_output_limits()
        self._notifyRouterConfigChanged()
        return True

    def get_model_output_limit(self, provider_id: str, model_id: str) -> Optional[int]:
        """读取 providers.json 里的持久化探测上限；未探测返回 None。"""
        provider = self.get_provider(provider_id)
        if provider is None:
            return None
        meta = (provider.model_metadata or {}).get(model_id, {}) or {}
        try:
            value = int(meta.get("max_output_tokens") or 0)
        except (TypeError, ValueError):
            return None
        return value or None

    @staticmethod
    def _parseOutputLimitFromError(text: str) -> Optional[int]:
        """从 400 错误文本里解析服务商点名的上限（拿不到就诚实返回 None）。"""
        patterns = (
            r"max_model_len\s*=\s*(?:max_total_tokens\s*=\s*)?(\d+)",
            r"maximum context length is\s+(\d+)\s+tokens",
            r"cannot be greater than[^0-9]*(\d+)",
        )
        for pattern in patterns:
            match = re.search(pattern, text or "", re.IGNORECASE)
            if match:
                try:
                    return int(match.group(1))
                except (TypeError, ValueError):
                    continue
        return None

    @staticmethod
    async def probeModelOutputLimitRequest(client, model_id: str, candidate_int: int):
        """探测请求唯一出口（guard-llm-tracked 豁免名 probe[A-Z_]；调用方已记成本）。"""
        return await asyncio.to_thread(
            client.client.chat.completions.create,
            model=model_id,
            messages=[{"role": "user", "content": "Reply with: ok"}],
            max_tokens=candidate_int,
            temperature=0,
        )

    async def probe_model_output_limit(
        self,
        provider_id: str,
        model_id: str,
        candidate: Optional[int] = None,
    ) -> Dict[str, Any]:
        """用最小 prompt 探测某模型的输出上限，并把结果持久化到 providers.json。

        语义边界：**200 只证明该候选值被服务商接受**（不证明模型真能生成这么多，
        很多网关会静默截断）；400 才可能带出真实上限。值按「已验证可接受」记录，
        界面文案不得写成「最大」。
        """
        provider = self.get_provider(provider_id)
        if provider is None:
            return {"supported": False, "detail": f"Provider {provider_id!r} not found"}
        provider_kind = str(provider.provider or "").lower()
        if provider_kind in ("anthropic", "google", "gemini", "google-vertex", "google-cn"):
            return {
                "supported": False,
                "detail": "原生协议服务商暂不支持输出上限探测（仅 OpenAI 兼容）",
            }
        if not provider.api_key:
            return {"supported": False, "detail": "Provider has no API key"}
        try:
            assertProviderBaseUrlAllowed(getattr(provider, "base_url", ""))
        except ValueError as exc:
            return {"supported": False, "detail": f"base_url 不允许: {exc}"}

        try:
            candidate_int = int(candidate or self.get_model_output_limit(provider_id, model_id) or 65536)
        except (TypeError, ValueError):
            candidate_int = 65536
        candidate_int = max(1, min(candidate_int, 1_000_000))

        from neurova.llm_client import LLMClient, LLMConfig
        from neurova.llm.model_rate_limiter import RateLimitExceeded, get_shared_limiter
        from neurova.models.cost_tracking import get_llm_cost_context, record_llm_cost

        model_key = str(model_id or "unknown")
        limiter = get_shared_limiter()
        try:
            limiter.acquire(model_key, blocking=False)
        except RateLimitExceeded as exc:
            return {
                "supported": False,
                "provider_id": provider_id,
                "model_id": model_id,
                "candidate": candidate_int,
                "accepted": False,
                "limit": None,
                "source": "rate_limited",
                "detail": f"模型限流，未触达上游: {exc}",
            }
        agent_id = str(get_llm_cost_context().get("agent_id") or "system")
        try:
            from neurova.models.cost_budget import get_budget_service

            budget_denied = get_budget_service().check_llm_call_allowed(
                agent_id, str(provider.id), model_key
            )
        except Exception:  # noqa: BLE001 - 预算服务故障不阻断探测（与主链同口径）
            budget_denied = None
        if budget_denied:
            limiter.release(model_key)
            return {
                "supported": False,
                "provider_id": provider_id,
                "model_id": model_id,
                "candidate": candidate_int,
                "accepted": False,
                "limit": None,
                "source": "budget_denied",
                "detail": str(budget_denied),
            }

        client = None
        try:
            _probeHeaders = getattr(provider, "headers", None)
            config = LLMConfig(
                api_key=provider.api_key,
                base_url=provider.base_url,
                model=model_id,
                max_tokens=candidate_int,
                headers=dict(_probeHeaders) if isinstance(_probeHeaders, dict) else {},
                auth_method=resolveAuthMethod(
                    getattr(provider, "auth_method", None), str(provider.provider)
                ),
            )
            client = LLMClient(config, provider_id=provider.id)
            response = await self.probeModelOutputLimitRequest(client, model_id, candidate_int)
            accepted, limit, detail = True, candidate_int, "accepted"
            limiter.report_success(model_key)
            try:
                usage_obj = getattr(response, "usage", None)
                usage = {
                    "prompt_tokens": int(getattr(usage_obj, "prompt_tokens", 0) or 0),
                    "completion_tokens": int(getattr(usage_obj, "completion_tokens", 0) or 0),
                    "total_tokens": int(getattr(usage_obj, "total_tokens", 0) or 0),
                }
                record_llm_cost(
                    provider=str(provider.id),
                    model=str(getattr(response, "model", None) or model_id),
                    usage=usage,
                    agent_id=agent_id,
                )
            except Exception as _cost_exc:  # noqa: BLE001 - 成本副路径不得改写探测结论
                logger.debug("probe 成本记账跳过: %s", _cost_exc)
        except Exception as exc:  # noqa: BLE001 - 探测失败要如实回给界面
            accepted = False
            response_obj = getattr(exc, "response", None)
            text = (getattr(response_obj, "text", "") or "") if response_obj is not None else ""
            if not text:
                text = str(exc)
            limit = self._parseOutputLimitFromError(text)
            detail = text[:600]
            try:
                from neurova.llm.model_error_policy import classify_model_error

                if classify_model_error(exc).kind == "rate_limited":
                    limiter.report_429(model_key, pause_seconds=30.0)
            except Exception as _classify_exc:  # noqa: BLE001 - 分类失败不影响探测结论
                logger.debug("probe 错误分类跳过: %s", _classify_exc)
        finally:
            limiter.release(model_key)
            if client is not None:
                try:
                    client.client.close()
                except Exception as _close_exc:  # noqa: BLE001 - 关连接失败不影响探测结论
                    logger.debug("probe 关闭连接失败: %s", _close_exc)

        source = "probed_accepted" if accepted else ("probed_rejected" if limit else "probe_error")
        if limit:
            self.set_model_output_limit(provider_id, model_id, limit, source=source)
        return {
            "supported": True,
            "provider_id": provider_id,
            "model_id": model_id,
            "candidate": candidate_int,
            "accepted": accepted,
            "limit": limit,
            "source": source,
            "detail": detail,
        }

    def set_model_capabilities(
        self,
        provider_id: str,
        model_id: str,
        capabilities: List[str],
    ) -> bool:
        """写入单个模型的显式能力标记并持久化(合并进 model_metadata,限额随预埋兜底)。"""
        from neurova.llm.capability_detector import (
            apply_preset_defaults,
            detect_model_capabilities,
        )

        provider = self.get_provider(provider_id)
        if provider is None:
            logger.warning("set_model_capabilities: provider %s not found", provider_id)
            return False

        canonical = detect_model_capabilities(model_id, existing=capabilities)
        with self._config_lock:
            metadata = dict(provider.model_metadata or {})
            entry = dict(metadata.get(model_id, {}) or {})
            entry["capabilities"] = canonical
            entry["capabilities_source"] = "user_config"
            entry = apply_preset_defaults(model_id, entry)
            metadata[model_id] = entry
            provider.model_metadata = metadata
            self._save_config()
        self._notifyRouterConfigChanged()
        return True

    def detect_and_persist_capabilities(
        self,
        provider_id: Optional[str] = None,
        model_id: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """批量检测模型能力并持久化。

        - ``provider_id`` 缺省 → 全部服务商;``model_id`` 缺省 → 该商全部模型。
        - ``force=False``(默认)跳过已有显式 capabilities 的模型(幂等);
          ``force=True`` 强制重检。
        - 检测顺序:显式元数据 > 已知模型目录 > 名称启发式(见 capability_detector)。

        Returns:
            {"detected": 实际检测并持久化的模型数,
             "results": [{"provider_id", "provider_name", "model_id", "capabilities"}]}
        """
        from neurova.llm.capability_detector import (
            apply_preset_defaults,
            detect_model_capabilities,
        )

        results: List[Dict[str, Any]] = []
        with self._config_lock:
            for pid, provider in self._providers.items():
                if provider_id is not None and pid != provider_id:
                    continue
                model_ids = list(getattr(provider, "models", None) or [])
                if provider.default_model and provider.default_model not in model_ids:
                    model_ids.append(provider.default_model)
                if model_id is not None:
                    model_ids = [m for m in model_ids if m == model_id]

                metadata = dict(provider.model_metadata or {})
                changed = False
                for mid in model_ids:
                    entry = dict(metadata.get(mid, {}) or {})
                    existing = entry.get("capabilities") or []
                    if existing and not force:
                        results.append(
                            {
                                "provider_id": pid,
                                "provider_name": provider.name,
                                "model_id": mid,
                                "capabilities": list(existing),
                            }
                        )
                        continue
                    caps = detect_model_capabilities(
                        mid,
                        existing=existing,
                        display_name=str(entry.get("name") or ""),
                    )
                    entry["capabilities"] = caps
                    # 三元组兜底(服务商自有值首选):能力外同时补缺 context_window/max_tokens
                    entry = apply_preset_defaults(mid, entry)
                    metadata[mid] = entry
                    changed = True
                    results.append(
                        {
                            "provider_id": pid,
                            "provider_name": provider.name,
                            "model_id": mid,
                            "capabilities": caps,
                            "context_window": entry.get("context_window"),
                            "max_tokens": entry.get("max_tokens"),
                        }
                    )
                if changed:
                    provider.model_metadata = metadata
            self._save_config()

        self._notifyRouterConfigChanged()
        logger.info("Capability detection persisted for %s models", len(results))
        return {"detected": len(results), "results": results}

    async def probe_model_multimodal(
        self,
        model_id: str,
        provider_id: Optional[str] = None,
        force: bool = False,
    ) -> ProbeResult:
        """探测模型多模态能力。

        - ``force=False``(默认):元数据优先,其次 provider 实例,名称启发式兜底
          (兼容既有消费方)。
 - ``force=True``:跳过元数据直发真实探测,结果写回
          model_metadata(capabilities 合并 vision + probe_source)。
        """
        provider = self._resolve_provider(model_id, provider_id)
        if provider is None:
            return ProbeResult(
                model_id=model_id,
                supported=False,
                capabilities=[],
                metadata={"detection_method": "none"},
            )

        meta = (provider.model_metadata or {}).get(model_id, {}) or {}
        metadata_caps = meta.get("capabilities") or []
        if metadata_caps and not force:
            return ProbeResult(
                model_id=model_id,
                supported=bool(metadata_caps),
                capabilities=list(metadata_caps),
                metadata={
                    "detection_method": "metadata",
                    "provider_id": provider.id,
                },
            )

        if force:
            result = await self._probe_model_multimodal_real(provider.id, model_id)
            probe_source = result.metadata.get("probe_source") if isinstance(result.metadata, dict) else None
            if probe_source == "probed":
                self._persist_probe_result(provider, model_id, result)
            return result

        instance = self._get_provider_instance(provider.id)
        if instance is not None:
            try:
                return await instance.probe_model_multimodal(model_id)
            except Exception as e:
                logger.warning(
                    "Probe failed for %s/%s: %s", provider.id, model_id, e,
                )
        return ProbeResult(
            model_id=model_id,
            supported=False,
            capabilities=[],
            metadata={
                "detection_method": "name_heuristic",
                "provider_id": provider.id,
            },
        )

    async def probe_model_capabilities(
        self,
        provider_id: str,
        model_id: str,
        force: bool = True,
    ) -> Dict[str, Any]:
        """一键综合探测（实现拆出于 model_admin，本处仅委托）。"""
        from neurova.llm.model_admin import probeModelCapabilities

        return await probeModelCapabilities(self, provider_id, model_id, force)

    async def _probe_model_multimodal_real(
        self, provider_id: str, model_id: str,
    ) -> ProbeResult:
        """真实多模态探测:委托 provider 实例(OpenAI 兼容路径发图像请求)。"""
        instance = self._get_provider_instance(provider_id)
        if instance is None:
            return ProbeResult(
                model_id=model_id,
                supported=False,
                capabilities=[],
                metadata={"probe_source": "inconclusive"},
            )
        try:
            return await instance.probe_model_multimodal(model_id)
        except Exception as e:
            logger.warning("Real probe failed for %s/%s: %s", provider_id, model_id, e)
            return ProbeResult(
                model_id=model_id,
                supported=False,
                capabilities=[],
                metadata={"probe_source": "inconclusive", "probe_detail": str(e)[:300]},
            )

    def _persist_probe_result(
        self,
        provider: ProviderConfig,
        model_id: str,
        result: ProbeResult,
    ) -> None:
        """把真实探测结果写回 model_metadata(幂等,探测失败不覆盖既有标记)。"""
        try:
            from datetime import datetime as _dt

            # 探测**下不了结论**时什么都不写。`openai_provider.py:488` 把限频/网络/网关类
            # 错误标成 inconclusive，这类返回不能证明模型不支持图——把它盖成
            # probe_source="probed" 会让 maybe_probe_multimodal 从此不再重探（一次 400
            # 变成永久结论），learn(False) 又让 capability_state 的实测档据此关闭 T-09 的
            # 附图闸门。"没拿到事实"不等于"事实是没有"，与 T-12 同源。
            probeMeta = result.metadata or {}
            if probeMeta.get("probe_source") == "inconclusive":
                logger.info(
                    "多模态探测对 %s 下不了结论（%s）——不写标记、不学结论，留待下次重探",
                    model_id, str(probeMeta.get("probe_detail") or "")[:120],
                )
                return

            # 能力名必须过 capability_names 单源出口：ProviderCapability 是 (str, Enum)
            # mixin，`str(member)` 吐的是 `ProviderCapability.VISION` 类名形态，
            # 用 [str(c) ...] 会让"探测明明回了自己的图"这一条恒不成立。
            from neurova.llm.providers.types import capability_names

            with self._config_lock:
                metadata = dict(provider.model_metadata or {})
                entry = dict(metadata.get(model_id, {}) or {})
                caps = capability_names(entry.get("capabilities") or [])
                vision = "vision" in capability_names(result.capabilities or [])
                if vision and "vision" not in caps:
                    caps = [*caps, "vision"]
                elif not vision and "vision" in caps and result.metadata.get("probe_detail") == "media_rejected":
                    caps = [c for c in caps if c != "vision"]
                entry["capabilities"] = caps
                entry["probe_source"] = "probed"
                entry["probed_at"] = _dt.now().isoformat()
                metadata[model_id] = entry
                provider.model_metadata = metadata
                self._save_config()
                # B1-1：同步进进程级能力缓存（跨模型切换免重复首探）
                from neurova.llm.model_capability_cache import (
                    CAP_SUPPORTS_MULTIMODAL,
                    get_capability_cache,
                )

                get_capability_cache().learn(
                    f"{provider.id}:{model_id}", CAP_SUPPORTS_MULTIMODAL, vision,
                )
            self._notifyRouterConfigChanged()
        except Exception as e:  # noqa: BLE001 — 持久化失败不影响探测结果返回
            logger.warning("Persist probe result failed for %s: %s", model_id, e)

    def maybe_probe_multimodal(self, provider_id: str, model_id: str) -> None:
        """激活模型时的自动后台探测。

        仅对该模型无任何能力标记时调度 fire-and-forget 线程,
        不阻塞激活流程;探测结果经 _persist_probe_result 写回。
        """
        try:
            provider = self.get_provider(provider_id)
            if provider is None:
                return
            meta = (provider.model_metadata or {}).get(model_id, {}) or {}
            if meta.get("capabilities"):
                return  # 已有标记(含探针/文档来源),不重复探测
            if meta.get("probe_source") == "probed":
                return

            # B1-1：进程级能力缓存命中 → 直接回写标记，免重复网络探测
            from neurova.llm.model_capability_cache import (
                CAP_SUPPORTS_MULTIMODAL,
                get_capability_cache,
            )

            cached = get_capability_cache().get(
                f"{provider_id}:{model_id}", CAP_SUPPORTS_MULTIMODAL,
            )
            if cached is not None:
                self._persist_probe_result(
                    provider,
                    model_id,
                    ProbeResult(
                        model_id=model_id,
                        supported=bool(cached),
                        capabilities=["vision"] if cached else [],
                        metadata={"probe_source": "probed", "probe_detail": "capability_cache"},
                    ),
                )
                return

            def _run() -> None:
                try:
                    import asyncio as _asyncio

                    result = _asyncio.run(
                        self._probe_model_multimodal_real(provider_id, model_id),
                    )
                    if isinstance(result.metadata, dict) and result.metadata.get("probe_source") == "probed":
                        self._persist_probe_result(provider, model_id, result)
                except Exception as e:  # noqa: BLE001 — 后台任务失败仅记录
                    logger.warning("Auto probe failed for %s/%s: %s", provider_id, model_id, e)

            import threading

            threading.Thread(target=_run, name=f"probe-{model_id}", daemon=True).start()
        except Exception as e:  # noqa: BLE001 — 调度失败不影响激活
            logger.warning("maybe_probe_multimodal failed: %s", e)

    async def check_model_connection(
        self,
        model_id: str,
        provider_id: Optional[str] = None,
    ) -> ConnectionResult:
        """检查模型连接:按 model_id 定位服务商并调用实例检查。

        检查结果持久化进 model_metadata[model_id]["availability"]。
        """
        from datetime import timezone

        provider = self._resolve_provider(model_id, provider_id)
        if provider is None:
            return ConnectionResult(success=False, error="Model not found")
        try:
            assertProviderBaseUrlAllowed(getattr(provider, "base_url", ""))
        except ValueError as exc:
            logger.warning("check_model_connection 拒绝出站 %s: %s", provider.id, exc)
            return ConnectionResult(
                success=False,
                error=f"base_url 不允许: {exc}",
                error_category="configuration",
            )

        instance = self._get_provider_instance(provider.id)
        if instance is None:
            return ConnectionResult(success=False, error="Provider instance unavailable")
        # 无 key 预检(2026-09-14):缺 key 不得"连上就报成功"——结果照常走下方
        # 统一派生与持久化链,前端模型行容器/徽标与后端 availability 同源。
        if self._requires_api_key_missing(provider):
            result = ConnectionResult(
                success=False,
                error="Provider API key not configured",
                error_category="configuration",
                error_hint="该服务商尚未配置 API Key，请先填写 API Key 后再测试模型连接",
            )
        else:
            try:
                result = await instance.check_model_connection(model_id)
            except Exception as e:
                return ConnectionResult(success=False, error=str(e))

        result.checked_at = datetime.now(timezone.utc).isoformat()
        if result.retryable is None:
            category = result.error_category
            result.retryable = (
                False
                if result.success
                else category in ("connection_failed", "service_unavailable", "rate_limited")
            )
        if result.verification == "unverified" and result.success:
            result.verification = "live"

        try:
            from neurova.llm.providers.error_mapping import availability_status_of

            status = availability_status_of(
                success=result.success,
                error_category=result.error_category,
                message=result.error,
                http_status=result.http_status,
            )
            with self._config_lock:
                metadata = dict(provider.model_metadata or {})
                entry = dict(metadata.get(model_id, {}) or {})
                entry["availability"] = {
                    "status": status,
                    "checked_at": result.checked_at,
                    "http_status": result.http_status,
                    "verification": result.verification,
                    "message": (result.error or "")[:300],
                }
                metadata[model_id] = entry
                provider.model_metadata = metadata
                self._save_config()
            self._notifyRouterConfigChanged()
        except Exception as e:  # noqa: BLE001 — 持久化失败不影响检查结果返回
            logger.warning("Persist model availability failed for %s: %s", model_id, e)

        return result

    async def check_provider_connection(self, provider_id: str) -> ConnectionResult:
        """真实现:调用 provider 实例的 check_connection,并如实更新健康状态。"""
        provider = self.get_provider(provider_id)
        if not provider:
            logger.error("Provider %s not found", provider_id)
            return ConnectionResult(success=False, error="Provider not found")

        # 无 key 预检(2026-09-14):provider 层静态列表兜底会让"无 key"也报成功,
        # 连接测试必须先有真实凭证,缺 key 是配置问题而非网络健康问题(不改 health)。
        if self._requires_api_key_missing(provider):
            return ConnectionResult(
                success=False,
                error="Provider API key not configured",
                error_category="configuration",
                error_hint="该服务商尚未配置 API Key，请先填写 API Key 后再测试连接",
            )

        try:
            assertProviderBaseUrlAllowed(getattr(provider, "base_url", ""))
        except ValueError as exc:
            logger.warning("check_provider_connection 拒绝出站 %s: %s", provider_id, exc)
            return ConnectionResult(
                success=False,
                error=f"base_url 不允许: {exc}",
                error_category="configuration",
                error_hint="服务商地址仅允许公网 http/https；可信内网主机请配置 NEUROVA_SSRF_ALLOWLIST",
            )

        instance = self._get_provider_instance(provider_id)
        if instance is None:
            provider.health_status = "unhealthy"
            return ConnectionResult(success=False, error="Provider instance unavailable")
        try:
            result = await instance.check_connection()
            provider.health_status = "healthy" if result.success else "unhealthy"
            provider.last_health_check = datetime.now().isoformat()
            return result
        except Exception as e:
            provider.health_status = "unhealthy"
            provider.last_health_check = datetime.now().isoformat()
            logger.error("Connection check failed for %s: %s", provider.name, e)
            return ConnectionResult(success=False, error=str(e))

    async def health_check_provider(self, provider_id: str) -> bool:
        """健康检查:委托给真连接检查,失败置 unhealthy(不再恒 healthy)。"""
        result = await self.check_provider_connection(provider_id)
        return result.success

    def detect_model_capabilities(self, provider_id: str, model: str, use_cache: bool = True) -> Dict[str, Any]:
        """检测模型能力:元数据优先,缺失时使用名称启发式兜底。"""
        provider = self.get_provider(provider_id)
        if not provider:
            logger.warning("Provider %s not found", provider_id)
            return {}

        meta = (provider.model_metadata or {}).get(model, {}) or {}
        caps = [str(c) for c in meta.get("capabilities", [])]
        if caps:
            return {
                "vision": "vision" in caps,
                "audio": "audio" in caps,
                "video": "video" in caps,
                "tool_use": "tool_use" in caps,
            }

        try:
            # 这里应该调用实际的能力检测
            return {
                "vision": "vision" in model.lower() or "vl" in model.lower(),
                "audio": "audio" in model.lower(),
                "video": "video" in model.lower(),
                "tool_use": True,
            }
        except Exception as e:
            logger.error("Failed to detect capabilities: %s", e)
            return {}

    def _get_provider_instance(self, provider_id: str, credential_id: Optional[str] = None):
        """获取服务商实例(用于实际 API 调用),按 provider_id 缓存。

        注意:ProviderConfig 需拆解为实例构造参数 — 早期实现把配置对象
        直接作为位置参数传入,导致实例拿不到 api_key/base_url。
        """
        provider = self.get_provider(provider_id)
        if not provider:
            return None

        cred = None
        creds = getattr(provider, "credentials", None) or []
        if credential_id:
            cred = next((c for c in creds if getattr(c, "credential_id", None) == credential_id), None)
        if cred is None and creds:
            cred = next((c for c in creds if getattr(c, "enabled", True)), creds[0])
        effective_key = (getattr(cred, "api_key", None) if cred is not None else getattr(provider, "api_key", None))
        cred_id = cred.credential_id if cred is not None else ""
        cache_key = f"{provider_id}:{cred_id}" if cred_id else provider_id
        with LLMProviderManager._PROVIDER_INSTANCES_LOCK:
            instances = getattr(self, "_provider_instances", None)
            if instances is None:
                instances = self._provider_instances = {}
            if cache_key in instances:
                return instances[cache_key]
            if not credential_id and provider_id in instances:
                return instances[provider_id]

        def _build(cls):
            try:
                provider_type = ProviderType(provider.provider)
            except ValueError:
                provider_type = ProviderType.OPENAI
            _rawHeaders = getattr(provider, "headers", None)
            _headers = dict(_rawHeaders) if isinstance(_rawHeaders, dict) else {}
            # P1-3：发现/探测实例同样消费 provider 级自定义头与认证方式；
            # 按构造签名决定是否传（既有测试替身只收三参，不因新参 trait 炸）
            params = inspect.signature(cls).parameters
            acceptsKwargs = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            ctor_kwargs: Dict[str, Any] = {
                "provider_id": provider.id,
                "base_url": provider.base_url or "",
            }
            if effective_key:
                ctor_kwargs["api_key"] = effective_key
            # 各具体 Provider 的 __init__ 签名为硬编码 provider_type
            # (OpenAI/OpenRouter 等不接收该 kwarg,传入会落入 **kwargs 与
            # super() 调用重复,抛 "multiple values for provider_type")。
            # 因此按类签名决定是否传,不靠异常吞掉(防掩盖真实参数错误)。
            if "provider_type" in params:
                ctor_kwargs["provider_type"] = provider_type
            if acceptsKwargs or "headers" in params:
                ctor_kwargs["headers"] = _headers
            if acceptsKwargs or "auth_method" in params:
                ctor_kwargs["auth_method"] = resolveAuthMethod(
                    getattr(provider, "auth_method", None), str(provider.provider)
                )
            return cls(**ctor_kwargs)

        try:
            from neurova.llm.providers import (
                AnthropicProvider,
                GeminiProvider,
                LMStudioProvider,
                OllamaProvider,
                OpenAIProvider,
                OpenCodeProvider,
                OpenRouterProvider,
            )

            type_map = {
                "openai": OpenAIProvider,
                "anthropic": AnthropicProvider,
                "gemini": GeminiProvider,
                "ollama": OllamaProvider,
                "openrouter": OpenRouterProvider,
                "opencode": OpenCodeProvider,
                # 专用实现（模型发现/连接诊断/vision 探测）不再回落通用
                # OpenAI 兼容类（审计 2026-12-03 P2-06）。
                "lm_studio": LMStudioProvider,
            }
            cls = type_map.get(provider.provider, OpenAIProvider)
            instance = _build(cls)
        except ImportError as e:
            logger.warning("Could not import provider %s: %s", provider.provider, e)
            return None

        with LLMProviderManager._PROVIDER_INSTANCES_LOCK:
            instances = getattr(self, "_provider_instances", None)
            if instances is None:
                instances = self._provider_instances = {}
            instances[cache_key] = instance
        return instance


_provider_manager: Optional[LLMProviderManager] = None
# scope → 实例 的隔离注册表(admin 走 _provider_manager,保持存量引用兼容)
_provider_managers: Dict[str, LLMProviderManager] = {}
_provider_manager_lock = threading.RLock()

_SCOPE_PART_RE = re.compile(r"[^A-Za-z0-9_-]")


def _sanitize_scope_part(value: str) -> str:
    """把 user_id 净化成安全的文件名片段(防路径穿越/特殊字符)。"""
    return _SCOPE_PART_RE.sub("-", value)


def _default_config_dir() -> Path:
    """凭据与供应商配置的落点：**数据根下一处**（旧 `~/.neurova/config` 已收养进来）。

    为什么不该留在主目录：部署面只挂数据根（docker-compose 与 helm 都只挂 `/app/data`），
    home 那一址在容器里重启即失；桌面打包也不提 `.neurova` 目录。而它此前绕开
    `NEUROVA_DATA_DIR`，直接后果是测试期把真凭据文件写进开发者主目录（实测如此）。
    """
    from neurova.core.data_root import adoptHomeLandingGlob, dataLanding

    target = dataLanding("llm", legacy=())
    target.mkdir(parents=True, exist_ok=True)
    # 逐份收养：admin 全局那份 + 每个 scope 一份；两侧都在场时不覆盖、点名。
    # 取法与"本进程有没有权利动主目录"的判定都在 `data_root.adoptHomeLandingGlob`
    # 里合一次——凭据搬走就没了，这里不能各判一遍。
    adoptHomeLandingGlob(target, "config", pattern="providers*.json")
    return target


def _config_path_for_scope(scope: str) -> Path:
    """scope → 配置文件路径。

    - scope=="admin":沿用存量全局 providers.json(升级不丢配置)
    - 其它 scope(如 "user:alice"):providers.user-alice.json
      (整个 scope 净化后作文件名,保留前缀信息,防不同 scope 撞出同路径)
    """
    if scope == "admin":
        return _default_config_dir() / "providers.json"
    scope_part = scope.split(":", 1)[-1] if ":" in scope else scope
    prefix = scope.split(":", 1)[0] if ":" in scope else "scope"
    return _default_config_dir() / f"providers.{prefix}-{_sanitize_scope_part(scope_part)}.json"


def list_available_scopes(config_dir: Optional[Path] = None) -> List[str]:
    """列出所有非 admin 的已配置 scope(用于 admin 查看用户配置入口)。

    通过扫描 providers.<prefix>-<part>.json 反解 scope 字符串。
    全局 providers.json、临时文件(.bak/.tmp 等)一律排除。
    """
    directory = Path(config_dir) if config_dir is not None else _default_config_dir()
    if not directory.is_dir():
        return []
    scopes: List[str] = []
    for path in sorted(directory.glob("providers.*.json")):
        name = path.name[len("providers."):-len(".json")]
        if not name or name == "json":
            continue
        if "-" in name:
            prefix, part = name.split("-", 1)
            if prefix and part:
                scopes.append(f"{prefix}:{part}")
    return scopes


def get_provider_manager_for_user(current_user: Dict[str, Any]) -> LLMProviderManager:
    """按用户身份选择 scope 的 provider manager(端点统一入口)。

    - admin 角色 → 全局 admin scope(最高权限)
    - 普通用户 → user:<user_id> scope(仅自己的配置)
    - 无 user_id(异常状态)→ 全局(不会把配置误挂到空用户)
    """
    role = (current_user.get("role") or "user").lower()
    user_id = (current_user.get("user_id") or "").strip()
    if role == "admin" or not user_id:
        return get_provider_manager(scope="admin")
    return get_provider_manager(scope=f"user:{user_id}")


def mergedProvidersForScope(own_manager, admin_manager=None):
    """S3 合并解析：本租户私有优先 + 管理员已发布项只读叠加（方案 §7.3）。"""
    import copy as _copy

    def _list_of(mgr):
        if mgr is None:
            return []
        if hasattr(mgr, "list_providers"):
            return list(mgr.list_providers())
        return list(getattr(mgr, "_providers", {}).values())

    own_list = _list_of(own_manager)
    seen = {p.id for p in own_list}
    result = list(own_list)
    if admin_manager is None:
        try:
            admin_manager = get_provider_manager(scope="admin")
        except Exception:  # noqa: BLE001
            admin_manager = None
    if admin_manager is None or admin_manager is own_manager:
        return result
    for p in _list_of(admin_manager):
        if p.id in seen:
            continue
        if not getattr(p, "shared_globally", False):
            continue
        proj = _copy.copy(p)
        wanted = getattr(p, "shared_models", None) or []
        if wanted:
            proj.models = [m for m in (p.models or []) if m in wanted]
            if p.default_model not in proj.models:
                proj.default_model = proj.models[0] if proj.models else None
        result.append(proj)
    return result


def scopeForUser(current_user) -> str:
    """请求用户 → 归属作用域串（与 get_provider_manager_for_user 同口径）。"""
    if not isinstance(current_user, dict):
        return "admin"
    role = (current_user.get("role") or "user").lower()
    user_id = (current_user.get("user_id") or "").strip()
    if role == "admin" or not user_id:
        return "admin"
    return f"user:{user_id}"


def get_provider_manager(config_path: Optional[str] = None, scope: Optional[str] = None) -> LLMProviderManager:
    """获取 LLMProviderManager 单例(线程安全,双重检查锁定)

    隔离模型:
    - 无参调用(或 scope=="admin"):返回全局 admin 单例(存量行为,向后兼容)
    - scope=="user:<user_id>":返回该用户独立单例(独立配置文件、独立内存状态)

    参数:
        config_path: 可选的配置文件路径(显式给定时优先于 scope 派发)
        scope: 可选作用域("admin" 或 "user:<user_id>")

    返回:
        LLMProviderManager 单例(按 scope 隔离)
    """
    # 默认作用域 = admin(向后兼容无参调用)
    if scope is None and config_path is None:
        scope = "admin"
    if config_path is None:
        config_path = str(_config_path_for_scope(scope or "admin"))

    global _provider_manager
    # 第一次检查(无锁,快速路径)
    if scope == "admin":
        if _provider_manager is None:
            with _provider_manager_lock:
                if _provider_manager is None:
                    _provider_manager = LLMProviderManager(
                        config={"config_path": config_path, "scope": scope or "admin"},
                    )
        return _provider_manager

    # L-19：键纳入 config_path——scope=None 且显式传 config_path 时，旧键固定
    # "scope:None" 会让不同配置路径错误共享同一实例；scope 相同且未显式传
    # config_path 时路径由 _config_path_for_scope 确定性派生，既有命中行为不变。
    key = f"scope:{scope}:{config_path}"
    cached = _provider_managers.get(key)
    if cached is None:
        with _provider_manager_lock:
            cached = _provider_managers.get(key)
            if cached is None:
                cached = LLMProviderManager(config={"config_path": config_path, "scope": scope or "admin"})
                _provider_managers[key] = cached
    return cached


def reset_provider_manager() -> None:
    """重置全部 LLMProviderManager 单例(线程安全)

    清除全局 admin 单例与所有 scope 单例,使下次 get_provider_manager()
    重新加载配置。用于与 MultiModelLLMClient.reset() 协同。

    线程安全:
    - 在 _provider_manager_lock 保护下清除,避免与并发 get_provider_manager() 竞态
    """
    global _provider_manager
    with _provider_manager_lock:
        _provider_manager = None
        _provider_managers.clear()


__all__ = [
    "LoadBalancingStrategy",
    "ProviderConfig",
    "LLMProviderManager",
    "get_provider_manager",
    "reset_provider_manager",
]

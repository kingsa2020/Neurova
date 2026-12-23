"""公开环境变量元数据注册表与 .env.example 生成器。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple


@dataclass(frozen=True)
class EnvSpec:
    key: str
    kind: str
    default: str
    section: str
    description: str
    sensitive: bool = False
    dynamic: bool = False
    requiredInProduction: bool = False
    consumers: Tuple[str, ...] = ()


IMAGE_KEY_NAMES: Dict[str, List[str]] = {
    "comfyui": [],
    "openai": ["NEUROVA_IMAGE_OPENAI_KEY", "NEUROVA_OPENAI_API_KEY"],
    "kling": ["NEUROVA_IMAGE_KLING_KEY", "NEUROVA_KLING_API_KEY"],
    "jimeng": ["NEUROVA_IMAGE_JIMENG_KEY", "NEUROVA_JIMENG_API_KEY"],
    "wanx": ["NEUROVA_IMAGE_WANX_KEY", "NEUROVA_WANX_API_KEY", "NEUROVA_DASHSCOPE_API_KEY"],
    "stability": ["NEUROVA_IMAGE_STABILITY_KEY", "NEUROVA_STABILITY_API_KEY"],
}

VIDEO_KEY_NAMES: Dict[str, List[str]] = {
    "kling": ["NEUROVA_VIDEO_KLING_KEY", "NEUROVA_KLING_API_KEY"],
    "jimeng": ["NEUROVA_VIDEO_JIMENG_KEY", "NEUROVA_JIMENG_API_KEY"],
    "runway": ["NEUROVA_VIDEO_RUNWAY_KEY", "NEUROVA_RUNWAY_API_KEY"],
    "pika": ["NEUROVA_VIDEO_PIKA_KEY", "NEUROVA_PIKA_API_KEY"],
    "comfyui": [],
}

COMMERCE_KEY_NAMES: Dict[str, List[str]] = {
    "shein": ["NEUROVA_SHEIN_API_KEY"],
}

PUBLISH_KEY_NAMES: Dict[str, List[str]] = {
    "douyin": ["NEUROVA_DOUYIN_ACCESS_TOKEN"],
    "kuaishou": ["NEUROVA_KUAISHOU_ACCESS_TOKEN"],
    "bilibili": ["NEUROVA_BILIBILI_ACCESS_TOKEN"],
    "tiktok": ["NEUROVA_TIKTOK_ACCESS_TOKEN"],
    "xiaohongshu": ["NEUROVA_XIAOHONGSHU_ACCESS_TOKEN"],
}

AMAZON_SP_KEY_NAMES: Dict[str, List[str]] = {
    "refresh_token": ["NEUROVA_AMAZON_SP_REFRESH_TOKEN"],
    "client_id": ["NEUROVA_AMAZON_SP_CLIENT_ID"],
    "client_secret": ["NEUROVA_AMAZON_SP_CLIENT_SECRET"],
}

AMAZON_ADS_KEY_NAMES: Dict[str, List[str]] = {
    "client_id": ["NEUROVA_AMAZON_ADS_CLIENT_ID"],
    "client_secret": ["NEUROVA_AMAZON_ADS_CLIENT_SECRET"],
}

TAOBAO_KEY_NAMES: Dict[str, List[str]] = {
    "app_key": ["NEUROVA_TAOBAO_APP_KEY"],
    "app_secret": ["NEUROVA_TAOBAO_APP_SECRET"],
    "access_token": ["NEUROVA_TAOBAO_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_TAOBAO_REFRESH_TOKEN"],
}

JD_KEY_NAMES: Dict[str, List[str]] = {
    "app_key": ["NEUROVA_JD_APP_KEY"],
    "app_secret": ["NEUROVA_JD_APP_SECRET"],
    "access_token": ["NEUROVA_JD_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_JD_REFRESH_TOKEN"],
}

PDD_KEY_NAMES: Dict[str, List[str]] = {
    "client_id": ["NEUROVA_PDD_CLIENT_ID"],
    "client_secret": ["NEUROVA_PDD_CLIENT_SECRET"],
    "access_token": ["NEUROVA_PDD_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_PDD_REFRESH_TOKEN"],
}

DOUYIN_ECOM_KEY_NAMES: Dict[str, List[str]] = {
    "app_key": ["NEUROVA_DOUYIN_ECOM_APP_KEY"],
    "app_secret": ["NEUROVA_DOUYIN_ECOM_APP_SECRET"],
    "access_token": ["NEUROVA_DOUYIN_ECOM_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_DOUYIN_ECOM_REFRESH_TOKEN"],
}

TIKTOK_SHOP_KEY_NAMES: Dict[str, List[str]] = {
    "app_key": ["NEUROVA_TIKTOK_SHOP_APP_KEY"],
    "app_secret": ["NEUROVA_TIKTOK_SHOP_APP_SECRET"],
    "access_token": ["NEUROVA_TIKTOK_SHOP_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_TIKTOK_SHOP_REFRESH_TOKEN"],
}

ALIBABA1688_KEY_NAMES: Dict[str, List[str]] = {
    "app_key": ["NEUROVA_1688_API_KEY", "NEUROVA_1688_APP_KEY"],
    "app_secret": ["NEUROVA_1688_API_SECRET", "NEUROVA_1688_APP_SECRET"],
    "access_token": ["NEUROVA_1688_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_1688_REFRESH_TOKEN"],
}

XHS_KEY_NAMES: Dict[str, List[str]] = {
    "app_key": ["NEUROVA_XIAOHONGSHU_API_KEY", "NEUROVA_XIAOHONGSHU_APP_KEY"],
    "app_secret": ["NEUROVA_XIAOHONGSHU_APP_SECRET"],
    "access_token": ["NEUROVA_XIAOHONGSHU_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_XIAOHONGSHU_REFRESH_TOKEN"],
}

XIANYU_KEY_NAMES: Dict[str, List[str]] = {
    "app_key": ["NEUROVA_XIANYU_API_KEY", "NEUROVA_XIANYU_APP_KEY"],
    "app_secret": ["NEUROVA_XIANYU_APP_SECRET"],
    "access_token": ["NEUROVA_XIANYU_ACCESS_TOKEN"],
    "refresh_token": ["NEUROVA_XIANYU_REFRESH_TOKEN"],
}


_CORE_SPECS: Tuple[EnvSpec, ...] = (
    EnvSpec("NEUROVA_HOST", "str", "127.0.0.1", "服务器配置", "后端监听地址", consumers=("api.app",)),
    EnvSpec("NEUROVA_PORT", "int", "9527", "服务器配置", "后端监听端口", consumers=("api.app",)),
    EnvSpec("NEUROVA_DEBUG", "bool", "false", "服务器配置", "开发调试开关", consumers=("api.app", "api.auth")),
    EnvSpec("NEUROVA_JWT_SECRET", "str", "", "安全配置", "JWT 签名密钥；生产必须注入强随机值", sensitive=True, consumers=("api.auth",)),
    EnvSpec(
        "NEUROVA_WS_SECRET", "str", "", "安全配置",
        "移动配对 WS HMAC 密钥；生产必须设置（缺失时配对接口请求期 500）；"
        "生成：python -c \"import secrets; print(secrets.token_urlsafe(48))\"",
        sensitive=True, requiredInProduction=True,
        consumers=("api.endpoints.mobile_pairing_tokens",),
    ),
    EnvSpec("NEUROVA_ENV", "str", "production", "安全配置", "运行环境标识", consumers=("api.auth",)),
    EnvSpec("NEUROVA_GLOBAL_AUTH", "str", "off", "安全配置", "全局鉴权总闸：off/shadow/enforce；生产 compose/Helm 模板默认 enforce", consumers=("api.global_auth",)),
    EnvSpec("NEUROVA_MASTER_RECOVERY_PASSWORD", "str", "", "安全配置", "最高权重恢复口令；未注入时恢复端点禁用", sensitive=True, consumers=("api.endpoints.auth",)),
    EnvSpec("NEUROVA_JWT_SECRET_KEY", "str", "", "安全配置", "JWT 签名密钥兼容键（NEUROVA_JWT_SECRET 未设时回落）", sensitive=True, consumers=("api.auth",)),
    EnvSpec("NEUROVA_SECRET_KEY", "str", "", "安全配置", "配置凭据静态加密主密钥（env 优先于 keyring/文件）", sensitive=True, consumers=("security.secret_store",)),
    EnvSpec("NEUROVA_SERVICE_TOKEN", "str", "", "安全配置", "X-Service-Token 服务间调用令牌；留空关闭该通道", sensitive=True, consumers=("api.auth",)),
    EnvSpec("NEUROVA_BOOTSTRAP_ADMIN_TOKEN", "str", "", "安全配置", "首账号注册引导令牌；留空禁用该通道", sensitive=True, consumers=("api.endpoints.auth",)),
    EnvSpec("NEUROVA_BOOTSTRAP_USER", "str", "", "安全配置", "启动期引导用户 username:password（含口令）", sensitive=True, consumers=("api.bootstrap_user",)),
    EnvSpec("NEUROVA_COGNITIVE_SECURITY", "str", "observe", "安全配置", "认知安全门模式：off/observe/enforce（env 显式值最优先）", consumers=("security.cognitive_security_gate",)),
    EnvSpec("NEUROVA_HEALTH_TOKEN", "str", "", "可观测性", "健康指标访问令牌", sensitive=True, consumers=("api.metrics_access",)),
    EnvSpec("NEUROVA_KB_WEBHOOK_SECRET", "str", "", "知识库", "知识企业源 webhook 校验密钥", sensitive=True, consumers=("knowledge.enterprise.webhook_receiver",)),
    EnvSpec("NEUROVA_ADVERTISED_BASE_URL", "str", "", "服务器配置", "移动配对对外通告基地址（反代/中继后的公网 URL）", consumers=("tunnel.connection_config", "api.endpoints.mobile_pairing")),
    EnvSpec("NEUROVA_DATA_DIR", "str", "", "数据库与存储", "运行数据根注入（测试隔离/桌面部署）", consumers=("core.data_root",)),
    EnvSpec("OPENAI_API_KEY", "str", "", "LLM 配置", "OpenAI 兼容服务密钥", sensitive=True, dynamic=True, consumers=("provider templates", "remote whisper")),
    EnvSpec("ANTHROPIC_API_KEY", "str", "", "LLM 配置", "Anthropic 服务密钥", sensitive=True, dynamic=True, consumers=("provider templates",)),
    EnvSpec("OLLAMA_BASE_URL", "str", "http://localhost:11434", "LLM 配置", "本地 Ollama 服务地址", dynamic=True, consumers=("provider templates",)),
    EnvSpec("NEUROVA_DB_PATH", "str", "", "数据库与存储", "SQLite 主库路径；留空使用数据根（不写相对 ./data）", consumers=("core.connection_pool",)),
    EnvSpec("NEUROVA_MOE_INDEX_STATE_DIR", "str", "./data", "数据库与存储", "MoE 语义索引状态目录", consumers=("mem_core",)),
    EnvSpec("NEUROVA_AGENT_WORKSPACES_DIR", "str", "", "数据库与存储", "Agent 根目录父目录；生产留空使用数据根", consumers=("core.agent_workspaces",)),
    EnvSpec("NEUROVA_SESSIONS_DIR", "str", "", "数据库与存储", "会话存档目录；留空使用数据根", consumers=("session_manager",)),
    EnvSpec("NEUROVA_LOG_LEVEL", "str", "INFO", "日志与前端", "日志级别（start_server/run_server 共用规范化入口）", consumers=("start_server.py", "api.app", "core.server_bootstrap")),
    EnvSpec("NEUROVA_LOG_FILE", "str", "./logs/neurova.log", "日志与前端", "文件日志路径", consumers=("api.endpoints.console_system",)),
    EnvSpec("NEUROVA_LOG_JSON", "bool", "false", "日志与前端", "单行 JSON 日志开关", consumers=("core.logger",)),
    EnvSpec("NEUROVA_CORS_ORIGINS", "list", "http://localhost:8100", "日志与前端", "允许的浏览器来源，逗号分隔", consumers=("api.cors_policy",)),
    EnvSpec("NEUROVA_FORWARDED_ALLOW_IPS", "list", "127.0.0.1", "日志与前端", "uvicorn 可信反代地址，逗号分隔", consumers=("core.config.proxyUvicornArgs",)),
    EnvSpec("VITE_API_BASE_URL", "str", "/api/v1", "日志与前端", "前端 API 基地址", consumers=("NeurUI/src/config",)),
    EnvSpec("NEUROVA_KB_SECRET", "str", "", "知识库", "知识库凭据加密密钥", sensitive=True, consumers=("knowledge.storage", "enterprise connectors")),
    EnvSpec("NEUROVA_KB_ANN_BACKEND", "str", "auto", "知识库", "向量 ANN 后端：auto/hnswlib/faiss/off", consumers=("knowledge.vector_ann",)),
    EnvSpec("NEUROVA_KB_ANN_MIN_RECORDS", "int", "2048", "知识库", "启用 ANN 的最小记录数", consumers=("knowledge.vector_ann",)),
    EnvSpec("NEUROVA_CAMOFOX_URL", "str", "", "浏览器", "camofox 服务地址；留空禁用", consumers=("computer_use",)),
    EnvSpec("NEUROVA_CAMOFOX_ACCESS_KEY", "str", "", "浏览器", "camofox Bearer Token", sensitive=True, consumers=("computer_use.camofox_server_backend",)),
    EnvSpec("NEUROVA_CAMOFOX_USER", "str", "neurova", "浏览器", "camofox 会话隔离用户", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_AUTOSTART", "bool", "true", "浏览器", "首次使用时自动拉起 camofox", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_IDLE_TIMEOUT", "int", "300", "浏览器", "camofox 空闲超时秒数", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_STARTUP_TIMEOUT", "int", "90", "浏览器", "camofox 启动超时秒数", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_KILL_GRACE", "int", "5", "浏览器", "camofox 停止宽限秒数", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_CHECK_INTERVAL", "int", "30", "浏览器", "camofox 健康检查间隔秒数", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_COMMAND", "str", "", "浏览器", "自定义 camofox 启动命令", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_SUPERVISOR", "bool", "true", "浏览器", "启用 camofox 进程监管", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_CLEANUP_ON_STOP", "bool", "true", "浏览器", "停止时清理临时痕迹", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_CAMOFOX_TRACE_TTL_HOURS", "int", "24", "浏览器", "camofox trace 保留小时数", consumers=("computer_use.camofox_supervisor",)),
    EnvSpec("NEUROVA_LLM_MOCK", "bool", "false", "运行开关", "无网络 CI/演示 mock 开关", consumers=("llm.multi_model_client",)),
    EnvSpec("NEUROVA_POSTCHAT_BACKGROUND", "bool", "true", "运行开关", "对话后处理后台化", consumers=("post_chat_pipeline",)),
    EnvSpec("NEUROVA_METRICS_ACCESS", "str", "local", "可观测性", "指标访问策略：public/local/token", consumers=("api.metrics_access",)),
    EnvSpec("NEUROVA_METRICS_TOKEN", "str", "", "可观测性", "指标 Bearer Token", sensitive=True, consumers=("api.metrics_access",)),
    EnvSpec("NEUROVA_MQTT_HOST", "str", "127.0.0.1", "消息与推送", "MQTT Broker 地址", consumers=("agent.supervisor.bus", "knowledge.ingest_mqtt")),
    EnvSpec("NEUROVA_MQTT_PORT", "int", "1883", "消息与推送", "MQTT Broker 端口", consumers=("agent.supervisor.bus", "knowledge.ingest_mqtt")),
    EnvSpec("NEUROVA_MQTT_USERNAME", "str", "", "消息与推送", "MQTT 用户名", consumers=("agent.supervisor.bus", "knowledge.ingest_mqtt")),
    EnvSpec("NEUROVA_MQTT_PASSWORD", "str", "", "消息与推送", "MQTT 口令", sensitive=True, consumers=("agent.supervisor.bus", "knowledge.ingest_mqtt")),
    EnvSpec("NEUROVA_PUSH_FCM_SERVICE_ACCOUNT", "str", "", "消息与推送", "FCM 服务账号 JSON 串", sensitive=True, consumers=("notifications.push_sender",)),
    EnvSpec("NEUROVA_PUSH_HARMONY_APP_ID", "str", "", "消息与推送", "鸿蒙推送应用 ID", consumers=("notifications.push_sender",)),
    EnvSpec("NEUROVA_PUSH_HARMONY_CLIENT_SECRET", "str", "", "消息与推送", "鸿蒙推送客户端密钥", sensitive=True, consumers=("notifications.push_sender",)),
    EnvSpec("NEUROVA_RELAY_HOST", "str", "0.0.0.0", "中继与隧道", "自建中继监听地址", consumers=("relay.__main__",)),
    EnvSpec("NEUROVA_RELAY_PORT", "int", "8443", "中继与隧道", "自建中继监听端口", consumers=("relay.__main__",)),
    EnvSpec("NEUROVA_RELAY_ENROLLMENT_TOKEN", "str", "", "中继与隧道", "中继准入令牌（必填，空令牌拒绝启动）", sensitive=True, consumers=("relay.__main__",)),
    EnvSpec("NEUROVA_RELAY_TLS_CERT", "str", "", "中继与隧道", "中继 TLS 证书路径（PEM）", consumers=("relay.__main__",)),
    EnvSpec("NEUROVA_RELAY_TLS_KEY", "str", "", "中继与隧道", "中继 TLS 私钥路径（PEM）", sensitive=True, consumers=("relay.__main__",)),
    EnvSpec("NEUROVA_QCLAW_ENCRYPTION_KEY", "str", "", "消息与推送", "QClaw 绑定信息加密密钥", sensitive=True, consumers=("auth.qclaw_binding_model",)),
    EnvSpec("NEUROVA_ASR_REMOTE_API_KEY", "str", "", "语音配置", "远端 Whisper API 密钥（缺省回落 OPENAI_API_KEY）", sensitive=True, consumers=("asr.remote_whisper_engine",)),
    EnvSpec("NEUROVA_MASTER_KEY", "str", "", "LLM 配置", "提供方密钥库主密钥", sensitive=True, consumers=("llm.providers.secret_store_clean",)),
    EnvSpec("NEUROVA_BACKUP_KEY_PATH", "str", "", "数据库与存储", "备份签名密钥路径（缺省数据根 backup_signing.key）", consumers=("api.endpoints.backup_api",)),
    EnvSpec("NEUROVA_WECOM_ARCHIVE_KEYDIR", "str", "", "消息与推送", "企微会话存档密钥目录覆盖", consumers=("channels.wecom_archive",)),
)


_SECRET_MAP_SECTIONS = {
    "IMAGE_KEY_NAMES": "NeurFlow 图像生成",
    "VIDEO_KEY_NAMES": "NeurFlow 视频生成",
    "PUBLISH_KEY_NAMES": "NeurFlow 视频发布",
    "COMMERCE_KEY_NAMES": "NeurFlow 电商平台",
    "AMAZON_SP_KEY_NAMES": "NeurFlow 电商平台",
    "AMAZON_ADS_KEY_NAMES": "NeurFlow 电商平台",
    "TAOBAO_KEY_NAMES": "NeurFlow 电商平台",
    "JD_KEY_NAMES": "NeurFlow 电商平台",
    "PDD_KEY_NAMES": "NeurFlow 电商平台",
    "DOUYIN_ECOM_KEY_NAMES": "NeurFlow 电商平台",
    "TIKTOK_SHOP_KEY_NAMES": "NeurFlow 电商平台",
    "ALIBABA1688_KEY_NAMES": "NeurFlow 电商平台",
    "XHS_KEY_NAMES": "NeurFlow 电商平台",
    "XIANYU_KEY_NAMES": "NeurFlow 电商平台",
}


def _secretSpecs() -> Tuple[EnvSpec, ...]:
    specs: List[EnvSpec] = []
    seen = set()
    for mapName, section in _SECRET_MAP_SECTIONS.items():
        keyGroups = globals()[mapName]
        for providerName, keyNames in keyGroups.items():
            for key in keyNames:
                if key in seen:
                    continue
                seen.add(key)
                specs.append(EnvSpec(
                    key=key,
                    kind="str",
                    default="",
                    section=section,
                    description=f"{providerName} 平台凭据",
                    sensitive=True,
                    dynamic=True,
                    consumers=("collaboration.neurflow.external_api.resolve_api_key",),
                ))
    return tuple(specs)


ENV_SPECS: Tuple[EnvSpec, ...] = _CORE_SPECS + _secretSpecs()
SPEC_BY_KEY = {spec.key: spec for spec in ENV_SPECS}
if len(SPEC_BY_KEY) != len(ENV_SPECS):
    raise RuntimeError("环境变量注册表存在重复键名")

DYNAMIC_ENV_PATTERNS: Tuple[str, ...] = ("STORE_*",)


def registeredEnvKeys() -> frozenset[str]:
    return frozenset(SPEC_BY_KEY)


def isDynamicEnvKey(key: str) -> bool:
    return key in DYNAMIC_ENV_PATTERNS or any(
        pattern.endswith("*") and key.startswith(pattern[:-1])
        for pattern in DYNAMIC_ENV_PATTERNS
    )


def requiredProductionEnvKeys() -> frozenset[str]:
    """注册表声明的生产必需敏感键（R15 门禁同源取数）。"""
    return frozenset(spec.key for spec in ENV_SPECS if spec.requiredInProduction)


def _exampleValue(spec: EnvSpec) -> str:
    if spec.sensitive:
        return ""
    if spec.kind == "bool":
        return spec.default.lower()
    return spec.default


def renderEnvExample() -> str:
    sections: Dict[str, List[EnvSpec]] = {}
    for spec in ENV_SPECS:
        sections.setdefault(spec.section, []).append(spec)
    lines = [
        "# Neurova 后端环境变量配置",
        "# 此文件由 scripts/generate_env_example.py 生成，请勿手改。",
        "# 复制为 .env 后按部署需要填写；敏感值不会在示例中预置。",
        "",
    ]
    for section, specs in sections.items():
        lines.extend(("# ============================================", f"# {section}", "# ============================================"))
        for spec in specs:
            lines.append(f"# {spec.description}")
            lines.append(f"{spec.key}={_exampleValue(spec)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

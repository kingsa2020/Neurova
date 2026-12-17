from __future__ import annotations

"""
插件清单定义 - 插件元数据、依赖、版本、权限

功能:
- 语义化版本 (SemVer) 解析与比较
- 插件清单数据结构 (JSON/YAML)
- 插件权限声明
- 插件类型分类
- 清单校验与序列化
"""

import json
import re
import typing
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from neurova.plugins.plugin_errors import PluginError


class SemVersion:
    """
    语义化版本

    遵循 SemVer 2.0.0 规范：主版本号.次版本号.修订号
    """

    def __init__(self, version_str: str = "0.0.0"):
        """初始化版本

        Args:
            version_str: 版本字符串，格式为 "主版本号.次版本号.修订号"
        """
        self.major = 0
        self.minor = 0
        self.patch = 0
        self.prerelease = ""
        self.build = ""

        self._parse(version_str)

    def _parse(self, version_str: str) -> None:
        """解析版本字符串

        Args:
            version_str: 版本字符串
        """
        # 移除前导 'v' 或 'V'
        if version_str.startswith(("v", "V")):
            version_str = version_str[1:]

        # 分离构建元数据
        if "+" in version_str:
            version_str, self.build = version_str.split("+", 1)

        # 分离预发布版本
        if "-" in version_str:
            version_str, self.prerelease = version_str.split("-", 1)

        # 解析版本号
        parts = version_str.split(".")
        if len(parts) >= 1:
            self.major = int(parts[0])
        if len(parts) >= 2:
            self.minor = int(parts[1])
        if len(parts) >= 3:
            self.patch = int(parts[2])

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemVersion):
            return NotImplemented
        return (self.major, self.minor, self.patch, self.prerelease) == (
            other.major,
            other.minor,
            other.patch,
            other.prerelease,
        )

    def __lt__(self, other: "SemVersion") -> bool:
        if not isinstance(other, SemVersion):
            return NotImplemented

        # 比较主版本号、次版本号、修订号
        if (self.major, self.minor, self.patch) != (other.major, other.minor, other.patch):
            return (self.major, self.minor, self.patch) < (other.major, other.minor, other.patch)

        # 比较预发布版本
        if self.prerelease and not other.prerelease:
            return True
        if not self.prerelease and other.prerelease:
            return False
        if self.prerelease and other.prerelease:
            return self.prerelease < other.prerelease

        return False

    def __le__(self, other: "SemVersion") -> bool:
        return self == other or self < other

    def __gt__(self, other: "SemVersion") -> bool:
        return not self <= other

    def __ge__(self, other: "SemVersion") -> bool:
        return not self < other

    def __repr__(self) -> str:
        return f"SemVersion('{self}')"

    def __str__(self) -> str:
        version = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            version += f"-{self.prerelease}"
        if self.build:
            version += f"+{self.build}"
        return version

    def to_tuple(self) -> typing.Tuple[int, int, int]:
        """转换为元组

        Returns:
            (主版本号, 次版本号, 修订号)
        """
        return (self.major, self.minor, self.patch)

    def is_compatible_with(self, other: "SemVersion") -> bool:
        """检查是否兼容

        Args:
            other: 其他版本

        Returns:
            是否兼容（主版本号相同）
        """
        return self.major == other.major


class VersionConstraint:
    """
    版本约束

    支持以下格式：
    - 精确版本: "1.0.0"
    - 比较运算符: ">=1.0.0", "<=2.0.0", ">1.0.0", "<2.0.0"
    - 兼容版本: "^1.2.3" (允许 1.x.x)
    - 近似版本: "~1.2.3" (允许 1.2.x)
    - 范围: ">=1.0.0,<=2.0.0"
    """

    def __init__(self, constraint_str: str):
        """初始化版本约束

        Args:
            constraint_str: 约束字符串
        """
        self.constraint_str = constraint_str
        self._parse(constraint_str)

    def _parse(self, constraint_str: str) -> None:
        """解析约束字符串"""
        self.constraints = []

        # 分割多个约束（逗号分隔）
        parts = [p.strip() for p in constraint_str.split(",")]

        for part in parts:
            if part.startswith("^"):
                # 兼容版本: ^1.2.3 -> >=1.2.3,<2.0.0
                version = SemVersion(part[1:])
                self.constraints.append((">=", version))
                self.constraints.append(("<", SemVersion(f"{version.major + 1}.0.0")))
            elif part.startswith("~"):
                # 近似版本: ~1.2.3 -> >=1.2.3,<1.3.0
                version = SemVersion(part[1:])
                self.constraints.append((">=", version))
                self.constraints.append(("<", SemVersion(f"{version.major}.{version.minor + 1}.0")))
            elif part.startswith(">="):
                self.constraints.append((">=", SemVersion(part[2:])))
            elif part.startswith("<="):
                self.constraints.append(("<=", SemVersion(part[2:])))
            elif part.startswith(">"):
                self.constraints.append((">", SemVersion(part[1:])))
            elif part.startswith("<"):
                self.constraints.append(("<", SemVersion(part[1:])))
            else:
                # 精确版本
                self.constraints.append(("==", SemVersion(part)))

    def satisfies(self, version: SemVersion) -> bool:
        """检查版本是否满足约束

        Args:
            version: 要检查的版本

        Returns:
            是否满足约束
        """
        for op, constraint_version in self.constraints:
            if op == "==":
                if version != constraint_version:
                    return False
            elif op == ">=":
                if version < constraint_version:
                    return False
            elif op == "<=":
                if version > constraint_version:
                    return False
            elif op == ">":
                if version <= constraint_version:
                    return False
            elif op == "<":
                if version >= constraint_version:
                    return False
        return True

    def __repr__(self) -> str:
        return f"VersionConstraint('{self.constraint_str}')"


class PluginType(str, Enum):
    """
    插件类型枚举
    """

    CORE = "core"
    SKILL = "skill"
    CHANNEL = "channel"
    TOOL = "tool"
    THEME = "theme"
    FUNCTIONAL = "functional"
    EXTENSION = "extension"


class PluginState(str, Enum):
    """
    插件状态枚举
    """

    INSTALLED = "installed"
    ENABLED = "enabled"
    DISABLED = "disabled"
    LOADED = "loaded"
    ERROR = "error"
    UPDATING = "updating"


class PluginFrameworkSurface(str, Enum):
    """插件独有的**框架中介面**——技能那套能力键没有对应概念的两项。

    原先这里有八项 `PluginPermission`，其中四项与 `neurova/skills/permissions.py` 的
    `KNOWN_CAPABILITY_KEYS` 是同一件事的两份定义（且那一份才真在 `tool_executor` 里拦），
    `http:request` 就是 `network`，`admin` 是 `api/deps.require_role` 的角色门。
    用户 2026-10-12 裁「甲 · 彻底合一」后，能力面词汇单点在 skills，本枚举只留
    **事件总线**这两档——它是框架方法（`BasePlugin.subscribe/publish_event`）上的强制点，
    不是"能碰哪些工具"，所以不属于那份词汇表。
    """

    READ_EVENTS = "read:events"
    EMIT_EVENTS = "emit:events"


#: 能力面（文件／网络／命令／模型／存储…）**不在这里定义**：单点是
#: `neurova/skills/permissions.py:KNOWN_CAPABILITY_KEYS`，取用走
#: `plugin_permissions.capabilityKeys()`（每次现取，不存副本）。


@dataclass
class PluginManifest:
    """
    插件清单数据结构
    """

    plugin_id: str
    name: str
    version: SemVersion
    description: str = ""
    author: str = ""
    plugin_type: PluginType = PluginType.FUNCTIONAL

    # 依赖
    dependencies: typing.Dict[str, str] = None
    optional_dependencies: typing.Dict[str, str] = None
    neurova_min_version: str = ""

    # 入口
    entry_point: str = ""
    module_class: str = ""

    # 能力面声明：形状与合法性单点在 skills（`permissions` dict，键 ∈ KNOWN_CAPABILITY_KEYS；
    # 校验走 `skill_install_gate.validate_permissions_for_install`，本模块不另造一套）
    permissions: typing.Dict[str, typing.Any] = None

    # 框架中介面（事件总线两档）：清单声明、admin 逐项确认后才生效
    framework_surfaces: typing.List[PluginFrameworkSurface] = None

    # 配置
    config_schema: typing.Dict[str, typing.Any] = None
    default_config: typing.Dict[str, typing.Any] = None

    # API 端点
    api_endpoints: typing.List[typing.Dict[str, str]] = None

    # 前端资源
    frontend_resources: typing.List[str] = None

    # 标签和元数据
    tags: typing.List[str] = None
    homepage: str = ""
    license: str = ""

    def __post_init__(self):
        """初始化后处理"""
        if self.dependencies is None:
            self.dependencies = {}
        if self.optional_dependencies is None:
            self.optional_dependencies = {}
        if self.permissions is None:
            self.permissions = {}
        if self.framework_surfaces is None:
            self.framework_surfaces = []
        if self.config_schema is None:
            self.config_schema = {}
        if self.default_config is None:
            self.default_config = {}
        if self.api_endpoints is None:
            self.api_endpoints = []
        if self.frontend_resources is None:
            self.frontend_resources = []
        if self.tags is None:
            self.tags = []

    def to_dict(self) -> typing.Dict[str, typing.Any]:
        """转换为字典"""
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "version": str(self.version),
            "description": self.description,
            "author": self.author,
            "plugin_type": self.plugin_type.value,
            "dependencies": self.dependencies,
            "optional_dependencies": self.optional_dependencies,
            "neurova_min_version": self.neurova_min_version,
            "entry_point": self.entry_point,
            "module_class": self.module_class,
            "permissions": self.permissions,
            "framework_surfaces": [s.value for s in self.framework_surfaces],
            "config_schema": self.config_schema,
            "default_config": self.default_config,
            "api_endpoints": self.api_endpoints,
            "frontend_resources": self.frontend_resources,
            "tags": self.tags,
            "homepage": self.homepage,
            "license": self.license,
        }

    @classmethod
    def from_dict(cls, data: typing.Dict[str, typing.Any]) -> "PluginManifest":
        """从字典创建"""
        # 必填字段
        plugin_id = data.get("plugin_id", "")
        name = data.get("name", "")
        version_str = data.get("version", "0.0.0")

        # 可选字段
        description = data.get("description", "")
        author = data.get("author", "")
        plugin_type_str = data.get("plugin_type", "functional")

        # 枚举转换
        plugin_type = PluginType(plugin_type_str)

        # 能力面声明原样带过（合法性由 `skill_install_gate.validate_permissions_for_install`
        # 在安装时判——那份才是单点，这里不重复校验也不静默改写）
        permissions = data.get("permissions") or {}
        if not isinstance(permissions, dict):
            raise ValueError("manifest.permissions 必须是对象，实际 %s" % type(permissions).__name__)

        # 框架中介面：只认封闭集合，认不出即拒（拼错的项不会静默变成"没声明"）
        surfaces = []
        for raw in data.get("framework_surfaces") or []:
            surfaces.append(raw if isinstance(raw, PluginFrameworkSurface)
                            else PluginFrameworkSurface(str(raw)))

        if data.get("required_permissions") is not None:
            raise ValueError(
                "manifest 里的 `required_permissions` 已收口：能力面用 `permissions`"
                "（键取自 `skills/permissions.py:KNOWN_CAPABILITY_KEYS`），"
                "框架中介面用 `framework_surfaces`（可选值：%s）——旧字段不做自动映射，"
                "因为 execute:commands → system 是变宽，那种决定只能由人重做一次"
                % ", ".join(s.value for s in PluginFrameworkSurface))

        return cls(
            plugin_id=plugin_id,
            name=name,
            version=SemVersion(version_str),
            description=description,
            author=author,
            plugin_type=plugin_type,
            dependencies=data.get("dependencies", {}),
            optional_dependencies=data.get("optional_dependencies", {}),
            neurova_min_version=data.get("neurova_min_version", ""),
            entry_point=data.get("entry_point", ""),
            module_class=data.get("module_class", ""),
            permissions=permissions,
            framework_surfaces=surfaces,
            config_schema=data.get("config_schema", {}),
            default_config=data.get("default_config", {}),
            api_endpoints=data.get("api_endpoints", []),
            frontend_resources=data.get("frontend_resources", []),
            tags=data.get("tags", []),
            homepage=data.get("homepage", ""),
            license=data.get("license", ""),
        )


def parse_manifest(data: typing.Union[str, typing.Dict[str, typing.Any]]) -> PluginManifest:
    """
    解析插件清单

    Args:
        data: JSON 字符串或字典

    Returns:
        PluginManifest 实例

    Raises:
        ValueError: 解析失败或缺少必填字段
    """
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as e:
            raise ValueError(f"无效的 JSON 格式: {e}")

    if not isinstance(data, dict):
        raise ValueError("数据必须是 JSON 字符串或字典")

    # 检查必填字段
    required_fields = ["plugin_id", "name", "version"]
    missing_fields = [f for f in required_fields if f not in data]
    if missing_fields:
        raise ValueError(f"缺少必填字段: {', '.join(missing_fields)}")

    return PluginManifest.from_dict(data)


#: 插件名合法形状：单一路径段（同时也是插件根下目录名与路由命名空间段）。
_PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def validatePluginName(name: typing.Any) -> str:
    """校验插件名是单一路径段；越界/空名一律 `invalid_name`（fail-closed）。

    `install_remote_plugin` 会用清单里的 `name` 拼 `root / name` 并搬目录，
    路由挂载又会把 `pluginId` 拼进 URL 命名空间——名字一旦能含 `/`、`..`
    或绝对路径，就等于让包内清单决定写到哪/挂到哪。
    """
    text = str(name if name is not None else "").strip()
    if not text or ".." in text or not _PLUGIN_NAME_RE.fullmatch(text):
        raise PluginError(
            "invalid_name",
            "插件名 %r 非法：必须是单一路径段（字母/数字开头，仅含字母数字、.、_、-，最长 64 字符）"
            % (name,),
        )
    return text


def resolvePluginEntryPoint(pluginPath: typing.Any, entryPoint: typing.Any) -> Path:
    """把清单 `entry_point` 收成插件根内的真实文件路径；越界一律 `invalid_entry_point`。

    入口文件经 `importlib` 直接执行，且 `artifact_digest` 只钉插件根目录——
    入口若能用 `..` 或绝对路径落到根外，摘要检查与根内权限面同时失效。
    """
    root = Path(pluginPath).resolve()
    raw = str(entryPoint if entryPoint is not None else "main.py").strip() or "main.py"
    rel = Path(raw)
    if rel.is_absolute():
        raise PluginError(
            "invalid_entry_point",
            "插件入口 %r 不能是绝对路径（只能指向插件根内相对路径）" % raw,
        )
    candidate = (root / rel).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise PluginError(
            "invalid_entry_point",
            "插件入口 %r 越出插件根 %s" % (raw, root),
        )
    return candidate

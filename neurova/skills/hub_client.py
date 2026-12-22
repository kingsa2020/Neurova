from __future__ import annotations

"""
Skill Hub 客户端 - 远程 Skill 下载/安装

F-13（审计 2026-12-17）：搜索/列清单/更新这些市场读面统一收口到
`market_adapters`（`SkillMarketSearcher` 的唯一适配器注册表）；本模块只保留
远程包下载、解压、安装安全门与 URL 安装链，不再维护第二套 ClawHub/LobeHub
搜索/列清单 HTTP 实现。
"""

import io
import json
import shutil
import uuid
from neurova.core import config
from neurova.security.safe_archive import safe_extract_tar, safe_extract_zip
from neurova.core.logger import get_logger
# 预算单点在适配器表；这条路上另有 retries+1 次尝试与退避（`_http_retries`），
# 所以最坏值是「预算 × (重试+1) + 退避」，不在这里另开一份数字。
from neurova.skills.market_adapters import (
    MARKET_FETCH_TIMEOUT_SECONDS,
    MAX_SKILL_ZIP_BYTES,
)
from neurova.skills.models import SkillSource

#: `hub_client` 单次调用的总预算（尝试 + 退避的合值上限）。单次超时取市场预算单点，
#: 常驻账见 tests/unit/skills/test_marketFetchBudgetIsSingleSource.py（§6-198）。
HUB_FETCH_TOTAL_SECONDS: float = 20.0
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request

logger = get_logger(__name__)

# P1-15（审计 2026-11-16）：技能安装名统一闸——skill.name 是**落盘目录名**
# （`_download_and_extract_skill` 直拼 `_installed_dir / name`），而它来自远端
# 市场数据或 URL 推断，`..`/路径分隔符即目录穿越任意写。skill_service 的本地
# 安装闸（`_SAFE_SKILL_ID_RE`）与这里是同一判据：字母数字开头，仅含 . _ - 与字母数字。
SAFE_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")


@dataclass
class RemoteSkill:
    """远程技能描述"""

    name: str
    source: SkillSource
    description: str = ""
    version: str = "0.0.0"
    author: str = ""
    url: str = ""
    download_url: str = ""
    tags: List[str] = field(default_factory=list)
    stars: int = 0
    downloads: int = 0
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        """市场源域检查。

        `SkillSource` 合并成一份之后，类型本身不再区分"装载来源"与"市场源"两段词汇，
        这层区分因此由这里显式承担——今天它由 hub 那份枚举天然挡住
        （`SkillSource("marketplace")` 当场 ValueError），合并后必须仍然拒，
        这不是新增限制而是不让保护随门面一起消失。
        """
        if isinstance(self.source, str) and not isinstance(self.source, SkillSource):
            self.source = SkillSource(self.source)  # 落盘与网络数据里给的是裸串
        if self.source not in SkillSource.marketSources():
            raise ValueError(
                "RemoteSkill.source 只接受市场源 "
                f"{sorted(m.value for m in SkillSource.marketSources())}，收到 {self.source!r}")

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "name": self.name,
            "source": self.source.value,
            "description": self.description,
            "version": self.version,
            "author": self.author,
            "url": self.url,
            "download_url": self.download_url,
            "tags": self.tags,
            "stars": self.stars,
            "downloads": self.downloads,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RemoteSkill":
        """从字典创建"""
        source = data.get("source", "github")
        if isinstance(source, str):
            source = SkillSource(source)

        return cls(
            name=data.get("name", ""),
            source=source,
            description=data.get("description", ""),
            version=data.get("version", "0.0.0"),
            author=data.get("author", ""),
            url=data.get("url", ""),
            download_url=data.get("download_url", ""),
            tags=data.get("tags", []),
            stars=data.get("stars", 0),
            downloads=data.get("downloads", 0),
            created_at=data.get("created_at", ""),
            updated_at=data.get("updated_at", ""),
        )


# 缓存和配置函数


    # 这里应该实现实际的缓存逻辑


def _http_timeout() -> float:
    """获取HTTP超时时间（缺省取市场预算单点，配置仍可覆盖）"""
    return float(config.get("HTTP_TIMEOUT", MARKET_FETCH_TIMEOUT_SECONDS))


def _http_retries() -> int:
    """获取HTTP重试次数"""
    return config.get_int("HTTP_RETRIES", 3)


def _http_backoff_base() -> float:
    """获取退避基数"""
    return float(config.get("HTTP_BACKOFF_BASE", "1"))


def _http_backoff_cap() -> float:
    """获取退避上限"""
    return float(config.get("HTTP_BACKOFF_CAP", "60"))


def _compute_backoff_seconds(attempt: int) -> float:
    """计算退避时间"""
    import random

    base = _http_backoff_base()
    cap = _http_backoff_cap()
    backoff = min(cap, base * (2**attempt))
    return backoff + random.uniform(0, 1)


def _build_request(url: str, headers: Dict[str, str] = None) -> Request:
    """构建HTTP请求"""
    if headers is None:
        headers = {}

    # 添加默认头部
    headers.setdefault("User-Agent", "Neurova-SkillHub/1.0")
    headers.setdefault("Accept", "application/json")

    return Request(url, headers=headers)


def _http_fetch(
    url: str, headers: Dict[str, str] = None, timeout: float = None,
    *, max_bytes: Optional[int] = None,
) -> bytes:
    """
    执行HTTP请求（带重试机制）

    Args:
        url: 请求 URL
        headers: 请求头
        timeout: 超时时间

    Returns:
        响应内容
    """
    if timeout is None:
        timeout = _http_timeout()

    retries = _http_retries()
    last_error = None
    #: 总预算线：这条路叠了 `retries+1` 次尝试与指数退避，只收单次超时兜不住
    #: （实测单次收到 6s 后最坏仍是 4 × 6.0 + 退避 7.9 = 31.9s > 跑测墙钟 30s）。
    #: 到点**停止开下一次**，并照常把最后一次的失败抛出去——不悄悄返回半截结果。
    deadline = time.monotonic() + HUB_FETCH_TOTAL_SECONDS

    for attempt in range(retries + 1):
        if attempt and time.monotonic() >= deadline:
            logger.warning(
                "HTTP 取数在总预算 %.1fs 处停止重试（已试 %d 次，最后一次失败：%s）",
                HUB_FETCH_TOTAL_SECONDS, attempt, last_error)
            break
        try:
            # SSRF 判定与本次连接计划统一由 safe_fetch 提供；HTTP/URL 失败
            # 仍按既有重试预算处理，安全拒绝不在重试范围。
            from neurova.security import safe_fetch

            request = _build_request(url, headers)
            response = safe_fetch.safe_fetch(
                url,
                headers=dict(request.header_items()),
                timeout=timeout,
                max_bytes=max_bytes or safe_fetch.DEFAULT_MAX_BYTES,
            )
            return response.content

        except (HTTPError, URLError, safe_fetch.HTTPStatusError) as e:
            last_error = e
            if attempt < retries:
                backoff = _compute_backoff_seconds(attempt)
                logger.warning("HTTP request failed (attempt %d), retrying in %.1fs: %s", attempt + 1, backoff, e)
                time.sleep(backoff)
            else:
                logger.error("HTTP request failed after %s attempts: %s", retries + 1, e)
                raise

    raise last_error


class SkillHubClient:
    """
    Skill Hub 客户端

    支持从多个远程源搜索、安装和更新 Skill。
    """

    def __init__(self, base_dir: str = None, config: Dict[str, Any] = None):
        """
        初始化 Skill Hub 客户端

        Args:
            base_dir: 基础目录路径
            config: 配置字典
        """
        from neurova.core.data_root import adoptHomeLanding, dataLanding

        if base_dir:
            self._base_dir = Path(base_dir)
        else:
            # 包体落数据根：与账本（`<skills_dir>/manifest.json`）同一根，卸载才可能
            # 真删到字节——旧主目录那份被判定在 skills_dir 子树外，卸载只删账不删字节。
            self._base_dir = dataLanding("skills_hub", legacy=())
            adoptHomeLanding(self._base_dir / "installed", "skills", "installed")
        self._config = config or {}

        # AGENTS.md 规定：threading.RLock 用于共享状态（安装目录原子替换互斥）
        self._lock = threading.RLock()
        # 最近一次安装门结论（含成功路径的非阻断 findings），供调用方返回/落账
        self._last_gate_verdict: Dict[str, Any] = {}

        # 安装目录
        self._installed_dir = self._base_dir / "installed"
        self._installed_dir.mkdir(parents=True, exist_ok=True)

    def _gate_check_and_rollback(self, skill_dir: Path, skill_name: str) -> bool:
        """P1-6 安装安全门：落盘后扫描，不通过则回滚删除并拒绝。

        fail-closed：门自身异常视为不通过（安全默认值优先于可用性）。
        P0-4：SKILL.md/manifest 携带的 permissions 声明一并过门——非法
        声明（未知能力键/白名单引用未知工具等）拒绝安装并回滚；声明缺省放行
        （向后兼容；Claude 式 allowed-tools 模式语法不映射，避免误拒）。
        合法声明不再写进全仓零读者的 skill.json（F-20：只写不读记录退役）。
        """
        import shutil

        try:
            from neurova.skills.skill_install_gate import (
                scan_skill_for_install,
                validate_permissions_for_install,
            )

            # P0-4：声明式权限校验（缺省 → 放行）
            try:
                skill_config = self._parse_skill_md(skill_dir)
            except Exception as e:  # noqa: BLE001 — 解析失败按无声明处理
                logger.debug("permissions 提取失败（按无声明处理）: %s", e)
                skill_config = {}
            perm_raw = (skill_config or {}).get("permissions") if isinstance(skill_config, dict) else None
            perm_verdict = validate_permissions_for_install(perm_raw)
            if perm_verdict.get("blocked"):
                self._last_gate_verdict = {
                    "passed": False,
                    "blocked": True,
                    "action": "deny",
                    "findings": [],
                    "error": "; ".join(perm_verdict.get("errors", [])),
                    "stage": "permissions",
                }
                shutil.rmtree(skill_dir, ignore_errors=True)
                logger.warning(
                    "Skill %s blocked by permissions gate: %s",
                    skill_name,
                    "; ".join(perm_verdict.get("errors", [])),
                )
                return False
            verdict = scan_skill_for_install(skill_name, str(skill_dir))
            self._last_gate_verdict = dict(verdict or {})
        except Exception as e:
            self._last_gate_verdict = {
                "passed": False,
                "blocked": True,
                "action": "deny",
                "findings": [],
                "error": f"安装门异常: {e}",
            }
            logger.error("Skill install gate failed for %s: %s", skill_name, e)
            shutil.rmtree(skill_dir, ignore_errors=True)
            return False
        if verdict.get("blocked"):
            shutil.rmtree(skill_dir, ignore_errors=True)
            logger.warning(
                "Skill %s blocked by install gate: %s", skill_name, verdict.get("error")
            )
            return False
        findings = list(verdict.get("findings") or [])
        if findings:
            logger.info(
                "Skill %s installed with non-blocking scan findings: %s",
                skill_name, [f.get("rule_id") for f in findings],
            )
        return True

    def install_skill(self, skill: RemoteSkill) -> bool:
        """
        安装技能

        Args:
            skill: 远程技能

        Returns:
            是否安装成功
        """
        try:
            # P1-15：入口统一闸——所有来源（GitHub/ClawHub/LobeHub/URL 委托）的
            # 安装都经这里，目录名在下载/落盘之前校验，穿越名直接拒绝。
            name = str(getattr(skill, "name", "") or "")
            if not SAFE_SKILL_NAME_RE.match(name):
                logger.error("Refusing to install skill with unsafe name: %r", name)
                return False
            if skill.source == SkillSource.GITHUB:
                return self._install_from_github(skill)
            elif skill.source == SkillSource.CLAWHUB:
                return self._install_from_clawhub(skill)
            elif skill.source == SkillSource.LOBEHUB:
                return self._install_from_lobehub(skill)
            else:
                logger.error("Unsupported source for installation: %s", skill.source)
                return False

        except Exception as e:
            logger.error("Failed to install skill %s: %s", skill.name, e)
            return False

    def _install_from_github(self, skill: RemoteSkill) -> bool:
        """从 GitHub 安装技能"""
        try:
            # 下载技能包
            download_url = skill.download_url
            if not download_url:
                download_url = f"{skill.url}/archive/main.zip"

            # 下载并解压
            skill_dir = self._download_and_extract_skill(download_url, skill.name)

            # 解析技能配置
            self._parse_skill_md(skill_dir)

            # P1-6：安装安全门（落盘后扫描，不通过回滚）
            if not self._gate_check_and_rollback(skill_dir, skill.name):
                return False

            logger.info("Installed skill %s from GitHub", skill.name)
            return True

        except Exception as e:
            logger.error("Failed to install from GitHub: %s", e)
            return False

    def _install_from_clawhub(self, skill: RemoteSkill) -> bool:
        """从 ClawHub 安装技能"""
        try:
            # 下载技能包
            download_url = skill.download_url
            if not download_url:
                logger.error("No download URL available")
                return False

            # 下载并解压
            skill_dir = self._download_and_extract_skill(download_url, skill.name)

            # P1-6：安装安全门（落盘后扫描，不通过回滚）
            if not self._gate_check_and_rollback(skill_dir, skill.name):
                return False

            logger.info("Installed skill %s from ClawHub", skill.name)
            return True

        except Exception as e:
            logger.error("Failed to install from ClawHub: %s", e)
            return False

    def _install_from_lobehub(self, skill: RemoteSkill) -> bool:
        """从 LobeHub 安装技能"""
        try:
            # 下载技能包
            download_url = skill.download_url
            if not download_url:
                logger.error("No download URL available")
                return False

            # 下载并解压
            skill_dir = self._download_and_extract_skill(download_url, skill.name)

            # P1-6：安装安全门（落盘后扫描，不通过回滚）
            if not self._gate_check_and_rollback(skill_dir, skill.name):
                return False

            logger.info("Installed skill %s from LobeHub", skill.name)
            return True

        except Exception as e:
            logger.error("Failed to install from LobeHub: %s", e)
            return False

    def _download_and_extract_skill(self, url: str, skill_name: str) -> Path:
        """
        下载并解压技能包

        Args:
            url: 下载 URL
            skill_name: 技能名称

        Returns:
            技能目录路径
        """
        from urllib.parse import urlparse

        suffixPath = urlparse(url).path.lower()
        if suffixPath.endswith(".zip"):
            archiveKind = "zip"
        elif suffixPath.endswith(".tar.gz") or suffixPath.endswith(".tgz"):
            archiveKind = "tar"
        else:
            raise ValueError(f"不支持的技能包 URL 后缀（仅 .zip/.tar.gz/.tgz）: {url}")

        # 下载文件
        content = _http_fetch(url, max_bytes=MAX_SKILL_ZIP_BYTES)

        # 先解压到临时 staging，再整体替换目标目录：旧文件不残留、失败不破坏旧版
        skill_dir = self._installed_dir / skill_name
        staging = self._installed_dir / f".staging_{skill_name}_{uuid.uuid4().hex[:8]}"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=False)
        try:
            # 安全审计 L3: 原 extractall 无成员校验，远程 skill 包可 Zip/Tar Slip 越界写文件
            if archiveKind == "zip":
                safe_extract_zip(content, staging)
            else:
                safe_extract_tar(io.BytesIO(content), staging)
            with self._lock:
                if skill_dir.exists():
                    shutil.rmtree(skill_dir)
                staging.replace(skill_dir)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        return skill_dir

    def _parse_skill_md(self, skill_dir: Path) -> Dict[str, Any]:
        """
        解析技能配置

        Args:
            skill_dir: 技能目录

        Returns:
            技能配置字典
        """
        # 查找配置文件。第一个按**技能文档的唯一规范名**取（`SKILL.md`，大写）：
        # `Path.exists()` 在 Linux 上大小写敏感，小写那份读不到真资产包里的 `SKILL.md`，
        # frontmatter 的 `permissions` 声明随之静默丢失，安装门"看不见声明"地放行。
        # 小写留作历史兼容：Windows 上两者同址，Linux 上允许老包里是小写。
        config_files = ["SKILL.md", "skill.md", "manifest.json", "manifest.yaml", "manifest.yml"]

        for config_file in config_files:
            config_path = skill_dir / config_file
            if config_path.exists():
                try:
                    with open(config_path, "r", encoding="utf-8") as f:
                        if config_file.endswith(".json"):
                            return json.load(f)
                        elif config_file.endswith((".yaml", ".yml")):
                            import yaml

                            return yaml.safe_load(f)
                        else:
                            # 解析 Markdown 配置
                            return self._parse_markdown_config(f.read())
                except Exception as e:
                    logger.warning("Failed to parse %s: %s", config_file, e)

        return {}

    def _parse_markdown_config(self, content: str) -> Dict[str, Any]:
        """解析 Markdown 配置"""
        config = {}

        # 提取 YAML front matter
        match = re.match(r"^---\n(.*?)\n---", content, re.DOTALL)
        if match:
            try:
                import yaml

                config = yaml.safe_load(match.group(1))
            except Exception:  # 修复 P0-11: yaml 可能 ImportError + YAMLError，收窄并记日志
                logger.debug("解析 skill YAML front matter 失败", exc_info=True)

        return config

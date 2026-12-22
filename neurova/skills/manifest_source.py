"""
Manifest 来源

定义 ManifestSource 抽象基类与来源实现：
- LocalBuiltinSource：扫描 neurova/skills/builtin/ 目录列出内置 skill

F-13：RemoteHubSource 依赖 hub_client 的重复搜索/列清单实现且无生产调用，
已随 hub_client 市场读面退休；市场检索统一走 market_adapters。
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, List, Optional

from neurova.skills.manifest_entry import SkillManifestEntry


class ManifestSource(ABC):
    """Manifest 来源抽象基类"""

    @property
    @abstractmethod
    def name(self) -> str:
        """来源名称（用于日志与调试）"""
        ...

    @abstractmethod
    def list_manifests(self) -> List[SkillManifestEntry]:
        """列出该来源下的所有 Skill 清单条目"""
        ...


class LocalBuiltinSource(ManifestSource):
    """扫描 neurova/skills/builtin/ 目录，列出内置 skill"""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        # 默认扫描 neurova/skills/builtin/ 目录（本文件位于 neurova/skills/）
        self._base_dir = Path(base_dir) if base_dir else (Path(__file__).parent / "builtin")

    @property
    def name(self) -> str:
        return "local_builtin"

    def list_manifests(self) -> List[SkillManifestEntry]:
        entries: List[SkillManifestEntry] = []
        if not self._base_dir.exists():
            return entries
        for sub in sorted(self._base_dir.iterdir()):
            if not sub.is_dir():
                continue
            if sub.name.startswith("_") or sub.name in ("__pycache__",):
                continue
            entries.append(self._build_entry(sub))
        return entries

    def _build_entry(self, sub: Path) -> SkillManifestEntry:
        skill_id = sub.name
        name = skill_id
        version = "1.0.0"
        # 尝试从 skill 模块中提取 name / version
        for fname in ("skill.py", "__init__.py"):
            fpath = sub / fname
            if not fpath.exists():
                continue
            try:
                text = fpath.read_text(encoding="utf-8")
            except Exception:
                break
            m = re.search(r'super\(\)\.__init__\(\s*["\']([^"\']+)["\']', text)
            if m:
                name = m.group(1)
            v = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
            if v:
                version = v.group(1)
            break
        return SkillManifestEntry(
            id=skill_id, name=name, version=version, source="local"
        )

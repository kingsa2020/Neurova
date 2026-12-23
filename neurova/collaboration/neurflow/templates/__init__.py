"""
Neurflow 工作流模板

提供预定义的工作流模板，用于快速创建常见工作流。

模板分类：
- programming: 编程助手模板
- writing: 文学创作模板
- media: 媒体创作模板
- document: 文档处理模板
- data_analysis: 数据分析模板
- ecommerce: 电商运营模板
- web_maintenance: 网站维护模板
"""

from typing import Dict, List, Optional

from ..models import WorkflowDefinition
from neurova.core.lazy_singleton import lazySingleton
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class TemplateRegistry:
    """模板注册表 — 管理所有工作流模板"""

    def __init__(self):
        self._templates: Dict[str, WorkflowDefinition] = {}
        self._load_builtin_templates()

    def _load_builtin_templates(self):
        """加载内置模板"""
        # 延迟加载，避免循环导入
        from .data_analysis import get_data_analysis_template
        from .document import get_document_template
        from .ecommerce import get_ecommerce_template
        from .media import get_media_template
        from .programming import get_programming_template
        from .web_maintenance import get_web_maintenance_template
        from .writing import get_writing_template

        templates = [
            get_programming_template(),
            get_writing_template(),
            get_media_template(),
            get_document_template(),
            get_data_analysis_template(),
            get_ecommerce_template(),
            get_web_maintenance_template(),
        ]

        for template in templates:
            self._templates[template.id] = template

    def get_template(self, template_id: str) -> Optional[WorkflowDefinition]:
        """获取模板"""
        return self._templates.get(template_id)

    def list_templates(
        self, category: Optional[str] = None, tags: Optional[List[str]] = None
    ) -> List[WorkflowDefinition]:
        """列出模板

        Args:
            category: 按分类过滤（可选）
            tags: 按标签过滤（可选）

        Returns:
            模板列表
        """
        templates = list(self._templates.values())

        # 按分类过滤
        if category:
            templates = [t for t in templates if t.category == category]

        # 按标签过滤
        if tags:
            templates = [t for t in templates if any(tag in t.tags for tag in tags)]

        return templates

    def get_categories(self) -> List[str]:
        """获取所有分类"""
        categories = set()
        for template in self._templates.values():
            categories.add(template.category)
        return sorted(list(categories))

    def get_tags(self) -> List[str]:
        """获取所有标签"""
        tags = set()
        for template in self._templates.values():
            tags.update(template.tags)
        return sorted(list(tags))


# 单例管理
_template_registry_instance: Optional[TemplateRegistry] = None


def seedBuiltinTemplates(storage) -> Dict[str, bool]:
    """启动种子：7 类内置模板写入工作流库（E-18 接线）。

    仅当模板 id 不存在时写入（幂等，不覆盖用户修改）；模板 public=True，
    模板 API `/neurflow/templates` 从工作流库读取即对全部用户可见。
    返回 {template_id: 本次是否新种入}。
    """
    from . import data_analysis, document, ecommerce, media, programming, web_maintenance, writing

    builders = (
        programming.get_programming_template,
        writing.get_writing_template,
        media.get_media_template,
        document.get_document_template,
        data_analysis.get_data_analysis_template,
        ecommerce.get_ecommerce_template,
        web_maintenance.get_web_maintenance_template,
    )
    results: Dict[str, bool] = {}
    for builder in builders:
        template = builder()
        try:
            if storage.get_workflow(template.id) is not None:
                results[template.id] = False
                continue
            storage.save_workflow(template, user_id=None)
            results[template.id] = True
        except Exception as e:  # noqa: BLE001 - 单个模板种子失败不阻塞启动
            logger.warning("内置模板 %s 种子失败: %s", template.id, e)
            results[template.id] = False
    return results


def seed_short_drama_template(storage) -> bool:
    """启动种子：短剧一键成片模板
    写入工作流库（id 固定、幂等——已存在不覆盖用户修改）。

    Returns:
        True=本次新种入，False=已存在跳过。
    """
    from .short_drama import SHORT_DRAMA_TEMPLATE_ID, get_short_drama_template

    try:
        if storage.get_workflow(SHORT_DRAMA_TEMPLATE_ID) is not None:
            return False
        storage.save_workflow(get_short_drama_template(), user_id=None)
        return True
    except Exception:  # noqa: BLE001 - 种子失败不阻塞启动（模板非关键路径）
        return False


@lazySingleton("_template_registry_instance")
def get_template_registry() -> TemplateRegistry:
    """获取模板注册表单例"""

    return TemplateRegistry()


def reset_template_registry() -> None:
    """重置模板注册表单例"""
    global _template_registry_instance
    _template_registry_instance = None


# 便捷导出
__all__ = [
    "TemplateRegistry",
    "get_template_registry",
    "reset_template_registry",
    "seedBuiltinTemplates",
    "seed_short_drama_template",
]

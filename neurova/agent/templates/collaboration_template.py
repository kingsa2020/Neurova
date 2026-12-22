# -*- coding: utf-8 -*-
"""Agent 协作角色定义。

F-11（审计 2026-12-17）：协作模板子系统（CollaborationTemplate/TemplateManager/
preset_templates）全仓零生产调用，已按 R8 退役；本模块只保留仍被 team/swarm/
teams_api 等生产代码消费的 AgentRole 枚举，不再扩展第二套模板实现。
"""

from enum import Enum


class AgentRole(str, Enum):
    """Agent 角色"""

    COORDINATOR = "coordinator"  # 协调者
    REVIEWER = "reviewer"  # 评审者
    AUTHOR = "author"  # 作者/执行者
    TEACHER = "teacher"  # 教师
    LEARNER = "learner"  # 学习者
    DIAGNOSTIC = "diagnostic"  # 诊断者
    SOLVER = "solver"  # 解决者
    OBSERVER = "observer"  # 观察者
    PARTICIPANT = "participant"  # 参与者


__all__ = ["AgentRole"]

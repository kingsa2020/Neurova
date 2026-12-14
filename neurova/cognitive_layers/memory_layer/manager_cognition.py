"""MemoryManager 认知子模块委托工具族。"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["MemoryCognitionMixin"]


class MemoryCognitionMixin:
    def _ensure_self_model_module(self):
        """懒加载 SelfModelModule（首次调用时初始化）"""
        if self._self_model_module is None:
            from neurova.cognitive_layers.memory_layer.modules.self_model_module import SelfModelModule

            self._self_model_module = SelfModelModule(agent_id=self._agent_id)
            self._self_model_module.init()
            logger.info("SelfModelModule lazily initialized")
        return self._self_model_module


    def get_self_model(self) -> Dict[str, Any]:
        """获取自我模型（委托到 SelfModelModule.get_stats）"""
        module = self._ensure_self_model_module()
        return module.get_stats()


    def update_self_model(self, **kwargs) -> bool:
        """更新自我模型（委托到 SelfModelModule.update_capability/update_knowledge）"""
        module = self._ensure_self_model_module()
        for key, value in kwargs.items():
            if isinstance(value, (int, float)):
                module.update_capability(key, float(value))
            elif isinstance(value, str):
                module.update_knowledge(key, 0.5)
            elif isinstance(value, (list, tuple)):
                # profile API 契约：values/goals/limitations 是偏好/目标清单 →
                # 知识域；**capabilities 是能力声明** → 逐项落声明能力
                # （_known_capabilities，promptSection 的"声明能力"段数据源），
                # 与实测画像（tool_memory 派生）分列，不再混进知识域。
                if key == "capabilities":
                    for item in value:
                        item = str(item).strip()
                        if item:
                            module.update_capability(item, 0.8)
                else:
                    joined = ", ".join(str(v) for v in value if str(v).strip())
                    if joined:
                        module.update_knowledge(key, 0.8)
        return True


    def selfModelPromptSection(self, usage_records=None) -> str:
        """自我模型 prompt 摘要段（委托 SelfModelModule.promptSection，读取面）。

        usage_records：tool_memory 的逐次使用记录（可选）——实测能力画像的
        唯一数据源，本层只透传不加工。
        """
        return self._ensure_self_model_module().promptSection(usage_records=usage_records)


    def assessTaskCapabilities(self, task: str, requirements: List[str]) -> Dict[str, Any]:
        """任务能力自评（委托 SelfModelModule.assess_task）。

        消费方：SkillNeedAnalyzer.analyze_and_acquire——任务需求分解出
        required_skills 后，把"该任务的能力覆盖度/置信度"落进自我模型。
        """
        return self._ensure_self_model_module().assess_task(task, requirements)


    def update_user_profile(self, **kwargs) -> bool:
        """更新用户画像（委托到 SelfModelModule，无独立用户画像模块时记录到知识领域）"""
        module = self._ensure_self_model_module()
        for key, value in kwargs.items():
            module.update_knowledge(f"user_{key}", 0.5)
        return True


    def get_user_profile(self) -> Dict[str, Any]:
        """获取用户画像（委托到 SelfModelModule.get_stats）"""
        module = self._ensure_self_model_module()
        return module.get_stats()


    def _ensure_meta_cognition_module(self):
        """懒加载 MetaCognitionModule（首次调用时初始化）"""
        if self._meta_cognition_module is None:
            from neurova.cognitive_layers.memory_layer.modules.meta_cognition_module import (
                CognitiveProcess,
                MetaCognitionModule,
            )

            self._meta_cognition_module = MetaCognitionModule(
                max_history=1000, agent_id=self._resolve_meta_agent_id()
            )
            self._meta_cognition_module.init()
            # 保存 CognitiveProcess 枚举供后续方法使用
            self._meta_cognition_process_cls = CognitiveProcess
            logger.info("MetaCognitionModule lazily initialized")
        return self._meta_cognition_module


    def _resolve_meta_agent_id(self) -> str:
        """解析本 manager 归属的 agent_id（台账归属用；取不到回退 default）。"""
        for attr in ("_agent_id", "agent_id"):
            value = getattr(self, attr, None)
            if value:
                return str(value)
        return "default"


    def meta_monitor(self) -> Dict[str, Any]:
        """元认知监控（委托到 MetaCognitionModule.record_event + get_stats）"""
        module = self._ensure_meta_cognition_module()
        Process = self._meta_cognition_process_cls
        module.record_event(Process.RETRIEVAL, "meta_monitor", duration_ms=0.0, success=True)
        return module.get_stats()


    def meta_reflect(self, **kwargs) -> Dict[str, Any]:
        """元认知反思（V3：保留模块事件委托 + 追加真分析）

        原"假反思"根因：只记录一条名为 meta_reflect 的事件，不做任何分析。
        现追加 SelfModelEngine（洞察编译器）真反思，教训与反思报告落台账。
        模块委托保留（委托契约测试锁定）；引擎故障降级为原事件返回。
        """
        module = self._ensure_meta_cognition_module()
        Process = self._meta_cognition_process_cls
        description = kwargs.get("description", "meta_reflect")
        event = module.record_event(Process.REASONING, description, duration_ms=0.0, success=True)
        result = event.to_dict()
        try:
            from neurova.cognitive_layers.meta_cognition_layer.self_model import get_self_model_engine

            report = get_self_model_engine(self._resolve_meta_agent_id()).reflect(
                trigger=description
            )
            result["reflection"] = report
        except Exception as e:
            logger.debug("真反思引擎调用跳过: %s", e)
        return result


    def meta_optimize(self) -> Dict[str, Any]:
        """元认知优化（委托到 MetaCognitionModule.record_event + get_stats）"""
        module = self._ensure_meta_cognition_module()
        Process = self._meta_cognition_process_cls
        module.record_event(Process.DECISION, "meta_optimize", duration_ms=0.0, success=True)
        return module.get_stats()


    def meta_evolve_skills(self, **kwargs) -> Dict[str, Any]:
        """元认知技能进化（委托到 MetaCognitionModule.record_event + get_stats）"""
        module = self._ensure_meta_cognition_module()
        Process = self._meta_cognition_process_cls
        module.record_event(Process.REASONING, "meta_evolve_skills", duration_ms=0.0, success=True)
        return module.get_stats()


    def meta_get_health_report(self) -> Dict[str, Any]:
        """获取健康报告（V3：模块统计 + 台账真数据合并）"""
        module = self._ensure_meta_cognition_module()
        report = module.get_stats()
        try:
            from neurova.cognitive_layers.meta_cognition_layer.ledger import get_meta_ledger

            agent_id = self._resolve_meta_agent_id()
            ledger = get_meta_ledger(agent_id)
            report["load_state"] = ledger.latest_state(agent_id)
            report["record_stats"] = ledger.record_stats(agent_id)
        except Exception as e:
            logger.debug("健康报告台账合并跳过: %s", e)
        return report


    def meta_get_reflection_report(self) -> List[Dict[str, Any]]:
        """获取反思报告（V3：台账反思时间线——真报告，非事件回声）"""
        try:
            from neurova.cognitive_layers.meta_cognition_layer.ledger import get_meta_ledger

            return get_meta_ledger(self._resolve_meta_agent_id()).reflection_history(
                self._resolve_meta_agent_id(), limit=10
            )
        except Exception as e:
            logger.debug("反思报告读台账跳过: %s", e)
            module = self._ensure_meta_cognition_module()
            events = module.get_recent_events(count=10)
            return [e.to_dict() for e in events]


    def meta_get_skill_stats(self) -> Dict[str, Any]:
        """获取技能统计（委托到 MetaCognitionModule.get_process_stats）"""
        module = self._ensure_meta_cognition_module()
        return module.get_process_stats()


    def meta_get_all_skills(self) -> List[Dict[str, Any]]:
        """获取所有技能（委托到 MetaCognitionModule.get_recent_events）"""
        module = self._ensure_meta_cognition_module()
        events = module.get_recent_events(count=50)
        return [e.to_dict() for e in events]


    def meta_match_skills(self, query: str) -> List[Dict[str, Any]]:
        """匹配技能（委托到 MetaCognitionModule，无技能匹配时返回空列表）"""
        module = self._ensure_meta_cognition_module()
        # 模块无直接技能匹配，返回最近事件作为近似
        events = module.get_recent_events(count=10)
        return [e.to_dict() for e in events if query.lower() in e.description.lower()]


    def meta_should_monitor(self) -> bool:
        """是否应该监控（V3：台账门控——距上次负荷快照超 5 分钟才需要）"""
        try:
            from neurova.cognitive_layers.meta_cognition_layer.ledger import get_meta_ledger

            agent_id = self._resolve_meta_agent_id()
            state = get_meta_ledger(agent_id).latest_state(agent_id)
            if state and state.get("created_at"):
                from neurova.cognitive_layers.meta_cognition_layer.ledger import _now_iso

                elapsed = (
                    datetime.datetime.now(datetime.timezone.utc)
                    - datetime.datetime.fromisoformat(state["created_at"])
                ).total_seconds()
                return elapsed >= 300
            return True
        except Exception:
            return True


    def meta_should_reflect(self) -> bool:
        """是否应该反思（V3：洞察编译器间隔门控）"""
        try:
            from neurova.cognitive_layers.meta_cognition_layer.self_model import get_self_model_engine

            return get_self_model_engine(self._resolve_meta_agent_id()).should_reflect()
        except Exception:
            return True


    def meta_should_optimize(self) -> bool:
        """是否应该优化（委托到 MetaCognitionModule，默认返回 True）"""
        self._ensure_meta_cognition_module()
        return True


    def meta_should_evolve_skills(self) -> bool:
        """是否应该进化技能（委托到 MetaCognitionModule，默认返回 True）"""
        self._ensure_meta_cognition_module()
        return True


    def _ensure_eki_module(self):
        """懒加载 EKIModule（首次调用时初始化）"""
        if self._eki_module is None:
            from neurova.cognitive_layers.memory_layer.modules.eki_module import EKIModule

            self._eki_module = EKIModule(ensemble_size=10, inflation_factor=1.01)
            self._eki_module.init()
            self._eki_enabled = True
            logger.info("EKIModule lazily initialized")
        return self._eki_module


    def eki_process_task(self, **kwargs) -> Dict[str, Any]:
        """处理任务并评估价值（委托到 EKIModule）"""
        module = self._ensure_eki_module()
        task_id = kwargs.get("task_id", "task_unknown")
        memory_id = kwargs.get("memory_id", task_id)
        observation = kwargs.get("observation", 0.5)

        # 初始化状态（如果尚未注册）
        module.initialize_state(
            memory_id=memory_id,
            importance=observation,
            access_count=kwargs.get("access_count", 0),
            age_hours=kwargs.get("age_hours", 0.0),
        )
        # 用观测更新状态
        module.update_with_observation(memory_id=memory_id, observation=observation)

        # 返回处理结果
        return {
            "task_id": task_id,
            "memory_id": memory_id,
            "importance": module.predict_importance(memory_id),
            "decay": module.predict_decay(memory_id, hours_ahead=24.0),
        }


    def eki_recommend_reinforcement(self, **kwargs) -> List[Dict[str, Any]]:
        """推荐强化动作（基于 EKIModule 重要性）"""
        module = self._ensure_eki_module()
        memory_ids = kwargs.get("memory_ids", [])
        results = []
        for mid in memory_ids:
            importance = module.predict_importance(mid)
            if importance >= 0.8:
                action = "consolidate"
            elif importance >= 0.6:
                action = "review"
            elif importance < 0.2:
                action = "discard"
            else:
                action = "none"
            results.append({"memory_id": mid, "importance": importance, "action": action})
        return results


    def eki_predict_decay(self, **kwargs) -> float:
        """预测记忆衰减（委托到 EKIModule.predict_decay）"""
        module = self._ensure_eki_module()
        memory_id = kwargs.get("memory_id", "")
        hours_ahead = kwargs.get("hours_ahead", 24.0)
        return module.predict_decay(memory_id=memory_id, hours_ahead=hours_ahead)


    def eki_get_memory_strength(self, **kwargs) -> float:
        """获取记忆强度（委托到 EKIModule.predict_importance）"""
        module = self._ensure_eki_module()
        memory_id = kwargs.get("memory_id", "")
        return module.predict_importance(memory_id=memory_id)


    def eki_get_statistics(self) -> Dict[str, Any]:
        """获取 EKI 统计（委托到 EKIModule.get_stats）"""
        module = self._ensure_eki_module()
        return module.get_stats()


    def eki_batch_update(self, **kwargs) -> Dict[str, float]:
        """批量更新（委托到 EKIModule.batch_update）"""
        module = self._ensure_eki_module()
        updates = kwargs.get("updates", [])
        return module.batch_update(updates=updates)


    def eki_update_memory_from_access(self, **kwargs) -> bool:
        """根据访问更新记忆（委托到 EKIModule.update_with_observation）"""
        module = self._ensure_eki_module()
        memory_id = kwargs.get("memory_id", "")
        observation = kwargs.get("observation", 0.5)
        # 如果记忆未注册，先初始化
        if module.get_memory_state(memory_id) is None:
            module.initialize_state(memory_id=memory_id, importance=observation)
        module.update_with_observation(memory_id=memory_id, observation=observation)
        return True


    def eki_set_enabled(self, enabled: bool) -> None:
        """启用/禁用 EKI 模块"""
        if enabled:
            self._ensure_eki_module()
            self._eki_enabled = True
        else:
            if self._eki_module is not None:
                self._eki_module.shutdown()
            self._eki_enabled = False


    def eki_get_enabled(self) -> bool:
        """获取 EKI 启用状态"""
        return self._eki_enabled


    def eki_configure(self, **kwargs) -> None:
        """配置 EKI 模块（重新初始化以应用新参数）"""
        ensemble_size = kwargs.get("ensemble_size", 10)
        inflation_factor = kwargs.get("inflation_factor", 1.01)
        # 关闭旧实例
        if self._eki_module is not None:
            self._eki_module.shutdown()
        # 创建新实例
        from neurova.cognitive_layers.memory_layer.modules.eki_module import EKIModule

        self._eki_module = EKIModule(ensemble_size=ensemble_size, inflation_factor=inflation_factor)
        self._eki_module.init()
        self._eki_enabled = True
        logger.info("EKIModule reconfigured: ensemble_size=%s, inflation_factor=%s", ensemble_size, inflation_factor)


    def _ensure_tkg_module(self):
        """懒加载 TKGModule（首次调用时初始化，并绑定本实例的 agent 域）"""
        if self._tkg_module is None:
            from neurova.cognitive_layers.memory_layer.modules.tkg_module import TKGModule

            self._tkg_module = TKGModule(time_window_hours=24.0, factStore=self._factStore)
            self._tkg_module.init()
            self._tkg_module.bindAgent(self._agent_id)
            logger.info("TKGModule lazily initialized")
        return self._tkg_module


    def attachFactStore(self, store: Any) -> None:
        """注入底座事实库（测试/隔离装配用；不注入则用生产单例）。"""
        self._factStore = store
        if self._tkg_module is not None:
            self._tkg_module._factStore = store


    @classmethod
    def _tkgField(cls, kwargs: Dict[str, Any], field: str) -> str:
        """把入参归一成权威字段名下的一个非空字符串；取不到就是空。"""
        for name in cls._TKG_FIELD_ALIASES[field]:
            value = kwargs.get(name)
            if value is None:
                continue
            text = str(value).strip()
            if text:
                return text
        return ""


    def tkg_add_fact(self, **kwargs) -> str:
        """添加时序事实（委托到 TKGModule.add_fact）。

        缺必填项**当场报错**：静默兜底写空行的代价是"调用方以为写进去了"，
        而库里多一条谁也读不出来的空事实。
        """
        module = self._ensure_tkg_module()
        subject = self._tkgField(kwargs, "subject")
        predicate = self._tkgField(kwargs, "predicate")
        obj = self._tkgField(kwargs, "obj")
        for name, value in (("subject", subject), ("predicate", predicate), ("obj", obj)):
            if not value:
                raise ValueError(
                    "时序事实缺必填字段 %s（接受 subject/entity、predicate/relation/attribute、"
                    "obj/object/value 三种写法）" % name)
        return module.add_fact(
            subject=subject,
            predicate=predicate,
            obj=obj,
            confidence=kwargs.get("confidence"),
            valid_from=kwargs.get("valid_from"),
            valid_until=kwargs.get("valid_until"),
            agentId=kwargs.get("agent_id") or self._agent_id,
            mediumRef=str(kwargs.get("source") or ""),
            statementText=str(kwargs.get("statement_text") or ""),
            subjectExternalKey=str(
                kwargs.get("subjectExternalKey")
                or kwargs.get("subject_external_key")
                or ""
            ),
        )


    def _tkgQuery(self, kwargs: Dict[str, Any], *, defaultLimit: int,
                  timeFrom: Any = None, timeUntil: Any = None) -> List[Dict[str, Any]]:
        """四个查询动词共用的一次转发：入参归一只有这一处，避免各改各的。"""
        return self._ensure_tkg_module().query_facts(
            subject=self._tkgField(kwargs, "subject"),
            predicate=self._tkgField(kwargs, "predicate"),
            obj=self._tkgField(kwargs, "obj"),
            time_from=timeFrom,
            time_until=timeUntil,
            limit=kwargs.get("limit", defaultLimit),
        )


    def tkg_query(self, **kwargs) -> List[Dict[str, Any]]:
        """按时序事实查询（`POST /memory/tkg/query` 的落点）。

        这条动词此前**不存在**：端点调 `manager.tkg_query(...)` 直接 AttributeError
        被吞成 500（审计 §5.1 同类病灶）。入参形状与端点契约一致：
        entity / relation / start_time / end_time / limit。
        """
        return self._tkgQuery(kwargs, defaultLimit=10,
                              timeFrom=kwargs.get("start_time") or kwargs.get("time_from"),
                              timeUntil=kwargs.get("end_time") or kwargs.get("time_until"))


    def tkg_query_current(self, **kwargs) -> List[Dict[str, Any]]:
        """查询当前事实（委托到 TKGModule.query_facts）"""
        return self._tkgQuery(kwargs, defaultLimit=10)


    def tkg_query_at_time(self, **kwargs) -> List[Dict[str, Any]]:
        """按时间查询事实（委托到 TKGModule.query_facts）"""
        return self._tkgQuery(kwargs, defaultLimit=10,
                              timeFrom=kwargs.get("time_from"),
                              timeUntil=kwargs.get("time_until"))


    def tkg_get_history(self, **kwargs) -> List[Dict[str, Any]]:
        """获取历史事实（委托到 TKGModule.query_facts）"""
        return self._tkgQuery(kwargs, defaultLimit=50)


    def tkg_detect_conflicts(self, **kwargs) -> List[Dict[str, Any]]:
        """检测冲突（委托到 TKGModule.detect_conflicts）"""
        return self._ensure_tkg_module().detect_conflicts(
            subject=self._tkgField(kwargs, "subject"),
            predicate=self._tkgField(kwargs, "predicate"),
            obj=self._tkgField(kwargs, "obj"),
        )


    def tkg_get_stats(self) -> Dict[str, Any]:
        """获取 TKG 统计（委托到 TKGModule.get_stats）"""
        module = self._ensure_tkg_module()
        return module.get_stats()


    def _ensure_working_memory_module(self):
        """懒加载 WorkingMemoryModule（首次调用时初始化）"""
        if self._working_memory_module is None:
            from neurova.cognitive_layers.memory_layer.modules.working_memory_module import WorkingMemoryModule

            self._working_memory_module = WorkingMemoryModule(capacity=7, decay_time=300.0)
            self._working_memory_module.init()
            logger.info("WorkingMemoryModule lazily initialized")
        return self._working_memory_module


    def wm_add_turn(self, **kwargs) -> None:
        """添加对话轮次到工作记忆（委托到 WorkingMemoryModule.add）"""
        module = self._ensure_working_memory_module()
        turn_id = kwargs.get("turn_id", f"turn_{kwargs.get('role', 'unknown')}_{int(__import__('time').time() * 1000)}")
        content = kwargs.get("content", "")
        module.add(item_id=turn_id, content=content, priority=kwargs.get("priority", 1), metadata=kwargs.get("metadata"))


    def wm_get_context(self, **kwargs) -> List[Dict[str, Any]]:
        """获取工作记忆上下文（委托到 WorkingMemoryModule.get_all）"""
        module = self._ensure_working_memory_module()
        return module.get_all()


    def wm_compress_turn(self, **kwargs) -> None:
        """压缩对话轮次（委托到 WorkingMemoryModule，无压缩方法时为 no-op）"""
        module = self._ensure_working_memory_module()
        # 模块无直接压缩方法，通过获取最近条目触发访问更新
        module.get_recent(count=5)


    def wm_cache_plan(self, **kwargs) -> None:
        """缓存计划到工作记忆（委托到 WorkingMemoryModule.add）"""
        module = self._ensure_working_memory_module()
        plan_id = kwargs.get("plan_id", f"plan_{int(__import__('time').time() * 1000)}")
        plan = kwargs.get("plan", {})
        module.add(item_id=plan_id, content=plan, priority=kwargs.get("priority", 2))


    def wm_retrieve_plan(self, **kwargs) -> Optional[Dict[str, Any]]:
        """从工作记忆检索计划（委托到 WorkingMemoryModule.get）"""
        module = self._ensure_working_memory_module()
        plan_id = kwargs.get("plan_id", "")
        return module.get(item_id=plan_id)


    def wm_record_plan_result(self, **kwargs) -> None:
        """记录计划结果到工作记忆（委托到 WorkingMemoryModule.add）"""
        module = self._ensure_working_memory_module()
        result_id = kwargs.get("plan_id", f"result_{int(__import__('time').time() * 1000)}")
        result = {"success": kwargs.get("success", True), "result": kwargs.get("result")}
        module.add(item_id=result_id, content=result, priority=1)


    def wm_get_stats(self) -> Dict[str, Any]:
        """获取工作记忆统计（委托到 WorkingMemoryModule.get_stats）"""
        module = self._ensure_working_memory_module()
        return module.get_stats()


    def wm_clear(self) -> None:
        """清空工作记忆（委托到 WorkingMemoryModule.clear）"""
        module = self._ensure_working_memory_module()
        module.clear()


    def _ensure_self_manager_module(self):
        """懒加载 SelfManagerModule（首次调用时初始化）"""
        if self._self_manager_module is None:
            from neurova.cognitive_layers.memory_layer.modules.self_manager_module import SelfManagerModule

            self._self_manager_module = SelfManagerModule(agent_id=self._agent_id)
            self._self_manager_module.init()
            logger.info("SelfManagerModule lazily initialized")
        return self._self_manager_module


    def self_get_commands(self) -> List[Dict[str, Any]]:
        """获取命令列表（委托到 SelfManagerModule.self_model.capabilities）"""
        module = self._ensure_self_manager_module()
        return [{"name": cap, "type": "capability"} for cap in module.self_model.capabilities]


    def self_add_command(self, **kwargs) -> str:
        """添加命令（委托到 SelfManagerModule.add_capability）"""
        module = self._ensure_self_manager_module()
        name = kwargs.get("name", kwargs.get("command", "unknown"))
        module.add_capability(name)
        return name


    def self_update_command(self, **kwargs) -> bool:
        """更新命令（委托到 SelfManagerModule.remove_capability + add_capability）"""
        module = self._ensure_self_manager_module()
        name = kwargs.get("name", kwargs.get("command", ""))
        if name:
            module.remove_capability(name)
            module.add_capability(name)
        return True


    def self_delete_command(self, **kwargs) -> bool:
        """删除命令（委托到 SelfManagerModule.remove_capability）"""
        module = self._ensure_self_manager_module()
        name = kwargs.get("name", kwargs.get("command", ""))
        return module.remove_capability(name)


    def self_get_heart_beat_tasks(self) -> List[Dict[str, Any]]:
        """获取心跳任务（委托到 SelfManagerModule.self_model.goals）"""
        module = self._ensure_self_manager_module()
        return [{"name": goal, "type": "goal"} for goal in module.self_model.goals]


    def self_get_due_tasks(self) -> List[Dict[str, Any]]:
        """获取到期任务（委托到 SelfManagerModule，无调度时返回空列表）"""
        module = self._ensure_self_manager_module()
        # 模块无任务调度，返回空列表
        return []


    def self_add_heart_beat_task(self, **kwargs) -> str:
        """添加心跳任务（委托到 SelfManagerModule.set_goal）"""
        module = self._ensure_self_manager_module()
        name = kwargs.get("name", kwargs.get("task", "unknown"))
        module.set_goal(name)
        return name


    def self_update_heart_beat_task(self, **kwargs) -> bool:
        """更新心跳任务（委托到 SelfManagerModule.remove_goal + set_goal）"""
        module = self._ensure_self_manager_module()
        name = kwargs.get("name", kwargs.get("task", ""))
        if name:
            module.remove_goal(name)
            module.set_goal(name)
        return True


    def self_record_task_run(self, **kwargs) -> bool:
        """记录任务运行（委托到 SelfManagerModule.record_efficacy）"""
        module = self._ensure_self_manager_module()
        task = kwargs.get("name", kwargs.get("task", "unknown"))
        success = kwargs.get("success", True)
        confidence_before = kwargs.get("confidence_before", 0.5)
        confidence_after = kwargs.get("confidence_after", 0.7 if success else 0.3)
        module.record_efficacy(task, success, confidence_before, confidence_after)
        return True


    def self_delete_heart_beat_task(self, **kwargs) -> bool:
        """删除心跳任务（委托到 SelfManagerModule.remove_goal）"""
        module = self._ensure_self_manager_module()
        name = kwargs.get("name", kwargs.get("task", ""))
        return module.remove_goal(name)


    def self_get_system_prompt_context(self) -> str:
        """获取系统提示上下文（委托到 SelfManagerModule.get_stats 构建文本）"""
        module = self._ensure_self_manager_module()
        stats = module.get_stats()
        parts = [f"Agent: {stats.get('agent_id', 'default')}"]
        if stats.get("capabilities_count", 0) > 0:
            parts.append(f"Capabilities: {stats['capabilities_count']}")
        if stats.get("goals_count", 0) > 0:
            parts.append(f"Goals: {stats['goals_count']}")
        parts.append(f"Confidence: {stats.get('confidence', 0.5):.2f}")
        return "; ".join(parts)


    def self_get_status(self) -> Dict[str, Any]:
        """获取状态（委托到 SelfManagerModule.get_stats）"""
        module = self._ensure_self_manager_module()
        return module.get_stats()


    def _ensure_auto_context_module(self):
        """懒加载 AutoContextModule（首次调用时初始化）"""
        if self._auto_context_module is None:
            from neurova.cognitive_layers.memory_layer.modules.auto_context_module import AutoContextModule

            self._auto_context_module = AutoContextModule(max_context_length=4000, compression_threshold=0.8)
            self._auto_context_module.init()
            logger.info("AutoContextModule lazily initialized")
        return self._auto_context_module


    def start_auto_update(self, interval: float = 300.0) -> None:
        """启动自动更新（委托到 AutoContextModule.init）"""
        module = self._ensure_auto_context_module()
        # 模块无后台调度，初始化即视为启动
        logger.info("AutoContextModule started with interval=%s", interval)


    def stop_auto_update(self) -> None:
        """停止自动更新（委托到 AutoContextModule.shutdown）"""
        module = self._ensure_auto_context_module()
        module.shutdown()
        logger.info("AutoContextModule stopped")

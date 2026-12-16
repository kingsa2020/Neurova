# -*- coding: utf-8 -*-
"""ToolExecutor 治理、审批与运行权限门辅助层。"""
import asyncio
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.tool_layers.tool_unsupported import toolUnsupportedResult


logger = get_logger("neurova.tool_executor")

__all__ = ["ToolGovernanceMixin"]


class ToolGovernanceMixin:

    # P0-03/P0-12：会话式 shell 的 stdin 也必须按命令语义裁决；SANDBOX 不豁免宿主常驻进程。
    _SESSION_SHELL_TOOLS = frozenset({"exec_command", "write_stdin"})


    def _sessionCommandParams(self, tool_name: str, params: Dict) -> Dict:
        """stdin 与初始命令共用治理投影；不在执行器另造认键口径。"""
        if tool_name != "write_stdin":
            return params
        from neurova.security.tool_guard import commandParamsForTool

        return commandParamsForTool(tool_name, params)


    def _metacog_gate_check(self, tool_name: str) -> Optional[Dict[str, Any]]:
        """V3 调控门：查询该工具是否命中活跃 avoid_tool 教训。

        开关优先级与 Step9.96 成本门控同口径：env 显式设 0 强制关 > env 显式设 1 >
        治理设置 metacog_gate_enabled > 内置默认关。收口原因：裸 env 开关在生产无写入
        方，硬拦截臂恒关。返回教训 metadata（含 text/recommendation/evidence），无教训
        或门关时返回 None。故障一律放行（fail-open）——调控建议不得阻断主链路。
        """
        import os as _os

        _gate_env = _os.environ.get("NEUROVA_METACOG_GATE")
        if _gate_env == "0":
            return None
        if _gate_env != "1":
            try:
                from neurova.security.governance_settings import (
                    load_governance_settings,
                )

                if not load_governance_settings().get("metacog_gate_enabled"):
                    return None
            except Exception:  # noqa: BLE001 - 设置不可用维持默认关
                logger.debug("治理设置读取失败，调控门维持默认关", exc_info=True)
                return None
        try:
            from neurova.cognitive_layers.meta_cognition_layer.self_model import get_self_model_engine

            _user_id, _agent_id = self._agent_identity()
            advisory = get_self_model_engine(str(_agent_id or "default")).check_tool_advisory(tool_name)
            if advisory:
                logger.info("🚦 元认知调控门命中: %s → %s", tool_name, advisory.get("finding", ""))
            return advisory
        except Exception:
            logger.debug("调控门查询失败，放行", exc_info=True)
            return None


    def _agent_identity(self) -> tuple:
        """解析执行身份 (user_id, agent_id)

        P2 修复: user_id/agent_id 位于 agent.config 上，Agent 实例本身没有这两个属性。
        原实现 getattr(self._agent, "user_id"/"agent_id") 恒为 None/""，
        导致 ToolEngine 安全防护、治理裁决、审批请求、审计日志全部丢失用户身份。

        三层隔离贯通（§6-163）：请求级登录用户走唯一身份通道——真实 Agent 经
        `current_user_id` property（turn_state.current_user_id 直读转发）；
        `_current_user_id` 私有形参是**显式身份位**（测试替身与显式写入方设置）。
        私有位必须先读：反序会让测试替身的 MagicMock auto-attr 真值影子遮蔽
        显式身份（test_camofox_isolation 两测试的根因，B5 契约锁定该顺序）。
        """
        agent = self._agent
        # B5 契约（test_tool_executor_identity_contract 锁定）：私有显式位优先于
        # public 别名——审计 P2-22 曾按"恒 None 死读层"删去过，被本契约打回
        # （测试替身显式设置该位，删读即破坏替身身份注入）。
        request_user = getattr(agent, "_current_user_id", None) or getattr(agent, "current_user_id", None)
        config = getattr(agent, "config", None)
        user_id = (
            request_user
            or getattr(agent, "user_id", None)
            or getattr(config, "user_id", None)
            or "default"
        )
        agent_id = getattr(agent, "agent_id", None) or getattr(config, "agent_id", None)
        return user_id, agent_id


    def _callerDepartment(self, user_id: str) -> Optional[Dict[str, Any]]:
        """说话人部门作用域（specs/2026-11-07 批 C）：user_id → username → 部门解析。

        群成员关系按 username 记账，技能注入点只有 user_id——这里补一次
        id→username 查表；任一步失败返回 None（技能回落既有缺省语义，不猜部门）。
        """
        try:
            uid = str(user_id or "").strip()
            if not uid or uid == "default":
                return None
            from neurova.auth.user_model import UserModel

            row = UserModel().get_user_by_id(int(uid))
            username = ""
            if row is not None:
                username = str(getattr(row, "username", "") or "")
                if not username and isinstance(row, dict):
                    username = str(row.get("username") or "")
            if not username:
                return None
            from neurova.auth.user_group_model import resolveUserDepartment

            return resolveUserDepartment(username)
        except Exception as e:  # noqa: BLE001 - 部门解析失败回落缺省语义
            logger.debug("caller department resolve failed for %s: %s", user_id, e)
            return None


    @staticmethod
    def _check_skill_declaration(tool_name: str, permissions) -> Optional[Dict]:
        """P0-4：按技能权限声明仲裁工具调用（声明面入口）。

        - permissions 为 None（技能无声明）→ None 放行（存量语义，
          内容治理预检仍兜底）
        - 有声明且工具未授权 → DENY 形态 dict（fail-closed 有依据）
        """
        from neurova.skills.permissions import check_tool_permission

        denial = check_tool_permission(permissions, tool_name)
        if denial is None:
            return None
        return {
            "success": False,
            "error": f"被技能权限声明拦截: {denial}",
            "governance": {
                "decision": "deny",
                "source": "skill_permissions",
                "reasons": [denial],
            },
        }


    async def _governance_precheck(self, tool_name: str, params: Dict) -> Optional[Dict]:
        """执行前统一治理预检（方案 P0-1.5 集成点，async：SANDBOX 的 Docker
        后端为异步执行）。

        覆盖所有执行路径（ToolEngine/builtin/skill/router），做四级裁决：
        allow / deny / ask / sandbox。常驻 shell 的 stdin 与初始命令共用命令语义，
        session_id 仅定位会话，不参与授权或豁免。

        P0-2（评测 M3/M4）：
        - MCP 工具（mcp.* 命名空间）走 scan_all 全参数扫描——参数键名不再
          决定是否被裁决
        - 治理不可用分级 fail-closed：MCP/未知来源 deny + 审计，内置白名单
          放行（治理是可选增强，不因治理故障瘫痪基础能力）

        Returns:
            None: 放行（无可裁决内容，或裁决为 ALLOW，或内置工具+治理故障）。
            Dict: DENY/SANDBOX/ASK/治理故障的替代结果，调用方应直接返回。
        """
        is_mcp = tool_name.startswith("mcp.")
        is_builtin = tool_name in self._builtin_dispatch
        governance_params = self._sessionCommandParams(tool_name, params)

        # P0-4：技能声明仲裁——skill 执行作用域内的工具调用按 manifest
        # 声明裁决（fail-closed 有依据，先于内容裁决；无声明恒放行）
        try:
            from neurova.skills.permissions import current_skill_permissions

            _decl_verdict = self._check_skill_declaration(
                tool_name, current_skill_permissions()
            )
        except Exception as e:
            logger.warning("技能声明仲裁异常 %s（fail-closed 拦截）: %s", tool_name, e)
            _decl_verdict = {"success": False, "error": f"技能权限声明仲裁异常: {e}"}
        if _decl_verdict is not None:
            self._audit_governance(
                tool_name,
                _decl_verdict.get("governance", {"decision": "deny"}),
                params,
            )
            return _decl_verdict

        try:
            from neurova.security.command_authority import resolveCommandAuthority
            from neurova.security.governance import GovernanceDecision

            # 批 H1：治理预检改走指挥资格组合点（判定单源＋台账行）。渠道门在
            # 本上下文无事实，记 n-a——它的裁决在渠道路由准入已做出；SANDBOX
            # 等 verdict 语义经 decision.raw 原样透传，下方分支不变。
            decision = resolveCommandAuthority(
                userId=self._agent_identity()[0], toolName=tool_name,
                params=governance_params, scanAll=is_mcp,
            )
            verdict = decision.raw
        except Exception as e:
            logger.warning("治理预检不可用 %s（fail-%s）: %s",
                           tool_name, "open/builtin" if is_builtin else "closed", e)
            return self._governance_fail_closed(tool_name, is_mcp, is_builtin, f"治理评估异常: {e}")

        if verdict is None:
            # 无可裁决内容（如 memory_search / screenshot 等），直接放行
            return None
        # P1-4：权限模式语义化——把生效模式落到裁决上（只收敛：yolo 放 ASK、
        # edit 放文件编辑 ASK、plan 收非只读 ALLOW；DENY/SANDBOX 恒不动），
        # 并把生效模式钉进任务上下文（供治理侧 guarded 语法门与子代理继承读取）。
        # 审计记录的是**生效后**的裁决。
        try:
            from neurova.security.permission_mode import (
                resolveEffectivePermissionMode,
                setActivePermissionMode,
            )

            setActivePermissionMode(resolveEffectivePermissionMode(self._agent))
            verdict = self._applyPermissionMode(tool_name, verdict)
        except Exception as e:  # noqa: BLE001 - 模式面故障不改变既有裁决语义
            logger.warning("权限模式应用异常 %s（按未应用处理）: %s", tool_name, e)
        self._audit_governance(tool_name, verdict.to_dict(), governance_params)

        if verdict.decision == GovernanceDecision.DENY:
            logger.warning("治理拦截工具 %s: %s", tool_name, "; ".join(verdict.reasons))
            return {
                "success": False,
                "error": "被治理策略拦截: " + "; ".join(verdict.reasons),
                "governance": verdict.to_dict(),
            }

        if verdict.decision == GovernanceDecision.SANDBOX:
            if tool_name in self._SESSION_SHELL_TOOLS:
                logger.warning("常驻 shell 命中隔离裁决，拒绝降级到宿主进程: %s", tool_name)
                return {
                    "success": False,
                    "error": "常驻 shell 必须运行在隔离包装器内；当前隔离后端不支持持久会话，已拒绝宿主执行",
                    "code": "persistent_shell_sandbox_unsupported",
                    "governance": verdict.to_dict(),
                }
            if is_mcp:
                # MCP 调用（远端协议/子进程）没有命令行沙箱语义——JSON 参数
                # 落沙箱执行无意义，按阻断处理（fail-closed 语义一致）
                logger.warning("MCP 工具 %s 命中沙箱策略但无沙箱执行语义，已阻止", tool_name)
                return {
                    "success": False,
                    "error": "该 MCP 调用命中沙箱策略，已阻止执行: " + "; ".join(verdict.reasons),
                    "governance": verdict.to_dict(),
                }
            from neurova.security.governance import extract_adjudicable_params

            # 文件类没有沙箱后端——上一行那句报错由本行取到的路径值说清楚，
            # 不靠一个只在此处占位的变量名（它曾被改名 `_pathValues` 后漏改下游，pyflakes 红）。
            command, pathValues = extract_adjudicable_params(tool_name, params, scan_all=False)
            if command:
                from neurova.sandbox.exec_sandbox import execute_in_sandbox_async

                # 异步入口：auto 模式下需要隔离且 Docker 可用时走容器（跨平台真隔离），
                # 否则回退平台后端（Windows AppContainer 为占位）
                sandbox_result = await execute_in_sandbox_async(command, severity=verdict.severity)
                sandbox_result["governance"] = verdict.to_dict()
                # P1-4：沙箱内失败先归因——命中沙箱拦截
                # 则创建升级审批请求，批准后经既有 approve 重放链
                # （skip_governance）在沙箱外重跑；归因不命中保持原样
                if not sandbox_result.get("success"):
                    try:
                        from neurova.sandbox.exec_sandbox import attribution_sandbox_denial

                        _denial = attribution_sandbox_denial(sandbox_result)
                    except Exception:  # noqa: BLE001 - 归因失败不改变原语义
                        _denial = None
                    if _denial:
                        _escalation_id = self._create_sandbox_escalation_request(
                            tool_name, params, _denial
                        )
                        if _escalation_id:
                            sandbox_result.update(
                                {
                                    "pending_approval": True,
                                    "approval_id": _escalation_id,
                                    "sandbox_denial": _denial,
                                    "error": (
                                        "沙箱内执行失败，疑似沙箱拦截"
                                        f"（{_denial.get('reason', 'unknown')}）："
                                        f"{_denial.get('snippet', '')[:200]}；"
                                        "已创建升级审批，批准后将在沙箱外重跑"
                                    ),
                                }
                            )
                return sandbox_result
            # 文件类操作暂无文件系统沙箱后端：降级为阻止并说明原因。
            # 审计面要点名**哪一条路径**被拦：`pathValues` 是治理预检同一份取数口交出来的
            # `(键名, 值)` 清单（教义第 6 条），多值时逐条带上键名，无值时不写占位。
            logger.warning(
                "文件操作命中沙箱策略但无文件沙箱后端，已阻止: %s",
                "; ".join(f"{key}={value}" for key, value in pathValues) or "(无路径参数)",
            )
            # 拒绝语得点名**被拦的那条路径**：裁决结果自己带出来的 `path_values`，
            # 不去 reasons 里抠散文（抠法一换工具就哑，§6-284 的出口断点）。
            return {
                "success": False,
                "error": "该文件位置受保护，已阻止访问: " + "; ".join(
                    [value for _name, value in verdict.path_values] or verdict.reasons),
                "governance": verdict.to_dict(),
            }

        if verdict.decision == GovernanceDecision.ASK:
            return await self._awaitApprovalVerdict(tool_name, params, verdict)

        return None  # ALLOW 放行


    async def _awaitApprovalVerdict(self, tool_name: str, params: Dict, verdict) -> Optional[Dict]:
        """ASK 的裁决通路：有界阻塞等人工裁决，醒来后由**本调用**在完整管线里执行。

        返回 None 表示放行（调用方继续走真执行）；返回 dict 表示终态回给模型。

        三种终态必须分得开，且都不许伪装成"工具失败"：
        - **批准** → None，工具在咽喉里执行，钩子/超时/审计/大输出折叠一条不少；
          不在批准端点重放（那里没有这条链），见 `approval_relay.hasApprovalWaiter`。
        - **拒绝 / 过期** → `approval_denied`，模型据此知道"人不同意"，而不是以为工具坏了。
        - **等待超时** → `approval_timeout` 并**让出**：本次不执行，但审批单留着，
          人工稍后仍可批准，那时由带外重放投递结果（B 片）。

        三种形态都带 `governance` 键，于是 `is_policy_denial` 天然认得它们是
        "决策"而非"后端故障"——不会被记进工具失败统计、也不会把该工具的结构身份
        经 `creation_governance` 的 MIN(success) 永久钉死。

        等待预算为 0、或无运行中的事件循环（CLI/带外路径）时，退回改造前的
        "pending 当结果"语义——这是灰度与回退入口，不是第二条判据。
        """
        # P2-10：PermissionRequest 钩子（默认关，NEUROVA_PERMISSION_REQUEST_HOOKS=1
        # 开）——审批单创建前触发；钩子只能 deny（不代人工批准）。
        # block → 不建审批单，工具直接拒（诚实 deny 形态）。
        try:
            from neurova.core.hooks_engine import runPermissionRequestHooks

            _prOutcomes = await asyncio.to_thread(
                runPermissionRequestHooks,
                {
                    "tool_name": tool_name,
                    "params": params,
                    "session_id": self._approvalRoutingAddress().get("session_id"),
                },
            )
            _prBlocked = [o for o in _prOutcomes if o.get("blocked")]
            if _prBlocked:
                _prReasons = [o.get("reason") or "blocked" for o in _prBlocked]
                logger.info("PermissionRequest 钩子拒绝 %s: %s", tool_name, "; ".join(_prReasons))
                return {
                    "success": False,
                    "error": "操作被 PermissionRequest 钩子拒绝: " + "; ".join(_prReasons),
                    "governance": {
                        "decision": "deny",
                        "reasons": _prReasons,
                        "severity": "none",
                        "finding_count": 0,
                    },
                }
        except Exception as pr_err:
            logger.debug("PermissionRequest 钩子跳过: %s", pr_err)

        # P1-2a：执行入参指纹尾（审批卡展示用）——与审批单 metadata 里的
        # 完整指纹同源同值，前端据此核验「批准对象=执行对象」。
        from neurova.security.tool_metadata import executionFingerprint

        fingerprintTail = executionFingerprint(tool_name, params)[:12]
        approval_id = self._create_approval_request(tool_name, params, verdict)

        def _pendingShape(extra: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "success": False,
                "approval_id": approval_id,
                "tool_name": tool_name,
                "params": params,
                "fingerprint_tail": fingerprintTail,
                "error": "操作待用户确认: " + "; ".join(verdict.reasons),
                "governance": verdict.to_dict(),
                **extra,
            }

        if not approval_id:
            # 审批系统故障：ASK 降级为直接拒绝（保持既有语义），不阻塞
            return _pendingShape({"pending_approval": True})

        from neurova.security.governance_settings import (
            APPROVAL_WAIT_BOUNDS,
            resolve_seconds,
        )

        budget = resolve_seconds("approval_wait_seconds", "NEUROVA_APPROVAL_WAIT_SECONDS",
                                 APPROVAL_WAIT_BOUNDS)
        if budget <= 0:
            return _pendingShape({"pending_approval": True})

        from neurova.security.approval_relay import (
            registerApprovalWaiter,
            unregisterApprovalWaiter,
        )

        waiter = registerApprovalWaiter(approval_id)
        if waiter is None:
            return _pendingShape({"pending_approval": True})

        try:
            status = await asyncio.wait_for(waiter, timeout=budget)
        except asyncio.TimeoutError:
            # 必须注销：`hasApprovalWaiter` 是批准端点决定"要不要重放"的唯一依据，
            # 留着陈旧登记会让人工稍后批准时两边都不执行——比不阻塞更糟的静默丢单。
            unregisterApprovalWaiter(approval_id, waiter)
            logger.info("审批等待超时（%ss），让出并保持审批单: %s", budget, approval_id)
            return _pendingShape({
                "approval_timeout": True,
                "waited_seconds": budget,
                "error": f"操作等待人工确认超过 {budget:.0f}s，已暂缓；"
                         "审批单仍在待处理列表，获准后将执行并回报结果",
            })
        except asyncio.CancelledError:
            # 用户中断本轮：同上，登记必须注销，否则批准端点误判"有人在等"而跳过重放
            unregisterApprovalWaiter(approval_id, waiter)
            raise
        else:
            unregisterApprovalWaiter(approval_id, waiter)

        if status == "approved":
            logger.info("审批 %s 已获准，由本调用在完整管线内执行: %s", approval_id, tool_name)
            # U4：批准唤醒后、真执行前——最后一刻授权复验。
            # （审批创建到唤醒之间入参可能已被篡改；不一致 → 转回审批队列。）
            recheck = await self._final_dispatch_recheck(tool_name, params, approval_id=approval_id)
            if recheck is not None:
                return recheck
            return None

        logger.info("审批 %s 终态为 %s，回结构化裁决: %s", approval_id, status, tool_name)
        result = _pendingShape({
            "approval_denied": True,
            "approval_status": status,
            "error": f"操作未获批准（{status}）：" + "; ".join(verdict.reasons),
        })
        from neurova.security.approval_manager import get_approval_manager

        manager = get_approval_manager()
        if manager.get_execution_consumer(approval_id) == "endpoint":
            manager._record_execution_result(approval_id, "endpoint", result)
        return result


    #: U4 复验覆盖面：文件写类（路径必须仍在会话工作根内）
    _FINAL_RECHECK_FILE_TOOLS = frozenset({"file_write", "file_create", "file_edit", "file_delete"})

    _FINAL_RECHECK_FILE_TOOLS = frozenset({"file_write", "file_create", "file_edit", "file_delete"})
    #: U4 复验覆盖面：exec 类（命令首段仍须过 command_segments 白名单）
    _FINAL_RECHECK_EXEC_TOOLS = frozenset({"exec_command", "computer_shell"})

    _FINAL_RECHECK_EXEC_TOOLS = frozenset({"exec_command", "computer_shell"})
    #: U4 复验覆盖面：ssh 类（目标 host 在凭据桶已有条目）
    _FINAL_RECHECK_SSH_TOOLS = frozenset({"computer_ssh_exec"})


    async def _dynamicInterventionCheck(self, tool_name: str, params: Dict) -> Optional[Dict]:
        """U6：治理预检后查动态干预注册表；命中 → 审计 + 转审批链。

        复用 `_awaitApprovalVerdict` 的完整裁决通路（待审批/阻塞等待/带外重放），
        批准才执行；审计走 `_audit_governance`（decision=ask，source 可溯）。
        """
        from neurova.security.dynamic_interventions import evaluateDynamicInterventions

        user_id, agent_id = self._agent_identity()
        ctx: Dict[str, Any] = {"agent_id": agent_id or "", "user_id": user_id or ""}
        try:
            hits = evaluateDynamicInterventions(tool_name, params, ctx)
        except Exception as e:  # noqa: BLE001 - 注册表故障不阻断执行（评估口自兜底）
            logger.warning("动态干预评估故障（放行）: %s", e)
            return None
        if not hits:
            return None
        reasons = [f"[{h['rule']}/{h['level']}] {h['reason']}" for h in hits]
        logger.info("动态干预命中 %s: %s", tool_name, "; ".join(reasons))
        from neurova.security.governance import GovernanceDecision, GovernanceResult

        verdict = GovernanceResult(decision=GovernanceDecision.ASK, reasons=reasons)
        self._audit_governance(tool_name, {
            "decision": "ask",
            "reasons": reasons,
            "severity": "medium",
            "finding_count": len(hits),
            "source": "dynamic_intervention",
            "rules": [h["rule"] for h in hits],
        }, params)
        return await self._awaitApprovalVerdict(tool_name, params, verdict)


    async def _final_dispatch_recheck(self, tool_name: str, params: Dict,
                                      approval_id: Optional[str] = None) -> Optional[Dict]:
        """U4：审批通过后、真正执行前的最后一刻授权复验。

        对 ssh / exec / 文件写类复验：
        - 当前执行入参指纹必须对上**已批准**的同一对象（防审批后篡改参数）；
        - ssh：目标 host 在凭据桶已有条目（或即批准对象本身的 host——
          首连主机的凭据卡在执行期补填，不得因复验被卡死）；
        - exec：命令首段仍过 command_segments 白名单（或即批准对象本身的命令）；
        - 文件写：路径仍在会话工作根内（或即批准对象本身的路径）。
        不一致 → 审计 + 新建审批单（转回审批队列），返回待审批形态，不执行。

        Returns:
            None: 复验通过（或该工具不在复验面），调用方继续执行。
            Dict: 待审批形态，调用方直接返回（不执行）。
        """
        if not (tool_name in self._FINAL_RECHECK_FILE_TOOLS
                or tool_name in self._FINAL_RECHECK_EXEC_TOOLS
                or tool_name in self._FINAL_RECHECK_SSH_TOOLS):
            return None
        from neurova.security.tool_metadata import executionFingerprint

        fingerprint = executionFingerprint(tool_name, params)
        approvedParams: Optional[Dict[str, Any]] = None
        verified = False
        if approval_id:
            am = self._get_approval_manager()
            record = am.get_request(approval_id)
            if record is not None:
                verified = True
                metadata = getattr(record, "metadata", {}) or {}
                approvedParams = metadata.get("params") or {}
                stored = str(metadata.get("execution_fingerprint") or "")
                if stored and stored != fingerprint:
                    return self._finalRecheckBounce(tool_name, params, [
                        "当前执行入参与已批准对象不一致（指纹漂移）"])
        if not verified:
            matched = self._findApprovedApproval(tool_name, fingerprint)
            if matched is not None:
                verified = True
                approvedParams = (getattr(matched, "metadata", {}) or {}).get("params") or {}
        if approval_id and not verified:
            # 带着审批单号却在本进程审批管理器里对不到账（如测试注入的独立
            # ApprovalManager）——批准事实以该管理器为准，本处不越权拦。
            return None
        reasons = self._finalRecheckIntrinsic(tool_name, params, approvedParams)
        if not reasons:
            return None
        return self._finalRecheckBounce(tool_name, params, reasons)


    def _findApprovedApproval(self, tool_name: str, fingerprint: str):
        """在审批管理器里找 (agent, tool) 已批准且指纹一致的审批单（只读）。

        事实源仍是 ApprovalManager；此处只做按指纹的只读对账。找不到返回 None。
        """
        try:
            am = self._get_approval_manager()
            requests = list(getattr(am, "_requests", {}).values())
        except Exception:  # noqa: BLE001 - 审批面不可用时按"无批准对象"严格档复验
            return None
        from neurova.security.approval_manager import ApprovalStatus

        for record in requests:
            if getattr(record, "status", None) != ApprovalStatus.APPROVED:
                continue
            metadata = getattr(record, "metadata", {}) or {}
            if str(metadata.get("tool_name") or "") != tool_name:
                continue
            if str(metadata.get("execution_fingerprint") or "") == fingerprint:
                return record
        return None


    def _finalRecheckIntrinsic(self, tool_name: str, params: Dict,
                               approvedParams: Optional[Dict]) -> List[str]:
        """U4 内在条件复验（与批准对象本身的值相等时豁免——防误伤合法批准链）。"""
        reasons: List[str] = []
        approved = approvedParams or {}
        if tool_name in self._FINAL_RECHECK_SSH_TOOLS:
            host = str(params.get("host") or "").strip()
            approvedHost = str(approved.get("host") or "").strip()
            if host and host != approvedHost and not self._sshHostKnownInBucket(host):
                reasons.append(f"ssh 目标 host 在凭据桶无条目: {host}")
        elif tool_name in self._FINAL_RECHECK_EXEC_TOOLS:
            command = str(params.get("command") or "").strip()
            approvedCommand = str(approved.get("command") or "").strip()
            if command and command != approvedCommand and not self._execHeadWhitelisted(command, tool_name):
                reasons.append("exec 命令首段未过 command_segments 白名单: "
                               + command[:60])
        elif tool_name in self._FINAL_RECHECK_FILE_TOOLS:
            approvedPath = str(approved.get("file_path") or "")
            resolved, err = self._resolve_agent_path(str(params.get("file_path") or ""))
            if err is None and resolved and resolved != approvedPath \
                    and not self._pathWithinSessionRoot(resolved):
                reasons.append(f"文件写路径越出会话工作根: {params.get('file_path')}")
        return reasons


    def _sshHostKnownInBucket(self, host: str) -> bool:
        """目标 host 是否在凭据桶（SSH 凭据或已确认主机库）已有条目。"""
        try:
            from neurova.computer_use.ssh_runner import resolve_ssh_credentials
            from neurova.security.ssh_host_store import get_ssh_host_store

            user_id, agent_id = self._agent_identity()
            creds = resolve_ssh_credentials(user_id or "", host) or {}
            if creds.get("user") or creds.get("key_text") or creds.get("password"):
                return True
            return get_ssh_host_store().lookup(agent_id or "", host, 22) is not None
        except Exception:  # noqa: BLE001 - 凭据面不可用按"无条目"（严格档）
            return False


    @staticmethod
    def _execHeadWhitelisted(command: str, tool_name: str) -> bool:
        """exec 命令首段是否过治理白名单（与治理面同一 match_whitelist 单源）。"""
        try:
            from neurova.security.command_segments import parse_command_segments
            from neurova.security.governance import get_governance

            segments = parse_command_segments(command)
            if not segments:
                return False
            return get_governance().match_whitelist(segments[0].text, tool_name) is not None
        except Exception:  # noqa: BLE001 - 白名单面不可用按未命中（严格档）
            return False


    def _pathWithinSessionRoot(self, resolvedPath: str) -> bool:
        """绝对路径是否落在会话工作根内；无有效工作区（回退 "."）时不判定。"""
        import os

        base = self._workspace_base()
        if not base or base == ".":
            return True  # 无 agent 工作区上下文（CLI/带外）—— containment 不可判，不拦
        baseAbs = os.path.abspath(base)
        childAbs = os.path.abspath(resolvedPath)
        return self._path_within(childAbs, baseAbs)


    def _finalRecheckBounce(self, tool_name: str, params: Dict,
                            reasons: List[str]) -> Dict[str, Any]:
        """复验不一致：审计 + 新建审批单（转回审批队列）+ 待审批形态返回。"""
        from neurova.security.governance import GovernanceDecision, GovernanceResult

        logger.warning("U4 派发前复验不一致 %s: %s", tool_name, "; ".join(reasons))
        verdict = GovernanceResult(
            decision=GovernanceDecision.ASK,
            reasons=[f"派发前复验: {r}" for r in reasons],
        )
        self._audit_governance(tool_name, {
            "decision": "ask",
            "reasons": verdict.reasons,
            "severity": "high",
            "finding_count": len(reasons),
            "source": "final_dispatch_recheck",
        }, params)
        newApprovalId = self._create_approval_request(tool_name, params, verdict)
        return {
            "success": False,
            "pending_approval": True,
            "error_code": "FINAL_DISPATCH_RECHECK_FAILED",
            "approval_id": newApprovalId,
            "final_dispatch_recheck": {"status": "mismatch", "reasons": reasons},
            "error": (
                "派发前复验发现当前执行入参与已批准对象不一致，"
                "已转回审批队列重新确认: " + "; ".join(reasons)
            ),
        }


    # 审计 A3：治理故障时允许放行的内置只读工具白名单——这些工具无
    # command/code 执行语义，故障放行的最坏后果是查询失败；shell/run_code/
    # 文件写等不在列，一律 fail-closed（未知代码面无治理审查放行 = 裸奔）。
    #
    # 成员资格判据 = **该工具自己声明了只读**（`get_builtin_tool_capability`）。
    # 本名单与并行轴是两条不同的轴（这里问"故障放行最坏后果是什么"，那里问
    # "两个调用同时跑会不会互踩"），故不合并；但同一个工具的只读事实必须两轴
    # 一致，否则同一份声明在两条轴上被读成两件事。判据由
    # `tests/unit/security/test_governance_mcp.py` 逐名钉住。
    #
    # `planning` 曾在此列（审计 A3 时代口径），它现在自己的声明是
    # `readOnly=False`（create/update/delete 会写跨会话持久的 PlanStore）——
    # 白名单的立论"最坏后果是查询失败"对它不成立，故移出，按 fail-closed 处置。
    # 这条既是跨轴矛盾，也是可复算的：声明面是 M3 的产物，冲突由它照出来。
    _GOVERNANCE_FAILOPEN_READONLY_TOOLS = frozenset({
        "memory_search", "memory_probe", "recall_history", "recall_context_span",
        "voice_memory_search",
        "computer_screenshot", "computer_dom_snapshot", "get_datetime", "weather", "web_search",
        "discover_skills",
        "file_list", "file_search", "file_read", "file_parse", "list_agents",
        "calculator", "emotion_analyze",
    })


    def _governance_fail_closed(
        self, tool_name: str, is_mcp: bool, is_builtin: bool, reason: str
    ) -> Optional[Dict]:
        """治理不可用时的分级处置（P0-2 fail-open → 分级 fail-closed）。

        - 内置只读工具（_GOVERNANCE_FAILOPEN_READONLY_TOOLS）：放行
          （治理是可选增强，查询类基础能力不因治理故障瘫痪）
        - 内置危险工具（shell/run_code/file_write 等）与 MCP / 未知来源
          （动态注册、来源不明）：deny 并留痕——未知代码面在无治理审查时
          放行等于裸奔
        """
        if is_builtin and not is_mcp and tool_name in self._GOVERNANCE_FAILOPEN_READONLY_TOOLS:
            return None
        logger.warning("治理不可用，拒绝非只读工具 %s: %s", tool_name, reason)
        return {
            "success": False,
            "error": f"治理服务不可用，已拒绝执行（fail-closed）: {reason}",
            "governance": {
                "decision": "deny",
                "reasons": [reason],
                "severity": "none",
                "finding_count": 0,
            },
        }


    def _approvalRoutingAddress(self) -> Dict[str, Optional[str]]:
        """审批记录的**回投地址**：这一次调用属于哪个会话、哪一个 tool_call。

        为什么必须由创建侧写：批准后的重放在另一个请求里发生（HTTP approve 端点），
        那时原调用早已不在栈上。没有这两个键，"把执行结果送回原调用"这件事
        不是没人做，是**无路可寻**。

        取不到就是 None 而不是编一个占位值——非循环路径（如文本工具分派、
        带外手动执行）本就没有可回投的调用，回投侧据此判"不发"，
        而不是把结果投到一个不存在的 call_id 上。
        """
        try:
            from neurova.core.turn_context import (
                get_turn_session_id,
                get_turn_tool_call_id,
            )

            return {
                "session_id": get_turn_session_id(),
                "tool_call_id": get_turn_tool_call_id(),
            }
        except Exception as e:  # noqa: BLE001 - 地址缺失不该让审批创建失败
            logger.debug("审批回投地址取不到（保持 None）: %s", e)
            return {"session_id": None, "tool_call_id": None}


    def _applyPermissionMode(self, tool_name: str, verdict):
        """P1-4：权限模式落到治理裁决（只收敛，不放宽 DENY/SANDBOX）。

        - yolo：ASK→ALLOW（拒绝/沙箱裁决恒不动）；
        - edit：仅工作区文件编辑三工具 ASK→ALLOW；
        - plan：非只读工具的 ALLOW→ASK（规划态不改世界）；
        - guarded：裁决不变（其差异在 governance 侧强制语法门）；
        - auto：预留位未实现，诚实按 build 走。
        """
        from neurova.security.governance import GovernanceDecision
        from neurova.security.permission_mode import (
            FILE_EDIT_TOOLS,
            PermissionMode,
            resolveEffectivePermissionMode,
        )

        mode = resolveEffectivePermissionMode(self._agent)
        if mode == PermissionMode.AUTO:
            mode = PermissionMode.BUILD
        if mode == PermissionMode.BUILD:
            return verdict

        if mode == PermissionMode.YOLO and verdict.decision == GovernanceDecision.ASK:
            logger.info("权限模式 yolo：ASK 自动放行 %s", tool_name)
            return self._verdictWithDecision(
                verdict, GovernanceDecision.ALLOW, "yolo 模式自动放行（拒绝/沙箱裁决不受影响）"
            )
        if (
            mode == PermissionMode.EDIT
            and verdict.decision == GovernanceDecision.ASK
            and tool_name in FILE_EDIT_TOOLS
        ):
            logger.info("权限模式 edit：文件编辑免确认 %s", tool_name)
            return self._verdictWithDecision(
                verdict, GovernanceDecision.ALLOW, "edit 模式：工作区文件编辑免确认"
            )
        if (
            mode == PermissionMode.PLAN
            and verdict.decision == GovernanceDecision.ALLOW
            and not self._toolIsReadonly(tool_name)
        ):
            logger.info("权限模式 plan：非只读操作转确认 %s", tool_name)
            return self._verdictWithDecision(
                verdict, GovernanceDecision.ASK, "plan 模式：非只读操作需人工确认"
            )
        return verdict


    @staticmethod
    def _verdictWithDecision(verdict, decision, reason: str):
        """复制裁决并改判（保留 findings/segments/path_values 供审计与展示）。"""
        from neurova.security.governance import GovernanceResult

        return GovernanceResult(
            decision=decision,
            reasons=[*verdict.reasons, reason],
            severity=verdict.severity,
            findings=verdict.findings,
            segments=verdict.segments,
            path_values=verdict.path_values,
        )


    @staticmethod
    def _toolIsReadonly(tool_name: str) -> bool:
        """工具只读声明；取不到声明（MCP/未知）按非只读——plan 模式保守收口。"""
        try:
            from neurova.builtin_tools import get_builtin_tool_capability

            cap = get_builtin_tool_capability(tool_name)
        except Exception:  # noqa: BLE001 - 取不到声明按非只读（保守）
            return False
        if cap is None:
            return False
        if isinstance(cap, dict):
            return bool(cap.get("readOnly"))
        return bool(getattr(cap, "readOnly", False))


    def _create_approval_request(self, tool_name: str, params: Dict, verdict) -> Optional[str]:
        """为 ASK 裁决创建待审批请求；失败不阻断主流程（返回 None 走原语义）。"""
        try:
            from neurova.security.tool_metadata import (
                EXECUTION_FINGERPRINT_KEY,
                executionFingerprint,
            )

            am = self._get_approval_manager()
            command = str(params.get("command") or params.get("code") or "")
            _user_id, _agent_id = self._agent_identity()
            request = am.create_approval_request(
                agent_id=str(_agent_id or "default"),
                user_id=str(_user_id or ""),
                command=command or f"{tool_name}({params})",
                description=f"工具 {tool_name} 待人工确认",
                danger_reason="; ".join(verdict.reasons),
                metadata={
                    "tool_name": tool_name,
                    "params": params,
                    # P1-2：执行入参指纹——批准重放前复核，批准对象=执行对象
                    EXECUTION_FINGERPRINT_KEY: executionFingerprint(tool_name, params),
                    "governance": verdict.to_dict(),
                    **self._approvalRoutingAddress(),
                },
            )
            return getattr(request, "request_id", None)
        except Exception as e:  # noqa: BLE001 - 审批系统故障时保持可用
            logger.warning("创建审批请求失败，ASK 降级为直接拒绝: %s", e)
            return None


    def _create_sandbox_escalation_request(
        self, tool_name: str, params: Dict, denial: Dict
    ) -> Optional[str]:
        """沙箱拒绝升级审批（P1-4）：metadata 带原始 params 供批准后重放。"""
        try:
            from neurova.security.tool_metadata import (
                EXECUTION_FINGERPRINT_KEY,
                executionFingerprint,
            )

            am = self._get_approval_manager()
            command = str(params.get("command") or params.get("code") or "")
            _user_id, _agent_id = self._agent_identity()
            request = am.create_approval_request(
                agent_id=str(_agent_id or "default"),
                user_id=str(_user_id or ""),
                command=command or f"{tool_name}({params})",
                description=f"工具 {tool_name} 沙箱内执行失败，申请沙箱外重跑",
                danger_reason=f"沙箱拒绝归因: {denial.get('reason', 'unknown')}",
                metadata={
                    "tool_name": tool_name,
                    "params": params,
                    # P1-2：与 ASK 审批单同规格的执行入参指纹
                    EXECUTION_FINGERPRINT_KEY: executionFingerprint(tool_name, params),
                    "kind": "sandbox_escalation",
                    "sandbox_denial": denial,
                    **self._approvalRoutingAddress(),
                },
            )
            return getattr(request, "request_id", None)
        except Exception as e:  # noqa: BLE001 - 审批系统故障时保持可用
            logger.warning("创建沙箱升级审批失败: %s", e)
            return None


    def _audit_governance(self, tool_name: str, governance_info: Dict, params: Dict) -> None:
        """记录治理裁决到审计日志；任何失败不影响工具执行。"""
        try:
            from neurova.security.audit_logger import (
                AuditEventType,
                AuditLogEntry,
                AuditLogger,
                AuditSeverity,
            )

            decision = governance_info.get("decision", "unknown")
            # P0-2 修复：severity 是 AuditLogEntry 必填字段，此前未传导致
            # 所有治理审计写入静默失败（TypeError 被吞），deny 留痕落不了盘
            audit_severity = {
                "deny": AuditSeverity.HIGH,
                "sandbox": AuditSeverity.MEDIUM,
                "ask": AuditSeverity.MEDIUM,
                "allow": AuditSeverity.LOW,
            }.get(decision, AuditSeverity.MEDIUM)
            AuditLogger().log(
                AuditLogEntry(
                    event_type=(
                        AuditEventType.TOOL_EXECUTION
                        if decision == "allow"
                        else AuditEventType.SECURITY_EVENT
                    ),
                    severity=audit_severity,
                    user_id=str(self._agent_identity()[0] or ""),
                    action=f"governance:{decision}",
                    details={"tool": tool_name, "governance": governance_info},
                )
            )
        except Exception:
            logger.debug("治理审计日志写入失败: %s", tool_name, exc_info=True)


    #: 构建会话内的写工具：ready/approved 之前必须被服务端拒绝。
    #: 手动编辑画布（无 build_session 上下文）不受影响。
    _BUILD_GATED_TOOLS = frozenset(
        {
            "canvas_create",
            "canvas_add_node",
            "canvas_connect",
            "canvas_set_config",
            "canvas_move_node",
            "canvas_remove_node",
            "canvas_layout",
            "canvas_run",
            "canvas_apply_batch",
            "schedule_task",
            "custom_node_create",
            "custom_node_update",
            "custom_node_activate",
            "custom_node_delete",
            "workflow_definition_update",
            "workflow_definition_duplicate",
            "workflow_rollback",
            "workflow_publish",
            "workflow_execute",
            "workflow_repair",
            "build_batch_compensate",
        }
    )


    def _buildGateGuard(self, tool_name: str, params: Dict) -> Optional[Dict]:
        if tool_name not in self._BUILD_GATED_TOOLS:
            return None
        try:
            from neurova.core.build_context import getCurrentBuildSessionId

            session_id = str(
                (params or {}).get("build_session_id") or getCurrentBuildSessionId() or ""
            ).strip()
            if not session_id:
                return None
            from neurova.build_mode import get_build_session_manager

            session = get_build_session_manager().get(session_id)
            if session is None:
                return {
                    "success": False,
                    "status": "clarification_required",
                    "build_session_id": session_id,
                    "error": "构建会话不存在，不能写画布",
                }
            if session.status in ("approved", "building"):
                return None
            return {
                "success": False,
                "status": "clarification_required",
                "build_session_id": session_id,
                "checklist": dict(session.checklist),
                "error": (
                    f"构建条件未就绪（{session.status}）：先完成面板问答并批准构建计划，"
                    "再创建/修改画布"
                ),
            }
        except Exception as exc:  # noqa: BLE001 - 门禁故障按拒绝处理（fail-closed）
            logger.warning("构建门禁检查失败（fail-closed）: %s", exc)
            return {
                "success": False,
                "status": "clarification_required",
                "error": f"构建门禁不可用，已拒绝写入: {exc}",
            }


    @staticmethod
    def _gateRefusalRoute(tool_name: str) -> str:
        """门控拒绝的 route=动作的**意图投递面**（未选中后端前的最近似通道）：
        远程命令→remote、本机命令→shell、浏览器→playwright_role、其余桌面→global_input。"""
        if tool_name == "computer_ssh_exec":
            return "remote"
        if tool_name == "computer_shell":
            return "shell"
        if tool_name.startswith("browser_"):
            return "playwright_role"
        return "global_input"


    def _gate_refusal(
        self, tool_name: str, refusal_code: str, message: str, **extra: Any
    ) -> Dict:
        """门控拒绝统一出口：拒绝结果携带 ActionResult 契约（P1-2）——
        模型据 refusal_code/retry 知道"该不该重试"（权限/互斥类 never，事实类 reobserve）。
        契约附加失败不影响拒绝主结果。"""
        from neurova.computer_use import action_result as _ar

        out: Dict[str, Any] = {
            "success": False,
            "error": message,
            "tool_name": tool_name,
            **extra,
        }
        try:
            _ar.attach(out, _ar.refused(self._gateRefusalRoute(tool_name), refusal_code))
        except Exception:  # noqa: BLE001 — 契约附加失败不改变拒绝事实
            logger.debug("门控拒绝契约附加失败", exc_info=True)
        return out


    def _sandbox_scope(self, tool_name: str, skip_governance: bool):
        """沙箱运行/自动档的会话领用上下文：变更动作需进隔离桌面且当前无活动会话、
        且已配置会话池时，返回 use_remote_session（本动作执行期绑定来宾，退出归还）。
        其余情形返回 nullcontext——无池时由 _desktop_runtime_gate fail-closed 拒绝。"""
        from contextlib import nullcontext

        if skip_governance or not tool_name.startswith("computer_"):
            return nullcontext()
        try:
            from neurova.computer_use import get_active_remote_desktop
            from neurova.computer_use import runtime_policy as rp
            from neurova.computer_use.session_pool import get_default_desktop_pool

            if rp.is_gate_bypassed() or get_active_remote_desktop() is not None:
                return nullcontext()
            if rp.decide_desktop(rp.get_runtime_mode(), tool_name)["action"] != rp.DesktopAction.REQUIRE_SANDBOX.value:
                return nullcontext()
            pool = get_default_desktop_pool()
            if pool is None:
                return nullcontext()
            user_id, _ = self._agent_identity()
            from neurova.computer_use.remote_backend import use_remote_session

            return use_remote_session(pool, user_id)
        except Exception:  # noqa: BLE001 — 领用异常降级为无沙箱（门会 fail-closed 拒）
            return nullcontext()


    def _desktop_runtime_gate(self, tool_name: str, params: Dict) -> Optional[Dict]:
        """桌面运行权限档门（full/sandbox/review/auto）。返回 None=放行；dict=拒绝/待批。

        - PROCEED（含 full 档、只读动作、审批重放旁路）→ 放行
        - REQUIRE_SANDBOX → 已绑定远程会话则放行（正在沙箱内），否则拒（无会话）
        - REQUIRE_APPROVAL → 经 ApprovalManager 铸审批（批准后重放执行本动作），返回待批
        """
        from neurova.computer_use.runtime_policy import (
            DesktopAction,
            decide_desktop,
            get_runtime_mode,
            is_gate_bypassed,
        )

        if is_gate_bypassed():
            return None
        decision = decide_desktop(get_runtime_mode(), tool_name)
        action = decision["action"]
        if action == DesktopAction.PROCEED.value:
            return None
        mode = get_runtime_mode()
        if action == DesktopAction.REQUIRE_SANDBOX.value:
            from neurova.computer_use import get_active_remote_desktop

            if get_active_remote_desktop() is not None:
                return None  # 已在隔离桌面会话中执行
            return self._gate_refusal(
                tool_name,
                "sandbox_session_required",
                "桌面运行档要求隔离沙箱会话，但当前无活动会话（未领用/未配置会话池）",
                desktop_runtime={"mode": mode, "action": action, "reason": decision["reason"]},
            )
        # REQUIRE_APPROVAL：铸审批请求，批准后由 approve 端点重放执行（metadata 带 tool_name/params）
        try:
            from neurova.security.approval_manager import get_approval_manager

            user_id, agent_id = self._agent_identity()
            req = get_approval_manager().create_approval_request(
                agent_id=agent_id or "",
                user_id=user_id,
                command=f"desktop::{tool_name}",
                description=f"审核模式：agent 请求执行 {tool_name}",
                danger_reason="桌面运行权限=审核模式",
                metadata={
                    "kind": "desktop_review",
                    "tool_name": tool_name,
                    "params": params,
                    **self._approvalRoutingAddress(),
                },
            )
            rid = getattr(req, "request_id", None)
            # 顶层 pending_approval/approval_id 契约：console._extract_approval_payload
            # 据此发 approval_required SSE 事件，对话页交互面板弹出审批；
            # 批准后 approve 端点按 metadata 重放（skip_governance 旁路本门）。
            return self._gate_refusal(
                tool_name,
                "permission_required",
                f"审核模式：{tool_name} 待用户批准（审批请求 {rid}）",
                pending_approval=True,
                approval_id=rid,
                params=params,
                desktop_runtime={"mode": mode, "action": action, "request_id": rid},
            )
        except Exception as e:  # noqa: BLE001 — 审批子系统不可用仍 fail-closed
            return self._gate_refusal(
                tool_name,
                "permission_required",
                f"审核模式：无法发起审批（{e}），已拒绝",
                desktop_runtime={"mode": mode, "action": action},
            )


    def _profile_grant_gate(self, tool_name: str) -> Optional[Dict]:
        """R3-4 附身授权门（fail-closed）。browser_* 若将走携带登录态的 camofox
        profile，需用户显式授权。返回 None=放行；dict=结构化拒绝（不触达后端）。
        camofox 未激活（playwright 常态）或后端判定失败 → 放行不阻断。"""
        try:
            from neurova.computer_use.browser_manager import get_browser_manager

            if not get_browser_manager().camofox_active():
                return None
        except Exception:  # noqa: BLE001
            return None
        try:
            from neurova.security.profile_grant import ensure_profile_grant

            user_id, agent_id = self._agent_identity()
            out = ensure_profile_grant(
                user_id,
                f"camofox:{user_id}",
                agent_id=agent_id or "",
                session_id=getattr(self._agent, "current_session_id", None),
                reason=f"browser 工具 {tool_name} 需以登录态 profile 对外操作",
            )
            if out.get("granted"):
                return None
            return self._gate_refusal(
                tool_name,
                "permission_required",
                out.get("message", "需要附身授权"),
                profile_grant={"granted": False, "request_id": out.get("request_id")},
            )
        except Exception as e:  # noqa: BLE001 — 授权子系统异常仍 fail-closed 拒绝
            logger.warning("profile 授权门异常（fail-closed 拒绝）: %s", e)
            return self._gate_refusal(
                tool_name, "permission_required", f"附身授权检查失败，已拒绝: {e}"
            )


    def _inject_browser_identity(self) -> None:
        """从 _agent_identity 取 userId,写到 ContextVar + 通知 supervisor track。
        失败不阻断——单租户场景 userId=None 时仍走 fallback 路径。"""
        try:
            user_id, _ = self._agent_identity()
        except Exception:
            return
        if not user_id:
            return
        try:
            from neurova.core.identity_context import set_request_user_id

            set_request_user_id(user_id)
        except ImportError:
            pass
        try:
            from neurova.computer_use.camofox_supervisor import get_camofox_supervisor

            get_camofox_supervisor().track_user_id(user_id)
        except Exception:
            pass


    @staticmethod
    def _strongIsolationSandbox():
        """取容器档实例；不可用时返回结构化拒绝（调用方直接返回，不降级裸跑）。"""
        from neurova.sandbox.container_sandbox import ContainerSandbox

        sandbox = ContainerSandbox()
        if not sandbox.availability():
            return None, toolUnsupportedResult(
                "容器档不可用（docker CLI 缺失或 docker info 探测失败），"
                "isolation=strong 拒绝降级为明文执行",
                supported=["isolation=default"])
        return sandbox, None

    def _get_approval_manager(self):
        """保留旧模块与实例级审批管理器注入面。"""
        from neurova.tool_layers import tool_executor_impl

        return tool_executor_impl._get_approval_manager()

# -*- coding: utf-8 -*-
"""子代理、团队、项目、群聊与审批工具族。"""
import time
from typing import Any, Dict

from neurova.core.logger import get_logger
from neurova.tool_layers import project_governance

logger = get_logger(__name__)

__all__ = ["DelegationToolsMixin"]


def delegatedModeScope(agent):
    """D2 权限天花板：派活作用域 = 生效模式经组织天花板封顶后再入链。

    天花板读 NEUROVA_PERMISSION_CEILING（未设不封顶）；子任务/团队派活
    的权限只收窄不放大（组织封顶叠加在既有继承语义之上）。
    """
    from neurova.security.permission_mode import (
        applyOrgCeiling,
        inheritedModeScope,
        orgCeiling,
        resolveEffectivePermissionMode,
    )

    return inheritedModeScope(applyOrgCeiling(resolveEffectivePermissionMode(agent), orgCeiling()))


class DelegationToolsMixin:
    async def _execute_escalate(self, params: Dict) -> Dict:
        """P2-10 增强：子代理升级（遇阻上报主代理/用户）。仅子代理运行内可用。"""
        from neurova.agent.swarm import get_swarm_manager
        from neurova.core.turn_context import get_turn_session_id

        reason = str(params.get("reason") or "").strip()
        if not reason:
            return {"success": False, "error": "escalate 需要 reason（说明卡点）"}
        memberSession = get_turn_session_id()
        run = (
            get_swarm_manager().getRunByMemberSession(memberSession)
            if memberSession
            else None
        )
        if run is None:
            return {
                "success": False,
                "error": "仅子代理运行内可升级（当前调用不在子代理上下文）",
            }
        envelope = get_swarm_manager().recordEscalation(
            run,
            reason,
            str(params.get("question") or ""),
            str(params.get("severity") or "normal"),
            suggestedAction=str(params.get("suggested_action") or ""),
            actionNote=str(params.get("action_note") or ""),
        )
        return {
            "success": True,
            "escalated": True,
            "subagent_id": run.subagent_id,
            "notified": bool(envelope.get("task")),
            "guidance": "升级已送达主代理；请在最终回复中说明已升级并结束本轮",
        }

    async def _execute_submit_result(self, params: Dict) -> Dict:
        """P2-10 增强：子代理结构化结果提交。仅子代理运行内可用。"""
        from neurova.agent.swarm import get_swarm_manager
        from neurova.core.turn_context import get_turn_session_id

        summary = str(params.get("summary") or "").strip()
        if not summary:
            return {"success": False, "error": "submit_result 需要 summary"}
        status = str(params.get("status") or "success")
        if status not in ("success", "partial", "failed"):
            status = "success"
        memberSession = get_turn_session_id()
        run = (
            get_swarm_manager().getRunByMemberSession(memberSession)
            if memberSession
            else None
        )
        if run is None:
            return {
                "success": False,
                "error": "仅子代理运行内可提交结果（当前调用不在子代理上下文）",
            }
        envelope = get_swarm_manager().recordSubmittedResult(run, summary, status)
        return {
            "success": True,
            "submitted": True,
            "subagent_id": run.subagent_id,
            "status": envelope.get("status"),
            "guidance": "结果已提交并通知主代理；请在最终回复中重述要点",
        }

    async def _execute_request_approval(self, params: Dict) -> Dict:
        """P3-1（评测报告 G-11）：子代理运行中权限请求（跨 agent 审批链）。

        仅子代理运行内可用；L0/auto_approve-L1 自动放行，L1 代理给父，L2 强制人工。
        """
        from neurova.agent.approval_chain import requestRunApproval
        from neurova.agent.swarm import get_swarm_manager
        from neurova.core.turn_context import get_turn_session_id

        action = str(params.get("action") or "").strip()
        if not action:
            return {"success": False, "error": "request_approval 需要 action（要请求执行的操作）"}
        memberSession = get_turn_session_id()
        run = (
            get_swarm_manager().getRunByMemberSession(memberSession)
            if memberSession
            else None
        )
        if run is None:
            return {
                "success": False,
                "error": "仅子代理运行内可发起审批（当前调用不在子代理上下文）",
            }
        try:
            result = await requestRunApproval(
                run,
                action,
                reason=str(params.get("reason") or ""),
                level=str(params.get("level") or "L1"),
                context=str(params.get("context") or ""),
            )
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        guidance = (
            "已获准：请继续执行该操作并在报告中说明"
            if result.get("approved")
            else "未获准：不要执行该操作；如仍必要，请在最终回复中说明并升级（escalate）"
        )
        return {"success": True, **result, "guidance": guidance}

    async def _execute_decide_approval(self, params: Dict) -> Dict:
        """P3-1（评测报告 G-11）：主代理裁决子代理审批单（decide_subagent_approval）。

        不限子代理上下文（父代理/主会话侧调用）；只认蜂群审批单，幂等。
        S10：批准的是团队沉淀提议（team_consolidation）时，经
        teams_api.applyTeamProposalDecision 把登记的成员+职责快照落成固定团队
        （人批准才写 teams_api；驳回/无登记不写）。
        """
        from neurova.agent.approval_chain import decideSwarmApproval

        requestId = str(params.get("request_id") or "")
        result = decideSwarmApproval(
            requestId,
            str(params.get("decision") or ""),
            note=str(params.get("note") or ""),
        )
        if result.get("success") and str(result.get("decision")) == "approve":
            try:
                from neurova.api.endpoints import teams_api

                applied = teams_api.applyTeamProposalDecision(
                    requestId, "approve",
                    decidedBy=str(result.get("decided_by") or ""),
                )
                if applied.get("applied"):
                    result["team_created"] = applied.get("team")
            except Exception as e:  # noqa: BLE001 - 沉淀回灌失败不影响裁决本身
                logger.warning("团队沉淀回灌失败 (%s): %s", requestId, e)
            # S13：项目治理申请（人类成员/可见性放宽）批准后同点回灌——
            # 与团队沉淀同一裁决出口，人批准才动项目数据。
            try:
                projectApplied = project_governance.applyProjectGovernanceDecision(
                    requestId, decidedBy=str(result.get("decided_by") or ""),
                    decidedByChannel=str(result.get("decided_by_channel") or "parent_agent"))
                if projectApplied.get("applied"):
                    result["project_governance_applied"] = projectApplied
            except Exception as e:  # noqa: BLE001 - 回灌失败不影响裁决本身
                logger.warning("项目治理回灌失败 (%s): %s", requestId, e)
        return result

    async def _execute_spawn_subagent(self, params: Dict) -> Dict:
        """蜂群派生子 Agent 执行任务"""
        from neurova.agent.swarm import get_swarm_manager

        task = params.get("task", "")
        if not task:
            return {"error": "缺少 task 参数"}

        swarm = get_swarm_manager()
        session_id = getattr(self._agent, "current_session_id", None)
        # P1（蜂群对照）：子代理类型——general（全工具面）/ explore（只读白名单）
        subagentType = str(params.get("subagent_type") or "general").strip().lower()
        # P1：子代理权限只收窄不升级——把父会话生效模式作为继承上下文
        # 传给派生任务（随 ContextVar 传播到子代理的每次治理预检）。
        # D2：生效模式先经组织天花板（NEUROVA_PERMISSION_CEILING）封顶。
        with delegatedModeScope(self._agent):
            result = await swarm.spawn(
                task=str(task),
                agent_id=params.get("agent_id") or None,
                session_id=session_id,
                background=bool(params.get("background", False)),
                origin="chat",
                stream=True,
                initiator_agent=self._agent,
                subagent_type=subagentType,
                task_unit=params.get("task_unit") or None,
            )
        # 终态回灌父会话邮箱由蜂群侧一处投递（`SwarmManager._notifyParentMail`）：
        # 这里拿到的 result 在后台模式下只是 pending 回执，没有正文可投。
        return result

    async def _execute_subagent_status(self, params: Dict) -> Dict:
        """查询后台子 Agent 状态/结果（subagent_id 可省略→最近派生列表；view=integration→集成核对面；view=events→run 事件账本）"""
        from neurova.agent.swarm import get_swarm_manager

        view = str(params.get("view") or "").strip().lower()
        if view == "integration":
            return get_swarm_manager().integrationReport()
        if view == "events":
            subagent_id = str(params.get("subagent_id") or "").strip()
            if not subagent_id:
                return {"error": "view=events 需要 subagent_id"}
            return get_swarm_manager().runEvents(subagent_id)
        subagent_id = str(params.get("subagent_id") or "").strip()
        return get_swarm_manager().status(subagent_id)

    async def _execute_list_teams(self, params: Dict) -> Dict:
        """列出固定团队名册（数据单源 = teams_api 的 JSON 落盘，不另建团队存储）。"""
        from neurova.api.endpoints import teams_api
        from neurova.auth.user_group_model import currentUserTenantId

        # A5 租户隔离：list_teams 端点按租户过滤；内部复用面传当前请求租户
        views = await teams_api.list_teams({"tenant_id": currentUserTenantId()})
        teams = []
        for view in views:
            info = view.model_dump() if hasattr(view, "model_dump") else dict(view)
            teams.append({
                "id": info.get("id", ""),
                "name": info.get("name", ""),
                "description": info.get("description", ""),
                "origin": info.get("origin", "manual"),
                "approved_by": info.get("approved_by", ""),
                "members": [
                    {
                        "userId": m.get("user_id", ""),
                        "name": m.get("name", ""),
                        "role": m.get("role", ""),
                        "duty": m.get("prompt", ""),
                    }
                    for m in (info.get("members_detail") or []) if m.get("user_id")
                ],
            })
        return {"teams": teams, "count": len(teams)}

    async def _execute_dispatch_team(self, params: Dict) -> Dict:
        """固定团队整体派活：按名册多路 spawn（治理三明治在 swarm.dispatchTeam→spawn 照走）。"""
        from neurova.agent.swarm import get_swarm_manager
        from neurova.security.permission_mode import (
            inheritedModeScope,
            resolveEffectivePermissionMode,
        )

        teamId = str(params.get("team_id") or "").strip()
        task = str(params.get("task") or "")
        if not teamId:
            return {"error": "缺少 team_id 参数（先用 list_teams 查看可用团队）"}
        if not task.strip():
            return {"error": "缺少 task 参数"}
        swarm = get_swarm_manager()
        session_id = getattr(self._agent, "current_session_id", None)
        with delegatedModeScope(self._agent):
            result = await swarm.dispatchTeam(
                teamId=teamId,
                task=task,
                taskUnit=params.get("task_unit") or None,
                session_id=session_id,
                initiator_agent=self._agent,
                background=bool(params.get("background", True)),
                command_id=str(params.get("command_id") or "").strip() or None,
            )
        return result

    async def _execute_propose_team(self, params: Dict) -> Dict:
        """临时团队沉淀提议：经治理审批（L1），人批准后才写 teams_api。

        团队是用户资产，agent 不得自行立队——本工具只发起审批提议：
        - 立即获批（auto 模式）→ 直接写入（origin=agent_proposed）；
        - 进入待审 → 登记快照，批准动作（decide 工具/房间裁决）经
          teams_api.applyTeamProposalDecision 回灌写入。
        """
        import uuid as _uuid

        from types import SimpleNamespace

        from neurova.agent.approval_chain import requestRunApproval
        from neurova.api.endpoints import teams_api

        name = str(params.get("name") or "").strip()
        if not name:
            return {"error": "缺少 name 参数（提议的团队名称）"}
        memberRows = []
        for raw in (params.get("members") or []):
            if not isinstance(raw, dict):
                continue
            uid = str(raw.get("userId") or raw.get("user_id") or "").strip()
            if not uid:
                continue
            memberRows.append({
                "user_id": uid,
                "name": str(raw.get("name") or uid),
                "role": str(raw.get("role") or "member"),
                "prompt": str(raw.get("prompt") or ""),
            })
        if not memberRows:
            return {"error": "缺少 members 参数（成员+职责快照，至少一名有效成员）"}
        description = str(params.get("description") or "")
        promotedFromRun = str(params.get("promoted_from_run") or "")

        # 审批链需要一个 run 形状的载体（agent_id/subagent_id/session 链路）——
        # 提议方是主 agent 本轮，不是蜂群 member，这里构造轻量载体（不进 _runs）。
        agentConfig = getattr(self._agent, "config", None)
        runLike = SimpleNamespace(
            agent_id=(getattr(agentConfig, "agent_id", "") or "default"),
            agent_name=(getattr(agentConfig, "name", "") or "主代理"),
            subagent_id=f"team_proposal_{_uuid.uuid4().hex[:8]}",
            member_session_id="",
            session_id=getattr(self._agent, "current_session_id", None),
            task=f"提议沉淀固定团队：{name}",
            origin="chat",
            room_id="",
            approvals=[],
        )
        result = await requestRunApproval(
            runLike,
            action="team_consolidation",
            reason=(f"把本次蜂群组合沉淀为固定团队「{name}」"
                    f"（{len(memberRows)} 名成员）"),
            level="L1",
            context="team_consolidation",
        )
        if result.get("approved"):
            team = teams_api.createAgentProposedTeam(
                name, description, memberRows,
                promotedFromRun=promotedFromRun,
                approvedBy=str(result.get("decided_by") or ""),
            )
            return {"success": True, "approved": True,
                    "request_id": result.get("request_id"), "team": team}
        if result.get("pending"):
            teams_api.registerTeamProposal(str(result.get("request_id") or ""), {
                "name": name,
                "description": description,
                "members_detail": memberRows,
                "promoted_from_run": promotedFromRun,
            })
        return {
            "success": True,
            "approved": False,
            "pending": True,
            "denied": bool(result.get("denied")),
            "request_id": result.get("request_id"),
            "status": result.get("status"),
            "hint": "团队沉淀提议已进入审批（L1）：人批准后才写入团队列表，"
                    "agent 不得自行立队",
        }

    async def _execute_project_create(self, params: Dict) -> Dict:
        """agent 发起项目：直接可建 + 强制审计/预算入账 + 创建即建房间。

        owner 记为发起 agent 的属主用户（config.owner_user_id，缺省回落请求级
        身份）；发起 agent 自动成为成员（否则 room_post 的成员判据会把它挡在
        自己建的房间外）。治理：memberUserIds（人类成员）与 visibility=team
        （可见性放宽）走审批链 L1——未批准不生效；visibility=public 直接拒绝
        （对外分享属 L2 决策，保留给人）。
        """
        from neurova.agent.context_firewall import scanInjectionFeatures
        from neurova.collaboration.collaboration_isolation import (
            MemberRole,
            ProjectVisibility,
            get_collaboration_manager,
        )

        name = str(params.get("name") or "").strip()
        if not name:
            return {"error": "缺少 name 参数（项目名称）"}
        description = str(params.get("description") or "")
        visibilityReq = str(params.get("visibility") or "private").strip().lower()
        if visibilityReq == "public":
            return {
                "error": "agent 不得把项目设为对外公开（public）——对外分享属 L2 决策，保留给用户",
                "code": "visibility_l2_reserved_for_human",
            }
        if visibilityReq not in ("private", "team"):
            return {"error": f"visibility 仅支持 private/team，收到: {visibilityReq}"}
        memberAgentIds = [str(x).strip() for x in (params.get("memberAgentIds") or []) if str(x).strip()]
        memberUserIds = [str(x).strip() for x in (params.get("memberUserIds") or []) if str(x).strip()]

        userId, agentId = self._agent_identity()
        config = getattr(self._agent, "config", None)
        ownerUserId = str(getattr(config, "owner_user_id", "") or userId or "default")

        # 数据面围栏：名称/描述过注入特征扫描（发现而不裁决——命中只标记+告警，
        # 与 spawn 任务书同纪律；是否继续由人与治理面决定）
        firewallHits = scanInjectionFeatures(name) + scanInjectionFeatures(description)
        if firewallHits:
            logger.warning("project_create 名称/描述命中注入特征（只标记）: %s", firewallHits)

        iso = get_collaboration_manager()
        project = iso.create_project(
            name=name,
            description=description,
            owner_id=ownerUserId,
            visibility=ProjectVisibility.PRIVATE,
            metadata={
                "initiator": "agent",
                "initiator_agent_id": agentId or "",
                "initiator_owner_user_id": ownerUserId,
                "created_via": "project_create_tool",
                "visibility_requested": visibilityReq,
            },
        )
        if project is None:
            return {"error": "项目创建失败（collaboration_isolation 拒绝）"}
        if agentId and not project.is_member(agentId):
            project.add_member(agentId, MemberRole.ADMIN, invited_by=agentId)
        for aid in memberAgentIds:
            if aid != agentId and not project.is_member(aid):
                project.add_member(aid, MemberRole.EDITOR, invited_by=agentId or None)
        iso._save_project(project)

        # ── 治理 ASK：人类成员 / 可见性放宽（影响人必须过人；未批准不生效）──
        needsAsk = bool(memberUserIds) or visibilityReq == "team"
        pending = False
        requestId = ""
        askStatus = ""
        if needsAsk:
            import uuid as _uuid

            from types import SimpleNamespace

            from neurova.agent.approval_chain import requestRunApproval

            askParts = []
            if memberUserIds:
                askParts.append(f"新增人类成员 {','.join(memberUserIds)}")
            if visibilityReq == "team":
                askParts.append("可见性放宽为 team")
            # 审批链需要 run 形状的载体（同 propose_team 先例：轻量载体，不进 _runs）；
            # room_id 带上项目 id——审批卡上墙到项目自己的房间（S9 人在环）。
            runLike = SimpleNamespace(
                agent_id=agentId or "default",
                agent_name=(getattr(config, "name", "") or "主代理"),
                subagent_id=f"project_gov_{_uuid.uuid4().hex[:8]}",
                member_session_id="",
                session_id=getattr(self._agent, "current_session_id", None),
                task=f"项目「{name}」治理申请：{'；'.join(askParts)}",
                origin="chat",
                room_id=project.project_id,
                approvals=[],
            )
            ask = await requestRunApproval(
                runLike,
                action=f"project_governance: {'; '.join(askParts)}",
                reason=f"agent 发起项目「{name}」的治理申请（影响人必须过人）",
                level="L1",
                context="project_governance",
            )
            requestId = str(ask.get("request_id") or "")
            askStatus = str(ask.get("status") or "")
            if ask.get("approved"):
                for uid in memberUserIds:
                    if uid and not project.is_member(uid):
                        project.add_member(uid, MemberRole.VIEWER, invited_by=agentId or None)
                if visibilityReq == "team":
                    project.visibility = ProjectVisibility.TEAM
                    # M12：批准共享对象入清单（TEAM 可见性判据，审计可查）
                    shared = set(project.metadata.get("teamSharedUserIds") or [])
                    shared.update(str(uid) for uid in memberUserIds if uid)
                    project.metadata["teamSharedUserIds"] = sorted(shared)
                iso._save_project(project)
            else:
                pending = True
                if requestId:
                    project_governance._registerPendingProjectGovernance(requestId, {
                        "project_id": project.project_id,
                        "member_user_ids": memberUserIds,
                        "visibility": "team" if visibilityReq == "team" else "",
                        "agent_id": agentId or "",
                        "project_name": name,
                    })

        # ── 强制审计 + 预算入账（直接可建 ≠ 免账）──
        project_governance._auditProjectAction("project_create", project.project_id, {
            "initiator": "agent", "agent_id": agentId or "",
            "owner_user_id": ownerUserId, "name": name,
            "visibility_requested": visibilityReq,
            "member_agent_ids": memberAgentIds, "member_user_ids": memberUserIds,
            "firewall_hits": firewallHits,
            "governance": ("pending" if pending else ("approved" if needsAsk else "not_required")),
            "request_id": requestId,
        })
        project_governance._ledgerProjectEvent("project_created", agentId or "", {
            "project_id": project.project_id, "owner_user_id": ownerUserId,
            "initiator": "agent", "room_id": project.project_id,
            "session_id": getattr(self._agent, "current_session_id", None),
        })

        return {
            "success": True,
            "project_id": project.project_id,
            "room_id": project.project_id,  # project_id = room_id 等式
            "name": name,
            "owner_user_id": ownerUserId,
            "visibility": project.visibility.value,
            "visibility_pending": bool(pending and visibilityReq == "team"),
            "members": sorted(project.members.keys()),
            "governance_pending": pending,
            "request_id": requestId,
            "request_status": askStatus,
            "firewall_hits": firewallHits,
            "hint": ("治理申请已进入审批（L1）：人类成员/可见性放宽未批准前不生效"
                     if pending else ""),
        }

    async def _execute_project_list(self, params: Dict) -> Dict:
        """agent 可见项目列表：自己作为成员的 ∪ 属主用户可见的（含公开）。

        数据单源 collaboration_isolation；可见性过滤复用其 _can_access_project
        判据（成员或公开），不另写一套口径。
        """
        from neurova.collaboration.collaboration_isolation import get_collaboration_manager

        userId, agentId = self._agent_identity()
        config = getattr(self._agent, "config", None)
        ownerUserId = str(getattr(config, "owner_user_id", "") or userId or "")
        iso = get_collaboration_manager()
        seen: Dict[str, Any] = {}
        for requester in (agentId or "", ownerUserId):
            if not requester:
                continue
            for project in iso.list_projects(requester_id=requester):
                seen[project.project_id] = project
        rows = []
        for project in seen.values():
            rows.append({
                "project_id": project.project_id,
                "room_id": project.project_id,
                "name": project.name,
                "description": project.description,
                "visibility": project.visibility.value,
                "owner_id": project.owner_id,
                "initiator": (project.metadata or {}).get("initiator", "user"),
                "member_count": len(project.members),
                "updated_at": project.updated_at,
            })
        rows.sort(key=lambda r: r["updated_at"], reverse=True)
        return {"projects": rows, "count": len(rows)}

    async def _execute_project_detail(self, params: Dict) -> Dict:
        """项目详情（可见性判据与 project_list 同源：agent 成员或属主用户可见）。"""
        from neurova.collaboration.collaboration_isolation import get_collaboration_manager

        projectId = str(params.get("project_id") or "").strip()
        if not projectId:
            return {"error": "缺少 project_id 参数"}
        userId, agentId = self._agent_identity()
        config = getattr(self._agent, "config", None)
        ownerUserId = str(getattr(config, "owner_user_id", "") or userId or "")
        iso = get_collaboration_manager()
        project = None
        for requester in (agentId or "", ownerUserId):
            if requester:
                project = iso.get_project(projectId, user_id=requester)
                if project is not None:
                    break
        if project is None:
            return {"error": f"项目不存在或不可见: {projectId}", "code": "project_not_visible"}
        return {
            "success": True,
            "project_id": project.project_id,
            "room_id": project.project_id,
            "name": project.name,
            "description": project.description,
            "visibility": project.visibility.value,
            "status": project.status.value,
            "owner_id": project.owner_id,
            "initiator": (project.metadata or {}).get("initiator", "user"),
            "initiator_agent_id": (project.metadata or {}).get("initiator_agent_id", ""),
            "members": [
                {"id": uid, "role": m.role.value, "joined_at": m.joined_at}
                for uid, m in project.members.items()
            ],
            "teams_count": len(project.teams),
            "tasks_count": len(project.tasks),
            "created_at": project.created_at,
            "updated_at": project.updated_at,
        }

    async def _execute_room_post(self, params: Dict) -> Dict:
        """agent 向自己所在的项目房间发言（report/question/note）。

        成员判据 fail-closed（非成员一律拒——发言是成员资格，不是管理权）；
        治理限频（滑动窗口按发起 agent 计数）防刷屏消耗他人 token；发言落
        RoomStore（room_id=project_id，可回看）并尽力广播（复用 AGENT_REPLY
        通道，零新协议）。
        """
        from neurova.agent.context_firewall import scanInjectionFeatures
        from neurova.collaboration.collaboration_isolation import get_collaboration_manager

        projectId = str(params.get("project_id") or "").strip()
        message = str(params.get("message") or "").strip()
        kind = str(params.get("kind") or "note").strip().lower()
        if not projectId:
            return {"error": "缺少 project_id 参数"}
        if not message:
            return {"error": "缺少 message 参数（消息内容）"}
        if kind not in self._ROOM_POST_KINDS:
            return {"error": f"kind 仅支持 {'/'.join(self._ROOM_POST_KINDS)}，收到: {kind}"}

        userId, agentId = self._agent_identity()
        iso = get_collaboration_manager()
        project = iso.get_project(projectId)
        if project is None:
            return {"error": f"房间不存在: {projectId}", "code": "room_not_found"}
        if not (agentId and project.is_member(agentId)):
            return {"error": f"非房间成员，不可发言: {projectId}", "code": "not_room_member"}

        # 治理限频：滑动窗口（防刷屏消耗他人 token；超限结构化拒绝，不静默丢弃）
        now = time.time()
        with project_governance._roomPostRateLock:
            window = [ts for ts in project_governance._roomPostTimestamps.get(agentId or "", [])
                      if now - ts < self.ROOM_POST_RATE_WINDOW_SECONDS]
            if len(window) >= self.ROOM_POST_RATE_LIMIT_MAX:
                retryAfter = max(
                    round(self.ROOM_POST_RATE_WINDOW_SECONDS - (now - window[0]), 1), 0.1)
                project_governance._auditProjectAction("room_post_rate_limited", projectId, {
                    "agent_id": agentId or "", "kind": kind,
                    "window_seconds": self.ROOM_POST_RATE_WINDOW_SECONDS,
                    "limit": self.ROOM_POST_RATE_LIMIT_MAX,
                }, severity="low")
                return {
                    "error": (f"room_post 触发限频（{self.ROOM_POST_RATE_LIMIT_MAX} 条/"
                              f"{int(self.ROOM_POST_RATE_WINDOW_SECONDS)}s），稍后再发"),
                    "code": "rate_limited", "retry_after_seconds": retryAfter,
                }
            window.append(now)
            project_governance._roomPostTimestamps[agentId or ""] = window

        firewallHits = scanInjectionFeatures(message)
        if firewallHits:
            logger.warning("room_post 命中注入特征（只标记）: %s", firewallHits)

        config = getattr(self._agent, "config", None)
        displayName = str(getattr(config, "name", "") or agentId or "agent")
        meta: Dict[str, Any] = {"kind": kind, "display_name": displayName}
        if firewallHits:
            meta["firewall_hits"] = firewallHits
        from neurova.collaboration.room_store import get_room_store

        get_room_store().append(projectId, "agent", agentId or "", message, meta=meta)
        # 尽力广播（实时刷新；无订阅者时为 no-op，失败不影响已落库消息）
        try:
            import asyncio as _asyncio

            from neurova.collaboration.room_bus import get_room_bus
            from neurova.core.task_tracker import trackBackgroundTask
            from neurova.sync.session_sync_manager import EventType

            payload = {"sender_id": agentId or "", "sender_type": "agent",
                       "content": message, "kind": kind, "display_name": displayName}
            loop = _asyncio.get_running_loop()
            trackBackgroundTask(loop.create_task(
                get_room_bus().publish(projectId, EventType.AGENT_REPLY.value, payload)))
        except Exception as e:  # noqa: BLE001 - 广播失败不影响已落库消息
            logger.debug("room_post 广播失败 (room=%s): %s", projectId, e)

        project_governance._auditProjectAction("room_post", projectId, {
            "agent_id": agentId or "", "kind": kind, "chars": len(message),
            "firewall_hits": firewallHits,
        }, severity="low")
        return {
            "success": True, "room_id": projectId, "kind": kind,
            "sender_id": agentId or "", "firewall_hits": firewallHits,
        }

    async def _execute_continue_subagent(self, params: Dict) -> Dict:
        """P2（工具清单 3.1-3 续）+ H 批补差 + C2 接线：续跑/改需求/fork。

        终态子代理 → 既有复活链（member 会话历史保留、上一段产出衔接、
        治理闸与全新派生同路、权限档只收窄不升级）。
        运行中子代理 → mode=steer 把新指令注入成员会话插话队列（下一工具轮
        生效，尽力而为）；mode=restart 先叫停再按续跑链重派（溯源保留）。
        mode=fork → 经 G3 收敛面派生新分支 run（新会话、原 run 不动）。
        """
        from neurova.agent.swarm import get_swarm_manager
        from neurova.security.permission_mode import (
            inheritedModeScope,
            resolveEffectivePermissionMode,
        )

        subagentId = str(params.get("subagent_id") or "").strip()
        message = str(params.get("message") or "").strip()
        if not subagentId:
            return {"error": "缺少 subagent_id 参数"}
        if not message:
            return {"error": "缺少 message 参数（续跑指令）"}
        # C2 接线：mode 字典扩容——steer/restart（运行中改需求，既有）+
        # resume（终态续跑，缺省行为）/ fork（派生新分支 run，经 G3 收敛面）。
        mode = str(params.get("mode") or "steer").strip().lower()
        if mode not in ("steer", "restart", "resume", "fork"):
            return {"error": "mode 仅支持 steer/restart/resume/fork"}

        swarm = get_swarm_manager()
        session_id = getattr(self._agent, "current_session_id", None)
        with delegatedModeScope(self._agent):
            result = await swarm.updateSubagent(
                subagentId,
                message,
                mode=mode,
                session_id=session_id,
                initiator_agent=self._agent,
                background=bool(params.get("background", False)),
                command_id=str(params.get("command_id") or "").strip() or None,
            )
        return result

    async def _execute_cancel_subagent(self, params: Dict) -> Dict:
        """H 批补差（对照 deepagents cancel_async_task）：父侧叫停运行中的子代理。

        终态以 failed(subagent_cancelled) 落账；已产出的部分报告随失败交接保留；
        派生槽立即释放。仅主代理可用（成员工具面已剔除）。
        """
        from neurova.agent.swarm import get_swarm_manager

        subagentId = str(params.get("subagent_id") or "").strip()
        if not subagentId:
            return {"success": False, "error": "cancel_subagent 需要 subagent_id"}
        return get_swarm_manager().cancelRun(
            subagentId,
            reason=str(params.get("reason") or ""),
            command_id=str(params.get("command_id") or "").strip() or None,
        )

    async def _execute_rollback_subagent(self, params: Dict) -> Dict:
        """C2 接线（G3 收敛面）：把子代理 member 会话回滚到最近检查点。

        机制在 SwarmManager.rollbackSubagent → NeuacpMemberSurface.rollback
        （CheckpointService 事务化恢复：恢复前留 pre-restore 快照、失败自动
        回滚；无检查点/能力未声明诚实失败）。仅主代理可用（成员工具面已剔除）。
        """
        from neurova.agent.swarm import get_swarm_manager

        subagentId = str(params.get("subagent_id") or "").strip()
        if not subagentId:
            return {"success": False, "error": "rollback_subagent 需要 subagent_id"}
        return get_swarm_manager().rollbackSubagent(
            subagentId,
            command_id=str(params.get("command_id") or "").strip() or None,
        )

    async def _execute_list_agents(self, params: Dict) -> Dict:
        """列出可用 Agent（供蜂群派生时挑选执行者）"""
        agents_info = []
        try:
            from neurova.api.endpoints import get_app_state

            state = get_app_state()
            agents = (state or {}).get("agents", {}) or {}
            for aid, agent in agents.items():
                if agent is None:
                    continue
                cfg = getattr(agent, "config", None)
                llm_cfg = getattr(cfg, "llm_config", None)
                agents_info.append(
                    {
                        "agent_id": aid,
                        "name": getattr(cfg, "name", aid),
                        "description": (getattr(cfg, "description", "") or "")[:120],
                        "model": getattr(llm_cfg, "model", "") if llm_cfg else "",
                    }
                )
        except ImportError:
            return {"error": "Agent 注册中心不可用"}
        return {"agents": agents_info, "count": len(agents_info)}

    async def _execute_ask_user(self, params: Dict) -> Dict:
        """向用户弹出构建交互面板并暂停当前步（pending/resume）。

        不在工具调用里死等：返回 `status=paused + interaction_id`，用户回答后
        由 BuildSession 恢复；工具默认 60s 超时不会掐断一次真实等待。
        """
        try:
            from neurova.build_mode import BuildSessionError, get_build_session_manager
            from neurova.core.build_context import getCurrentBuildSessionId

            session_id = str(
                (params or {}).get("build_session_id") or getCurrentBuildSessionId() or ""
            ).strip()
            if not session_id:
                return {
                    "success": False,
                    "error": "ask_user 只在构建会话内可用：缺少 build_session_id",
                }
            manager = get_build_session_manager()
            interaction = manager.ask(
                session_id,
                str(params.get("question") or "").strip(),
                options=params.get("options") or [],
                kind=str(params.get("kind") or "choice"),
                multi=bool(params.get("multi")),
                allow_custom=bool(params.get("allow_custom")),
                why=str(params.get("why") or ""),
                impact=str(params.get("impact") or ""),
                secret_key=str(params.get("secret_key") or ""),
                timeout_seconds=int(params.get("timeout_seconds") or 600),
                chat_session_id=str(self._canvas_session_id() or ""),
            )
            return {
                "success": True,
                "status": "paused",
                "build_session_id": session_id,
                "interaction_id": interaction["interaction_id"],
                "interaction": interaction,
            }
        except BuildSessionError as exc:
            return {"success": False, "error": str(exc), "code": exc.code}
        except Exception as exc:  # noqa: BLE001 - 提问失败要如实返回，不假暂停
            logger.warning("ask_user 创建交互失败: %s", exc)
            return {"success": False, "error": f"ask_user 失败: {exc}"}

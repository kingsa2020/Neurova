"""
BuiltinTools — 内置工具注册器

参数 schema 的数据源在 `builtin_tool_schema_catalog`（本模块再导出同一对象）；
本模块只管注册器、声明位读取与执行函数映射。
被以下模块使用：
- agent_core.py          → BuiltinToolRegistry, get_builtin_tool_params
- agent/tool_executor.py → get_builtin_tool_params
- context/orchestrator.py → get_builtin_tool_params
"""

from neurova.core.logger import get_logger
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from neurova.builtin_tool_schema_catalog import BUILTIN_SCHEMAS as _BUILTIN_SCHEMAS

logger = get_logger(__name__)

# ═══════════════════════════════════════════════════════════════
# U7 工具运行元数据（runtime 声明位）
# ═══════════════════════════════════════════════════════════════
# 语义：schema 条目可携带与 description/parameters 平级的 `runtime` 键，声明
# **执行期契约**：default_timeout_ms（建议超时）、timeout_ms_clamp（钳制域，
# 单源常量 RUNTIME_TIMEOUT_CLAMP_MS）、serializable（结果可稳定序列化）、
# ordered_group（同组调用须保序）、idempotent（重复执行是否安全，U11 重试
# 纪律消费）。
# 声明不进 to_openai_format()（模型可见面零变化）；执行体（ToolExecutor）
# 读取并**单源钳制**——声明越界时以执行体钳制为准，不另立第二份口径。
_RUNTIME_KEY = "runtime"

#: 超时钳制域（毫秒）：低于下界取下界、高于上界取上界（执行体单源钳制）。
RUNTIME_TIMEOUT_CLAMP_MS = (1000, 800000)

#: U7 首批声明（ssh / exec / file 写 / recall 族）——挂在各工具 schema 条目上。
#: default_timeout_ms 与 agent/tool_coordinator.TOOL_TIMEOUTS_S 的既有显式值
#: 对齐（表内无该工具时取其默认 60s），不新造第二套时长口径。
_RUNTIME_FIRST_BATCH: Dict[str, Dict[str, Any]] = {
    # ssh 族
    "computer_ssh_exec": {"default_timeout_ms": 180000, "serializable": True, "ordered_group": False, "idempotent": False},
    # exec 族（execute_code 是 run_code 的分派表别名，无独立 schema 条目，
    # 声明随 run_code 走）
    "exec_command": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": False, "idempotent": False},
    "computer_shell": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": False, "idempotent": False},
    "run_code": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": False, "idempotent": False},
    # file 写族（共享工作区变异，组内保序；overwrite 语义 → 幂等）
    "file_write": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": True, "idempotent": True},
    "file_create": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": True, "idempotent": True},
    "file_edit": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": True, "idempotent": False},
    "file_delete": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": True, "idempotent": True},
    # recall 族（只读召回）
    "recall_history": {"default_timeout_ms": 10000, "serializable": True, "ordered_group": False, "idempotent": True},
    "recall_context_span": {"default_timeout_ms": 10000, "serializable": True, "ordered_group": False, "idempotent": True},
    "recall_query": {"default_timeout_ms": 60000, "serializable": True, "ordered_group": False, "idempotent": True},
    "memory_search": {"default_timeout_ms": 10000, "serializable": True, "ordered_group": False, "idempotent": True},
}

for _toolName, _runtime in _RUNTIME_FIRST_BATCH.items():
    if _toolName in _BUILTIN_SCHEMAS and isinstance(_BUILTIN_SCHEMAS[_toolName], dict):
        _BUILTIN_SCHEMAS[_toolName][_RUNTIME_KEY] = {
            "default_timeout_ms": _runtime["default_timeout_ms"],
            "timeout_ms_clamp": list(RUNTIME_TIMEOUT_CLAMP_MS),
            "serializable": _runtime["serializable"],
            "ordered_group": _runtime["ordered_group"],
            "idempotent": _runtime.get("idempotent", False),
        }
del _toolName, _runtime


def get_builtin_tool_runtime(tool_name: str) -> Optional[Dict[str, Any]]:
    """读取工具的 runtime 运行元数据；未声明 / 非内置返回 None。

    返回**浅拷贝**——调用方改写不污染事实源。
    """
    schema = _BUILTIN_SCHEMAS.get(tool_name)
    if not isinstance(schema, dict):
        return None
    runtime = schema.get(_RUNTIME_KEY)
    return dict(runtime) if isinstance(runtime, dict) else None


def listRuntimeDeclaredTools() -> List[str]:
    """枚举声明了 runtime 的内置工具名（一致性判据的取数口）。"""
    return [
        name
        for name, schema in _BUILTIN_SCHEMAS.items()
        if isinstance(schema, dict) and isinstance(schema.get(_RUNTIME_KEY), dict)
    ]


def clampRuntimeTimeoutMs(value: Any) -> int:
    """把声明超时钳进 RUNTIME_TIMEOUT_CLAMP_MS（执行体单源钳制）。

    非数值输入抛 ValueError——调用方（执行体解析器）据此回落既有超时表，
    不替臆造值编一个"看起来合法"的数。
    """
    lo, hi = RUNTIME_TIMEOUT_CLAMP_MS
    converted = int(value)
    return max(lo, min(hi, converted))


# ═══════════════════════════════════════════════════════════════
# 内置工具执行映射（占位，实际执行逻辑在 ToolExecutor）
# ═══════════════════════════════════════════════════════════════

_BUILTIN_EXEC_MAP: Dict[str, Callable] = {}


def get_builtin_tool_params(tool_name: str) -> Optional[Dict]:
    """
    获取内置工具的参数 schema

    Args:
        tool_name: 工具名称

    Returns:
        工具参数 schema，如果不存在则返回 None
    """
    return _BUILTIN_SCHEMAS.get(tool_name)


# ═══════════════════════════════════════════════════════════════
# 工具声明位
# schema 可携带与 description/parameters 平级的 sandbox_required 布尔键，
# 语义 = "该工具必须在沙箱隔离下执行"。
# 声明位不进入 to_openai_format()（模型可见面零变化），仅供治理与
# 展示面消费；NEUROVA_TOOL_SANDBOX_ENFORCE=1 时治理层强制路由。
# ═══════════════════════════════════════════════════════════════

_SANDBOX_REQUIRED_KEY = "sandbox_required"

# P1-#6 全量打标单源（用户拍板 2026-09-13）：此集合列"结果不可重现"的内置
# 工具（突变/副作用/瞬时快照类）——重放不可能或重放制造新副作用；集合之外
# 一律 True。误标 True 的后果=溢出文件 30 天被清且重放失败丢原文；误标
# False 的后果=会话文件偏大。方向上取"数据保真优先"，故名单从严。
#
# 与 `capability.readOnly`（并行轴）**不合并**：截图/快照是反例——语义只读，
# 却因"重放不回当时画面"必须留在此名单里。两轴各答一个事实，合并会造出一个
# 语义混淆的上帝字段。
#
# 但**单向蕴含**必须成立：声明了写作用域（`readOnly=False`）的工具，结果不可能
# "重放不制造新变更"。反向不成立（只读也可能不可重放），故只钉这一个方向。
#
# **同一只读族内还有两条子语义，各自取数、不得并成一个名单口径**：
#   瞬时快照（截图 / SOM / DOM 快照）― 冻结"当时"的画面与结构，重放取不回那一帧；
#   会话游标（browser_read / browser_dom_read）― 推进同一个页面的分片续读游标
#   （`session_id` 跨调用共享），同参数重放取回同一段文本，属可重放。
# 判据：tests/unit/tools/test_reproducible_flag.py 的
# TestWriteScopedToolsAreNeverReproducible 三面复算（正蕴含 / 反例仍在 / 消费面池），
# 与 tests/unit/tools/test_cross_axis_declarations.py 的
# TestCursorToolsAreADifferentAxis（快照族与游标族在重放轴上必须给出**不同**读数）。
_NON_REPRODUCIBLE_TOOLS = frozenset({
    # P3-14：受限脚本化工作流——重放会重跑脚本里的全部工具副作用，不可重现。
    "run_scripted_workflow",
    # B1：模型自决折叠改写当前会话视图（重放会产出第二次折叠回执），不可重现。
    "context_compress",
    # 任意代码/命令：输出依赖外部状态且可能已产生副作用
    "run_code", "computer_shell", "computer_ssh_exec",
    # git 含写子命令（commit/push/checkout），tool 粒度从严
    "git",
    # 文件/画布/技能写操作：结果即回执，重放制造新变更
    "file_write", "file_create", "file_edit", "file_delete",
    "create_skill", "planning",
    # 调度任务是写共享调度面：重放会建出第二份定时任务
    "schedule_task",
    # 提问会写构建会话交互并暂停当前步，重放会重复打扰用户
    "ask_user",
    # 同步会改进程内共享注册表，重放会重复注册
    "sync_nodes",
    "custom_node_create", "custom_node_update", "custom_node_activate", "custom_node_delete",
    # 工作流定义写操作：重放会再落一版/再回滚一次/重复发布
    "workflow_definition_get", "workflow_definition_update", "workflow_definition_duplicate",
    "workflow_rollback", "workflow_publish", "workflow_execute",
    # 自愈会执行草稿并可能提交目标，重放制造新版本/新画布状态
    "workflow_repair",
    # 批次补偿会回滚多个 surface，重放制造新的版本/删除
    "build_batch_compensate",
    # 产物件：落产物目录并注册 artifact（重放登记出第二份产物与下载口）
    "write_pdf",
    "canvas_add_node", "canvas_connect", "canvas_create", "canvas_remove_node",
    "canvas_move_node", "canvas_set_config", "canvas_layout", "canvas_run",
    "canvas_apply_batch",
    # 桌面/浏览器操作：突变或瞬时快照（截图重放不回当时画面）
    "computer_click", "computer_click_element", "computer_click_mark",
    "computer_click_text", "computer_retry_alternative",
    "computer_type", "computer_scroll", "computer_set_value",
    # 桌面写动作（AD 批补齐）：拖拽/按键/粘贴改共享桌面状态，重放制造新副作用，
    # 与 computer_click/computer_type 同面同判
    "computer_drag", "computer_key", "computer_paste",
    # 2026-12-08 补：声明面 readOnly=False 的三条 CUA 写动作——剪贴板写、拉起 App
    # （落进程/窗口注册）、窗口控制（前台/尺寸），重放都会制造新变更或新进程。
    "computer_clipboard_set", "computer_launch_app", "computer_window_control",
    "computer_doc_edit",
    "computer_screenshot", "computer_som_snapshot", "computer_dom_snapshot",
    "computer_read_text", "computer_find_element", "computer_assert_text_present",
    "computer_verify",
    "computer_point_at",
    # P1-2：远程会话开关/切换重放会再领一台/再切绑定；list 是只读快照，保持可重现
    "computer_remote_open", "computer_remote_select", "computer_remote_clear",
    "computer_remote_close",
    # P2 录制：start/stop 改进程内录制态，stop 还落 neurflow 草稿（重放制造第二份）
    "computer_record_workflow",
    "browser_click", "browser_click_role", "browser_fill_role",
    # ref 寻址族与 role 族同轴：都是对同一页面的突变，重放制造新变更
    "browser_click_ref", "browser_fill_ref",
    "browser_type", "browser_navigate", "browser_screenshot", "browser_dom_snapshot",
    # tab 管理（开/切/关改共享 tab 表与活动指针）与页面脚本（任意 JS 可写页面态）：
    # 重放会制造新 tab/新页面状态；tab_list 只读不入名单
    "browser_tab_open", "browser_tab_switch", "browser_tab_close", "browser_eval",
    # 页面级动作：导航改会话历史、滚动是相对量（重放继续滚）、按键可重复触发页面行为；
    # wait 是同参数同效果的纯等待，属可重现，不入名单
    "browser_back", "browser_forward", "browser_reload", "browser_scroll", "browser_press",
    # 元素交互扩展：select/check 与 fill_role 同轴（改写页面表单状态，重放可能选错/改状态）；
    # hover 悬停同参数同效果（无 DOM 突变），不入名单
    "browser_select", "browser_check",
    # 页面状态面：cookies/storage 是状态写（重放制造新状态）；console 是瞬时缓冲读数
    # （重放时缓冲可能已追加，与 screenshot 同属"只读也不可重放"反例族）
    "browser_cookies", "browser_storage", "browser_console",
    # 采集与扩展：download/pdf 落盘产物（重放登记第二份）；drag/upload 是页面写
    "browser_download", "browser_pdf", "browser_drag", "browser_upload",
    # 环境自举：装内核是环境变更，重放会再改环境
    "browser_install",
    # 会话式 shell：进程输出不可重放（重跑时系统状态已变）
    "exec_command", "write_stdin",
    # 子代理派生：spawn 有副作用
    "spawn_subagent",
    # 固定团队派活（S10）：按名册多路派生，重放制造新一整批子任务
    "dispatch_team",
    # 团队沉淀提议（S10）：重放会重复建审批单/重复写团队
    "propose_team",
    # 项目发起/房间发言（S13）：重放会建出第二个项目/重复投递房间消息
    "project_create",
    "room_post",
    # 子代理续跑：等价一次新派生（member 会话续写 + 邮箱投递），重放制造新运行
    "continue_subagent",
    # 跨 agent 审批链（P3-1）：建单/裁决都改共享审批状态，重放制造第二张审批单
    "request_approval", "decide_subagent_approval",
    # 叫停（H 批补差）：改共享运行状态并终止成员任务，重放制造第二次取消
    "cancel_subagent",
    # 会话回滚（C2 接线）：重放会再生成一份 pre-restore 快照并再次改写 member 会话
    "rollback_subagent",
    # 多步编排：内层步进可能含任意写操作，重放制造新变更
    "orchestrate_tools",
    # 设备桥（2026-11-23 计划 B3）：动作落用户真机——写操作制造设备侧变更，
    # 读操作是外部状态瞬时快照（与 computer_screenshot 同判），重放均不可复现
    "device_open_url", "device_open_app", "device_clipboard_read",
    "device_clipboard_write", "device_app_list", "device_env",
    "device_notification_read",
})

# A2 manifest 投影：快模入口重放会再次执行整批桌面动作，不可重现
from neurova.computer_use.fast_tool_manifest import fastNonReproducibleTools
_NON_REPRODUCIBLE_TOOLS = frozenset(_NON_REPRODUCIBLE_TOOLS | set(fastNonReproducibleTools()))

# 成员工具面剔除集（主 agent 专属工具）——**单一事实源**（教义第 6 条）。
# 消费方两处读同一份声明：swarm.computeSubagentToolAllowlist（白名单派生期剔除）
# 与 ToolExecutor._execute_single_tool 成员门（执行期结构化拒绝，纵深防御）。
# 语义分组：
# - 递归派生/续跑：子代理不得再拉起执行链（孙代理/兄弟续跑）；
# - 审批裁决（P3-1）：子代理不得裁决自己发起的审批单（自己批自己=审批链失效）；
# - 叫停（H 批补差）：子代理不得叫停自己/兄弟的运行；
# - 会话回滚（C2 接线）：子代理不得回滚自己/兄弟的 member 会话；
# - 团队编排三工具（S10）：成员自行派团/立队等于绕过发起者的治理面；
# - 项目/群聊四工具（S13）：成员建项目/房间发言须过主 agent 的治理面。
MAIN_AGENT_ONLY_TOOLS = frozenset({
    "spawn_subagent", "continue_subagent", "decide_subagent_approval",
    "cancel_subagent", "rollback_subagent", "list_teams", "dispatch_team",
    "propose_team", "project_create", "project_list", "project_detail",
    "room_post",
})


def get_registered_tool_names() -> List[str]:
    """内置工具注册名清单（**单源**读侧）。

    字母表类校验（合成器序列、附件提示文案）一律读这一处，不得各自持有
    一份名字表——第二份表就是幻名的温床（教义第 6 条）。
    """
    return sorted(_BUILTIN_SCHEMAS)


def is_builtin_tool_reproducible(tool_name: str) -> bool:
    """内置工具可重现性查询（单源 _NON_REPRODUCIBLE_TOOLS）；未知工具 False。"""
    if tool_name not in _BUILTIN_SCHEMAS:
        return False
    return tool_name not in _NON_REPRODUCIBLE_TOOLS


# ── 动态描述工厂（P2-2 车道D）────────────────────────────────────────────────
# 工具描述需要在暴露给模型时附加运行态上下文（如本租户可见企业数据源的
# schema 摘要）。工厂在 BuiltinTool.to_openai_format() 序列化时求值；描述
# 静态基线仍是 _BUILTIN_SCHEMAS 的唯一一份文案（不因动态化分裂出第二事实源）。
_DESCRIPTION_FACTORIES: Dict[str, Callable[[], str]] = {}


def register_description_factory(tool_name: str, factory: Callable[[], str]) -> None:
    """登记工具描述工厂（每次序列化求值；同名校覆盖）。"""
    _DESCRIPTION_FACTORIES[str(tool_name)] = factory


def _enterpriseDataQueryDescription() -> str:
    """enterprise_data_query 描述 = 静态基线 + 本租户可见数据源 schema 摘要。

    schema 摘要读 schema 目录（连接器 describeSchema 的既有落地面，P1-1 摄取），
    不新造元数据；目录不可用/为空时回退基线（fail-soft，不炸工具暴露面）。
    """
    base = str(_BUILTIN_SCHEMAS.get("enterprise_data_query", {}).get("description") or "")
    try:
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.knowledge.enterprise.schema_catalog import SchemaCatalogStore
        from neurova.knowledge.foundation import get_knowledge_fact_store

        catalog = SchemaCatalogStore(get_knowledge_fact_store())
        tables = catalog.listTables(currentUserTenantId(), limit=100)
        if not tables:
            return base + "\n（当前租户目录暂无已摄取数据源——先完成企业源 schema 目录摄取）"
        bySource: Dict[str, List[str]] = {}
        for row in tables:
            bySource.setdefault(str(row.get("source_id") or ""), []).append(
                "%s(%s列)" % (row.get("table_name"), row.get("column_count")))
        lines = [base, "当前可见数据源 schema 摘要（只读，来自 schema 目录）："]
        for sourceId in sorted(bySource)[:5]:
            lines.append("- source_id=%s 表：%s"
                         % (sourceId, ", ".join(sorted(bySource[sourceId])[:12])))
        return "\n".join(lines)
    except Exception:  # noqa: BLE001 - 目录读面故障不炸工具暴露面，回退基线
        return base


register_description_factory("enterprise_data_query", _enterpriseDataQueryDescription)

# B3（v0 启发）：执行摘要参数——模型自述"进行中/完成态"的 2-6 字动作短语，
# 经 SSE 透传给步骤化时间轴作段标题。单一注入点（to_openai_format），54 个
# 内置工具自动获得；执行层在分发前剥离（不污染真实参数）。
_TASK_NAME_PARAM_DEFS: Dict[str, Any] = {
    "taskNameActive": {
        "type": "string",
        "description": "可选。当前操作的 2-6 字动词短语（如\"读取配置文件\"），用于界面时间轴显示。",
    },
    "taskNameComplete": {
        "type": "string",
        "description": "可选。完成态的 2-6 字短语（如\"已读取配置\"），不带成败语义（成败由结果呈现）。",
    },
}


def get_task_name_param_defs() -> Dict[str, Any]:
    """taskName* 参数定义（单一事实源；BuiltinTool.to_openai_format 注入）。"""
    return _TASK_NAME_PARAM_DEFS


def get_builtin_tool_sandbox_declaration(tool_name: str) -> Optional[bool]:
    """读取工具的 sandbox_required 声明。

    Returns:
        True: 工具声明必须在沙箱下执行
        None: 未声明或声明值非法（缺省=旧行为，调用方不得据此裁决）
    """
    schema = _BUILTIN_SCHEMAS.get(tool_name)
    if not isinstance(schema, dict):
        return None
    value = schema.get(_SANDBOX_REQUIRED_KEY)
    return True if value is True else None


def list_sandbox_required_tools() -> List[str]:
    """枚举声明了 sandbox_required 的内置工具名（治理/展示批量消费）。"""
    return [
        name
        for name, schema in _BUILTIN_SCHEMAS.items()
        if isinstance(schema, dict) and schema.get(_SANDBOX_REQUIRED_KEY) is True
    ]


# ═══════════════════════════════════════════════════════════════
# 工具并行能力声明位（事实源：每个工具自己的 schema）
# ═══════════════════════════════════════════════════════════════
# 语义：schema 可携带与 description/parameters 平级的 `capability` 键，声明该工具
# 的只读性 / 可并发性 / 写作用域（形状与推导在 `core/tool_capability.py`）。
# 未声明 = 最保守（不可并发、不算只读），与改造前的现网行为逐条一致。
# 声明位不进入 to_openai_format()（模型可见面零变化）。
#
# **为什么成员落在这里、而不是集中一份大名单**：能力是"这个工具自身"的属性，
# 定义该工具的 schema 就是它的自然归属。集中一份名单正是被替换掉的那种形态
# （`AGENTS.md` 修复教义第 6 条：单一事实源指"一个事实一处定义"，不是"所有
# 名单塞一个文件"）。
_CAPABILITY_KEY = "capability"

#: 壳方言声明键：工具的**命令文本**是否交给真 shell 解析。
#: 它答的是一件事：`|` / `;` / `&&` 在这份文本里是命令连接符还是普通字符。
#: 判据的**成员**落在这里（各工具声明处），**规则**在
#: `security/governance.py` 的分段审批面；两侧各持一份名单就会像 `exec_command`
#: 那样漂移（它跑真 shell 却不在分段面上，白名单前缀匹配放行了搭便车注入）。
_SHELL_DIALECT_KEY = "shell_dialect"


def get_builtin_tool_capability(tool_name: str):
    """读取内置工具的并行能力声明；未声明/形态非法/非内置一律返回 None。

    本函数只做"取那个声明位"，**解析**交给 `core/tool_capability.parseToolCapability`
    ——内置侧与 MCP 侧共用同一处口径，两处各写一遍就是给同一种输入两个事实。
    """
    from neurova.core.tool_capability import parseToolCapability

    schema = _BUILTIN_SCHEMAS.get(tool_name)
    if not isinstance(schema, dict):
        return None
    return parseToolCapability(schema.get(_CAPABILITY_KEY))


def getBuiltinToolShellDialect(tool_name: str) -> Optional[bool]:
    """读取工具的壳方言声明。

    Returns:
        True: 该工具的命令文本交给真 shell 执行，须走分段审批面
        None: 未声明（代码本体/非 shell 语义），调用方不得据此裁决
    """
    schema = _BUILTIN_SCHEMAS.get(tool_name)
    if not isinstance(schema, dict):
        return None
    return True if schema.get(_SHELL_DIALECT_KEY) is True else None


def listShellDialectTools() -> List[str]:
    """枚举声明了壳方言的内置工具名（分段审批面的**内置取数口**）。"""
    return [
        name
        for name, schema in _BUILTIN_SCHEMAS.items()
        if isinstance(schema, dict) and schema.get(_SHELL_DIALECT_KEY) is True
    ]


def list_declared_capabilities() -> List[str]:
    """枚举**声明了**并行能力的内置工具名（装配期一致性判据的取数口）。"""
    return [
        name
        for name, schema in _BUILTIN_SCHEMAS.items()
        if isinstance(schema, dict) and isinstance(schema.get(_CAPABILITY_KEY), dict)
    ]


# ═══════════════════════════════════════════════════════════════
# 执行语义声明位（两枚布尔键，Issue #271 M5 尾巴）
# ═══════════════════════════════════════════════════════════════
# 语义：schema 可携带与 description/parameters 平级的两个布尔键，各自回答
# **一个**事实，供 `computer_use/runtime_policy.py` 的桌面运行档按声明投影成员：
#
#   arbitrary_command  ― 该工具会把调用者给的文本当命令执行（任意命令执行语义）
#   remote_execution   ― 该工具在**远端**机器上执行动作（不是本机）
#   interactive_desktop ― 该动作会改变**共享桌面**的画面（故动作后补拍有意义）
#
# **为什么必须与 `capability` / `sandbox_required` 分开**（三条轴，各自答一个事实）：
#   `capability.readOnly`      问"两个调用同时跑会不会互踩"（并行轴）
#   `sandbox_required`         问"要不要真隔离执行"（P2-15 沙箱轴）
#   `arbitrary_command`        问"会不会执行任意命令"（桌面高危档）
#   `remote_execution`         问"动作落在本机还是远端"（远端档：进沙箱对它无意义）
#   `interactive_desktop`      问"动作会不会改变共享桌面画面"（动作后补拍面）
# 前两条与后两条当前在 `computer_*` 上成员恰好重合，但那是**巧合**——按教义第 6 条
# 不得把巧合当同源，也不得合并成上帝字段（合并后"去掉沙箱要求"会连带降级高危档）。
# `interactive_desktop` 与前几条的分界更直白：`computer_shell` 有任意命令语义，
# 但它改的是机器状态而不是桌面画面（跑完 shell 去补拍一张本机截图毫无意义）。
# 由 tests/unit/computer_use/{test_desktop_policy_projection,test_action_refresh_declaration}.py
# 把"不合并"钉成活判据。
#
# 声明位不进入 to_openai_format()（模型可见面零变化），仅供裁决面消费。
_ARBITRARY_COMMAND_KEY = "arbitrary_command"
_REMOTE_EXECUTION_KEY = "remote_execution"
_INTERACTIVE_DESKTOP_KEY = "interactive_desktop"

#: 三枚已登记的执行语义声明键（**唯一**登记处；取数口按本表校验未知键）。
_DECLARED_FLAG_KEYS = (
    _ARBITRARY_COMMAND_KEY,
    _REMOTE_EXECUTION_KEY,
    _INTERACTIVE_DESKTOP_KEY,
)


def get_builtin_tool_flags(tool_name: str) -> Dict[str, bool]:
    """读取工具的两枚执行语义声明。

    Returns:
        只含**显式置 True** 的键（未声明 = 缺省 = 不参与裁决，与改造前等价）。
    """
    schema = _BUILTIN_SCHEMAS.get(tool_name)
    if not isinstance(schema, dict):
        return {}
    return {
        key: True for key in _DECLARED_FLAG_KEYS if schema.get(key) is True
    }


def get_builtin_tool_result_budget(tool_name: str) -> Optional[int]:
    """读取工具的逐工具结果预算声明（P1-1）；未声明/非法返回 None（用全局默认）。

    声明位不进入 to_openai_format()（模型可见面零变化），仅供结果出流咽喉
    （tool_executor → maybe_output_ref）消费：结果序列化超过该值 → 落盘
    tool_outputs/ 引用 + 预览。非法声明（负数/非整数/布尔）按未声明处理，
    不炸取数口。
    """
    schema = _BUILTIN_SCHEMAS.get(tool_name)
    if not isinstance(schema, dict):
        return None
    value = schema.get("result_budget_chars")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def listBuiltinToolsWithFlag(flagKey: str) -> List[str]:
    """枚举显式声明了 `flagKey` 的内置工具名（裁决面的**内置取数口**）。

    只为两枚已登记的键取数：未知键返回空列表，不把拼错的键静默当成"无人声明"
    （那样裁决面会悄悄退回空集，而不是响亮点名）。
    """
    if flagKey not in _DECLARED_FLAG_KEYS:
        raise KeyError(f"未登记的执行语义声明键：{flagKey}")
    return [
        name
        for name, schema in _BUILTIN_SCHEMAS.items()
        if isinstance(schema, dict) and schema.get(flagKey) is True
    ]


def register_builtin_exec(tool_name: str, exec_func: Callable):
    """
    注册内置工具的执行函数

    Args:
        tool_name: 工具名称
        exec_func: 执行函数
    """
    _BUILTIN_EXEC_MAP[tool_name] = exec_func


@dataclass
class BuiltinTool:
    """内置工具数据结构"""

    name: str
    description: str
    parameters: Dict[str, Any]
    required: List[str] = field(default_factory=list)
    # P2-15 声明位：True=声明必须在沙箱下执行；None=未声明。
    # 不进入 to_openai_format()，模型可见面零变化。
    sandbox_required: Optional[bool] = None
    # P1-#6（§5.6 定稿）：结果可重现性——True=可用相同参数重放取回原文，
    # 溢出可外移工作区文件；False/None=当时的原文即唯一记录，禁止外移。
    # 不进入 to_openai_format()（模型可见面零变化）；外部注册未声明按
    # False 保守处理（register_tool fail-closed，数据保真优先）。
    reproducible: Optional[bool] = None
    # P2-2 车道D：动态描述工厂（每次序列化求值，如附数据源 schema 摘要）；
    # None=纯静态描述。
    description_factory: Optional[Callable[[], str]] = None

    def to_openai_format(self) -> Dict[str, Any]:
        """转换为 OpenAI function calling 格式。

        B3：统一注入 taskNameActive/taskNameComplete 可选参数（执行摘要，
        直连时间轴 UI）；MCP/Skill 外来 schema 不经此处，自然不受影响。
        注入只落在出口副本上——就地 setdefault 会把展示参数写进
        `_BUILTIN_SCHEMAS` 这个事实源，之后按参数面判定的消费方读到的都是脏值。
        """
        params = self.parameters
        try:
            if isinstance(params, dict) and params.get("type") == "object":
                props = dict(params.get("properties") or {})
                for _pn, _pdef in _TASK_NAME_PARAM_DEFS.items():
                    props.setdefault(_pn, dict(_pdef))
                params = {**params, "properties": props}
        except Exception:  # noqa: BLE001 - 注入失败不阻断工具暴露
            pass
        description = self.description
        if self.description_factory is not None:
            try:
                description = self.description_factory() or self.description
            except Exception:  # noqa: BLE001 - 工厂故障回退静态基线
                description = self.description
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": description,
                "parameters": params,
            },
        }


class BuiltinToolRegistry:
    """内置工具注册器"""

    def __init__(self):
        self._tools: Dict[str, BuiltinTool] = {}
        self._init_default_tools()

    def _init_default_tools(self):
        """初始化默认内置工具"""
        for tool_name, schema in _BUILTIN_SCHEMAS.items():
            tool = BuiltinTool(
                name=tool_name,
                description=schema["description"],
                parameters=schema["parameters"],
                required=schema["parameters"].get("required", []),
                sandbox_required=get_builtin_tool_sandbox_declaration(tool_name),
                reproducible=is_builtin_tool_reproducible(tool_name),
                description_factory=_DESCRIPTION_FACTORIES.get(tool_name),
            )
            self._tools[tool_name] = tool

    def get_tool(self, tool_name: str) -> Optional[BuiltinTool]:
        """获取工具"""
        return self._tools.get(tool_name)

    def list_tools(self) -> List[BuiltinTool]:
        """列出所有工具"""
        return list(self._tools.values())

    def get_tool_names(self) -> List[str]:
        """获取所有工具名称"""
        return list(self._tools.keys())

    def has_tool(self, tool_name: str) -> bool:
        """检查工具是否存在"""
        return tool_name in self._tools

    def execute_tool(self, tool_name: str, params: Dict) -> Any:
        """
        执行工具

        Args:
            tool_name: 工具名称
            params: 工具参数

        Returns:
            执行结果
        """
        if tool_name not in _BUILTIN_EXEC_MAP:
            raise ValueError(f"工具 {tool_name} 没有注册执行函数")

        exec_func = _BUILTIN_EXEC_MAP[tool_name]
        return exec_func(params)

    def register_tool(self, tool: BuiltinTool):
        """注册新工具。

        P1-#6 fail-closed：外部/动态注册未声明 reproducible → 保守判 False
        （不可重放即数据保真优先，大结果不外移工作区文件）；显式声明值保留。
        """
        if tool.reproducible is None:
            tool.reproducible = False
        self._tools[tool.name] = tool

    def is_tool_reproducible(self, tool_name: str) -> bool:
        """查询工具结果可重现性（溢出策略消费点）。未知工具一律 False。"""
        tool = self._tools.get(tool_name)
        if tool is not None:
            return bool(tool.reproducible)
        return is_builtin_tool_reproducible(tool_name)

    def unregister_tool(self, tool_name: str):
        """注销工具"""
        if tool_name in self._tools:
            del self._tools[tool_name]

    def get_tools_by_category(self, category: str) -> List[BuiltinTool]:
        """按类别获取工具（简单实现）"""
        # 这里可以扩展为更复杂的分类逻辑
        tools = []
        for tool in self._tools.values():
            if category in tool.name:
                tools.append(tool)
        return tools

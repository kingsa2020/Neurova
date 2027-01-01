"""桌面与浏览器工具 schema 声明。"""
from typing import Dict

#: 截图/OCR 区域入参（J5）。坐标空间=截图像素（相对虚拟屏左上角），与
#: computer_click 输入一致；多份 schema 共用同一形状，不手抄第二套字段。
_REGION_SCHEMA = {
    "type": "object",
    "description": (
        "可选。截图像素区域（相对虚拟屏左上角，与 computer_click 同一坐标空间）；"
        "越界/零面积会被拒绝。省略=全虚拟屏。"
    ),
    "properties": {
        "x": {"type": "integer", "description": "区域左上角 x（截图像素）"},
        "y": {"type": "integer", "description": "区域左上角 y（截图像素）"},
        "width": {"type": "integer", "description": "区域宽（像素，必须为正）"},
        "height": {"type": "integer", "description": "区域高（像素，必须为正）"},
    },
    "required": ["x", "y", "width", "height"],
}

#: 可选观测帧绑定（RA-1）：坐标/基线动作携带时校验帧新鲜度；省略=既有行为。
_FRAME_ID_SCHEMA = {
    "type": "string",
    "description": "可选。最近一次观测返回的 frame_id；携带时校验帧新鲜度（过期/画面变化/代次失效要求先重新观察）",
}
_BASELINE_FRAME_ID_SCHEMA = {
    "type": "string",
    "description": "可选。动作前基线 frame_id；携带时校验帧新鲜度（过期/画面变化/代次失效拒绝）",
}


COMPUTER_SCHEMAS: Dict[str, Dict] = {
    "computer_screenshot": {
        # 并行能力声明：只读但作用域为共享（整屏/窗口截图，读的是共享桌面的瞬时画面）⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "截取屏幕截图。结果回带 screen 元数据（宽高/DPI scale/虚拟屏原点）与引导信息；region 可按截图像素裁剪（省 token/只看关键区域），返回的 region 为同一坐标空间；UI 元素事实（按钮/输入框/菜单）不要靠反复截图观察，用 computer_dom_snapshot 获取。",
        "parameters": {
            "type": "object",
            "properties": {"region": _REGION_SCHEMA},
            "required": [],
        },
    },
    "computer_click": {
        # 执行语义声明：改变共享桌面的画面（鼠标落点）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面——鼠标与焦点是全局单例，并发点击会互相打断。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "点击屏幕指定位置",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "X 坐标"},
                "y": {"type": "number", "description": "Y 坐标"},
                "button": {"type": "string", "description": "鼠标按钮", "default": "left"},
                "frame_id": {"type": "string", "description": "可选。最近一次 computer_screenshot/computer_som_snapshot 返回的帧 id；携带时校验帧新鲜度，画面已变则拒绝（stale_frame）并要求重新观察"},
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": ["x", "y"],
        },
    },
    "computer_type": {
        # 执行语义声明：改变共享桌面的画面（键盘输入）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面——键盘焦点是全局单例，并发输入会串到对方的窗口。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "键盘输入文本（适合短文本；长文本约 200 字符以上请改用 computer_paste——逐字符键入长文本既慢又易错）",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "输入文本"},
                "interval": {"type": "number", "description": "每字符输入间隔秒数（仅像素兜底路径生效，默认 0.01）"},
                "baseline_frame_id": _BASELINE_FRAME_ID_SCHEMA,
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": ["text"],
        },
    },
    "computer_scroll": {
        # 执行语义声明：改变共享桌面的画面（视口滚动）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面——滚动作用于当前指针位置的全局滚动目标。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "滚动屏幕",
        "parameters": {
            "type": "object",
            "properties": {
                "scroll_x": {"type": "integer", "description": "水平滚动量", "default": 0},
                "scroll_y": {"type": "integer", "description": "垂直滚动量", "default": 0},
                "x": {"type": "integer", "description": "滚动位置横坐标（可选，不传则在当前指针位置滚动）"},
                "y": {"type": "integer", "description": "滚动位置纵坐标（可选，不传则在当前指针位置滚动）"},
                "frame_id": _FRAME_ID_SCHEMA,
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": [],
        },
    },
    # ── 桌面可访问性快照 + 语义操作（观察优先协议，与浏览器侧 dom_snapshot 同构）──
    # 协议：先 computer_dom_snapshot 拿控件树事实，再按 index 语义操作；
    # 像素坐标 computer_click 仅作快照无法表达时的兜底
    "computer_dom_snapshot": {
        # 并行能力声明：只读但作用域为共享（UIA 树快照，读的是共享桌面的瞬时结构）⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【桌面可访问性快照】枚举前台（或指定标题）窗口控件树（index/角色/名称/矩形/可交互/层级）。桌面交互前必先调用，按快照 index 用 computer_click_element/computer_set_value 语义操作，勿盲猜坐标；窗口变化后 generation 递增需重快照。truncated=true 表示节点数或深度不完整；出现 depth_truncated 时树被深度剪枝（observed_max_depth=实际走到的深度，被切元素带 subtree_truncated 标记）——勿把残树当全貌，可对 subtree_truncated 元素用 root_index/root_runtime_id 下钻其子树（新元素 index 续接进缓存），或提高 max_depth/max_nodes 重新观察。skeleton=true 为骨架概览：折叠无名且不可交互的容器（omitted_count 计数），适合密集树先看骨架再下钻。同进程存在菜单/popover/对话框时结果带 surfaces 段（hwnd/kind/title）；该 surface 出现/消失可用 computer_wait_surface 等待，用 surface_hwnd 观察其内容（后续 click_element/set_value 带同一 surface_hwnd 寻址）。",
        "parameters": {
            "type": "object",
            "properties": {
                "window_title": {"type": "string", "description": "可选。目标窗口标题（包含匹配，不区分大小写）；缺省为当前前台窗口"},
                "max_nodes": {"type": "integer", "description": "可选。最多枚举的控件节点数（默认 400）", "minimum": 1},
                "max_depth": {"type": "integer", "description": "可选。控件树最大深度（默认 32）", "minimum": 1},
                "root_index": {"type": "integer", "description": "可选。下钻根元素序号（drill-down，必须来自本窗口已有快照）；提供后只枚举该元素子树，新元素 index 续接进缓存。root 不在已有快照中会被拒绝（ref_not_found）", "minimum": 0},
                "root_runtime_id": {"type": "string", "description": "可选。下钻根元素 runtime_id（优先于 root_index）"},
                "skeleton": {"type": "boolean", "description": "可选。骨架概览模式：折叠无名且不可交互的容器/文本（返回 omitted_count），保留结构根/有名/可交互元素；配合 root_index 下钻使用"},
                "surface_hwnd": {"type": "integer", "description": "可选。目标 surface 的窗口句柄（来自快照 surfaces 段的 hwnd）：快照菜单/popover/对话框自身的控件树；后续 click_element/set_value 带同一 surface_hwnd 寻址"},
            },
            "required": [],
        },
    },
    "computer_click_element": {
        # 执行语义声明：改变共享桌面的画面（语义点击）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面（五级递降链的语义点击）——桌面聚焦与快照代次是全局单例。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按元素点击】按快照 index 点击桌面控件（语义动作→消息直投递降链，默认不抢焦点/不动光标）；generation 过期会被拒绝并提示重新快照。",
        "parameters": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "元素序号（来自 computer_dom_snapshot 快照）"},
                "runtime_id": {"type": "string", "description": "可选。UIA runtime id（跨快照更稳，优先于 index）"},
                "window_title": {"type": "string", "description": "可选。目标窗口标题；缺省为最近快照的前台窗口"},
                "button": {"type": "string", "description": "鼠标按钮 left/right/middle", "default": "left"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；过期会被拒绝"},
                "surface_hwnd": {"type": "integer", "description": "可选。目标 surface 的 hwnd（来自快照 surfaces 段）；与 computer_dom_snapshot 的 surface_hwnd 配套，缺省在普通窗口快照上操作"},
            },
            "required": [],
        },
    },
    "computer_set_value": {
        # 执行语义声明：改变共享桌面的画面（控件赋值）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面（UIA ValuePattern 直写控件）——目标控件与快照代次是全局单例。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按元素赋值】按快照 index 向桌面控件直写文本（UIA ValuePattern，更快更稳且不依赖焦点）；参数须来自 computer_dom_snapshot 快照。",
        "parameters": {
            "type": "object",
            "properties": {
                "value": {"type": "string", "description": "要写入的文本"},
                "index": {"type": "integer", "description": "元素序号（来自 computer_dom_snapshot 快照）"},
                "runtime_id": {"type": "string", "description": "可选。UIA runtime id"},
                "window_title": {"type": "string", "description": "可选。目标窗口标题"},
                "generation": {"type": "integer", "description": "可选。快照 generation"},
                "surface_hwnd": {"type": "integer", "description": "可选。目标 surface 的 hwnd（来自快照 surfaces 段），与对应快照的 surface_hwnd 一致"},
            },
            "required": ["value"],
        },
    },
    # ── SOM 视觉快照 + 编号点击（R3-1，无 UIA 树桌面的语义中间档）──
    "computer_som_snapshot": {
        # 并行能力声明：只读但作用域为共享（SOM 标注快照，读的是共享桌面的瞬时画面）⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【SOM 视觉快照】对无 UIA 树的目标（自绘 UI/游戏/像素流）把截图标注成编号可交互区域图（marks：id/中心/label），用 computer_click_mark 点击。【何时不用】有 UIA 树先 computer_dom_snapshot。",
        "parameters": {
            "type": "object",
            "properties": {
            },
            "required": [],
        },
    },
    "computer_click_mark": {
        # 执行语义声明：改变共享桌面的画面（SOM 编号点击）⇒ 动作后补拍有意义。
        # 补登：它一直就在刷新链上（执行体调 _emit_action_refreshed_screenshot），
        # 而旧的刷新名单没跟着扩——漏登正是本声明位要根修的那条漂移。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面，且读本实例最近一次 SOM 快照的编号表——两处都是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按 SOM 编号点击】点击 computer_som_snapshot 某编号区域中心（id2xy→DPI/多屏坐标链）；编号过期需重新快照。",
        "parameters": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "SOM 编号（来自 computer_som_snapshot 的 marks.id）"},
                "button": {"type": "string", "description": "鼠标按钮 left/right/middle", "default": "left"},
                "frame_id": {"type": "string", "description": "可选。最近一次 computer_som_snapshot 返回的帧 id；携带时校验帧新鲜度，画面已变则拒绝（stale_frame）并要求重新快照"},
            },
            "required": ["index"],
        },
    },
    "computer_list_windows": {
        # 并行能力声明：只读（窗口清单枚举，读共享桌面的瞬时状态）。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【窗口清单】枚举顶层窗口（标题/类名/PID/矩形/前台）。用于定位目标窗口或确认应用在跑。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    "computer_probe": {
        # 并行能力声明：只读聚合探针读共享桌面瞬时状态（四态/窗口/前台/匹配），不落变更。
        "capability": {"readOnly": True, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【只读探针】聚合能力四态/窗口/前台/target_text 匹配与 blockers；只读无副作用，不判定不可行。",
        "parameters": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "可选：按窗口标题/类名包含过滤（不区分大小写）"},
                "window_title": {"type": "string", "description": "可选：目标窗口标题包含匹配；枚举缺失记为 window_not_found blocker"},
                "target_text": {"type": "string", "description": "可选：目标文本；统计 UIA 控件名与 OCR 文本匹配数"},
                "include": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["capabilities", "windows", "foreground", "matches"],
                    },
                    "description": "可选：输出段子集（缺省 capabilities/windows/foreground，带 target_text 时加 matches）",
                },
            },
            "required": [],
        },
    },
    "computer_launch_app": {
        # 执行语义声明：启动应用会改变桌面（可能抢焦点）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 任意命令语义：executable 模式可启动任意本机程序（高风险档）。
        "arbitrary_command": True,
        "sandbox_required": True,
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【启动应用】name=Start Menu 本地化显示名（.lnk 扫描，模糊匹配唯一才启动）；executable=严格路径+args+cwd（argv 分离、无 shell）。多候选/未找到如实拒绝，不猜。启动后窗口是否出现用 computer_list_windows / computer_verify 复核；launch 只证明已提交，不证明窗口已就绪。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Start Menu 显示名（如“记事本”）；与 executable 二选一"},
                "executable": {"type": "string", "description": "可执行文件严格路径；与 name 二选一"},
                "args": {"type": "array", "items": {"type": "string"},
                         "description": "可选。executable 模式的 argv（不含可执行文件本身）"},
                "cwd": {"type": "string", "description": "可选。executable 模式的工作目录"},
            },
            "required": [],
        },
    },
    "computer_window_control": {
        "interactive_desktop": True,
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【窗口控制】activate=恢复并置前窗口（读回前台句柄，未生效如实 suspected_noop）；resize=改窗口矩形（读回 GetWindowRect，不一致 partial）。目标按 hwnd 或窗口标题包含匹配唯一解析；多匹配拒绝（ambiguous_ref）。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["activate", "resize"],
                           "description": "activate=置前；resize=改尺寸/位置"},
                "window_title": {"type": "string", "description": "可选。窗口标题包含匹配（与 hwnd 二选一）"},
                "hwnd": {"type": "integer", "description": "可选。窗口句柄（优先于标题）"},
                "rect": {
                    "type": "object",
                    "description": "resize 必填：{x,y,width,height}（屏幕坐标，x/y 可为负）",
                    "properties": {
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "width": {"type": "integer", "description": "必须为正"},
                        "height": {"type": "integer", "description": "必须为正"},
                    },
                    "required": ["x", "y", "width", "height"],
                },
            },
            "required": ["action"],
        },
    },
    "computer_clipboard_get": {
        # 并行能力声明：只读全局剪贴板（不注入输入；剪贴板是全局单例故不可并行）。
        "capability": {"readOnly": True, "concurrentSafe": False, "writeScopes": ("none",)},
        "description": "【剪贴板读取】读系统剪贴板文本（CF_UNICODETEXT）。用于核对 computer_paste/computer_clipboard_set 写入的内容、或读取用户复制的文本；可能含敏感内容，仅用于当前任务勿回显隐私。非文本内容（文件/图片）返回空串。",
        "parameters": {
            "type": "object",
            "properties": {
                "max_chars": {"type": "integer",
                              "description": "可选。返回文本上限（默认 4096，上限 65536）；超出截断并标记 truncated"},
            },
            "required": [],
        },
    },
    "computer_clipboard_set": {
        # 执行语义声明：写全局剪贴板（共享宿主状态，不改焦点/不注入输入）。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【剪贴板写入】写系统剪贴板文本并读回校验（一致→confirmed，被覆盖→suspected_noop）。用于先备内容再 computer_paste、或给用户/其他应用备文本；写剪贴板会覆盖用户当前内容，谨慎使用。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要写入的文本（空串=清空剪贴板）"},
            },
            "required": ["text"],
        },
    },
    "computer_key": {
        # 执行语义声明：改变共享桌面的画面（全局键盘）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：键盘焦点是全局单例，并发按键会串到对方的窗口。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按键】向桌面发送按键或组合键（如 enter、ctrl+s、alt+f4），repeat 可重复。用于快捷键/确认框/切窗口；别名自动归一（cmd→win、esc→escape 等），键表外键名会被拒绝。",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "按键名或 + 组合键，如 enter / ctrl+s / alt+f4"},
                "repeat": {"type": "integer", "description": "重复次数（默认 1）", "minimum": 1},
                "interval": {"type": "number", "description": "重复间隔秒（默认 0.05）"},
                "baseline_frame_id": _BASELINE_FRAME_ID_SCHEMA,
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": ["key"],
        },
    },
    "computer_paste": {
        # 执行语义声明：改变共享桌面的画面（键盘输入）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：写系统剪贴板+派发 ctrl+v——剪贴板与键盘焦点都是全局单例。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【粘贴】把文本写入系统剪贴板并派发 ctrl+v 到当前焦点控件（比逐字符键入快，适合长文本/特殊字符）。目标控件需已聚焦（可先 computer_click/computer_click_element 聚焦）；粘贴后剪贴板内容即为本文本。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要粘贴的文本"},
                "baseline_frame_id": _BASELINE_FRAME_ID_SCHEMA,
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": ["text"],
        },
    },
    "computer_drag": {
        # 执行语义声明：改变共享桌面的画面（鼠标拖拽）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：鼠标是全局单例，并发拖拽会互相打断。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【拖拽】按截图像素坐标把鼠标从起点拖到终点（默认左键拖拽，时长可调）。坐标口径同 computer_click（截图像素坐标，DPI/多屏换算已内置）。适合滑块/拖放排序/画布类交互。",
        "parameters": {
            "type": "object",
            "properties": {
                "start_x": {"type": "number", "description": "起点 X（截图像素坐标）"},
                "start_y": {"type": "number", "description": "起点 Y（截图像素坐标）"},
                "end_x": {"type": "number", "description": "终点 X（截图像素坐标）"},
                "end_y": {"type": "number", "description": "终点 Y（截图像素坐标）"},
                "duration": {"type": "number", "description": "拖拽时长秒（默认 0.25，过快可能丢事件）"},
                "button": {"type": "string", "description": "鼠标按钮 left/right/middle", "default": "left"},
                "frame_id": _FRAME_ID_SCHEMA,
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": ["start_x", "start_y", "end_x", "end_y"],
        },
    },
    "computer_ssh_exec": {
        # 壳方言声明：command 文本交给真 shell 执行（|/;/&& 是命令连接符），
        # 故它必须走分段审批面（成员资格收口到本声明，见 governance.listSegmentedShellTools）。
        "shell_dialect": True,
        # 执行语义声明：把 command 文本当命令在远端机器上执行——
        # 高危档（任意命令）与远端档的成员资格均由本处声明推导，
        # 桌面档不另持手写名单（见 computer_use/runtime_policy.py）。
        "arbitrary_command": True,
        "remote_execution": True,
        # 并行能力声明：在远端机器执行命令——共享远端会话与凭据分桶，输出经同一终端面板渲染。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【SSH 远程命令】经 SSH 在远程 Linux/macOS 执行命令，返回 stdout/stderr/退出码，操作在终端窗口展示。host 必填，凭据从 SSH 配置读取（platform=ssh）。【何时不用】本机 computer_shell；数据处理 run_code。",
        "sandbox_required": True,
        "parameters": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "目标主机（IP 或域名）"},
                "command": {"type": "string", "description": "要在远端执行的命令"},
                "user": {"type": "string", "description": "可选。SSH 用户名（缺省用凭据配置）"},
                "port": {"type": "integer", "description": "可选。SSH 端口，默认 22"},
                "timeout": {"type": "number", "description": "可选。命令超时秒，默认 60"},
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": ["host", "command"],
        },
    },
    "computer_shell": {
        # 壳方言声明：command 文本交给真 shell 执行（|/;/&& 是命令连接符），
        # 故它必须走分段审批面（成员资格收口到本声明，见 governance.listSegmentedShellTools）。
        "shell_dialect": True,
        # 执行语义声明：把 command 文本当命令在**本机**执行——有任意命令语义，
        # 但动作落本机（非远端），故只声明前者。
        "arbitrary_command": True,
        # 并行能力声明：在用户计算机上执行 shell 命令——共享宿主机状态与终端面板。
        # 超时处置 KILL：同 exec_command，放弃即须终止那个 shell 进程。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",),
                       "timeoutDisposition": "kill"},
        "description": "【Shell 命令】在用户计算机执行 shell 命令（Windows 经 cmd.exe /c）：进程/服务、环境变量、批量文件整理、装依赖。cmd 不认单引号，含空格/特殊字符的路径参数必须双引号。默认超时 30 秒，长任务用 timeout 参数（1..600 秒）；超过 600 秒或需要持续交互的用 exec_command。默认工作目录=agent 工作区（相对 workdir 锚定工作区）；PATH 前置项目 .venv（python/pip 用项目环境；项目脚本/计算仍用 run_code）。打开本地文件/网页预览用 browser_tab_open（file://）或 start/explorer（已转系统打开，不按退出码判成败）。【何时不用】数据处理/计算用 run_code（数值禁止心算），抓网页用 web_fetch。",
        "sandbox_required": True,
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "shell 命令（Windows 下为 cmd.exe 语法，字符串参数用双引号包裹）"},
                "timeout": {"type": "integer", "description": "可选。执行超时秒数（1..600），默认 30；超时后进程树被杀并显式报 timed_out。长任务/持续交互改用 exec_command", "minimum": 1, "maximum": 600, "default": 30},
                "workdir": {"format": "path", "type": "string", "description": "工作目录（相对路径锚定 agent 工作区；缺省为工作区根）"},
                "operation_id": {"type": "string", "description": "【幂等】可选操作 ID（如 op-<uuid>）：同一 ID+同参数重入返回缓存结果（cached=true，不再执行）；同 ID 不同参数将被拒绝（operation_conflict）。上次结果不确定（中断/失败）后重发同一操作时必须携带"},
            },
            "required": ["command"],
        },
    },
    "computer_wait": {
        # 并行能力声明：观察类（只截图不动输入），与 computer_screenshot 同判。
        "capability": {"readOnly": True, "concurrentSafe": False, "writeScopes": ("none",)},
        "description": "【等待画面】等待桌面画面满足条件再继续：condition=changed（画面出现变化，如弹窗出现/应用启动）或 stable（连续 stable_ms 无变化，如加载完成）。返回时附最新一帧（含 frame_id，可直接对它下坐标，不必再截一次屏）。注意：视觉匹配不是动作生效的因果确认，控件事实请用 computer_dom_snapshot 复核；【何时不用】浏览器页面内的等待用 browser_wait（DOM 条件更精确）。",
        "parameters": {
            "type": "object",
            "properties": {
                "condition": {"type": "string", "enum": ["changed", "stable"],
                              "description": "等待条件：changed=画面出现变化；stable=画面连续 stable_ms 无变化"},
                "stable_ms": {"type": "integer",
                              "description": "stable 条件的稳定时长（毫秒，默认 500）"},
                "timeout_ms": {"type": "integer",
                               "description": "最长等待（毫秒，默认 5000，上限 25000）；超时如实返回 matched=false 与当前画面，不会自动重试"},
                "region": {"type": "object",
                           "description": "可选监测区域 {x,y,width,height}（截图像素坐标）；只监测该区域，区域外变化不触发"},
                "poll_interval_ms": {"type": "integer",
                                     "description": "采样间隔（毫秒，默认 250）"},
            },
            "required": ["condition"],
        },
    },
    "computer_wait_surface": {
        # 并行能力声明：观察类（只读无障碍 surface 清单，不动输入），与快照同判。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【等待 surface】UIA 轮询等菜单/popover/对话框出现（kind=menu/popover/dialog/any）；返回 hwnd/kind/title，可传给 computer_dom_snapshot 的 surface_hwnd 观察；超时如实 matched=false。",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["menu", "popover", "dialog", "any"],
                         "description": "要等待的 surface 种类：menu=菜单；popover=浮层/工具窗；dialog=对话框；any=任意非普通窗口"},
                "window_title": {"type": "string", "description": "可选。目标窗口标题（包含匹配）；缺省取前台窗口所属进程"},
                "pid": {"type": "integer", "description": "可选。目标进程 PID（优先于 window_title）"},
                "timeout_ms": {"type": "integer", "description": "最长等待（毫秒，默认 5000，上限 25000）"},
            },
            "required": ["kind"],
        },
    },
    "computer_wait_element": {
        "capability": {"readOnly": True, "concurrentSafe": False, "writeScopes": ("none",)},
        "description": "【等待控件】轮询语义控件树（UIA/AX/AT-SPI）直到指定角色/名称的元素出现（expect=present）或消失（expect=absent）。用于等弹窗/按钮/输入框出现，比反复快照省 token；缺省前台窗口时先读聚焦子树再回落全树快照，轮询间隔自适应从短起步退避到 poll_interval_ms；超时如实返回 matched=false 与最后错误。窗口标题可选（缺省前台窗口）。",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "控件角色（如 button/edit/menuitem）"},
                "name": {"type": "string", "description": "控件名；缺省不按名过滤"},
                "exact": {"type": "boolean", "description": "可选。name 完全相等（缺省包含匹配）"},
                "ignore_case": {"type": "boolean", "description": "可选。true=忽略大小写"},
                "expect": {"type": "string", "enum": ["present", "absent"],
                           "description": "present=等出现（默认）；absent=等消失"},
                "window_title": {"type": "string", "description": "可选。目标窗口标题；缺省前台窗口"},
                "timeout_ms": {"type": "integer", "description": "最长等待毫秒（默认 5000，上限 25000）"},
                "poll_interval_ms": {"type": "integer", "description": "快照轮询上限毫秒（默认 250，下限 100；前几轮自适应缩短）"},
            },
            "required": [],
        },
    },
    "computer_read_text": {
        # 并行能力声明：观察类（截图+OCR，不改桌面），与快照同判。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【屏幕文本读取】对当前桌面截图做 OCR，返回文本块（text/bbox/confidence，按阅读顺序）与整屏文本。适合无 UIA 树/自绘界面/远程来宾画面；bbox 是截图像素坐标（可直接给 computer_click 或 computer_click_text 用）；region 可只识别指定截图像素区域，bbox 仍回加为截图像素绝对坐标。【何时不用】有控件树时优先 computer_dom_snapshot（语义更准、token 更省）。",
        "parameters": {"type": "object", "properties": {"region": _REGION_SCHEMA}, "required": []},
    },
    "computer_find_element": {
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【按文本找元素】OCR 找屏幕上包含指定文本的块，返回 matches（bbox/center/confidence），不点击。exact=true 为完全相等，否则包含匹配；ignore_case 控制大小写。用 computer_click_text 直接点击。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要查找的可见文本"},
                "exact": {"type": "boolean", "description": "可选。true=完全相等；缺省包含匹配"},
                "ignore_case": {"type": "boolean", "description": "可选。true=忽略大小写"},
                "limit": {"type": "integer", "description": "可选。最多返回匹配数（默认 5）", "minimum": 1},
                "region": _REGION_SCHEMA,
            },
            "required": ["text"],
        },
    },
    "computer_click_text": {
        # 执行语义声明：OCR 中心坐标点击会改变共享桌面。
        "interactive_desktop": True,
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按文本点击】OCR 找屏幕上的可见文本，点其中心（坐标链与 computer_click 同源，会移动真实光标）。文本可能 OCR 误识，找不到时换 text 或先用 computer_find_element/computer_read_text 核对；也可用 computer_retry_alternative 提供备选。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要点击的可见文本"},
                "exact": {"type": "boolean", "description": "可选。true=完全相等；缺省包含匹配"},
                "ignore_case": {"type": "boolean", "description": "可选。true=忽略大小写"},
                "match_index": {"type": "integer", "description": "可选。命中多个时选第几个（默认 0）", "minimum": 0},
                "button": {"type": "string", "description": "鼠标按钮 left/right/middle", "default": "left"},
                "frame_id": _FRAME_ID_SCHEMA,
            },
            "required": ["text"],
        },
    },
    "computer_wait_text": {
        "capability": {"readOnly": True, "concurrentSafe": False, "writeScopes": ("none",)},
        "description": "【等待文本】轮询 OCR 直到指定文本出现（expect=present）或消失（expect=absent），超时如实返回 matched=false 与最后命中。用于等弹窗/加载完成/提示消失，比反复截图循环省 token；不是像素差分，也不做因果确认。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "等待的可见文本"},
                "expect": {"type": "string", "enum": ["present", "absent"],
                           "description": "present=等出现（默认）；absent=等消失"},
                "exact": {"type": "boolean", "description": "可选。true=完全相等；缺省包含匹配"},
                "ignore_case": {"type": "boolean", "description": "可选。true=忽略大小写"},
                "timeout_ms": {"type": "integer", "description": "最长等待毫秒（默认 5000，上限 25000）"},
                "poll_interval_ms": {"type": "integer", "description": "OCR 轮询上限毫秒（默认 300，下限 100；前几轮自适应缩短）"},
                "region": _REGION_SCHEMA,
            },
            "required": ["text"],
        },
    },
    "computer_assert_text_present": {
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【断言文本】立即 OCR 检查文本是否在屏幕上，返回 present=true/false 与首个匹配；不轮询、不点击。作为下一步动作前的条件检查（如确认删除弹窗已出现）。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要断言的可见文本"},
                "exact": {"type": "boolean", "description": "可选。true=完全相等；缺省包含匹配"},
                "ignore_case": {"type": "boolean", "description": "可选。true=忽略大小写"},
                "region": _REGION_SCHEMA,
            },
            "required": ["text"],
        },
    },
    "computer_verify": {
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【动作后验证】按条件轮询到超时：OCR 文本出现/消失/完全匹配、窗口标题包含/相等、语义控件存在。返回 allPassed 与逐条件结果；allPassed=false 时按 detail 决定下一步。allPassed=true 且传 resolves 时清除这些 action_id 的未核实记录（完成前清账）。文本条件依赖 OCR，OCR 不可用时如实报 ocr_unavailable，不假装通过。",
        "parameters": {
            "type": "object",
            "properties": {
                "conditions": {
                    "type": "array",
                    "description": "条件数组；type 支持 text_present/text_absent/text_present_exact/window_title_contains/window_title_equals/element_present",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string",
                                     "enum": ["text_present", "text_absent", "text_present_exact",
                                              "window_title_contains", "window_title_equals",
                                              "element_present"]},
                            "value": {"type": "string", "description": "文本/窗口标题条件的目标值"},
                            "role": {"type": "string", "description": "element_present：控件角色（如 button）"},
                            "name": {"type": "string", "description": "element_present：控件名（包含匹配）"},
                            "exact": {"type": "boolean", "description": "element_present：名字完全相等"},
                            "ignore_case": {"type": "boolean", "description": "文本条件忽略大小写"},
                        },
                        "required": ["type"],
                    },
                },
                "window_title": {"type": "string", "description": "可选。element_present 的快照窗口标题；缺省前台窗口"},
                "timeout_ms": {"type": "integer", "description": "最长验证毫秒（默认 3000，上限 25000）"},
                "poll_interval_ms": {"type": "integer", "description": "轮询间隔毫秒（默认 300，下限 100）"},
                "resolves": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选。allPassed=true 时要清除的未核实动作标识（action_id 或 computer_status.unverified_recent[].key）",
                },
            },
            "required": ["conditions"],
        },
    },
    "computer_history": {
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("none",)},
        "description": "【桌面动作历史】读当前用户近期的 CUA 审计台账（tool/session/agent/成功与否过滤），返回时间、路线、效果、拒绝码、目标等。用于复盘上一轮操作、定位失败前一步；只读，不新建记忆库。",
        "parameters": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "description": "可选。按工具名过滤（如 computer_click_element）"},
                "agent_id": {"type": "string", "description": "可选。按 agent 过滤"},
                "session_id": {"type": "string", "description": "可选。按会话过滤"},
                "since_seconds": {"type": "integer", "description": "可选。最近多少秒内（缺省不限）"},
                "success": {"type": "boolean", "description": "可选。只看成功/失败"},
                "needs_human": {"type": "boolean", "description": "可选。只看需要人工介入"},
                "limit": {"type": "integer", "description": "最多返回条数（默认 50，上限 200）"},
            },
            "required": [],
        },
    },
    "computer_status": {
        # 并行能力声明：只读控制态（暂停/租约/在场/授权），不碰桌面。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("none",)},
        "description": "【桌面控制态】只读：暂停位/租约持有者/用户在场与前台授权剩余；不改变状态。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    "computer_action_status": {
        # 并行能力声明：只读账本查询（不碰桌面/输入），与历史读面同判。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("none",)},
        "description": "【动作收据查询】按 action_id（工具结果回带的请求级 call ID）或 journal_id 查询持久工具账本的一条收据：status/effect/error_class/replay_count/结果预览。用于结果未知后先核对上一单，再决定重新观察或换路径；禁止换 action_id 盲目重放。未找到不代表未执行（只读工具不记账/跨用户/已清理）。",
        "parameters": {
            "type": "object",
            "properties": {
                "action_id": {"type": "string",
                              "description": "可选。工具结果回带的请求级 call ID"},
                "journal_id": {"type": "integer",
                               "description": "可选。工具结果回带的账目主键；与 action_id 二选一"},
            },
            "required": [],
        },
    },
    "computer_record_workflow": {
        "capability": {"readOnly": True, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【录制桌面工作流】start 开始录制后续成功的桌面/浏览器变更动作（只读观察不录）；stop 把步骤写成 neurflow 工作流草稿——回放走既有 workflow_execute 的 builtin:agent 节点，每步重新观察界面后执行，不另造录制/回放引擎；status 查看已录动作数；cancel 丢弃。草稿属主私有、含录制时的输入文本，发布前请审阅。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "status", "stop", "cancel"],
                    "description": "start 开始/重置；status 查看；stop 生成工作流草稿；cancel 丢弃",
                },
                "name": {"type": "string", "description": "工作流名称（stop 时使用，缺省按时间生成）"},
                "limit": {"type": "integer", "description": "最多录制动作数（1-500，默认 500）"},
            },
            "required": ["action"],
        },
    },
    "computer_remote_open": {
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【打开远程桌面】从会话池领用来宾桌面并绑定当前 CUA 会话；多机用 computer_remote_select 切换；失败如实报 provider 错误。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    "computer_remote_list": {
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【远程会话清单】列出当前用户已打开的远程桌面会话与当前绑定 active_session_id。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    "computer_remote_select": {
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【切换远程会话】把 session_id 绑定为当前 CUA 会话（仅本用户会话）。",
        "parameters": {
            "type": "object",
            "properties": {"session_id": {"type": "string", "description": "computer_remote_open/list 返回的会话 id"}},
            "required": ["session_id"],
        },
    },
    "computer_remote_clear": {
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【回到本机】解除当前远程会话绑定，后续 CUA 工具回到本机桌面；不关闭已打开的远程会话。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    "computer_remote_close": {
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【关闭远程会话】关闭并归还指定 session_id（若它是当前绑定则先解绑）。",
        "parameters": {
            "type": "object",
            "properties": {"session_id": {"type": "string", "description": "要关闭的会话 id"}},
            "required": ["session_id"],
        },
    },
    "computer_failure_memory": {
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("none",)},
        "description": "【失败记忆】读当前用户近期 CUA 审计，按 工具+拒绝码+路线 聚合失败模式；只读既有台账。",
        "parameters": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "可选。按 agent 过滤"},
                "session_id": {"type": "string", "description": "可选。按会话过滤"},
                "since_seconds": {"type": "integer", "description": "可选。最近多少秒内（缺省不限）"},
                "scan_limit": {"type": "integer", "description": "扫描的最近失败条数（默认 1000，上限 5000）"},
                "limit": {"type": "integer", "description": "返回的失败模式数（默认 20，上限 100）"},
            },
            "required": [],
        },
    },
    "computer_retry_alternative": {
        "interactive_desktop": True,
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【备选动作重试】按顺序执行备选点击（tool 仅限 computer_click_text/computer_click/computer_click_element），每次用 success_conditions 验证，首个通过即返回。用于 OCR 误识或元素不稳定时提供多条路径；不开放任意工具递归，审批/权限类拒绝立即停止。",
        "parameters": {
            "type": "object",
            "properties": {
                "attempts": {
                    "type": "array",
                    "description": "备选动作数组（最多 8 个）",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string",
                                     "enum": ["computer_click_text", "computer_click", "computer_click_element"]},
                            "params": {"type": "object", "description": "该动作的参数（与被调工具同 schema）"},
                        },
                        "required": ["tool", "params"],
                    },
                },
                "success_conditions": {
                    "type": "array",
                    "description": "每次尝试后的验证条件（同 computer_verify 的 conditions）；缺省=动作成功即通过",
                    "items": {"type": "object"},
                },
                "verify_timeout_ms": {"type": "integer", "description": "每次验证的毫秒上限（默认 2000）"},
            },
            "required": ["attempts"],
        },
    },
}
BROWSER_SCHEMAS: Dict[str, Dict] = {
    # ── 浏览器操作工具──
    # 执行过程的页面截图会实时推送到聊天页的电脑操作分屏面板
    "browser_navigate": {
        # 并行能力声明：驱动同一个内置浏览器实例——页面是共享态，并发导航会互相顶掉对方的页。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【浏览器导航】在内置自动化浏览器打开 URL——工具阶梯最重档，仅当 web_search/web_fetch 搞不定（交互/登录/JS 渲染）才用。打开后可 extract_text/click/type/screenshot。【何时不用】静态页直接 web_fetch；站内搜索用 web_search 等垂直工具。",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要访问的完整 URL（含 https://）"},
            },
            "required": ["url"],
        },
    },
    "browser_click": {
        # 并行能力声明：驱动同一个内置浏览器实例——并发点击会互相打断对方的页面动作。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【浏览器点击】点击当前页面上的元素。selector 支持 CSS 选择器或 Playwright 的 text= 文本定位；也可只传 text 按可见文本查找（如'登录'按钮）。",
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "CSS 选择器（如 #submit-btn、a.login）"},
                "text": {"type": "string", "description": "按可见文本匹配元素（selector 的替代方案）"},
            },
            "required": [],
        },
    },
    "browser_type": {
        # 并行能力声明：驱动同一个内置浏览器实例——并发输入会串到对方的焦点元素。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【浏览器输入】向页面输入框填写文本。先清空原内容再输入，适合搜索框、表单、登录框等。",
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "目标输入框的 CSS 选择器"},
                "text": {"type": "string", "description": "要输入的文本"},
            },
            "required": ["selector", "text"],
        },
    },
    "browser_screenshot": {
        # 并行能力声明：语义只读但作用域为共享（取同一浏览器实例的瞬时画面）⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【浏览器截图】截取当前浏览器页面的画面。截图会实时显示在聊天页的电脑操作面板中，并返回页面标题和 URL。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    "browser_extract_text": {
        # 并行能力声明：语义只读但作用域为共享（读同一浏览器实例的当前页正文，并发会拿到对方翻页后的中间态）
        # ⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【浏览器提取文本】提取当前页面正文文字（阅读/总结/搜索结果）。先 browser_navigate 打开页面。【何时不用】长文分片用 browser_dom_read；静态页直接 web_fetch。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    # ── 可访问性快照 + role 定位（观察优先协议）──
    # 协议：先 browser_dom_snapshot 拿结构化页面事实，再从快照里取 role+name 交互；
    # 快照已包含目标信息时禁止用 evaluate/HTML 探索；禁止猜测 CSS 选择器
    "browser_dom_snapshot": {
        # 并行能力声明：语义只读但作用域为共享（aria 快照读同一浏览器实例的当前页与代次游标）⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【页面可访问性快照】取当前页面 aria 树（角色/名称）。交互前必先调用，从快照拿 role/name 再 click_role/fill_role 定位，勿盲猜选择器。超上限时跨全树等距折叠并如实上报 folded 计数；要完整正文用 browser_dom_read。",
        "parameters": {
            "type": "object",
            "properties": {
                "generation": {"type": "integer", "description": "可选。持有的页面代数；页面已变化时返回过期错误提示重新快照"},
                "max_nodes": {"type": "integer", "description": "可选。最多保留的快照节点数；**不传则不裁剪**（无默认值）", "minimum": 1},
                "max_depth": {"type": "integer", "description": "可选。快照树最大深度；**不传则不限深度**（无默认值）", "minimum": 1},
            },
            "required": [],
        },
    },
    "browser_click_role": {
        # 并行能力声明：驱动同一个内置浏览器实例（按 ARIA 角色定位）——页面与代次是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按角色点击】通过 ARIA 角色和可访问名称点击页面元素（如 role=button, name=登录）。参数必须来自 browser_dom_snapshot 快照中的事实，不要编造。元素不可点击或页面已变化（generation 过期）时返回错误说明。",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "ARIA 角色（button/link/textbox/checkbox 等，来自快照）"},
                "name": {"type": "string", "description": "可访问名称（来自快照，如按钮文字）"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；页面被外部操作导航过后会拒绝并提示重新快照"},
            },
            "required": ["role"],
        },
    },
    "browser_fill_role": {
        # 并行能力声明：驱动同一个内置浏览器实例（按 ARIA 角色写入）——页面与代次是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按角色输入】通过 ARIA 角色和可访问名称定位输入框并填写文本（如 role=textbox, name=用户名）。参数必须来自 browser_dom_snapshot 快照；text 传空串表示清空输入框。",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "ARIA 角色（textbox/searchbox 等，来自快照）"},
                "name": {"type": "string", "description": "可访问名称（来自快照，如输入框标签）"},
                "text": {"type": "string", "description": "要填写的文本（空串=清空）"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；页面已变化时会拒绝并提示重新快照"},
            },
            "required": ["role", "text"],
        },
    },
    # ── ref 一等寻址（T-08）：同名元素的唯一出路 ──
    # 为什么必须有它：`get_by_role` 遇重名是 strict mode 硬失败，而真页的重名率实测 56%
    # （MDN 一页 618 条可交互行去重后 429）。没有 ref，`smart-click` 的 409 只能把候选
    # 列出来却动不了；有了它，模型可以照着候选里的 `[eN]` 直接点第 k 个。
    # D-2：参数面只有 ref/generation（fill 另有 text），不提供 selector/xpath——不给模型
    # 留一条绕开快照事实去猜选择器的路。
    "browser_click_ref": {
        # 并行能力声明：驱动同一个内置浏览器实例（按快照编号定位）——编号表、页面与代次是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按快照编号点击】点击快照正文标 `[eN]` 的元素（role+name 无法唯一化、smart-click 回 409 列候选时用）。编号仅本次快照内有效，页面一变即失效；自证不符时拒绝发动作。",
        "parameters": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "快照行尾的编号（形如 e3，必须来自最近一次 browser_dom_snapshot）"},
                "generation": {"type": "integer", "description": "可选。该快照返回的 generation；跨代即拒绝并提示重新快照"},
            },
            "required": ["ref"],
        },
    },
    "browser_fill_ref": {
        # 并行能力声明：驱动同一个内置浏览器实例（按快照编号写入）——编号表、页面与代次是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按快照编号输入】在 browser_dom_snapshot 正文里标了 `[eN]` 的输入元素中填写文本。失效、自证与拒绝语义同 browser_click_ref；text 传空串表示清空。",
        "parameters": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "快照行尾的编号（形如 e5，须指向 textbox/searchbox 一类可输入元素）"},
                "text": {"type": "string", "description": "要填写的文本（空串=清空）"},
                "generation": {"type": "integer", "description": "可选。该快照返回的 generation；跨代即拒绝并提示重新快照"},
            },
            "required": ["ref", "text"],
        },
    },
    # ── 多标签页管理（底层 PlaywrightBackend.open/list/switch/close_target 的工具面）──
    # 每个 tab 持独立 generation 游标；切回旧 tab 后，旧 tab 的快照事实仍按它自己的代次校验。
    "browser_tab_open": {
        # 并行能力声明：驱动同一个内置浏览器实例（新开 tab 并激活）——tab 表与活动指针是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【新开标签页】新开并激活一个浏览器标签页，可顺带导航。用于需同时保持多页面的任务；每标签页独立 generation，交互前仍需 dom_snapshot。【何时不用】单页任务直接 browser_navigate；静态读取 web_fetch。",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "可选。新标签页要打开的 URL；省略则打开空白页"},
            },
            "required": [],
        },
    },
    "browser_tab_list": {
        # 并行能力声明：读共享浏览器实例的 tab 表（瞬时态）。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【列出标签页】列出当前浏览器的全部标签页（target_id、URL、是否活动、generation）。需要切换或关闭某个标签页时，先用本工具拿 target_id，再调 browser_tab_switch / browser_tab_close。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    "browser_tab_switch": {
        # 并行能力声明：改共享浏览器实例的活动 tab 指针。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【切换标签页】把指定 target_id 的标签页设为活动页，此后 browser_* 交互都作用于它；可带 generation 校验。切换后需重新 browser_dom_snapshot。",
        "parameters": {
            "type": "object",
            "properties": {
                "target_id": {"type": "string", "description": "目标标签页 ID（来自 browser_tab_list）"},
                "generation": {"type": "integer", "description": "可选。该标签页的代数；与当前不符时拒绝切换"},
            },
            "required": ["target_id"],
        },
    },
    "browser_tab_close": {
        # 并行能力声明：改共享浏览器实例的 tab 表与活动指针。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【关闭标签页】关闭指定 target_id 的标签页。关闭活动页时自动回落到剩余的第一个标签页；全部关闭后需重新 browser_navigate 或 browser_tab_open。可携带 generation 做新旧校验。",
        "parameters": {
            "type": "object",
            "properties": {
                "target_id": {"type": "string", "description": "要关闭的标签页 ID（来自 browser_tab_list）"},
                "generation": {"type": "integer", "description": "可选。该标签页的代数；与当前不符时拒绝关闭"},
            },
            "required": ["target_id"],
        },
    },
    # ── 页面脚本逃逸舱（快照协议覆盖不到的读取/轻操作）──
    "browser_eval": {
        # 并行能力声明：在共享浏览器实例的当前页执行任意 JS——页面态是共享的。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        # 任意命令执行语义（与 computer_shell 同档）：脚本文本由调用方给，页面里执行。
        "arbitrary_command": True,
        "description": "【执行页面脚本】在当前页面执行 JavaScript 并返回 JSON 可序列化结果，用于快照协议覆盖不到的读取（localStorage/页面变量）。【何时不用】优先 dom_snapshot＋role/ref 定位；抓正文用 browser_read/web_fetch。脚本出错如实返回。",
        "parameters": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "要执行的 JavaScript 表达式或函数体（在页面上下文中 evaluate）"},
            },
            "required": ["script"],
        },
    },
    # ── 页面级动作（P2 批A）：导航补全/等待/滚动/按键 ──
    # 底层走 PlaywrightBackend.go_back/go_forward/reload_page/wait_for/scroll_by/press_key；
    # 导航类动作使活动页快照事实失效（generation 递增），交互前须重新 dom_snapshot。
    "browser_back": {
        # 并行能力声明：驱动同一个内置浏览器实例的会话历史——历史游标是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【浏览器后退】回退到本次会话的上一个页面（等价浏览器后退键）。导航使当前页快照事实失效（generation 递增），后续交互前需重新 browser_dom_snapshot。已在会话第一个页面时诚实报错「无后退历史」。【何时不用】刚 browser_navigate 打开的第一个页面没有可退历史。",
        "parameters": {
            "type": "object",
            "properties": {
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": [],
        },
    },
    "browser_forward": {
        # 并行能力声明：驱动同一个内置浏览器实例的会话历史——历史游标是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【浏览器前进】前进到本次会话退回前的下一个页面（等价浏览器前进键）。失效语义同 browser_back；已在最新页面时诚实报错「无前进历史」。",
        "parameters": {
            "type": "object",
            "properties": {
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": [],
        },
    },
    "browser_reload": {
        # 并行能力声明：驱动同一个内置浏览器实例的当前页——页面与代次是共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【刷新页面】重新加载当前活动页（等价浏览器刷新键）。页面内未保存的表单输入会丢失；导航使快照事实失效（generation 递增），交互前需重新 browser_dom_snapshot。",
        "parameters": {
            "type": "object",
            "properties": {
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": [],
        },
    },
    "browser_wait": {
        # 并行能力声明：只读等待但作用域为共享（等待期间共享页面的时序在推进）。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【等待条件】等待页面达到指定条件再继续，三种条件可组合、至少给一个：固定毫秒（≤30000）、等待某 CSS 选择器的元素出现、等待加载状态（load/domcontentloaded/networkidle）。用于 SPA 异步渲染后的时序对齐——先等元素出现再 browser_dom_snapshot，不要靠盲等硬凑。",
        "parameters": {
            "type": "object",
            "properties": {
                "ms": {"type": "integer", "description": "固定等待毫秒数（上限 30000，超出按 30000 计）", "minimum": 1, "maximum": 30000},
                "selector": {"type": "string", "description": "等待该 CSS 选择器匹配的元素出现"},
                "state": {"type": "string", "enum": ["load", "domcontentloaded", "networkidle"], "description": "等待页面加载状态"},
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝等待"},
            },
            "required": [],
        },
    },
    "browser_scroll": {
        # 并行能力声明：改共享浏览器实例当前页的视口滚动位置。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【滚动页面】按像素相对滚动当前页（正=右/下，负=左/上），返回滚动后的绝对位置。用于触发懒加载、查看长页下方内容。滚动不改变 aria 快照的可交互结构，但两个滚动量全为 0 时拒绝。【何时不用】要读页面正文用 browser_extract_text/browser_read。",
        "parameters": {
            "type": "object",
            "properties": {
                "scroll_x": {"type": "integer", "description": "横向滚动像素（正=右，负=左）"},
                "scroll_y": {"type": "integer", "description": "纵向滚动像素（正=下，负=上）"},
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝滚动"},
            },
            "required": [],
        },
    },
    "browser_press": {
        # 并行能力声明：向共享浏览器实例的当前页派发键盘事件。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【键盘按键】向当前页面派发单个按键（Enter/Escape/Tab/ArrowDown/a 等，组合键用 + 连接如 Control+a）。用于提交表单、关闭弹层、键盘导航。按键可能触发页面行为，快照事实随之失效（generation 递增）。【何时不用】向输入框填文本用 browser_fill_role/fill_ref（更精确）；按键后要继续交互先重新 browser_dom_snapshot。",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "键名（如 Enter/Escape/Tab/ArrowDown/a；组合键用 + 连接，如 Control+a）"},
                "delay": {"type": "integer", "description": "可选。按下到抬起的间隔毫秒", "minimum": 0},
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": ["key"],
        },
    },
    # ── 元素交互扩展（P2 批B）：role+name 定位协议补齐悬停/下拉/勾选 ──
    "browser_hover": {
        # 并行能力声明：语义只读（悬停本身不改 DOM），但作用域为共享（共享页面指针）⇒ 可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【悬停元素】把鼠标悬停到指定 ARIA role+name 的元素上，触发悬停类交互（下拉菜单展开、tooltip 显示等）。悬停可能使页面结构变化（菜单展开），快照事实随之失效（generation 递增），后续交互前需重新 browser_dom_snapshot。参数必须来自最近一次快照事实。",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "ARIA 角色（button/link/menuitem 等，来自快照）"},
                "name": {"type": "string", "description": "可访问名称（来自快照）"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；跨代即拒绝"},
            },
            "required": ["role"],
        },
    },
    "browser_select": {
        # 并行能力声明：驱动同一个内置浏览器实例（按 ARIA 角色改写表单选中态）——共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【下拉选择】在指定 ARIA role+name 的下拉框（combobox/select）中选中一个或多个选项（values 为 option 的 value 或可见标签）。改写页面表单状态，快照事实随之失效（generation 递增）。参数必须来自最近一次快照事实；选完表单未提交时用 browser_press(key=Enter) 或点击提交按钮。",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "ARIA 角色（combobox/select，来自快照）"},
                "values": {"type": "array", "items": {"type": "string"}, "description": "要选中的 option 值或可见标签（多选框可给多个）"},
                "name": {"type": "string", "description": "可访问名称（来自快照，如字段标签）"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；跨代即拒绝"},
            },
            "required": ["role", "values"],
        },
    },
    "browser_check": {
        # 并行能力声明：驱动同一个内置浏览器实例（按 ARIA 角色改写勾选态）——共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【勾选/取消勾选】勾选（checked=true）或取消勾选（checked=false）指定 ARIA role+name 的复选框/单选框。改写页面表单状态，快照事实随之失效（generation 递增）。参数必须来自最近一次快照事实。",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "ARIA 角色（checkbox/radio，来自快照）"},
                "checked": {"type": "boolean", "description": "true=勾选，false=取消勾选"},
                "name": {"type": "string", "description": "可访问名称（来自快照，如选项文字）"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；跨代即拒绝"},
            },
            "required": ["role", "checked"],
        },
    },
    # ── 页面状态面（P2/P3 批C）：cookies / web storage / console 缓冲 ──
    "browser_cookies": {
        # 并行能力声明：改共享浏览器实例的 context 级 Cookie（跨 tab 生效）。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【Cookie 管理】读取（get，可按 url 过滤）、写入（set，需 name+value，定位用 url 或 domain+path）、清空（clear）当前浏览器会话的 Cookie。用于登录态检查与保持。【何时不用】只是查看页面内容不需要动 Cookie；set 前先 get 确认现有值，避免误覆盖登录态。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["get", "set", "clear"], "description": "get=读取 / set=写入 / clear=清空"},
                "name": {"type": "string", "description": "Cookie 名（set 必填）"},
                "value": {"type": "string", "description": "Cookie 值（set 必填，可为空串）"},
                "url": {"type": "string", "description": "Cookie 关联 URL（set 时与 domain+path 二选一；get 时可作过滤）"},
                "domain": {"type": "string", "description": "Cookie 域（set 定位用）"},
                "path": {"type": "string", "description": "Cookie 路径（set 定位用）"},
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": ["action"],
        },
    },
    "browser_storage": {
        # 并行能力声明：读写共享浏览器实例当前页的 web storage。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【页面存储】读写 localStorage/sessionStorage（kind=local/session）：get（给 key 取单键，省略取全部）、set（key+value）、remove（key）、clear。用于检查页面本地状态、注入测试令牌等。set/remove/clear 会使快照事实失效（generation 递增）。【何时不用】大体积数据读写不要走本工具（受工具结果字符预算约束）。",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["local", "session"], "description": "localStorage 或 sessionStorage"},
                "action": {"type": "string", "enum": ["get", "set", "remove", "clear"], "description": "读/写/删/清"},
                "key": {"type": "string", "description": "存储键（set/remove 必填；get 省略则取全部）"},
                "value": {"type": "string", "description": "存储值（set 必填，可为空串）"},
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": ["kind", "action"],
        },
    },
    "browser_console": {
        # 并行能力声明：只读共享实例的会话内事件缓冲。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【控制台读数】读取本次浏览器会话累积的 console 输出与页面错误（pageerror），返回最近的 limit 条（type=console/pageerror）。用于交互后检查报错、验证页面行为。缓冲上限 200 条、只保留最近记录。",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "返回最近多少条（默认 50，上限 200）", "minimum": 1, "maximum": 200},
            },
            "required": [],
        },
    },
    # ── 采集与扩展（P3 批D）：PDF 打印 / 文件下载 / 拖拽 / 上传 ──
    "browser_pdf": {
        # 并行能力声明：采集当前页并落产物目录（重放登记出第二份产物）。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【页面转 PDF】把当前活动页打印成 PDF 并落产物目录，返回文件路径与字节数。用于网页存档、报表出件。【何时不用】只要正文文字用 browser_extract_text；要排版文档用 write_pdf（Markdown→PDF）。",
        "parameters": {
            "type": "object",
            "properties": {
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": [],
        },
    },
    "browser_download": {
        # 并行能力声明：拉取远端字节落产物目录（重放登记出第二份产物）。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【文件下载】用浏览器会话的网络栈拉取 URL 的原始字节并落产物目录（二进制保真），返回文件路径、字节数与 HTTP 状态。适合下载 zip/csv/图片等二进制文件；非 2xx 诚实报错。【何时不用】纯文本/API JSON 读取用 web_fetch（更轻）；需要登录态的下载本工具会带上会话 Cookie。",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要下载的文件 URL（http/https）"},
                "filename": {"type": "string", "description": "可选。产物文件名前缀（扩展名从 URL 自动推断）"},
                "generation": {"type": "integer", "description": "可选。当前页代数；页面已被外部改变时拒绝"},
            },
            "required": ["url"],
        },
    },
    "browser_drag": {
        # 并行能力声明：驱动同一个内置浏览器实例（改写页面元素位置/状态）——共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【拖拽元素】把 source（ARIA role+name 定位）拖拽到 target 上。用于拖拽排序、滑块、看板移动等交互。拖拽改页面状态，快照事实随之失效（generation 递增）。参数必须来自最近一次快照事实。",
        "parameters": {
            "type": "object",
            "properties": {
                "source_role": {"type": "string", "description": "拖拽起点的 ARIA 角色（来自快照）"},
                "source_name": {"type": "string", "description": "拖拽起点的可访问名称"},
                "target_role": {"type": "string", "description": "拖拽落点的 ARIA 角色（来自快照）"},
                "target_name": {"type": "string", "description": "拖拽落点的可访问名称"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；跨代即拒绝"},
            },
            "required": ["source_role", "target_role"],
        },
    },
    "browser_upload": {
        # 并行能力声明：驱动同一个内置浏览器实例（向文件输入元素写文件）——共享态。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【文件上传】向指定 ARIA role+name 的文件输入元素（input[type=file]）上传一个或多个本地文件（paths 须为存在的绝对路径）。上传改页面状态，快照事实随之失效（generation 递增）。",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "文件输入元素的 ARIA 角色（来自快照）"},
                "name": {"type": "string", "description": "可访问名称（来自快照）"},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "要上传的本地文件绝对路径列表（须存在）"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；跨代即拒绝"},
            },
            "required": ["role", "paths"],
        },
    },
    # ── 环境自举：浏览器内核缺失时的受控安装（先经 ask_user 征得用户同意）──
    "browser_install": {
        # 并行能力声明：改本机浏览器环境（下载内核 + 重建后端），独占执行。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        # 任意命令执行语义（与 computer_shell 同档）：内部固定跑 playwright install。
        "arbitrary_command": True,
        "description": "【安装浏览器内核】当 browser_* 工具报「浏览器内核缺失」时，安装 Playwright 管理的 Chromium 内核并自动重探恢复。这是环境变更动作：会下载数百 MB 到本机 Playwright 缓存目录——**调用前必须先向用户说明并征得同意**（用 ask_user），不得静默安装。仅支持 chromium；playwright 库本身未安装时会报错并指引 pip install playwright。",
        "parameters": {
            "type": "object",
            "properties": {
                "browser": {"type": "string", "enum": ["chromium"], "description": "要安装的内核（当前仅 chromium）"},
            },
            "required": [],
        },
    },
    # ── 互联网平台直达（Web Reach，零配置路径）──
    "youtube_transcript": {
        # 并行能力声明：语义只读但作用域为共享（yt-dlp 的 YouTube extractor 会把播放器
        # 数据写进固定的进程外缓存根，本仓不可控；字幕本体写本次调用的临时目录并清理）
        # ⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【YouTube 字幕】提取 YouTube 视频的字幕/自动字幕文本，用于总结视频内容、翻译、要点提取。仅支持 youtube.com/watch 或 youtu.be 链接。",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "YouTube 视频链接"},
            },
            "required": ["url"],
        },
    },
    "browser_read": {
        # 并行能力声明：只读但作用域为共享（分片续读推进同一个浏览器页面的游标（session_id 跨调用共享））⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【浏览器读取】Playwright 渲染 JS 密集页（SPA/客户端渲染）并提取为 Markdown（静态页直接 web_fetch）。首次使用需 playwright install chromium。长文自动分片：首读返回前 60,000 字符＋session_id/can_continue/next_offset，未读完带 session_id 续读至 can_continue=false。【何时不用】已开页面提正文用 browser_extract_text。",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要读取的网页 URL（http/https）；续读时可省略"},
                "timeout": {"type": "number", "description": "超时秒数（默认 30，单次读取建议 ≤60）"},
                "session_id": {"type": "string", "description": "可选。续读会话 ID（首读返回的 session_id）；传入后从缓存切片，不再访问网络"},
                "offset": {"type": "integer", "description": "可选。续读起始偏移（默认按上次位置顺序续读）；传 0 可回看首片"},
                "chunk_size": {"type": "integer", "description": "可选。单次返回的文本长度上限（默认 60000）"},
            },
            "required": [],
        },
    },
    "browser_dom_read": {
        # 并行能力声明：只读但作用域为共享（分片续读推进同一页面的可访问性树游标）⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "【页面快照分片读取】取 aria 树正文，长快照分片：首读前 8,000 字符＋session_id/can_continue/next_offset，续读至 can_continue=false；快照未截断时直接消费 browser_dom_snapshot。【何时不用】交互定位用 browser_dom_snapshot；未开页面先 browser_navigate。",
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "可选。续读会话 ID（首读返回的 session_id）"},
                "offset": {"type": "integer", "description": "可选。续读起始偏移（默认按上次位置顺序续读）"},
                "chunk_size": {"type": "integer", "description": "可选。单次返回的快照正文长度上限（默认 8000）"},
            },
            "required": [],
        },
    },
}

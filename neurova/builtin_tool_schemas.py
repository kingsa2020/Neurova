"""桌面与浏览器工具 schema 声明。"""
from typing import Dict


COMPUTER_SCHEMAS: Dict[str, Dict] = {
    "computer_screenshot": {
        # 并行能力声明：只读但作用域为共享（整屏/窗口截图，读的是共享桌面的瞬时画面）⇒ 推导判为不可并行。
        "capability": {"readOnly": True, "concurrentSafe": True, "writeScopes": ("shared",)},
        "description": "截取屏幕截图。结果回带 screen 元数据（宽高/DPI scale/虚拟屏原点）与引导信息；UI 元素事实（按钮/输入框/菜单）不要靠反复截图观察，用 computer_dom_snapshot 获取。",
        "parameters": {
            "type": "object",
            "properties": {},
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
                "interval": {"type": "number", "description": "每字符输入间隔秒数（仅像素兜底路径生效，默认 0.05）"},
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
        "description": "【桌面可访问性快照】枚举前台（或指定标题）窗口控件树（index/角色/名称/矩形/可交互/层级）。桌面交互前必先调用，按快照 index 用 computer_click_element/computer_set_value 语义操作，勿盲猜坐标；窗口变化后 generation 递增需重快照。truncated=true 表示节点数或深度任一不完整；出现 depth_truncated 时树被深度剪枝（observed_max_depth=实际走到的深度，被切元素带 subtree_truncated 标记）——勿把残树当全貌，可对 subtree_truncated 元素用 root_index/root_runtime_id 下钻其子树（新元素 index 续接进缓存），或提高 max_depth/max_nodes 重新观察。skeleton=true 为骨架概览：折叠无名且不可交互的容器（omitted_count 计数），适合密集树先看骨架再下钻。",
        "parameters": {
            "type": "object",
            "properties": {
                "window_title": {"type": "string", "description": "可选。目标窗口标题（包含匹配，不区分大小写）；缺省为当前前台窗口"},
                "max_nodes": {"type": "integer", "description": "可选。最多枚举的控件节点数（默认 400）", "minimum": 1},
                "max_depth": {"type": "integer", "description": "可选。控件树最大深度（默认 32）", "minimum": 1},
                "root_index": {"type": "integer", "description": "可选。下钻根元素序号（drill-down，必须来自本窗口已有快照）；提供后只枚举该元素子树，新元素 index 续接进缓存。root 不在已有快照中会被拒绝（ref_not_found）", "minimum": 0},
                "root_runtime_id": {"type": "string", "description": "可选。下钻根元素 runtime_id（优先于 root_index）"},
                "skeleton": {"type": "boolean", "description": "可选。骨架概览模式：折叠无名且不可交互的容器/文本（返回 omitted_count），保留结构根/有名/可交互元素；配合 root_index 下钻使用"},
            },
            "required": [],
        },
    },
    "computer_click_element": {
        # 执行语义声明：改变共享桌面的画面（语义点击）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面（五级递降链的语义点击）——桌面聚焦与快照代次是全局单例。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按元素点击】通过快照元素 index 点击桌面控件（来自 computer_dom_snapshot 快照事实）。内部走语义动作→消息直投的递降链，默认不抢用户焦点、不移动真实光标。快照过期（generation 不符）会被拒绝并提示重新快照。",
        "parameters": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "元素序号（来自 computer_dom_snapshot 快照）"},
                "runtime_id": {"type": "string", "description": "可选。UIA runtime id（跨快照更稳，优先于 index）"},
                "window_title": {"type": "string", "description": "可选。目标窗口标题；缺省为最近快照的前台窗口"},
                "button": {"type": "string", "description": "鼠标按钮 left/right/middle", "default": "left"},
                "generation": {"type": "integer", "description": "可选。最近一次快照返回的 generation；过期会被拒绝"},
            },
            "required": [],
        },
    },
    "computer_set_value": {
        # 执行语义声明：改变共享桌面的画面（控件赋值）⇒ 动作后补拍有意义。
        "interactive_desktop": True,
        # 并行能力声明：操作共享宿主桌面（UIA ValuePattern 直写控件）——目标控件与快照代次是全局单例。
        "capability": {"readOnly": False, "concurrentSafe": False, "writeScopes": ("shared",)},
        "description": "【按元素赋值】通过快照元素 index 向桌面输入框/可编辑控件直接写入文本（UIA ValuePattern，比逐键敲入更快更可靠，且不依赖焦点位置）。参数必须来自 computer_dom_snapshot 快照。",
        "parameters": {
            "type": "object",
            "properties": {
                "value": {"type": "string", "description": "要写入的文本"},
                "index": {"type": "integer", "description": "元素序号（来自 computer_dom_snapshot 快照）"},
                "runtime_id": {"type": "string", "description": "可选。UIA runtime id"},
                "window_title": {"type": "string", "description": "可选。目标窗口标题"},
                "generation": {"type": "integer", "description": "可选。快照 generation"},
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
        "description": "【按 SOM 编号点击】点击 computer_som_snapshot 返回的某个编号区域中心（内部经 id2xy 解算像素坐标并走 DPI/多屏换算的点击链）。编号来自最近一次 SOM 快照，过期需重新快照。",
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
        "description": "【窗口清单】枚举桌面顶层窗口（标题/类名/PID/矩形/是否前台）。用于定位目标窗口（配合 computer_dom_snapshot 的 window_title 参数）或确认某应用是否在跑。只读动作，无副作用。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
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
                "duration": {"type": "number", "description": "拖拽时长秒（默认 0.5，过快可能丢事件）"},
                "button": {"type": "string", "description": "鼠标按钮 left/right/middle", "default": "left"},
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
        "description": "【Shell 命令】在用户计算机执行 shell 命令（Windows 经 cmd.exe /c）：进程/服务、环境变量、批量文件整理、装依赖。cmd 不认单引号，含空格/特殊字符的路径参数必须双引号；【何时不用】数据处理/计算用 run_code（数值禁止心算），抓网页用 web_fetch。",
        "sandbox_required": True,
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "shell 命令（Windows 下为 cmd.exe 语法，字符串参数用双引号包裹）"},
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

# -*- coding: utf-8 -*-
"""浏览器快照 ref、观察预算、候选提取与树折叠单源。"""

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

@dataclass(frozen=True)
class RefTarget:
    """一个 ref 在本代快照里指向什么：role + accessible name + **同名序号**。

    `occurrence` 是同名同 role 元素之间的第几个（0 起），不是全表序号——Playwright 的回解
    只能落 `get_by_role(role, name=...).nth(occurrence)`，用全表序号会指错元素。
    """

    ref: str
    role: str
    name: Optional[str]
    occurrence: int


def parseRefLine(line: str) -> Optional[Tuple[str, Optional[str], str]]:
    """解析一行 `- role 'name' [eN]` → (role, name|None, "N")；非 ref 行返回 None。

    快照行的语法（全仓唯一一份；camofox 侧原私有的同款解析器已并到这里）：
    `- button 'Login' [e3]` / `- button "Login" [e3]` / `- button Login [e3]`（裸名）
    / `- textbox [e5]:`（无名）。引号样式不限、含引号括号的 name 不失配。
    """
    s = line.strip()
    if not s.startswith("- "):
        return None
    m = re.search(r"\[e(\d+)\]", s)
    if not m:
        return None
    rest = s[2:m.start()].strip()
    role, _, name = rest.partition(" ")
    name = name.strip()
    if len(name) >= 2 and name[0] in "\"'" and name[-1] == name[0]:
        name = name[1:-1]
    else:
        name = name.strip("'\"")
    return role, (name or None), m.group(1)


def refFromLine(line: str) -> Optional[str]:
    """一行的对外 ref 形态（`e7`），无编号时 None。

    与 `parseRefLine` 同一份文法——候选面要带编号时读这一处，不再各自正则一遍。
    """
    parsed = parseRefLine(line)
    return f"e{parsed[2]}" if parsed else None


def annotateSnapshotRefs(tree: str) -> Tuple[str, List[RefTarget]]:
    """给快照里的可交互行编号（`[eN]`），并产出与之同序的 ref 表。

    为什么 Playwright 侧要自己编号：`aria_snapshot()` 不返回任何句柄，而模型需要一个
    "能指到第几个同名元素"的入口——没有它，56% 卷入重名的可交互行就永远只能报歧义。

    已带 `[eN]` 的行（camofox 服务端算好的）**原样保留、不重新编号**：再归一一次就是
    把服务端给的号改掉，两侧对不上。

    行尾冒号（`- checkbox:`、`- listitem:` 这类"有子节点"的写法）必须在冒号**之前**插入，
    否则改坏了 aria 树的形状。
    """
    roles = _snapshotActionableRoles()
    lines = (tree or "").split("\n")
    out: List[str] = []
    refs: List[RefTarget] = []
    seen: Dict[Tuple[str, Optional[str]], int] = {}
    nextNum = 1
    for raw in lines:
        line = raw.rstrip("\r")
        trailing = raw[len(line):]  # 被剥掉的 \r，原样回贴
        parsed = parseRefLine(line)
        role = None
        if parsed:
            role, name, num = parsed
            stripped = line
            refs.append(RefTarget(f"e{num}", role, name, _bumpOccurrence(seen, role, name)))
        else:
            token = _ariaRoleToken(line)
            if token in roles:
                role = token
                name = _accessibleName(line) or None
                num = str(nextNum)
                nextNum += 1
                refs.append(RefTarget(f"e{num}", role, name, _bumpOccurrence(seen, role, name)))
                indent = len(line) - len(line.lstrip())
                body = line[indent:]
                suffix = ""
                if body.endswith(":"):
                    body, suffix = body[:-1], ":"
                stripped = f"{' ' * indent}{body} [e{num}]{suffix}"
            else:
                stripped = line
        out.append(stripped + trailing)
    return "\n".join(out), refs


def _bumpOccurrence(seen: dict, role: str, name: Optional[str]) -> int:
    """返回该 (role, name) 之前出现过几次，并把计数 +1（即 nth 的序号来源）。"""
    key = (role, name)
    idx = seen.get(key, 0)
    seen[key] = idx + 1
    return idx


def _trim_snapshot_tree(
    tree: str,
    max_nodes: Optional[int],
    max_depth: Optional[int],
) -> "tuple[str, bool]":
    """快照预算裁剪（R1-5）：aria/YAML 树 2 空格一级缩进。

    返回 (裁剪后文本, truncated)；不传预算原样透传。观察预算防上下文
    """
    if not tree:
        return tree, False
    lines = tree.splitlines()
    truncated = False
    if max_depth is not None:
        kept = []
        for line in lines:
            indent = len(line) - len(line.lstrip())
            depth = indent // 2 + 1
            if depth <= max_depth:
                kept.append(line)
            else:
                truncated = True
        lines = kept
    if max_nodes is not None and len(lines) > max_nodes:
        lines = lines[:max_nodes]
        truncated = True
    return "\n".join(lines), truncated


@dataclass
class SnapshotBudget:
    """观察预算裁剪的读数：裁完剩什么、裁了多少行、其中多少是可交互项。

    只回 `truncated` 布尔不够——模型无从知道"看到的 15 行是 191 行里的 15 行"，
    就会把截断后的骨架当成页面全部。判据口径与字符预算折叠共用同一份
    （见 `foldSnapshotTree` 与 `_snapshotActionableRoles`）。
    """

    text: str
    truncated: bool
    hiddenNodes: int
    hiddenActionable: int


def applySnapshotBudget(
    tree: str,
    max_nodes: Optional[int],
    max_depth: Optional[int],
) -> SnapshotBudget:
    """按 max_nodes/max_depth 裁剪快照并**如实算出被裁掉的量**（两后端共用单源）。

    不传预算 = 不裁剪，原样透传且读数为零。
    """
    trimmed, truncated = _trim_snapshot_tree(tree, max_nodes, max_depth)
    if not truncated:
        return SnapshotBudget(trimmed, False, 0, 0)
    hiddenNodes = len(tree.splitlines()) - len(trimmed.splitlines())
    hiddenActionable = _countActionableLines(tree) - _countActionableLines(trimmed)
    return SnapshotBudget(trimmed, True, max(hiddenNodes, 0), max(hiddenActionable, 0))


SNAPSHOT_CONTEXT_BUDGET = 8000


@dataclass
class SnapshotFold:
    """折叠读数 —— 与 `tool_offload.OffloadOutcome` 同形：文本之外必须自带"藏了多少"。

    只回一个布尔等于让模型自己猜规模：活体量测下折叠页的可交互项总数是保留数的
    10–30 倍，"看到 50 条链接"会被误读成"页面只有 50 条"。
    """

    text: str                 # 进上下文的折叠后正文
    hiddenCount: int          # 被折起、未在正文呈现的可交互项数
    didFold: bool
    charsTotal: int           # 折叠前整棵 aria 树的字符数
    actionableTotal: int      # 折叠前可交互项总数（含恒定保留的容器型）


# 全树取样条数上限：对"能塞进预算的最大条数"做二分。不取固定值是因为真实页面的
# 区带极碎（活体取证 MDN 一页 566 个区带、最大区带仅 9 项），按区带分配预算会直接爆表，
# 必须把预算分给整棵树。上限只为收敛二分，不是语义值。
_FOLD_K_CEILING = 1024

# 祖先链只保最近 1 层（直接父行，语义锚点如 listitem/navigation 还在）。
# 实测取的数（2026-09-30 活体，同预算 8000 下能留下的可交互项数）：
#   不封顶        维基 22 / HN 29 / MDN 45
#   封到 1 层     维基 59 / HN 47 / MDN 49   ← 采纳
#   完全扁平      维基 67 / HN 85 / MDN 60（但丢掉"这个链接在哪个区带"的信息）
# 深嵌套页里整条祖先链会吃掉大半预算，换来的层级信息密度远低于多留的元素。
_FOLD_ANCESTRY_DEPTH = 1


# 折叠标记：role 解析下得到 "/folded"，不在可交互集合内 —— 模型看得见"藏了多少"，
# 却不会把它当成一个可点元素。与 tool_offload._head_tail_preview 的"显式计数"同一口径。
_FOLD_MARKER_ROLE = "/folded"


def _ariaRoleToken(line: str) -> Optional[str]:
    """aria 快照行首形态：'<缩进>- <role> \"名\" [属性]' → 取 role token。"""
    stripped = line.strip()
    if not stripped.startswith("- "):
        return None
    token = ""
    for ch in stripped[2:]:
        if ch in ' "\'[':
            break
        token += ch
    return token.lower().rstrip(":") or None


def _snapshotActionableRoles() -> frozenset:
    """可交互 role 口径单源：与 role 定位动作（click_role/fill_role）面向的是同一批元素。"""
    return frozenset({
        "button", "link", "textbox", "combobox", "checkbox", "radio",
        "menuitem", "menu", "tab", "option", "searchbox", "slider",
        "switch", "spinbutton", "listbox", "treeitem", "gridcell",
    })


def _foldLine(indent: int, hiddenByRole: "Dict[str, int]", ancestryElided: bool = False) -> str:
    total = sum(hiddenByRole.values())
    detail = "、".join(f"{role}×{n}" for role, n in sorted(hiddenByRole.items()))
    note = "；已省略祖先层级，正文按扁平呈现" if ancestryElided else ""
    return (
        f"{' ' * indent}- {_FOLD_MARKER_ROLE}: 折叠 {total} 项（{detail}）；"
        f"全文改用 browser_dom_read 续读{note}"
    )


def _countActionableLines(text: str) -> int:
    """可交互项总数口径单源（容器型也算一项）。"""
    roles = _snapshotActionableRoles()
    return sum(1 for ln in text.splitlines() if _ariaRoleToken(ln) in roles)


def _accessibleName(line: str) -> str:
    """取 aria 行的 accessible name：'<缩进>- <role> \"名\" …' 里第一段引号内容。"""
    s = line.strip()
    first = s.find('"')
    if first < 0:
        return ""
    second = s.find('"', first + 1)
    return s[first + 1:second] if second > first else ""


def snapshotActionableCandidates(tree: str) -> List[Any]:
    """从快照事实里取出可交互候选面（role + accessible name）。

    语义目标解析（`target_resolver`）的输入必须来自这里——另写一份 aria 解析
    就是第二套口径，快照与解析会各自漂移。
    """
    from neurova.computer_use.target_resolver import Candidate

    roles = _snapshotActionableRoles()
    out: List[Any] = []
    for ln in (tree or "").splitlines():
        role = _ariaRoleToken(ln)
        if role not in roles:
            continue
        name = _accessibleName(ln)
        if name:
            out.append(Candidate(role or "", name, refFromLine(ln)))
    return out


def _snapshotFillableRoles() -> frozenset:
    """可输入 role 口径单源（语义输入用）：`fill_role` 只有在这些 role 上才成立。

    为什么不直接复用可交互全集：目标撞上 `button`/`link` 时 Playwright 的 `fill()`
    必然抛错，于是"选路选错了"被报成"执行失败了（502）"——模型会以为页面坏了，
    实际是该走 click 而不是 type。收窄之后这种目标如实回 404（快照里没有可输入的它）。
    口径限定在**可编辑文本控件**（`combobox`/`listbox` 常以下拉实现，fill 不成立，故不列）。
    """
    return frozenset({"textbox", "searchbox", "spinbutton"})


def snapshotFillableCandidates(tree: str) -> List[Any]:
    """从快照事实里取"能输入的"候选面。解析口径与 `snapshotActionableCandidates` 同源。"""
    from neurova.computer_use.target_resolver import Candidate

    roles = _snapshotFillableRoles()
    out: List[Any] = []
    for ln in (tree or "").splitlines():
        token = _ariaRoleToken(ln)
        if token not in roles:
            continue
        name = _accessibleName(ln)
        if name:
            out.append(Candidate(token or "", name, refFromLine(ln)))
    return out


def foldSnapshotTree(
    tree: str,
    budget: int = SNAPSHOT_CONTEXT_BUDGET,
) -> SnapshotFold:
    """按区带预算折叠 aria 快照，替代头部硬切。

    头部 `tree[:budget]` 的病：真机量测下 3/10 页触发，触发时可交互元素被整段带走
    81%–93%，且留下的前缀几乎全是页头导航。本函数改为**跨全树等距取样**——
    把预算分给整棵树的候选元素（含树尾），其余折成一条显式计数行。

    取样条数不固定：二分出"能塞进预算的最大条数"，用满预算。

    返回 `SnapshotFold`（正文、被折项数、是否折叠、折叠前字符数、折叠前可交互项总数）；
    预算内原样透传并如实标注 `didFold=False`，空串不折叠。

    取舍（有意为之，勿"顺手优化"回去）：折叠保留的元素数可以**少于**头部硬切
    ——计数行与等距取样要付预算。判据是覆盖整页而非堆数量：硬切留下的是同一区带
    的连续前缀，模型会误以为页面就只有那些元素。
    """
    if not tree:
        return SnapshotFold("", 0, False, 0, 0)
    if len(tree) <= budget:
        return SnapshotFold(tree, 0, False, len(tree), _countActionableLines(tree))

    lines = tree.splitlines()
    actionable = _snapshotActionableRoles()
    indentOf = [len(ln) - len(ln.lstrip()) for ln in lines]
    isAction = [(_ariaRoleToken(ln) in actionable) for ln in lines]

    # 每个可交互行归到它的直接父行（区带）；父行索引 -1 表示树根
    parent: List[int] = []
    stack: List[Tuple[int, int]] = []
    for i, ind in enumerate(indentOf):
        while stack and stack[-1][0] >= ind:
            stack.pop()
        parent.append(stack[-1][1] if stack else -1)
        stack.append((ind, i))

    # 可交互行分两类：带可交互后代的（menu/grid/listbox 一类）是**容器**，恒定保留
    # （折掉它连子树一起消失、计数会虚报）；其余是**取样候选**。
    hasActionChild: set = set()
    for i, act in enumerate(isAction):
        if act and parent[i] >= 0:
            hasActionChild.add(parent[i])
    containerAct = {i for i in hasActionChild if isAction[i]}
    items = [i for i, act in enumerate(isAction) if act and i not in containerAct]

    # 每行的子树右边界（选中一条 link 要连带它的 /url 等属性行）
    subtreeEnd = [len(lines)] * len(lines)
    openStack: List[Tuple[int, int]] = []
    for i, ind in enumerate(indentOf):
        while openStack and openStack[-1][0] >= ind:
            subtreeEnd[openStack[-1][1]] = i
            openStack.pop()
        openStack.append((ind, i))

    def hiddenRolesFor(sel: set) -> "tuple[Dict[str, int], int]":
        roles: Dict[str, int] = {}
        for i in items:
            if i in sel:
                continue
            role = _ariaRoleToken(lines[i]) or "元素"
            roles[role] = roles.get(role, 0) + 1
        return roles, sum(roles.values())

    def pickSpaced(k: int) -> List[int]:
        """跨整条候选序列等距取样，首尾都覆盖 —— 头部偏置正是本单要消灭的东西。"""
        if k <= 0 or not items:
            return []
        if k >= len(items):
            return list(items)
        if k == 1:
            return [items[len(items) // 2]]
        return [items[round(t * (len(items) - 1) / (k - 1))] for t in range(k)]

    def render(sel: set, withAncestry: bool) -> "tuple[str, int]":
        keep = set(sel) | containerAct
        elided = not withAncestry
        if withAncestry:
            for i in sel:
                keep.update(range(i + 1, subtreeEnd[i]))
                p, depth = parent[i], 0
                while p >= 0 and depth < _FOLD_ANCESTRY_DEPTH:
                    keep.add(p)
                    p, depth = parent[p], depth + 1
                if p >= 0:
                    elided = True  # 还有更上层的祖先被舍掉
        roles, hiddenTotal = hiddenRolesFor(sel)
        out = [lines[i] for i in range(len(lines)) if i in keep]
        if roles:
            out.append(_foldLine(0, roles, elided))
        return "\n".join(out), hiddenTotal

    def largestFitting(withAncestry: bool) -> "Optional[tuple[str, int]]":
        lo, hi, best = 1, min(len(items), _FOLD_K_CEILING), None
        if not items or len(render(set(pickSpaced(1)), withAncestry)[0]) > budget:
            return None
        while lo <= hi:
            mid = (lo + hi) // 2
            text, hiddenTotal = render(set(pickSpaced(mid)), withAncestry)
            if len(text) <= budget:
                best = (text, hiddenTotal)
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    actionableTotal = len(items) + len(containerAct)

    # 主路径：保结构（祖先链 + 属性子树），树形状对模型定位有用
    primary = largestFitting(withAncestry=True)
    if primary is not None:
        return SnapshotFold(primary[0], primary[1], True, len(tree), actionableTotal)

    # 兜底：单条元素连祖先链都塞不进预算（超深嵌套页）。降级为**扁平可交互清单**，
    # 丢结构但不丢事实，仍附全局计数行 —— 绝不退化成无痕硬切。
    flat = largestFitting(withAncestry=False)
    if flat is not None:
        return SnapshotFold(flat[0], flat[1], True, len(tree), actionableTotal)

    # 极端：一条元素行自身就超预算 —— 只报"有多少条、都是什么"，不假装内容在里头像话
    roles, hiddenTotal = hiddenRolesFor(set())
    return SnapshotFold(_foldLine(0, roles, True), hiddenTotal, True, len(tree), actionableTotal)

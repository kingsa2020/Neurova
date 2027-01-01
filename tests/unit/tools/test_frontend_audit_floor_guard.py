# -*- coding: utf-8 -*-
"""前端依赖树（`NeurUI`）的修复下界守卫——`npm audit` 之前先把「顶不顶得到」钉住。

背景（PR #369 构建 `cnb-9jl-1k5lkat1o#005`）：`frontend` 腿第一步
`cd NeurUI && npm audit --audit-level=high` 红在 `undici 7.0.0 - 7.30.0`。
锁里是 7.29.1，而 `overrides` 写的是 `"undici": "^7.29.1"`——**区间下界恰好等于
锁里的值**，重跑 `npm install` 只会原地复刻 7.29.1，永远落不到 7.30.1。
与 `tools/npx-runtime` 侧已被咬住的那条同一根因（父包 `undici ^7.0.0` 顶不到修复版、
只能由 `overrides` 顶替），只是那侧的顶替写法用了精确版本，这侧用了 `^`。

故本守卫不吃「npm audit 红了再改」那一套，而是把两件可由本仓复算的事变成判据：

1. 每个登记的包 → 修复下界，锁里**全部**载体条目都 ≥ 下界（含嵌套形态）；
2. `overrides` 那条必须是**精确版本**：用 `^`/`~` 之类的区间时，下界一旦等于锁内现值，
   顶替就自我失效（本单的形态）——区间不报错的唯一写法是让下界高于现值，
   而那是「把锁里的值抄进 overrides」，下次公告一来又原地不动。

新公告仍由 `npm audit` 实扫发现，发现后在 `_KNOWN_FLOORS` 追加一条并按形态归口：
父包区间顶不到修复版的进 `_REQUIRED_OVERRIDES`（overrides 必填、精确版本）；
区间可达、刷锁即修的进 `_OVERRIDE_OPTIONAL_FLOORS`（只钉锁内下界——CI 的
`npm audit --audit-level=high` 对 moderate 公告不红，这类下界只能靠本守卫钉住）。
本类只防回退（与 `test_npx_runtime_pinning` 的同名类同口径）。

2026-11-08 批（vue-i18n 11.4.18 升级后 audit 清零）：`minimatch`/`glob` 为顶替型，
`follow-redirects` 为区间可达型。同公告在 tools/npx-runtime 侧已由 6c388949a /
a7af01451 以同一手法收口，两片依赖面同根因同处置。
"""

from __future__ import annotations

import io
import json
from pathlib import Path

RULE_ROOT = Path(__file__).resolve().parents[3]
FRONTEND = RULE_ROOT / "NeurUI"


def _read_json(path: Path) -> dict:
    return json.loads(io.open(path, encoding="utf-8").read())


def releaseTuple(version: str) -> tuple:
    """把版本串归一成可比元组：`2.0.0-1` 是"2.0.0 之后的第一个预发布"。"""
    core, _, tail = version.partition("-")
    nums = tuple(int(p) for p in core.split("."))
    return nums + (0 if not tail else 1,)


#: 包名 → (修复下界, CVE/公告, 说明)。前端树里每条登记都必须是**已修**的下界。
_KNOWN_FLOORS = {
    # 2026-12 通告：HTTP/2 + stream API + Readable 请求体，服务端在请求体未发完
    # 即启动响应并销毁会话，请求体错误二次进入错误路径 → 未捕获 TypeError 终止
    # Node 进程；同批第二条：缓存拦截器的 MemoryCacheStore/SqliteCacheStore 按
    # chunk 持有小 Buffer，对象开销绕过字节上限，数个并发响应/Sqlite 单响应即可
    # 耗尽堆。同批第三至六条：跨源重定向沿用首请求 TLS servername（证书主机名
    # 错配）；缓存投毒修复的 `//` 协议相对路径绕过（CVE-2026-109829 /
    # CVE-2026-116592）；Host 头与 origin 不同导致缓存串读；ProxyAgent 共享
    # headers 泄露代理凭证。六条修复线同为 7.30.4 / 8.14.1。前端唯一承载者
    # jsdom 31.3.0 已声明 `undici ^8.14.1`，故 overrides 直接顶到 8.14.1
    # （同时覆盖旧三条公告）。
    "undici": (
        "8.14.1",
        "GHSA-4qv8-2p9j-2685 / GHSA-f72v-6w45-q472 / GHSA-xjj6-f33q-929c "
        "+ 2026-12 通告批（HTTP/2 stream 请求体崩溃；缓存存储分块对象开销 DoS；"
        "重定向 TLS 主机名校验；缓存投毒 // 绕过（CVE-2026-109829 / CVE-2026-116592）；"
        "Host 头缓存串读；ProxyAgent 凭证泄露；修复线 7.30.4/8.14.1）",
        "EventSource 解析器无界内存 DoS / 非小写算法 token 绕过 SRI / "
        "过量 content-encoding 未捕获异常 DoS / HTTP/2 流式上传请求体错误二次回调"
        "致进程退出 / 缓存拦截器按 chunk 持有小 Buffer，对象级开销绕过字节上限"
        "导致堆耗尽 / 跨源重定向证书按首主机名校验 / `//` 路径绕过缓存每跳源检查 / "
        "Host/origin 不一致缓存串读 / ProxyAgent 共享 headers 泄露代理凭证",
    ),
    "minimatch": (
        "11.0.25",
        "GHSA-g3hv-75wg-m249 / GHSA-cf2h-pxjq-68xw（CVE-2026-140008）/ "
        "GHSA-c859-jr93-m5j4（CVE-2026-140006）/ GHSA-hqmv-qgp3-jx75（CVE-2026-140007）/ "
        "GHSA-2mvf-44v5-7m6v / GHSA-49wm-jrhm-7jr8 / GHSA-x3pc-7mcg-p4r2 / "
        "GHSA-69rp-mmxg-f33g（CVE-2026-162208）/ GHSA-p9q2-3w37-w9wr（CVE-2026-162207）",
        "globparts 放大 DoS；mergeRows 对长通配符模式按部分位置连接整行成 Map 键，"
        "纯 `*` 长模式即使单行也二次方（8000 段 805ms，64KB 外推约 13s）；"
        "escape() 输出匹配范围偏差；全局 pattern cache 内存耗尽；optionsKey 缓存投毒；"
        "cache weight 堆耗尽；DFA cache 内存滞留；mergeRows 重复键重算 CPU DoS——"
        "父包全部顶不到修复版，overrides 顶替（与 tools/npx-runtime 侧同公告同处置）",
    ),
    "glob": (
        "15.0.14",
        "GHSA-3g3m-2fjr-6pw4 / GHSA-qxr8-q827-836c（CVE-2026-137196）/ "
        "GHSA-c6wh-w8c3-cv3g（CVE-2026-144291）/ GHSA-hp5p-9wvv-f553（CVE-2026-162277）/ "
        "GHSA-c2rc-mfgr-7g6v（CVE-2026-162274）/ GHSA-ph72-6qx5-m2gq / "
        "GHSA-w4g8-mp59-hhc3",
        "AbortSignal 取消绕过，超时后仍遍历文件系统；Ignore 路径缺 braceExpandMax "
        "限制（100_000 vs 模式路径 10_000）且强制 optimizationLevel 2，`**/..` "
        "放大载荷经 O(n²) 成对比较耗 CPU（DoS）；root/cwd 含花括号或 POSIX 字面反斜杠时"
        "绝对 ignore 模式被静默绕过；includeChildMatches:false 未转义目录名泄漏子项；"
        "字面路径前缀绕过 childrenIgnored——父包顶不到修复版，overrides 顶替"
        "（与 tools/npx-runtime 侧同公告同处置）",
    ),
    "@isaacs/nonrecursive-glob-match": (
        "1.1.11",
        "GHSA-69rp-mmxg-f33g（CVE-2026-162208）",
        "minimatch DFA cache eviction bypass 内存滞留——随 minimatch 11.0.33 的 "
        "^1.1.15 依赖自动抬升，仅钉下界",
    ),
    "follow-redirects": (
        "1.16.2",
        "GHSA-mrwp-f3q8-3g9p",
        "跨域 sensitiveHeaders 数组被丢弃、自定义凭据可跟随重定向——唯一父包 "
        "axios ^1.16.0 区间可达修复版，刷锁即修，无需顶替",
    ),
    # 2026-12 公告批（用户通告，OSV 实查三条）：cross-spawn 7.0.6 的 Windows
    # 批处理参数转义三重缺陷——① .bat/.cmd 不在 node_modules/.bin 的 npm cmd-shim
    # 形态时，%* 转发参数经 cmd.exe 二次解析可突破引号（GHSA-ghv9-86vm-4v8m，
    # CRITICAL，修复线 7.1.0）；② 反斜杠紧邻双引号时参数注入
    # （GHSA-m6qr-m48x-3xhh，修复线 7.1.0）；③ 命令非纯程序名/路径时经 cmd.exe
    # 注入（GHSA-w3gc-668g-rf8f，修复线 7.1.1）。并集下界 7.1.1，7.x 现行补丁版
    # 7.1.2。两条父包（cross-env ^7.0.6 / eslint ^7.0.6）区间都可直达修复版，
    # `npm update cross-spawn --package-lock-only` 刷锁即修，无需 overrides。
    "cross-spawn": (
        "7.1.1",
        "GHSA-ghv9-86vm-4v8m（CVE-2026-137199）/ GHSA-m6qr-m48x-3xhh（CVE-2026-137198）/ "
        "GHSA-w3gc-668g-rf8f（CVE-2026-137197）",
        "Windows 批处理参数转义三重缺陷（.bat/.cmd 经 cmd.exe 二次解析突破引号注入任意命令；"
        "反斜杠紧邻引号；非纯程序名路径）——父包 cross-env ^7.0.6 / eslint ^7.0.6 "
        "区间可达修复版，刷锁即修，无需顶替",
    ),
    # 2026-12 通告（用户通告，未附 GHSA/CVE 编号）：vue-i18n v9+ 的
    # mergeLocaleMessage/mergeDateTimeFormat/mergeNumberFormat 用
    # `container[locale]` 查找目标，locale 为 Object.prototype 键（__proto__/
    # constructor/toString 等）时会向内置对象写入；set* 对 `__proto__` 会替换
    # 容器原型。修复线 11.5.0（v11/v12 alpha 已修；v7–v10 不修）。
    # 直接依赖，`^11.4.28` 区间可解到已修的 11.5.x；本仓把区间显式抬到
    # `^11.5.0` 并钉锁内下界，防 lock 重生成时回退到 11.4.x。
    # 2026-12 退休：es-toolkit 登记（GHSA-mc5p-3gj7-h877 / CVE-2026-144776，修复线
    # 1.53.1，旧唯一承载者 mermaid ^1.45.1）——mermaid 13.0.0 重写后依赖树不再含
    # es-toolkit（全树 0 落点，上游承载者已摘除），按本守卫「承载者被整体摘除即合格」
    # 同批删除登记与 _OVERRIDE_OPTIONAL_FLOORS 成员，不留空账。
    "vue-i18n": (
        "11.5.0",
        "2026-12 通告（原型链污染：merge*/set* 对 Object.prototype 键写入；修复线 11.5.0）",
        "locale 传 Object.prototype 键名（__proto__/constructor/toString 等）时，"
        "mergeLocaleMessage/mergeDateTimeFormat/mergeNumberFormat 向内置对象写入；"
        "setLocaleMessage/setDateTimeFormat/setNumberFormat 用 __proto__ 可替换容器原型",
    ),
}

#: 修复版落在父包声明区间内、靠刷锁即可到达的登记——只钉锁内下界，**不**要求 overrides。
_OVERRIDE_OPTIONAL_FLOORS = {
    "follow-redirects", "cross-spawn", "vue-i18n", "@isaacs/nonrecursive-glob-match",
}

#: 必须在 `overrides` 里被顶替的包（父包声明区间顶不到修复版，靠 install 抬不动）。
_REQUIRED_OVERRIDES = set(_KNOWN_FLOORS) - _OVERRIDE_OPTIONAL_FLOORS


def _carriers(packages: dict, name: str) -> dict:
    """同名包在前端树里的**全部**落点（`node_modules/<包>` 与 `<父>/node_modules/<包>`）。"""
    suffix = f"/node_modules/{name}"
    return {
        key: entry
        for key, entry in packages.items()
        if key == f"node_modules/{name}" or key.endswith(suffix)
    }


class TestFrontendLockIsAtOrAboveCveFloors:
    def test_lock_carries_every_registered_floor(self):
        lock = _read_json(FRONTEND / "package-lock.json")
        packages = lock.get("packages") or {}
        assert len(packages) > 100, (
            f"前端锁解析出 {len(packages)} 条目——锁文件被换掉或结构变了，本判据的域不成立")
        problems = []
        for name, (floor, advisory, note) in _KNOWN_FLOORS.items():
            carriers = _carriers(packages, name)
            if not carriers:
                # 承载者被整体摘除是合格形态（不再受该公告影响），不报红。
                continue
            for key, entry in carriers.items():
                version = entry.get("version", "")
                if releaseTuple(version) >= releaseTuple(floor):
                    continue
                problems.append(
                    f"{key}@{version} 低于 {advisory} 的修复下界 {floor}——{note}。\n"
                    "    处置：在 NeurUI 改 overrides 为精确版本后重跑 "
                    "`npm install --package-lock-only --ignore-scripts`，不要手改锁里的版本号。"
                )
        assert not problems, "\n  ".join(["前端依赖树里出现已登记公告的未修版本:"] + problems)

    def test_registered_floors_are_the_ones_npm_audit_sees(self):
        """登记的每个包都必须在树里真的存在——空账就等于「绿了，判据却空了」。"""
        lock = _read_json(FRONTEND / "package-lock.json")
        packages = lock.get("packages") or {}
        missing = [name for name in _KNOWN_FLOORS if not _carriers(packages, name)]
        assert not missing, (
            f"登记的包在锁里一条落点都找不到: {', '.join(missing)}\n"
            "  确属上游把承载者摘掉了，须同步删掉 _KNOWN_FLOORS 与 _REQUIRED_OVERRIDES 的条目并写明理由；\n"
            "  只想让它变绿而把登记行删掉，正是本判据要拦的形态。"
        )


class TestFrontendOverridesAreExactVersions:
    def test_required_overrides_exist(self):
        pkg = _read_json(FRONTEND / "package.json")
        overrides = pkg.get("overrides") or {}
        missing = sorted(_REQUIRED_OVERRIDES - set(overrides))
        assert not missing, (
            f"overrides 缺 {', '.join(missing)}——父包声明区间顶不到修复版，"
            "缺这条顶替就只能停在有公告的版本上（前端 audit 第一步即红）"
        )

    def test_override_values_are_exact_and_reach_the_floor(self):
        """顶替值必须是精确版本号，且 ≥ 登记下界。

        用 `^`/`~` 的写法在本单里曾经"看着像已经顶了"：`^7.29.1` 的下界正好等于锁里
        的 7.29.1，重跑 install 原地不动。区间写法要么自我失效（下界 == 现值），
        要么把锁里的值抄进清单（下界 > 现值），两种都把「顶替」变成一句空话。
        """
        pkg = _read_json(FRONTEND / "package.json")
        overrides = pkg.get("overrides") or {}
        problems = []
        for name in sorted(_REQUIRED_OVERRIDES):
            value = overrides.get(name)
            if not isinstance(value, str):
                continue
            if not value[:1].isdigit():
                problems.append(
                    f"overrides.{name} = {value!r} 是区间而非精确版本——"
                    "区间下界若等于锁内现值，顶替不产生任何解析变化（npm install 原地复刻）"
                )
                continue
            floor = _KNOWN_FLOORS[name][0]
            if releaseTuple(value) < releaseTuple(floor):
                problems.append(f"overrides.{name} = {value!r} 低于登记下界 {floor}")
        assert not problems, "\n  ".join(["前端 overrides 顶不住已登记公告:"] + problems)

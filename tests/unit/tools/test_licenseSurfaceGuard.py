# -*- coding: utf-8 -*-
"""许可面守卫——AGPL/GPL 族强传染依赖在 requirements 与发行物两面的下界钉。

背景（2026-11-08 许可审计报告）：PyMuPDF（pypi:pymupdf，AGPL-3.0-or-later 或
Artifex 商业双许可，审计侧归并口径 GPL-3.0-PLUS）被标高风险。处置拍板：
- 用法面（document_pipeline 的 PDF 元数据 + OCR 页渲染两触点）迁移
  pypdfium2（BSD-3-Clause / Apache-2.0，PDFium 同级内核），requirements 摘除
  PyMuPDF——高风险标记彻底闭口；
- 发行物纯净性：Neurova 安装包（tauri bundle，见 MANIFEST.json）只携带自家
  源码树与 requirements.txt，第三方 Python 产物一律由用户机从 PyPI 取得——
  「引用不构成分发」姿态钉成本守卫，发行物一旦混入第三方 wheel/二进制即红；
- npm 锁许可面（2026-11-09 ua-parser-js 审计批）：NeurUI 与 tools/npx-runtime
  两把 package-lock.json 的 license 字段不得出现 AGPL/GPL/SSPL 族——
  ua-parser-js 2.x 全线 AGPL（审计高风险）经 overrides 钉到 MIT 线 0.7.42（原 0.7.39）的
  先例收口后，把「能许可过」钉成 CI 判据，防止下一个 copyleft npm 依赖混进来。
- mermaid 12.x 采纳（2026-12-15 用户拍板，**推翻** 2026-11-30「留 11.x 线」条）：
  12.0.0 起重新引入 elkjs（EPL-2.0 OR GPL-3.0-or-later）。旧条要求「升级到
  12.x 前须先确认 elkjs 载体消失」，本次裁定改为按 **SPDX 表达式分支语义**判：
  OR 表达式中只要能选举一条非 GPL 族支路（此处 EPL-2.0，文件级弱 copyleft），
  就不构成「只有 GPL 一条路」，守卫放行。已知外部影响：发布平台的 License 页
  仍按表达式拆分把 GPL 支路标 GPL-3.0-PLUS 高风险，页侧口径由所有者另行处置
  （不在本仓）。历史事实保留供回退：11.0.0–11.17.x 不依赖 elkjs，渲染 API
  （initialize/render）与本仓用法一致。

登记关注（不在 denylist，保留须先在此写明理由）：
- edge-tts（LGPL-3.0，v7 起由 GPL 放宽）：库形态引用、TTS fallback 主链路，
  替换代价与风险不成比例；
- MouseInfo（GPLv3+）：pyautogui（BSD-3）的传递依赖，本仓无直接 import；
- odfpy（Apache-2.0 / GPL / LGPL 多许可）：按 Apache-2.0 选举消费。
"""

import io
import re
from pathlib import Path

RULE_ROOT = Path(__file__).resolve().parents[3]
REQUIREMENTS = RULE_ROOT / "requirements.txt"
TAURI_BACKEND = RULE_ROOT / "NeurUI" / "src-tauri" / "resources" / "backend"

#: requirements 中不允许出现的强传染直接依赖（小写归一）。新增候选先进
#: docstring 登记关注评估平替可行性；确认须保留的在此说明理由，不进本表。
_DENYLIST = {"pymupdf"}

#: 发行物里不允许出现的第三方 Python 产物形态（文件/目录名小写包含）。
_PURITY_DENY_PATTERNS = ("site-packages", "mupdf", ".whl", ".pyd")


#: SPDX 连接词：OR 可择其一，AND 要求全部满足（大小写不敏感，容忍多余空白）。
_OR_SPLIT = re.compile(r"\s+OR\s+", re.IGNORECASE)
_AND_SPLIT = re.compile(r"\s+AND\s+", re.IGNORECASE)


def _branchIsBanned(branch: str) -> bool:
    """单条 SPDX 分支是否属强传染（AGPL/SSPL/GPL 族；LGPL 豁免）。

    按 token 判而非裸子串：`LGPL` 含 `GPL` 三个字母，裸子串会把豁免项误伤。
    带 WITH 例外条款的 GPL 仍按 GPL 判（保守：例外只放宽特定场景，不改传染性）。
    """
    text = re.sub(r"\s+", " ", str(branch or "")).strip().upper()
    if not text:
        return True
    if "AGPL" in text or "SSPL" in text:
        return True
    return "GPL" in text and "LGPL" not in text


def _licenseIsFlagged(licenseStr: str) -> bool:
    """整条许可证表达式是否需要拦截（无字段不在此判，由覆盖率反空账兜住）。"""
    lic = str(licenseStr or "").strip()
    if not lic:
        return False
    for orBranch in _OR_SPLIT.split(lic):
        if not any(_branchIsBanned(c) for c in _AND_SPLIT.split(orBranch)):
            return False
    return True


def _declared_names(path: Path) -> list:
    names = []
    for raw in io.open(path, encoding="utf-8").read().splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "-")):
            continue
        head = line.split("#")[0].split(";")[0]
        for sep in (">=", "==", "<", ">", "["):
            head = head.split(sep)[0]
        names.append(head.strip().lower())
    return names


class TestRequirementsNoHighRiskCopyleft:
    def test_declared_deps_denylist(self):
        declared = _declared_names(REQUIREMENTS)
        hit = sorted(set(declared) & _DENYLIST)
        assert not hit, (
            f"requirements.txt 声明了强传染依赖: {', '.join(hit)}——"
            "AGPL/GPL 族须平替（pymupdf→pypdfium2 先例）或走商业许可；"
            "确需保留的先在模块 docstring 登记关注并写明理由，再移出本表"
        )

    def test_denylist_names_actually_parse(self):
        """防空账：denylist 里的名字若在声明面永远匹配不上，守卫就是摆设。"""
        declared = set(_declared_names(REQUIREMENTS))
        known = {"pypdfium2"}
        assert known <= declared, (
            f"本守卫的锚点包 {sorted(known)} 已不在 requirements 声明面——"
            "依赖面结构变更须同步修订本守卫的锚点"
        )


class TestTauriBundleStaysPure:
    def test_bundle_carries_no_third_party_python_artifacts(self):
        assert TAURI_BACKEND.is_dir(), (
            "发行物 backend 目录不存在——Neurova 打包结构变更须同步修订本守卫的落点"
        )
        hit = []
        for path in sorted(TAURI_BACKEND.rglob("*")):
            name_lower = path.name.lower()
            if any(pattern in name_lower for pattern in _PURITY_DENY_PATTERNS):
                hit.append(str(path.relative_to(TAURI_BACKEND)))
        assert not hit, (
            "发行物混入第三方 Python 产物（引用不构成分发的姿态被破坏）:\n  "
            + "\n  ".join(hit[:20])
        )

class TestNpmLocksNoHighRiskCopyleft:
    """两把 npm 锁的 license 字段扫描（ua-parser-js AGPL 审计批的钉子）。

    denylist 口径（2026-12-15 用户拍板，推翻 2026-11-30「串内 GPL 即拒」条）：
    **按 SPDX 表达式判**——OR 分支可择其一，存在可选举的非 GPL 族支路即放行
    （如 `EPL-2.0 OR GPL-3.0-or-later`、Qt 的 `AGPL-3.0 OR LGPL-3.0`）；
    AND 要求全部满足，任一传染支路即拒；纯 GPL/AGPL/SSPL 字符串照旧全拒，
    LGPL 豁免（弱传染，登记关注制）。改动动因：mermaid 12 静态捆绑 elkjs
    （`EPL-2.0 OR GPL-3.0-or-later`），旧口径把「可选择 EPL」误判成「只有 GPL」。
    反空账：每把锁的 license 字段覆盖率必须过半，字段缺失即守卫空转。
    """

    _NPM_LOCKS = (
        (RULE_ROOT / "tools" / "npx-runtime" / "package-lock.json", "npx-runtime"),
        (RULE_ROOT / "NeurUI" / "package-lock.json", "NeurUI"),
    )

    def _carriers(self, path: Path) -> dict:
        import json

        data = json.loads(io.open(path, encoding="utf-8").read())
        return data.get("packages") or {}

    def _isFlagged(self, licenseStr: str) -> bool:
        """SPDX 表达式判：OR 分支任一可选举即放行；AND 分支须全部可选举。"""
        return _licenseIsFlagged(licenseStr)

    # ── SPDX 表达式语义（2026-12-15 用户拍板推翻 2026-11-30「串内 GPL 即拒」口径）──
    # OR 分支可择其一：只要存在一条非 GPL 族分支（如 EPL-2.0）就构成合法选举，
    # 不属「只有 GPL 一条路」；AND 要求全部满足，任一传染支路即拒。
    def test_orExpressionWithElectableBranchIsAllowed(self):
        for lic in (
            "EPL-2.0 OR GPL-3.0-or-later",  # mermaid 12 → elkjs 的实际形态
            "MIT OR GPL-3.0-or-later",
            "AGPL-3.0 OR LGPL-3.0",  # 双许可能选举 LGPL 支路（Qt 形态）
        ):
            assert not self._isFlagged(lic), f"{lic} 有可选举的非 GPL 族支路，不应拦"

    def test_gplFamilyOnlyStringsAreStillFlagged(self):
        for lic in ("GPL-3.0-or-later", "AGPL-3.0", "SSPL-1.0", "GPL-2.0-only WITH Classpath-exception-2.0"):
            assert self._isFlagged(lic), f"{lic} 只有传染支路，必须拦"

    def test_allBranchesBannedIsStillFlagged(self):
        for lic in ("GPL-3.0 OR AGPL-3.0", "AGPL-3.0 AND GPL-2.0"):
            assert self._isFlagged(lic), f"{lic} 的每条支路都含传染条款，必须拦"

    def test_andExpressionRequiresEveryConjunctAllowed(self):
        assert self._isFlagged("MIT AND GPL-2.0"), "AND 里混入 GPL 即拒"
        assert not self._isFlagged("MIT AND Apache-2.0"), "全许可的 AND 不该误伤"

    def test_lgplRemainsExempt(self):
        assert not self._isFlagged("LGPL-2.1-only"), "LGPL 弱传染登记关注制，豁免"

    def test_both_locks_carry_license_metadata(self):
        """反空账：license 字段覆盖率不过半＝守卫对这把锁没有判据域。"""
        for path, name in self._NPM_LOCKS:
            packages = self._carriers(path)
            covered = sum(1 for v in packages.values() if v.get("license"))
            assert covered > len(packages) // 2, (
                f"{name} 锁的 license 字段覆盖率过低（{covered}/{len(packages)}）——"
                "锁格式变化须同步本守卫，否则许可判据空转")

    def test_no_copyleft_licenses_in_npm_locks(self):
        hit = []
        for path, name in self._NPM_LOCKS:
            for pkgKey, meta in self._carriers(path).items():
                if self._isFlagged(meta.get("license")):
                    hit.append("%s %s @ %s"
                               % (name, pkgKey or "(root)", meta.get("version")))
        assert not hit, (
            "npm 锁里出现 AGPL/GPL/SSPL 族许可:\n  "
            + "\n  ".join(hit[:20])
            + "\n  处置：优先 overrides 钉 MIT 线（ua-parser-js 0.7.42（MIT 线）先例，"
            "降级属许可合规方向、与 CVE 只抬不降口径相反）；不能平替的走商业许可"
            "并在模块 docstring 登记关注")

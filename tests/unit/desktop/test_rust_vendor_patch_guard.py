# -*- coding: utf-8 -*-
"""glib 修复下界守卫（RUSTSEC-2024-0429 / GHSA-wrw7-89jp-8q8g 退役收口）。

2026-12-08 退役记录：本漏洞此前靠 `vendor/glib-0.18.5` + `[patch.crates-io]`
就地修复，因为 wry 0.53–0.57 / tao 0.34–0.37 / tauri 2.x 的 Linux 桌面栈全钉
`gtk ^0.18`，而 gtk 0.19（对应 glib `^0.22`）未被上游采用。现查 crates.io
（2026-12-08 实读）：wry 0.58.2 与 tao 0.38.0 已把 gtk 抬到 `^0.19.0`，
tauri 2.13.0 / tauri-runtime-wry 2.13.0 同步；gtk 0.19.0 声明 glib `^0.22`。
故 Tauri 栈升到 tauri 2.13.0 / wry 0.58.2 / tao 0.38.0 / gtk 0.19.0 /
glib 0.22.11 后，修复经 registry 自然落位，vendor 副本、`[patch.crates-io]`
段与允许清单条目同批退役（旧守卫的「补丁仍在」判据随之反转）。

本守卫锁四件事（任一松掉，「已修」就退回旧形态）：
1. Cargo.lock 的 glib 在修复线之上（>= 0.20.0），且带 `source`（走 registry）；
2. `vendor/glib-0.18.5` 与 `[patch.crates-io]` 的 glib 接线不得复活；
3. 允许清单里不得再出现 RUSTSEC-2024-0429（版本已修，不需要豁免）；
4. `osv_audit.LOCAL_PATCHES` 不得再为 glib 背书，且核验函数在当前树上为空。

另含 Cargo 树的公告修复下界（tokio）与「本守卫被 CI 跑到」两项常驻判据。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]

VENDOR_DIR = PROJECT_ROOT / "NeurUI" / "src-tauri" / "vendor" / "glib-0.18.5"
MANIFEST = PROJECT_ROOT / "NeurUI" / "src-tauri" / "Cargo.toml"
LOCKFILE = PROJECT_ROOT / "NeurUI" / "src-tauri" / "Cargo.lock"
ALLOWLIST = PROJECT_ROOT / "scripts" / "ci" / "osv-allowlist.toml"
AUDIT_SCRIPT = PROJECT_ROOT / "scripts" / "ci" / "osv_audit.py"
PROTECTED = PROJECT_ROOT / "scripts" / "ci" / "protected_tests.txt"

#: 漏洞公告 id 与承载它的包：本守卫全部判据都挂在这两者上。
ADVISORY_ID = "RUSTSEC-2024-0429"
CRATE = "glib"
#: 公告给出的修复线；锁里的版本必须不低于它。
FIXED_FLOOR = "0.20.0"

_LOCK_NAME = re.compile(r'name = "([^"]+)"')
_LOCK_VERSION = re.compile(r'version = "([^"]+)"')
_SOURCE_FIELD = re.compile(r"^source = ", re.M)
_GLIB_PATCH_LINE = re.compile(r"(?m)^glib\s*=\s*\{\s*path\s*=")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _lock_block(crate: str) -> str:
    """取 Cargo.lock 里某个 [[package]] 段落的原文（找不到返回空串）。"""
    text = _read(LOCKFILE)
    blocks = re.split(r"(?m)^\[\[package\]\]$", text)[1:]
    for block in blocks:
        name = _LOCK_NAME.search(block)
        if name and name.group(1) == crate:
            return block
    return ""


def _lock_version(crate: str) -> str:
    block = _lock_block(crate)
    match = _LOCK_VERSION.search(block) if block else None
    return match.group(1) if match else ""


def _version_key(version: str) -> tuple:
    core = version.split("+", 1)[0]
    return tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in core.replace("-", ".").split(".")
    )


def _load_audit_module():
    spec = importlib.util.spec_from_file_location("osv_audit_no_local_patch", AUDIT_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestGlibIsAtRegistryFixedFloor:
    """glib 必须由 registry 解析到修复线以上，而不是仓库内 0.18.5 副本。"""

    def test_glib_version_is_at_or_above_fixed_floor(self):
        """回退路径：锁被重解析回 0.18.x → 转红（公告重新命中）。"""
        version = _lock_version(CRATE)
        assert version, f"Cargo.lock 里找不到 {CRATE} 条目"
        assert _version_key(version) >= _version_key(FIXED_FLOOR), (
            f"{CRATE} 锁在 {version}，低于 {ADVISORY_ID} 的修复线 {FIXED_FLOOR}——"
            "Tauri 栈必须停在 gtk 0.19 / glib >= 0.20 的解析结果上。"
        )

    def test_glib_comes_from_registry_not_vendor(self):
        """修复版必须来自 registry：带 source 才证明没走本地 [patch] 副本。"""
        block = _lock_block(CRATE)
        assert _SOURCE_FIELD.search(block), (
            f"Cargo.lock 的 {CRATE} 没有 source 字段——说明仍由 [patch.crates-io] "
            "本地副本顶替，而不是 registry 的修复版。"
        )

    def test_desktop_stack_is_on_gtk_019_line(self):
        """退役前提：桌面栈必须真在 gtk ^0.19 线上（否则升级会被解析回旧栈）。"""
        floors = {
            "tauri": "2.13.0",
            "tauri-runtime-wry": "2.13.0",
            "wry": "0.58.2",
            "tao": "0.38.0",
            "gtk": "0.19.0",
        }
        problems = []
        for crate, floor in floors.items():
            version = _lock_version(crate)
            if not version:
                problems.append(f"{crate}: Cargo.lock 缺条目")
            elif _version_key(version) < _version_key(floor):
                problems.append(f"{crate}: 锁 {version} < gtk 0.19 线所需 {floor}")
        assert not problems, (
            "Tauri 桌面栈未落位到 gtk ^0.19 线（glib 修复版的前提）:\n  "
            + "\n  ".join(problems)
        )


class TestVendorPatchIsRetired:
    """旧补丁的两个实体落点不得复活：vendor 副本与 [patch.crates-io] 接线。"""

    def test_vendor_copy_is_gone(self):
        """回退路径：重新拷回 vendor/glib-0.18.5 → 转红。"""
        assert not VENDOR_DIR.exists(), (
            f"{VENDOR_DIR.relative_to(PROJECT_ROOT)} 仍在——"
            "glib 已由 registry 修复版承载，保留副本只会让下一个读代码的人"
            "以为仍需本地补丁。"
        )

    def test_manifest_has_no_glib_patch(self):
        """回退路径：在 Cargo.toml 里加回 glib = { path = ... } → 转红。

        判据按**实际接线**取（段头行与 glib 路径行），不按裸字符串——退役说明
        会在注释里提到旧路径，那属于文档而非生效的 patch 段。
        """
        text = _read(MANIFEST)
        assert not re.search(r"(?m)^\[patch\.crates-io\]\s*$", text), (
            "Cargo.toml 仍有生效的 [patch.crates-io] 段——glib 会被锁回本地副本。"
        )
        assert not _GLIB_PATCH_LINE.search(text), (
            "Cargo.toml 仍把 glib 指向本地路径——[patch.crates-io] 会把解析"
            "锁回 0.18.5 未修源码。"
        )


class TestAllowlistEntryIsGone:
    """版本已修后，允许清单不得再为这个公告留豁免。"""

    def test_entry_is_removed(self):
        """回退路径：把 RUSTSEC-2024-0429 条目加回清单 → 转红。

        判据按 `[[IgnoredVulns]]` 的 id 键取，不按裸字符串：清单头部的退役
        说明会提到该编号，那属于历史记录，不是生效的豁免条目。
        """
        text = _read(ALLOWLIST)
        entry_ids = {
            match.group(1)
            for block in re.split(r"\[\[IgnoredVulns\]\]", text)[1:]
            for match in [re.search(r'(?m)^id = "([^"]+)"', block)]
            if match
        }
        assert ADVISORY_ID not in entry_ids, (
            f"允许清单仍含生效的 {ADVISORY_ID} 条目——漏洞已由 glib >= {FIXED_FLOOR} "
            "修复，保留豁免等于给不存在的风险背书；osv-scanner 还会把它报成"
            "「unused ignore」。"
        )


class TestAuditGateNoLongerBindsGlib:
    """门禁不得再登记 glib 本地补丁，核验函数在当前树上必须为空。"""

    def test_local_patches_has_no_glib(self):
        module = _load_audit_module()
        lock_key = LOCKFILE.relative_to(PROJECT_ROOT).as_posix()
        crates = module.LOCAL_PATCHES.get(lock_key) or {}
        assert CRATE not in crates, (
            f"osv_audit.LOCAL_PATCHES 仍为 {CRATE} 登记本地补丁——"
            "补丁已退役，登记项会让门禁去核验一个不存在的修复。"
        )

    def test_verify_reports_nothing_on_current_tree(self):
        """真调核验函数：当前树必须无问题（空登记也不许报错）。"""
        module = _load_audit_module()
        problems = module.verify_local_patches()
        assert problems == [], (
            "本地补丁核验在当前树上报错——门禁会直接退出 2。\n"
            f"问题: {problems}"
        )


class TestAuditFloorsForRustTree:
    """Cargo 树的公告修复下界——锁不许回退到有公告的版本。

    与 `tests/unit/tools/test_npx_runtime_pinning.py::TestNoKnownVulnerableRuntimePackages`
    同一纪律：osv-scanner 实扫发现 → 在此追加一条 → 回退即红。那条口径只覆盖
    npx 运行时包锁，`NeurUI/src-tauri/Cargo.lock` 这一片此前**没有任何防回退闸门**：
    公告被修掉之后，一次无关的依赖重解析就能把它转回旧版，而门禁要到下一次
    实扫才报红（那时已与引入它的改动隔了几手）。本类补上这一环。

    下界来源（api.osv.dev 逐版本实查，2026-10-24，构建 cnb-gsh-1k5n24puu）：
      tokio 1.53.1 → RUSTSEC-2026-0386（`AsyncFd::new` 及同族构造器违反 I/O safety），
      1.53.3 起清零（1.54.0 又落进 RUSTSEC-2026-0384，故下界不写成「该线最高版」）。
    2026-12-08 OSV 实扫又命中：
      url 2.5.8 → RUSTSEC-2026-0592（`Url::origin()` 对嵌套 `blob:` URL 栈溢出），
      2.5.9 起清零。
    """

    _FLOORS = {"tokio": "1.53.3", "url": "2.5.9"}

    def test_cargo_crates_meet_audit_floors(self):
        problems = []
        for crate, floor in self._FLOORS.items():
            version = _lock_version(crate)
            if not version:
                # 承载者被整体摘除（依赖被上游换掉）也是合格形态，不报红。
                continue
            if _version_key(version) < _version_key(floor):
                problems.append(f"{crate}: 锁 {version} < 已修公告的修复下界 {floor}")
        assert not problems, (
            "Cargo.lock 里出现已修公告的未修版本（会直接红 dependency-audit）:\n  "
            + "\n  ".join(problems)
            + "\n修复：抬 Cargo.lock 对应条目（version 与 checksum 同一批改），"
            "并在提交说明里附 osv 实扫读数。"
        )


class TestGuardIsWiredIntoCi:
    """本守卫必须真被 CI 跑到，否则以上断言全是摆设。"""

    def test_listed_in_protected_tests(self):
        listed = {
            line.split("#", 1)[0].strip()
            for line in _read(PROTECTED).splitlines()
        }
        rel = Path(__file__).resolve().relative_to(PROJECT_ROOT).as_posix()
        assert rel in listed, (
            f"{rel} 不在 scripts/ci/protected_tests.txt —— unit-tests 流水线不会跑它，"
            "回退到 glib 0.18.5 时 CI 静默放行。"
        )

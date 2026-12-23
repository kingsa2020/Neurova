# -*- coding: utf-8 -*-
"""F-31：boot 页 11 语言切换守卫。

契约：
1. 打包态 `src-tauri/src/boot_page.html` 与 dev 态 `public/boot.html` 不再含中文字面量，
   所有可见文案来自共享词典 `public/boot-i18n.js`；
2. 词典覆盖前端 11 个 locale，键集合一致、非空、非中/日语言不含中文；
3. 页面按 `?lang=` → localStorage → `navigator.language` 选语言并回写 `html lang`；
4. Rust 侧把词典内联注入 boot 页，并把应用当前 locale 通过 `set_boot_locale`
   写入配置目录，下次启动 boot 窗口带上 `?lang=`。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
BOOT_PAGE = REPO / "NeurUI" / "src-tauri" / "src" / "boot_page.html"
DEV_BOOT_PAGE = REPO / "NeurUI" / "public" / "boot.html"
I18N_JS = REPO / "NeurUI" / "public" / "boot-i18n.js"
LIB_RS = REPO / "NeurUI" / "src-tauri" / "src" / "lib.rs"
APP_STORE = REPO / "NeurUI" / "src" / "stores" / "app.ts"

LOCALES = {
    "zh-CN", "en-US", "ru-RU", "ja-JP", "fr-FR", "ar-SA",
    "ko-KR", "es-ES", "de-DE", "hi-IN", "it-IT",
}
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _dictionary() -> dict:
    src = I18N_JS.read_text(encoding="utf-8")
    m = re.search(r"window\.NEUROVA_BOOT_I18N\s*=\s*(\{.*\});?\s*$", src, re.S)
    assert m, "boot-i18n.js 缺少 window.NEUROVA_BOOT_I18N 赋值"
    return json.loads(m.group(1))


def test_boot_pages_have_no_hardcoded_chinese():
    for path in (BOOT_PAGE, DEV_BOOT_PAGE):
        src = path.read_text(encoding="utf-8")
        matches = CJK_RE.findall(src)
        assert not matches, f"{path.name} 仍含中文字面量 {len(matches)} 处"


def test_boot_dictionary_covers_eleven_locales():
    data = _dictionary()
    assert set(data) == LOCALES, f"boot 词典语言覆盖不全: {sorted(set(data) ^ LOCALES)}"
    base_keys = set(data["zh-CN"])
    assert base_keys, "boot 词典为空"
    for code, entries in data.items():
        assert set(entries) == base_keys, (
            f"{code} 键集合不一致，缺 {sorted(base_keys - set(entries))} "
            f"多 {sorted(set(entries) - base_keys)}"
        )
        for key, value in entries.items():
            assert isinstance(value, str) and value, f"{code}.{key} 为空"
            if code not in ("zh-CN", "ja-JP"):
                assert not CJK_RE.search(value), f"{code}.{key} 仍含中文: {value}"


def test_boot_page_resolves_locale_and_uses_dictionary():
    src = BOOT_PAGE.read_text(encoding="utf-8")
    assert "__NEUROVA_BOOT_I18N__" in src, "boot 页缺少词典注入占位符"
    assert "URLSearchParams" in src, "boot 页未读取 ?lang= 查询参数"
    assert "navigator.language" in src, "boot 页未回退浏览器语言"
    assert "document.documentElement.lang" in src, "boot 页未回写 html lang"
    assert "bootLocale" in src or "resolveBootLocale" in src, "boot 页缺少 locale 选择逻辑"

    dev = DEV_BOOT_PAGE.read_text(encoding="utf-8")
    assert '/boot-i18n.js' in dev, "dev boot 页未加载共享词典"
    assert "URLSearchParams" in dev, "dev boot 页未读取 ?lang="


def test_rust_injects_dictionary_and_persists_locale():
    src = LIB_RS.read_text(encoding="utf-8")
    assert 'include_str!("../../public/boot-i18n.js")' in src, (
        "lib.rs 未内联 public/boot-i18n.js"
    )
    assert "__NEUROVA_BOOT_I18N__" in src, "lib.rs 未替换 boot 页词典占位符"
    assert "fn set_boot_locale" in src, "lib.rs 缺少 set_boot_locale 命令"
    assert "set_boot_locale" in src.split("invoke_handler", 1)[1], (
        "set_boot_locale 未注册到 invoke_handler"
    )
    assert "boot.html?lang=" in src or "boot.html{}" in src or "boot.html?" in src, (
        "create_boot_window 未把 locale 带入 boot URL"
    )


def test_frontend_syncs_current_locale_to_rust():
    src = APP_STORE.read_text(encoding="utf-8")
    assert "set_boot_locale" in src, "前端未同步当前 locale 给桌面壳"
    assert "syncBootLocale" in src, "缺少统一的 boot locale 同步函数"

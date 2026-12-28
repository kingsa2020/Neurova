# -*- coding: utf-8 -*-
"""D02：WPF 安装器壳只保留一份编译输入内的窗口定义。

历史遗留 `MainWindow.xaml.cs` 依赖不存在的 `MainWindow.xaml` 生成成员，
且不在 `build.cmd` 的编译输入里——改它不生效，若以后自动纳入全部 *.cs
还会与现役纯代码 `MainWindow.cs` 冲突。本守卫钉住：
  1. 遗留 XAML 分部类已退役，`class MainWindow` 定义唯一且属于编译输入；
  2. 现役窗口保留旧窗口的协议/自定义路径/浏览/静默内核/进度/完成启动交互。
"""
from __future__ import annotations

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_WPF_DIR = _REPO / "NeurUI" / "src-tauri" / "installer-wpf"
_BUILD_CMD = _WPF_DIR / "build.cmd"
_ACTIVE_SHELL = _WPF_DIR / "MainWindow.cs"


def _compileSources() -> list[str]:
    text = _BUILD_CMD.read_text(encoding="utf-8")
    matched = re.search(r"%RESOURCES%\s*\^\s*\r?\n\s*([A-Za-z0-9_.\\/\- ]+)", text)
    assert matched, "build.cmd 中未找到 csc 源文件行"
    return matched.group(1).split()


def testSingleCompiledMainWindowAndLegacyXamlRetired():
    assert not (_WPF_DIR / "MainWindow.xaml.cs").exists(), (
        "遗留 MainWindow.xaml.cs 仍存在：它依赖不存在的 MainWindow.xaml 生成成员，"
        "不在编译输入中，且会与现役 MainWindow.cs 形成同名窗口双定义"
    )
    assert not list(_WPF_DIR.glob("*.xaml")), (
        "installer-wpf 下存在无构建入口的 XAML 文件，与纯代码窗口双源"
    )

    sources = _compileSources()
    assert sources == ["App.cs", "MainWindow.cs"], (
        f"build.cmd 编译输入发生意外变化：{sources}"
    )
    for name in sources:
        assert (_WPF_DIR / name).is_file(), f"编译输入缺失：{name}"

    definitions = []
    for csFile in sorted(_WPF_DIR.glob("*.cs")):
        source = csFile.read_text(encoding="utf-8-sig")
        if re.search(r"\b(?:partial\s+)?class\s+MainWindow\b", source):
            definitions.append(csFile.name)
    assert definitions == ["MainWindow.cs"], (
        f"MainWindow 定义必须唯一且来自编译输入；当前定义文件：{definitions}"
    )


def testActiveShellRetainsLegacyWindowInteractions():
    source = _ACTIVE_SHELL.read_text(encoding="utf-8-sig")
    requiredInteractions = {
        "协议勾选启用安装": "_eulaRadio.Checked",
        "软件许可与隐私协议链接": "TermsUrl",
        "隐私政策链接": "PrivacyUrl",
        "目录浏览": "FolderBrowserDialog",
        "默认安装目录": "DefaultInstallDir",
        "默认目录 D 盘优先": r"D:\Program Files\Neurova",
        "默认目录 C 盘兜底": r"C:\Program Files\Neurova",
        "自定义安装位置折叠": "OnCustomToggle",
        "安装路径输入框": "_pathBox",
        "静默内核参数": 'Arguments = "/S /D=" + targetDir',
        "提权启动内核": 'Verb = "runas"',
        "进度映射": "bytes * 80 / 1900000000L",
        "进度详情文案": "_progressDetail",
        "完成后立即运行勾选": "_runNowCheck",
        "启动正式主程序": 'Path.Combine(dir, "app.exe")',
        "普通用户令牌启动": '"explorer.exe"',
        "首装管理员凭据": "bootstrap_admin.ini",
    }
    missing = [
        label for label, needle in requiredInteractions.items()
        if needle not in source
    ]
    assert missing == [], (
        "现役 MainWindow.cs 丢失旧窗口交互或既有安装链路：\n" + "\n".join(missing)
    )

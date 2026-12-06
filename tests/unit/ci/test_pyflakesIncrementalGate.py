# -*- coding: utf-8 -*-
"""F401/F841 新增行增量门纯函数测试（批次 5）。

门不在 CI 接线：先把"只拦新增行"的判据做成可测的纯逻辑
（diff 新增行集 ∩ pyflakes F401/F841 输出）；
接线时再解决两套流水线 base ref 可得性。本文件不触真实 git。
"""

from scripts.ci.pyflakes_incremental_gate import findNewViolations, parseAddedLines

SAMPLE_DIFF = """diff --git a/neurova/x.py b/neurova/x.py
--- a/neurova/x.py
+++ b/neurova/x.py
@@ -10,1 +10,3 @@ def f():
 context
+import os
+x = 1
@@ -20,0 +22,1 @@ def g():
+unused_local = 3
diff --git a/neurova/y.py b/neurova/y.py
--- a/neurova/y.py
+++ b/neurova/y.py
@@ -5,1 +5,0 @@
-old = 1
"""

PYFLAKES_OUT = """neurova/x.py:11:8: 'os' imported but unused
neurova/x.py:12:1: 'x' defined but unused
neurova/x.py:14:1: 'z' defined but unused
neurova/x.py:22:1: local variable 'unused_local' is assigned to but never used
neurova/y.py:5:1: 'old' imported but unused
"""


def testParseAddedLines():
    added = parseAddedLines(SAMPLE_DIFF)
    assert added["neurova/x.py"] == {11, 12, 22}
    # 只含删除 hunk 的新文件不进入结果（解析器按"有新增行"收录）：
    # 命中集按 .get(..., set()) 读取缺失的 key。
    assert added.get("neurova/y.py", set()) == set(), "删除行不应计为新增"


def testOnlyAddedLinesWithTargetCodesAreViolations():
    added = parseAddedLines(SAMPLE_DIFF)
    violations = findNewViolations(PYFLAKES_OUT, added)
    # 11/22 在新增行上且是 F401/F841；12 "'x' defined but unused" 不属目标码、14 不在新增行、y 5 已删除
    assert [v.split(":")[1] for v in violations] == ["11", "22"]

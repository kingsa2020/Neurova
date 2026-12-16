# -*- coding: utf-8 -*-
"""V4 机制面：四套任务按确定性哈希切 dev/held-out，两段都可重复跑。"""
from __future__ import annotations

from neurova.benchmark.suite_eval import (
    SuiteTask,
    evaluateSuiteSplit,
    exactAnswer,
    splitSuiteTasks,
)


def _tasks(count=10):
    return [
        SuiteTask("t%d" % index, "g%d" % index, exactAnswer("g%d" % index))
        for index in range(count)
    ]


def testSplitIsDeterministicAndDisjoint():
    tasks = _tasks()

    firstDev, firstHeld = splitSuiteTasks(tasks, heldoutRatio=0.3, salt="v4")
    secondDev, secondHeld = splitSuiteTasks(tasks, heldoutRatio=0.3, salt="v4")

    assert [t.task_id for t in firstDev] == [t.task_id for t in secondDev]
    assert [t.task_id for t in firstHeld] == [t.task_id for t in secondHeld]
    assert firstDev and firstHeld
    allIds = {t.task_id for t in tasks}
    devIds = {t.task_id for t in firstDev}
    heldIds = {t.task_id for t in firstHeld}
    assert devIds | heldIds == allIds
    assert devIds & heldIds == set()


def testSplitKeepsBothSidesNonEmptyOnTinySuites():
    tasks = _tasks(2)

    dev, held = splitSuiteTasks(tasks, heldoutRatio=0.1)

    assert len(dev) == 1
    assert len(held) == 1


def testEvaluateSuiteSplitRunsBothSidesRepeatably():
    tasks = _tasks(8)

    first = evaluateSuiteSplit(tasks, lambda prompt: prompt, heldoutRatio=0.25)
    second = evaluateSuiteSplit(tasks, lambda prompt: prompt, heldoutRatio=0.25)

    assert first["dev"]["tasks_total"] == first["devSize"]
    assert first["heldout"]["tasks_total"] == first["heldoutSize"]
    assert first["devSize"] + first["heldoutSize"] == 8
    assert first["dev"]["score"] == 1.0
    assert first["heldout"]["score"] == 1.0
    assert first["heldout"]["per_task"] == second["heldout"]["per_task"]
    assert first["belowTarget"] is True


def testFourSuiteHeldoutCoverageMeetsTarget():
    from neurova.benchmark.suite_eval import heldoutCoverage

    report = heldoutCoverage(lambda prompt: prompt, heldoutRatio=0.8, salt="v4")

    from neurova.benchmark.suite_eval import suiteWired

    expectedSuites = 4 + (1 if suiteWired("multimodal-v1") else 0)
    assert report["suiteCount"] == expectedSuites
    assert report["perClassOk"] is True
    assert report["totalOk"] is True
    assert report["targetMet"] is True
    assert report["heldoutTotal"] >= 100
    assert all(item["heldoutSize"] >= 20
               for item in report["suites"].values())

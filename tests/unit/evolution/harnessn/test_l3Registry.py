# -*- coding: utf-8 -*-
"""P6-1 L3 自演化对象只读索引判据。"""

from __future__ import annotations

from neurova.evolution.harnessn.l3_registry import L3_OBJECTS, l3RegistryReadout
from neurova.evolution.rsi.policy import EvolutionPolicy


def testRegistryListsPolicyKnobsWithBounds():
    readout = l3RegistryReadout(EvolutionPolicy.default())
    assert readout["count"] == len(L3_OBJECTS)
    byId = {item["objectId"]: item for item in readout["objects"]}
    assert byId["l3.policy.sourceWeights"]["state"] == "configured"
    assert byId["l3.policy.sourceWeights"]["value"]["rsi"] == 1 / 3
    assert byId["l3.policy.maxWallMs"]["bounds"] == [1000, 3_600_000]
    assert byId["l3.policy.canaryWindow"]["nullable"] is True


def testRegistryWithoutPolicyIsDefaultNotFake():
    readout = l3RegistryReadout(None)
    assert readout["count"] == len(L3_OBJECTS)
    assert all(item["state"] == "default" for item in readout["objects"])
    assert all(item["value"] is None for item in readout["objects"])

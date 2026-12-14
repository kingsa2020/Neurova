# -*- coding: utf-8 -*-
"""PHL-P0 missingInfo：必填项缺口是确定性计数，不是猜测。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import predictMissingInfo

SCHEMA = {
    "type": "object",
    "properties": {
        "to": {"type": "string"},
        "subject": {"type": "string"},
        "body": {"type": "string"},
    },
    "required": ["to", "subject"],
}


def testMissingRequiredParamsAreListed():
    prediction = predictMissingInfo(
        "send_email", {"to": "a@example.com"}, schema=SCHEMA
    )

    assert prediction["missing"] == ["subject"]
    assert prediction["state"] == "missing"
    assert prediction["confidence"] == "deterministic"


def testAllRequiredParamsProvided():
    prediction = predictMissingInfo(
        "send_email",
        {"to": "a@example.com", "subject": "hi"},
        schema=SCHEMA,
    )

    assert prediction["missing"] == []
    assert prediction["state"] == "complete"


def testUnknownSchemaIsHonestlyUnknown():
    prediction = predictMissingInfo("not_a_builtin_tool", {"x": 1}, schema=None)

    assert prediction["state"] == "unknown"
    assert prediction["missing"] == []
    assert prediction["requiredCount"] == 0


def testEmptyRequiredListIsComplete():
    prediction = predictMissingInfo(
        "ping", {}, schema={"type": "object", "properties": {}}
    )

    assert prediction["state"] == "complete"
    assert prediction["requiredCount"] == 0

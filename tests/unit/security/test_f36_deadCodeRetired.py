# -*- coding: utf-8 -*-
"""F-36：零引用死码/重复错误码退役契约（R6/R8）。"""
from __future__ import annotations

import importlib
import importlib.util

REMOVED_SYMBOLS = {
    "neurova.api.deps": ["PaginationParams", "get_pagination", "RequestContext", "get_request_context"],
    "neurova.api.endpoints": [
        "init_default_user", "startup_version_check", "create_database_check",
        "create_memory_check", "create_service_check",
    ],
    "neurova.api.endpoints.agent": ["UpdatePersonalityRequest"],
    "neurova.api.endpoints.builder": ["TemplateInfo", "BuildResponse"],
    "neurova.api.endpoints.audio": ["TranscribeRequest", "AudioAPIResponse"],
    "neurova.api.endpoints.budget_api": ["BudgetStatusResponse"],
    "neurova.api.endpoints.channels": ["ChannelListResponse", "WebhookConfigRequest"],
    "neurova.api.endpoints.memory_share_groups": ["RemoveAgentRequest"],
    "neurova.api.endpoints.mobile_pairing": ["PairedDeviceResponse"],
    "neurova.api.endpoints.plugin": ["PluginConfigUpdateRequest"],
    "neurova.api.endpoints.tool_schema": ["SchemaFormat"],
    "neurova.api.endpoints.teams_api": ["currentUserTenant"],
    "neurova.api.endpoints.skill_version_api": ["_get_user_id_from_token"],
    "neurova.api.endpoints.skill": ["_get_skill_manager"],
    "neurova.api.endpoints.artifacts_api": ["delete_artifact_record"],
    "neurova.api.endpoints.image": ["_generate_build_id"],
    "neurova.api.endpoints.experience_knowledge_api": ["reset_experience_kb"],
    "neurova.auth.verification_code": ["reset_verification_code_model"],
    "neurova.auth.invitation_code": ["reset_invitation_code_model"],
    "neurova.auth.user_group_model": ["reset_user_group_manager"],
    "neurova.auth.password_hasher": ["reset_password_hasher"],
}


def testZeroConsumerSymbolsRetired():
    leftover = {}
    for moduleName, names in REMOVED_SYMBOLS.items():
        module = importlib.import_module(moduleName)
        stillThere = [name for name in names if hasattr(module, name)]
        if stillThere:
            leftover[moduleName] = stillThere
    assert leftover == {}, f"零引用死码未退役: {leftover}"


def testErrorCodesHasSingleDefinition():
    assert importlib.util.find_spec("neurova.api.error_codes") is None, (
        "neurova.api.error_codes 与 interfaces.api_standard.ErrorCodes 双源并存")
    from neurova.interfaces import ErrorCodes as InterfaceCodes
    from neurova.interfaces.api_standard import ErrorCodes as StandardCodes

    assert InterfaceCodes is StandardCodes

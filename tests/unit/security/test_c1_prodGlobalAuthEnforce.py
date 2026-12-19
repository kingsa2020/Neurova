# -*- coding: utf-8 -*-
"""C1/NEW-X-1：生产交付模板默认开启全局鉴权 enforce，并登记环境变量元数据。"""
from __future__ import annotations

from scripts.ci import deploy_config_consistency_check as deploy
from neurova.core import env_registry


def testProductionTemplatesDefaultGlobalAuthEnforce():
    compose = deploy.parse_compose()
    assert compose["backend"]["env"].get("NEUROVA_GLOBAL_AUTH") == "enforce", (
        "docker-compose 生产模板应默认 NEUROVA_GLOBAL_AUTH=enforce"
    )

    helm = deploy.parse_helm()
    assert (helm["base"].get("auth") or {}).get("globalAuth") == "enforce", (
        "Helm values.yaml 应默认 auth.globalAuth=enforce"
    )
    assert "NEUROVA_GLOBAL_AUTH" in helm["configmap"], (
        "Helm configmap 未注入 NEUROVA_GLOBAL_AUTH"
    )
    assert ".Values.auth.globalAuth" in helm["configmap"], (
        "Helm configmap 应引用 .Values.auth.globalAuth 以便显式覆盖"
    )


def testGlobalAuthRegisteredInEnvRegistry():
    assert "NEUROVA_GLOBAL_AUTH" in env_registry.SPEC_BY_KEY, (
        "NEUROVA_GLOBAL_AUTH 必须登记进环境变量注册表（.env.example 与 R5/R13 同源）"
    )
    assert "NEUROVA_GLOBAL_AUTH=" in env_registry.renderEnvExample()

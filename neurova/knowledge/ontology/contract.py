# -*- coding: utf-8 -*-
"""UO-8：本体域契约版本单源（公开词汇表 / API / MCP / 互操作格式）。

OpenAPI 契约与 MCP 工具面都需要一个可核对的版本声明；本模块是该版本的**唯一落点**：

- `ONTOLOGY_CONTRACT_VERSION`：本体域对外契约总版本（semver）；
- `ONTOLOGY_API_CONTRACT_VERSION`：OpenAPI 形状契约版本（与快照同批推进）；
- `ONTOLOGY_MCP_CONTRACT_VERSION`：MCP server `serverInfo.version` 的唯一来源，
  两个 server（`neurova-ontology` / `neurova-agent-tools`）从这里取号，
  不再各自硬编码；
- `EXPORT_FORMATS`：九格式导出闭集（CLI 与契约描述符共用，CLI 不再私存一份）；
- `buildOntologyContract()`：契约描述符（词汇表版本/摘要、API/MCP 版本、
  导出/导入格式、标准兼容层状态）。

本模块无副作用、不写数据库、不读环境；`buildOntologyContract()` 的惰性 import
避免把兼容层模块加载进 MCP server 的 import 链。
"""

from __future__ import annotations

from typing import Any, Dict

ONTOLOGY_CONTRACT_FORMAT = "neurova-ontology-contract/1"
ONTOLOGY_CONTRACT_VERSION = "1.0.0"
ONTOLOGY_API_CONTRACT_VERSION = "1.0.0"
ONTOLOGY_MCP_CONTRACT_VERSION = "1.0.0"

MCP_ONTOLOGY_SERVER_NAME = "neurova-ontology"
MCP_AGENT_TOOLS_SERVER_NAME = "neurova-agent-tools"
#: agent 只读工具面的工具名（与 mcp_agent_tools_server.py 注册名一致）
MCP_AGENT_TOOLS_NAMES = ("team_list", "knowledge_search", "memory_search",
                         "data_query", "device_status")

#: 九格式导出闭集——每个格式在 cli._dispatchExport 都有唯一转交目标
EXPORT_FORMATS = ("turtle", "jsonld", "owl", "shacl", "prov",
                  "graphml", "gexf", "cypher", "csv")

#: 导入面：RDF/XML inert、Ossie 风格语义模型、Apache Ossie ontology 文档、OKF bundle
IMPORT_FORMATS = ("rdf_xml", "ossie", "ossie_ontology", "okf")

OPENAPI_VERSION = "3.1.0"
OPENAPI_SNAPSHOT_PATH = "contracts/openapi.snapshot.json"


def buildOntologyContract() -> Dict[str, Any]:
    """本体域对外契约描述符（确定性；无时间戳）。"""
    from neurova.knowledge.ontology import vocabulary
    from neurova.knowledge.ontology.mcp_surface import CURATED_TOOLS

    # 标准兼容层描述符各自维护版本常量，此处只引用（不复制第二份版本号）
    from neurova.knowledge.ontology.okf import OKF_VERSION
    from neurova.knowledge.ontology.ossie_official import (
        OSSIE_DOCUMENT_KIND,
        OSSIE_ONTOLOGY_SPEC_VERSION,
    )

    return {
        "format": ONTOLOGY_CONTRACT_FORMAT,
        "contractVersion": ONTOLOGY_CONTRACT_VERSION,
        "vocabulary": {
            "format": vocabulary.VOCABULARY_FORMAT,
            "version": vocabulary.VOCABULARY_VERSION,
            "iri": vocabulary.VOCABULARY_IRI,
            "prefix": vocabulary.PUBLIC_PREFIX,
            "namespace": vocabulary.PUBLIC_NAMESPACE,
            "digest": vocabulary.vocabularyDigest(),
            "endpoint": "/api/v1/knowledge/ontology/vocabulary?format=turtle",
            "jsonEndpoint": "/api/v1/knowledge/ontology/vocabulary?format=json",
        },
        "api": {
            "openapi": OPENAPI_VERSION,
            "contractVersion": ONTOLOGY_API_CONTRACT_VERSION,
            "snapshot": OPENAPI_SNAPSHOT_PATH,
        },
        "mcp": {
            "contractVersion": ONTOLOGY_MCP_CONTRACT_VERSION,
            "servers": [
                {"name": MCP_ONTOLOGY_SERVER_NAME,
                 "version": ONTOLOGY_MCP_CONTRACT_VERSION,
                 "tools": sorted(entry["name"] for entry in CURATED_TOOLS)},
                {"name": MCP_AGENT_TOOLS_SERVER_NAME,
                 "version": ONTOLOGY_MCP_CONTRACT_VERSION,
                 "tools": list(MCP_AGENT_TOOLS_NAMES)},
            ],
        },
        "exportFormats": list(EXPORT_FORMATS),
        "importFormats": list(IMPORT_FORMATS),
        "standards": {
            "ossie": {
                "standard": "Apache Ossie (incubating) Ontology",
                "specVersion": OSSIE_ONTOLOGY_SPEC_VERSION,
                "documentKind": OSSIE_DOCUMENT_KIND,
                "profile": "ossie_ontology",
                "nativeFormat": "neurova-ontology-ossie/1",
                "endpoint": "/api/v1/knowledge/ontology/export.ossie.yaml?profile=ossie",
                "importEndpoint": "/api/v1/knowledge/ontology/import-ossie",
            },
            "okf": {
                "standard": "Open Knowledge Format (OKF)",
                "version": OKF_VERSION,
                "bundle": True,
                "endpoint": "/api/v1/knowledge/ontology/export.okf",
                "importEndpoint": "/api/v1/knowledge/ontology/import-okf",
            },
        },
    }


__all__ = [
    "EXPORT_FORMATS",
    "IMPORT_FORMATS",
    "MCP_AGENT_TOOLS_NAMES",
    "MCP_AGENT_TOOLS_SERVER_NAME",
    "MCP_ONTOLOGY_SERVER_NAME",
    "ONTOLOGY_API_CONTRACT_VERSION",
    "ONTOLOGY_CONTRACT_FORMAT",
    "ONTOLOGY_CONTRACT_VERSION",
    "ONTOLOGY_MCP_CONTRACT_VERSION",
    "OPENAPI_SNAPSHOT_PATH",
    "OPENAPI_VERSION",
    "buildOntologyContract",
]

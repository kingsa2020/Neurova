# 本体教程 5 · 互操作：九格式导出、SHACL 运行时校验与 RDF/XML 导入边界

## 1. 这是什么

本体数据的进出两向：

- **导出**（`neurova/knowledge/ontology/export/` + `turtle.py`）：九种格式，
  每个模块一个 `export*(store, tenantId)` 入口，逐字节确定（排序固定），
  零第三方依赖；
- **校验**（`shacl_runtime.py`，升级卡 U1）：形状单源导出成 SHACL 文档后
  交 pyshacl 求值，`off / shadow / enforce` 三档接在写咽喉段 3 后半；
- **导入**（`rdf_import.py`）：RDF/XML 解析走 **inert 姿态**——解析结果
  与原始字节保留，但**不执行** OWL/SHACL 公理（不注册规则、不挂 shapes、
  不改判定逻辑）。

UO-8 起同域另有四个收口面（均复用既有读写通路，不新造第二体系）：

- **公开词汇表与契约版本**：`vocabulary.py` / `contract.py`，REST 读面
  `GET /v1/knowledge/ontology/vocabulary`、`GET /v1/knowledge/ontology/contract`；
- **Apache Ossie ontology 兼容层**：`ossie_official.py`，与原生 Ossie 风格文档共存
  （`export.ossie.yaml?profile=ossie`）；
- **OKF v0.2 兼容层**：`okf.py`，bundle 导出/校验/导入（`export.okf` / `import-okf`）；
- **CLI 本体即代码流程**：`neurova-ontology validate --file / diff / approve / export /
  vocabulary`（`code_flow.py`）。

## 2. 九格式导出

```python
from neurova.knowledge.ontology.turtle import serializeAll          # ① Turtle
from neurova.knowledge.ontology.export.jsonld import exportJsonLd   # ② JSON-LD
from neurova.knowledge.ontology.export.owl import exportOwlAxioms   # ③ OWL 公理
from neurova.knowledge.ontology.export.shacl import exportShaclShapes  # ④ SHACL shapes
from neurova.knowledge.ontology.export.prov import exportProv       # ⑤ PROV-O 溯源
from neurova.knowledge.ontology.export.graph_exchange import (      # ⑥⑦⑧⑨ 图交换
    exportGraphML, exportGexf, exportCypher, exportCsv,
)

documents = {
    "turtle": serializeAll(store),
    "jsonld": exportJsonLd(store),
    "owl": exportOwlAxioms(store),
    "shacl": exportShaclShapes(store),
    "prov": exportProv(store),
    "graphml": exportGraphML(store),
    "gexf": exportGexf(store),
    "cypher": exportCypher(store),
    "csv": exportCsv(store),
}
for name, text in documents.items():
    print(name, len(text), "chars")
```

- 图交换四格式（GraphML/GEXF/Cypher/CSV）走同一份图读取（主体 + 三元组边），
  节点/边标识经 `_safeIdent` 收字形；
- RDF 基线是 RDF 1.1；RDF 1.2 特性只观察不采用；
- 全部导出**逐字节确定**：同库两次导出一致（见教程 4 的往返判据）。

格式怎么选（按消费方）：

| 格式 | 典型消费方 |
|------|------------|
| Turtle / JSON-LD | RDF 生态工具、三方图库装载、本仓自解析往返 |
| OWL 公理 | 本体工程工具查看层级/互逆/函数属性等静态公理 |
| SHACL shapes | pyshacl 等校验器（运行时校验同一份文档，见下节） |
| PROV-O | 溯源/审计面（活动-断言-推导链） |
| GraphML / GEXF | 图可视化与图分析工具 |
| Cypher | 属性图数据库批量导入 |
| CSV | 表格/电子表格侧的扁平化对账 |

### 2.1 SHACL shapes 的 DSL 映射

`exportShaclShapes` 把 `ShapeRegistry` 的 JSON DSL 逐项映射到 sh: 词汇：
值约束（`pattern → sh:pattern`（按 native 前缀匹配导出为 `^(?:pattern)`）、
`in → sh:in`（字符串值逐项加引号并带投影语言标签 `@zh`，与 facts 段同形）、
`datatype → sh:pattern`（投影值是 `@zh` 字面量，`sh:datatype` 无法命中，导出用
词法正则镜像 native 判定））；
`class → sh:class` 与 native 一样校验主体被断言类型（relation 目标走
`sh:targetSubjectsOf`；concept 目标走 `sh:targetClass`）；计数约束
`minCount/maxCount → sh:property [ sh:path ... ; sh:minCount/maxCount ]`
（PropertyShape，能过 pyshacl）；concept 目标（`target_kind="concept"` +
`path.predicate`）导出为 `sh:targetClass` + `sh:property sh:path` 校验该路径的
现有值/计数；严重级发射为 `sh:severity sh:Violation|Warning|Info`。内置 6 项校验
（domain/range/…）不重复导出——它们是写面判据，不是数据形状。

## 3. SHACL 运行时校验（U1 三档）

形状的单一事实源是 `ShapeRegistry`（DSL 闭集：`in / pattern / minCount /
maxCount / class / datatype`，严重级三态 `violation / warning / info`）。
relation 目标的 `target_term_id` 是谓词；concept 目标的 `target_term_id` 是概念，
必须提供 `path.predicate` 关系谓词（缺失登记即拒），对该概念实例匹配路径上的
现有值与候选求值（覆盖「必须有状态/名称」类必需属性）。用户形状写入前由
native 求值器始终执行（与 `NEUROVA_ONTOLOGY_SHACL_RUNTIME` 档位无关）；运行时
校验再把同一份形状经 `exportShaclShapes` 导出成 SHACL 文档交 pyshacl 复核：

```python
from neurova.knowledge.ontology.shacl_runtime import (
    admissionShaclCheck, shaclMode, validateShapesRuntime,
)

print(shaclMode())   # NEUROVA_ONTOLOGY_SHACL_RUNTIME，缺省 off

# 只读报告（不写任何表）：现库全量投影 vs 形状图
report = validateShapesRuntime(store, "default", mode="shadow")
print(report["supported"], report["conforms"], report["violations"])

# 写入前 dry-run：把尚未落库的候选行拼进数据图一起校验
candidate = [{"subject_key": key, "predicate_term_id": "has_serial",
              "object_term": "BAD-001", "fact_id": "candidate_1"}]
dry = validateShapesRuntime(store, "default", mode="shadow",
                            extraFacts=candidate)
for v in dry["violations"]:
    print(v["component"], v["severity"], v["value"], v["message"])
```

三档语义（环境变量 `NEUROVA_ONTOLOGY_SHACL_RUNTIME`）：

| 档位 | 行为 |
|------|------|
| `off`（缺省） | 完全不跑，零开销，既有写入路径行为不变 |
| `shadow` | 跑并告警（logger.warning），不拒写 |
| `enforce` | 写咽喉段 3 后半：`sh:Violation` 级违规拒写（warning/info 只记录） |

pyshacl 惰性 import + fail-soft：依赖在 `requirements.txt` 里（首启链自动
安装）；旧环境未装时显式 `supported=False` 诚实降级，不炸写入面，也不假装
「校验通过」。

## 4. RDF/XML 导入：inert 姿态

```python
from neurova.knowledge.ontology.rdf_import import importRdfXml

xml = (b'<?xml version="1.0"?>'
       b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
       b' xmlns:ex="http://example.org/">'
       b'<rdf:Description rdf:about="http://example.org/a">'
       b'<ex:name>demo</ex:name></rdf:Description></rdf:RDF>')

result = importRdfXml(xml)
print(result.triple_count)     # 1
print(result.inert)            # True——公理不执行
print(result.sha256)           # 原始字节 SHA-256（导出时全量图 + 字节引用）
print(result.unsupported)      # owl#/shacl# 谓词的三元组进这里（不执行清单）
```

安全与上限（超限显式拒，不静默截断）：

- `<!DOCTYPE` / `<!ENTITY` / `ENTITY` 文本级预扫，命中即
  `RdfImportSecurityError`（XXE 面收窄——在 XML 解析器之前拦截）；
- 字节数超 `MAX_IMPORT_BYTES`（5 MiB）、三元组数超 `MAX_IMPORT_TRIPLES`
  （10000）→ `RdfImportLimitError`；
- rdflib 未安装 → `RdfImportNotSupported`（诚实形态）。

导入后可用只读预览面查看分类摘要（OC-5，管理员、按租户隔离、不写业务表）：

- `GET /v1/knowledge/ontology/imports/{sha256}/preview` 重新解析不可变工件，
  返回 `triple_count`、`inert=true`、`unsupported_total`/截断清单、
  `owl{class_count,object_property_count,datatype_property_count,sub_class_of,
  sub_property_of,disjoint_with,inverse_of,restriction_count}`、
  `shacl{node_shape_count,property_shape_count,target_class,target_objects_of,
  target_subjects_of}` 以及谓词/命名空间计数（带 `*_total` 与截断标志）。
- 预览只读：不注册术语/规则/形状、不改任何业务表；跨租户/不存在统一 404；
  外部公理仍保持 inert，执行决策留给显式审批流。

## 5. 公开词汇表与契约版本（UO-8）

- **公开词汇表**：`vocabulary.py` 把导出面实际发射的 `kbg:` 谓词闭集
  （`turtle.PROJECTION_PREDICATES`）与核心类层级（`Term` / `Concept` / `Relation` /
  `Property` / `Rule` / `Fact` / `Qualifier`）、默认命名空间与扩展前缀登记表
   渲成确定性 Turtle / JSON 文档，并给出规范化 JSON 的 SHA-256 摘要；
  - `GET /api/v1/knowledge/ontology/vocabulary?format=turtle|json`（登录可读，
    响应头 `X-Vocabulary-Version` / `X-Vocabulary-Digest`）；
  - CLI：`neurova-ontology vocabulary --format turtle|json [--out <path>]`。
- **契约版本**：`contract.py` 是本体域对外契约版本单源：
  - `GET /api/v1/knowledge/ontology/contract`（登录可读）：词汇表版本/摘要与 IRI
    策略、OpenAPI 形状版本（`3.1.0` + 契约版本 + 快照路径）、MCP server 名册与
    版本（`neurova-ontology` / `neurova-agent-tools` 两个 server 的
    `serverInfo.version` 都从本模块取号，不再各自硬编码）、导出九格式闭集与
    导入格式（`rdf_xml` / `ossie` / `ossie_ontology` / `okf`）、标准兼容层版本。
- **稳定公共 IRI**：术语 IRI 缺省 `kbg:<termId>`，`namespace` 非空时
  `<namespace>:<termId>`（基座取 `NAMESPACE_REGISTRY`）；版本化导出 IRI 形状
  `<iriBase>/<version>/<termId>`（`term_registry.versionedIri`）。词汇表头声明的
  `owl:versionIRI` 与摘要随 `VOCABULARY_VERSION` 冻结推进。

## 6. Apache Ossie ontology 兼容层（UO-8）

`ossie_official.py` 按 Apache Ossie (incubating) Ontology 开发版规范
`0.3.0.dev0` 的文档形状做双向转换与结构校验（不声称通过官方合规套件）：

- **文档形状**：顶层 `version` / `name` / `concepts`（必填）；概念
  `type` 为 `EntityType` / `ValueType`；关系必填 `name` 与 `verbalizes`，
  `roles[].concept` 引用已声明概念或内建概念，`multiplicity` 取
  `ManyToOne` / `OneToOne`；`annotations` 是规范允许的开放集合。
- **映射**：`concept` → `EntityType`；`property` → `ValueType`（`extends` 按
  `datatype` 映射内建值类型：boolean→Boolean、date→Date、number→Decimal、
  text/url→String）；`relation` → 挂在首个定义域概念下的 relationship（值域进
  `roles`，`cardinality=1` → `ManyToOne`，同时 `symmetric` → `OneToOne`）；
  本仓全部声明字段进 `annotations.neurova`，导入时无损还原；规则随顶层
  `annotations.neurova.rules` 携带并还原。
- **REST**：`GET /ontology/export.ossie.yaml?profile=ossie` 输出规范文档；
  `profile=native`（缺省）保持原 `neurova-ontology-ossie/1` 文档。
  `POST /ontology/import-ossie` 自动识别两种文档（顶层 `concepts` → 官方
  ontology 文档；`semantic_layer` → 原生风格文档），缺省 dry-run、`apply=true`
  经既有本体流水线整批成版。
- **校验与边界**：`validateOssieOntologyDocument` 做必填/闭集/未知字段/角色引用
  校验，失败显式点名；`extends` 指向未登记父类进导入预检 finding（不静默），
  `shape` 只随文档导出不导入（inert）；规范处于开发版，版本号变更须同步常量并
  重跑往返契约测试。

## 7. OKF v0.2 兼容层（UO-8）

`okf.py` 对 Open Knowledge Format v0.2 做 bundle 级双向兼容：

- **bundle 形状**：目录树中每个概念一个 Markdown 文件（路径去 `.md` 即概念 id），
  文件以 YAML frontmatter 开头并含非空 `type`；根 `index.md` 的 frontmatter 仅
  可声明 `okf_version`；`log.md` 的日期标题用 `YYYY-MM-DD`。
- **导出**：术语 → `terms/<id>.md`，规则 → `rules/<id>.md`，根 `index.md` 声明
  `okf_version: "0.2"`；标准推荐字段 `type` / `title` / `description` /
  `resource` / `tags`，本仓全字段进 `neurova` 扩展窗；body 用 Markdown 标题与
  相对链接（父类/定义域/值域/逆关系/不相交）；无时间戳/随机量，逐字确定。
- **合规校验**：`validateOkfBundle` 按规范 §11 判据实现（frontmatter 可解析且
  `type` 非空、保留文件结构检查；未知 `type`/额外键/缺可选族不判失败）。
- **REST**：`GET /ontology/export.okf`（登录可读，返回
  `{okf_version, files: {路径: 文本}}`）；`POST /ontology/import-okf`（仅管理员，
  缺省 dry-run，`apply=true` 经既有流水线成版）。非本仓来源的 OKF 概念（无
  `neurova` 负载）导入时如实跳过并计入 `skipped`，不臆造术语。

## 8. CLI 本体即代码流程（UO-8）

```bash
# 1) 只读校验并产出计划摘要（支持原生 Ossie 风格与 Apache Ossie ontology 文档）
neurova-ontology validate --file ontology.yaml --db knowledge_facts.db
# 2) 查看基线与当前实况差异（或两基线之间）
neurova-ontology diff --from kb_<id> [--to kb_<id>]
# 3) 以摘要绑定审批：摘要不匹配/预检失败一律拒且零落盘
neurova-ontology approve --file ontology.yaml --plan <64位摘要> \
  --reason "评审通过" --actor alice
# 4) 导出/公开词汇表
neurova-ontology export --format turtle --out onto.ttl
neurova-ontology vocabulary --format turtle --out vocabulary.ttl
```

- 计划摘要 = `sha256(canonicalJson({源 specs, 租户, 当前实况}))`：文档改动或本体
  实况任一变动都会让旧摘要失效（防「validate 之后状态已变仍按旧计划落盘」）；
- `approve` 只转交 `OntologyPipeline.run`——版本推进、变更账、基线快照与回滚点
  全走既有通路，不新增写路径。

## 9. 常见错误

- **concept 目标漏填 `path.predicate`**：concept 形状必须说明校验哪个关系路径
  （`path: {"predicate": "hasStatus"}`）；缺 path 登记即拒。存量脏行在求值时
  显式报「形状配置无效」，不会静默通过。
- **以为 `class` 约束客体类型**：本仓 `class` 与 SHACL `sh:class` 均校验主体
  被断言类型（含 `type_term_id` 列与 `is_a` 断言）；客体值类型约束请用
  `datatype` 或 `in`/`pattern`。
- **以为 enforce 档会拦下所有形状违规**：只有 `severity="violation"`
  的形状产生 `sh:Violation`；`warning`/`info` 形状任何档位都只记录。
- **以为导入即生效**：RDF/XML 导入是 inert 的——三元组与字节留档、
  OWL/SHACL 公理进 `unsupported` 清单但不注册规则、不挂形状。要把导入
  事实落库，请走写咽喉（教程 1）或批量装载。
- **直接信 `conforms=True`**：`off` 档返回的报告带 `skipped=True`；
  pyshacl 缺席时 `supported=False`。先看这两个标志再解读 `conforms`。

## 10. 边界与诚实声明

- **不做 OWL DL 一致性校验**：`exportOwlAxioms` 导出的是术语表上可静态
  表达的公理（层级/互逆/函数属性/不相交/单值 domain·range 等），不运行 OWL
  推理机，也不做一致性判定；多值 domain/range 是 any-of 并集，OWL 多条同属性
  约束是交集，故导出只写单值情形、多值省略（见 OWL 2 RL profile）；SHACL
  运行时只校验数据图对形状图的符合性。
- **导出面与校验面同源**：运行时校验用的形状文档与 `exportShaclShapes`
  逐字节同源（单一事实源）；本仓不重排、不翻译形状语义。
- **RDF 1.2 只观察**：生产基线是 RDF 1.1；新特性不进导出承诺。
- **inert 是刻意的**：导入外部公理直接执行，等于让外部文件改写本仓判定
  逻辑；本仓选择「留档 + 不执行 + 清单可见」，执行决策留给显式审批流。
- **标准兼容层不是官方认证**：Ossie ontology 文档规范处于 `0.3.0.dev0` 开发版，
  OKF 规范为 v0.2；本仓实现的是文档形状兼容、校验与往返契约测试，不声称通过
  官方合规套件；规范升级时须同步版本常量并重跑测试。
- **契约版本推进**：公开词汇表摘要随 `VOCABULARY_VERSION` 变化；旧快照可凭
  `X-Vocabulary-Digest` / `GET /ontology/contract` 核对，不静默漂移。

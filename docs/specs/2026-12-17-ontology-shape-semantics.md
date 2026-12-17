# 本体形状语义规格（OC-4，2026-12-17）

> 单一事实源：`neurova/knowledge/ontology/shapes.py` 求值语义与 `export/shacl.py`
> SHACL 导出逐项对齐；本文登记语义边界，守卫 `test_shapeSemanticsParity.py` 反证。

## 目标语义

| target_kind | target_term_id | path | 作用域与判定 |
|---|---|---|---|
| `relation` | 谓词 term | 可选（`path.predicate` 与 target 同） | 请求谓词匹配时：值约束（`in/pattern/datatype`）看候选客体；计数约束（`minCount/maxCount`）统计主体该谓词当前有效事实（含候选，按客体去重）；`class` 看主体被断言类型 |
| `concept` | 概念 term（含子类型） | **必填** `{"predicate":"<relation>"}` | 主体被断言类型（`type_term_id` 列 + `is_a` 事实）匹配目标概念时：对 path 谓词的现有有效值 + 候选求值；值约束逐值校验，计数约束统计条数；`class` 仍看主体被断言类型。缺 path 登记即拒；存量坏行求值显式报「形状配置无效」 |

## 约束闭集

- `in`：`constraint={"values":[...]}`；字符串精确成员。
- `pattern`：`constraint={"pattern":"..."}`；native `re.match`（前缀匹配），
  SHACL 导出为 `sh:pattern "^(?:pattern)"` 对齐。
- `minCount` / `maxCount`：整数；SHACL 导出为 PropertyShape（`sh:property` +
  `sh:path`），不再挂 NodeShape 顶层。
- `class`：`constraint={"class":"<concept_term>"}`；校验主体被断言类型匹配该类
  （`matchesDomain`），SHACL 导出为 `sh:targetSubjectsOf` / `sh:targetClass` +
  `sh:class`。
- `datatype`：`constraint={"datatype":"text|number|boolean|date|url"}`；
  native 判定（text 恒真 / number 有限 Decimal / boolean true|false 小写归一 /
  date ISO 日期 / url http(s) 带 host）。投影里事实值统一带 `@zh` 语言标签
  （rdf:langString），`sh:datatype` 无法命中，因此 SHACL 导出用词法
  `sh:pattern` 镜像（text 恒真 / number 数字字面量 / boolean true|false /
  date ISO 形状 / url http(s) 形状；date/url 的 SHACL 侧为词法近似，native 为准）。

## 与内置校验的边界

内置 6 项（domain/range/parentConsistency/disjoint/cardinality/requiredProps）
始终由 `validation.py` 在写前执行，不导出为用户 SHACL 形状；用户 shape 与内置
约束同名登记即拒（单一事实源）。

## 运行时档位

用户形状由 native `evaluateForRequest` 在写前始终执行；`NEUROVA_ONTOLOGY_SHACL_RUNTIME`
只控制 pyshacl 复核档位（`off` 缺省 / `shadow` 告警 / `enforce` 拒写 `sh:Violation`）。
pyshacl 缺失 fail-soft 显式 `supported=false`，不假装通过。

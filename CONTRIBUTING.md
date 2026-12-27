# 贡献指南（CONTRIBUTING）

感谢参与 Neurova（智星）。本文覆盖环境搭建、工程要求（核心原则 + 修复纪律）、代码规约、测试纪律与提交流程。架构全貌见 [README](README.md) 与 [文档总索引](docs/INDEX.md)；**纪律与约定的事实源见 [AGENTS.md](AGENTS.md)**（核心原则/修复教义/代码规约/测试纪律/提交纪律），项目上下文见 [docs/CONTEXT.md](docs/CONTEXT.md)。

## 快速开始

```bash
# 首次：用宿主 Python 运行安装器，创建项目 .venv 并安装依赖
python install.py

# 之后一律用项目 .venv 解释器（start.py 自身也会强制/自愈到 .venv）
# 后端（端口 9527）
.venv\Scripts\python.exe start.py --backend   # Windows
.venv/bin/python start.py --backend           # Linux/macOS
# 或一键入口 start.bat / ./start.sh（内部自动优先选项目 .venv）

# 前端（端口 8100）
cd NeurUI && npm install && npm run dev

# 后端+前端+浏览器
.venv\Scripts\python.exe start.py --chat      # Windows
.venv/bin/python start.py --chat              # Linux/macOS

# 服务健康检查
.venv\Scripts\python.exe start.py --check     # Windows
.venv/bin/python start.py --check             # Linux/macOS
```

环境要求：Python >= 3.10（`scripts/config.py` 强制）、Node.js 22+、`.env` 从 `.env.example` 复制。

> 重启**已在跑**的常驻服务（不是首次搭建）时先读 [AGENTS.md](AGENTS.md) §0 末尾两条：
> 解释器必须用项目 `.venv`，且不要把自动化会话（AI 终端 / CI runner）的
> `HTTP_PROXY`/`NO_PROXY` 原样带进子进程。两处都挡住不了启动，只会把端点掉线与
> 鉴权/LLM 降级留给运行时。

## 核心原则（动手与作答基线）

条款出处见 [AGENTS.md](AGENTS.md)「核心原则」节；此处按 `AGENTS.md` §0 三落点同步纪律镜像一份，问答与改动一律适用：

1. **先理解再动手**：动手改代码前，先读懂相关上下文（Issue/PR 背景、既有实现、约定）。
2. **结论先行**：回复开头直接给出结论或结论摘要，再展开细节。
3. **简洁表达**：多用短句，少用长句，慎用表格。
4. **基于事实**：只陈述可从代码、日志、文档中核实的内容，不臆造 API、路径或结论。
5. **尊重仓库规范**：改动遵循本仓库既有的代码风格、目录结构与提交信息规范。
6. **知识库作答**：优先依据本仓知识库（`docs/` 文档与 Issue 索引）作答，并注明参考的文档路径；
   知识库中没有相关内容时明确说明，不得凭想象补全。
7. **未接线/零调用须带影响面**：点名某处代码未接线、零调用、只写不读时，不许只给一句「死码」
   结论。要写清接线/调用后实现什么功能、数据从哪来到哪去、影响面覆盖哪些模块与端点、不接线
   会留下什么——供人据此拍板。
8. **待拍板问题须给决策影响面**：需要用户裁定的问题，先摆出各选项分别导致什么、代价与不可逆点
   在哪、影响哪些文件与链路，再给推荐项与理由；不许只丢一个选择题。
9. **Agent 代操作优先**：能给用户带来不便的运维与配置动作，能由 agent 代办的就不让用户手工操作
   ——以适用性与便利性为先，降低用户门槛；涉及用户资产（服务器、凭据、DNS 等）时必须先经
   用户显式确认，并留审计与撤销路径。

## 协作红线（无豁免）

- **中文输出**：面向人的回复、commit、文档一律使用中文；代码标识符、命令、路径与第三方 API 字段名保持原文。
- **命名风格**：函数/变量/方法用 camelCase，类/模块/类型用 PascalCase，常量用全大写下划线；
  命名简洁、语义清晰，禁用 `data`/`info`/`temp`/`handler`/`manager`/`util`/`helper`/`process`
  这类通用模糊词，除非叠加领域限定。

## 修复纪律（最高优先级）

完整条款见 [AGENTS.md](AGENTS.md) 第 1 节「修复教义」。R1–R8 无豁免，"赶时间""改动小""只是测试"均不构成绕过理由：

1. **R3 TDD 红绿灯**：先写断言缺陷/期望行为的失败测试并**跑出红灯**，再最小实现转绿，最后重构。
   提交说明按顺序附 `红灯：`、`绿灯：` 实测输出原文。红灯文件转绿前不得进 `scripts/ci/protected_tests.txt`。
2. **R1 修根因**：在产生非法状态的上游修（解耦门/契约归一/事实源唯一），严禁 consumer-only guard ——
   不许在报错处加判空、加兜底默认来消错。判据：撤销修复后，根因处不修则原故障必然复现。
3. **R5 放大视角**：修任何断链/缺陷前，grep 同契约的**全部**消费方/生产方一并修；修不了的要登记台账。
4. **R2 禁止抹除或规避表面报错**：不得删报错信息、吞异常、降级断言、把失败改写成 warning，
   也不得用「跑不起来就算过」短路门禁。报错要么被根修，要么以诚实形态暴露（显式 4xx/5xx、`not_supported`、点名原因）。
5. **R4 live-verify**：改完必须跑真实链路自证（真后端启动 + 真端点/真管线），
   不以单元测试全绿代替端到端活体验证；命令 + 输出原文进提交说明，没有真链路证据＝未完成。
6. **R6 单一事实源**：参数、枚举、口径、配置只允许一处定义；发现第二份定义时先比较再收口到一份并删掉另一份
   （含其测试与死码），而不是两边都留着再补一个同步脚本。
7. **R7 同功能实现先比后合，其余退役**：两处及以上代码/模块承担同一功能时，不许并存各调各的，
   也不许不比较就删掉弱者。固定顺序：对比优劣（正确性/覆盖面/可测性/调用方数量逐项列证据）→
   **取长补短**（并入选定那份）→ 接通（全部消费方改指它）→ 退役清理（删净其余实现及其测试与死码，与接通同批完成）。
   判据：该功能只剩一处实现被消费。
8. **R8 新旧冲突可推倒重构，淘汰代码及时退役**：新功能与旧代码发生冲突时，
   允许推倒旧实现重构；冲突越靠近契约/数据模型/控制流，越应优先推倒而不是打补丁，
   不以「旧代码还在跑」为由让新功能迁就旧结构。但推倒不是绕过 R5/R6/R7 的捷径：
   先读懂旧代码与全部调用方，按 R7 对比新旧、取长补短；重构与退役同批完成——
   旧实现、旧测试、死码、只写不读的开关/指标/文档一并删净，全部消费方改指新实现。
   过渡期允许 shadow/双跑，但必须写退役条件与期限，不许长期双轨。
   判据：重构后旧路径零消费、旧实现零残留；新功能覆盖旧功能全部消费方，旧行为回归测试不丢。

## 测试纪律（重要）

- **红绿灯 TDD**：新增功能与缺陷修复先红灯后绿灯（见上节第 1 条），不接受「实现写完再补绿灯测试」。
- 唯一测试根 `tests/` 已在 `.gitignore` 里整根豁免（`!tests/**`），普通 `git add` 即可入库——
  **不再需要** `git add -f`。跑测产物（`__pycache__` / `.pytest_cache` / `htmlcov`）与敏感件
  仍单独挡在门外，提交前 `git status` 复核即可。
- 正式测试放 `tests/unit|integration|e2e|performance/` 对应层级；临时验证脚本即用即删，不留仓库。
  历史遗留目录冻结在 `scripts/ci/legacy_test_directories.json`（含逐目录迁移目标/原因与
  已知同名 basename 清单），不得再新增标准分层之外的测试目录；`pyproject.toml` 已启用
  `--import-mode=importlib` 允许同名文件共存，定向运行测试时必须给仓库相对完整路径，
  只写 basename 会产生歧义。
- 跑测试用项目解释器：Windows 只用 `.venv/Scripts/python.exe -m pytest`（系统 Python 与项目依赖不一致）。
- **共享文件 A/B 零新增失败**：动共享文件前，先回退本任务改动跑基线，再恢复改动跑同一套；
  **失败集合必须零新增**。只对本任务点名的文件做可逆 A/B，不得裸 `git stash`、checkout 或覆盖
  未点名的在途文件；预存失败如实保留，新增失败必须根修。
- 前端实跑门三道：`npm run lint:check`（eslint，flat config `NeurUI/eslint.config.js`
  与 devDependencies 已在仓内，CI 阻塞步）、`npm run test`（vitest）与
  `npx vue-tsc --noEmit`（CI 同款，见 `.cnb.yml` 的 `frontend` 段与
  `.github/workflows/ci.yml`）。
- **提交前门钩子**：首次参与先运行 `python scripts/githooks/install.py` 安装
  `commit-msg`（红灯/绿灯/live-verify/净 LOC 证据门）与 `pre-commit`
  （受保护测试收录门）两个本地钩子；钩子只装本工具管理的两件，不覆盖他人钩子。
- **模型可见文本先 case 后修**：模型可见文本（工具描述/任务书/验收 rubric/prompt 模板）
  改动必须先 case 后修：先提交对该文本会失败、对改后文本通过的 eval case（红→绿自检），
  case 标注来源（Issue/事故/评审）与成本口径；评测默认手动跑并标注成本，
  CI 只跑判据单测，不接付费模型跑（机制见 `neurova/benchmark/suite_eval.py`）。

## 代码规约

- **深模块模式**：模块经 `agent_ref` 依赖注入访问 Agent，禁止直接 import（循环依赖靠懒加载 `__getattr__` 打破——不要随手把局部 import 提到模块级）。
- **单例**：懒创建型单例必须走 DCL（double-checked locking）+ RLock，`neurova/agent/` 包的 `__init__` 链回 tool_executor——新增模块导入注意懒加载。
- **SQLite**：多线程访问走 `threading.RLock`，WAL 已在 `core/connection_pool.py` 开启；schema 变更加入 `core/db_migration.py` 注册表（PRAGMA user_version），不要只写 IF NOT EXISTS。
- **i18n**：11 语言与 zh-CN 严格对齐（`src/i18n/__tests__/locale-consistency.test.ts` 守卫）；新增键用 additions+merge 工作流；法语等含撇号文案注意转义。
- **前端主题**：全站禁硬编码色值（`themes.test.ts` 契约），颜色令牌见 `src/styles/variables.css`。

## 提交规约

**测试与提交硬门（CI 与 git 钩子强制，无豁免）**：

- Conventional Commits：`feat(scope): ...` / `fix(scope): ...` / `docs: ...` / `chore: ...` / `refactor(scope): ...`。
- 单任务单 commit；面向人的 commit 正文一律用中文，并说明动机与根因（不只是改了什么）。
- commit 正文按顺序包含：
  - `红灯：` + 实测输出原文；
  - `绿灯：` + 实测输出原文；
  - `live-verify：` + 真实后端/端点/管线验证命令与输出原文；没有真链路证据＝未完成；
  - 同一行 `净 LOC：生产池 +N/−M`（生产池仅 `neurova/` 路径，测试代码不计入）
    + 字面「去向」清单，逐条列明新增代码位置。
- **提交前 A/B 自证**：涉及共享文件时，先回退本任务改动跑基线，再恢复改动跑同一套；失败集合必须零新增。
- 并行会话协作：**严禁 `git add -A`**；只允许 `git commit --only -- <逐文件路径>`，
  不碰未点名的在途文件。

**提交前自检清单**：

1. 有没有先跑红再转绿？红/绿输出原文拿到了吗？
2. 修复点在上游根因处吗？撤销修复故障会复现吗？
3. 同根因的其他命中点全查了吗？
4. 真后端链路验证了吗？证据进提交说明了吗？
5. 新增失败为零吗（A/B 比对过吗）？
6. 净 LOC与去向写了吗？只 `--only` 点名自己的文件了吗？

## 安全

发现安全漏洞请勿公开 issue——流程见 [SECURITY.md](SECURITY.md)。

## 文档

- 结构性文档进 `docs/` 编号分层目录（0-index 至 11-legacy，索引在 [docs/INDEX.md](docs/INDEX.md)）。
- 过程性分析/临时报告不进 docs 根目录（历史教训：根目录曾堆 40+ 散落文件）。

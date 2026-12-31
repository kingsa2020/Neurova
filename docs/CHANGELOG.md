# Neurova Changelog

> 本文件只记录**版本级摘要**；逐笔变更历史以 `git log` 与发布页为准，本文件不重复展开。
> 版本号唯一事实源：`neurova/__init__.py` 的 `__version__`。

## 未发布变更（main 分支）

- **升级注意（2026-12-08 安全收口）**：`computer_use/cli_session._sessionPath` 的会话
  快照路径由 `sha1` 改为 `sha256`，且**不做别名兼容**。升级后旧 CLI 会话快照不再命中，
  按保留期自然过期；这是显式取舍，不是缺陷（背景见 `ce87c762e`）。

## 当前版本

**1.0.1-beta3**（读自 `neurova/__init__.py::__version__`，核对基准 2026-12-31）

- 版本线：`1.0.1-beta3`（1.0.0 之后第三个迭代预发布；相对 1.0.1-beta2 的增量发布）。
- 数据库升级：相对 1.0.1-beta2 无 schema/迁移变更（无新增域/列/表）；1.0.0 → 1.0.1 的
  `neurova.core.db_upgrade` 自动检测升级机制保持有效并兼容 1.0.0 直接升级（8 个新迁移域 + 5 个既有域推进，详见 1.0.1-beta1 更新说明），启动时由 `bootstrapRuntimeServices()` 调用，亦可手动执行
  `python -m neurova.core.db_upgrade [--data-dir DIR] [--dry-run]`。
- 代码内架构自称：**Neurova CogArch 1.0.0**（见 `neurova/execution_engine/__init__.py`、
  `neurova/cognitive_layers/meta_cognition_layer/__init__.py` 等模块 docstring）。
  设计文档中的「CogArch 2.0」是 2026-05-12 的设计快照代号，与代码内版本标识不一致时，
  以代码为准。

### 1.0.1-beta3 更新内容（对比 v1.0.1-beta2，按 git 历史 `v1.0.1-beta2..HEAD` 归纳，共 86 笔提交）

#### 新增功能

- 任务管理删除闭环与路由收口：`tasks_api` 新增 `DELETE /tasks/{task_id}`（复用 `_requireTaskAccess` 属主或 admin 门、非属主 403、不存在 404、`@json_store_mutation` 删后 `_save_store()` 落盘，响应 `{"code":0,"message":...}`）；对外路由收口为单段 `/api/v1/tasks/{task_id}`（含 `/move`），旧双前缀 `/api/v1/tasks/tasks/{task_id}` 标 `deprecated=True` 保留兼容期并挂 `Deprecation: true` / `Sunset: Wed, 27 Jan 2027 00:00:00 GMT` 响应头与 WARNING 监测；前端/鸿蒙调用面与 OpenAPI 快照同步
- QClaw 渠道入站 webhook 与出站闭环接线：补齐 webhook 验签、`ChannelMessage` 构造、事件投递、媒体发送委托、工厂层 `inboundSupported`/凭证策略、删绑定清 token 缓存，从「只有出站半条链」转为入站/出站完整可用
- Session Sync 入站实时观察广播：`channel_router.make_handler` 的 `observe_sync` 条件放开到 `process_inbound(session_id=...)` 的 Session Sync 路径（REST/WS 共用 `_dispatchSyncMessage`），该路径的思考/工具/正文流式过程进入 Web 实时观察
- Provider 配置、密钥与模型发现体系收口：ProviderConfig 正式新增 `auth_method`/`headers`/`config` 生成参数字段并持久化，新增 `neurova/llm/provider_advanced_config.py` 单源解析/校验并贯通运行面客户端与 `ProviderInfo` 回读；全仓唯一主密钥入口 `get_master_key()`（`NEUROVA_MASTER_KEY`）统一 Provider/凭据池/触发器 secret 加解密，配置主密钥后启动自动兼容读取旧空口令密文并立即按主密钥重加密落盘（主密钥不匹配保留原配置并 ERROR，不静默改写；未配置时启动自检告警）；模型发现改为元数据合并、保留用户显式 `context_window`/`max_output_tokens`/`input_types`/`reasoning` 及探测结果/显示名；统一通用与 OpenRouter 两套模型过滤实现并补齐无前缀模型系列与 `output_modalities` 匹配；免 Key 服务商（opencode/kilo-code/lm_studio 等）三套平行判定收口并放通运行面客户端
- 上下文窗口单源与增量预算静默续轮：新增 `model_metadata.metadataContextWindow` 单源判定与统一上下文窗口查询（收口 `llm_router` 跨 provider 子串匹配、`model_facts` 只看 active provider 元数据后退静态表、`chat_compaction`/`LLMClient`/`model_admin`/`context_pool`/`injector` 各自解析，消除同一模型 1048576/None/40000 多套口径）；显式 4096 窗口（`context_window_source=user_config/user_override/manual/probed*`）不再被默认占位哨兵覆盖；按增量预算静默续轮
- 知识域：增量同步保留数值 `0` 水位（仅缺失或空字符串视为无水位），同游标水位不前进/回退/末行缺失抛可诊断 `ValueError`，末页有合法水位即返回 `SourceCursor` 检查点；切块策略分派与预览契约修复并接通社区检索（K01–K09：`_recursive/_code` 传 `params`、句子正则保留中英文句末与连续标点、`_parentChild` 返回 `{children, parents}` 并按字典列表回显、`max_chars`/`overlap` 显式 0 不被默认值吞）；企业连接器改由 `_AsyncHttpClientLifecycle` 持有生命周期受控 `httpx.AsyncClient`，`health`/`fetchBatch`/`_requestRows` 全部 `await`，网页检索/健康检查不再阻塞事件循环
- Neurflow 与脚本工作流：语音节点接入真实 TTS 管理器（优先工作流上下文注入的 `tts_manager`，其次当前 Agent 实例；`persist_bytes` 落盘返回本地文件路径、可访问 URL 与引擎名，空字节诚实失败；旁白按实际落盘数与台词总数回报）；情感查询非法 `emotion_type` 显式返回 `status=failed` 并点名字段与合法值（缺省/空串才表示不限类别）；脚本工作流 runId 改名称前缀截 24 字符+秒级时间+完整 32 位 uuid4（journal 截断保留末尾 44 字符唯一后缀），续跑拒绝未消费历史与未决 callIntent，启动帧移除未消费 `replayCalls` 并改追写日志（`WorkflowJournal.append` 线性追加）
- 鸿蒙/移动端：AIGC 产物 URL 经 `resolveMediaUrl` 去重 `/api/v1` 前缀（原拼出 `/api/v1/api/v1/...` 全 404）；`HttpClient` 统一拒绝非 2xx 抛 `HttpError(status, bodySummary)` + `http:error` 事件，`removeConfig success=false` 归一非零 code；通知 `listNotifications` 仅 `unreadOnly===true` 才带 `read=false`、`getUnreadCount` 解析 `{total,unread_count}` 并映射 `message/created_at→body/createdAt`；移动端配对确认字段统一蛇形 `device_name`/`device_type`（后端 `ConfirmPairingRequest` 补 `device_type` 并持久化，原恒 `unknown/mobile`）；渠道集成删除改用 `this.selectedAgentId`；冷启动接入 `ConfigManager.loadFromPreferences` 恢复本地偏好
- 备份与安全：备份恢复链路统一 raw bytes（修复二进制文件恢复损坏与 LEGACY 无 `meta.json` 的 `KeyError`）；管理员候选口令迁入 Windows 凭据管理器并删除明文本地件、清理测试源码明文口令；评测运行归属改取路由级认证身份（禁止 anonymous 回落）并隔离跨用户 run 读取；工具结果载荷纳入渠道出口脱敏（`privacy_gate.TOOL_RESULT_KEYS=("result","content")`，JSON 递归键名打码 + 纯文本复用 `sensitive_info.SUMMARY_RULES` 单源，`visibility=private` 丢弃结果键）；指令落库前 `_sanitizeText` 脱敏（失败 fail-closed `[REDACTED]`）；参考媒体出站统一 SSRF 逐跳校验 + 响应体积上限 + 超时限制；UNC 路径（含正斜杠 `//`）零 I/O 短路复用远程盘判定

#### Bug 修复

- 渠道同步/流式：`_sync_event` 以 `event.seq is not None` 为成功判据返回 bool，工具结果广播标志改回合级 `ChatContext.sync_tool_events_emitted`/`sync_tool_events_failed`（失败粘住不再抑制聚合兜底），`_sync_final_reply` 返回 bool 并按真实结果置 `reply_final_synced`，未同步时回发路径补完整 AGENT_REPLY，防止工具结果/定稿丢失（f5f00f4bb）
- 用量记账与错误可见性：`multi_model_client` 抽出 `_recordUsageStages` 分阶段隔离内存记账/SQLite 历史落盘/原生成本/校准采样并输出带阶段名 WARNING（归一化失败回退估值继续入账），`_recordNativeCostSafely` 收口流式成本，其余 8 处裸 `except Exception: pass` 改可见告警（c4f5eef04）
- 模型调用策略：402 配额/余额耗尽不再进入 429 等待重试（`model_error_policy`/内层 per-provider 快速重试按 quota 语义分流）；错误包装保留 `status_code`/`headers`/`response`/`cause`，`Retry-After` 统一从元数据取（服务端退避间隔不再被丢弃回退 20s/30s 默认值）；模型上下文窗口查询改走公开 `list_providers` 并记录元数据异常（原读取不存在属性恒空转）；显式 4096 窗口不再被判为占位哨兵
- Provider/认证：免 Key 服务商判定三套合一（管理页/模板/发现/运行面一致）；主密钥统一与旧密文自动迁移；模型发现保留用户显式配置；模型过滤统一并补齐无前缀系列与输出模态
- 电脑操控安全护栏：`step_executor._preStepStop` 三类安全护栏读取失败改 fail-closed（`cancel_guard_error`/`pause_guard_error`/`user_control_guard_error`，零动作执行 + WARNING + `_nextHint` 拒绝提示），审计账本/任务状态护栏/断路器记账失败留 WARNING，`settle` 失败留 DEBUG
- ASR：惰性引擎冷加载改 `concurrent.futures.Future` 跨事件循环共享单飞（专用单 worker 线程池，超时/取消只放弃本次等待不重复启动加载，解决 `asyncio.Lock` 跨 loop 报错与 `to_thread` 不可取消重复加载）
- 媒体与文件：语音波形 `audioWaveform` 改流式分块解码（不再整段 PCM 载入内存），Telegram 语音上传改传文件对象（不再 `f.read()` 全量 bytes）；sidecar 冷重建分组前对会话文件排序，消除 glob 顺序依赖；UNC/正斜杠路径零 I/O 短路
- 安全与供应链：根修 5 条 CodeQL 告警（`_wecomEncryptOf` 多项式 ReDoS 改线性 `str.find`、session_manager 路径注入、栈/明文日志、shell 失败结构化返回等）；工具结果渠道出口脱敏；指令落库前脱敏；备份恢复字节损坏与明文口令；benchmark 运行归属跨用户隔离；参考媒体 SSRF 校验；`memory` 元认知旧路由缺属主门退役收口到带属主门读面
- 记忆：`MemoryCompressor._semantic_compression` 遵守 `max_group_size`/`max_memories_per_group` 单组上限，TF-IDF/IDF 限单批次（M01/M02）；实装 `_aggregate_group` 聚合压缩策略并停止把异常包成零变化（M03）；批量编码逐项校验有效向量、禁止零值污染缓存（M04）；待算去重改保序字典、修正返回注解 `List[List[float]]`（M05）；情感关键词改单源投影并退役空权重导出（D04）；Markdown 导入统一 `agent_id` 权威并收口 `get_audit_logger`（P3-1）；退役零消费归档裁剪与规则摘要死路径（D03）
- 工作流/Agent/认知：`_initialize_component` 先按 `inspect.signature` 绑定签名再单次执行，禁止函数体 `TypeError` 重试（W05）；`WorkflowJournal` 与启动帧收口（W01/W02/W06）；`ProactiveBehaviorEngine._persist` 改走全仓单源 `atomic_write_text`（唯一 `mkstemp` + fsync + 路径锁 + `os.replace`，Windows `PermissionError` 有限退避重试）（T06）
- API/部署：OpenAPI `operationId` 按完整挂载路径与当前方法归一化（修复 11 组 24 个重复 operation）；Agent 导入回滚改 `asyncio.to_thread(shutil.rmtree)` + `asyncio.sleep` 退避；Helm `database.persistence.mountPath` 单源驱动卷挂载与 `NEUROVA_DATA_DIR`/`NEUROVA_SESSIONS_DIR`；中文首页四个悬空链接收口并补 `README_zh-CN.md` 活跃层扫描
- 鸿蒙/移动端：`agent_config.json` 移除非严格 JSON 块注释并补严格 JSON 同形守卫；AIGC URL 双前缀；HttpClient 非 2xx 拒绝；通知筛选与未读计数；配对接字段与 device_type；渠道集成删除所选 Agent；冷启动配置恢复；渠道集成删除与模型清单契约对齐
- 前端/协作/安装器：清理 123 条未使用声明并固化 `noUnusedLocals`/`noUnusedParameters` 严格类型门（R03）；后端信封解包收口 `unwrapApiEnvelope`；`canvas_bridge` 只保留真实 `neurflow` 导入来源（D01）；嵌套字段提取统一 `_extract` 单源并保留旧别名（R01）；`installer-wpf` 清理未编译遗留 `MainWindow.xaml.cs` 并守卫编译输入唯一（D02）；退役引用不存在模块的 `scripts/demo_optimization.py`（D05）与无引用孤儿 console 覆盖脚本（P3-3）
- 测试与 CI：收紧 7 处 `assert ... or True` 恒真断言并修复指令落库敏感原文泄露测试盲区；清理死测/假绿测试并隔离 live 集成测试（P2-11）；同名测试方法覆盖消除（T05）；同名函数守卫拆分跨机器活扫描与显式本机台账输入（T04）；修复误报守卫/重名测试/日期单例漂移（52725d6ab）；工作流/桌面/移动端单测夹具改用正式鉴权与正确时序（T01/T02/T03）

#### 优化与改进

- 启动与运行性能：`ModelContextWindow` 查询统一单源、`LLM` 错误包装保留响应头、`ASR` 单飞、语音波形流式解码、`encode_batch` 保序字典去重、`WorkflowJournal.append` 线性追加、企业连接器异步化、`Agent` 导入回滚异步退避
- 单一事实源重构：`pattern_miner` 退役逐模式回扫旧三函数（6bcbd13f0）；`ScriptedExecutor` 测试桩迁出生产包到 `tests/fixtures`（3a168a51e）；RSI 验证评分收口单模块函数（bcbf4558b）；模型输出上限查询收敛单一实现（9d01f37f2）；Agent 访问门三端点收口 `agent_access.userCanAccessAgent` 单点（f23a85c4b）；LLM JSON 提取收口 `core.json_extract` 并退役四处重复实现（e24145abd）；SRT 时间戳收口 `core.time_utils.formatSrtTimestamp`（722df47db）；`voice_lane` 显式标注未接线骨架（f7474c9bb）；删除 0 字节遗留 `docs/11-legacy/CONTRIBUTING.md`
- 渠道文档与契约：厘清 `streamOutSupported` 与 `streamEdits` 双能力位语义并补契约守卫（f0fb458b2）
- 依赖升级：tiktoken 下限抬至 `>=0.14.0`（#114）、numpy 下限抬至 `>=2.2.6`（#113）、NeurUI npm-minor-patch 组 5 项（axios/marked/vue-router/eslint-plugin-vue/globals，#108）
- 文档与守卫：签名口令迁入 Windows 凭据管理器并删除明文本地件（1d190d662）；活跃层悬空链接扫描补 `README_zh-CN.md`（7d2d02956）；`R02` 折叠同效条件分支与重复类常量（5ddcd98a2）；`R01` 嵌套字段提取单源（e50600167）

### 1.0.1-beta2 更新内容（对比 v1.0.1-beta1，按 git 历史 `v1.0.1-beta1..HEAD` 归纳）

#### 新增功能

- 渠道出站流式与 Web 实时观察：渠道回合支持 `stream_mode` 驱动的 `OutboundStreamSink` 与适配器编辑/分页/回执能力；Web 端订阅会话 WS 即可实时看到主 Agent 的思考/工具/正文过程（AGENT_STREAM_CHUNK / AGENT_TOOL_CALL 生产点与前端消费）；补齐重放标记与隐私门控；修复非流式回合重复广播 AGENT_REPLY 定稿
- 语音回复升级为原生语音气泡（五渠道）：飞书语音回复改 `ffmpeg/opus → 上传 file_type=opus → msg_type=audio`（新增 `encodeVoiceOpus`，libopus 单声道 16kHz 32k）；Telegram（sendVoice）、Discord（Voice Messages flag=1<<13）、QQ 官方 WS（v2 files + msg_type=7）与 OneBot、企业微信（AMR-NB 上传临时素材 + msgtype=voice）原生语音气泡适配，转码→上传→发送并如实报失败；无语音类型的渠道（钉钉机器人/WeCom aibot/微信 ilink 等）不伪造
- 电脑操控 RA 系列：RA-1 快照令牌生命周期（帧代次、时间衰减、画面变化失效、坐标覆盖面）；RA-2 业务幂等四态（在途 claim、dirty、不确定态、投递态回带）；RA-3/4/5/6/9 控制模式三态、急停覆盖（暂停位覆盖 computer_shell / computer_ssh_exec / 设备桥 / remote_exec）、被控端契约（guest 分项授权与能力广告）、MCP 导出收口（ToolAnnotations/scope 授权/限额）；RA-7 语义树口令字段固定打码 `[REDACTED]`；流式 lane 结果字段更名 `voice_available`
- Agent 长任务自动续轮：TokenBudgetGate 在工具轮任务未完成时返回 `INTERRUPT_AND_CONTINUE`（注入自动续轮提示并翻页），主出口 `isLoopExit` 时 BYPASS 交 GoalGate 验收；补 OpenAI 非流式路径 usage 累计
- 开源协议切换为 MIT + NO CLAUDE License（MITNC-1.0）

#### Bug 修复

- 流式收尾三问题根治：轨迹落盘序列化（TTS audio_data bytes / event_emitter callable 致 trace json.dumps 必炸、整条轨迹保存失败）、FunASR 子进程被 coverage 遮蔽（RSI G0 世代门禁被拒）、SSE done 在正文结束后延迟 47–82s
- 跨轮上下文修复：附件注入标记携 `file_id`、历史恢复按 `metadata.attachments` 补句柄、新增 `attachment_read` 原语（只认 file_id + 属主校验 + `max_chars` 有界截断，同步 schema/分派/权限/工具目录快照）；历史窗口改按落盘 user/assistant 行选窗（不再把 tool_calls 展开后切 `[-20:]` 挤掉任务原文或清空历史）；新增 TurnExecutionAnchor（逐批登记在途工具调用、`update_plan` 写计划槽、失败/取消落点写「未完成状态」段，下一轮「继续」有据可依）
- ASR 与语音：惰性引擎预加载离开事件循环 + 冷启动/推理超时分层（首条语音占位根因）；批式 FunASR 中文转写去掉逐字空格
- 工具层：四类工具连败根因（门拦截自锁 / 工作区豁免 / fake-ip / 只读判定 / park 回灌）；预存失败清理与同类工具缺陷（工作区回落 / 死网络盘 / 结果契约 / 门控拒绝 / 路径声明）
- 渠道：已进入 agent 回合的失败不再被入站队列重投（同内容三进 agent 根因）
- LLM / 音频：流式降级 stream 参数冲突；TTS 引擎名三处同源
- 启动链路：统一启动入口解释器口径为项目 `.venv`（start.py 早交接/探测/提示文档）
- 电脑操控 §3.3 残余修复批：TTL 清理 / 在场单源 / 审计保留 / 远程会话回收 / 设备屏幕工具；远程控制面批：宿主误落 / guest 缺口 / 脱敏残留 / 只读误标
- 安全：CodeQL 64 条告警收口（18 条实修 + 46 条逐条核验登记，含明文日志/栈泄露/路径注入/ReDoS/SSRF）；`model_admin` 清除吞异常棘轮两处；REST computer 命令入口经 TurnState 门面写轮身份并补读方台账
- 记忆：线索向量通道加分封顶于主路头名，保住 TM-1 描述性 top-1 地板
- 脚本/CI：脚本路径引导、UTF-8 钉 stdout 与 Kai 导入 `sessions_dir` 接线修复；OSV 预检认干净 JSON 扫描不再误杀为无裁决；依赖审计允许清单接入离线/直连双通路 + transformers 安全升级；模型管理契约测试对齐一键综合探测与编辑落库

#### 优化与改进

- 启动性能：后端冷装配去重（`neurova.agent` 懒导入 / providers 25 salt 并行解密 / EntryLedger 治理批量 / 路由预热 / /health 限流组档延迟初始化 / tool_park 顶层导入），`start.py` 双端 14.3s 就绪
- 会话加载提速：console_reads.getHistory 去重重试、session_manager 文件前缀匹配隔离兄弟会话、sidecar key 归一、冷索引去重、前端 switchSession 并行/分页时间线
- 依赖升级：NeurUI npm-minor-patch 组 7 项（d3-force-3d/dompurify/maplibre-gl/three/vue/playwright/plugin-vue）与 10 项 + mermaid 13 主版本（共用一份锁重编）、Tauri 桌壳 tauri 2.13.1 / tauri-build 2.8.1、npx-runtime context7-mcp 4.9.14 三处同源、pip 批五笔（anthropic 2.x 对齐重编双锁）
- 架构与重构：删除已退役空壳包 `neurova/shared_core`；原生协议客户端请求体组装收口为 `NativeBodyMixin`
- CI/测试与文档：单元分片 CI 剩余 9 项失败收口（互操作路径/分片登记/子端 UTF-8/DNS 替身）；同名函数盘点守卫在无本地台账 CI 上按条件跳过；受保护子集存量失败收口；OpenAPI/API 清单/组件表与死线台账重生成并修文档悬空引用
- 发布工程：新增 `.github/workflows/release-asset-mirror.yml`（workflow_dispatch：CNB 源下载 → 校验 sha256 → `gh release upload --clobber`），解决本机 GitHub 大附件上传慢导致超时的问题

### 1.0.1-beta1 更新内容（对比 v1.0.0，按 git 历史 `v1.0.0..HEAD` 归纳）

#### 新增功能

- 知识本体体系：本体语义栈对齐 GB/T 48000.3-2026（术语定义、五类型数据属性、等价类、IRI 命名空间）；CQ 自动 oracle 体系（25 条生产 CQ 全部 measured）与掩码推理/事实补全（MIE）账本可回放；来源信任自动估计与逐源校准、低置信身份与低接地事实复核队列、原型候选审批与自动晋升；本体运营读数（使用榜/缺口队列/影响面建议）与知识检索统一上下文入口（items/terms/facts）
- 本体互操作与治理：公开词汇表与契约版本、Ossie/OKF 兼容层、本体即代码 CLI、RDF/XML 惰性导入（DOCTYPE/实体拒收）与字节级无损导出、OWL 导出补齐 disjoint/单值 domain·range、SPARQL 事实元数据投影（reification）、SHACL 语义补齐与 native/pyshacl 对齐、查询期本体感知校验/多态查询/派生属性闭包/松弛阶梯/多语言术语解析、规则外推缺口挖掘、CQ 驱动 TBox 扩展、schema 编辑自带理由与证据锚点、知识包（v1 格式、导入导出、admin 下载、跨租户审计）
- 记忆检索与治理（HS-01..31）：检索 token 预算打包与源块邻接展开、标签过滤 tagsAny/All/Exclude 与 minScore、持久检索追踪与读面、召回失效与反撤回标记、queryDate 有界乘性 boost 与时间解析表扩展、重排链降级与本地词法特征、常驻答案结构化正文/增量刷新/版本历史、memory_versions 版本快照、provenance 溯源、foresight 验证闭环、合并复核队列持久化（DB v15）、统一 LLM 调用账本（DB v16，默认无原文/全量 opt-in 脱敏）、指令/使命硬规则（DB v17）、记忆注入特征防护 MemorySecurity fail-closed、安全模式库扩展（Luhn/审计指纹）、写入抽取六维纪律与事件时间抽取、近重复对账与证据迁移、实体归一复合评分、D7 评测矩阵扩展（12 类×≥2 case）、写后自动巩固批窗、scan 任务感知切块
- 记忆召回融合 M1 默认开启，PHL 预测门（failure/intent/cost/sideEffect/missingInfo 预测头，默认 shadow）、TKG 外部主体坐标与显式主体键、掩码重建探针、蒸馏候选自包含+实体显化、M5 每源校准影子诊断、M5-lite 跨文档合成候选（证据约束+人工审阅+默认关）、M5.2 合成条目精确题面短路
- 电脑操控（CUA）：快慢双模解析器与自动断路器（A1）、computer_fast 工具族与自适应可见性（A2）、共享授权器与五类风险门（A3）、会话作用域/帧缓存/TurnVisionBudget（A4）、动作后验证 effect_check 与未核实账本（A5）、零模型命令自动快通道（B1）、长程任务轻量护栏（B2）、执行前只读探针 computer_probe（B3）、模式评测矩阵与 cua_sim（B4）、能力驱动流式观察/语音/覆盖层 lane（B5）；动作收据与 computer_action_status、区域截图/OCR 裁剪、App/窗口生命周期、剪贴板、树元数据与 CJK 词元合并、UIA 可靠性旋钮（J1–J10）
- 递归自我进化（RSI）：EvolutionPolicy 接运行时消费（canary/影子并发/单代预算）、MetaEvaluator 免人工自动调参（phase 4 硬门）、多臂协同世代（打包/冲突检测/联合验证/谱系归一）、改进器自动换版、canaryWindow 调参入账、每代遥测入账、跨期证据隔离默认开启、全局演化预算门、SignalBus 进程内总线、error_reflection 与回滚点发布
- LLM 凭据池 S0–S4：同服务商多 API Key 数据面、持久化封禁表与同模型换凭据、租户发布全局共用与租户份额、凭据选择 fail-closed 与健康告警/metrics 计数；模型能力一键综合探测、编辑配置落库与思考档位对齐；累计 token 预算按模型能力/窗口自适应；流式 completion token 估值兜底
- 可选运行库首启自动安装（ASR: torch/funasr/whisper、browser 可选项）与模型权重首启后台预取（ModelScope→hf-mirror→HF→自定义直链）
- 安全收口：生产交付模板默认开启全局鉴权 enforce、统一工具执行治理链+默认 Agent 属主门、SSRF 统一边界、沙箱环境白名单与插件/上传/产物路径边界、PreToolUse 失败关闭与 guest_agent 无 token 拒启、敏感键脱敏单源与密钥存储失败关闭、浏览器会话内存 access + HttpOnly refresh Cookie（localStorage 不再存 token）、WebSocket 短时单作用域 ticket、URL query token 兼容面退役、验证码/邀请码模型全路径加锁回滚
- 移动端：鸿蒙 H-01..H-20 一批（设备桥 armed 门与 cancel、能力授权与 hello 重报、推送死分支清理与屏幕尺寸/网络监听、设置嵌套 section 写入与语言切换、敏感字段清单单源与路由守卫、401 统一刷新/登出与 HUKS 写入代次、截屏全异步、设置快照回写）；安卓 A-01..A-11（登录门控、设置/管理域体检与删除确认、设备桥能力/白名单实时同步与 MediaProjection 授权、AIGC 产物短时 ticket、登出竞态代次丢弃、截屏资源复用/通知批处理/凭据 scoped 契约）
- 部署：fnOS（飞牛）安装向导建首账号+前后端端口可配置（校验/冲突检测/运行期切换）；Windows 单文件安装器（Tauri NSIS 内核 + WPF 界面壳）
- 3D/2D 图谱工作台：3D 星系外观（星流底层/星云光臂/辉光/相机巡航/行星公转/悬停星芒/焦点降透明）、2D 力导向布局、社区图层节点着色与悬停摘要、九格式图谱导出
- 跨端能力：NeurFlow 参数化子流模板（输入契约/表达式点路径/输出映射/版本固定）、技能池 agent/tenant/public 隔离与共享流转、模型 model_runtime.schema 读面、凭据池前端只读呈现、本体 UO/AK 前端入口适配
- 评测体系：25-CQ 生产 oracle 全部 measured（25/25）与模拟域 25-CQ 矩阵、multimodal-v1 扩到 31 题（OCR/ASR/音频音名执行器）、四套评测扩题到每类≥20 并做确定性 dev/held-out 切分、多跳评测四臂、code_exec 沙箱评测车道、Agent 级无/有本体配对评测
- 数据库自动升级：新增 neurova.core.db_upgrade，安装新版后首次启动自动检测数据版本并逐库应用未执行迁移；安装器 NSIS postinstall 钩子在升级安装时立即执行；覆盖 memory v10→v17、evolution_jobs v3→v4、knowledge_evaluation v2→v4、pending_memories v7→v8、dependency_graph v1→v2 及 8 个新迁移域

#### Bug 修复

- 安全：批量属主门收口（项目/移动聊天/共享组/知识导入/工作区、房间读/人格宪法/growth/图谱/本体推理/trace、调度任务/分析面板/ACP/外部 Agent 握手、沙箱会话/看板/语音纪要、agent 包/迁移导出、usage-overview）；上传流式上限、通信消息封顶与沙箱 session TTL；守护者异常失败关闭与防火墙主机/路径边界；文件工具与路径守卫封住数据根凭据/执行配置/他 agent 工作区；凭据选择/轮换异常留痕、已配置 Key 属主可见明文其余仅掩码
- 知识库：创建去重与同源覆盖纳入统一事务、rollback 与共享/副本写入事务化、update_chunk 事务+FTS 同步、混合检索按可见集过滤再 take、CSV/TSV 空行与分页计数同口径、企业源保留 sync_interval 与增量游标、共享租户投影失败停游标并记错、飞书同步删除 fail-safe 与内容指纹/stale 防回写、/versions 可见性门、recorded_at 用 rowid tie-break
- 记忆：召回 0 分候选过滤与中文词元匹配、向量候选 0 分不入 RRF、增量 TF-IDF 词表扩维补齐旧向量、语义搜索嵌入缓存改有界 LRU、缺失表入迁移注册表、常驻答案接活聊天/版本落盘/D8 重放、媒体资产与记忆双向回指、蒸馏属性读取修复、召回单源统一、时间线尾部读取行偏移索引
- LLM：凭据池实例缓存刷新（改 Key 后仍 401）、流式空响应耗尽候选显式报错、非流式 529 回退流式、模型下线 400 归可回退、provider base_url 过 url_guard、指数退避末次失败预算、keyless Ollama 凭证判据、lm_studio 专用 Provider、运行期 provider/model 增删改即时刷新
- 电脑操控：UIA 线程 COM 公寓初始化（CoInitialize 失败）、computer_shell 引号/超时/cwd/venv PATH、Playwright 缺内核回退系统 Edge/Chrome、file:// 预览误拦、dom_snapshot 描述预算、computer_wait 首轮超时未初始化 cur、光标定位失败不误点、截屏/OCR 修复
- 核心/API：连接池 close_all 竞态与句柄兜底关闭、PooledConnection close 后拒绝复用+双检锁、health_checker 聚合/注册读写锁、数据根 import 期固化改调用期解析（F-46 残余）、统计副路径写读失败可见化、request_archive 计数器锁化、UsageHistoryStore 常驻连接可关闭、子进程输出 UTF-8→OEM 兜底、LogLevel 单源、console WS 无 Agent 显式 error 帧与会话属主复核、重连重放 fresh 过滤、timeline 分页语义、非流式 chat 与流式同源 metadata/附件、session 缺省聚合全部日期分片
- 启动/部署：启动器竞态误杀后端与错误被吞（模型页「操作失败」）、启动器 venv/依赖缺失自愈、run_server reload/workers 父进程不预装配、打包形态补 SPA 静态面、BACKEND_PORT 读 NEUROVA_PORT 修复
- 渠道/工具：工具结果成败判据识别后台/暂停非终态信封、工具账本 call ID 生成、MCP OAuth/登录契约修复、QClaw token 缓存加锁、iLink token_file 根限定、定时任务 max_runs/孤儿恢复/线程池超时、统一双调度器到 TaskScheduler（旧 AgentScheduler 与 collaborate/workflow 退役）、hooks 下沉 asyncio.to_thread 与热重载、backup 源现算并移出事件循环
- 移动端：鸿蒙 H-01..H-20、Android A-01..A-11 的登录门控/设置体检/设备桥同步/MediaProjection/短时 ticket/登出竞态/截屏复用/通知批处理/凭据 scoped 契约等全部修复
- 依赖漏洞：hono 4.13.28 / mysql2 3.27.0 / es-toolkit 1.54.0、undici 7.30.5/8.14.1、vue-i18n ^11.5.0、cross-spawn/glob/minimatch 抬版，npm 审计树归零
- 图谱：星系被压扁/缩小与连接线发绿（灯光）根因修复、行星公转冻结、节点选中无关边保持橙色光纤等视觉修复

#### 优化与改进

- 性能：antd 按需装配（入口 chunk 1021KB→151KB）、首屏图表运行时懒加载、SSE 增量解析/轮询串行化、知识检索复用可见集快照与共享分词、叙述层差异 upsert、会话时间线行偏移索引与流式逐行读、trace 索引定位避免 rglob、连接池 PRAGMA 复原、protectedDataPaths 缓存、usage-overview/analytics 摘要短 TTL 缓存
- 架构与单一事实源：技能三模型收口 neurova.skills 单源、时间/设置/管理员门/rdflib/数据根单源、neurflow storage.py 拆领域 mixin、console/mobile API 阶段拆分、死码退役（不可达模块/零引用符号/EKI 死优化器/旧协作骨架等）
- CI/门禁：pyflakes 新增行增量门、except: pass / return None 吞异常基线棘轮、CodeQL 告警清零、OpenAPI 快照与 API 清单同步、受保护测试子集扩编
- 依赖升级：httpx 0.29、fastapi 0.162.5、uvicorn 0.54、websockets 16.1、vite 8/vitest 5/nanoid 6、Tauri 壳 glib/gtk 升级（RUSTSEC-2024-0429 版本修复）、mermaid 12
- 3D 图谱视觉多轮打磨（星系布局、辉光、扫光、行星公转、悬停降噪等）
- 文档：README/README_zh-CN 更新、CONTEXT/PRODUCT_GUIDE/架构文档刷新、API 读数清单重生成、CHANGELOG 更新
- 数据库迁移治理：缺失表入 db_migration 注册表、user_version 推进，本次新增 db_upgrade 自动检测与升级

## 版本标签（`git for-each-ref refs/tags` 实测，2026-11-19）

| 标签 | 日期（tag 创建日） |
|------|--------------------|
| v0.0.1 | 2026-06-05 |
| v1.0.0-beta1 | 2026-09-06 |
| v1.0.0-beta2 | 2026-09-09 |
| v1.0.0-beta3 | 2026-09-16 |
| v1.0.0-beta4 | 2026-09-16 |
| v1.0.0-beta5 | 2026-09-29 |
| v1.0.0-beta6 | 2026-11-01 |
| v1.0.0-beta7 | 2026-11-03 |
| v1.0.0-beta8 | 2026-11-05 |
| v1.0.0-beta9 | 2026-11-07 |
| v1.0.0-beta10 | 2026-11-10 |
| v1.0.0-beta11 | 2026-11-12 |
| v1.0.0-beta12 | 2026-11-13 |
| v1.0.0-beta13 | 2026-11-15 |
| v1.0.0-beta14 | 2026-11-18 |
| v1.0.0-beta15 | 2026-11-21 |
| v1.0.0 | 2026-12-01 |

> 逐版本变更明细请按 tag 区间自查：`git log v1.0.0-beta15..v1.0.0`。
> 本文件不逐笔罗列 commit，避免与 git 历史形成第二份会漂移的事实源。

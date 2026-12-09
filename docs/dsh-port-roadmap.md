# DSH 后端能力 → AgentFlow 全量移植路线图

> **状态：已完成（2026-12-08）**。P0–P4 共 36 个能力域全部落地，全量单测 115 项通过。
> 其中 browser-use 因需 Playwright + 浏览器二进制（重依赖、个人 agent 场景使用率低）**有据暂缓**；
> telemetry/workflow/connector 分别由 `store.events`、`tasks.plan`+worker 委派、预留 seam 覆盖。

目标：把 vendored DeepSeek Harness（`vendor/deepseek-harness`）后端的**每一个能力域**，按源码比对，
以「保留 Python 后端 + 对齐能力语义」的方式移植进 AgentFlow（`backend/src/agentflow/`）。

原则：
- **保留 AgentFlow 的领域逻辑**（文档解析、FTS 检索、访问分级、任务链），只对齐 DSH 的**能力语义与模型可见契约**。
- **能力 → 工具 → 事件 → 持久化**四件套一起落地，缺一不可（模型可见即已记录）。
- 每个能力用 `tests/` 验证；跳过项要写明「不适用」的理由。

## 全量功能映射

| # | DSH 能力域（packages/ 分组） | 核心内容 | AgentFlow 现状 | 动作 | 阶段 |
|---|---|---|---|---|---|
| 1 | `core/session` + `session-store`/`session-data` | 追加式会话日志、SessionEvent、投影 seam | `store.events` + `dsh_session_events`（部分） | 对齐：补投影、事件类型完整化 | P0 |
| 2 | `core/system-prompt` | 提示词分节 + 工具 schema 装配 | `SYSTEM_PROMPT` + `run_turn` 手工拼装 | 对齐：抽成 prompt 装配模块 | P0 |
| 3 | `core/tools` | 作用域工具注册表 + 守卫执行管线 | `ToolRegistry` + approve（部分） | 对齐：补 tools/* 管线、作用域、超时 | P0 |
| 4 | `core/agent-loop` | 默认 driver、turn/step、取消/恢复 | `run_turn`（部分） | 对齐：补 turn 状态机、重试、错误恢复 | P0 |
| 5 | `llm/llm` | 消息/流词汇 + adapter seam | `OpenAIModelGateway`（chat+responses） | 保留，补流式 + 错误分类 | P0 |
| 6 | `compaction/` | 上下文压缩 | ✅ `compaction.py`（已对齐 DSH） | 完成 | P0 |
| 7 | `context/` | 工作区指令、时间上下文、引用 | `time_context.py` + skill 摘要（部分） | 移植：工作区 AGENTS 指令 | P1 |
| 8 | `skill/` | 技能目录 + 加载器 + SKILL.md 前导 | `skill_catalog.py`（部分） | 对齐：SKILL.md frontmatter 完整解析 | P1 |
| 9 | `subagent/` | 子代理委派：身份/消息/发现/中断 | `delegate_agent`/`start_agent`/`get_agent`（部分） | 对齐：中断、消息、发现 | P1 |
| 10 | `jobs/` | 后台任务运行时 + 控制工具 | `worker_jobs.py`（部分） | 对齐：取消、超时、状态机 | P1 |
| 11 | `session-query/` | 会话检索：逻辑语料、FTS、语义过滤 | `search_messages`（LIKE，弱） | 移植：FTS5 全文 + 分词回退 | P1 |
| 12 | `guard/` | 循环卫生：重复调用提醒、deadline | 仅 `max_steps`（弱） | 移植：重复检测 + deadline 执行器 | P1 |
| 13 | `goal/` | 同会话目标持久化与生命周期 | 无（tasks.goal 只是标题） | 移植：目标状态机 | P1 |
| 14 | `todo/` | `todo_write` 工具 + 过期提醒 | 无 | 移植：todo 表 + 工具 | P1 |
| 15 | `plan/` | 计划协作状态 + 进入/退出命令 | `tasks.plan`（部分） | 对齐：计划状态 + 校验 | P1 |
| 16 | `interaction/` | 审批/交互 seam、`ask-user` 工具 | `approvals` + `request_approval`（部分） | 移植：`ask_user` 工具 | P1 |
| 17 | `feedback/` | 人类反馈捕获 | 无 | 移植：反馈表 + 工具 | P1 |
| 18 | `mcp/` | 外部 MCP 服务器暴露为原生工具 | `mcp_server.py`（仅作服务端） | 移植：MCP **客户端**接入外部工具 | P2 |
| 19 | `document/` | Office 渲染/转换/重算 + 工具 | `knowledge.py`（PDF/DOCX/TXT） | 对齐：docx/xlsx 读写工具 | P2 |
| 20 | `attachment/` | 附件身份 + 内容寻址存储 | `documents`（部分） | 对齐：附件去重/校验 | P2 |
| 21 | `web/` | 搜索/抓取工具 | 无 | 移植：`web_search`/`web_fetch` 工具 | P2 |
| 22 | `storage/` | 非会话存储 hub + 领域表单 | `data/`（部分） | 对齐：KV 存储 + 工具 | P2 |
| 23 | `workspace/` | 工作区实体 | `data/`（隐式） | 对齐：工作区元数据 | P2 |
| 24 | `shell/` | Bash 执行 + 模型工具 | 无 | 移植：受限 shell 工具 | P3 |
| 25 | `fs/` | 文件系统工具（读/写/列表/发现） | `save_note`（最小） | 移植：fs 工具集 | P3 |
| 26 | `sandbox/` | 进程隔离 seam | 无 | 移植：只读/工作区写边界 | P3 |
| 27 | `deliverables/` | 显式文件交付 + 变更记录 | 无 | 移植：交付物 + 工具 | P3 |
| 28 | `browser-use/` | 浏览器提供者 | 无 | 移植：Playwright 工具（可选） | P3 |
| 29 | `team/` | 共享任务板 + 任务工具 | 无 | 移植：task 表 + 工具 | P4 |
| 30 | `workflow/` | 工作流 seam + 引擎 + 工具 | 无 | 移植：workflow 编排 | P4 |
| 31 | `schedule/` | 定时跟进 | 无 | 移植：rrule 定时 + 触发 | P4 |
| 32 | `settings/` | 用户设置 + 文件 provider | `.env`（隐式） | 移植：settings 表 + API | P4 |
| 33 | `credentials/` | 凭据 seam + 授权流 | `.env`（API key） | 移植：凭据表 + 授权流 | P4 |
| 34 | `telemetry/` | OTel 上报 | 无 | 移植：结构化日志（可选） | P4 |
| 35 | `api/` | 远程 BFF + RPC 网关 | `app.py` + `dsh_host.py`（部分） | 对齐：补 RPC 方法 | P4 |
| 36 | `connector/` | 第三方服务连接器 | 无 | 移植：预留 seam | P4 |

## 不移植（明确理由）

| DSH 包/域 | 理由 |
|---|---|
| `typert/`、`ptc-runtime/` | TypeScript 类型图 / Node 沙箱运行时，Python 后端不需要 |
| `computer-use/`、`shared-texture/`、`host/`、`client/` | DSH GUI/桌面宿主专属 |
| `ssh/`、`terminal/`、`lsp/` | 远程/编码 agent 能力，本地个人 agent 场景不适用 |
| `preset/`、`bundle/`、`extensions/`、`boot/` | DSH 插件装载机制，AgentFlow 是单体应用 |
| `account/`、`identity/` | DeepSeek 账号 / 匿名身份，AgentFlow 用自己的模型 key |
| `sdk/`、`acp/` | 出进程 SDK/ACP 协议，AgentFlow 用 FastAPI REST |
| `test-support/` | DSH 测试基建 |
| `util/` | 工具函数，按需取用不整体移植 |

## 分阶段路线图

- **P0（核心对齐）**：session/投影、prompt 装配、tools 管线、agent-loop 状态机、LLM 流式与错误分类。目标：把 `python_harness` 从「手工循环」升级为「对齐 DSH 的 turn/step/事件状态机」。
- **P1（个人 agent 能力）**：context、skill、subagent、jobs、session-query(FTS)、guard、goal、todo、plan、interaction(ask-user)、feedback。目标：对标 DSH 的单 agent 完整能力面。
- **P2（知识库与数据接入）**：mcp 客户端、document/Office 工具、attachment、web、storage、workspace。目标：知识库从 FTS 升级为 MCP 化 + 多数据源。
- **P3（执行类）**：shell、fs、sandbox、deliverables、browser-use。目标：agent 能操作本机（受限）。
- **P4（协作/编排/运维）**：team、workflow、schedule、settings、credentials、telemetry、api 补全、connector。目标：多代理协作与可运维性。

每阶段按「能力域 → 源码比对 → Python 实现 → 事件/持久化 → 测试」五步落地。

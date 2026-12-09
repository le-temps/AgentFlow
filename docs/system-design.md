# AgentFlow 系统设计与验收映射

## 架构

浏览器中的 React 工作台调用本机 FastAPI。FastAPI 将文档、任务、消息和事件保存到 SQLite；每个任务由 Planner、Researcher、Writer、Reviewer 顺序协作。四个角色通过 `AgentRequest → AgentResponse` 契约调用。Researcher 使用本地 FTS5 检索，返回文件 ID、文件名、位置、片段和相关度；其他角色通过 OpenAI 兼容的 Chat Completions 接口调用模型。

任务执行状态为 `queued → running → waiting_approval / paused / completed / failed`。用户可在计划确认节点修改步骤，或在暂停/失败后改道。每个 Agent 调用记录输入、输出或来源、模型名、耗时和错误；SSE 将事件推送到前端，持久化事件可按任务重新读取。草稿可流式显示，最终结果在 Reviewer 之后交付。

模型接口出错时，Planner 回退到本地检索计划；Writer 或 Reviewer 出错时只交付带位置的原文片段并记录 `degraded` 事件。没有原文证据时明确说明不足。补查改写后会再次交给 Reviewer；最终引用必须匹配本次检索到的文件名和位置，否则退回原文片段。Reviewer 拒绝且补查无结果时，不发布未获支持的草稿。

## 数据模型

| 表 | 用途 | 关键关系 |
|---|---|---|
| `folders` | 知识库目录 | 父目录可选 |
| `documents` | 文件名、解析后正文与访问级别 | `folder_id → folders`；检索按访问级别过滤 |
| `chunks`, `chunk_search` | 文本片段与 FTS5 索引 | 删除文档级联删除片段并同步索引 |
| `tasks` | 目标、计划、游标、状态、结果、计划审批标记及可读上限 | 任务是执行与恢复单元；检索受任务可读上限约束 |
| `messages` | 多轮用户/助手消息 | `task_id → tasks` |
| `events` | 可回放 Trace 和 SSE 事件 | `task_id → tasks`，自增 ID 作为流游标 |

## API 与工具契约

FastAPI 自动生成的接口说明在 `/docs`。主要接口：

- `POST /api/tasks`：`{goal, require_plan_approval, access_level}`；`GET /api/tasks/{id}` 查询状态。
- `POST /api/tasks/{id}/approve-plan`：可带修改后的 `plan`；`POST /api/tasks/{id}/reroute` 在暂停、失败或待审批时改道。
- `POST /api/tasks/{id}/pause`、`/resume`、`/messages`：干预、恢复和多轮续接。
- `GET /api/tasks/{id}/events` 与 `/stream`：完整事件回放与流式进度。
- `POST /api/documents`（支持 `access_level` 表单字段）、`GET /api/search`：文件入库与检索。
- MCP 子 Agent：`uv run --extra integrations python -m agentflow.mcp_server`，工具 `search_documents(query, limit)`；对应 [SKILL.md](../.agents/skills/agentflow-knowledge/SKILL.md)。

## 取舍与边界

Python/FastAPI 适合快速实现编排、文档解析和 API；React/TypeScript 负责可观察、可干预的工作台。前后端在同一仓库开发，生产式本地运行由 FastAPI 提供构建后的静态文件，一条命令启动。SQLite 便于本地复现和事务化保存；若以后需要多用户并发，再迁移到服务端数据库。FTS5 无额外向量服务，适合当前可演示的本地数据量，语义召回与中文复杂检索仍需专项评测。PaddleOCR 为可选依赖，以免普通文档场景承担模型下载成本。

当前模型使用量和 Token 成本尚未从兼容 API 统一采集，因此 Trace 中不报告虚构的成本。任务暂停在步骤边界生效；正在执行的模型请求不会被强制取消。文档访问控制采用「级别 + 任务可读上限」的简单模型，在检索层过滤；它防的是把机密内容送进模型 prompt 和第三方 API，而不是多用户间的横向隔离——多用户 RBAC 仍需独立的身份与授权体系。外部写操作、支付、跨产品 Agent 会话、日历和主动通知属于后续产品方向，不计入本课题 P0/P1 的已实现范围。

## 回答正确性与幻觉边界

当前有三层运行时约束：Researcher 只从已入库片段取证；Reviewer 根据证据审稿，补查改写后再次审稿；程序检查最终引用的文件名和位置确实出现在本次检索结果中，拒绝虚构引用。模型失败或引用校验失败时只交付原文片段。它们能降低无来源回答和伪造引用的风险，但不能证明“真实引用支持对应结论”：模型可能误读、遗漏反例，或者引用真实但说错数字。

评测因此要区分检索召回、引用存在性、逐条主张支持和最终答案正确率。当前 20 条 mock 任务只证明工程链路；真实模型分数尚无。下一轮验收应增加错误数字配真实引用、互相矛盾的文件、资料缺失、过期资料和诱导性文档，再由独立评审与人工抽检核对每条关键事实。对不能核实的结论，产品应明确说明不确定性。

## 开源源码参考

- [LangGraph](https://github.com/langchain-ai/langgraph) 将持久化执行和人工介入作为有状态工作流的核心能力。AgentFlow 当前用 SQLite 任务游标、计划审批和事件表实现同一类最小闭环；以后步骤与分支显著增多时，可评估迁移到其 checkpoint 机制。
- [Microsoft Agent Framework 的人工审批示例](https://github.com/microsoft/agent-framework/blob/main/python/samples/03-workflows/checkpoint/checkpoint_with_human_in_the_loop.py)把审批请求作为可序列化的工作流状态。AgentFlow 的 `waiting_approval` 与计划事件借鉴这一思路，使重启后仍能看见待确认任务。
- [Codex 开源 harness](https://github.com/openai/codex)提供会话、事件、工具与权限分层的参考。当前课题只实现文档范围内的本地 Agent 协作，没有直接接入 Codex 运行时。
- [τ²-bench 的结果状态评测](https://github.com/sierra-research/tau2-bench/blob/main/docs/evaluation.md)说明最终环境状态应优先于逐步复刻参考轨迹。当前评测器检查任务完成、步骤和引用，但还没有外部操作环境，因此不报告实际操作成功率。

[AutoGen](https://github.com/microsoft/autogen) 已由维护方归档，当前不选为新依赖。上述项目用于核对设计取舍；AgentFlow 仍保持本地一条命令启动和小而可读的执行内核。

## 原文档功能验收

| 要求 | 实现入口 | 自动验证 |
|---|---|
| 一条命令本地启动、工作台前端 | `scripts/start.py`、`frontend/src/DesktopApp.tsx` | `tests/smoke_http.py` |
| 规划、四个 Agent、动态补查 | `engine.py`、`agents.py` | `tests/test_p0.py` |
| 目录与文件、PDF/DOCX/TXT、删除索引同步 | `knowledge.py`、`store.py`、`app.py` | `tests/test_p0.py`、HTTP smoke |
| 多轮消息、暂停恢复、Trace、引用 | `engine.py`、`store.py`、SSE | `tests/test_p0.py` |
| 计划确认、用户改道、失败降级 | 任务审批接口与前端按钮 | 单元测试、HTTP smoke |
| MCP + Skill | `mcp_server.py`、SKILL.md | `tests/test_mcp_integration.py` |
| ≥20 条任务评测 | `evals/cases.json`、`evals/run.py` | `evals/report-mock.json` |

上述自动验证覆盖功能链路，不等于真实模型的任务完成率。真实模型评测需要配置模型 API 密钥后运行。

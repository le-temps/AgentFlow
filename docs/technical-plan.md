# AgentFlow 技术方案

## 一、总体设计

用户在 Electron + React 工作台输入目标。FastAPI 创建任务并写入 SQLite；路由层选择普通对话、个人 Agent 工具循环或知识任务。知识任务由 Planner、Researcher、Writer、Reviewer 依次处理；个人 Agent 可以调用工具及委派后台子 Agent。消息、计划、审批和执行事件持久化后，通过 SSE 更新到前端。

```text
桌面工作台 / 飞书 / DSH
          ↓
FastAPI：任务、消息、文件、审批、SSE
          ↓
路由与执行引擎 ── Python Harness（模型 ↔ 工具循环）
    ├─ 知识工作流：Planner → Researcher → Writer → Reviewer
    ├─ 委派任务：知识 Agent / 专项 Agent / 后台 worker
    ├─ 本地工具、MCP、Skills、人工审批
    └─ SQLite：会话、任务、文档、索引、事件、检查点
          ↓
对话、引用、进度与 Trace 回放
```

## 二、P0

| 要求 | 当前实现 | 现阶段边界 |
| --- | --- | --- |
| 任务与工作台 | 每个目标生成任务 ID；SQLite 保存状态、计划、游标、消息和事件。支持多轮消息、暂停、恢复及删除会话。服务启动时将遗留的 `running` 任务置为 `paused`，可继续处理。 | 暂停主要在步骤边界或执行循环检查点生效；进行中的外部调用不保证立即终止。 |
| 规划与编排 | 知识路由由 Planner 生成步骤，Researcher 按步骤检索；Reviewer 可提出补查问题，触发追加计划、再次检索和修订。用户也可修改计划并改道。 | 知识工作流主要是顺序执行；还不是通用的依赖图调度器。 |
| 多 Agent | [统一契约](../backend/src/agentflow/workflow/agents.py)使用 `AgentRequest → AgentResponse`；已有 Planner、Researcher、Writer、Reviewer 四个明确职责。Researcher 返回检索片段与来源，主引擎汇总。个人 Agent 另可通过工具委派专项 Agent。 | 四角色知识工作流是固定编排；专项 Agent 的能力与工具权限依具体注册方式而定。 |
| 知识库与文件 | 目录树、上传、删除、重命名、移动均有 API；[检索模块](../backend/src/agentflow/retrieval/knowledge.py)解析 PDF、DOCX、TXT，按位置分块。SQLite FTS5 支持全文检索；配置 embedding 服务时增加向量召回、RRF 融合与可选重排。外键和触发器在删除文档时清理片段、向量及全文索引。 | 当前“多知识库”主要表现为同一库中的多目录管理，没有独立知识库配置与隔离。扫描版 PDF 的 OCR 是可选依赖；向量与重排依赖可用模型服务。 |
| 对话与可追溯 | 模型草稿和最终输出以事件增量推送；SSE 支持按事件 ID 续读。消息历史、计划、Agent 调用、工具结果、引用和失败原因可回放。知识回答校验引用的文件名与位置是否出现在本轮检索结果中。 | 历史上下文与摘要支持多轮，但指代消解依赖模型表现；引用存在性校验尚不能证明每条结论都被原文支持。Trace 是运行事件，不包含模型隐藏思维链。 |
| 前端 | [React 工作台](../frontend/src/DesktopApp.tsx)提供知识文件管理、任务输入、计划进度、Markdown 回答、证据面板；[Trace](../frontend/src/TraceView.tsx)与[时间线](../frontend/src/TraceTimeline.tsx)展示轮次和调用过程。 | 界面功能已经落在项目内，最终可用性仍应以桌面端完整演示验收。 |

典型链路：`目标 → 建任务 → 路由 → 规划 → 检索与执行 → 写作 → 评审/补查 → 引用校验 → 输出与 Trace 落库`。

## 三、P1：进阶能力与当前实现

| 要求 | 当前实现 | 现阶段边界 |
| --- | --- | --- |
| MCP + Skill 暴露 | [本地 MCP Server](../backend/src/agentflow/mcp_server.py)暴露 `search_documents(query, limit, clearance)`；[知识检索 Skill](../.agents/skills/agentflow-knowledge/SKILL.md)写明启动命令、调用方式和引用要求。 | MCP 返回检索结果；调用方仍需遵守资料访问级别和引用规则。 |
| 多 Agent 协作进阶 | Writer 形成草稿，Reviewer 对照目标和证据审查；可要求 Researcher 补查，再交 Writer 修订、Reviewer 复审。专项 Agent 委派由工作单限定输入与验收条件。 | 目前有角色分工和评审，没有通用投票/辩论机制。 |
| 人工介入 | 任务支持计划确认、工具审批、暂停/恢复与失败后改道；审批和状态变化写入事件。 | 审批覆盖已接入的工具执行路径，不能据此推断所有外部系统操作都有同等保护。 |
| 失败降级与自愈 | Planner 失败回退本地检索计划；Writer/Reviewer 失败可退回带位置的原文片段；错误原因写入 Trace。个人 Agent 执行循环有检查点、重复调用防护与错误处理。 | 降级以保留证据和可恢复性为主，不保证任意外部工具失败都能自动换路成功。 |
| 任务级评测集 | [固定评测集](../evals/cases.json)包含 20 条任务；[运行器](../evals/run.py)检查完成状态、答案术语、检索召回、引用文件、计划步骤和 Agent 角色，支持 mock/live 两种模式。另有更大规模的真实场景用例文件。 | 验证工程链路 |
| 并发与依赖调度 | [后台 worker](../backend/src/agentflow/delegation/worker_jobs.py)使用线程池，支持最多 4 个并发任务、超时标记和协作式取消。 | 尚未实现通用 DAG 依赖调度；超时标记不等于强制停止正在运行的线程。 |

## 四、P2：选做能力与当前实现

- **长期记忆**：已有会话摘要、长期目标和本地 Agent 活动记录，可为后续轮次提供上下文；尚不是完整的自动语义记忆系统。
- **多 Agent 通信**：已有工作单、后台结果回传和共享任务信息；尚不是任意 Agent 之间的通用消息网络。
- **Trace 可视化**：前端提供轮次、工具调用和时间线视图；成本、延迟与质量指标仍需与真实模型使用数据结合。
- **算法优化**：已有混合检索、RRF 和可选重排。



# Python Harness 接入说明

参考本机 `D:\Develop\Pycharm\LLM_For_Letemps\Study_Github\deepseek-harness` 的 `docs/architecture.md`、`docs/subsystems/tools.md`、`docs/subsystems/subagent.md` 与 `packages/skill/tool-skill/README.md`。AgentFlow 使用自己的 Python 实现，不复制 DSH 的 TypeScript 运行时。

## 当前执行链

```text
用户消息 → Router(agent / knowledge / chat)
  agent → Python Agent Loop → 模型适配器 → 工具注册表 → Worker / Skill / 知识检索
  knowledge → 原有 Planner → Researcher → Writer → Reviewer
  chat → 原有直接对话
```

- `python_harness.py`：模型与工具循环，支持 Responses API 和 Chat Completions 的函数调用。每轮最多 8 步；工具参数经基本类型和必填项检查。工具注册表只暴露当前许可的能力。
- `engine.py`：组装个人 Agent 的工具与 Worker。模型可同步调用 `delegate_agent`，也可通过 `start_agent` 启动后台任务，再用 `get_agent` 按 ID 查询。`search_documents` 仍受资料访问级别限制。
- `worker_jobs.py` 和 `store.py`：后台 Worker 立即返回 ID，状态与结果存 SQLite；单任务最多 4 个未结束 Worker。进程重启时未完成任务标记为 `interrupted`。
- `external_agents.py`：仅在设置 `AGENTFLOW_EXTERNAL_AGENTS=codex,claude` 且本机已安装对应 CLI 时注册 Codex 和 Claude Code。每次委派使用隔离工作目录、只读工具和独立任务文本，只取最终答复；CLI 的账户登录由用户自行配置。
- `pending_messages`：主 Agent 正在运行时，`POST /api/tasks/{id}/messages` 立即返回 `queued: true`，消息写入 SQLite；当前轮结束后合并进入下一轮。`GET /api/tasks/{id}/events` 和 SSE 包含 `message_queued`、`messages_accepted` 事件。
- 会话检索：完整消息保存在 SQLite，模型请求只加载最近 20 条并提示存在更早记录。个人 Agent 可用 `search_messages` 按当前任务搜索旧消息，再以 `read_message_context` 根据消息 ID 读取前后文；搜索词按字面值处理，结果限制在所属任务内。尚无 DSH 的自动模型摘要、Token 压力触发和溢出重试。
- `skill_catalog.py`：仅扫描工作区 `.agents/skills/<name>/SKILL.md`。提示词只包含 Skill 摘要；`read_skill` 按精确名称读取正文。
- `events` 表：保存 `harness_step_started`、`harness_request`、`harness_model_reply`、`tool_call`、`tool_result` 与 Worker 事件。模型实际看到的消息和工具声明随请求事件持久化，便于复盘。

## 接下来的边界

1. 工具审批：目前只注册只读能力。写入、支付、交易、发送消息等动作需要按工具和作用范围申请用户授权，并把决定持久化。
2. 外部 Agent Provider：Codex 与 Claude Code 已有单次只读 CLI 适配器；WorkBuddy 等尚需接口适配。当前还没有外部 Agent 的持续会话、进度回传和精细能力声明。
3. 后台回调：Worker 完成或失败后，结果以独立的 `worker` 消息进入原任务，并唤醒个人 Agent 汇总；繁忙时并入下一轮队列。后续仍需增加通知去重、用户打断时的优先级策略和高频状态消息降噪。
4. 恢复与取消：主会话可从消息记录重建；Worker 进程重启后标为中断，尚不支持原步骤续跑。长时工具调用没有强制中断。
5. 工具 schema：当前只校验常用字段类型、必填项与额外字段；复杂 JSON Schema 和输出 schema 需要完整验证。
6. 前台机动性：同一任务运行中可接收消息，进入下一轮批处理；当前轮的模型调用不会被即时打断，仍需实现 steer/queue 策略和取消传播。

上述状态是当前实现边界，不代表 DSH 全部能力已移植。运行链路不依赖 DSH CLI。

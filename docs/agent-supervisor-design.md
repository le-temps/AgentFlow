# 主管 Agent 与专业子 Agent 的融合方案

## 产品定位

用户提供的 Super Agent 文章将价值归结为接手任务创建、分派、跟进和协调。AgentFlow 采用一个面向用户的入口；任务、Worker 会话和模型上下文是后台实现。界面围绕“交代工作、查看结果、补充信息”组织，只展示需要用户决策的授权、等待和失败节点。对长期目标，用户应能回到同一入口继续交代，系统负责找到关联任务。

五项产品验收维度：

| 特性 | AgentFlow 的目标行为 | 当前差距 |
|---|---|---|
| 统一性 | 一个主入口，任务进度在侧栏可查 | 当前任务仍以独立会话呈现，尚无跨端同步 |
| 连续性 | 任务、决策、证据和用户偏好跨重启保留 | 已有任务事件与恢复游标，缺长期记忆 |
| 机动性 | 后台 Worker 运行时，入口继续接收新请求和纠偏 | 已有后台委派与任务 ID；同一主任务运行时仍拒绝新消息，缺入队与纠偏 |
| 统筹性 | Router 按复杂度拆分、派发、跟进、验收 | 已有个人 Agent / 资料路由与基础工具、Worker 目录；复杂度分级和验收仍缺 |
| 主动性 | 按时间、事件或目标触发，重要变化才提醒 | 尚无触发器和通知策略 |

目标数据流：`用户输入/外部事件 → 事件归一与去重 → Router → WorkOrder/Worker → 验收 → 用户可见结果`。Router 保留快速回答简单问题的能力；复杂或耗时任务异步派发，立即返回任务 ID。Worker 的步骤轨迹按 ID 保存，Router 只保留目标、关键决策、进度和结论，需要时再读取细节。事件处理要区分新任务、已有任务补充与无需行动的噪声；高频事件可短窗合并，但用户直接输入优先响应。

## 目标

用户只给目标。主管 Agent 判断任务类型、复杂度与风险，选择直接回答、调用本地子 Agent，或委派给已配置的外部 Coding Agent。主管负责汇总结果和验收，不要求用户知道执行者。当前实现了个人 Agent 与资料任务路由、Python 工具循环、基础 Worker 目录和同步/后台委派，以及资料任务的 Planner → Researcher → Writer → Reviewer 固定流程；复杂度分级、外部 Coding Agent 与统一验收仍未接入。当前代码边界见[Python Harness 接入说明](python-harness-design.md)。

## 路由流程

1. **任务判别**：模型输出结构化 `TaskDecision`，包含 `task_type`（问答、资料综合、代码、文件操作等）、`complexity`（简单、中等、复杂）、`risk`、`required_capabilities`、`reason`。执行层校验枚举、已注册能力、预算和权限；模型不能凭空指定工具。
2. **选择执行方式**：简单问题可直接回答；资料任务用当前 RAG 链；复杂任务拆成有依赖的 `WorkOrder`。每单只指定目标、输入引用、预期产物、验收条件、最长时间和可用能力。并行仅用于互不依赖的只读子任务。
3. **分派**：主管从能力目录选本地 Agent 或外部 Agent 适配器。Skill 描述能力、输入输出 schema、权限和何时适用；运行时由适配器调用公开 API、SDK、CLI 或 MCP，不能把 Skill 文件当成已执行的能力。
4. **回收与验收**：所有执行者统一返回 `WorkResult`，含状态、摘要、产物 URI、证据、错误和成本。主管检查验收条件；代码任务必须读取实际 diff、测试结果和工作区状态，资料任务检查来源与关键主张。失败时仅在预算内重试、换执行者或请用户介入。
5. **交付**：主管汇总被验证的产物、未解决问题和来源，记录每次路由、委派、审批、结果与验收事件。

## 最小契约

```json
{
  "work_order": {
    "id": "uuid", "parent_task_id": "uuid", "capability": "code.edit",
    "goal": "修复指定错误", "inputs": [{"uri": "workspace://repo"}],
    "expected_outputs": ["patch", "test_report"],
    "acceptance": ["相关测试通过", "diff 仅涉及授权路径"],
    "permissions": ["workspace.read", "workspace.write"],
    "deadline_seconds": 600
  },
  "result": {
    "status": "completed", "summary": "...",
    "artifacts": [{"uri": "workspace://repo/patch", "kind": "patch"}],
    "evidence": [{"uri": "workspace://repo/test-report", "kind": "test_report"}],
    "error": null
  }
}
```

内部状态还应保存 `provider`、外部会话 ID、幂等键、启动/结束时间和调用预算；密钥只留在适配器配置中。外部 Agent 如果仅返回一句“完成了”，应标为待验收，不能直接作为完成结果。

## AgentScope 的借鉴点与落地顺序

[AgentScope 的多 Agent 编排说明](https://github.com/agentscope-ai/skills/blob/main/skills/agentscope-skill/references/multi_agent_orchestration.md)区分了应用控制的显式消息传递、主管把 Worker 当工具调用、执行者与验证者循环、服务层 Team。当前项目的固定链相当于显式传递；下一步最适合先实现“主管调用 Worker”，每个 Worker 通过上面的契约返回结果。其 [Agent Team](https://github.com/agentscope-ai/docs/blob/main/en/versions/2.0.8/deploy/agent-team.mdx) 给每个成员独立会话、工作区和事件流，并用子 Agent 模板限制不同角色的权限，适合作为复杂任务阶段的参照。

建议先保持现有 SQLite 任务状态和事件作为事实来源，加入能力注册表、复杂度路由和本地 Worker 适配器；再接入一个真实 Coding Agent，验证授权、恢复、幂等和产物验收；当需要多 Worker 并发及独立会话时，再评估把执行层切到 AgentScope Service。这样可逐步比较框架收益，不会为了换框架丢失现有的暂停、审计和前端轨迹。

## 模型目录

用户提供的模型表可作为候选清单：复杂规划与审查优先评估 DeepSeek V4 Pro、Qwen Plus、GLM 与 Doubao Pro；简单分类和草稿可评估 DeepSeek V4 Flash 或轻量模型；资料链路另行比较 Embedding 与 Reranker。每个候选以服务端实际 `/models` ID、接口形态、输入输出限制和评测结果注册。当前只验证了 `deepseek-v4-pro` 的 Responses 调用；截图里的价格不作为程序路由的固定成本数据。主管可提出模型偏好，执行层再按任务类型、授权级别、预算和可用性决定实际模型，并把选择写入 Trace。

## 验收题

- 简单问答不应创建多余 Worker；复杂资料任务应拆分检索与综合，并保留来源。
- 代码任务委派后，主管必须读取 diff 与测试结果；仅有成功文字不算通过。
- 执行者超时、断线或重复回调时，任务只生成一份结果，状态可恢复。
- 用户未授权写入时，模型即使选了 `code.edit` 也不能执行。
- 两个 Worker 的结果冲突时，主管应显示冲突并补查，不能随机择一。
- 后台运行多个任务时，新输入仍能及时得到确认，并正确归属旧任务或新目标。
- 同一事件重复送达只生成一次工作；无变化时保持安静，重要变化才通知。

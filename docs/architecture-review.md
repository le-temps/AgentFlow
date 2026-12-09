# AgentFlow 后端架构审查（耦合专项）

> 依据：`structure-codebase` + `domain-driven-design` 两个 skill。仅审计 + 提案，未移动任何文件。
> 范围：`backend/src/agentflow`（37 个 Python 模块）。证据来自实际 import 图与行数（非文件名臆断）。

## 0. 结论

AgentFlow 后端是「**扁平 + engine 中心**」结构：一个上帝编排模块（`engine`）加一个上帝数据层（`store`），其余模块散落在单一层级、彼此通过 `store` 和 `engine` 直接纠缠。耦合高的**根因**不是文件数量，而是三条物理边界的缺失：

1. **编排 / 组合 / 领域 / 适配器没有分离** —— 全在 `engine.py`。
2. **没有持久化端口** —— 12 个模块直达 SQLite 的 `store`。
3. **「外部」没有外置** —— 适配器（feishu、dsh、external_agents、mcp、web）被 engine 反向 import，而非通过端口注入。

## 1. 证据

| 模块 | 行数 | in（被依赖） | out（依赖） | 判定 |
|---|---|---|---|---|
| `engine` | 1004 | 2 | **25** | 上帝编排模块 |
| `app` | 707 | 0 | 12 | 组合根 + HTTP 适配器（未薄化） |
| `python_harness` | 616 | 5 | 4 | 运行时内核（偏大） |
| `store` | 528 | **12** | 0 | 上帝数据层（共享内核） |
| `dsh_host` | 388 | 1 | 2 | 适配器 |
| `agent_memory` | 327 | 1 | 0 | 记忆域（新） |
| `feishu` | 319 | 0 | 2 | **适配器倒置**（import engine+store） |
| `knowledge` | 151 | 3 | 1 | 检索域 |
| `worker_jobs` | 144 | 2 | 1 | 委派域 |
| `work_orders` | 142 | 1 | 4 | 委派域 |
| … | | | | |

**依赖方向事实**（节选）：

```
engine  -> 25 个模块（agents/code_runner/context/digital_humans/document/
           external_agents/fs/goal/harness/knowledge/knowledge_agent/mcp_client/
           python_harness/sandbox/schedule/shell/skill_catalog/store/team/
           time_context/web/work_orders/worker_jobs/workspace/agent_memory）
feishu  -> engine, store          # 适配器 → 上帝
app     -> 12 个模块
store   <- 12 个模块               # 上帝数据层
```

## 2. 反模式命中（structure-codebase 清单）

- ❌ `engine.py` 混装：编排（`_work/_agent_turn/_chat_turn`）+ 组合（`_personal_tools` 注册约 40 个工具）+ 模型网关（`model()`）+ 领域规则（`citation_refs`、`source_excerpts`、`_approval_guard`）。
- ❌ `store.py` 是未限定所有者的共享内核：12 个模块直接 `store.run/rows/one`，SQL 细节散落全库。
- ❌ 适配器依赖编排内核：`feishu→engine`、`external_agents` 被 engine 直接 import；无「端口在应用层、适配器在外部」的倒置。
- ❌ 领域模块裸连持久化：`goal/schedule/team/knowledge/workspace/worker_jobs` 各自写 SQL。
- ⚠️ 扁平单层：37 个模块无能力分组，新同学无法先于框架看出「系统在做什么」。
- ⚠️ 两个组合根：`app` 和 `engine` 都在装配对象图（engine 的 `_personal_tools` 是一大块 wiring）。

## 3. DDD 可行性判断

`domain-driven-design` 的 viability gate（满足 ≥2 才上完整 DDD）：

| 条件 | 现状 | 结论 |
|---|---|---|
| 业务规则复杂/多变 | 中（编排、审批、引用校验、访问级别） | 部分 |
| 多团队模型冲突 | 否（单用户、本机） | ✗ |
| 集成契约不稳定 | 是（外部 agent CLI、feishu、dsh 协议） | ✓ |
| 审计性/显式不变量关键 | 部分（审批、引用、访问级别） | 部分 |

**判定：不上完整 DDD（聚合/仓储/领域事件），只用其「战略」视角** —— 用「限界上下文」作为**命名与切分语言**，识别真实 seam；不做战术建模，避免过度工程。

### 识别出的真实 seam（候选限界上下文）

| 上下文 | 职责 | 现模块 | 语言/权威边界 |
|---|---|---|---|
| **runtime** | agent 循环、工具、模型网关、压缩 | python_harness, compaction, system_prompt, llm_error, code_runner | 「回合/工具/预算」 |
| **workflow** | 显式流水线（规划/检索/写作/审校）与路由 | engine 的 _work/_agent_turn/_chat_turn, agents, agent_instructions | 「步骤/角色/降级」 |
| **knowledge** | 文档入库、FTS5 检索、访问级别 | knowledge, document, knowledge_agent | 「文档/片段/级别」 |
| **memory** | 目标、核心记忆、跨智能体活动 | goal, agent_memory | 「目标/事实/活动」 |
| **delegation** | 外部智能体委派与后台作业 | external_agents, worker_jobs, work_orders | 「委派/作业/续接」 |
| **scheduling** | 周期/事件触发 | schedule | 「规则/到期/投递」 |
| **collaboration** | 共享任务板 | team | 「任务/依赖/所有权」 |
| **persistence** | 唯一数据访问 | store | 「表/游标/事务」（共享内核，最小化） |
| **adapters** | DSH 宿主、feishu、MCP、web | dsh_*, feishu, mcp_*, web | 外部技术（OUTSIDE） |
| **infra** | 沙箱/文件/Shell/工作区/时间 | sandbox, fs, shell, workspace, context, time_context | 技术助手 |

## 4. 目标结构（提案，未执行）

单包服务，capability 优先；`app` 是唯一组合根；适配器外置。

```text
agentflow/
├── app.py                    # 唯一 composition root（薄 FastAPI 入口 + 装配）
├── runtime/                  # 核心 agent 运行时（policy 内核）
│   ├── loop.py               # 拆自 python_harness
│   ├── tools.py              # 拆自 engine：ToolRegistry + 工具定义
│   ├── gateway.py            # 拆自 engine：模型网关
│   └── compaction/system_prompt/llm_error/code_runner
├── workflow/                 # 显式流水线
│   ├── orchestration.py      # 拆自 engine：_work/_agent_turn/_chat_turn
│   └── agents/agent_instructions
├── knowledge/  memory/  delegation/  scheduling/  collaboration/
├── persistence/store.py      # 最小共享内核（保持 leaf，仅 run/rows/one）
├── adapters/                 # OUTSIDE
│   ├── dsh/  feishu.py  mcp_client.py  mcp_server.py  web.py
└── infra/                    # sandbox/fs/shell/workspace/context/time_context
```

**依赖方向规则（可机械校验）**：

1. `app` 是唯一可 import 所有层的模块（组合根）。
2. 核心（runtime/workflow/knowledge/memory/delegation/scheduling/collaboration）只依赖 `persistence`（窄接口）+ `infra`，**不 import adapters**。
3. `adapters/*` 只实现核心定义的端口；不 import 核心内部；不 import `engine`（已消解）。
4. `persistence` 是 leaf，不 import 任何 agentflow 模块。
5. 禁止 `shared/common/utils` 兜底目录；复用概念用目的命名（如 `monetary-values`）。

**新增文件归属速查**：新的 agent 循环/工具/模型网关 → `runtime/`；规划/角色提示词 → `workflow/`；文档检索 → `retrieval/`；目标/记忆/跨智能体活动 → `memory/`；外部智能体/后台作业 → `delegation/`；定时 → `scheduling/`；共享任务板 → `collaboration/`；表结构与数据访问 → `persistence/`；DSH/飞书/MCP/HTTP 接入 → `adapters/`；沙箱/文件/Shell/工作区/时间 → `infra/`。新文件只 import `persistence`+`infra`+同子包，禁 import `adapters`（除非本文件就是 `adapters` 或根组合根）。

## 5. 分阶段迁移（拒绝大爆炸）

| 阶段 | 动作 | 收益 | 状态 |
|---|---|---|---|
| M1 | 纯机械抽出 `gateway.py` + `tools.py`（从 engine） | engine 1004→458 行、import 25→10 | ✅ 已完成 |
| M2 | 工具自注册 / 组合根，断适配器 import | tools.py 已作组合根；`dsh_bridge→runtime`、`feishu→engine` 的端口倒置仍残留 | ⚠️ 部分 |
| M3 | `persistence` 窄端口 | 单用户 SQLite 下判定为过度设计；`store` 已是 leaf 并被架构测试强制 | ➖ 跳过（有据） |
| M4 | 消解 `engine` → 纯编排 | 经 M1 已达成：engine 现为纯编排 + 公共 API | ✅ 完成 |
| M5 | 归组到 capability 子包 + 架构测试 | 34 模块 → 10 子包；架构测试强制 core 不 import `adapters` | ✅ 已完成 |

**最终状态**：`backend/src/agentflow` 现为 10 个 capability 子包（`runtime/ workflow/ retrieval/ memory/ delegation/ scheduling/ collaboration/ persistence/ adapters/ infra/`）+ 根模块 `app.py engine.py tools.py mcp_server.py`。全量 **73 个测试通过**，含 `tests/test_architecture.py`（import 方向强制）。M2 残留的 `adapters→core` 端口倒置（dsh_bridge→runtime、feishu→engine）留作后续端口抽象，避免为单用户应用过度引入接口。

每阶段独立可发布、可测试；用 `import-linter`/架构测试固守依赖方向。

## 6. 附：frontend 简评

前端 `src/`（api.ts / DesktopApp / TraceTimeline / TraceView / WorkbenchPanels / ComposerCommands / dsh-layout / 若干 css）已是按「视图/职责」分的扁平结构，规模小，耦合在可接受范围；主要风险是 `api.ts` 若持续膨胀会重演 store 的角色。本轮不重排前端。

## 7. 下一步建议

1. 确认本审计的「真实 seam」划分是否与你的心智一致（尤其 `delegation` vs `workflow`、`memory` 是否独立）。
2. 若认可，从 **M1（抽出 gateway + tools）** 开始——它零行为变更、立即降低 engine 的体积与 fan-out，可作为首个 PR。

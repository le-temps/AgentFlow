# DSH 前端接入（Python 后端适配）

AgentFlow 用 DeepSeek Harness 的 **React 前端** + 自己的 **Python 后端**（FastAPI 复现 DSH 的 `/api` RPC 协议）。

## 架构

- 前端：仓库内 `vendor/deepseek-harness/` 的 DSH 主干源码；在本项目内编译 `apps/web/dist`。
- 后端：`backend/src/agentflow/` 下新增
  - `dsh_host.py` — DSH 协议的 RPC host：信封、`host.describe`、`session.*`、WebSocket 订阅扇出。
  - `dsh_bridge.py` — 把 AgentFlow 的 agent 循环（`python_harness.run_turn`）产出为 DSH 会话事件（`turn/start`、`user/message`、`step/start`、`assistant/message`、`tool/call`、`tool/result`、`step/end`、`turn/end`）。
  - `app.py` — 挂 `POST /api`（RPC）+ `/api/events.mux`、`/api/events.host`（WebSocket），并托管 DSH 前端。

## 运行

```powershell
# 在 vendor/deepseek-harness 中使用 Node 24.22.3+ 和 pnpm 11.28.5
cd vendor/deepseek-harness
pnpm install --frozen-lockfile
pnpm run build:lib:host
pnpm run build:lib:client
pnpm run build:web
cd ../..

# 模型 key（agent 循环需要）
$env:AGENTFLOW_MODEL_API_KEY = "sk-你的key"

# 启动后端（默认服务仓库内 DSH 前端 + RPC + WS，端口 8000）
uv run python -m agentflow
```

浏览器打开 `http://127.0.0.1:8000` —— 显示的是 DSH 的前端，但数据来自 AgentFlow 的 Python 后端。

## 协议要点（复现依据）

- 一元 RPC：`POST /api`，`{type:"client-request", rpcId, method, payload}` → `{type:"server-response", rpcId, result:{ok,value}|{ok:false,error}}`。
- 事件：WebSocket 推 `{type:"server-request", rpcId, method:"events.mux", payload:{type:"session/event", sessionId, event}}`。
- `SessionEvent = {type, seq, time, data}`；消息 `content` 块为 `{type:"text"|"tool-call"|"tool-result", ...}`。

## 当前状态

- ✅ 握手、会话创建、提示词提交、历史读取、事件流与 agent 循环的事件映射已实现。DSH 会话现在关联 AgentFlow 的持久任务；消息与 DSH 事件存入 SQLite，重启后可恢复。后台 Worker 完成后可唤醒同一 DSH 会话并把汇总送回事件流。
- ⚠️ `session.cancel` 目前只确认请求，尚未实际中断模型或工具。并发提示词尚未排队，运行中的会话会拒绝第二次提交。
- ⚠️ 工具调用的精确前端渲染（tool/call、tool/result 的具体卡片视图）尚未在真实浏览器里核对；集成测试用 TestClient 验证了协议层，真实 UI 渲染需要你启动后在浏览器里看一眼。
- 尚未完整接入的 DSH 域：`settings`、`models`、`subagents`、`goals`、`workspace` 等。部分启动接口目前返回空列表或只读占位结果，其他未实现方法返回 `internal` 错误；需逐个实现并验证行为。

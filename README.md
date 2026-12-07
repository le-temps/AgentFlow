# AgentFlow

个人智能体工作台：把用户目标作为可跟踪的任务执行，保留计划、证据、调用过程和交付结果。产品方向同时覆盖一次性任务与持续关注的任务；关键步骤允许用户介入。

## 当前状态

P0 工作台已实现：知识库与文件管理、PDF/DOCX/TXT 文本解析、可持久化检索、任务规划、Planner/Researcher/Writer/Reviewer 四个角色、事件轨迹、暂停恢复、多轮任务和 React 工作台。P1 已加入计划确认与人工改道、模型故障降级、知识检索 MCP + Skill、20 条固定任务评测。配置 OpenAI 兼容模型 API 可评测实际模型；没有密钥时任务只交付本地原文证据。云端执行环境和手机通知属于后续扩展。

## 本地运行

需要 Python 3.10+、Node.js 20.19+ 或 22.12+、npm 和 [uv](https://docs.astral.sh/uv/)。在仓库根目录执行：

```powershell
uv run python scripts/start.py
```

启动脚本安装并构建前端，然后在 `http://127.0.0.1:8000/` 提供工作台；`/docs` 是 API 文档。首次运行时，uv 会创建虚拟环境并安装 Python 依赖。运行任务前设置 `AGENTFLOW_MODEL_API_KEY`；如使用兼容服务，再设置 `AGENTFLOW_MODEL_BASE_URL` 和 `AGENTFLOW_MODEL_NAME`。密钥只走环境变量，不写入仓库。

前后端代码分别位于 `backend/` 和 `frontend/`，使用同一个 Git 仓库。开发前端时先运行 `uv run python -m agentflow`，再进入 `frontend/` 运行 `npm run dev`；Vite 将 `/api` 代理到后端。提交前运行 `npm run build`。生产式本地启动由 Python 提供构建后的静态文件。

## 实现说明

- Planner 用模型生成步骤；Researcher 从已上传文件检索带位置的片段；Writer 生成结果；Reviewer 检查依据并可触发一次补查和重写。四个角色通过统一的 `AgentRequest`/`AgentResponse` 契约调用。
- SQLite 保存文件、索引、任务、消息和事件。应用重启时，未完成任务标为暂停，可由用户恢复。文件删除会同步删除检索片段。
- `/api/tasks/{id}/stream` 通过 SSE 推送计划、Agent 调用、引用与输出事件。工作台展示完整事件历史。
- 本地检索使用 SQLite FTS5，中文查询会回退到字符匹配。它是词法检索，暂未加入向量语义检索。扫描版 PDF 可选用 PaddleOCR 识别，保留原始页码；普通文本 PDF 直接提取文字。
- 可在创建任务时要求先确认计划；前端可修改计划、暂停、恢复和续接任务。草稿与进度通过 SSE 流式呈现。
- 暂停在步骤边界生效；正在进行的模型请求不会被强制中断。模型调用失败时，任务记录降级原因，尽可能交付带出处的原文证据；没有证据时说明无法完成。

## 选型与设计

使用 Python/FastAPI 编排与解析文档，React/TypeScript 实现可观察工作台，SQLite/FTS5 持久化任务与检索索引。一条命令构建前端并启动后端，适合本地演示。向量数据库和通用 Agent 框架可用于更大的语料或复杂工具链；当前显式编排更容易审查步骤、恢复点和降级行为。详见[系统设计与验收映射](docs/system-design.md)。

知识检索子 Agent 也可作为本机 MCP Server 提供给其他客户端：

```powershell
uv run --extra integrations python -m agentflow.mcp_server
```

工具为 `search_documents(query, limit)`，调用约定见[知识检索 Skill](.agents/skills/agentflow-knowledge/SKILL.md)。

## 验证

扫描件识别需要额外安装 OCR 依赖，首次运行会下载 PaddleOCR 模型：

```powershell
uv run --extra ocr python scripts/start.py
```

不使用 OCR 依赖时，纯扫描 PDF 上传会返回明确错误。评测方案见 [docs/evaluation-design.md](docs/evaluation-design.md)，跨产品个人 Agent 架构见 [docs/personal-agent-architecture.md](docs/personal-agent-architecture.md)。

```powershell
uv run python -m unittest discover -s tests -v
uv run --extra integrations python -m unittest discover -s tests -p test_mcp_integration.py -v
uv run python tests/smoke_http.py
uv run --extra ocr python tests/smoke_ocr.py
uv run python evals/run.py --mode mock
```

第一个命令验证检索索引删除、多 Agent 执行轨迹、计划审批与 PDF 解析；第二个命令启动服务并检查实际 HTTP 页面、文件接口和人工确认；第三个命令用生成的扫描件运行真实 OCR 推理。最后一个命令执行 20 条固定任务的流程验证，结果不是模型能力分数。模型连接需使用自己的 API 密钥进行现场验证；真实模型评测使用 `uv run python evals/run.py --mode live`。详见[评测报告](evals/REPORT.md)。

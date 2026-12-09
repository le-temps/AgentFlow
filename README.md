# AgentFlow

个人智能体工作台：把用户目标作为可跟踪的任务执行，保留计划、证据、调用过程和交付结果。产品方向同时覆盖一次性任务与持续关注的任务；关键步骤允许用户介入。

## 当前状态

个人 Agent 已支持普通对话和多轮追问：默认由 Router 将普通请求交给 AgentFlow 的 Python Harness，明确使用上传文件的任务继续走 Planner/Researcher/Writer/Reviewer 资料链，保留计划、引用、核查与事件轨迹。Python Harness 具备模型与工具调用循环、可注册工具和 Worker、只读工具权限边界及持久化事件轨迹；已注册知识检索、Skill 读取、Worker 列表、同步委派与后台委派。后台 Worker 由 `start_agent` 返回任务 ID，`get_agent` 查询状态和结果，SQLite 保存任务记录；进程重启时未完成的 Worker 标为中断。工具审批、后台完成后的主动汇报及其他 Coding Agent 接口仍需接入。

## 本地运行

需要 Python 3.10+、Node.js 20.19+ 或 22.12+、npm 和 [uv](https://docs.astral.sh/uv/)。在仓库根目录执行：

```powershell
uv run python scripts/start.py
```

DSH 前端源码位于 `vendor/deepseek-harness/`，需要先按 [DSH 前端构建说明](docs/dsh-frontend-integration.md) 在本仓库编译。Python 服务默认托管该目录生成的 `apps/web/dist`，并在 DSH 侧栏提供 AgentFlow 工作台入口；`/docs` 是 API 文档。首次运行时，uv 会创建虚拟环境并安装 Python 依赖。运行任务前设置 `AGENTFLOW_MODEL_API_KEY`；如使用兼容服务，再设置 `AGENTFLOW_MODEL_BASE_URL` 和 `AGENTFLOW_MODEL_NAME`。使用 Responses API 时，设置 `AGENTFLOW_MODEL_API_STYLE=responses`。这些设置可放在根目录被 Git 忽略的 `.env` 文件中；环境变量优先。

前后端代码分别位于 `backend/` 和 `frontend/`，使用同一个 Git 仓库。开发前端时先运行 `uv run python -m agentflow`，再进入 `frontend/` 运行 `npm run dev`；Vite 将 `/api` 代理到后端。提交前运行 `npm run build`。生产式本地启动由 Python 提供构建后的静态文件。

在桌面窗口中运行同一个前端，在仓库中执行：

```powershell
cd desktop
npm install
npm start
```

`npm start` 会先编译 AgentFlow 自己的 React 前端，再启动 Electron 桌面窗口；Electron 检查或启动本地 Python API，并直接打开 `/desktop/`。桌面端不依赖 DSH 的 Web 页面或桌面宿主。知识库上传使用 Electron 原生文件选择器，经受限 IPC 交给本地 API。当前是开发运行方式，尚未制作安装包。

桌面界面提供插件工具目录、工作区、自动化任务、对话与轨迹页。添加工作区时可通过桌面系统目录选择器选择本地文件夹，或手动输入已有目录的绝对路径；会话与文件工具使用所选目录。自动化任务可设置一次、每天或每周运行，应用开启期间由本地服务检查到期规则并创建新任务；关闭应用时不会在后台触发。回复使用 Markdown 排版，轨迹记录工具调用、输入输出及用时。写入文件和运行命令等操作会先请求用户批准。

“自动化任务 → 项目进展监测”可以订阅一个工作区，并选择接收进展的已有对话。创建时记录当前 Git 提交和已完成任务作为基线；之后只有工作区根目录出现新 Git 提交，或该工作区有新的任务型 AgentFlow 工作完成时，才在对话中写入带“主动更新”标识的消息。普通聊天不会触发。可设置 15 分钟至 24 小时的检查间隔，也可立即检查、暂停或删除。检查依赖本地服务运行；离线期间的变化在下次启动后合并报告。目前只写入应用内对话，不发送系统推送通知；工作区内尚未提交的文件修改不会触发消息。

若 Electron 进程在窗口出现前退出，先运行 `npm ci` 重新安装锁定版本；安装时二进制下载受阻可按 [Electron 安装文档](https://www.electronjs.org/docs/latest/tutorial/installation) 设置 `ELECTRON_MIRROR`。若提示 8000 端口上的服务版本较旧，先关闭旧的 Python 服务再重新运行 `npm start`。

## 实现说明

- Planner 用模型生成步骤；Researcher 从已上传文件检索带位置的片段；Writer 生成结果；Reviewer 检查依据并可触发一次补查和重写。四个角色通过统一的 `AgentRequest`/`AgentResponse` 契约调用。
- 默认入口先由 Router 选择 `agent` 或 `knowledge`：问候无需规划；Python Harness 从 AgentFlow 消息记录恢复多轮会话，明确要求使用上传文件时进入资料链。显式 `chat` 模式仍使用原有的直接对话。Python Harness 的步骤、工具调用与 Worker 结果进入任务轨迹。工作区 `.agents/skills` 的目录摘要进入提示词，正文通过 `read_skill` 按需读取。当前具备只读知识检索和同步/后台 Worker 委派；日历、邮件与外部 Coding Agent 接口尚未接入。后台任务也可通过 `/api/tasks/{id}/workers` 查看。
- SQLite 保存文件、索引、任务、消息和事件。应用重启时，未完成任务标为暂停，可由用户恢复。文件删除会同步删除检索片段。
- 文档可标记访问级别（公开/内部/机密/绝密），任务带可读上限；检索在 SQL 层过滤，默认任务只能读公开文档，机密及以上需在创建任务时显式提升级别。知识检索 MCP 默认也只返回公开文档。
- `/api/tasks/{id}/stream` 通过 SSE 推送计划、Agent 调用、引用与输出事件。工作台展示完整事件历史。
- 检索采用混合 RAG：jieba 中文分词 BM25（SQLite FTS5）+ 向量召回（text-embedding-v1，经同一 API key）+ RRF 融合 + bge-reranker 重排 + 相邻块扩展；无 API key 时优雅退化为纯 BM25。复杂问题可走 Agentic Deep Search：查询改写 → 证据充分性判断 → 缺口补检索（有界）。切块按句子边界 + overlap + 标题感知 + 父偏移。扫描版 PDF 可选用 PaddleOCR 识别，保留原始页码；普通文本 PDF 直接提取文字。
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

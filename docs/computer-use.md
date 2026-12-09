# Computer Use（cua-driver MCP）接入

让 AgentFlow 的个人 Agent 通过 [cua-driver](https://github.com/trycua/cua)（MCP over stdio）在**后台**控制本机桌面：截屏、点击、输入、滚动、窗口管理，且不抢鼠标焦点（这是 cua-driver 相对 pyautogui 的核心区别）。

## 做了什么

1. **安装 cua-driver**：`uv pip install cua-driver`（wheel 自带 Rust 二进制，Windows/macOS 官方支持）。走清华镜像避开 PyPI CDN 的 TLS 抖动。
2. **修复 AgentFlow MCP 客户端的潜伏 bug**（`adapters/mcp_client.py`）：当前 `mcp` 库的字段是 snake_case，而代码用了 camelCase：
   - `tool.inputSchema` → `tool.input_schema`
   - `result.isError` → `result.is_error`
   - 顺带：`_call_tool` 对图片内容（截图）不再静默丢弃，改为报告 `mimeType + bytes`。
3. **配置 MCP server**：`AGENTFLOW_MCP_SERVERS`（JSON 数组），已写入 `.env`，并在 `gateway._load_local_env()` 中放行该键，`.env.example` 有注释说明。
4. **工具白名单**：只暴露 26 个桌面 computer-use 工具（截屏/鼠标/键盘/窗口/会话），排除 browser_*、管理/废弃工具。

## 配置（.env）

```json
AGENTFLOW_MCP_SERVERS=[{"name":"cua","command":"<cua-driver 可执行文件绝对路径>","args":["mcp"],"allow":["get_desktop_state","get_screen_size","get_cursor_position","get_window_state","list_apps","list_windows","click","double_click","right_click","drag","scroll","move_cursor","press_key","hotkey","set_value","bring_to_front","launch_app","kill_app","set_window_frame","invoke_menu","run_steps","run_script","clipboard_read","clipboard_write","health_report","check_permissions"]}]
```

工具名会注册成 `mcp_cua_<tool>`。

## 安全模型

- 所有 MCP 工具都按 `effect="write"` 注册 → **每次点击/输入/按键都要用户批准**（走现有的审批门）。
- 白名单限制了工具面（不含浏览器、不改 driver 配置、不含录制/遥测等管理项）。

## 已知限制

- AgentFlow 当前的模型网关是**纯文本**：`get_desktop_state`（截图）返回的是图片，文本模型看不到像素；此时 agent 应改用**文本工具** `get_window_state`（UIA 树 Markdown）+ `list_apps`/`list_windows` + 坐标来导航。图片块只会报告 `mimeType/bytes`，不会 base64 灌给模型。
- 装的是 `cua-driver==0.73.1`；`--text-only` 是 server 级开关，如需纯文本返回可在 `args` 里加 `["mcp","--text-only"]`。
- 另有 [infra/computer_use.py](../backend/src/agentflow/infra/computer_use.py) 是 pywin32+Pillow 的**前台**降级实现（备用，未注册），仅在没有 cua-driver 时考虑。

## 验证

- `mcp_client.load_tools()` 经 `.env → gateway → mcp_client` 链路加载 **26 个工具** ✓
- `check_permissions`：UIA accessibility available、PostMessage injection available ✓
- 工具调用往返（`_call_tool`）正常 ✓

# -*- coding: utf-8 -*-
"""Render a detailed AgentFlow architecture diagram with matplotlib."""
import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

# CJK font
for fp in [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc",
           r"C:\Windows\Fonts\simhei.ttf"]:
    try:
        font_manager.fontManager.addfont(fp)
    except Exception:
        pass
plt.rcParams["font.family"] = ["Microsoft YaHei", "SimHei", "sans-serif"]
plt.rcParams["axes.unicode_minus"] = False

C = {
    "frontend": "#E8F0FE", "api": "#E3F2FD", "engine": "#E8F0FE",
    "router": "#FCE8E6", "chain": "#E6F4EA", "agent": "#FFF8E1",
    "retrieval": "#E6F4EA", "delegate": "#FFF3E0", "memory": "#F3E8FD",
    "eval": "#FDE7E9", "store": "#ECEFF1",
}
EDGE = "#5F6368"


def box(ax, x, y, w, h, title, lines, color, fs_title=10.5, fs_body=8.0):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.3",
                                fc=color, ec=EDGE, lw=1.2))
    ax.text(x + w / 2, y + h - 3.4, title, ha="center", va="top",
            fontsize=fs_title, fontweight="bold", color="#202124")
    body = "\n".join(lines)
    if body:
        ax.text(x + w / 2, y + h - 7.5, body, ha="center", va="top",
                fontsize=fs_body, color="#3c4043", linespacing=1.55)


def arrow(ax, x0, y0, x1, y1, label="", fs=7.5, color=EDGE):
    ax.add_patch(FancyArrowPatch((x0, y0), (x1, y1), arrowstyle="-|>",
                                 mutation_scale=11, lw=1.1, color=color))
    if label:
        ax.text((x0 + x1) / 2, (y0 + y1) / 2 + 0.8, label, ha="center",
                va="bottom", fontsize=fs, color="#5F6368")


fig, ax = plt.subplots(figsize=(16.5, 12), dpi=170)
ax.set_xlim(0, 100)
ax.set_ylim(0, 100)
ax.axis("off")

ax.text(50, 98.2, "AgentFlow 个人智能体 — 系统架构（评测 / 记忆 / computer-use / 检索增强）",
        ha="center", fontsize=15, fontweight="bold", color="#202124")

# ---------- Row 0: 前端 ----------
box(ax, 2, 88, 96, 8, "前端  React/TS  +  Electron/Web",
    ["对话 · 轨迹 · 知识库 · 插件 · 自动化  |  跨 Agent 记忆（位置配置 + 一键导入）"],
    C["frontend"], fs_title=11, fs_body=9)

# ---------- Row 1: API ----------
box(ax, 2, 78, 96, 8, "FastAPI  (app.py)",
    ["REST 端点 · SSE /api/tasks/{id}/stream · /docs  |  AGENTFLOW_MCP_SERVERS / 模型网关"],
    C["api"], fs_title=11, fs_body=9)

# ---------- Row 2: 引擎 ----------
box(ax, 2, 53, 22, 23, "Router  路由", ["auto → agent/knowledge/chat", "问候短路 · 模型兜底"], C["router"], fs_title=10.5)
box(ax, 26, 53, 37, 23, "资料链  planner→researcher→writer→reviewer",
    ["Planner 步骤规划", "Researcher FTS5+向量检索", "Writer 引用合成（无证据时如实说明）",
     "Reviewer 审校 + 一次补查", "引用校验 _location_matches · 降级 source_excerpts"], C["chain"], fs_title=10.5)
box(ax, 65, 53, 33, 23, "个人 Agent 工具循环  (python_harness)",
    ["ToolRegistry ≈40 工具", "审批门 _approval_guard（写操作需批准）",
     "对话压缩 / 长期目标 / 核心记忆", "断点恢复 · 后台 worker 续接"], C["agent"], fs_title=10.5)

# ---------- Row 3: 能力 ----------
box(ax, 2, 20, 24, 31, "检索",
    ["knowledge：", "jieba → BM25(FTS5) + 稠密向量", "→ RRF 融合 → rerank → 相邻扩展",
     "DSH grep 复现：", "rg --json --regexp（默认 ignore）", "Line N: text 分组 · SEARCH_* 码"],
    C["retrieval"], fs_title=10.5)
box(ax, 27.5, 20, 24, 31, "委派 / 外部",
    ["worker_jobs（同步 / 后台，≤4 并发）", "external_agents：codex / claude（只读 CLI）",
     "cua-driver MCP：26 桌面工具", "（截屏/鼠标/键盘/窗口）",
     "delegate_work：scoped 工单 + 证据校验"], C["delegate"], fs_title=10.5)
box(ax, 53, 20, 24, 31, "跨 Agent 记忆",
    ["agent_memory：解析 codex/claude/", "workbuddy/agentflow 本地记忆",
     "agent_locations：自动发现位置", "（env → 自身 env → settings → 默认）",
     "→ 导入 agent_activity 表", "前端面板：查看 + 一键导入"], C["memory"], fs_title=10.5)
box(ax, 78.5, 20, 19.5, 31, "评测",
    ["promptfoo：provider 包住 engine", "66 题 · 7 类场景",
     "mock（管道契约）+ live（真实模型）", "确定性断言 + 降级标记否定",
     "修复：引用校验 · 无证据回复"], C["eval"], fs_title=10.5)

# ---------- Row 4: 存储 ----------
box(ax, 2, 6, 96, 10, "存储  SQLite",
    ["documents · chunks · chunk_embeddings   |   tasks · events · approvals   |   worker_jobs · agent_activity · settings"],
    C["store"], fs_title=10.5, fs_body=9)

# ---------- 箭头 ----------
arrow(ax, 50, 87.8, 50, 86.3)                       # 前端 → API
arrow(ax, 50, 77.8, 50, 76.3)                       # API → 引擎
arrow(ax, 13, 77.8, 13, 76.3, "HTTP")
arrow(ax, 44.5, 77.8, 44.5, 76.3, "SSE")

# 引擎 → 能力
arrow(ax, 13, 52.8, 14, 51.3)
arrow(ax, 30, 52.8, 30, 51.3)
arrow(ax, 44.5, 52.8, 44.5, 51.3, "检索")
arrow(ax, 72, 52.8, 72, 51.3, "委派")
arrow(ax, 81.5, 52.8, 81.5, 51.3, "评测")
arrow(ax, 65, 52.8, 64, 51.3, "记忆")

# 能力 → 存储
for x in (14, 39.5, 65, 88.3):
    arrow(ax, x, 19.8, x, 16.3)

# Router → 资料链 / 个人 Agent
arrow(ax, 24.2, 64.5, 25.8, 64.5, "knowledge")
arrow(ax, 24.2, 60, 64.8, 60, "agent / chat")

plt.subplots_adjust(left=0.005, right=0.995, top=0.995, bottom=0.005)
out = r"D:\Develop\Pycharm\AgentFlow\docs\agentflow-tech-design.png"
fig.savefig(out, facecolor="white")
print(f"wrote {out}")

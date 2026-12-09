# -*- coding: utf-8 -*-
"""Build the AgentFlow tech-design DOCX (embeds the matplotlib architecture PNG)."""
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
PNG = DOCS / "agentflow-tech-design.png"
DOCX = DOCS / "agentflow-tech-design.docx"

doc = Document()
style = doc.styles["Normal"]
style.font.name = "Calibri"
style.font.size = Pt(10.5)
style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")


def h(level, text):
    doc.add_heading(text, level=level)


def p(text, style_="Normal"):
    doc.add_paragraph(text, style=style_)


def table(rows):
    t = doc.add_table(rows=1, cols=len(rows[0]))
    t.style = "Light Grid Accent 1"
    for j, cell in enumerate(rows[0]):
        t.rows[0].cells[j].text = cell
        for run in t.rows[0].cells[j].paragraphs[0].runs:
            run.bold = True
    for row in rows[1:]:
        cells = t.add_row().cells
        for j in range(len(rows[0])):
            cells[j].text = row[j] if j < len(row) else ""
    doc.add_paragraph()


doc.add_heading("AgentFlow 智能体评测与增强技术方案", level=0)
p("本轮对 AgentFlow 个人智能体完成四类工作：智能体评测、缺陷修复、新能力接入、检索增强。"
  "下方架构图给出各模块关系，随后分节说明。")

pic = doc.add_paragraph()
pic.alignment = WD_ALIGN_PARAGRAPH.CENTER
pic.add_run().add_picture(str(PNG), width=Pt(500))

h(1, "1. 模块职责总览")
table([
    ["模块", "职责", "本轮改动"],
    ["引擎 engine.py", "资料链编排 + 个人 Agent 工具循环 + 路由", "引用校验修复；无证据自然回复"],
    ["检索 knowledge / fs", "FTS5+向量混合检索；DSH grep 复现", "新增 grep_text（rg）"],
    ["委派 delegation", "worker_jobs / codex·claude / work_orders", "cua-driver MCP 接入 26 工具"],
    ["记忆 memory", "跨 Agent 记忆导入 + 位置自动发现", "agent_locations 新增"],
    ["适配器 mcp_client", "MCP stdio/HTTP 客户端", "snake_case 字段 bug 修复"],
    ["评测 evals/promptfoo", "66 题端到端评测 + 诊断", "provider / 配置 / 报告"],
])

h(1, "2. 智能体评测（promptfoo）")
p("以自定义 Python provider 包住 agentflow.engine，跑 66 题（20 合成 + 46 realworld，"
  "7 类：事实/综合/中文/长文档/冲突/缺失/保密）。")
p("结果：mock 66/66；live 修复前 0/66 → 修复后 64/66（剩余 2 题为「99.95% vs 99.95 percent」等"
  "单位缩写口径差异，语义正确）。")
p("关键发现：引用校验对位置做逐字精确匹配，模型「char 1」与检索「text, char 1」不匹配，"
  "导致全部答案被误杀并回退原文证据。")

h(1, "3. 缺陷修复")
p("引用校验：新增 _location_matches，文件名精确匹配 + 位置按字符偏移匹配，"
  "错误文件名/偏移/标签仍拒绝（幻觉引用继续拦截）。", "List Bullet")
p("知识库「没找到」：无证据时 writer 改用专门 prompt，如实回复「知识库未找到相关资料」，"
  "不依据模型自身常识编造，消除「先编造后替换」的流式闪现。", "List Bullet")
p("MCP 客户端：tool.inputSchema→input_schema、result.isError→is_error（当前 mcp 库为 snake_case）。", "List Bullet")

h(1, "4. 跨 Agent 记忆 + 位置自动发现")
p("agent_memory 读取本机 Codex/Claude/WorkBuddy/AgentFlow 的本地记忆，导入 agent_activity 表；"
  "前端新增「跨 Agent 记忆」面板（查看 + 一键导入）。")
p("agent_locations 按「AGENTFLOW_* env → 自身 env（CODEX_HOME 等）→ settings 覆盖 → 默认/备选」"
  "自动发现各 agent 位置；显式覆盖为权威路径（即使不存在也报告 found=false）。")

h(1, "5. computer-use（cua-driver MCP）")
p("安装 cua-driver（Windows 官方支持），通过 AGENTFLOW_MCP_SERVERS 接入 26 个桌面工具"
  "（截屏/鼠标/键盘/窗口/会话），白名单限定工具面，全部按 write-effect 走审批门。")

h(1, "6. 检索增强（DSH grep 复现）")
p("忠实复现 DSH grep：rg --no-config --json --regexp=... 默认 ignore 语义（跳过 node_modules），"
  "输出「Found N matches + Line N: text」按文件分组，含 include 过滤、SEARCH_* 错误码与字节级截断。")

h(1, "7. 关键决策与教训")
p("参考 DSH 架构：工具化文件访问（grep/read 全文）优于预索引 + top-k chunk，"
  "能避免「扫不全/漏文件」；语义理解交给模型本身而非脆弱的向量腿。", "List Bullet")
p("显式编排（Planner/Researcher/Writer/Reviewer）便于审查步骤、恢复点与降级行为，"
  "但对模型输出要保持校验（引用闸门、无证据短路），而非信任单一角色。", "List Bullet")

doc.save(DOCX)
print(f"wrote {DOCX}")

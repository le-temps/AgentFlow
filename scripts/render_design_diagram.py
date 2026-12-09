# -*- coding: utf-8 -*-
"""One-off: render a clean PNG flowchart for skill-evolution-design (fallback)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "docs" / "skill-evolution-design.png"

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
]


def load_font(size):
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


W, H = 1240, 820
img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)
F = load_font(17)
FB = load_font(18)
FS = load_font(13)

C_BOX = "#E8F0FE"
C_NEW = "#E6F4EA"
C_STORE = "#FFF3E0"
C_USER = "#FDE7E9"
C_EDGE = "#5F6368"
C_TEXT = "#202124"


def box(x0, y0, x1, y1, fill, title, lines=()):
    d.rounded_rectangle([x0, y0, x1, y1], radius=8, fill=fill, outline=C_EDGE, width=2)
    d.text((x0 + 10, y0 + 8), title, font=FB, fill=C_TEXT)
    yy = y0 + 34
    for ln in lines:
        d.text((x0 + 10, yy), ln, font=FS, fill="#3c4043")
        yy += 17


def arrow(x0, y0, x1, y1, label=""):
    d.line([x0, y0, x1, y1], fill=C_EDGE, width=2)
    # arrowhead
    import math
    ang = math.atan2(y1 - y0, x1 - x0)
    a = 0.4
    L = 12
    d.line([x1, y1, x1 - L * math.cos(ang - a), y1 - L * math.sin(ang - a)], fill=C_EDGE, width=2)
    d.line([x1, y1, x1 - L * math.cos(ang + a), y1 - L * math.sin(ang + a)], fill=C_EDGE, width=2)
    if label:
        d.text(((x0 + x1) // 2 + 6, (y0 + y1) // 2 - 14), label, font=FS, fill="#5F6368")


# title
d.text((40, 20), "用户自定义 Skills 与自进化（提议 + 人工批准）", font=load_font(24), fill=C_TEXT)

# ---- 用户 (left) ----
box(40, 90, 230, 250, C_USER, "用户",
    ["· 对话：帮我建/进化 skill", "· 审阅草稿 / 批准 / 拒绝", "· 反馈 rating/comment"])

# ---- AgentFlow 现有 (middle-left) ----
box(300, 90, 560, 260, C_BOX, "AgentFlow 现有",
    ["· engine 任务循环", "· skill_catalog 读侧", "· web_search / web_fetch", "· _approval_guard 审批", "· feedback / events"])

# ---- 新增 (middle-right) ----
box(630, 90, 880, 260, C_NEW, "新增",
    ["· write_skill（写草稿,惰性）", "· activate_skill（激活,审批）", "· delete_skill（删除,审批）", "· evolve_skill（web 研究→草稿）"])

# ---- 存储 (right) ----
box(950, 90, 1200, 260, C_STORE, "存储",
    ["· .agents/skills/*/SKILL.md", "   （激活集）", "· .agents/skill-drafts/", "   （隔离，不进 discover）", "· SQLite skill_usage 台账"])

# ---- 主流程（下方）----
box(300, 360, 520, 470, C_BOX, "engine", ["接收任务 / 加载 skill"])
box(590, 360, 800, 470, C_NEW, "evolve_skill", ["读台账 → web 研究 →", "产出新 skill 草稿"])
box(300, 540, 520, 640, C_NEW, "write_skill", ["写 .agents/skill-drafts/"])
box(590, 540, 800, 640, C_STORE, "草稿（隔离）", ["不进 discover()"])

box(870, 360, 1180, 470, C_USER, "用户审阅", ["看草稿预览 → 批准 / 拒绝"])
box(870, 540, 1180, 640, C_NEW, "activate_skill（审批）", ["草稿 → skills/ 激活"])
box(300, 710, 600, 790, C_STORE, "skills 激活集 + skill_catalog", ["下次任务自动加载"])

# arrows: user -> engine
arrow(230, 170, 300, 415, "对话")
# engine -> evolve
arrow(520, 415, 590, 415)
# evolve -> write_skill
arrow(695, 470, 695, 540)
# write_skill -> 草稿
arrow(520, 590, 590, 590)
# 草稿 -> 用户审阅
arrow(800, 590, 870, 415)
# 用户审阅 -> activate
arrow(1025, 470, 970, 540)
# activate -> skills
arrow(970, 590, 600, 750)
# skills -> engine (loop)
arrow(450, 710, 410, 470)

# web/台账 as inputs to evolver
box(40, 360, 230, 470, C_BOX, "输入", ["· skill_usage 台账", "· web 结果(低信任)", "   + 来源 URL"])
arrow(230, 415, 590, 415)

img.save(OUT)
print(f"wrote {OUT}")

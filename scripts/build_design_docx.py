# -*- coding: utf-8 -*-
"""One-off: render docs/skill-evolution-design.md into a .docx for PDF export."""
import re
import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "docs" / "skill-evolution-design.md"
IMG = ROOT / "docs" / "skill-evolution-design.png"
OUT = ROOT / "docs" / "skill-evolution-design.docx"


def add_runs(paragraph, text):
    # naive **bold** and `code` inline handling
    parts = re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", text)
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            run = paragraph.add_run(part[2:-2])
            run.bold = True
        elif part.startswith("`") and part.endswith("`"):
            run = paragraph.add_run(part[1:-1])
            run.font.name = "Consolas"
        else:
            paragraph.add_run(part)


def is_table_sep(line):
    return bool(re.fullmatch(r"\s*\|?[\s:|-]+\|?\s*", line)) and "-" in line


def build():
    lines = SRC.read_text(encoding="utf-8").splitlines()
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()

        # code fence
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            if lang == "mermaid":
                # insert rendered diagram
                if IMG.is_file():
                    p = doc.add_paragraph()
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p.add_run().add_picture(str(IMG), width=Pt(460))
                else:
                    doc.add_paragraph("(图：见 skill-evolution-design.mmd)")
            else:
                buf = []
                i += 1
                while i < n and not lines[i].strip().startswith("```"):
                    buf.append(lines[i])
                    i += 1
                p = doc.add_paragraph()
                run = p.add_run("\n".join(buf))
                run.font.name = "Consolas"
                run.font.size = Pt(8.5)
            i += 1
            continue

        # heading
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            level = len(m.group(1))
            doc.add_heading(m.group(2), level=min(level, 4))
            i += 1
            continue

        # table block
        if stripped.startswith("|"):
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                cell = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(cell)
                i += 1
            if len(rows) >= 2 and is_table_sep(lines[i - len(rows) + 1]):
                pass
            header = rows[0]
            body = [r for r in rows[1:] if not is_table_sep("|" + "|".join(r) + "|")]
            table = doc.add_table(rows=1, cols=len(header))
            table.style = "Light Grid Accent 1"
            for j, h in enumerate(header):
                cell = table.rows[0].cells[j]
                cell.text = ""
                add_runs(cell.paragraphs[0], h)
                for run in cell.paragraphs[0].runs:
                    run.bold = True
            for row in body:
                cells = table.add_row().cells
                for j in range(len(header)):
                    val = row[j] if j < len(row) else ""
                    cells[j].text = ""
                    add_runs(cells[j].paragraphs[0], val)
            doc.add_paragraph()
            continue

        # bullet list
        if re.match(r"^[-*]\s+", stripped):
            doc.add_paragraph(stripped[2:], style="List Bullet")
            i += 1
            continue

        # numbered list
        m = re.match(r"^\d+\.\s+(.*)$", stripped)
        if m:
            doc.add_paragraph(m.group(1), style="List Number")
            i += 1
            continue

        # blockquote
        if stripped.startswith(">"):
            doc.add_paragraph(stripped[1:].strip(), style="Intense Quote")
            i += 1
            continue

        # horizontal rule
        if stripped == "---":
            doc.add_paragraph("_" * 60)
            i += 1
            continue

        # blank
        if not stripped:
            i += 1
            continue

        # ordinary paragraph
        p = doc.add_paragraph()
        add_runs(p, stripped)
        i += 1

    doc.save(OUT)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    build()

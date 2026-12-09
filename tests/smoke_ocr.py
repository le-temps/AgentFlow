"""Check real PaddleOCR inference on a generated image-only PDF."""

import io

from PIL import Image, ImageDraw, ImageFont

from agentflow.retrieval import knowledge

image = Image.new("RGB", (1400, 500), "white")
draw = ImageDraw.Draw(image)
font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 72)
draw.text((80, 150), "PROJECT BUDGET 100 YUAN", fill="black", font=font)
buffer = io.BytesIO()
image.save(buffer, format="PDF", resolution=150)
parts = knowledge.parse("scan.pdf", buffer.getvalue())
assert len(parts) == 1 and parts[0][0] == "page 1 (OCR)", parts
assert "BUDGET" in parts[0][1].upper(), parts
print("OCR smoke:", parts[0][0], parts[0][1].replace("\n", " ")[:120])

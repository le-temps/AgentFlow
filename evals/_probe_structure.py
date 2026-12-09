# -*- coding: utf-8 -*-
"""Probe PP-StructureV3 instantiation + model download + markdown output."""
import time
import sys

from paddleocr import PPStructureV3


def main():
    t0 = time.time()
    try:
        pipe = PPStructureV3(
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            use_seal_recognition=False,
            use_formula_recognition=False,
            use_chart_recognition=False,
            use_table_recognition=True,
        )
        print(f"instantiated in {time.time()-t0:.1f}s", flush=True)
        print("has concatenate_markdown_pages:", hasattr(pipe, "concatenate_markdown_pages"), flush=True)
        # What models got configured?
        params = getattr(pipe, "_params", {})
        for k in ("layout_detection_model_name", "text_detection_model_name",
                  "text_recognition_model_name", "wired_table_structure_recognition_model_name",
                  "wireless_table_structure_recognition_model_name"):
            print(f"  {k} = {params.get(k)}", flush=True)
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

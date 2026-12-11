"""搜索样例演示：用真实知识库 data/agentflow.sqlite3 跑几类代表性查询，
打印混合检索各阶段（BM25 / 向量 / RRF / 重排 / 相邻块）与 Top 命中，
用于确认检索链路工作正常。只读，不修改任何数据。

用法：
    .venv/Scripts/python.exe evals/search_demo.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from agentflow.persistence import store          # noqa: E402
# gateway 导入时会加载 .env 中的模型/向量配置；必须在 knowledge 之前导入，
# 否则 embeddings_available() 读到的是空环境（真实服务由 app.py 导入 gateway）。
from agentflow.runtime import gateway            # noqa: E402,F401
from agentflow.retrieval import knowledge, trace  # noqa: E402

# 指向真实桌面库（默认 store.DB_PATH 即 data/agentflow.sqlite3）
store.init()

CASES = [
    ("中文概念检索", "Transformer 的注意力机制是怎么计算的", "public"),
    ("中文技术术语", "稠密段落检索 DPR 如何编码文档和查询", "public"),
    ("跨文档主题", "RAG 检索增强生成相比纯生成有什么优势", "public"),
    ("英文查询", "bidirectional encoder representations from transformers", "public"),
    ("精确事实", "预算是多少 budget", "public"),
    ("无结果兜底", "量子纠缠超光速通信协议", "public"),
]


class Sink:
    def __init__(self):
        self.events = []

    def __call__(self, stage, payload):
        self.events.append((stage, payload))


def brief(text, n=96):
    text = " ".join((text or "").split())
    return text[:n] + ("…" if len(text) > n else "")


def main():
    print("=" * 78)
    print(f"知识库文档数: {store.one('SELECT count(*) c FROM documents')['c']}  "
          f"分块数: {store.one('SELECT count(*) c FROM chunks')['c']}  "
          f"向量数: {store.one('SELECT count(*) c FROM chunk_embeddings')['c']}")
    print(f"向量检索可用: {knowledge.embeddings_available()}")
    print("=" * 78)

    for label, query, clearance in CASES:
        sink = Sink()
        token = trace.install(sink)
        try:
            hits = knowledge.search(query, limit=5, clearance=clearance)
        finally:
            trace.reset(token)

        print(f"\n### {label}\n查询: {query!r}")
        # 各阶段计数
        stages = {}
        for stage, payload in sink.events:
            stages[stage] = payload
        s = []
        for key in ("retrieval.bm25", "retrieval.vector", "retrieval.rrf",
                    "retrieval.rerank", "retrieval.final", "retrieval.page_fallback"):
            if key in stages:
                p = stages[key]
                if key == "retrieval.rerank":
                    s.append(f"重排={'是' if p.get('applied') else '否'}")
                else:
                    s.append(f"{key.split('.')[-1]}={p.get('count', 0)}")
        print("  阶段: " + " | ".join(s))
        if not hits:
            print("  命中: (无)")
        for i, h in enumerate(hits, 1):
            doc = h.get("document") or h.get("document_name") or ""
            loc = h.get("location") or ""
            print(f"  {i}. {brief(h.get('body', ''))}")
            print(f"     ← {doc} {loc}  id={str(h.get('id', ''))[:12]}")

    print("\n" + "=" * 78)
    print("演示完成：所有查询均完成混合检索全链路，无异常。")


if __name__ == "__main__":
    main()

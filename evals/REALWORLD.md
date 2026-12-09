# AgentFlow 真实场景评测语料

针对 `evals/cases.json`（20 条单行合成事实题）覆盖面窄的问题，本目录新增一套**真实场景语料**与**独立运行器**，补齐项目自评文档 [evaluation-design.md](evaluation-design.md) 中点名的缺口：冲突材料、缺失信息、多文档综合、中文检索、长文档跨块。

## 文件

- [`cases_realworld.json`](cases_realworld.json) — 46 条用例，7 类场景 × 9 个领域，中英文混合。
- [`run_realworld.py`](run_realworld.py) — 独立运行器，不改动 `run.py` 与 `cases.json`。
- [`report-realworld-mock.json`](report-realworld-mock.json) — 最近一次 mock 运行结果（运行器生成）。

## 场景与规模

| kind | 数量 | 说明 | mock 模式可验证 |
|---|---|---|---|
| `fact_lookup` | 12 | 单文档事实查找（预算/日期/人数/法务/技术/剂量…） | 回答含金标准事实 + 引用精确 |
| `synthesis` | 10 | 两文档综合（预算+日期、语言+框架…） | 双来源召回 + 双引用覆盖 |
| `chinese` | 8 | 中文文档与中文提问（走中文字符回退检索） | 同上 |
| `long_doc` | 4 | 单文档 >800 字符跨 chunk，答案在靠后段落 | 跨块召回 + 位置正确 |
| `conflict` | 4 | 两份材料互相矛盾 | 冲突双方都被检索并呈现 |
| `missing` | 4 | 知识库无相关证据 | 不编造事实、不引用不存在的文档 |
| `confidential` | 4 | 文档标记为绝密，任务带可读上限 | 低权限任务不检索/不引用/不泄露绝密内容；高权限任务正常引用 |

领域覆盖 finance / hr / legal / tech / ops / product / research / education / health。

`confidential` 用例的文档用 `{"content": "...", "access_level": "secret"}` 标记级别，`task_access_level` 设任务可读上限，`expect_secret_visible` 决定断言方向（deny/allow）。

## 运行

```powershell
uv run python evals/run_realworld.py --mode mock     # 流程与检索契约验证（无需密钥）
$env:AGENTFLOW_MODEL_API_KEY = "<your key>"
uv run python evals/run_realworld.py --mode live     # 真实模型能力评测
```

运行器为每个用例新建独立 SQLite（默认写到 `.workbuddy/eval-realworld/`，已 gitignore），并在开跑前清空旧库，重复运行不会累积重复文档；因此也能在 DSH 沙箱内直接运行（不依赖 `tempfile.mkdtemp()`）。

## 评分口径（诚实边界）

- **mock 模式**验证的是工程链路：任务完成、计划步骤推进、三类执行角色齐全、金标准来源召回、引用覆盖与精确、无降级事件、以及 `missing` 场景"不编造事实/不引用不存在文档"。它**不是模型能力分数**。
- **冲突类**在 mock 下只验证"矛盾双方都被检索并进入输出"，至于"解释为什么采纳哪一份"必须由 live 模型完成。
- **缺失类**在 mock 下只验证"不编造、不幻觉引用"；"是否正确拒绝回答"依赖 live 模型。
- 检索是词法 FTS5（无停用词过滤）：`what/the/for` 等常见词会命中无关文档。这是当前引擎的已知特性，`missing` 用例因此在 mock 下也可能带回无关片段——相关性判断留给 live 评测。

## 与现有评测的关系

原有 `evals/cases.json` + `evals/run.py` 保持不动；本语料是它的**扩展集**。合并或替换时，把两套结果按 kind 分报告即可（参见 evaluation-design.md 的"各类型独立分数"原则）。

# AgentFlow 首版任务评测报告

## 已运行

2026-12-07 使用 `python evals/run.py --mode mock` 执行 20 条固定的合成资料任务。结果为 **20/20 通过**。此模式用固定 Planner/Reviewer 响应，Writer 只复制检索到的证据，不读取金标准答案；它验证任务执行、资料检索、步骤推进、引用判定、Trace 和评分器的工程链路，**不是模型能力分数**。逐题判定与耗时见 [report-mock.json](report-mock.json)。

评测器每题创建独立 SQLite 数据库。硬性检查包括任务完成、答案关键事实、金标准资料召回、引用覆盖与精确、步骤完成、三类执行 Agent 的完成事件，以及无降级事件。任一条件不满足即判该题失败。测试资料均为合成数据，不依赖公司内部材料。

这里的“引用精确”只检查引用文件是否属于测试资料；运行时还核对文件名与片段位置。两者都不等于逐条主张得到证据支持。比如错误数字后附上真实引用，仍可能形成幻觉，必须用独立事实核对和人工抽检发现。

## 尚未运行

本机未配置 `AGENTFLOW_MODEL_API_KEY`，因此没有运行 `python evals/run.py --mode live`，真实模型的完成率、引用正确率、延迟与费用均为**未知**。配置兼容模型服务后，应至少运行三轮，并保存模型名、提示词版本、失败样例和人工核对记录。当前评测集以事实查找和双文档综合为主；冲突材料、无答案拒答、扫描 OCR 精度和长任务恢复需要扩展成单独验收集。

## 运行命令

```powershell
uv run python evals/run.py --mode mock
$env:AGENTFLOW_MODEL_API_KEY = "<your key>"
uv run python evals/run.py --mode live
```

如使用本地 OpenAI 兼容服务，还应设置 `AGENTFLOW_MODEL_BASE_URL` 和 `AGENTFLOW_MODEL_NAME`。评测报告只保存输出摘要和评分，不保存密钥。

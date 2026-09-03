# RepoPilot：证据驱动研发故障诊断 Agent

RepoPilot 面向研发团队处理陌生 Python 仓库中的测试失败、Bug 和小型开发任务。它不会直接把大模型回答当作结论，而是先经过 `Intent → Rewrite → Retrieve → Diagnose → Verify` 的受控 Harness：融合词法、BM25、AST 调用图和 pytest 失败位置检索证据，再让 DeepSeek 基于证据输出结构化诊断；自动编码模式还支持补丁审查、受控应用、回归测试和失败回滚。

项目定位不是聊天机器人，而是一个可观测、可评测、可降级的研发辅助 Agent 原型。Streamlit 和 FastAPI 共用 `RepoPilotService`，每次运行生成 `run_id`，记录节点耗时、检索通道、测试状态、模型降级和用户反馈。

## 已验证结果

以下数据来自 10 个带标签的故障注入案例，并由评测脚本自动生成，不是人工填写。新旧检索使用同一基线、同一案例和同一测试命令：

| 指标 | 结果 |
|---|---:|
| 旧方案 Top-1/Top-3 文件定位率 | 100% / 100% |
| 混合方案 Top-1/Top-3 文件定位率 | 100% / 100% |
| 旧方案 Top-1/Top-3 函数定位率 | 50% / 90% |
| 混合方案 Top-1/Top-3 函数定位率 | 50% / 100% |
| 测试复现率 | 100% |
| 混合方案平均本地分析耗时 | 0.57 秒 |
| 混合方案 P95 本地分析耗时 | 0.60 秒 |
| 评测运行错误率 | 0% |

[查看本地检索评测报告](benchmark_results/latest.md) · 当前项目测试：`30 passed`

这些结果只代表当前基线和本地检索评测集；函数 Top-3 从 90% 提升到 100% 是在相同 10 个故障注入案例上的检索 A/B 结果。完整 10 条 DeepSeek-FLASH 诊断评测见 `benchmark_results/model_full/latest.md`；其中根因指标是自动标签近似，不替代人工语义评审。

DeepSeek-FLASH 完整 10 条诊断评测：结构化报告成功率、诊断状态准确率、根因关键词命中率均为 100%，平均分析耗时 36.73 秒，P95 103.13 秒；模型延迟包含第三方网络和服务排队时间。

## 核心能力

- 扫描仓库并进行关键词级代码检索；
- 按函数、类和行号构建紧凑代码块；
- 使用 Python AST 提取调用方、被调用方和源码位置；
- 运行 pytest，保存退出码、耗时和失败输出；
- 要求模型返回结构化 JSON 诊断报告，区分代码事实、测试事实、根因推断和不确定性；
- 检测模型结论与 pytest 事实之间的矛盾；
- 生成 unified diff，经人工确认后才修改文件；
- 校验仓库边界、目标文件、旧文本唯一性和补丁时效性；
- 应用补丁后自动回归测试，失败时支持安全回滚；
- 通过故障注入评测定位率、复现率、延迟、结构化输出和补丁成功率。
- 记录每次运行的 `run_id`、节点耗时、降级路径和用户反馈，支持 Bad Case 归因。
- 提供 FastAPI `/healthz`、`/v1/analyze`、`/v1/runs` 和反馈接口，网页与 API 共用服务层。

## 工作流程

```mermaid
flowchart LR
    A[Bug 描述] --> B[Intent + Query Rewrite]
    B --> C[词法/BM25/AST/pytest 混合检索]
    C --> D[DeepSeek 结构化诊断]
    D --> E[事实一致性 Verify]
    E --> F[审计与用户反馈]
    E --> G{人工确认补丁}
    G -->|确认| H[安全校验并应用]
    G -->|拒绝| I[保留代码不变]
    H --> J[回归测试]
    J -->|失败| K[回滚]
```

## 技术栈

- Python 3.10+
- Streamlit
- DeepSeek API（OpenAI-compatible）
- Python AST
- pytest
- GitHub Actions
- dataclasses / subprocess / difflib
- BM25 / Reciprocal Rank Fusion (RRF)
- SQLite audit store / FastAPI

## 项目结构

```text
.
├── .github/workflows/tests.yml # Push/PR 自动测试
├── app.py                    # Streamlit 页面和交互流程
├── streamlit_app.py          # Streamlit 启动入口
├── api_app.py                # FastAPI 分析、运行记录和反馈接口
├── run_benchmark.py          # 评测命令行入口
├── swe_agent/
│   ├── orchestrator.py       # Agent 编排、结构化诊断和补丁生成
│   ├── retrieval.py          # Query Rewrite、BM25、RRF 和多路证据融合
│   ├── runtime.py            # Harness 节点 Trace、审计库和用户反馈
│   ├── service.py            # Streamlit/API 共用的应用服务层
│   ├── tools.py              # 检索、分块、AST、pytest 和安全补丁工具
│   ├── benchmark.py          # 故障注入、指标计算和报告导出
│   ├── llm_client.py         # DeepSeek API 客户端
│   └── config.py             # 环境变量配置
├── benchmarks/cases.json     # 10 个带标签的故障注入案例
├── benchmark_results/        # 可提交的 latest 报告和本地历史报告
├── sample_repo/              # 订单、支付、库存和计算器示例仓库
└── tests/                    # Agent 与评测框架测试
```

## 快速开始

以下命令以 Windows PowerShell 为例：

```powershell
git clone <YOUR_REPOSITORY_URL>
cd <YOUR_REPOSITORY_DIRECTORY>

py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

不配置模型也可以使用“本地搜索”模式。启动网页：

```powershell
python -m streamlit run streamlit_app.py
```

打开终端显示的本地地址，默认通常为 `http://localhost:8501`。

## 模型配置

复制配置模板：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`：

```text
DEEPSEEK_API_KEY=your_api_key_here
DEEPSEEK_BASE_URL=https://api.siliconflow.cn/v1
DEEPSEEK_MODEL=deepseek-ai/DeepSeek-V4-Pro
```

`.env` 已被 Git 忽略。不要把真实 API Key 写进 README、源码、Issue 或提交记录。

页面提供三种模式：

| 模式 | 行为 |
|---|---|
| 本地搜索 | 只执行本地检索、分块和调用关系分析，不调用模型 |
| DeepSeek 分析 | 增加 pytest 和结构化模型诊断，不修改代码 |
| DeepSeek 自动编码 | 在分析基础上生成 diff，人工确认后应用并回归测试 |

模型模式只发送检索后的紧凑代码片段、调用关系和测试输出，不发送整个仓库。使用第三方 API 前仍应确认代码是否允许外发。

## 运行测试

```powershell
python -m pytest -q -p no:faulthandler -p no:cacheprovider `
  --basetemp .pytest_cache/release `
  tests sample_repo
```

## 可重复评测

评测器会执行以下步骤：

1. 验证干净的 `sample_repo` 测试全部通过；
2. 将每个案例复制到独立系统临时目录；
3. 使用精确文本替换注入一个已知 Bug；
4. 运行 Agent 和 pytest；
5. 根据标签计算 Top-K 定位率等指标；
6. 输出 JSON、CSV 和 Markdown，并记录基线 SHA-256；
7. 删除临时副本，不修改原始示例仓库。

### 1. 本地检索评测

不调用模型，统计文件/函数定位率、测试复现率和延迟：

```powershell
python run_benchmark.py --mode retrieval
```

对比旧词法基线与混合检索：

```powershell
python run_benchmark.py --mode retrieval --retrieval-strategy legacy `
  --output-dir benchmark_results/ablation/legacy
python run_benchmark.py --mode retrieval --retrieval-strategy hybrid `
  --output-dir benchmark_results/ablation/hybrid
```

### 2. 模型诊断评测

统计结构化输出成功率、问题状态判断、根因关键词命中率和代码上下文比例：

```powershell
python run_benchmark.py `
  --mode analysis `
  --model deepseek-ai/DeepSeek-V4-FLASH
```

### 3. 完整自动编码评测

在模型诊断基础上继续统计有效补丁率、目标文件命中率和全量回归测试通过率：

```powershell
python run_benchmark.py `
  --mode full `
  --model deepseek-ai/DeepSeek-V4-FLASH
```

### 常用参数

```powershell
# 只跑前 3 个案例，适合检查 API 和提示词
python run_benchmark.py --mode analysis --max-cases 3

# 指定评测集和输出目录
python run_benchmark.py `
  --mode retrieval `
  --cases benchmarks/cases.json `
  --output-dir benchmark_results
```

每次运行会生成带时间戳的 `.json`、`.csv` 和 `.md`，并更新 `benchmark_results/latest.json` 与 `benchmark_results/latest.md`。带时间戳的历史报告默认不提交 Git，`latest` 报告用于复现当前公开结果。

### 指标说明

| 指标 | 定义 |
|---|---|
| Top-K 文件定位率 | 正确文件是否出现在前 K 个候选文件中 |
| Top-K 函数定位率 | 正确函数是否出现在前 K 个代码块中 |
| 测试复现率 | 注入 Bug 后 pytest 是否产生有效失败 |
| 结构化报告成功率 | 模型输出是否通过诊断 JSON 校验 |
| 根因关键词命中率 | 模型结论是否覆盖人工标签中的关键词组 |
| 代码上下文比例 | 发送给模型的代码字符数 / 仓库源码字符数 |
| 补丁测试通过率 | 应用模型补丁后全量基线测试是否全部通过 |
| P95 延迟 | 95% 案例不超过的分析耗时 |

根因关键词命中率只是一项自动化近似指标，不能替代人工语义评审。简历中应同时注明案例数量、评测模式和模型名称。

## 安全边界

- 只读取用户明确指定的仓库；
- 测试通过参数列表执行，不拼接 shell 命令；
- 补丁路径必须位于仓库内部；
- `old_text` 必须在目标文件中唯一匹配；
- 文件发生变化时拒绝应用过期补丁；
- 自动编码必须经过人工确认；
- 补丁失败可回滚，真实 API Key 不进入 Git。

## 服务化运行

```powershell
python -m uvicorn api_app:app --host 127.0.0.1 --port 8000
```

- 健康检查：`GET /healthz`
- 运行诊断：`POST /v1/analyze`
- 查询记录：`GET /v1/runs`、`GET /v1/runs/{run_id}`
- 提交反馈：`POST /v1/runs/{run_id}/feedback`
- 反馈汇总：`GET /v1/feedback/summary`

设置 `REPOPILOT_API_TOKEN` 后，业务接口需要请求头 `X-API-Key`；审计数据默认写入 `.repopilot/audit.db`。

## 当前限制

- AST 调用关系目前主要支持 Python；
- 检索以词法规则为主，尚未加入向量检索和跨文件数据流分析；
- 评测集为 10 个受控案例，不能代表真实大型仓库的生产效果；
- 模型表现会受到供应商、模型版本、网络和提示词变化影响；
- 项目尚未执行批量模型补丁基准，因此不能宣称自动修复成功率。

## 推送到自己的 Git 仓库

首次发布前先确认 `.env` 没有进入暂存区：

```powershell
git status --short
git check-ignore -v .env
```

创建首次提交并关联远程仓库：

```powershell
git add .
git status --short
git commit -m "feat: build evidence-driven SWE agent"
git branch -M main
git remote add origin <YOUR_REPOSITORY_URL>
git push -u origin main
```

如果已经存在名为 `origin` 的远程仓库，使用 `git remote set-url origin <YOUR_REPOSITORY_URL>`，不要重复执行 `git remote add origin`。

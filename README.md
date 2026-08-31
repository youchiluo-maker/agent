# Evidence-Driven SWE Agent

一个面向 Python 代码仓库的证据驱动软件工程 Agent。它不会直接把大模型回答当作结论，而是先检索代码、提取 AST 调用关系并运行 pytest，再让 DeepSeek 基于这些证据输出结构化诊断；自动编码模式还支持补丁审查、受控应用、回归测试和失败回滚。

## 已验证结果

以下数据来自 10 个带标签的故障注入案例，并由评测脚本自动生成，不是人工填写：

| 指标 | 结果 |
|---|---:|
| Top-1 文件定位率 | 70% |
| Top-3 文件定位率 | 100% |
| Top-1 函数定位率 | 50% |
| Top-3 函数定位率 | 90% |
| 测试复现率 | 100% |
| 平均本地分析耗时 | 0.59 秒 |
| P95 本地分析耗时 | 0.63 秒 |
| 评测运行错误率 | 0% |

[查看完整评测报告](benchmark_results/latest.md) · 当前项目测试：`22 passed`

这些结果只代表当前基线和本地检索评测集。模型诊断率、根因命中率和补丁通过率必须运行对应模型实验后才能引用。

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

## 工作流程

```mermaid
flowchart LR
    A[Bug 描述] --> B[文件检索与代码分块]
    B --> C[AST 调用关系]
    B --> D[pytest 测试证据]
    C --> E[DeepSeek 结构化诊断]
    D --> E
    E --> F{人工确认补丁}
    F -->|确认| G[安全校验并应用]
    F -->|拒绝| H[保留代码不变]
    G --> I[回归测试]
    I -->|失败| J[回滚]
```

## 技术栈

- Python 3.10+
- Streamlit
- DeepSeek API（OpenAI-compatible）
- Python AST
- pytest
- GitHub Actions
- dataclasses / subprocess / difflib

## 项目结构

```text
.
├── .github/workflows/tests.yml # Push/PR 自动测试
├── app.py                    # Streamlit 页面和交互流程
├── streamlit_app.py          # Streamlit 启动入口
├── run_benchmark.py          # 评测命令行入口
├── swe_agent/
│   ├── orchestrator.py       # Agent 编排、结构化诊断和补丁生成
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

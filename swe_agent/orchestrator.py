from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from .llm_client import DeepSeekClient
from .tools import (
    PatchPlan,
    TestRun,
    build_patch_plan,
    find_call_references,
    list_source_files,
    run_tests,
    search_chunks,
    search_code,
)


def _compact_chunk(
    chunk: dict,
    terms: list[str],
    max_lines: int,
    context_lines: int = 1,
) -> str:
    """Keep line-addressable windows around query terms for the model prompt."""
    lines = chunk["content"].splitlines()
    selected: set[int] = set()
    ranked_hits: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        lowered = line.lower()
        score = sum(term in lowered for term in terms)
        if score:
            if re.search(r"\b(?:def|class)\b", lowered):
                score += 2
            score += sum(f".{term}" in lowered for term in terms) * 2
            if "assert " in lowered:
                score += 3
            ranked_hits.append((score, index))

    for _, index in sorted(ranked_hits, key=lambda item: (-item[0], item[1])):
        nearby = [index]
        for distance in range(1, context_lines + 1):
            nearby.extend((index - distance, index + distance))
        for candidate in nearby:
            if 0 <= candidate < len(lines):
                selected.add(candidate)
            if len(selected) >= max_lines:
                break
        if len(selected) >= max_lines:
            break

    if not selected:
        selected.update(range(min(len(lines), 30)))

    rendered: list[str] = []
    previous: int | None = None
    for index in sorted(selected)[:max_lines]:
        if previous is not None and index > previous + 1:
            rendered.append("...")
        line_number = chunk["start_line"] + index
        rendered.append(f"{line_number:>4}: {lines[index]}")
        previous = index
    return "\n".join(rendered)


@dataclass
class AgentResult:
    steps: list[str] = field(default_factory=list)
    matches: list[dict] = field(default_factory=list)
    chunks: list[dict] = field(default_factory=list)
    test_result: TestRun | None = None
    summary: str = ""
    report: "DiagnosticReport | None" = None
    report_source: str = "local"
    model_code_context_chars: int = 0
    call_references: list[dict] = field(default_factory=list)
    patch_plan: PatchPlan | None = None
    patch_error: str | None = None


@dataclass
class DiagnosticReport:
    """Structured, reviewable diagnosis returned by the analysis stage."""

    status: str = "evidence_insufficient"
    confidence: str = "low"
    code_facts: list[str] = field(default_factory=list)
    test_facts: list[str] = field(default_factory=list)
    root_cause: str = ""
    evidence: list[str] = field(default_factory=list)
    impact: list[str] = field(default_factory=list)
    verification_steps: list[str] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)


_REPORT_STATUSES = {"reproduced", "not_reproduced", "evidence_insufficient"}
_REPORT_CONFIDENCE = {"high", "medium", "low"}


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def parse_diagnostic_report(raw: str) -> DiagnosticReport:
    """Parse the model's strict JSON report and reject chat-style responses."""
    text = raw.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有返回结构化诊断 JSON。")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"诊断报告不是有效 JSON：{exc.msg}") from exc
    if not isinstance(payload, dict):
        raise ValueError("诊断报告必须是 JSON 对象。")

    status = payload.get("status")
    confidence = payload.get("confidence")
    root_cause = payload.get("root_cause")
    if status not in _REPORT_STATUSES or confidence not in _REPORT_CONFIDENCE:
        raise ValueError("诊断报告的 status 或 confidence 不符合约定。")
    if not isinstance(root_cause, str) or not root_cause.strip():
        raise ValueError("诊断报告必须包含 root_cause。")

    return DiagnosticReport(
        status=status,
        confidence=confidence,
        code_facts=_string_list(payload.get("code_facts")),
        test_facts=_string_list(payload.get("test_facts")),
        root_cause=root_cause.strip(),
        evidence=_string_list(payload.get("evidence")),
        impact=_string_list(payload.get("impact")),
        verification_steps=_string_list(payload.get("verification_steps")),
        uncertainties=_string_list(payload.get("uncertainties")),
    )


def build_local_diagnostic_report(
    result: AgentResult,
    reason: str | None = None,
) -> DiagnosticReport:
    """Build a conservative report when no reliable model report is available."""
    code_facts = [
        f"检索命中 {len(result.matches)} 个候选文件、{len(result.chunks)} 个代码块。"
    ]
    code_facts.extend(
        f"{reference['path']}:{reference['line']} 中 {reference['caller']} 调用了 {reference['callee']}。"
        for reference in result.call_references[:8]
    )
    test_facts: list[str] = []
    status = "evidence_insufficient"
    confidence = "low"
    if result.test_result is not None:
        test_facts.append(
            f"pytest {'通过' if result.test_result.passed else '失败'}，退出码 {result.test_result.return_code}，"
            f"耗时 {result.test_result.duration_seconds:.2f} 秒。"
        )
        if result.test_result.timed_out:
            test_facts.append("测试超时，无法据此判断问题是否复现。")
        else:
            status = "not_reproduced" if result.test_result.passed else "reproduced"
            confidence = "medium" if result.matches else "low"

    uncertainties = [reason] if reason else ["尚未获得模型的结构化根因判断。"]
    return DiagnosticReport(
        status=status,
        confidence=confidence,
        code_facts=code_facts,
        test_facts=test_facts,
        root_cause="本地证据已收集，但当前没有足够信息形成可靠的根因结论。",
        evidence=["请先核对候选文件、调用关系和 pytest 原始输出。"],
        impact=[],
        verification_steps=["检查候选代码块中的状态变化，再运行针对性 pytest。"],
        uncertainties=uncertainties,
    )


class MockAgent:
    """A deterministic Agent used before connecting a real model.

    It already demonstrates the important shape of an Agent:
    inspect state -> choose a tool -> observe the result -> summarize.
    """

    def run(self, issue: str, repo_root: Path) -> AgentResult:
        files = list_source_files(repo_root)
        result = AgentResult()
        result.steps.append(f"收到任务：{issue.strip()}")
        result.steps.append(f"扫描代码仓库，共发现 {len(files)} 个源文件。")

        keywords = self._keywords(issue)
        result.steps.append(f"提取搜索关键词：{', '.join(keywords) or '未提取到关键词'}")

        for keyword in keywords:
            matches = search_code(repo_root, keyword)
            for match in matches:
                if not any(item["path"] == match["path"] for item in result.matches):
                    result.matches.append(match)

        result.steps.append(f"完成代码搜索，找到 {len(result.matches)} 个候选文件。")
        result.chunks = search_chunks(repo_root, " ".join(keywords), max_results=8)
        result.steps.append(f"按代码块整理上下文，共找到 {len(result.chunks)} 个相关代码块。")
        result.call_references = find_call_references(repo_root, keywords)
        result.steps.append(f"提取调用关系，共找到 {len(result.call_references)} 个相关调用。")
        if result.matches:
            paths = ", ".join(item["path"] for item in result.matches[:3])
            result.summary = (
                f"建议先检查：{paths}。当前版本只负责定位代码，尚未执行测试或修改文件。"
            )
        else:
            result.summary = "没有找到明显匹配项。下一步会让模型结合代码结构进行更智能的定位。"
        result.report = build_local_diagnostic_report(result)
        return result

    @staticmethod
    def _keywords(issue: str) -> list[str]:
        """Extract useful ASCII identifiers and a few Chinese terms for the demo."""
        tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[\u4e00-\u9fff]{2,}", issue.lower())
        stop_words = {"帮我", "找出", "可能", "问题", "请问", "如何", "这个"}
        aliases = {
            "加法": ["add"],
            "加法计算": ["add"],
            "乘法": ["multiply"],
            "测试": ["test"],
            "报错": ["error"],
            "订单": ["order"],
            "支付": ["payment", "paid"],
            "库存": ["inventory", "stock"],
            "扣减": ["commit", "decrease"],
            "完成": ["complete"],
            "成功": ["succeeded", "success"],
        }
        expanded = [value for key, values in aliases.items() if key in issue for value in values]
        keywords = [token for token in tokens if token not in stop_words]
        return list(dict.fromkeys(expanded + keywords))[:6]


class DeepSeekAgent:
    """Use local search first, then ask the selected model to analyze the evidence."""

    def __init__(self, client: DeepSeekClient):
        self.client = client

    def run(self, issue: str, repo_root: Path, model: str) -> AgentResult:
        result = MockAgent().run(issue=issue, repo_root=repo_root)
        terms = MockAgent._keywords(issue)
        code_context: list[str] = []
        # Keep every retrieval result for the UI, while the model receives
        # compact excerpts from the three chunks covering the most concepts.
        line_limits = (25, 16, 24)
        for chunk, line_limit in zip(result.chunks[:3], line_limits):
            code_context.append(
                "### "
                f"{chunk['path']}:{chunk['start_line']}-{chunk['end_line']} "
                f"({chunk['symbol']})\n```text\n"
                f"{_compact_chunk(chunk, terms, max_lines=line_limit)}\n```"
            )

        context = "\n\n".join(code_context) or "没有找到候选代码文件。"
        result.model_code_context_chars = len(context)
        call_context = "\n".join(
            f"- {item['path']}:{item['line']} | {item['caller']} -> {item['callee']}"
            for item in result.call_references[:30]
        ) or "没有提取到相关调用关系。"
        result.steps.append(f"调用模型：{model}")
        result.steps.append("将本地搜索结果和候选代码片段交给模型分析。")
        result.steps.append("运行 pytest，收集可复现的测试证据。")
        result.test_result = run_tests(repo_root)
        test_evidence = (
            f"测试是否通过：{result.test_result.passed}\n"
            f"测试耗时：{result.test_result.duration_seconds:.2f} 秒\n"
            f"测试输出：\n{result.test_result.output[-8000:]}"
        )
        raw_report = self.client.chat(
            [
                {
                    "role": "system",
                    "content": (
                        "你是软件工程诊断引擎。只根据提供的代码、调用关系和 pytest 原始输出判断。"
                        "不要补造未提供的代码、日志或执行结果，也不要声称已经修改文件。"
                        "只返回一个 JSON 对象，不要 Markdown、不要解释文字。格式必须是："
                        '{"status":"reproduced|not_reproduced|evidence_insufficient",'
                        '"confidence":"high|medium|low",'
                        '"code_facts":["带文件和行号的代码事实"],'
                        '"test_facts":["带测试结果的事实"],'
                        '"root_cause":"根因或当前无法确定的原因",'
                        '"evidence":["支持判断的具体证据"],'
                        '"impact":["受影响的行为或范围"],'
                        '"verification_steps":["可执行的验证步骤"],'
                        '"uncertainties":["仍不确定的部分"]}. '
                        "每个 evidence 尽量引用候选代码的 path:line 或测试输出；"
                        "测试失败才能标记 reproduced，测试通过只能标记 not_reproduced 或 evidence_insufficient。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"任务描述：{issue.strip()}\n\n候选代码：\n{context}"
                        f"\n\n调用关系：\n{call_context}"
                        f"\n\n测试证据：\n{test_evidence}"
                    ),
                },
            ],
            model=model,
        )
        try:
            result.report = parse_diagnostic_report(raw_report)
            result.report_source = "model"
        except ValueError as exc:
            result.report = build_local_diagnostic_report(result, reason=str(exc))
            result.report_source = "local_fallback"
        if result.test_result.passed and result.report.status == "reproduced":
            result.report.status = "not_reproduced"
            result.report.uncertainties.append(
                "模型判断与已通过的 pytest 结果矛盾，状态已按测试事实降级为未复现。"
            )
        result.summary = result.report.root_cause
        return result

    def generate_patch(
        self,
        issue: str,
        result: AgentResult,
        model: str,
        repo_root: Path,
    ) -> PatchPlan:
        """Ask the model for a validated replacement plan, never raw file writes."""
        terms = MockAgent._keywords(issue)
        excerpts: list[str] = []
        line_limits = (25, 16, 24)
        for chunk, line_limit in zip(result.chunks[:3], line_limits):
            excerpts.append(
                "### "
                f"{chunk['path']}:{chunk['start_line']}-{chunk['end_line']} "
                f"({chunk['symbol']})\n```text\n"
                f"{_compact_chunk(chunk, terms, max_lines=line_limit)}\n```"
            )
        test_output = (
            result.test_result.output[-5000:]
            if result.test_result
            else "未运行测试。"
        )
        raw = self.client.chat(
            [
                {
                    "role": "system",
                    "content": (
                        "你是受控的软件工程编码助手。根据任务、代码和测试证据提出最小修复。"
                        "只返回 JSON，不要 Markdown，不要解释。格式必须是："
                        '{"changes":[{"path":"相对路径","old_text":"完整旧代码片段",'
                        '"new_text":"完整新代码片段"}]}。'
                        "old_text 必须来自提供的代码并且足够精确；只修改必要代码。"
                        "如果没有安全的修改，返回 {\"changes\":[]}。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"任务：{issue.strip()}\n\n代码证据：{chr(10).join(excerpts)}"
                        f"\n\n测试证据：\n{test_output}"
                    ),
                },
            ],
            model=model,
        )
        plan = build_patch_plan(repo_root, raw)
        if not plan.changes:
            raise ValueError("模型没有提出可安全应用的代码修改。")
        return plan

from pathlib import Path

import streamlit as st

from swe_agent.config import load_settings
from swe_agent.llm_client import DeepSeekClient, LLMClientError
from swe_agent.runtime import AuditStore
from swe_agent.service import RepoPilotService
from swe_agent.orchestrator import (
    AgentResult,
    DeepSeekAgent,
    MockAgent,
    build_local_diagnostic_report,
)
from swe_agent.tools import apply_patch_plan, rollback_patch_plan, run_tests


st.set_page_config(
    page_title="RepoPilot",
    page_icon=":material/troubleshoot:",
    layout="wide",
)


def _render_items(title: str, items: list[str], empty_text: str = "暂无") -> None:
    st.markdown(f"**{title}**")
    if not items:
        st.caption(empty_text)
        return
    for item in items:
        st.write(f"- {item}")


def _render_report(result: AgentResult) -> None:
    report = result.report
    if report is None:
        st.subheader("结构化诊断")
        st.write(result.summary)
        return

    st.subheader("结构化诊断")
    status_labels = {
        "reproduced": "已复现",
        "not_reproduced": "未复现",
        "evidence_insufficient": "证据不足",
    }
    confidence_labels = {"high": "高", "medium": "中", "low": "低"}
    status = status_labels.get(report.status, report.status)
    confidence = confidence_labels.get(report.confidence, report.confidence)
    first, second = st.columns(2)
    first.metric("问题状态", status)
    second.metric("置信度", confidence)
    st.markdown(f"**根因判断**\n\n{report.root_cause}")

    facts_left, facts_right = st.columns(2)
    with facts_left:
        _render_items("代码事实", report.code_facts)
    with facts_right:
        _render_items("测试事实", report.test_facts)

    _render_items("证据", report.evidence)
    _render_items("影响范围", report.impact)
    _render_items("验证步骤", report.verification_steps)
    _render_items("不确定性", report.uncertainties)


def _render_result(result: AgentResult) -> None:
    if result.run_id:
        overview = st.container(border=True)
        with overview:
            left, middle, right = st.columns(3)
            left.metric("运行 ID", result.run_id)
            middle.metric("任务意图", result.intent)
            right.metric("风险等级", result.risk)
            st.caption(
                f"检索策略：{result.retrieval_strategy} · "
                f"证据通道：{', '.join(result.retrieval_channels) or '暂无'}"
            )

    st.subheader("执行轨迹")
    for index, step in enumerate(result.steps, start=1):
        st.write(f"**{index}.** {step}")

    st.subheader("候选文件")
    if not result.matches:
        st.info("暂时没有找到匹配文件。下一步会让模型改进搜索策略。")
    for match in result.matches:
        with st.expander(f"{match['path']}（匹配 {match['count']} 行）"):
            st.code(match["preview"], language="python")

    st.subheader("相关代码块")
    if not result.chunks:
        st.info("没有找到可供模型分析的代码块。")
    for chunk in result.chunks:
        title = (
            f"{chunk['path']}:{chunk['start_line']}-{chunk['end_line']} "
            f"（{chunk['symbol']}）"
        )
        with st.expander(title):
            st.code(chunk["content"], language="python")

    if result.call_references:
        st.subheader("调用关系")
        st.dataframe(
            [
                {
                    "位置": f"{item['path']}:{item['line']}",
                    "调用方": item["caller"],
                    "被调用方": item["callee"],
                }
                for item in result.call_references[:40]
            ],
            hide_index=True,
            width="stretch",
        )

    if result.node_trace:
        st.subheader("Harness 节点耗时")
        st.dataframe(
            [
                {
                    "节点": item["node"],
                    "状态": item["status"],
                    "耗时（秒）": round(item["duration_seconds"], 4),
                    "说明": item.get("detail", ""),
                }
                for item in result.node_trace
            ],
            hide_index=True,
            width="stretch",
        )

    if result.test_result is not None:
        st.subheader("测试结果")
        if result.test_result.passed:
            st.success(f"测试通过，用时 {result.test_result.duration_seconds:.2f} 秒。")
        elif result.test_result.timed_out:
            st.warning("测试运行超时，模型只能参考已有代码证据。")
        else:
            st.error(
                f"测试失败（退出码 {result.test_result.return_code}），"
                f"用时 {result.test_result.duration_seconds:.2f} 秒。"
            )
        st.code(result.test_result.output, language="text")

    _render_report(result)


def _render_feedback(result: AgentResult, store: AuditStore) -> None:
    if not result.run_id:
        return
    st.subheader("诊断反馈")
    with st.form(f"feedback-{result.run_id}", clear_on_submit=True):
        helpful = st.segmented_control(
            "这次诊断是否有帮助？",
            options=["有帮助", "无帮助"],
            default="有帮助",
        )
        failure_label = st.selectbox(
            "主要问题",
            ["无", "检索", "测试", "诊断", "补丁", "延迟", "其他"],
            disabled=helpful == "有帮助",
        )
        comment = st.text_input("补充说明", placeholder="可选：正确文件、缺失证据或期望结果")
        submitted = st.form_submit_button(
            "提交反馈", icon=":material/rate_review:", width="stretch"
        )
    if submitted:
        mapping = {
            "无": "none",
            "检索": "retrieval",
            "测试": "test",
            "诊断": "diagnosis",
            "补丁": "patch",
            "延迟": "latency",
            "其他": "other",
        }
        store.add_feedback(
            result.run_id,
            helpful=helpful == "有帮助",
            failure_type="none" if helpful == "有帮助" else mapping[failure_label],
            comment=comment,
        )
        st.success("反馈已记录，可用于 Bad Case 归因和后续迭代。")


def main() -> None:
    st.title("RepoPilot")
    st.caption("证据驱动的代码检索、故障诊断、验证与受控修复。")
    settings = load_settings()
    st.session_state.setdefault("last_result", None)
    st.session_state.setdefault("last_issue", "")
    st.session_state.setdefault("last_repo", "")
    st.session_state.setdefault("last_model", "")
    st.session_state.setdefault("last_mode", "")
    st.session_state.setdefault("model_error", "")
    st.session_state.setdefault("patch_message", "")
    st.session_state.setdefault("applied_patch", None)
    if "audit_store" not in st.session_state:
        st.session_state["audit_store"] = AuditStore()

    model_options = list(
        dict.fromkeys(
            [
                settings.default_model,
                "deepseek-ai/DeepSeek-V4-FLASH",
                "deepseek-ai/DeepSeek-R1",
            ]
        )
    )

    with st.sidebar:
        st.header("项目设置")
        repo_path = st.text_input(
            "代码仓库路径",
            value="sample_repo",
            help="先使用项目内置的 sample_repo，后续再换成本地项目路径。",
        )
        model = st.selectbox("模型", model_options, index=0)
        mode = st.selectbox(
            "运行模式",
            [
                "本地搜索（不调用模型）",
                "DeepSeek 分析",
                "DeepSeek 自动编码",
            ],
            index=1 if settings.model_configured else 0,
        )
        if settings.model_configured:
            st.success("已读取本地 API 配置。")
            if st.button("测试模型连接", width="stretch", icon=":material/wifi:"):
                try:
                    reply = DeepSeekClient(settings).ping(model=model)
                    st.success(f"连接成功，模型返回：{reply}")
                except LLMClientError as exc:
                    st.error(str(exc))
        else:
            st.warning("未找到 API Key。当前只能使用本地搜索模式。")

    issue = st.text_area(
        "请描述一个 Bug 或开发任务",
        value="支付成功后库存没有扣减，请定位并修复这个问题。",
        height=120,
    )

    if st.button(
        "运行 Agent",
        type="primary",
        width="stretch",
        icon=":material/play_arrow:",
    ):
        root = Path(repo_path).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            st.error(f"找不到代码仓库目录：{root}")
            return
        if not issue.strip():
            st.warning("请先输入 Bug 描述。")
            return

        st.session_state["model_error"] = ""
        st.session_state["patch_message"] = ""
        st.session_state["applied_patch"] = None
        try:
            service = RepoPilotService(st.session_state["audit_store"])
            if mode in {"DeepSeek 分析", "DeepSeek 自动编码"}:
                with st.spinner(
                    "Agent 正在搜索代码、运行测试并等待模型分析，请稍候……"
                ):
                    result = service.analyze(
                        issue,
                        root,
                        client=DeepSeekClient(settings),
                        model=model,
                    )
            else:
                result = service.analyze(issue, root, retrieval_strategy="hybrid")
        except LLMClientError as exc:
            result = MockAgent().run(issue=issue, repo_root=root)
            result.steps.append("运行 pytest，收集可复现的测试证据。")
            result.test_result = run_tests(root)
            result.report = build_local_diagnostic_report(
                result, reason="模型调用失败，未获得模型诊断。"
            )
            result.summary = result.report.root_cause
            st.session_state["model_error"] = str(exc)

        st.session_state["last_result"] = result
        st.session_state["last_issue"] = issue
        st.session_state["last_repo"] = str(root)
        st.session_state["last_model"] = model
        st.session_state["last_mode"] = mode

    result: AgentResult | None = st.session_state["last_result"]
    if result is None:
        return

    if st.session_state["model_error"]:
        st.error(f"模型调用失败：{st.session_state['model_error']}")
        st.info("已保留本地搜索结果和测试证据。可以切换到 FLASH 模型重试。")

    if st.session_state["last_mode"] == "DeepSeek 自动编码" and settings.model_configured:
        st.subheader("自动编码")
        st.caption("先生成并检查 diff，再确认应用；Agent 不会未经确认直接改文件。")
        if st.button(
            "生成修复补丁",
            icon=":material/auto_fix_high:",
            width="stretch",
            key="generate_patch",
        ):
            try:
                with st.spinner("模型正在根据代码和测试证据生成修复补丁……"):
                    result.patch_plan = DeepSeekAgent(
                        DeepSeekClient(settings)
                    ).generate_patch(
                        issue=st.session_state["last_issue"],
                        result=result,
                        model=st.session_state["last_model"],
                        repo_root=Path(st.session_state["last_repo"]),
                    )
                st.session_state["patch_message"] = "补丁已生成，请检查下方 diff。"
            except (LLMClientError, ValueError) as exc:
                result.patch_plan = None
                st.session_state["patch_message"] = f"补丁生成失败：{exc}"

        if st.session_state["patch_message"]:
            st.info(st.session_state["patch_message"])
        if result.patch_plan is not None:
            st.code(result.patch_plan.diff, language="diff")
            if st.button(
                "确认应用补丁",
                type="primary",
                icon=":material/check:",
                width="stretch",
                key="apply_patch",
            ):
                try:
                    changed_files = apply_patch_plan(
                        Path(st.session_state["last_repo"]), result.patch_plan
                    )
                    result.test_result = run_tests(Path(st.session_state["last_repo"]))
                    st.session_state["applied_patch"] = result.patch_plan
                    result.summary = (
                        f"已应用补丁：{', '.join(changed_files)}。"
                        "已自动运行回归测试，请以测试结果为准。"
                    )
                    result.patch_plan = None
                    st.session_state["patch_message"] = (
                        f"补丁已应用：{', '.join(changed_files)}。"
                    )
                except ValueError as exc:
                    st.error(f"补丁未应用：{exc}")

        applied_patch = st.session_state["applied_patch"]
        if applied_patch is not None and result.test_result is not None:
            if result.test_result.passed:
                st.success("应用补丁后的回归测试通过。")
                st.session_state["applied_patch"] = None
            elif st.button(
                "回滚最近补丁",
                icon=":material/undo:",
                width="stretch",
                key="rollback_patch",
            ):
                try:
                    rolled_back = rollback_patch_plan(
                        Path(st.session_state["last_repo"]), applied_patch
                    )
                    result.test_result = run_tests(Path(st.session_state["last_repo"]))
                    result.summary = f"已回滚补丁：{', '.join(rolled_back)}。"
                    st.session_state["applied_patch"] = None
                    st.session_state["patch_message"] = (
                        f"补丁已回滚：{', '.join(rolled_back)}。"
                    )
                except ValueError as exc:
                    st.error(f"补丁未回滚：{exc}")

    _render_result(result)
    _render_feedback(result, st.session_state["audit_store"])


if __name__ == "__main__":
    main()

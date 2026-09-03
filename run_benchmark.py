from __future__ import annotations

import argparse
import json
from pathlib import Path

from swe_agent.benchmark import load_cases, run_benchmark, save_report
from swe_agent.config import load_settings
from swe_agent.llm_client import DeepSeekClient


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run reproducible fault-injection benchmarks for the SWE Agent."
    )
    parser.add_argument(
        "--mode",
        choices=("retrieval", "analysis", "full"),
        default="retrieval",
        help="retrieval is local-only; analysis calls the model; full also evaluates patches.",
    )
    parser.add_argument("--baseline", type=Path, default=Path("sample_repo"))
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/cases.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("benchmark_results"))
    parser.add_argument("--model", default=None)
    parser.add_argument(
        "--retrieval-strategy",
        choices=("legacy", "hybrid"),
        default="hybrid",
        help="legacy runs the original lexical baseline; hybrid fuses BM25, calls and pytest evidence.",
    )
    parser.add_argument("--max-cases", type=int, default=None)
    args = parser.parse_args()

    cases = load_cases(args.cases)
    if args.max_cases is not None:
        if args.max_cases < 1:
            parser.error("--max-cases must be at least 1")
        cases = cases[: args.max_cases]

    client = None
    model = None
    if args.mode != "retrieval":
        settings = load_settings()
        client = DeepSeekClient(settings)
        model = args.model or settings.default_model

    result = run_benchmark(
        baseline=args.baseline,
        cases=cases,
        mode=args.mode,
        client=client,
        model=model,
        retrieval_strategy=args.retrieval_strategy,
    )
    paths = save_report(result, args.output_dir)
    print(json.dumps(result["metrics"], ensure_ascii=False, indent=2))
    print("\nReports:")
    for kind, path in paths.items():
        print(f"- {kind}: {path.resolve()}")


if __name__ == "__main__":
    main()

"""Run the offline natural-language edit evaluation set."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from .agent import AgentContext, PlanSummary
from .config import get_deepseek_config
from .evaluation import format_metrics, load_cases, run_cases
from .planning import PlanOptions
from .service import ComparisonRequest

_DEFAULT_CASES = Path(__file__).with_name("eval_cases.json")


def default_setup() -> tuple[ComparisonRequest, PlanOptions, AgentContext]:
    request = ComparisonRequest(
        city="上海",
        origin_a="起点 A",
        origin_b="起点 B",
        mode_a="transit",
        mode_b="driving",
        candidates=("商圈",),
        preferred="公园",
        max_one_way_seconds=40 * 60,
    )
    options = PlanOptions(
        meet_time=datetime(2026, 12, 12, 18, 30),
        budget_yuan=150,
        dining="火锅",
        activity="桌游",
    )
    context = AgentContext(
        plans=(
            PlanSummary(
                plan_id="plan-1",
                area="商圈",
                restaurant="餐厅甲",
                activity="活动甲",
                status="ok",
                route_a_seconds=1800,
                route_b_seconds=2100,
                longest_seconds=2100,
                difference_seconds=300,
                total_cost_yuan=135,
            ),
            PlanSummary(
                plan_id="plan-2",
                area="另一个商圈",
                restaurant="餐厅乙",
                activity="活动乙",
                status="ok",
                route_a_seconds=1500,
                route_b_seconds=1500,
                longest_seconds=1500,
                difference_seconds=0,
                total_cost_yuan=170,
            ),
        ),
        current_time=datetime(2026, 12, 8, 10, 0),
    )
    return request, options, context


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m meet_halfway.eval_agent",
        description="运行自然语言修改的离线评测。默认只跑规则基线。",
    )
    parser.add_argument("--llm", action="store_true", help="同时运行 DeepSeek 评测。")
    parser.add_argument("--cases", type=Path, default=_DEFAULT_CASES, help="评测用例 JSON。")
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    request, options, context = default_setup()

    rules = run_cases(cases, request, options, context=context)
    print(format_metrics("规则基线", rules))

    if args.llm:
        config = get_deepseek_config()
        if config is None:
            print("未配置 DEEPSEEK_API_KEY，跳过模型评测。")
            return 1
        model = run_cases(cases, request, options, deepseek=config, context=context)
        print(format_metrics("DeepSeek", model))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import os
import unittest
from pathlib import Path

from meet_halfway.config import get_deepseek_config
from meet_halfway.eval_agent import default_setup
from meet_halfway.evaluation import format_metrics, load_cases, run_cases

CASES_PATH = Path(__file__).resolve().parents[1] / "meet_halfway" / "eval_cases.json"


class EvaluationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cases = load_cases(CASES_PATH)
        self.request, self.options, self.context = default_setup()

    def test_rule_baseline_meets_the_current_regression_level(self) -> None:
        metrics = run_cases(
            self.cases,
            self.request,
            self.options,
            context=self.context,
        )

        self.assertEqual(metrics.total, 28)
        self.assertEqual(metrics.exact_matches, 28)
        self.assertGreaterEqual(metrics.field_accuracy, 0.95)
        self.assertEqual(
            metrics.clarification_matches,
            metrics.clarification_total,
        )
        self.assertEqual(metrics.sources, {"rules": 28})
        self.assertEqual(metrics.failures, [])

    def test_llm_only_cases_are_skipped_without_a_model(self) -> None:
        llm_only = sum(1 for case in self.cases if case.llm_only)

        metrics = run_cases(
            self.cases,
            self.request,
            self.options,
            context=self.context,
        )

        self.assertEqual(metrics.total, len(self.cases) - llm_only)

    def test_report_is_readable(self) -> None:
        metrics = run_cases(
            self.cases,
            self.request,
            self.options,
            context=self.context,
        )

        report = format_metrics("规则基线", metrics)

        self.assertIn("规则基线", report)
        self.assertIn("全对", report)
        self.assertIn("字段", report)

    @unittest.skipUnless(
        os.environ.get("RUN_LLM_EVAL") == "1",
        "设置 RUN_LLM_EVAL=1 后运行真实 DeepSeek 评测。",
    )
    def test_deepseek_evaluation(self) -> None:
        config = get_deepseek_config()
        if config is None:
            self.skipTest("未配置 DEEPSEEK_API_KEY。")

        metrics = run_cases(
            self.cases,
            self.request,
            self.options,
            deepseek=config,
            context=self.context,
        )

        self.assertGreaterEqual(metrics.exact_accuracy, 0.7)


if __name__ == "__main__":
    unittest.main()

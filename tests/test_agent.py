import io
import json
import unittest
from datetime import datetime
from unittest.mock import patch

from meet_halfway.agent import (
    AgentContext,
    ConversationTurn,
    PlanSummary,
    apply_intent,
    intent_from_mapping,
    parse_edit,
)
from meet_halfway.config import DeepSeekConfig
from meet_halfway.planning import PlanOptions
from meet_halfway.service import ComparisonRequest


def model_response(content: str | dict) -> io.BytesIO:
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    payload = {"choices": [{"message": {"content": content}}]}
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


class RuleAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = ComparisonRequest(
            city="上海",
            origin_a="起点 A",
            origin_b="起点 B",
            mode_a="transit",
            mode_b="driving",
            candidates=("商圈",),
            preferred="公园",
            max_one_way_seconds=40 * 60,
        )
        self.options = PlanOptions(
            meet_time=datetime(2026, 12, 12, 18, 30),
            budget_yuan=150,
            dining="火锅",
            activity="桌游",
        )

    def parse(self, instruction: str, *, config: DeepSeekConfig | None = None):
        return parse_edit(instruction, self.request, self.options, config)

    def test_parses_mode_budget_and_activity(self) -> None:
        intent = self.parse("B 改坐地铁，预算改成 200 元，吃完想玩桌游")

        self.assertEqual(intent.mode_b, "transit")
        self.assertEqual(intent.budget_yuan, 200)
        self.assertEqual(intent.activity, "桌游")
        self.assertEqual(intent.source, "rules")

    def test_parses_mode_a_limit_and_meeting_time(self) -> None:
        intent = self.parse("A 改开车，双方单程上限改成 30 分钟，改到 2026-12-19 19:00 见面")

        self.assertEqual(intent.mode_a, "driving")
        self.assertEqual(intent.max_one_way_minutes, 30)
        self.assertEqual(intent.meet_time, datetime(2026, 12, 19, 19, 0))

    def test_parses_extended_transport_modes(self) -> None:
        intent = self.parse("B 改骑行，A 改步行")

        self.assertEqual(intent.mode_b, "bicycling")
        self.assertEqual(intent.mode_a, "walking")

    def test_ignores_negated_preferences(self) -> None:
        intent = self.parse("不吃火锅了，想玩桌游")

        self.assertIsNone(intent.dining)
        self.assertEqual(intent.activity, "桌游")

    def test_returns_clarification_when_nothing_matches(self) -> None:
        intent = self.parse("今天天气不错")

        self.assertEqual(intent.changes(), {})
        self.assertIn("没有识别到", intent.clarification)

    def test_structured_edits_are_validated(self) -> None:
        intent = intent_from_mapping(
            {
                "mode_a": "driving",
                "budget_yuan": 180,
                "max_one_way_minutes": 35,
                "candidates": ["商圈", "公园"],
            }
        )

        self.assertEqual(intent.mode_a, "driving")
        self.assertEqual(intent.budget_yuan, 180)
        self.assertEqual(intent.max_one_way_minutes, 35)
        self.assertEqual(intent.candidates, ("商圈", "公园"))

        with self.assertRaisesRegex(ValueError, "不支持修改"):
            intent_from_mapping({"unknown": True})

        with self.assertRaisesRegex(ValueError, "否定值"):
            intent_from_mapping({"dining": "非火锅"})


class DeepSeekAgentTests(unittest.TestCase):
    request = ComparisonRequest(
        city="上海",
        origin_a="起点 A",
        origin_b="起点 B",
        mode_a="transit",
        mode_b="driving",
        candidates=("商圈",),
    )
    options = PlanOptions(meet_time=datetime(2026, 12, 12, 18, 30))
    config = DeepSeekConfig("sk-test", "https://api.deepseek.com", "deepseek-chat")

    def test_uses_the_model_json_reply(self) -> None:
        payload = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "mode_b": "transit",
                        "budget_yuan": 200,
                        "dining": "日料",
                    }, ensure_ascii=False),
                },
            }],
        }

        with patch(
            "meet_halfway.agent.urlopen",
            return_value=io.BytesIO(json.dumps(payload).encode("utf-8")),
        ):
            intent = parse_edit("让 B 坐地铁，吃日料", self.request, self.options, self.config)

        self.assertEqual(intent.source, "deepseek")
        self.assertEqual(intent.mode_b, "transit")
        self.assertEqual(intent.budget_yuan, 200)
        self.assertEqual(intent.dining, "日料")

    def test_falls_back_to_rules_when_the_model_fails(self) -> None:
        with patch("meet_halfway.agent.urlopen", side_effect=OSError("network down")):
            intent = parse_edit("B 改坐地铁", self.request, self.options, self.config)

        self.assertEqual(intent.source, "rules")
        self.assertEqual(intent.mode_b, "transit")
        self.assertIsNotNone(intent.fallback_reason)
        self.assertIn("网络或超时", intent.fallback_reason)

    def test_retries_invalid_json_and_reports_telemetry(self) -> None:
        responses = [
            model_response("not json"),
            model_response({"mode_b": "transit"}),
        ]

        with patch(
            "meet_halfway.agent.urlopen",
            side_effect=responses,
        ) as mocked:
            intent = parse_edit(
                "B 改坐地铁", self.request, self.options, self.config
            )

        self.assertEqual(intent.source, "deepseek")
        self.assertEqual(intent.mode_b, "transit")
        self.assertEqual(intent.attempts, 2)
        self.assertIsNone(intent.fallback_reason)
        self.assertEqual(mocked.call_count, 2)

    def test_invalid_output_falls_back_with_a_reason(self) -> None:
        responses = [
            model_response("not json"),
            model_response({"unexpected": True}),
        ]

        with patch("meet_halfway.agent.urlopen", side_effect=responses):
            intent = parse_edit(
                "B 改坐地铁", self.request, self.options, self.config
            )

        self.assertEqual(intent.source, "rules")
        self.assertEqual(intent.mode_b, "transit")
        self.assertIsNotNone(intent.fallback_reason)
        self.assertIn("模型输出不合法", intent.fallback_reason)

    def test_sends_plan_context_history_and_current_time(self) -> None:
        context = AgentContext(
            plans=(
                PlanSummary(
                    "plan-1",
                    "商圈",
                    "餐厅甲",
                    "活动甲",
                    "ok",
                    1800,
                    2100,
                    2100,
                    300,
                    135.0,
                ),
            ),
            selected_plan_id="plan-1",
            recent_turns=(
                ConversationTurn("预算改成 200", {"budget_yuan": 200}),
            ),
            pending_clarification="还想改什么？",
            current_time=datetime(2026, 12, 8, 10, 0),
        )

        with patch(
            "meet_halfway.agent.urlopen",
            return_value=model_response({"mode_b": "transit"}),
        ) as mocked:
            parse_edit(
                "B 改坐地铁",
                self.request,
                self.options,
                self.config,
                context=context,
            )

        request = mocked.call_args.args[0]
        body = json.loads(request.data.decode("utf-8"))
        user_content = json.loads(body["messages"][1]["content"])
        conditions = user_content["当前条件"]
        self.assertEqual(conditions["当前时间"], "2026-12-08 10:00")
        self.assertEqual(conditions["当前方案"][0]["plan_id"], "plan-1")
        self.assertEqual(conditions["已选方案"], "plan-1")
        self.assertEqual(conditions["最近对话"][0]["用户"], "预算改成 200")
        self.assertEqual(conditions["待回答的澄清"], "还想改什么？")

    def test_accepts_an_answer_without_changing_conditions(self) -> None:
        with patch(
            "meet_halfway.agent.urlopen",
            return_value=model_response({"answer": "第一家总时间更长。"}),
        ):
            intent = parse_edit(
                "第一家为什么更慢？",
                self.request,
                self.options,
                self.config,
            )

        self.assertEqual(intent.changes(), {})
        self.assertEqual(intent.answer, "第一家总时间更长。")
        self.assertIsNone(intent.clarification)
        self.assertEqual(intent.source, "deepseek")


class ApplyIntentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = ComparisonRequest(
            city="上海",
            origin_a="起点 A",
            origin_b="起点 B",
            mode_a="transit",
            mode_b="driving",
            candidates=("商圈",),
            preferred="公园",
            max_one_way_seconds=40 * 60,
        )
        self.options = PlanOptions(
            meet_time=datetime(2026, 12, 12, 18, 30),
            budget_yuan=150,
        )

    def test_applies_changes_and_reports_them(self) -> None:
        intent = intent_from_mapping(
            {"mode_b": "transit", "budget_yuan": 200, "meet_time": "2026-12-19 19:00"}
        )

        request, options, changes = apply_intent(self.request, self.options, intent)

        self.assertEqual(request.mode_b, "transit")
        self.assertEqual(options.budget_yuan, 200)
        self.assertEqual(options.meet_time, datetime(2026, 12, 19, 19, 0))
        self.assertEqual(changes["mode_b"], "transit")
        self.assertEqual(changes["budget_yuan"], 200)
        self.assertEqual(changes["meet_time"], "2026-12-19 19:00")

    def test_fixed_mode_clears_candidates(self) -> None:
        intent = intent_from_mapping({"fixed": True})

        request, options, changes = apply_intent(self.request, self.options, intent)

        self.assertTrue(options.fixed)
        self.assertEqual(request.candidates, ())
        self.assertEqual(changes["candidates"], [])

    def test_fixed_mode_requires_a_preferred_place(self) -> None:
        intent = intent_from_mapping({"fixed": True})
        request = ComparisonRequest(
            city="上海",
            origin_a="起点 A",
            origin_b="起点 B",
            mode_a="transit",
            mode_b="driving",
            candidates=("商圈",),
        )

        with self.assertRaisesRegex(ValueError, "自选地点"):
            apply_intent(request, self.options, intent)


if __name__ == "__main__":
    unittest.main()

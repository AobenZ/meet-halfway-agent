import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from meet_halfway.cli import main


class ComparisonCliTest(unittest.TestCase):
    def test_over_limit_proposed_place_remains_in_results(self) -> None:
        locations = {
            "起点 A": "121.100000,31.100000",
            "起点 B": "121.200000,31.200000",
            "商圈": "121.300000,31.300000",
            "公园": "121.400000,31.400000",
        }
        durations = {
            (locations["起点 A"], locations["商圈"]): 1980,
            (locations["起点 B"], locations["商圈"]): 2100,
            (locations["起点 A"], locations["公园"]): 1680,
            (locations["起点 B"], locations["公园"]): 2580,
        }

        def map_response(url, *, timeout):
            request = urlsplit(url)
            params = parse_qs(request.query)
            if request.path == "/v3/geocode/geo":
                name = params["address"][0]
                if name in locations:
                    payload = {"status": "1", "count": "1", "geocodes": [{
                        "province": "上海市", "city": [], "citycode": "021",
                        "location": locations[name], "formatted_address": name, "level": "兴趣点",
                    }]}
                else:
                    payload = {"status": "1", "count": "0", "geocodes": []}
            else:
                origin, destination = params["origin"][0], params["destination"][0]
                field = "transits" if origin == locations["起点 A"] else "paths"
                duration = durations[(origin, destination)]
                payload = {"status": "1", "count": "1", "route": {
                    field: [{"cost": {"duration": str(duration)}}],
                }}
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

        args = [
            "--city", "上海", "--origin-a", "起点 A", "--mode-a", "transit",
            "--origin-b", "起点 B", "--mode-b", "driving", "--candidate", "商圈",
            "--candidate", "未找到的地方", "--preferred", "公园",
            "--max-one-way-minutes", "40", "--json",
        ]
        output = io.StringIO()
        with (
            patch.dict(os.environ, {"AMAP_WEB_KEY": "fixture-only"}),
            patch("meet_halfway.amap.urlopen", side_effect=map_response),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(main(args), 0)

        report = json.loads(output.getvalue())
        ranked, proposed = report["comparisons"]
        self.assertEqual(ranked["candidate"]["place"]["name"], "商圈")
        self.assertEqual(ranked["longest_seconds"], 2100)
        self.assertEqual(ranked["total_seconds"], 4080)
        self.assertTrue(proposed["candidate"]["proposed"])
        self.assertEqual(proposed["status"], "over_limit")
        self.assertEqual(proposed["over_limit_b_seconds"], 180)
        self.assertEqual(report["unresolved"][0]["name"], "未找到的地方")

    def test_required_key_is_reported_without_a_network_call(self) -> None:
        output = io.StringIO()
        args = [
            "--city", "上海", "--origin-a", "起点 A", "--mode-a", "transit",
            "--origin-b", "起点 B", "--mode-b", "driving", "--preferred", "公园",
        ]
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("meet_halfway.config.load_env", return_value={}),
            patch("meet_halfway.amap.urlopen") as request,
            contextlib.redirect_stderr(output),
        ):
            self.assertEqual(main(args), 1)
            request.assert_not_called()
        self.assertIn("AMAP_WEB_KEY", output.getvalue())


class PlanningCliTest(unittest.TestCase):
    locations = {
        "起点 A": "121.100000,31.100000",
        "起点 B": "121.200000,31.200000",
        "商圈": "121.300000,31.300000",
    }
    restaurant_location = "121.310000,31.310000"
    activity_location = "121.320000,31.320000"

    def run_plan(self, *, json_output):
        calls = []

        def map_response(url, *, timeout):
            request = urlsplit(url)
            params = parse_qs(request.query)
            calls.append((request.path, params))
            if request.path == "/v3/geocode/geo":
                name = params["address"][0]
                if name in self.locations:
                    payload = {"status": "1", "count": "1", "geocodes": [{
                        "province": "上海市", "city": [], "citycode": "021",
                        "location": self.locations[name], "formatted_address": name,
                        "level": "兴趣点",
                    }]}
                else:
                    payload = {"status": "1", "count": "0", "geocodes": []}
            elif request.path == "/v5/place/around":
                if params["types"][0] == "050000":
                    payload = {"status": "1", "count": "1", "pois": [{
                        "id": "B0REST", "name": "火锅店", "location": self.restaurant_location,
                        "address": "餐厅地址",
                        "business": {
                            "rating": "4.6", "cost": "90.00",
                            "opentime_week": "周一至周日 10:00-22:00",
                        },
                    }]}
                else:
                    payload = {"status": "1", "count": "1", "pois": [{
                        "id": "B0ACT", "name": "桌游店", "location": self.activity_location,
                        "address": "活动地址",
                        "business": {
                            "rating": "4.4", "cost": "45.00",
                            "opentime_week": "周一至周日 10:00-22:00",
                        },
                    }]}
            elif request.path == "/v5/direction/walking":
                payload = {"status": "1", "count": "1", "route": {
                    "paths": [{"cost": {"duration": "420"}}],
                }}
            else:
                destination = params["destination"][0]
                if destination == self.restaurant_location:
                    duration = 2040 if params["origin"][0] == self.locations["起点 A"] else 2220
                else:
                    duration = 1800
                field = "transits" if request.path.endswith("integrated") else "paths"
                payload = {"status": "1", "count": "1", "route": {
                    field: [{"cost": {"duration": str(duration)}}],
                }}
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

        args = [
            "--city", "上海", "--origin-a", "起点 A", "--mode-a", "transit",
            "--origin-b", "起点 B", "--mode-b", "driving", "--candidate", "商圈",
            "--meet-time", "2026-12-07 18:30", "--budget", "150",
            "--dining", "火锅", "--activity", "桌游",
        ]
        if json_output:
            args.append("--json")
        output = io.StringIO()
        with (
            patch.dict(os.environ, {"AMAP_WEB_KEY": "fixture-only"}),
            patch("meet_halfway.amap.urlopen", side_effect=map_response),
            contextlib.redirect_stdout(output),
        ):
            code = main(args)
        return code, output.getvalue(), calls

    def test_json_plan_contains_verified_restaurant_and_activity(self) -> None:
        code, output, calls = self.run_plan(json_output=True)

        self.assertEqual(code, 0)
        report = json.loads(output)
        plan = report["plans"][0]
        self.assertEqual(plan["status"], "ok")
        self.assertEqual(plan["restaurant"]["name"], "火锅店")
        self.assertEqual(plan["activity"]["name"], "桌游店")
        self.assertEqual(plan["dining_start"], "2026-12-07T18:30:00")
        self.assertEqual(plan["dining_end"], "2026-12-07T19:40:00")
        self.assertEqual(plan["activity_start"], "2026-12-07T19:47:00")
        self.assertEqual(plan["total_cost_yuan"], 135.0)
        self.assertEqual(plan["longest_seconds"], 2220)
        self.assertEqual(report["comparison"]["comparisons"][0]["status"], "eligible")

        poi_calls = [params for path, params in calls if path == "/v5/place/around"]
        self.assertEqual(poi_calls[0]["keywords"], ["火锅"])
        self.assertEqual(poi_calls[1]["keywords"], ["桌游"])
        self.assertEqual(poi_calls[1]["location"], [self.restaurant_location])

    def test_text_output_renders_the_plan_card(self) -> None:
        code, output, _ = self.run_plan(json_output=False)

        self.assertEqual(code, 0)
        self.assertIn("方案 1 · 商圈 · 符合当前条件", output)
        self.assertIn("18:30–19:40  在火锅店用餐", output)
        self.assertIn("19:40–19:47  步行到桌游店", output)
        self.assertIn("19:47–21:17  在桌游店活动", output)
        self.assertIn("预计人均 135 元", output)

    def test_planning_flags_require_a_meeting_time(self) -> None:
        args = [
            "--city", "上海", "--origin-a", "起点 A", "--mode-a", "transit",
            "--origin-b", "起点 B", "--mode-b", "driving", "--preferred", "商圈",
            "--budget", "150",
        ]
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(args)

        self.assertEqual(raised.exception.code, 2)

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
            patch("meet_halfway.amap.urlopen") as request,
            contextlib.redirect_stderr(output),
        ):
            self.assertEqual(main(args), 1)
            request.assert_not_called()
        self.assertIn("AMAP_WEB_KEY", output.getvalue())

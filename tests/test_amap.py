import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from meet_halfway.amap import AmapClient, PlaceResolutionError
from meet_halfway.models import Place


class AmapClientTests(unittest.TestCase):
    api_key = "unit-test+fake/key"

    def setUp(self) -> None:
        url_patcher = patch("meet_halfway.amap.urlopen")
        self.url_open = url_patcher.start()
        self.addCleanup(url_patcher.stop)
        self.client = AmapClient(self.api_key, timeout=2)
        self.origin = Place("上海科技馆", "上海市浦东新区世纪大道2000号", 121.54153, 31.221045, "021")
        self.destination = Place("人民广场", "上海市黄浦区人民广场", 121.4756, 31.2321, "021")

    def respond(self, payload: dict) -> None:
        self.url_open.return_value = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def assert_last_request(self, path: str, **query: str) -> None:
        request = self.url_open.call_args
        url = urlsplit(request.args[0])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "restapi.amap.com", path))
        expected_query = {"key": self.api_key, "output": "json", **query}
        self.assertEqual(parse_qs(url.query), {key: [value] for key, value in expected_query.items()})
        self.assertEqual(request.kwargs, {"timeout": 2})

    def test_resolves_municipal_city_from_province_when_city_is_empty(self) -> None:
        self.respond({
            "status": "1",
            "count": "1",
            "geocodes": [{
                "formatted_address": "上海市浦东新区世纪大道2000号",
                "province": "上海市",
                "city": [],
                "citycode": "021",
                "adcode": "310115",
                "location": "121.541530,31.221045",
                "level": "兴趣点",
            }],
        })

        self.assertEqual(self.client.resolve_place("上海科技馆", "上海"), self.origin)
        self.assert_last_request("/v3/geocode/geo", address="上海科技馆", city="上海")

    def test_sends_v5_transit_and_driving_parameters_and_reads_duration(self) -> None:
        coordinates = {
            "origin": "121.541530,31.221045",
            "destination": "121.475600,31.232100",
            "show_fields": "cost",
        }
        self.respond({
            "status": "1",
            "route": {"transits": [
                {"cost": {"duration": "1800"}},
                {"cost": {"duration": 1440}},
                {"duration": "60"},
            ]},
        })

        transit = self.client.route(self.origin, self.destination, "transit")

        self.assertEqual((transit.status, transit.duration_seconds), ("ok", 1440))
        self.assert_last_request("/v5/direction/transit/integrated", **coordinates, city1="021", city2="021")

        self.respond({"status": "1", "route": {"paths": [{"cost": {"duration": "1320"}}]}})

        driving = self.client.route(self.origin, self.destination, "driving")

        self.assertEqual((driving.status, driving.duration_seconds), ("ok", 1320))
        self.assert_last_request("/v5/direction/driving", **coordinates)

    def test_reports_zero_when_traveler_is_already_at_meeting_point(self) -> None:
        result = self.client.route(self.origin, self.origin, "transit")

        self.assertEqual((result.status, result.duration_seconds), ("ok", 0))
        self.url_open.assert_not_called()

    def test_rejects_ambiguous_addresses(self) -> None:
        self.respond({"status": "1", "count": "2", "geocodes": [
            {"city": "上海市", "level": "兴趣点", "location": "121.541530,31.221045"},
            {"city": "上海市", "level": "兴趣点", "location": "121.475600,31.232100"},
        ]})

        with self.assertRaisesRegex(PlaceResolutionError, "多个地点"):
            self.client.resolve_place("同名地点", "上海")

    def test_returns_no_route_for_empty_success_and_provider_no_route_code(self) -> None:
        for payload in (
            {"status": "1", "count": "0", "route": {"transits": []}},
            {"status": "1", "count": "0", "route": []},
            {"status": "0", "infocode": "20803"},
        ):
            with self.subTest(payload=payload):
                self.respond(payload)

                result = self.client.route(self.origin, self.destination, "transit")

                self.assertEqual(result.status, "no_route")
                self.assertIsNone(result.duration_seconds)

    def test_reports_key_errors_limits_and_missing_duration_as_upstream_errors(self) -> None:
        cases = [
            ({"status": "0", "infocode": "10001", "info": self.api_key}, "鉴权失败"),
            ({"status": "0", "infocode": "10003", "info": self.api_key}, "限额"),
            ({"status": "1", "count": "1", "route": {"paths": [{"cost": {}}]}}, "有效耗时"),
        ]
        for payload, expected_message in cases:
            with self.subTest(payload=payload):
                self.respond(payload)

                result = self.client.route(self.origin, self.destination, "driving")

                self.assertEqual(result.status, "upstream_error")
                self.assertIsNone(result.duration_seconds)
                self.assertIn(expected_message, result.message)
                self.assertNotIn(self.api_key, result.message)

    def test_sanitizes_timeout_http_error_and_invalid_json(self) -> None:
        private_url = f"https://restapi.amap.com/v5/direction/driving?key={self.api_key}"
        cases = [
            (TimeoutError(private_url), "超时"),
            (HTTPError(private_url, 429, private_url, None, io.BytesIO()), "429"),
            (None, "JSON"),
        ]
        for error, expected_message in cases:
            with self.subTest(expected_message=expected_message):
                self.url_open.side_effect = error
                self.url_open.return_value = io.BytesIO(private_url.encode("utf-8"))

                result = self.client.route(self.origin, self.destination, "driving")

                self.assertEqual(result.status, "upstream_error")
                self.assertIsNone(result.duration_seconds)
                self.assertIn(expected_message, result.message)
                self.assertNotIn(self.api_key, result.message)

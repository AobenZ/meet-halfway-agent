import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from meet_halfway.amap import AmapClient, AmapServiceError, PlaceResolutionError
from meet_halfway.models import Place


class ImageResponse(io.BytesIO):
    class Headers:
        @staticmethod
        def get_content_type() -> str:
            return "image/png"

    headers = Headers()


class JsonResponse(io.BytesIO):
    class Headers:
        @staticmethod
        def get_content_type() -> str:
            return "application/json"

    headers = Headers()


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

    def test_searches_venues_and_parses_business_fields(self) -> None:
        self.respond({
            "status": "1",
            "count": "2",
            "pois": [
                {
                    "id": "B0FF1",
                    "name": "餐厅甲",
                    "location": "121.541530,31.221045",
                    "address": "世纪大道1号",
                    "business": {
                        "rating": "4.5",
                        "cost": "90.00",
                        "opentime_week": "周一至周日 10:00-22:00",
                    },
                },
                {
                    "id": "B0FF2",
                    "name": "餐厅乙",
                    "location": "121.55,31.22",
                    "address": [],
                    "biz_ext": {"rating": "4.2", "cost": "70.50"},
                    "business": {"opentime_today": "09:00-21:00"},
                },
            ],
        })

        venues = self.client.search_places(self.origin, kind="restaurant", keywords="火锅")

        self.assertEqual(len(venues), 2)
        self.assertEqual(venues[0].poi_id, "B0FF1")
        self.assertEqual(venues[0].name, "餐厅甲")
        self.assertEqual(venues[0].address, "世纪大道1号")
        self.assertEqual(venues[0].cost_yuan, 90.0)
        self.assertEqual(venues[0].rating, 4.5)
        self.assertEqual(venues[0].open_hours, "周一至周日 10:00-22:00")
        self.assertEqual(venues[0].kind, "restaurant")
        self.assertEqual(venues[1].address, "餐厅乙")
        self.assertEqual(venues[1].cost_yuan, 70.5)
        self.assertEqual(venues[1].rating, 4.2)
        self.assertEqual(venues[1].open_hours, "09:00-21:00")
        self.assert_last_request(
            "/v5/place/around",
            location="121.541530,31.221045",
            radius="1000",
            types="050000",
            show_fields="business",
            page_size="8",
            sortrule="distance",
            keywords="火锅",
        )

    def test_searches_activity_types_and_returns_empty_without_results(self) -> None:
        self.respond({"status": "1", "count": "0", "pois": []})

        self.assertEqual(
            self.client.search_places(self.origin, kind="activity", radius=1500),
            [],
        )
        self.assert_last_request(
            "/v5/place/around",
            location="121.541530,31.221045",
            radius="1500",
            types="080000|110000|140000",
            show_fields="business",
            page_size="8",
            sortrule="distance",
        )

    def test_skips_pois_without_valid_coordinates(self) -> None:
        self.respond({
            "status": "1",
            "count": "3",
            "pois": [
                {"name": "缺少坐标", "location": ""},
                {"name": "坐标异常", "location": "999,999"},
                {"name": "有效", "location": "121.5,31.2", "biz_ext": {"cost": "50"}},
            ],
        })

        venues = self.client.search_places(self.origin, kind="restaurant")

        self.assertEqual([venue.name for venue in venues], ["有效"])
        self.assertEqual(venues[0].cost_yuan, 50.0)

    def test_venue_search_reports_service_errors_without_leaking_the_key(self) -> None:
        self.respond({"status": "0", "infocode": "10001", "info": self.api_key})

        with self.assertRaises(AmapServiceError) as raised:
            self.client.search_places(self.origin, kind="restaurant")

        self.assertIn("鉴权失败", str(raised.exception))
        self.assertNotIn(self.api_key, str(raised.exception))

    def test_requests_walking_route_and_reads_duration(self) -> None:
        self.respond({"status": "1", "count": "1", "route": {"paths": [{"duration": "420"}]}})

        result = self.client.walk(self.origin, self.destination)

        self.assertEqual((result.status, result.duration_seconds), ("ok", 420))
        self.assert_last_request(
            "/v5/direction/walking",
            origin="121.541530,31.221045",
            destination="121.475600,31.232100",
            show_fields="cost",
        )

    def test_walking_is_free_at_the_same_place_and_no_route_for_empty_paths(self) -> None:
        self.assertEqual(self.client.walk(self.origin, self.origin).duration_seconds, 0)
        self.url_open.assert_not_called()

        self.respond({"status": "1", "count": "0", "route": {"paths": []}})

        self.assertEqual(self.client.walk(self.origin, self.destination).status, "no_route")

    def test_suggests_places_and_skips_tips_without_coordinates(self) -> None:
        self.respond({
            "status": "1",
            "count": "2",
            "tips": [
                {
                    "id": "B0FF1",
                    "name": "上海科技馆",
                    "district": "上海市浦东新区",
                    "address": "世纪大道2000号",
                    "location": "121.541530,31.221045",
                    "typecode": "110000",
                },
                {
                    "id": [],
                    "name": "公交线路",
                    "district": [],
                    "address": [],
                    "location": [],
                    "typecode": [],
                },
            ],
        })

        suggestions = self.client.suggest_places("上海科技馆", "上海")

        self.assertEqual(len(suggestions), 1)
        suggestion = suggestions[0]
        self.assertEqual(suggestion.name, "上海科技馆")
        self.assertEqual(suggestion.district, "上海市浦东新区")
        self.assertEqual((suggestion.longitude, suggestion.latitude), (121.54153, 31.221045))
        self.assert_last_request(
            "/v3/assistant/inputtips",
            keywords="上海科技馆",
            city="上海",
            citylimit="true",
            datatype="poi",
        )

    def test_reverse_geocodes_coordinates_to_a_city(self) -> None:
        self.respond({
            "status": "1",
            "regeocode": {
                "addressComponent": {
                    "province": "上海市",
                    "city": [],
                    "adcode": "310101",
                    "citycode": "021",
                },
            },
        })

        info = self.client.reverse_geocode(121.4756, 31.2321)

        self.assertEqual(info.city, "上海")
        self.assertEqual(info.province, "上海市")
        self.assertEqual(info.citycode, "021")
        self.assert_last_request(
            "/v3/geocode/regeo",
            location="121.475600,31.232100",
            extensions="base",
        )

    def test_ip_location_returns_a_city(self) -> None:
        self.respond({
            "status": "1",
            "province": "北京市",
            "city": "北京市",
            "adcode": "110000",
            "citycode": "010",
        })

        info = self.client.ip_city()

        self.assertEqual(info.city, "北京")
        self.assertEqual(info.province, "北京市")
        self.assert_last_request("/v3/ip")

    def test_builds_static_map_request_and_returns_image_bytes(self) -> None:
        self.url_open.return_value = ImageResponse(b"\x89PNG\r\n\x1a\n")
        markers = "mid,0x2F6FB0,A:121.541530,31.221045"

        image = self.client.static_map(markers, size="600*400")

        self.assertEqual(image, b"\x89PNG\r\n\x1a\n")
        request = self.url_open.call_args
        url = urlsplit(request.args[0])
        self.assertEqual(url.path, "/v3/staticmap")
        params = parse_qs(url.query)
        self.assertEqual(params["markers"], [markers])
        self.assertEqual(params["size"], ["600*400"])
        self.assertEqual(params["scale"], ["2"])
        self.assertEqual(params["key"], [self.api_key])
        self.assertEqual(request.kwargs, {"timeout": 2})

    def test_static_map_surfaces_provider_errors(self) -> None:
        payload = {"status": "0", "infocode": "10001", "info": self.api_key}
        self.url_open.return_value = JsonResponse(
            json.dumps(payload).encode("utf-8")
        )

        with self.assertRaisesRegex(AmapServiceError, "鉴权失败"):
            self.client.static_map("mid,0x2F6FB0,A:121.5,31.2")

    def test_routes_extended_transport_modes(self) -> None:
        coordinates = {
            "origin": "121.541530,31.221045",
            "destination": "121.475600,31.232100",
            "show_fields": "cost",
        }
        self.respond({"status": "1", "route": {"paths": [{"duration": "600", "distance": "800"}]}})

        walking = self.client.route(self.origin, self.destination, "walking")

        self.assertEqual(
            (walking.status, walking.duration_seconds, walking.distance_meters),
            ("ok", 600, 800),
        )
        self.assert_last_request("/v5/direction/walking", **coordinates)

        self.respond({"status": "1", "route": {"paths": [{"cost": {"duration": "420"}, "distance": "1200"}]}})

        bicycling = self.client.route(self.origin, self.destination, "bicycling")

        self.assertEqual(
            (bicycling.status, bicycling.duration_seconds, bicycling.distance_meters),
            ("ok", 420, 1200),
        )
        self.assert_last_request("/v5/direction/bicycling", **coordinates)

        self.respond({"status": "1", "route": {"paths": [{"cost": {"duration": "900"}, "distance": "5000"}]}})

        taxi = self.client.route(self.origin, self.destination, "taxi")

        self.assertEqual(
            (taxi.status, taxi.duration_seconds, taxi.distance_meters),
            ("ok", 900, 5000),
        )
        self.assert_last_request("/v5/direction/driving", **coordinates)

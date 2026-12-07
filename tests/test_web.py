import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from meet_halfway.amap import PlaceResolutionError
from meet_halfway.models import (
    Place,
    PlaceSuggestion,
    RouteEstimate,
    TravelMode,
    Venue,
    VenueKind,
)
from meet_halfway.web import create_app


class FakeMaps:
    def __init__(
        self,
        *,
        restaurant_cost: float | None = 90,
        activity_cost: float | None = 45,
        hours: str | None = "周一至周日 10:00-22:00",
        no_route: bool = False,
    ) -> None:
        self.restaurant_cost = restaurant_cost
        self.activity_cost = activity_cost
        self.hours = hours
        self.no_route = no_route
        self.places = {
            "起点 A": Place("起点 A", "地址 A", 121.10, 31.10, "021"),
            "起点 B": Place("起点 B", "地址 B", 121.20, 31.20, "021"),
            "商圈": Place("商圈", "商圈地址", 121.15, 31.15, "021"),
            "公园": Place("公园", "公园地址", 121.16, 31.16, "021"),
        }

    def resolve_place(self, address: str, city: str) -> Place:
        place = self.places.get(address)
        if place is None:
            raise PlaceResolutionError("未找到地点。")
        return place

    def suggest_places(
        self, query: str, city: str, *, limit: int = 8
    ) -> list[PlaceSuggestion]:
        return [
            PlaceSuggestion(
                "poi-1", f"{query} 推荐", "上海市", "地址一", 121.10, 31.10, "050000"
            ),
            PlaceSuggestion(
                "poi-2", f"{query} 备选", "上海市", "地址二", 121.20, 31.20, "050000"
            ),
        ][:limit]

    def route(
        self, origin: Place, destination: Place, mode: TravelMode
    ) -> RouteEstimate:
        if self.no_route and mode == "driving":
            return RouteEstimate("no_route", message="没有驾车路线。")
        base = 1800 if mode == "transit" else 1500
        distance = abs(origin.longitude - destination.longitude) + abs(
            origin.latitude - destination.latitude
        )
        route_distance = 4000 if mode == "transit" else 5000
        return RouteEstimate(
            "ok",
            base + int(distance * 1000),
            distance_meters=route_distance,
        )

    def walk(self, origin: Place, destination: Place) -> RouteEstimate:
        return RouteEstimate("ok", 300)

    def search_places(
        self,
        center: Place,
        *,
        kind: VenueKind,
        keywords: str | None = None,
        radius: int = 1000,
        limit: int = 8,
    ) -> list[Venue]:
        cost = self.restaurant_cost if kind == "restaurant" else self.activity_cost
        name = "测试餐厅" if kind == "restaurant" else "测试活动"
        offset = 0.001 if kind == "restaurant" else 0.002
        return [
            Venue(
                f"{kind}-1",
                name,
                center.address,
                center.longitude + offset,
                center.latitude + offset,
                "021",
                kind,
                cost,
                4.5,
                self.hours,
            )
        ]


class WebApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.maps = FakeMaps()
        self.app = create_app(
            maps_factory=lambda: self.maps,
            deepseek_factory=lambda: None,
        )
        self.client = TestClient(self.app)

    def payload(self, **overrides):
        data = {
            "city": "上海",
            "origin_a": "起点 A",
            "mode_a": "transit",
            "origin_b": "起点 B",
            "mode_b": "driving",
            "candidates": ["商圈"],
            "meet_time": "2026-12-07T18:30:00",
            "budget_yuan": 150,
            "dining": "火锅",
            "activity": "桌游",
        }
        data.update(overrides)
        return data

    def create(self, client: TestClient | None = None, **overrides):
        client = client or self.client
        response = client.post("/api/plans", json=self.payload(**overrides))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_creates_a_plan_card(self) -> None:
        data = self.create()

        self.assertEqual(data["version"], 1)
        self.assertEqual(data["request"]["mode_b"], "driving")
        self.assertTrue(data["plans"])
        plan = data["plans"][0]
        self.assertEqual(plan["status"], "ok")
        self.assertTrue(plan["plan_id"].startswith("plan-"))
        self.assertEqual(plan["restaurant"]["name"], "测试餐厅")
        self.assertEqual(plan["activity"]["name"], "测试活动")
        self.assertEqual(plan["dining_start"], "2026-12-07T18:30:00")
        self.assertEqual(plan["activity_start"], "2026-12-07T19:45:00")
        self.assertEqual(plan["total_cost_yuan"], 135)
        self.assertEqual(data["comparison"]["comparisons"][0]["status"], "eligible")
        self.assertGreaterEqual(data["query_stats"]["route"]["misses"], 4)

    def test_edit_reuses_cached_routes_and_bumps_version(self) -> None:
        created = self.create()
        response = self.client.post(
            f"/api/plans/{created['session_id']}/edits",
            json={"version": 1, "instruction": "B 改坐地铁"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["version"], 2)
        self.assertEqual(data["request"]["mode_b"], "transit")
        self.assertEqual(data["applied_changes"], {"mode_b": "transit"})
        self.assertEqual(data["agent_source"], "rules")
        stats = data["query_stats"]
        self.assertGreaterEqual(stats["route"]["hits"], 2)
        self.assertGreaterEqual(stats["route"]["misses"], 1)
        self.assertGreaterEqual(stats["walk"]["hits"], 1)
        self.assertGreaterEqual(stats["place_search"]["hits"], 1)
        self.assertEqual(stats["resolve_place"]["misses"], 0)

        fetched = self.client.get(f"/api/plans/{created['session_id']}").json()
        self.assertEqual(fetched["version"], 2)
        self.assertEqual(fetched["request"]["mode_b"], "transit")

    def test_structured_edit_and_stale_version(self) -> None:
        created = self.create()
        edit_url = f"/api/plans/{created['session_id']}/edits"

        response = self.client.post(
            edit_url,
            json={"version": 1, "changes": {"budget_yuan": 200}},
        )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["version"], 2)
        self.assertEqual(data["applied_changes"], {"budget_yuan": 200})
        self.assertEqual(data["agent_source"], "structured")

        stale = self.client.post(
            edit_url,
            json={"version": 1, "instruction": "A 改开车"},
        )

        self.assertEqual(stale.status_code, 409)
        self.assertIn("版本", stale.json()["detail"])

    def test_edit_without_changes_returns_clarification(self) -> None:
        created = self.create()
        response = self.client.post(
            f"/api/plans/{created['session_id']}/edits",
            json={"version": 1, "instruction": "今天天气不错"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["applied_changes"], {})
        self.assertIn("没有识别到", data["clarification"])

    def test_selects_a_plan_and_requires_confirmation_for_pending(self) -> None:
        created = self.create()
        plan_id = created["plans"][0]["plan_id"]
        selection_url = f"/api/plans/{created['session_id']}/selection"

        response = self.client.post(
            selection_url,
            json={"version": 1, "plan_id": plan_id},
        )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["selected_plan_id"], plan_id)
        self.assertEqual(data["selected_plan"]["plan_id"], plan_id)

        missing = self.client.post(
            selection_url,
            json={"version": 1, "plan_id": "plan-missing"},
        )
        self.assertEqual(missing.status_code, 404)

        maps = FakeMaps(restaurant_cost=None, hours=None)
        app = create_app(maps_factory=lambda: maps, deepseek_factory=lambda: None)
        client = TestClient(app)
        pending = self.create(client)
        pending_plan = pending["plans"][0]
        self.assertEqual(pending_plan["status"], "pending")
        pending_url = f"/api/plans/{pending['session_id']}/selection"

        without_confirmation = client.post(
            pending_url,
            json={"version": 1, "plan_id": pending_plan["plan_id"]},
        )
        self.assertEqual(without_confirmation.status_code, 409)
        self.assertIn("待确认", without_confirmation.json()["detail"])

        confirmed = client.post(
            pending_url,
            json={
                "version": 1,
                "plan_id": pending_plan["plan_id"],
                "confirm_pending": True,
            },
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)

    def test_rejects_selection_of_a_route_error_plan(self) -> None:
        maps = FakeMaps(no_route=True)
        app = create_app(maps_factory=lambda: maps, deepseek_factory=lambda: None)
        client = TestClient(app)
        created = self.create(client, preferred="公园")
        plan = created["plans"][0]
        self.assertEqual(plan["status"], "no_route")

        response = client.post(
            f"/api/plans/{created['session_id']}/selection",
            json={"version": 1, "plan_id": plan["plan_id"], "confirm_pending": True},
        )

        self.assertEqual(response.status_code, 400)

    def test_recommendations_endpoint_returns_shop_distances(self) -> None:
        response = self.client.post(
            "/api/recommendations",
            json={
                "city": "上海",
                "origin_a": "起点 A",
                "mode_a": "transit",
                "origin_b": "起点 B",
                "mode_b": "driving",
                "dining": "火锅",
                "max_shops": 5,
                "radius_meters": 2000,
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(len(data["search_centers"]), 5)
        self.assertTrue(data["shops"])
        shop = data["shops"][0]
        self.assertEqual(shop["venue"]["name"], "测试餐厅")
        self.assertEqual(shop["status"], "eligible")
        self.assertEqual(shop["route_a"]["distance_meters"], 4000)
        self.assertEqual(shop["route_b"]["distance_meters"], 5000)
        self.assertIsNotNone(shop["difference_seconds"])
        self.assertGreater(shop["straight_line_a_meters"], 0)
        self.assertGreater(shop["straight_line_b_meters"], 0)

    def test_place_suggestions_endpoint(self) -> None:
        response = self.client.get(
            "/api/places/suggest",
            params={"city": "上海", "query": "人民广场"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        suggestions = response.json()["suggestions"]
        self.assertEqual(len(suggestions), 2)
        self.assertEqual(suggestions[0]["name"], "人民广场 推荐")
        self.assertEqual(suggestions[0]["district"], "上海市")
        self.assertEqual(suggestions[0]["longitude"], 121.10)

    def test_accepts_extended_transport_modes(self) -> None:
        response = self.client.post(
            "/api/recommendations",
            json={
                "city": "上海",
                "origin_a": "起点 A",
                "mode_a": "walking",
                "origin_b": "起点 B",
                "mode_b": "bicycling",
                "max_shops": 5,
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["traveler_a"]["mode"], "walking")
        self.assertEqual(data["traveler_b"]["mode"], "bicycling")
        self.assertTrue(data["shops"])

    def test_serves_the_page_health_and_place_resolution(self) -> None:
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("会合点", page.text)
        self.assertIn("推荐餐厅", page.text)
        self.assertIn("A 的位置", page.text)
        self.assertIn("输入后会从地图联想地点", page.text)
        self.assertIn("骑行", page.text)
        self.assertNotIn("生成方案", page.text)

        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})

        resolved = self.client.post(
            "/api/places/resolve",
            json={"city": "上海", "query": "商圈"},
        )
        self.assertEqual(resolved.status_code, 200)
        self.assertEqual(resolved.json()["candidates"][0]["name"], "商圈")

        missing = self.client.post(
            "/api/places/resolve",
            json={"city": "上海", "query": "不存在的地方"},
        )
        self.assertEqual(missing.json()["candidates"], [])
        self.assertIn("未找到", missing.json()["message"])

    def test_missing_amap_key_returns_503(self) -> None:
        app = create_app(deepseek_factory=lambda: None)
        client = TestClient(app)

        with patch("meet_halfway.web.get_amap_key", return_value=None):
            response = client.post("/api/plans", json=self.payload())

        self.assertEqual(response.status_code, 503)
        self.assertIn("AMAP_WEB_KEY", response.json()["detail"])

    def test_fixed_mode_validation(self) -> None:
        response = self.client.post(
            "/api/plans",
            json=self.payload(fixed=True, preferred=None, candidates=["商圈"]),
        )
        self.assertEqual(response.status_code, 422)

        response = self.client.post(
            "/api/plans",
            json=self.payload(fixed=True, preferred="公园", candidates=["商圈"]),
        )
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()

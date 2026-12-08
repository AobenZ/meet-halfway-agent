import unittest

from meet_halfway.amap import AmapServiceError
from meet_halfway.models import Place, RouteEstimate, TravelMode, Venue, VenueKind
from meet_halfway.recommend import RecommendationRequest, recommend_restaurants


class FakeMaps:
    def __init__(
        self,
        *,
        shared: bool = True,
        per_center: int = 1,
        fail_search: bool = False,
        no_route: bool = False,
        restricted: bool = False,
    ) -> None:
        self.shared = shared
        self.per_center = per_center
        self.fail_search = fail_search
        self.no_route = no_route
        self.restricted = restricted
        self.places = {
            "起点 A": Place("起点 A", "地址 A", 121.10, 31.10, "021"),
            "起点 B": Place("起点 B", "地址 B", 121.20, 31.10, "021"),
        }
        self.calls = {"resolve": 0, "search": 0, "route": 0}

    def resolve_place(self, address: str, city: str) -> Place:
        self.calls["resolve"] += 1
        return self.places[address]

    def search_places(
        self,
        center: Place,
        *,
        kind: VenueKind,
        keywords: str | None = None,
        radius: int = 1000,
        limit: int = 8,
    ) -> list[Venue]:
        self.calls["search"] += 1
        if self.fail_search:
            raise AmapServiceError("搜索失败")
        venues = []
        if self.shared:
            venues.append(
                Venue(
                    "SHARED",
                    "共享店",
                    "共享地址",
                    121.15,
                    31.10,
                    "021",
                    "restaurant",
                    80,
                    4.5,
                    "周一至周日 10:00-22:00",
                )
            )
        for index in range(self.per_center):
            venues.append(
                Venue(
                    f"poi-{center.longitude:.4f}-{center.latitude:.4f}-{index}",
                    f"店 {center.longitude:.3f}-{index}",
                    "地址",
                    center.longitude,
                    center.latitude,
                    "021",
                    "restaurant",
                    60,
                    4.2,
                    "周一至周日 10:00-22:00",
                )
            )
        if self.restricted:
            venues.append(
                Venue(
                    "RESTRICTED",
                    "学校食堂",
                    "校园内",
                    center.longitude,
                    center.latitude,
                    "021",
                    "restaurant",
                    30,
                    4.0,
                    "周一至周日 10:00-22:00",
                    "restricted",
                )
            )
        return venues

    def route(
        self, origin: Place, destination: Place, mode: TravelMode
    ) -> RouteEstimate:
        self.calls["route"] += 1
        if self.no_route and mode == "driving":
            return RouteEstimate("no_route", message="无路线")
        if destination.name == "共享店":
            duration = 1200 if mode == "transit" else 1800
        else:
            duration = 1500
        distance = 4000 if mode == "transit" else 5000
        return RouteEstimate("ok", duration, distance_meters=distance)

    def walk(self, origin: Place, destination: Place) -> RouteEstimate:
        return RouteEstimate("ok", 0)


class RecommendRestaurantsTests(unittest.TestCase):
    def request(self, **overrides) -> RecommendationRequest:
        values = {
            "city": "上海",
            "origin_a": "起点 A",
            "origin_b": "起点 B",
            "mode_a": "transit",
            "mode_b": "driving",
            "dining": "火锅",
            "max_shops": 10,
        }
        values.update(overrides)
        return RecommendationRequest(**values)

    def test_recommends_deduped_shops_with_both_routes_and_distances(self) -> None:
        maps = FakeMaps()

        report = recommend_restaurants(maps, self.request())

        self.assertEqual(len(report.search_centers), 5)
        self.assertEqual(len(report.shops), 6)
        self.assertEqual(
            [shop.venue.poi_id for shop in report.shops].count("SHARED"),
            1,
        )
        self.assertEqual(report.traveler_a.mode, "transit")
        self.assertEqual(report.traveler_b.mode, "driving")
        self.assertTrue(all(shop.route_a.distance_meters == 4000 for shop in report.shops))
        self.assertTrue(all(shop.route_b.distance_meters == 5000 for shop in report.shops))
        self.assertTrue(all(shop.straight_line_a_meters > 0 for shop in report.shops))
        self.assertTrue(all(shop.straight_line_b_meters > 0 for shop in report.shops))
        self.assertEqual(report.shops[0].longest_seconds, 1500)
        self.assertEqual(report.shops[0].sum_seconds, 3000)
        self.assertEqual(report.shops[0].difference_seconds, 0)
        self.assertEqual(report.shops[-1].venue.poi_id, "SHARED")
        self.assertEqual(report.shops[-1].longest_seconds, 1800)
        self.assertEqual(report.shops[-1].difference_seconds, 600)

    def test_round_robin_limits_and_spreads_results_across_centers(self) -> None:
        maps = FakeMaps(shared=False, per_center=10)

        report = recommend_restaurants(
            maps, self.request(max_shops=5)
        )

        self.assertEqual(len(report.shops), 5)
        center_keys = {
            shop.venue.poi_id.split("-")[1] for shop in report.shops
        }
        self.assertEqual(len(center_keys), 5)

    def test_excludes_restricted_venues_by_default(self) -> None:
        report = recommend_restaurants(
            FakeMaps(restricted=True),
            self.request(),
        )

        self.assertGreaterEqual(report.excluded_restricted, 1)
        self.assertTrue(
            all(shop.venue.name != "学校食堂" for shop in report.shops)
        )

    def test_can_include_restricted_venues_when_requested(self) -> None:
        report = recommend_restaurants(
            FakeMaps(restricted=True),
            self.request(exclude_restricted=False),
        )

        self.assertTrue(
            any(shop.venue.name == "学校食堂" for shop in report.shops)
        )
        self.assertEqual(report.excluded_restricted, 0)

    def test_search_failure_returns_a_warning(self) -> None:
        report = recommend_restaurants(FakeMaps(fail_search=True), self.request())

        self.assertEqual(report.shops, [])
        self.assertTrue(report.warnings)
        self.assertIn("搜索失败", report.warnings[0])

    def test_route_errors_are_kept_in_the_list(self) -> None:
        report = recommend_restaurants(
            FakeMaps(no_route=True), self.request()
        )

        self.assertTrue(report.shops)
        self.assertTrue(all(shop.status == "no_route" for shop in report.shops))
        self.assertTrue(all(shop.route_b.duration_seconds is None for shop in report.shops))
        self.assertTrue(all(shop.longest_seconds is None for shop in report.shops))

    def test_rejects_invalid_limits(self) -> None:
        with self.assertRaisesRegex(ValueError, "推荐数量"):
            recommend_restaurants(FakeMaps(), self.request(max_shops=0))

        with self.assertRaisesRegex(ValueError, "搜索半径"):
            recommend_restaurants(FakeMaps(), self.request(radius_meters=100))


if __name__ == "__main__":
    unittest.main()

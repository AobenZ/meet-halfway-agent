import unittest
from datetime import datetime

from meet_halfway.agent import ConversationTurn
from meet_halfway.models import Place, RouteEstimate, TravelMode, Venue, VenueKind
from meet_halfway.planning import PlanOptions
from meet_halfway.service import ComparisonRequest
from meet_halfway.session import CachingMaps, SessionStore


class FakeMaps:
    def __init__(self) -> None:
        self.calls = {
            "resolve_place": 0,
            "route": 0,
            "walk": 0,
            "search_places": 0,
        }

    def resolve_place(self, address: str, city: str) -> Place:
        self.calls["resolve_place"] += 1
        coordinates = {
            "起点 A": (121.10, 31.10),
            "起点 B": (121.20, 31.20),
            "商圈": (121.15, 31.15),
        }
        longitude, latitude = coordinates.get(address, (121.4, 31.2))
        return Place(address, address, longitude, latitude, "021")

    def route(
        self, origin: Place, destination: Place, mode: TravelMode
    ) -> RouteEstimate:
        self.calls["route"] += 1
        return RouteEstimate("ok", 600)

    def walk(self, origin: Place, destination: Place) -> RouteEstimate:
        self.calls["walk"] += 1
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
        self.calls["search_places"] += 1
        return [
            Venue(
                "P1",
                "地点",
                center.address,
                center.longitude,
                center.latitude,
                "021",
                kind,
                50,
                4.5,
                "周一至周日 10:00-22:00",
            )
        ]


class CachingMapsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeMaps()
        self.maps = CachingMaps(self.fake)
        self.place_a = self.maps.resolve_place("起点 A", "上海")
        self.place_b = self.maps.resolve_place("起点 B", "上海")
        self.area = self.maps.resolve_place("商圈", "上海")
        self.fake.calls = {key: 0 for key in self.fake.calls}
        self.maps.reset_stats()

    def test_reuses_repeated_queries(self) -> None:
        self.maps.route(self.place_a, self.area, "transit")
        self.maps.route(self.place_a, self.area, "transit")
        self.maps.walk(self.place_a, self.area)
        self.maps.walk(self.place_a, self.area)
        self.maps.search_places(self.area, kind="restaurant")
        self.maps.search_places(self.area, kind="restaurant")

        self.assertEqual(self.fake.calls["route"], 1)
        self.assertEqual(self.fake.calls["walk"], 1)
        self.assertEqual(self.fake.calls["search_places"], 1)
        stats = self.maps.stats()
        self.assertEqual(stats["route"], {"hits": 1, "misses": 1})
        self.assertEqual(stats["walk"], {"hits": 1, "misses": 1})
        self.assertEqual(stats["place_search"], {"hits": 1, "misses": 1})

    def test_distinguishes_direction_mode_and_keywords(self) -> None:
        self.maps.route(self.place_a, self.place_b, "transit")
        self.maps.route(self.place_b, self.place_a, "transit")
        self.maps.route(self.place_a, self.place_b, "driving")
        self.maps.route(self.place_a, self.place_b, "transit")

        self.maps.search_places(self.area, kind="restaurant")
        self.maps.search_places(self.area, kind="activity")
        self.maps.search_places(self.area, kind="restaurant", keywords="火锅")
        self.maps.search_places(self.area, kind="restaurant")

        self.assertEqual(self.fake.calls["route"], 3)
        self.assertEqual(self.fake.calls["search_places"], 3)

    def test_returns_a_copy_of_cached_venues(self) -> None:
        first = self.maps.search_places(self.area, kind="restaurant")
        first.clear()
        second = self.maps.search_places(self.area, kind="restaurant")

        self.assertEqual(len(second), 1)
        self.assertEqual(self.fake.calls["search_places"], 1)

    def test_reset_stats_keeps_the_cache(self) -> None:
        self.maps.route(self.place_a, self.area, "transit")
        self.maps.reset_stats()
        self.maps.route(self.place_a, self.area, "transit")

        stats = self.maps.stats()
        self.assertEqual(stats["route"], {"hits": 1, "misses": 0})
        self.assertEqual(self.fake.calls["route"], 1)


class SessionStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = ComparisonRequest(
            city="上海",
            origin_a="起点 A",
            origin_b="起点 B",
            mode_a="transit",
            mode_b="driving",
            candidates=("商圈",),
        )
        self.options = PlanOptions(meet_time=datetime(2026, 12, 12, 18, 30))
        self.maps = CachingMaps(FakeMaps())

    def test_creates_and_returns_sessions(self) -> None:
        store = SessionStore(ttl_seconds=60)

        session = store.create(self.request, self.options, self.maps)

        self.assertIs(store.get(session.session_id), session)
        self.assertEqual(session.version, 1)
        self.assertIsNone(store.get("missing"))

        store.delete(session.session_id)
        self.assertIsNone(store.get(session.session_id))

    def test_expired_sessions_are_removed(self) -> None:
        store = SessionStore(ttl_seconds=0)

        session = store.create(self.request, self.options, self.maps)

        self.assertIsNone(store.get(session.session_id))

    def test_records_recent_turns_with_a_limit(self) -> None:
        store = SessionStore(ttl_seconds=60)
        session = store.create(self.request, self.options, self.maps)

        for index in range(10):
            session.record_turn(
                ConversationTurn(f"t{index}", {"budget_yuan": index}),
                limit=8,
            )

        self.assertEqual(
            [turn.instruction for turn in session.turns],
            [f"t{index}" for index in range(2, 10)],
        )


if __name__ == "__main__":
    unittest.main()

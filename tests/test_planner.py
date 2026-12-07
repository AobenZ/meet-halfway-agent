import unittest
from unittest.mock import Mock, call

from meet_halfway.models import Candidate, Place, RouteEstimate, Traveler
from meet_halfway.planner import compare_candidates


class CompareCandidatesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.traveler_a = Traveler(self.place("起点 A"), "transit")
        self.traveler_b = Traveler(self.place("起点 B"), "driving")

    @staticmethod
    def place(name: str, city_code: str = "021") -> Place:
        return Place(name, name, 121.47, 31.23, city_code)

    def test_ranks_by_longest_route_then_total_using_each_travel_mode(self) -> None:
        shortest_total = Candidate(self.place("合计用时最短"))
        longer_total = Candidate(self.place("最长单程相同，合计用时较长"))
        shorter_total = Candidate(self.place("最长单程相同，合计用时较短"))
        candidates = [shortest_total, longer_total, shorter_total]
        route = Mock(side_effect=[
            RouteEstimate("ok", 600), RouteEstimate("ok", 1800),
            RouteEstimate("ok", 1500), RouteEstimate("ok", 1500),
            RouteEstimate("ok", 1200), RouteEstimate("ok", 1500),
        ])

        results = compare_candidates(self.traveler_a, self.traveler_b, candidates, route)

        self.assertEqual(
            [result.candidate for result in results],
            [shorter_total, longer_total, shortest_total],
        )
        self.assertEqual(
            route.call_args_list,
            [
                expected
                for candidate in candidates
                for expected in (
                    call(self.traveler_a.origin, candidate.place, "transit"),
                    call(self.traveler_b.origin, candidate.place, "driving"),
                )
            ],
        )

    def test_retains_user_proposed_place_above_the_limit(self) -> None:
        proposed = Candidate(self.place("用户提议的地点"), proposed=True)
        eligible = Candidate(self.place("刚好达到单程上限"))
        route = Mock(side_effect=[
            RouteEstimate("ok", 1980), RouteEstimate("ok", 2580),
            RouteEstimate("ok", 600), RouteEstimate("ok", 2400),
        ])

        accepted, over_limit = compare_candidates(
            self.traveler_a,
            self.traveler_b,
            [proposed, eligible],
            route,
            max_one_way_seconds=2400,
        )

        self.assertEqual(accepted.candidate, eligible)
        self.assertEqual(accepted.status, "eligible")
        self.assertEqual(over_limit.candidate, proposed)
        self.assertTrue(over_limit.candidate.proposed)
        self.assertEqual(over_limit.status, "over_limit")
        self.assertEqual(over_limit.longest_seconds, 2580)
        self.assertEqual(over_limit.total_seconds, 4560)
        self.assertIsNone(over_limit.over_limit_a_seconds)
        self.assertEqual(over_limit.over_limit_b_seconds, 180)

    def test_distinguishes_no_route_from_an_upstream_error(self) -> None:
        unreachable = Candidate(self.place("无可用路线的地点"))
        unknown = Candidate(self.place("请求临时失败的地点"), proposed=True)
        failed = RouteEstimate("upstream_error", message="请求超时")
        route = Mock(side_effect=[
            failed, RouteEstimate("no_route"),
            RouteEstimate("ok", 2500), failed,
        ])

        no_route, upstream_error = compare_candidates(
            self.traveler_a,
            self.traveler_b,
            [unreachable, unknown],
            route,
            max_one_way_seconds=2400,
        )

        self.assertEqual(no_route.status, "no_route")
        self.assertEqual(no_route.route_a.status, "upstream_error")
        self.assertEqual(no_route.route_b.status, "no_route")
        self.assertIsNone(no_route.total_seconds)
        self.assertEqual(upstream_error.candidate, unknown)
        self.assertEqual(upstream_error.status, "upstream_error")
        self.assertIsNone(upstream_error.longest_seconds)
        self.assertIsNone(upstream_error.total_seconds)
        self.assertEqual(upstream_error.over_limit_a_seconds, 100)

    def test_rejects_a_candidate_in_another_city_before_routing(self) -> None:
        local = Candidate(self.place("本市的地点"))
        remote = Candidate(self.place("另一个城市的地点", city_code="010"))
        route = Mock()

        with self.assertRaises(ValueError):
            compare_candidates(self.traveler_a, self.traveler_b, [local, remote], route)

        route.assert_not_called()

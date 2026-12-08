import unittest
from datetime import datetime

from meet_halfway.models import (
    Candidate,
    Comparison,
    Place,
    RouteEstimate,
    Traveler,
    Venue,
)
from meet_halfway.planning import PlanOptions, VenueSearch, plan_itineraries


def place(name: str) -> Place:
    return Place(name, name, 121.47, 31.23, "021")


def comparison(
    name: str,
    *,
    proposed: bool = False,
    duration_a: int = 1800,
    duration_b: int = 1800,
    limit: int | None = None,
) -> Comparison:
    route_a = RouteEstimate("ok", duration_a)
    route_b = RouteEstimate("ok", duration_b)
    over_limit_a = duration_a - limit if limit is not None and duration_a > limit else None
    over_limit_b = duration_b - limit if limit is not None and duration_b > limit else None
    status = "over_limit" if over_limit_a is not None or over_limit_b is not None else "eligible"
    return Comparison(
        Candidate(place(name), proposed),
        route_a,
        route_b,
        status,
        max(duration_a, duration_b),
        duration_a + duration_b,
        over_limit_a,
        over_limit_b,
    )


def venue(
    name: str,
    kind: str,
    *,
    cost: float | None = 90,
    hours: str | None = "周一至周日 10:00-22:00",
    accessibility: str = "unknown",
) -> Venue:
    return Venue(
        name,
        name,
        name,
        121.47,
        31.23,
        "021",
        kind,
        cost,
        None,
        hours,
        accessibility,
    )


class PlanItinerariesTests(unittest.TestCase):
    meet_time = datetime(2026, 12, 7, 18, 30)

    def setUp(self) -> None:
        self.traveler_a = Traveler(place("起点 A"), "transit")
        self.traveler_b = Traveler(place("起点 B"), "driving")

    def plan(
        self,
        comparisons,
        *,
        search,
        route=None,
        walk=None,
        max_one_way_seconds=None,
        **options,
    ):
        return plan_itineraries(
            self.traveler_a,
            self.traveler_b,
            comparisons,
            options=PlanOptions(meet_time=self.meet_time, **options),
            search_venues=search,
            route=route or (lambda origin, destination, mode: RouteEstimate("ok", 1800)),
            walk=walk or (lambda origin, destination: RouteEstimate("ok", 420)),
            max_one_way_seconds=max_one_way_seconds,
        )

    def test_builds_a_full_card_from_actual_restaurant_routes(self) -> None:
        restaurant = venue("餐厅", "restaurant", cost=90)
        activity = venue("桌游店", "activity", cost=45)
        searched = []
        routed = []

        def search(center, kind, keywords):
            searched.append((center.name, kind, keywords))
            return VenueSearch((restaurant,) if kind == "restaurant" else (activity,))

        def route(origin, destination, mode):
            routed.append((destination.name, mode))
            return RouteEstimate("ok", 2040 if mode == "transit" else 2220)

        plan = self.plan(
            [comparison("商圈")],
            search=search,
            route=route,
            walk=lambda origin, destination: RouteEstimate("ok", 420),
        )[0]

        self.assertEqual(plan.status, "ok")
        self.assertEqual(plan.meeting_place.name, "餐厅")
        self.assertEqual((plan.route_a.duration_seconds, plan.route_b.duration_seconds), (2040, 2220))
        self.assertEqual(plan.dining_start, datetime(2026, 12, 7, 18, 30))
        self.assertEqual(plan.dining_end, datetime(2026, 12, 7, 19, 40))
        self.assertEqual(plan.activity_start, datetime(2026, 12, 7, 19, 47))
        self.assertEqual(plan.activity_end, datetime(2026, 12, 7, 21, 17))
        self.assertEqual(plan.total_cost_yuan, 135)
        self.assertEqual(plan.longest_seconds, 2220)
        self.assertEqual(plan.total_seconds, 4260)
        self.assertEqual(plan.pending, ())
        self.assertEqual(plan.issues, ())
        self.assertEqual(routed, [("餐厅", "transit"), ("餐厅", "driving")])
        self.assertEqual([item[1] for item in searched], ["restaurant", "activity"])
        self.assertEqual(searched[1][0], "餐厅")

    def test_fixed_landmark_reuses_landmark_routes_and_walks_to_restaurant(self) -> None:
        restaurant = venue("餐厅", "restaurant")
        activity = venue("活动", "activity")

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (activity,))

        def route(origin, destination, mode):
            self.fail("固定会合点时不应重新查询双方到餐厅的路线")

        def walk(origin, destination):
            return RouteEstimate("ok", 300 if destination.name == "餐厅" else 420)

        plan = self.plan(
            [comparison("公园", proposed=True, duration_a=1680, duration_b=2580, limit=2400)],
            search=search,
            route=route,
            walk=walk,
            fixed=True,
            max_one_way_seconds=2400,
        )[0]

        self.assertTrue(plan.area.candidate.proposed)
        self.assertEqual(plan.status, "over_limit")
        self.assertEqual(plan.meeting_place.name, "公园")
        self.assertEqual(plan.walk_to_restaurant.duration_seconds, 300)
        self.assertEqual(plan.dining_start, datetime(2026, 12, 7, 18, 35))
        self.assertEqual(plan.dining_end, datetime(2026, 12, 7, 19, 45))
        self.assertEqual(plan.activity_start, datetime(2026, 12, 7, 19, 52))

    def test_marks_missing_price_and_opening_hours_as_pending(self) -> None:
        restaurant = venue("餐厅", "restaurant", cost=None, hours=None)
        activity = venue("活动", "activity", cost=None, hours=None)

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (activity,))

        plan = self.plan([comparison("商圈")], search=search)[0]

        self.assertEqual(plan.status, "pending")
        self.assertIsNone(plan.total_cost_yuan)
        pending = "\n".join(plan.pending)
        self.assertIn("人均价格未提供", pending)
        self.assertIn("餐厅营业时间未提供", pending)
        self.assertIn("活动营业时间未提供", pending)

    def test_flags_closed_venues_and_over_budget_issues(self) -> None:
        restaurant = venue("餐厅", "restaurant", cost=120, hours="周一至周日 10:00-14:00")
        activity = venue("活动", "activity", cost=60, hours="周一至周日 10:00-14:00")

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (activity,))

        plan = self.plan(
            [comparison("商圈")], search=search, budget_yuan=150
        )[0]

        self.assertEqual(plan.status, "closed")
        self.assertEqual(plan.total_cost_yuan, 180)
        issues = "\n".join(plan.issues)
        self.assertIn("餐厅在预计用餐时段可能不营业", issues)
        self.assertIn("活动场所在预计活动时段可能不营业", issues)
        self.assertIn("超出预算 30 元", issues)

    def test_rechecks_the_limit_against_the_actual_restaurant_route(self) -> None:
        restaurant = venue("餐厅", "restaurant")
        activity = venue("活动", "activity")

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (activity,))

        def route(origin, destination, mode):
            return RouteEstimate("ok", 2040 if mode == "transit" else 2760)

        plan = self.plan(
            [comparison("商圈", duration_a=1800, duration_b=1800, limit=2400)],
            search=search,
            route=route,
            max_one_way_seconds=2400,
        )[0]

        self.assertEqual(plan.status, "over_limit")
        self.assertEqual(plan.over_limit_b_seconds, 360)
        self.assertIn("B 超出单程上限 6 分钟", "\n".join(plan.issues))

    def test_sorts_by_actual_restaurant_routes(self) -> None:
        restaurants = {
            "远的商圈": venue("远餐厅", "restaurant"),
            "近的商圈": venue("近餐厅", "restaurant"),
        }
        activity = venue("活动", "activity")
        durations = {"远餐厅": (3000, 3000), "近餐厅": (1800, 1800)}

        def search(center, kind, keywords):
            if kind == "restaurant":
                return VenueSearch((restaurants[center.name],))
            return VenueSearch((activity,))

        def route(origin, destination, mode):
            duration_a, duration_b = durations[destination.name]
            return RouteEstimate("ok", duration_a if mode == "transit" else duration_b)

        plans = self.plan(
            [comparison("远的商圈"), comparison("近的商圈")],
            search=search,
            route=route,
        )

        self.assertEqual(
            [plan.area.candidate.place.name for plan in plans],
            ["近的商圈", "远的商圈"],
        )

    def test_prefers_an_activity_within_the_remaining_budget(self) -> None:
        restaurant = venue("餐厅", "restaurant", cost=90)
        cheap = venue("便宜活动", "activity", cost=40)
        expensive = venue("昂贵活动", "activity", cost=200)

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (expensive, cheap))

        def walk(origin, destination):
            return RouteEstimate("ok", 300 if destination.name == "昂贵活动" else 600)

        plan = self.plan(
            [comparison("商圈")],
            search=search,
            walk=walk,
            budget_yuan=150,
        )[0]

        self.assertEqual(plan.activity.name, "便宜活动")
        self.assertEqual(plan.total_cost_yuan, 130)
        self.assertEqual(plan.status, "ok")

    def test_picks_the_cheapest_activity_when_none_fit_the_budget(self) -> None:
        restaurant = venue("餐厅", "restaurant", cost=90)
        cheaper = venue("较便宜活动", "activity", cost=200)
        expensive = venue("昂贵活动", "activity", cost=250)

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (expensive, cheaper))

        def walk(origin, destination):
            return RouteEstimate("ok", 300 if destination.name == "昂贵活动" else 900)

        plan = self.plan(
            [comparison("商圈")],
            search=search,
            walk=walk,
            budget_yuan=150,
        )[0]

        self.assertEqual(plan.activity.name, "较便宜活动")
        self.assertEqual(plan.total_cost_yuan, 290)
        self.assertEqual(plan.status, "over_budget")
        self.assertIn("超出预算 140 元", "\n".join(plan.issues))

    def test_excludes_venues_that_are_not_open_to_the_public(self) -> None:
        public_restaurant = venue("公开餐厅", "restaurant", cost=90)
        restricted_restaurant = venue(
            "学校食堂",
            "restaurant",
            accessibility="restricted",
        )
        public_activity = venue("公开活动", "activity", cost=45)
        restricted_activity = venue(
            "学校体育馆",
            "activity",
            accessibility="restricted",
        )

        def search(center, kind, keywords):
            if kind == "restaurant":
                return VenueSearch((restricted_restaurant, public_restaurant))
            return VenueSearch((restricted_activity, public_activity))

        plan = self.plan([comparison("商圈")], search=search)[0]

        self.assertEqual(plan.restaurant.name, "公开餐厅")
        self.assertEqual(plan.activity.name, "公开活动")

    def test_excludes_activity_when_no_walking_route_is_available(self) -> None:
        restaurant = venue("餐厅", "restaurant")
        activity = venue("活动", "activity")

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (activity,))

        plan = self.plan(
            [comparison("商圈")],
            search=search,
            walk=lambda origin, destination: RouteEstimate("no_route"),
        )[0]

        self.assertIsNone(plan.activity)
        self.assertEqual(plan.status, "pending")
        self.assertIn("步行路线暂不可用", "\n".join(plan.pending))

    def test_keeps_a_proposed_area_beyond_the_area_limit(self) -> None:
        restaurant = venue("餐厅", "restaurant")
        activity = venue("活动", "activity")

        def search(center, kind, keywords):
            return VenueSearch((restaurant,) if kind == "restaurant" else (activity,))

        plans = plan_itineraries(
            self.traveler_a,
            self.traveler_b,
            [
                comparison("普通商圈"),
                comparison("另一个商圈"),
                comparison("公园", proposed=True),
            ],
            options=PlanOptions(meet_time=self.meet_time),
            search_venues=search,
            route=lambda origin, destination, mode: RouteEstimate("ok", 1800),
            walk=lambda origin, destination: RouteEstimate("ok", 420),
            max_areas=1,
        )

        self.assertEqual(
            [plan.area.candidate.place.name for plan in plans],
            ["普通商圈", "公园"],
        )
        self.assertTrue(plans[1].area.candidate.proposed)


if __name__ == "__main__":
    unittest.main()

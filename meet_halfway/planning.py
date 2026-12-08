"""Build dining and activity plans around verified meeting areas."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import (
    Comparison,
    Itinerary,
    Place,
    PlanStatus,
    RouteEstimate,
    TravelMode,
    Traveler,
    Venue,
    VenueKind,
)
from .opening_hours import opening_status

DINING_MINUTES = 70
ACTIVITY_MINUTES = 90
DEFAULT_MAX_AREAS = 2
RESTAURANT_CANDIDATES = 3
ACTIVITY_CANDIDATES = 5


@dataclass(frozen=True)
class PlanOptions:
    meet_time: datetime
    budget_yuan: float | None = None
    dining: str | None = None
    activity: str | None = None
    fixed: bool = False


@dataclass(frozen=True)
class VenueSearch:
    venues: tuple[Venue, ...] = ()
    error: str | None = None


SearchVenues = Callable[[Place, VenueKind, str | None], VenueSearch]
Route = Callable[[Place, Place, TravelMode], RouteEstimate]
Walk = Callable[[Place, Place], RouteEstimate]


def plan_itineraries(
    traveler_a: Traveler,
    traveler_b: Traveler,
    comparisons: list[Comparison],
    *,
    options: PlanOptions,
    search_venues: SearchVenues,
    route: Route,
    walk: Walk,
    max_one_way_seconds: int | None = None,
    max_areas: int = DEFAULT_MAX_AREAS,
) -> list[Itinerary]:
    """Return plan cards ranked by the actual routes to each restaurant."""
    if options.budget_yuan is not None and options.budget_yuan < 0:
        raise ValueError("每人预算必须大于或等于零。")
    if max_one_way_seconds is not None and max_one_way_seconds < 0:
        raise ValueError("单程时间上限不能为负数。")
    if max_areas < 0:
        raise ValueError("候选区域数量不能为负数。")

    selected = _select_areas(comparisons, options, max_areas)
    itineraries = [
        _plan_area(
            comparison,
            traveler_a,
            traveler_b,
            options,
            search_venues,
            route,
            walk,
            max_one_way_seconds,
        )
        for comparison in selected
    ]
    itineraries.sort(key=_sort_key)
    return itineraries


def _select_areas(
    comparisons: list[Comparison], options: PlanOptions, max_areas: int
) -> list[Comparison]:
    if options.fixed:
        proposed = [comparison for comparison in comparisons if comparison.candidate.proposed]
        return proposed[:1]

    usable = [
        comparison
        for comparison in comparisons
        if comparison.status not in {"no_route", "upstream_error"}
    ]
    selected = usable[:max_areas]
    for comparison in comparisons:
        if comparison.candidate.proposed and comparison not in selected:
            selected.append(comparison)
    return selected


def _plan_area(
    comparison: Comparison,
    traveler_a: Traveler,
    traveler_b: Traveler,
    options: PlanOptions,
    search_venues: SearchVenues,
    route: Route,
    walk: Walk,
    max_one_way_seconds: int | None,
) -> Itinerary:
    area_place = comparison.candidate.place
    pending: list[str] = []
    issues: list[str] = []
    closed = False
    over_budget = False

    restaurant_result = search_venues(area_place, "restaurant", options.dining)
    if restaurant_result.error:
        pending.append(f"餐厅搜索暂不可用：{restaurant_result.error}")
    restaurants = [
        venue
        for venue in restaurant_result.venues
        if venue.accessibility != "restricted"
    ][:RESTAURANT_CANDIDATES]
    if not restaurants and not restaurant_result.error:
        pending.append("未找到符合偏好的餐厅，用餐安排待确认。")

    restaurant: Venue | None = None
    walk_to_restaurant: RouteEstimate | None = None
    meeting_place = area_place
    route_a = comparison.route_a
    route_b = comparison.route_b
    dining_start: datetime | None = None
    dining_end: datetime | None = None

    if options.fixed:
        if restaurants:
            restaurant, walk_to_restaurant = _choose_walkable(
                area_place, restaurants, walk, "餐厅", pending, fallback=True
            )
            dining_start = options.meet_time
            if walk_to_restaurant is not None:
                dining_start += timedelta(seconds=walk_to_restaurant.duration_seconds or 0)
    elif restaurants:
        restaurant, route_a, route_b = _choose_restaurant(
            restaurants, traveler_a, traveler_b, route, max_one_way_seconds
        )
        meeting_place = restaurant.as_place()
        dining_start = options.meet_time

    if restaurant is not None and dining_start is not None:
        dining_end = dining_start + timedelta(minutes=DINING_MINUTES)

    activity: Venue | None = None
    walk_to_activity: RouteEstimate | None = None
    activity_start: datetime | None = None
    activity_end: datetime | None = None

    if restaurant is not None:
        activity_result = search_venues(restaurant.as_place(), "activity", options.activity)
        if activity_result.error:
            pending.append(f"活动搜索暂不可用：{activity_result.error}")
        activities = [
            venue
            for venue in activity_result.venues
            if venue.accessibility != "restricted"
        ][:ACTIVITY_CANDIDATES]
        if not activities and not activity_result.error:
            pending.append("未找到符合偏好的活动，饭后安排待确认。")
        if activities:
            remaining_budget = None
            if options.budget_yuan is not None and restaurant.cost_yuan is not None:
                remaining_budget = options.budget_yuan - restaurant.cost_yuan
            activity, walk_to_activity = _choose_walkable(
                restaurant.as_place(),
                activities,
                walk,
                "活动场所",
                pending,
                fallback=False,
                cost_limit=remaining_budget,
            )
    else:
        pending.append("未找到餐厅，暂无法安排饭后活动。")

    if (
        activity is not None
        and walk_to_activity is not None
        and walk_to_activity.duration_seconds is not None
    ):
        activity_start = (dining_end or options.meet_time) + timedelta(
            seconds=walk_to_activity.duration_seconds
        )
        activity_end = activity_start + timedelta(minutes=ACTIVITY_MINUTES)

    if restaurant is not None and dining_start is not None and dining_end is not None:
        hours = opening_status(restaurant.open_hours, dining_start, dining_end)
        if hours == "unknown":
            pending.append("餐厅营业时间未提供或无法核对，请出行前确认。")
        elif hours == "closed":
            closed = True
            issues.append("餐厅在预计用餐时段可能不营业。")

    if activity is not None and activity_start is not None and activity_end is not None:
        hours = opening_status(activity.open_hours, activity_start, activity_end)
        if hours == "unknown":
            pending.append("活动营业时间未提供或无法核对，请出行前确认。")
        elif hours == "closed":
            closed = True
            issues.append("活动场所在预计活动时段可能不营业。")

    planned = [venue for venue in (restaurant, activity) if venue is not None]
    if planned and all(venue.cost_yuan is not None for venue in planned):
        total_cost = sum(venue.cost_yuan for venue in planned if venue.cost_yuan is not None)
    else:
        total_cost = None
        if planned:
            pending.append("部分场所的人均价格未提供，费用待确认。")

    if (
        total_cost is not None
        and options.budget_yuan is not None
        and total_cost > options.budget_yuan
    ):
        over_budget = True
        issues.append(
            f"预计人均 {_format_yuan(total_cost)} 元，"
            f"超出预算 {_format_yuan(total_cost - options.budget_yuan)} 元。"
        )

    duration_a = route_a.duration_seconds if route_a.status == "ok" else None
    duration_b = route_b.duration_seconds if route_b.status == "ok" else None
    longest = None
    total_seconds = None
    if duration_a is not None and duration_b is not None:
        longest = max(duration_a, duration_b)
        total_seconds = duration_a + duration_b

    over_limit_a = _seconds_over_limit(duration_a, max_one_way_seconds)
    over_limit_b = _seconds_over_limit(duration_b, max_one_way_seconds)
    if over_limit_a is not None:
        issues.append(f"A 超出单程上限 {_format_seconds(over_limit_a)}。")
    if over_limit_b is not None:
        issues.append(f"B 超出单程上限 {_format_seconds(over_limit_b)}。")
    _append_route_issues(route_a, route_b, issues)

    if route_a.status == "no_route" or route_b.status == "no_route":
        status: PlanStatus = "no_route"
    elif route_a.status == "upstream_error" or route_b.status == "upstream_error":
        status = "upstream_error"
    elif over_limit_a is not None or over_limit_b is not None:
        status = "over_limit"
    elif closed:
        status = "closed"
    elif over_budget:
        status = "over_budget"
    elif pending:
        status = "pending"
    else:
        status = "ok"

    return Itinerary(
        area=comparison,
        status=status,
        meeting_place=meeting_place,
        route_a=route_a,
        route_b=route_b,
        restaurant=restaurant,
        activity=activity,
        walk_to_restaurant=walk_to_restaurant,
        walk_to_activity=walk_to_activity,
        dining_start=dining_start,
        dining_end=dining_end,
        activity_start=activity_start,
        activity_end=activity_end,
        total_cost_yuan=total_cost,
        longest_seconds=longest,
        total_seconds=total_seconds,
        over_limit_a_seconds=over_limit_a,
        over_limit_b_seconds=over_limit_b,
        plan_id=_plan_id(comparison, restaurant, activity),
        pending=tuple(pending),
        issues=tuple(issues),
    )


def _choose_restaurant(
    restaurants: list[Venue],
    traveler_a: Traveler,
    traveler_b: Traveler,
    route: Route,
    max_one_way_seconds: int | None,
) -> tuple[Venue, RouteEstimate, RouteEstimate]:
    ranked = []
    for venue in restaurants:
        place = venue.as_place()
        route_a = route(traveler_a.origin, place, traveler_a.mode)
        route_b = route(traveler_b.origin, place, traveler_b.mode)
        ranked.append((_route_rank(route_a, route_b, max_one_way_seconds), venue, route_a, route_b))
    ranked.sort(key=lambda item: item[0])
    _, venue, route_a, route_b = ranked[0]
    return venue, route_a, route_b


def _route_rank(
    route_a: RouteEstimate, route_b: RouteEstimate, max_one_way_seconds: int | None
) -> tuple[int, int, int, int]:
    duration_a, duration_b = route_a.duration_seconds, route_b.duration_seconds
    if duration_a is not None and duration_b is not None:
        longest = max(duration_a, duration_b)
        within_limit = max_one_way_seconds is None or longest <= max_one_way_seconds
        return (0, 0 if within_limit else 1, longest, duration_a + duration_b)
    known = [duration for duration in (duration_a, duration_b) if duration is not None]
    return (1, max(known) if known else 0, 0, 0)


def _choose_walkable(
    center: Place,
    venues: list[Venue],
    walk: Walk,
    label: str,
    pending: list[str],
    *,
    fallback: bool,
    cost_limit: float | None = None,
) -> tuple[Venue | None, RouteEstimate | None]:
    ranked = []
    for index, venue in enumerate(venues):
        estimate = walk(center, venue.as_place())
        if estimate.status != "ok":
            continue
        ranked.append((_walk_rank(venue, estimate, cost_limit, index), venue, estimate))

    if not ranked:
        pending.append(f"到{label}的步行路线暂不可用，时间安排待确认。")
        return (venues[0], None) if fallback else (None, None)

    ranked.sort(key=lambda item: item[0])
    _, venue, estimate = ranked[0]
    return venue, estimate


def _walk_rank(
    venue: Venue,
    estimate: RouteEstimate,
    cost_limit: float | None,
    index: int,
) -> tuple[int, float, float, int]:
    seconds = estimate.duration_seconds or 0
    cost = venue.cost_yuan
    if cost_limit is None:
        return (0, float(seconds), cost if cost is not None else float("inf"), index)
    if cost is not None and cost <= cost_limit:
        return (0, float(seconds), cost, index)
    return (1, cost if cost is not None else float("inf"), float(seconds), index)


def _append_route_issues(
    route_a: RouteEstimate, route_b: RouteEstimate, issues: list[str]
) -> None:
    for label, estimate in (("A", route_a), ("B", route_b)):
        if estimate.status == "no_route":
            issues.append(f"{label} 到会合点没有可用路线。")
        elif estimate.status == "upstream_error":
            message = estimate.message or "地图查询暂不可用"
            issues.append(f"{label} 路线查询暂不可用：{message}")


def _plan_id(
    comparison: Comparison, restaurant: Venue | None, activity: Venue | None
) -> str:
    place = comparison.candidate.place
    parts = [
        place.name,
        f"{place.longitude:.6f},{place.latitude:.6f}",
        restaurant.poi_id if restaurant is not None else "",
        activity.poi_id if activity is not None else "",
    ]
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()
    return f"plan-{digest[:12]}"


def _seconds_over_limit(duration: int | None, limit: int | None) -> int | None:
    if duration is not None and limit is not None and duration > limit:
        return duration - limit
    return None


def _sort_key(itinerary: Itinerary) -> tuple[int, float, float]:
    if itinerary.status in {"no_route", "upstream_error"} or itinerary.longest_seconds is None:
        bucket = 2
    elif itinerary.status == "over_limit":
        bucket = 1
    else:
        bucket = 0
    longest = itinerary.longest_seconds if itinerary.longest_seconds is not None else float("inf")
    total = itinerary.total_seconds if itinerary.total_seconds is not None else float("inf")
    return bucket, float(longest), float(total)


def _format_seconds(seconds: int) -> str:
    minutes, remainder = divmod(seconds, 60)
    if remainder:
        return f"{minutes} 分 {remainder} 秒"
    return f"{minutes} 分钟"


def _format_yuan(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")

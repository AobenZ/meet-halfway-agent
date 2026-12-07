"""Compare meeting areas using the two travelers' route estimates."""

from collections.abc import Callable
from typing import Literal

from .models import Candidate, Comparison, Place, RouteEstimate, Traveler, TravelMode


def _seconds_over_limit(duration: int | None, limit: int | None) -> int | None:
    if duration is not None and limit is not None and duration > limit:
        return duration - limit
    return None


def compare_candidates(
    traveler_a: Traveler,
    traveler_b: Traveler,
    candidates: list[Candidate],
    route: Callable[[Place, Place, TravelMode], RouteEstimate],
    *,
    max_one_way_seconds: int | None = None,
) -> list[Comparison]:
    """Return ranked eligible areas, followed by other areas in input order."""
    if max_one_way_seconds is not None and max_one_way_seconds < 0:
        raise ValueError("最长单程时间不能为负数。")

    places = [traveler_a.origin, traveler_b.origin, *(candidate.place for candidate in candidates)]
    city_codes = {place.city_code.strip() for place in places}
    if "" in city_codes:
        raise ValueError("无法确认所有起点和候选地点的城市，请检查地图匹配结果。")
    if len(city_codes) != 1:
        raise ValueError("两个起点和全部候选地点必须位于同一城市。")

    eligible = []
    other = []
    for candidate in candidates:
        route_a = route(traveler_a.origin, candidate.place, traveler_a.mode)
        route_b = route(traveler_b.origin, candidate.place, traveler_b.mode)
        duration_a = route_a.duration_seconds if route_a.status == "ok" else None
        duration_b = route_b.duration_seconds if route_b.status == "ok" else None
        over_limit_a = _seconds_over_limit(duration_a, max_one_way_seconds)
        over_limit_b = _seconds_over_limit(duration_b, max_one_way_seconds)

        longest = None
        total = None
        if duration_a is not None and duration_b is not None:
            longest = max(duration_a, duration_b)
            total = duration_a + duration_b

        status: Literal["eligible", "over_limit", "no_route", "upstream_error"]
        if route_a.status == "no_route" or route_b.status == "no_route":
            status = "no_route"
        elif longest is None:
            status = "upstream_error"
        elif over_limit_a is not None or over_limit_b is not None:
            status = "over_limit"
        else:
            status = "eligible"

        comparison = Comparison(
            candidate=candidate,
            route_a=route_a,
            route_b=route_b,
            status=status,
            longest_seconds=longest,
            total_seconds=total,
            over_limit_a_seconds=over_limit_a,
            over_limit_b_seconds=over_limit_b,
        )
        if status == "eligible":
            eligible.append(comparison)
        else:
            other.append(comparison)

    eligible.sort(key=lambda comparison: (comparison.longest_seconds or 0, comparison.total_seconds or 0))
    return eligible + other

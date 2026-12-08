"""Recommend restaurants between two origins with both travelers' routes."""

import math
from dataclasses import dataclass
from datetime import datetime, timezone

from .amap import AmapServiceError, MapsClient, PlaceResolutionError
from .models import (
    Candidate,
    Place,
    RecommendationReport,
    RouteEstimate,
    ShopRecommendation,
    Traveler,
    TravelMode,
    Venue,
)
from .planner import compare_candidates

DEFAULT_MAX_SHOPS = 20
MAX_SHOPS_LIMIT = 30
DEFAULT_SEARCH_RADIUS = 2000
SEARCH_CENTER_FRACTIONS = (0.2, 0.35, 0.5, 0.65, 0.8)
SEARCH_LIMIT_PER_CENTER = 25


@dataclass(frozen=True)
class RecommendationRequest:
    city: str
    origin_a: str
    origin_b: str
    mode_a: TravelMode = "transit"
    mode_b: TravelMode = "driving"
    dining: str | None = None
    max_shops: int = DEFAULT_MAX_SHOPS
    max_one_way_seconds: int | None = None
    radius_meters: int = DEFAULT_SEARCH_RADIUS
    exclude_restricted: bool = True


def recommend_restaurants(
    maps: MapsClient, request: RecommendationRequest
) -> RecommendationReport:
    """Search restaurants along the A-B line and verify both routes to each."""
    city = request.city.strip()
    if not city:
        raise ValueError("请填写城市。")
    if not 1 <= request.max_shops <= MAX_SHOPS_LIMIT:
        raise ValueError(f"推荐数量应在 1 到 {MAX_SHOPS_LIMIT} 之间。")
    if not 200 <= request.radius_meters <= 5000:
        raise ValueError("搜索半径应在 200 到 5000 米之间。")
    if request.max_one_way_seconds is not None and request.max_one_way_seconds < 0:
        raise ValueError("单程时间上限必须大于或等于零。")

    origin_a = maps.resolve_place(request.origin_a.strip(), city)
    origin_b = maps.resolve_place(request.origin_b.strip(), city)
    if origin_a.city_code != origin_b.city_code:
        raise PlaceResolutionError("请确认两个起点位于同一城市。")

    centers = _search_centers(origin_a, origin_b)
    warnings: list[str] = []
    buckets: list[list[Venue]] = []
    seen: set[str] = set()
    excluded_ids: set[str] = set()
    excluded_restricted = 0
    for center in centers:
        bucket: list[Venue] = []
        try:
            venues = maps.search_places(
                center,
                kind="restaurant",
                keywords=request.dining,
                radius=request.radius_meters,
                limit=SEARCH_LIMIT_PER_CENTER,
            )
        except AmapServiceError as error:
            warnings.append(f"{center.name} 餐厅搜索失败：{error}")
            venues = []
        for venue in venues:
            if request.exclude_restricted and venue.accessibility == "restricted":
                if venue.poi_id not in excluded_ids:
                    excluded_ids.add(venue.poi_id)
                    excluded_restricted += 1
                continue
            if venue.poi_id in seen:
                continue
            seen.add(venue.poi_id)
            bucket.append(venue)
        buckets.append(bucket)

    selected = _round_robin(buckets, request.max_shops)
    traveler_a = Traveler(origin_a, request.mode_a)
    traveler_b = Traveler(origin_b, request.mode_b)
    queried_at = datetime.now(timezone.utc).isoformat()
    if not selected:
        return RecommendationReport(
            queried_at=queried_at,
            traveler_a=traveler_a,
            traveler_b=traveler_b,
            max_one_way_seconds=request.max_one_way_seconds,
            shops=[],
            warnings=warnings,
            search_centers=centers,
            excluded_restricted=excluded_restricted,
        )

    comparisons = compare_candidates(
        traveler_a,
        traveler_b,
        [Candidate(venue.as_place()) for venue in selected],
        maps.route,
        max_one_way_seconds=request.max_one_way_seconds,
    )
    venue_by_place = {venue.as_place(): venue for venue in selected}
    shops = []
    for comparison in comparisons:
        venue = venue_by_place[comparison.candidate.place]
        place = comparison.candidate.place
        duration_a = comparison.route_a.duration_seconds
        duration_b = comparison.route_b.duration_seconds
        difference = (
            abs(duration_a - duration_b)
            if duration_a is not None and duration_b is not None
            else None
        )
        shops.append(
            ShopRecommendation(
                venue=venue,
                route_a=comparison.route_a,
                route_b=comparison.route_b,
                status=comparison.status,
                longest_seconds=comparison.longest_seconds,
                sum_seconds=comparison.total_seconds,
                difference_seconds=difference,
                over_limit_a_seconds=comparison.over_limit_a_seconds,
                over_limit_b_seconds=comparison.over_limit_b_seconds,
                straight_line_a_meters=_straight_line_meters(origin_a, place),
                straight_line_b_meters=_straight_line_meters(origin_b, place),
            )
        )
    shops.sort(key=_shop_sort_key)

    return RecommendationReport(
        queried_at=queried_at,
        traveler_a=traveler_a,
        traveler_b=traveler_b,
        max_one_way_seconds=request.max_one_way_seconds,
        shops=shops,
        warnings=warnings,
        search_centers=centers,
        excluded_restricted=excluded_restricted,
    )


def _search_centers(origin_a: Place, origin_b: Place) -> list[Place]:
    centers = []
    seen: set[tuple[float, float]] = set()
    for index, fraction in enumerate(SEARCH_CENTER_FRACTIONS, start=1):
        longitude = origin_a.longitude + (origin_b.longitude - origin_a.longitude) * fraction
        latitude = origin_a.latitude + (origin_b.latitude - origin_a.latitude) * fraction
        key = (round(longitude, 4), round(latitude, 4))
        if key in seen:
            continue
        seen.add(key)
        centers.append(
            Place(
                name=f"搜索中心 {index}",
                address=f"A 与 B 之间的推荐区域 {index}",
                longitude=longitude,
                latitude=latitude,
                city_code=origin_a.city_code,
            )
        )
    return centers


def _round_robin(buckets: list[list[Venue]], limit: int) -> list[Venue]:
    selected: list[Venue] = []
    index = 0
    while len(selected) < limit and any(len(bucket) > index for bucket in buckets):
        for bucket in buckets:
            if len(selected) >= limit:
                break
            if len(bucket) > index:
                selected.append(bucket[index])
        index += 1
    return selected


def _shop_sort_key(shop: ShopRecommendation) -> tuple[float, float, float]:
    """Default recommendation order: distances balanced for both travelers."""
    distance_a = _display_distance(shop.route_a, shop.straight_line_a_meters)
    distance_b = _display_distance(shop.route_b, shop.straight_line_b_meters)
    difference = abs(distance_a - distance_b)
    longest = max(distance_a, distance_b)
    duration = shop.longest_seconds if shop.longest_seconds is not None else float("inf")
    return difference, longest, float(duration)


def _display_distance(
    route: RouteEstimate, straight_line_meters: int | None
) -> float:
    if route.status != "ok":
        return float("inf")
    if route.distance_meters is not None:
        return float(route.distance_meters)
    if straight_line_meters is not None:
        return float(straight_line_meters)
    return float("inf")


def _straight_line_meters(origin: Place, destination: Place) -> int:
    earth_radius = 6371000
    phi_a = math.radians(origin.latitude)
    phi_b = math.radians(destination.latitude)
    delta_phi = math.radians(destination.latitude - origin.latitude)
    delta_lambda = math.radians(destination.longitude - origin.longitude)
    haversine = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi_a) * math.cos(phi_b) * math.sin(delta_lambda / 2) ** 2
    )
    return round(2 * earth_radius * math.asin(min(1.0, math.sqrt(haversine))))

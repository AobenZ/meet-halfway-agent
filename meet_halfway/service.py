from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from .amap import MapsClient, AmapServiceError, PlaceResolutionError
from .models import (
    Candidate,
    Comparison,
    Itinerary,
    Place,
    Traveler,
    TravelMode,
    VenueKind,
)
from .planner import compare_candidates
from .planning import PlanOptions, VenueSearch, plan_itineraries


@dataclass(frozen=True)
class ComparisonRequest:
    city: str
    origin_a: str
    origin_b: str
    mode_a: TravelMode
    mode_b: TravelMode
    candidates: tuple[str, ...] = ()
    preferred: str | None = None
    max_one_way_seconds: int | None = None


@dataclass(frozen=True)
class UnresolvedCandidate:
    name: str
    proposed: bool
    message: str


@dataclass(frozen=True)
class ComparisonReport:
    queried_at: str
    traveler_a: Traveler
    traveler_b: Traveler
    max_one_way_seconds: int | None
    comparisons: list[Comparison]
    unresolved: list[UnresolvedCandidate]


@dataclass(frozen=True)
class PlanReport:
    comparison: ComparisonReport
    plans: list[Itinerary]


def compare_addresses(maps: MapsClient, request: ComparisonRequest) -> ComparisonReport:
    """Resolve the supplied points and compare both travelers' paths to them."""
    traveler_a, traveler_b, candidates, unresolved, queried_at = _resolve_inputs(maps, request)
    comparisons = compare_candidates(
        traveler_a,
        traveler_b,
        candidates,
        maps.route,
        max_one_way_seconds=request.max_one_way_seconds,
    )
    return ComparisonReport(
        queried_at=queried_at,
        traveler_a=traveler_a,
        traveler_b=traveler_b,
        max_one_way_seconds=request.max_one_way_seconds,
        comparisons=comparisons,
        unresolved=unresolved,
    )


def plan_addresses(
    maps: MapsClient, request: ComparisonRequest, options: PlanOptions
) -> PlanReport:
    """Compare meeting areas, then verify restaurant and activity itineraries."""
    traveler_a, traveler_b, candidates, unresolved, queried_at = _resolve_inputs(
        maps, request, fixed=options.fixed
    )
    comparisons = compare_candidates(
        traveler_a,
        traveler_b,
        candidates,
        maps.route,
        max_one_way_seconds=request.max_one_way_seconds,
    )
    comparison = ComparisonReport(
        queried_at=queried_at,
        traveler_a=traveler_a,
        traveler_b=traveler_b,
        max_one_way_seconds=request.max_one_way_seconds,
        comparisons=comparisons,
        unresolved=unresolved,
    )
    plans = plan_itineraries(
        traveler_a,
        traveler_b,
        comparisons,
        options=options,
        search_venues=_venue_search(maps),
        route=maps.route,
        walk=maps.walk,
        max_one_way_seconds=request.max_one_way_seconds,
    )
    return PlanReport(comparison, plans)


def _resolve_inputs(
    maps: MapsClient, request: ComparisonRequest, *, fixed: bool = False
) -> tuple[Traveler, Traveler, list[Candidate], list[UnresolvedCandidate], str]:
    addresses = dict.fromkeys(request.candidates, False)
    if request.preferred:
        addresses[request.preferred] = True
    if fixed:
        if not request.preferred:
            raise ValueError("固定会合点需要提供一个自选地点。")
        if request.candidates:
            raise ValueError("固定会合点时不接受其他候选地点。")
        addresses = {request.preferred: True}
    if not addresses:
        raise ValueError("请至少提供一个候选会合点。")
    if request.max_one_way_seconds is not None and request.max_one_way_seconds < 0:
        raise ValueError("单程时间上限必须大于或等于零。")

    resolved: dict[str, Place] = {}

    def resolve(address: str) -> Place:
        if address not in resolved:
            resolved[address] = maps.resolve_place(address, request.city)
        return resolved[address]

    origin_a = resolve(request.origin_a)
    origin_b = resolve(request.origin_b)
    if origin_a.city_code != origin_b.city_code:
        raise PlaceResolutionError("请确认两个起点位于同一城市。")

    candidates = []
    unresolved = []
    for address, proposed in addresses.items():
        try:
            place = resolve(address)
            if place.city_code != origin_a.city_code:
                raise PlaceResolutionError("会合点与双方起点不在同一城市。")
            candidates.append(Candidate(place, proposed))
        except (PlaceResolutionError, AmapServiceError) as error:
            unresolved.append(UnresolvedCandidate(address, proposed, str(error)))

    traveler_a = Traveler(origin_a, request.mode_a)
    traveler_b = Traveler(origin_b, request.mode_b)
    queried_at = datetime.now(timezone.utc).isoformat()
    return traveler_a, traveler_b, candidates, unresolved, queried_at


def _venue_search(
    maps: MapsClient,
) -> Callable[[Place, VenueKind, str | None], VenueSearch]:
    def search(center: Place, kind: VenueKind, keywords: str | None) -> VenueSearch:
        radius = 1000 if kind == "restaurant" else 1500
        try:
            venues = maps.search_places(center, kind=kind, keywords=keywords, radius=radius)
        except AmapServiceError as error:
            return VenueSearch(error=str(error))
        return VenueSearch(tuple(venues))

    return search

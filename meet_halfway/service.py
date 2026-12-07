from dataclasses import dataclass
from datetime import datetime, timezone

from .amap import AmapClient, AmapServiceError, PlaceResolutionError
from .models import Candidate, Comparison, Place, Traveler, TravelMode
from .planner import compare_candidates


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


def compare_addresses(maps: AmapClient, request: ComparisonRequest) -> ComparisonReport:
    """Resolve the supplied points and compare both travelers' paths to them."""
    addresses = dict.fromkeys(request.candidates, False)
    if request.preferred:
        addresses[request.preferred] = True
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

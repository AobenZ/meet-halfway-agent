from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from .accessibility import Accessibility


TravelMode = Literal["transit", "driving", "taxi", "walking", "bicycling"]
VenueKind = Literal["restaurant", "activity"]
PlanStatus = Literal[
    "ok",
    "pending",
    "over_limit",
    "over_budget",
    "closed",
    "no_route",
    "upstream_error",
]


@dataclass(frozen=True)
class Place:
    name: str
    address: str
    longitude: float
    latitude: float
    city_code: str


@dataclass(frozen=True)
class PlaceSuggestion:
    suggestion_id: str
    name: str
    district: str
    address: str
    longitude: float
    latitude: float
    typecode: str


@dataclass(frozen=True)
class CityInfo:
    city: str
    province: str
    adcode: str | None = None
    citycode: str | None = None


@dataclass(frozen=True)
class RouteEstimate:
    status: Literal["ok", "no_route", "upstream_error"]
    duration_seconds: int | None = None
    message: str | None = None
    distance_meters: int | None = None


@dataclass(frozen=True)
class Traveler:
    origin: Place
    mode: TravelMode


@dataclass(frozen=True)
class Candidate:
    place: Place
    proposed: bool = False


@dataclass(frozen=True)
class Comparison:
    candidate: Candidate
    route_a: RouteEstimate
    route_b: RouteEstimate
    status: Literal["eligible", "over_limit", "no_route", "upstream_error"]
    longest_seconds: int | None
    total_seconds: int | None
    over_limit_a_seconds: int | None
    over_limit_b_seconds: int | None


@dataclass(frozen=True)
class Venue:
    """A restaurant or activity returned by the map's nearby search."""

    poi_id: str
    name: str
    address: str
    longitude: float
    latitude: float
    city_code: str
    kind: VenueKind
    cost_yuan: float | None = None
    rating: float | None = None
    open_hours: str | None = None
    accessibility: Accessibility = "unknown"

    def as_place(self) -> Place:
        return Place(self.name, self.address, self.longitude, self.latitude, self.city_code)


@dataclass(frozen=True)
class Itinerary:
    """A meeting plan that has been verified against actual restaurant routes."""

    area: Comparison
    status: PlanStatus
    meeting_place: Place
    route_a: RouteEstimate
    route_b: RouteEstimate
    restaurant: Venue | None
    activity: Venue | None
    walk_to_restaurant: RouteEstimate | None
    walk_to_activity: RouteEstimate | None
    dining_start: datetime | None
    dining_end: datetime | None
    activity_start: datetime | None
    activity_end: datetime | None
    total_cost_yuan: float | None
    longest_seconds: int | None
    total_seconds: int | None
    over_limit_a_seconds: int | None
    over_limit_b_seconds: int | None
    plan_id: str
    pending: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShopRecommendation:
    """A restaurant with both travelers' route estimates to it."""

    venue: Venue
    route_a: RouteEstimate
    route_b: RouteEstimate
    status: Literal["eligible", "over_limit", "no_route", "upstream_error"]
    longest_seconds: int | None
    sum_seconds: int | None
    difference_seconds: int | None
    over_limit_a_seconds: int | None
    over_limit_b_seconds: int | None
    straight_line_a_meters: int | None
    straight_line_b_meters: int | None


@dataclass(frozen=True)
class RecommendationReport:
    queried_at: str
    traveler_a: Traveler
    traveler_b: Traveler
    max_one_way_seconds: int | None
    shops: list[ShopRecommendation]
    warnings: list[str]
    search_centers: list[Place]
    excluded_restricted: int = 0

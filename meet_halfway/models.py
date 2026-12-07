from dataclasses import dataclass
from typing import Literal


TravelMode = Literal["transit", "driving"]


@dataclass(frozen=True)
class Place:
    name: str
    address: str
    longitude: float
    latitude: float
    city_code: str


@dataclass(frozen=True)
class RouteEstimate:
    status: Literal["ok", "no_route", "upstream_error"]
    duration_seconds: int | None = None
    message: str | None = None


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

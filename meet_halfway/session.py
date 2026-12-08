"""In-memory planning sessions and per-session map result caching."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .agent import ConversationTurn
from .amap import MapsClient
from .models import (
    CityInfo,
    Place,
    PlaceSuggestion,
    RouteEstimate,
    TravelMode,
    Venue,
    VenueKind,
)
from .planning import PlanOptions
from .service import ComparisonRequest, PlanReport


class CachingMaps:
    """Cache map queries so an edit only re-queries what actually changed."""

    def __init__(self, client: MapsClient) -> None:
        self._client = client
        self._lock = threading.Lock()
        self._places: dict[tuple[str, str], Place] = {}
        self._routes: dict[
            tuple[tuple[float, float, str], tuple[float, float, str], TravelMode],
            RouteEstimate,
        ] = {}
        self._walks: dict[
            tuple[tuple[float, float, str], tuple[float, float, str]], RouteEstimate
        ] = {}
        self._searches: dict[
            tuple[tuple[float, float, str], VenueKind, str, int, int], tuple[Venue, ...]
        ] = {}
        self._stats = {
            name: {"hits": 0, "misses": 0}
            for name in ("resolve_place", "route", "walk", "place_search")
        }

    def reset_stats(self) -> None:
        with self._lock:
            for counts in self._stats.values():
                counts["hits"] = 0
                counts["misses"] = 0

    def stats(self) -> dict[str, dict[str, int]]:
        with self._lock:
            return {name: dict(counts) for name, counts in self._stats.items()}

    def resolve_place(self, address: str, city: str) -> Place:
        key = (address.strip(), city.strip())
        with self._lock:
            cached = self._places.get(key)
        if cached is not None:
            self._record("resolve_place", hit=True)
            return cached

        self._record("resolve_place", hit=False)
        place = self._client.resolve_place(address, city)
        with self._lock:
            self._places[key] = place
        return place

    def suggest_places(
        self, query: str, city: str, *, limit: int = 8
    ) -> list[PlaceSuggestion]:
        return self._client.suggest_places(query, city, limit=limit)

    def reverse_geocode(self, longitude: float, latitude: float) -> CityInfo:
        return self._client.reverse_geocode(longitude, latitude)

    def ip_city(self) -> CityInfo:
        return self._client.ip_city()

    def static_map(self, markers: str, *, size: str = "900*900") -> bytes:
        return self._client.static_map(markers, size=size)

    def route(
        self, origin: Place, destination: Place, mode: TravelMode
    ) -> RouteEstimate:
        key = (self._place_key(origin), self._place_key(destination), mode)
        with self._lock:
            cached = self._routes.get(key)
        if cached is not None:
            self._record("route", hit=True)
            return cached

        self._record("route", hit=False)
        estimate = self._client.route(origin, destination, mode)
        with self._lock:
            self._routes[key] = estimate
        return estimate

    def walk(self, origin: Place, destination: Place) -> RouteEstimate:
        key = (self._place_key(origin), self._place_key(destination))
        with self._lock:
            cached = self._walks.get(key)
        if cached is not None:
            self._record("walk", hit=True)
            return cached

        self._record("walk", hit=False)
        estimate = self._client.walk(origin, destination)
        with self._lock:
            self._walks[key] = estimate
        return estimate

    def search_places(
        self,
        center: Place,
        *,
        kind: VenueKind,
        keywords: str | None = None,
        radius: int = 1000,
        limit: int = 8,
    ) -> list[Venue]:
        key = (self._place_key(center), kind, (keywords or "").strip(), radius, limit)
        with self._lock:
            cached = self._searches.get(key)
        if cached is not None:
            self._record("place_search", hit=True)
            return list(cached)

        self._record("place_search", hit=False)
        venues = tuple(self._client.search_places(
            center, kind=kind, keywords=keywords, radius=radius, limit=limit
        ))
        with self._lock:
            self._searches[key] = venues
        return list(venues)

    @staticmethod
    def _place_key(place: Place) -> tuple[float, float, str]:
        return (round(place.longitude, 6), round(place.latitude, 6), place.city_code)

    def _record(self, name: str, *, hit: bool) -> None:
        with self._lock:
            self._stats[name]["hits" if hit else "misses"] += 1


@dataclass
class PlanSession:
    session_id: str
    request: ComparisonRequest
    options: PlanOptions
    maps: CachingMaps
    version: int = 1
    report: PlanReport | None = None
    selected_plan_id: str | None = None
    last_query_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    turns: list[ConversationTurn] = field(default_factory=list)
    pending_clarification: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False
    )

    def touch(self) -> None:
        self.updated_at = datetime.now(timezone.utc)

    def record_turn(self, turn: ConversationTurn, *, limit: int = 8) -> None:
        self.turns.append(turn)
        if len(self.turns) > limit:
            del self.turns[:-limit]


class SessionStore:
    """Short-lived in-memory sessions, safe for FastAPI's worker threads."""

    def __init__(self, ttl_seconds: int = 6 * 60 * 60) -> None:
        if ttl_seconds < 0:
            raise ValueError("会话有效期不能为负数。")
        self._ttl = timedelta(seconds=ttl_seconds)
        self._sessions: dict[str, PlanSession] = {}
        self._lock = threading.Lock()

    def create(
        self,
        request: ComparisonRequest,
        options: PlanOptions,
        maps: CachingMaps,
    ) -> PlanSession:
        session = PlanSession(
            session_id=uuid.uuid4().hex,
            request=request,
            options=options,
            maps=maps,
        )
        with self._lock:
            self._purge()
            self._sessions[session.session_id] = session
        return session

    def get(self, session_id: str) -> PlanSession | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if self._expired(session):
                del self._sessions[session_id]
                return None
            return session

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def _purge(self) -> None:
        expired = [
            session_id
            for session_id, session in self._sessions.items()
            if self._expired(session)
        ]
        for session_id in expired:
            del self._sessions[session_id]

    def _expired(self, session: PlanSession) -> bool:
        return datetime.now(timezone.utc) - session.updated_at > self._ttl

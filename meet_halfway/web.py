"""FastAPI app for web-based meeting planning and natural-language edits."""

from __future__ import annotations

import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from .agent import (
    AgentContext,
    ConversationTurn,
    EditIntent,
    PlanSummary,
    apply_intent,
    intent_from_mapping,
    parse_edit,
)
from .amap import AmapClient, AmapServiceError, MapsClient, PlaceResolutionError
from .config import DeepSeekConfig, get_amap_key, get_deepseek_config
from .models import Place, TravelMode, Venue
from .planning import PlanOptions
from .recommend import RecommendationRequest, recommend_restaurants
from .service import ComparisonRequest, PlanReport, plan_addresses
from .session import CachingMaps, PlanSession, SessionStore

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_EMPTY_STATS = {
    name: {"hits": 0, "misses": 0}
    for name in ("resolve_place", "route", "walk", "place_search")
}
_PLAN_STATUS_HINTS = {
    "pending": "该方案还有信息待确认。",
    "over_limit": "该方案超出单程时间上限。",
    "over_budget": "该方案超出预算。",
    "closed": "该方案可能不在营业时段。",
    "no_route": "该方案没有可用路线。",
    "upstream_error": "该方案的地图查询暂不可用。",
}

MapsFactory = Callable[[], MapsClient]
DeepSeekFactory = Callable[[], DeepSeekConfig | None]


class PlaceResolveRequest(BaseModel):
    city: str
    query: str

    @field_validator("city", "query")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("城市和地点不能为空。")
        return value


class PlanCreateRequest(BaseModel):
    city: str
    origin_a: str
    mode_a: TravelMode = "transit"
    origin_b: str
    mode_b: TravelMode = "driving"
    candidates: list[str] = Field(default_factory=list)
    preferred: str | None = None
    meet_time: datetime
    budget_yuan: float | None = Field(default=None, ge=0)
    dining: str | None = None
    activity: str | None = None
    max_one_way_minutes: int | None = Field(default=None, ge=0)
    fixed: bool = False

    @field_validator("city", "origin_a", "origin_b")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("城市和起点不能为空。")
        return value

    @field_validator("preferred", "dining", "activity")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("candidates")
    @classmethod
    def _strip_candidates(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value.strip()]

    @model_validator(mode="after")
    def _validate_fixed(self) -> "PlanCreateRequest":
        if self.fixed and not self.preferred:
            raise ValueError("固定会合点需要填写自选地点。")
        if self.fixed and self.candidates:
            raise ValueError("固定会合点时只使用自选地点，不能同时提供其他候选。")
        return self


class RestaurantRecommendRequest(BaseModel):
    city: str
    origin_a: str
    mode_a: TravelMode = "transit"
    origin_b: str
    mode_b: TravelMode = "driving"
    dining: str | None = None
    max_shops: int = Field(default=20, ge=1, le=30)
    max_one_way_minutes: int | None = Field(default=None, ge=0)
    radius_meters: int = Field(default=2000, ge=200, le=5000)
    exclude_restricted: bool = True

    @field_validator("city", "origin_a", "origin_b")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("城市和起点不能为空。")
        return value

    @field_validator("dining")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class PlanEditRequest(BaseModel):
    version: int = Field(ge=1)
    instruction: str | None = None
    changes: dict[str, Any] | None = None

    @field_validator("instruction")
    @classmethod
    def _strip_instruction(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class SelectionRequest(BaseModel):
    version: int = Field(ge=1)
    plan_id: str = Field(min_length=1)
    confirm_pending: bool = False


def create_app(
    *,
    maps_factory: MapsFactory | None = None,
    deepseek_factory: DeepSeekFactory | None = None,
    store: SessionStore | None = None,
) -> FastAPI:
    app = FastAPI(title="会合点 · 双人见面规划", version="0.3")
    sessions = store or SessionStore()
    maps_factory = maps_factory or _default_maps_factory
    deepseek_factory = deepseek_factory or get_deepseek_config

    app.state.store = sessions
    app.state.maps_factory = maps_factory
    app.state.deepseek_factory = deepseek_factory

    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def plan_index() -> FileResponse:
        page = _STATIC_DIR / "plan.html"
        if not page.exists():
            raise HTTPException(status_code=503, detail="网页资源缺失。")
        return FileResponse(page)

    @app.get("/recommend", include_in_schema=False)
    def recommend_index() -> FileResponse:
        page = _STATIC_DIR / "index.html"
        if not page.exists():
            raise HTTPException(status_code=503, detail="网页资源缺失。")
        return FileResponse(page)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/city/detect")
    def detect_city(
        longitude: float | None = None, latitude: float | None = None
    ) -> dict[str, Any]:
        if (longitude is None) != (latitude is None):
            raise HTTPException(status_code=400, detail="经度和纬度需要同时提供。")
        if longitude is not None and not -180 <= longitude <= 180:
            raise HTTPException(status_code=400, detail="经度超出有效范围。")
        if latitude is not None and not -90 <= latitude <= 90:
            raise HTTPException(status_code=400, detail="纬度超出有效范围。")

        client = maps_factory()
        try:
            if longitude is not None and latitude is not None:
                info = client.reverse_geocode(longitude, latitude)
                source = "coordinates"
            else:
                info = client.ip_city()
                source = "ip"
        except AmapServiceError as error:
            raise HTTPException(status_code=502, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        return {**asdict(info), "source": source}

    @app.get("/api/places/suggest")
    def suggest_places(city: str, query: str, limit: int = 8) -> dict[str, Any]:
        city, query = city.strip(), query.strip()
        if not city or not query:
            return {"suggestions": []}
        if not 1 <= limit <= 20:
            raise HTTPException(status_code=400, detail="地点提示数量应在 1 到 20 之间。")
        client = maps_factory()
        try:
            suggestions = client.suggest_places(query, city, limit=limit)
        except AmapServiceError as error:
            raise HTTPException(status_code=502, detail=str(error)) from None
        return {"suggestions": [asdict(item) for item in suggestions]}

    @app.post("/api/recommendations")
    def recommendations(payload: RestaurantRecommendRequest) -> dict[str, Any]:
        client = maps_factory()
        request = RecommendationRequest(
            city=payload.city,
            origin_a=payload.origin_a,
            origin_b=payload.origin_b,
            mode_a=payload.mode_a,
            mode_b=payload.mode_b,
            dining=payload.dining,
            max_shops=payload.max_shops,
            max_one_way_seconds=(
                None
                if payload.max_one_way_minutes is None
                else payload.max_one_way_minutes * 60
            ),
            radius_meters=payload.radius_meters,
            exclude_restricted=payload.exclude_restricted,
        )
        try:
            report = recommend_restaurants(client, request)
        except PlaceResolutionError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        except AmapServiceError as error:
            raise HTTPException(status_code=502, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        return asdict(report)

    @app.post("/api/places/resolve")
    def resolve_place(payload: PlaceResolveRequest) -> dict[str, Any]:
        client = maps_factory()
        try:
            place = client.resolve_place(payload.query, payload.city)
        except PlaceResolutionError as error:
            return {"candidates": [], "message": str(error)}
        except AmapServiceError as error:
            raise HTTPException(status_code=502, detail=str(error)) from None
        return {"candidates": [asdict(place)]}

    @app.post("/api/plans")
    def create_plan(payload: PlanCreateRequest) -> dict[str, Any]:
        client = maps_factory()
        request = _comparison_request(payload)
        options = _plan_options(payload)
        maps = CachingMaps(client)
        maps.reset_stats()
        report = _run_plan(maps, request, options)
        session = sessions.create(request, options, maps)
        session.report = report
        session.last_query_stats = maps.stats()
        return _session_payload(session)

    @app.get("/api/plans/{session_id}")
    def get_plan(session_id: str) -> dict[str, Any]:
        return _session_payload(_get_session(sessions, session_id))

    @app.get("/api/plans/{session_id}/map")
    def plan_map(session_id: str, plan_id: str | None = None) -> Response:
        session = _get_session(sessions, session_id)
        if session.report is None:
            raise HTTPException(status_code=409, detail="当前还没有可显示的地图。")
        markers = _map_markers(session.report, plan_id)
        try:
            image = session.maps.static_map(markers)
        except AmapServiceError as error:
            raise HTTPException(status_code=502, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        return Response(
            content=image,
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/plans/{session_id}/edits")
    def edit_plan(session_id: str, payload: PlanEditRequest) -> dict[str, Any]:
        session = _get_session(sessions, session_id)
        with session.lock:
            if payload.version != session.version:
                raise _version_conflict(session.version)
            if payload.instruction is None and not payload.changes:
                raise HTTPException(
                    status_code=400,
                    detail="请提供自然语言指令或结构化修改。",
                )

            try:
                structured = (
                    intent_from_mapping(payload.changes)
                    if payload.changes
                    else None
                )
            except ValueError as error:
                raise HTTPException(status_code=400, detail=str(error)) from None

            context = _agent_context(session)
            natural = (
                parse_edit(
                    payload.instruction,
                    session.request,
                    session.options,
                    deepseek_factory(),
                    context=context,
                )
                if payload.instruction
                else None
            )
            intents = [intent for intent in (structured, natural) if intent is not None]
            sources = [intent.source for intent in intents]

            new_request, new_options = session.request, session.options
            applied: dict[str, Any] = {}
            clarification = None
            for intent in intents:
                try:
                    new_request, new_options, changes = apply_intent(
                        new_request, new_options, intent
                    )
                except ValueError as error:
                    raise HTTPException(status_code=400, detail=str(error)) from None
                applied.update(changes)
                if intent.clarification:
                    clarification = intent.clarification

            if "deepseek" in sources:
                source = "deepseek"
            elif len(sources) > 1:
                source = "mixed"
            elif sources:
                source = sources[0]
            else:
                source = "structured"

            answer = natural.answer if natural is not None else None
            agent_meta = _agent_meta(natural, source, len(context.plans))

            if not applied:
                final_clarification = clarification
                if not final_clarification and not answer:
                    final_clarification = "没有识别到需要修改的条件，请换一种说法。"
                if final_clarification:
                    session.pending_clarification = final_clarification
                elif answer:
                    session.pending_clarification = None
                if payload.instruction and natural is not None:
                    session.record_turn(
                        ConversationTurn(
                            instruction=payload.instruction,
                            changes={},
                            clarification=final_clarification,
                            answer=answer,
                            source=source,
                        )
                    )
                session.touch()
                return {
                    **_session_payload(session),
                    "query_stats": {name: dict(counts) for name, counts in _EMPTY_STATS.items()},
                    "applied_changes": {},
                    "agent_source": source,
                    "agent_meta": agent_meta,
                    "answer": answer,
                    "clarification": final_clarification,
                }

            maps = session.maps
            maps.reset_stats()
            report = _run_plan(maps, new_request, new_options)
            session.request = new_request
            session.options = new_options
            session.report = report
            session.version += 1
            session.selected_plan_id = None
            session.pending_clarification = None
            session.last_query_stats = maps.stats()
            if payload.instruction and natural is not None:
                session.record_turn(
                    ConversationTurn(
                        instruction=payload.instruction,
                        changes=applied,
                        clarification=clarification,
                        answer=answer,
                        source=source,
                    )
                )
            session.touch()
            return {
                **_session_payload(session),
                "applied_changes": applied,
                "agent_source": source,
                "agent_meta": agent_meta,
                "answer": answer,
                "clarification": clarification,
            }

    @app.post("/api/plans/{session_id}/selection")
    def select_plan(session_id: str, payload: SelectionRequest) -> dict[str, Any]:
        session = _get_session(sessions, session_id)
        with session.lock:
            if payload.version != session.version:
                raise _version_conflict(session.version)
            report = session.report
            if report is None:
                raise HTTPException(status_code=409, detail="当前没有可选择的方案。")

            plan = next(
                (item for item in report.plans if item.plan_id == payload.plan_id),
                None,
            )
            if plan is None:
                raise HTTPException(status_code=404, detail="未找到该方案，请刷新后重试。")
            if plan.status in {"no_route", "upstream_error"}:
                raise HTTPException(
                    status_code=400,
                    detail="该方案没有可用路线，无法选择。",
                )
            if plan.status != "ok" and not payload.confirm_pending:
                items = [*plan.pending, *plan.issues]
                reason = "；".join(items) or _PLAN_STATUS_HINTS.get(
                    plan.status, "该方案有待确认事项。"
                )
                raise HTTPException(
                    status_code=409,
                    detail=f"该方案有待确认事项：{reason}。确认后再选择。",
                )

            session.selected_plan_id = plan.plan_id
            session.touch()
            return {
                "session_id": session.session_id,
                "version": session.version,
                "selected_plan_id": plan.plan_id,
                "selected_plan": asdict(plan),
                "message": "已记录当前行程。",
            }

    return app


def _default_maps_factory() -> MapsClient:
    api_key = get_amap_key()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="请配置 AMAP_WEB_KEY：可填写项目根目录的 .env。",
        )
    return AmapClient(api_key)


def _comparison_request(payload: PlanCreateRequest) -> ComparisonRequest:
    return ComparisonRequest(
        city=payload.city,
        origin_a=payload.origin_a,
        origin_b=payload.origin_b,
        mode_a=payload.mode_a,
        mode_b=payload.mode_b,
        candidates=tuple(payload.candidates),
        preferred=payload.preferred,
        max_one_way_seconds=(
            None
            if payload.max_one_way_minutes is None
            else payload.max_one_way_minutes * 60
        ),
    )


def _plan_options(payload: PlanCreateRequest) -> PlanOptions:
    return PlanOptions(
        meet_time=payload.meet_time,
        budget_yuan=payload.budget_yuan,
        dining=payload.dining,
        activity=payload.activity,
        fixed=payload.fixed,
    )


def _run_plan(
    maps: MapsClient, request: ComparisonRequest, options: PlanOptions
) -> PlanReport:
    try:
        return plan_addresses(maps, request, options)
    except PlaceResolutionError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    except AmapServiceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


def _get_session(sessions: SessionStore, session_id: str) -> PlanSession:
    session = sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="规划会话不存在或已过期。")
    return session


def _version_conflict(current: int) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=f"方案已更新到版本 {current}，请刷新后再操作。",
    )


def _agent_context(session: PlanSession) -> AgentContext:
    return AgentContext(
        plans=tuple(_plan_summaries(session.report, limit=5)),
        selected_plan_id=session.selected_plan_id,
        recent_turns=tuple(session.turns[-5:]),
        pending_clarification=session.pending_clarification,
    )


def _plan_summaries(
    report: PlanReport | None, *, limit: int = 5
) -> list[PlanSummary]:
    if report is None:
        return []
    summaries = []
    for plan in report.plans[:limit]:
        duration_a = plan.route_a.duration_seconds
        duration_b = plan.route_b.duration_seconds
        difference = (
            abs(duration_a - duration_b)
            if duration_a is not None and duration_b is not None
            else None
        )
        summaries.append(
            PlanSummary(
                plan_id=plan.plan_id,
                area=plan.area.candidate.place.name,
                restaurant=(
                    plan.restaurant.name if plan.restaurant is not None else None
                ),
                activity=plan.activity.name if plan.activity is not None else None,
                status=plan.status,
                route_a_seconds=duration_a,
                route_b_seconds=duration_b,
                longest_seconds=plan.longest_seconds,
                difference_seconds=difference,
                total_cost_yuan=plan.total_cost_yuan,
                pending=plan.pending,
                issues=plan.issues,
            )
        )
    return summaries


def _map_markers(report: PlanReport, plan_id: str | None) -> str:
    traveler_a = report.comparison.traveler_a.origin
    traveler_b = report.comparison.traveler_b.origin
    markers = [
        f"mid,0x2F6FB0,A:{traveler_a.longitude:.6f},{traveler_a.latitude:.6f}",
        f"mid,0xD97A2B,B:{traveler_b.longitude:.6f},{traveler_b.latitude:.6f}",
    ]
    selected = None
    for index, plan in enumerate(report.plans[:6], start=1):
        if plan.plan_id == plan_id:
            selected = plan
        place = plan.meeting_place
        color = "0xC96F45" if plan.area.candidate.proposed else "0x146C5F"
        size = "large" if plan.plan_id == plan_id else "mid"
        markers.append(
            f"{size},{color},{index}:{place.longitude:.6f},{place.latitude:.6f}"
        )

    if selected is not None:
        _append_venue_marker(
            markers,
            selected.meeting_place,
            selected.restaurant,
            "餐",
            "0x8A6D3B",
        )
        _append_venue_marker(
            markers,
            selected.meeting_place,
            selected.activity,
            "玩",
            "0x6B5B95",
        )
    return "|".join(markers[:10])


def _append_venue_marker(
    markers: list[str],
    meeting_place: Place,
    venue: Venue | None,
    label: str,
    color: str,
) -> None:
    if venue is None:
        return
    if (
        abs(venue.longitude - meeting_place.longitude) < 1e-6
        and abs(venue.latitude - meeting_place.latitude) < 1e-6
    ):
        return
    markers.append(
        f"mid,{color},{label}:{venue.longitude:.6f},{venue.latitude:.6f}"
    )


def _agent_meta(
    intent: EditIntent | None, source: str, plans_in_context: int
) -> dict[str, Any]:
    if intent is None:
        return {
            "source": source,
            "model": None,
            "latency_ms": 0.0,
            "attempts": 0,
            "fallback_reason": None,
            "prompt_tokens": None,
            "completion_tokens": None,
            "plans_in_context": plans_in_context,
        }
    return {
        "source": source,
        "model": intent.model,
        "latency_ms": intent.latency_ms,
        "attempts": intent.attempts,
        "fallback_reason": intent.fallback_reason,
        "prompt_tokens": intent.prompt_tokens,
        "completion_tokens": intent.completion_tokens,
        "plans_in_context": plans_in_context,
    }


def _session_payload(session: PlanSession) -> dict[str, Any]:
    report = session.report
    return {
        "session_id": session.session_id,
        "version": session.version,
        "request": _request_payload(session.request, session.options),
        "comparison": asdict(report.comparison) if report is not None else None,
        "plans": [asdict(plan) for plan in report.plans] if report is not None else [],
        "selected_plan_id": session.selected_plan_id,
        "query_stats": session.last_query_stats,
        "conversation": [
            {
                "instruction": turn.instruction,
                "changes": turn.changes,
                "clarification": turn.clarification,
                "answer": turn.answer,
                "source": turn.source,
            }
            for turn in session.turns[-5:]
        ],
    }


def _request_payload(
    request: ComparisonRequest, options: PlanOptions
) -> dict[str, Any]:
    return {
        "city": request.city,
        "origin_a": request.origin_a,
        "origin_b": request.origin_b,
        "mode_a": request.mode_a,
        "mode_b": request.mode_b,
        "candidates": list(request.candidates),
        "preferred": request.preferred,
        "meet_time": options.meet_time.isoformat(),
        "budget_yuan": options.budget_yuan,
        "dining": options.dining,
        "activity": options.activity,
        "max_one_way_minutes": (
            None
            if request.max_one_way_seconds is None
            else request.max_one_way_seconds // 60
        ),
        "fixed": options.fixed,
    }


def main() -> None:
    import uvicorn

    host = os.environ.get("MEET_HALFWAY_HOST", "127.0.0.1").strip() or "127.0.0.1"
    raw_port = os.environ.get("MEET_HALFWAY_PORT", "8000").strip() or "8000"
    try:
        port = int(raw_port)
    except ValueError:
        raise SystemExit("MEET_HALFWAY_PORT 应为整数。") from None
    uvicorn.run(app, host=host, port=port)


app = create_app()


if __name__ == "__main__":
    main()

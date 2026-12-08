"""Resolve places and estimate travel time with the AMap Web Service."""

import json
import math
import re
from http.client import HTTPException
from typing import Protocol
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from .accessibility import classify_accessibility
from .models import (
    CityInfo,
    Place,
    PlaceSuggestion,
    RouteEstimate,
    TravelMode,
    Venue,
    VenueKind,
)


_BASE_URL = "https://restapi.amap.com"
_MUNICIPALITIES = {"北京市", "上海市", "天津市", "重庆市"}
_RESTAURANT_TYPES = "050000"
_ACTIVITY_TYPES = "080000|110000|140000"
_BROAD_LEVELS = {"国家", "省", "市", "区县", "开发区", "乡镇", "村庄"}
_NO_ROUTE_CODES = {"20801", "20802", "20803"}
_KEY_ERROR_CODES = {"10001", "10002", "10005", "10006", "10007", "10008", "10009", "10012"}
_LIMIT_ERROR_CODES = {"10003", "10004", "10014", "10019", "10020", "10021", "10022", "10023", "40000"}


class PlaceResolutionError(ValueError):
    """A query did not identify one usable place in the requested city."""


class AmapServiceError(RuntimeError):
    """AMap could not serve the request or sent an invalid response."""


class MapsClient(Protocol):
    """The map operations used by the comparison and planning services."""

    def resolve_place(self, address: str, city: str) -> Place: ...

    def suggest_places(
        self, query: str, city: str, *, limit: int = 8
    ) -> list[PlaceSuggestion]: ...

    def reverse_geocode(self, longitude: float, latitude: float) -> CityInfo: ...

    def ip_city(self) -> CityInfo: ...

    def static_map(self, markers: str, *, size: str = "900*900") -> bytes: ...

    def route(
        self, origin: Place, destination: Place, mode: TravelMode
    ) -> RouteEstimate: ...

    def walk(self, origin: Place, destination: Place) -> RouteEstimate: ...

    def search_places(
        self,
        center: Place,
        *,
        kind: VenueKind,
        keywords: str | None = None,
        radius: int = 1000,
        limit: int = 8,
    ) -> list[Venue]: ...


class AmapClient:
    def __init__(self, api_key: str, *, timeout: float = 10) -> None:
        self._api_key = api_key.strip()
        if not self._api_key:
            raise ValueError("请配置高德 Web 服务 API Key。")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("高德请求超时时间必须为正数。")
        self._timeout = timeout

    def resolve_place(self, address: str, city: str) -> Place:
        address, city = address.strip(), city.strip()
        if not address or not city:
            raise PlaceResolutionError("请填写城市与具体地址，可使用公开地标或地铁站。")

        payload = self._get_json("/v3/geocode/geo", {"address": address, "city": city})
        if str(payload.get("status")) != "1":
            raise _service_error(payload)

        geocodes = payload.get("geocodes")
        count = str(payload.get("count", ""))
        if (geocodes == [] and count in {"", "0"}) or (geocodes is None and count == "0"):
            raise PlaceResolutionError("未找到地址，请检查城市并补充区名、门牌号或地标全名。")
        if (
            not isinstance(geocodes, list)
            or not geocodes
            or not all(isinstance(item, dict) for item in geocodes)
        ):
            raise AmapServiceError("高德返回的地理编码结果格式异常。")

        in_city = [item for item in geocodes if _matches_city(item, city)]
        if not in_city:
            raise PlaceResolutionError("结果未匹配所选城市，请核对城市并填写更具体的地址。")

        precise = [item for item in in_city if _text(item.get("level")) not in _BROAD_LEVELS]
        if not precise:
            raise PlaceResolutionError("地址只匹配到较大的行政区域，请补充门牌号、地标或地铁站。")
        if len(precise) > 1:
            raise PlaceResolutionError("同城匹配到多个地点，请补充区名、门牌号或地铁出口。")

        match = precise[0]
        city_code = _text(match.get("citycode"))
        location = _text(match.get("location"))
        try:
            longitude, latitude = map(float, location.split(","))
        except ValueError:
            raise PlaceResolutionError("该地点缺少有效坐标，请更换具体地址或公开地标。") from None
        if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
            raise PlaceResolutionError("该地点的坐标超出有效范围，请更换具体地址或公开地标。")
        if not re.fullmatch(r"[0-9]{3,4}", city_code):
            raise PlaceResolutionError("该地点缺少有效城市编码，请使用城市内的明确地址或公开地标。")

        return Place(
            name=address,
            address=_text(match.get("formatted_address")) or address,
            longitude=longitude,
            latitude=latitude,
            city_code=city_code,
        )

    def suggest_places(
        self, query: str, city: str, *, limit: int = 8
    ) -> list[PlaceSuggestion]:
        """Return map-backed place suggestions for an origin field."""
        query, city = query.strip(), city.strip()
        if not query or not city:
            return []
        if not 1 <= limit <= 20:
            raise ValueError("地点提示数量应在 1 到 20 之间。")

        payload = self._get_json(
            "/v3/assistant/inputtips",
            {
                "keywords": query,
                "city": city,
                "citylimit": "true",
                "datatype": "poi",
            },
        )
        if str(payload.get("status")) != "1":
            raise _service_error(payload)

        tips = payload.get("tips")
        if tips is None or tips == []:
            return []
        if not isinstance(tips, list) or not all(isinstance(item, dict) for item in tips):
            raise AmapServiceError("高德返回的地点提示格式异常。")

        suggestions = []
        for item in tips:
            suggestion = _suggestion(item)
            if suggestion is not None:
                suggestions.append(suggestion)
            if len(suggestions) >= limit:
                break
        return suggestions

    def reverse_geocode(self, longitude: float, latitude: float) -> CityInfo:
        location = _format_location(longitude, latitude)
        payload = self._get_json(
            "/v3/geocode/regeo",
            {"location": location, "extensions": "base"},
        )
        if str(payload.get("status")) != "1":
            raise _service_error(payload)

        regeocode = payload.get("regeocode")
        if not isinstance(regeocode, dict):
            raise AmapServiceError("高德返回的逆地理编码结果格式异常。")
        component = regeocode.get("addressComponent")
        if not isinstance(component, dict):
            raise AmapServiceError("高德返回的逆地理编码结果缺少行政区信息。")

        city = _text(component.get("city")) or _text(component.get("province"))
        if not city:
            raise AmapServiceError("高德未能根据坐标确定城市。")
        return CityInfo(
            city=_short_city(city),
            province=_text(component.get("province")),
            adcode=_text(component.get("adcode")) or None,
            citycode=_text(component.get("citycode")) or None,
        )

    def ip_city(self) -> CityInfo:
        payload = self._get_json("/v3/ip", {})
        if str(payload.get("status")) != "1":
            raise _service_error(payload)

        city = _text(payload.get("city")) or _text(payload.get("province"))
        if not city:
            raise AmapServiceError("高德未能根据网络位置确定城市。")
        return CityInfo(
            city=_short_city(city),
            province=_text(payload.get("province")),
            adcode=_text(payload.get("adcode")) or None,
            citycode=_text(payload.get("citycode")) or None,
        )

    def static_map(self, markers: str, *, size: str = "900*900") -> bytes:
        if not markers.strip():
            raise ValueError("静态地图至少需要一个标记点。")
        if not re.fullmatch(r"\d{2,4}\*\d{2,4}", size):
            raise ValueError("静态地图尺寸格式应为 宽*高。")

        query = urlencode(
            {
                "markers": markers,
                "size": size,
                "scale": "2",
                "key": self._api_key,
            }
        )
        try:
            with urlopen(
                f"{_BASE_URL}/v3/staticmap?{query}", timeout=self._timeout
            ) as response:
                content_type = response.headers.get_content_type()
                body = response.read()
        except HTTPError as error:
            status = error.code
            error.close()
            raise AmapServiceError(
                f"高德静态地图请求失败（状态码 {status}）。"
            ) from None
        except (OSError, HTTPException):
            raise AmapServiceError("高德静态地图连接失败或超时，请检查网络后重试。") from None

        if not body:
            raise AmapServiceError("高德静态地图返回为空。")
        if not content_type.startswith("image/"):
            try:
                payload = json.loads(body)
            except ValueError:
                raise AmapServiceError("高德静态地图返回了无法读取的响应。") from None
            if isinstance(payload, dict):
                raise _service_error(payload)
            raise AmapServiceError("高德静态地图返回了无法读取的响应。")
        return body

    def route(self, origin: Place, destination: Place, mode: TravelMode) -> RouteEstimate:
        if mode not in {"transit", "driving", "taxi", "walking", "bicycling"}:
            raise ValueError("交通方式应为 transit、driving、taxi、walking 或 bicycling。")
        params = {
            "origin": _coordinates(origin),
            "destination": _coordinates(destination),
            "show_fields": "cost",
        }
        if origin.city_code == destination.city_code and params["origin"] == params["destination"]:
            return RouteEstimate(status="ok", duration_seconds=0)
        if mode == "transit":
            params.update(city1=origin.city_code, city2=destination.city_code)
            return self._direction("/v5/direction/transit/integrated", params, "transits")
        if mode in {"driving", "taxi"}:
            return self._direction("/v5/direction/driving", params, "paths")
        if mode == "walking":
            return self._direction(
                "/v5/direction/walking", params, "paths", allow_plain_duration=True
            )
        return self._direction(
            "/v5/direction/bicycling", params, "paths", allow_plain_duration=True
        )

    def walk(self, origin: Place, destination: Place) -> RouteEstimate:
        params = {
            "origin": _coordinates(origin),
            "destination": _coordinates(destination),
            "show_fields": "cost",
        }
        if params["origin"] == params["destination"]:
            return RouteEstimate(status="ok", duration_seconds=0)
        return self._direction(
            "/v5/direction/walking", params, "paths", allow_plain_duration=True
        )

    def search_places(
        self,
        center: Place,
        *,
        kind: VenueKind,
        keywords: str | None = None,
        radius: int = 1000,
        limit: int = 8,
    ) -> list[Venue]:
        """Search restaurants or activities around a meeting point."""
        if kind not in {"restaurant", "activity"}:
            raise ValueError("地点类别应为 restaurant 或 activity。")
        if not 1 <= radius <= 50000:
            raise ValueError("周边搜索半径应在 1 到 50000 米之间。")
        if not 1 <= limit <= 25:
            raise ValueError("周边搜索结果数量应在 1 到 25 之间。")

        params = {
            "location": _coordinates(center),
            "radius": str(radius),
            "types": _RESTAURANT_TYPES if kind == "restaurant" else _ACTIVITY_TYPES,
            "show_fields": "business",
            "page_size": str(limit),
            "sortrule": "distance",
        }
        keywords = keywords.strip() if keywords else ""
        if keywords:
            params["keywords"] = keywords

        payload = self._get_json("/v5/place/around", params)
        if str(payload.get("status")) != "1":
            raise _service_error(payload)

        pois = payload.get("pois")
        if pois is None or pois == []:
            return []
        if not isinstance(pois, list) or not all(isinstance(item, dict) for item in pois):
            raise AmapServiceError("高德返回的地点搜索结果格式异常。")

        venues = []
        for item in pois:
            venue = _venue(item, center.city_code, kind)
            if venue is not None:
                venues.append(venue)
        return venues

    def _direction(
        self,
        endpoint: str,
        params: dict[str, str],
        alternatives_field: str,
        *,
        allow_plain_duration: bool = False,
    ) -> RouteEstimate:
        try:
            payload = self._get_json(endpoint, params)
            if str(payload.get("status")) != "1":
                if str(payload.get("infocode")) in _NO_ROUTE_CODES:
                    return RouteEstimate(status="no_route", message="高德未找到适用路线，可更换候选地点。")
                raise _service_error(payload)

            route = payload.get("route")
            if not isinstance(route, dict) and route is not None and route != []:
                raise AmapServiceError("高德返回的路线结果格式异常。")
            alternatives = route.get(alternatives_field) if isinstance(route, dict) else None
            count = str(payload.get("count", ""))
            if (alternatives == [] and count in {"", "0"}) or (alternatives is None and count == "0"):
                return RouteEstimate(status="no_route", message="高德未返回该交通方式的路线。")
            if not isinstance(alternatives, list):
                raise AmapServiceError("高德返回的路线结果格式异常。")

            choices = []
            for item in alternatives:
                duration = _duration(item, allow_plain=allow_plain_duration)
                if duration is not None:
                    choices.append((duration, _distance(item)))
            if not choices:
                raise AmapServiceError("高德返回的路线缺少有效耗时。")

            duration, distance = min(choices, key=lambda choice: choice[0])
            if distance is None and isinstance(route, dict):
                distance = _distance(route)
            return RouteEstimate(
                status="ok",
                duration_seconds=duration,
                distance_meters=distance,
            )
        except AmapServiceError as error:
            return RouteEstimate(status="upstream_error", message=str(error))

    def _get_json(self, endpoint: str, params: dict[str, str]) -> dict:
        query = urlencode(params | {"key": self._api_key, "output": "json"})
        try:
            with urlopen(f"{_BASE_URL}{endpoint}?{query}", timeout=self._timeout) as response:
                payload = json.load(response)
        except HTTPError as error:
            status = error.code
            error.close()
            raise AmapServiceError(f"高德 HTTP 请求失败（状态码 {status}），请核对配置或稍后重试。") from None
        except (OSError, HTTPException):
            raise AmapServiceError("高德连接失败或超时，请检查网络后重试。") from None
        except ValueError:
            raise AmapServiceError("高德返回了无法读取的 JSON。") from None

        if not isinstance(payload, dict):
            raise AmapServiceError("高德响应格式异常。")
        return payload


def _matches_city(item: dict, city: str) -> bool:
    city_name = _text(item.get("city"))
    province = _text(item.get("province"))
    if not city_name and province in _MUNICIPALITIES:
        city_name = province
    if re.fullmatch(r"[0-9]{3,4}", city):
        return city == _text(item.get("citycode"))
    if re.fullmatch(r"[0-9]{6}", city):
        adcode = _text(item.get("adcode"))
        if city.endswith("0000"):
            return city_name in _MUNICIPALITIES and adcode.startswith(city[:2])
        return adcode.startswith(city[:4]) if city.endswith("00") else adcode == city
    return city.removesuffix("市") == city_name.removesuffix("市")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _coordinates(place: Place) -> str:
    return f"{place.longitude:.6f},{place.latitude:.6f}"


def _format_location(longitude: float, latitude: float) -> str:
    if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        raise ValueError("坐标超出有效范围。")
    return f"{longitude:.6f},{latitude:.6f}"


def _short_city(city: str) -> str:
    if city.endswith("市") and len(city) > 1:
        return city[:-1]
    return city


def _duration(item: object, *, allow_plain: bool = False) -> int | None:
    cost = item.get("cost") if isinstance(item, dict) else None
    value = cost.get("duration") if isinstance(cost, dict) else None
    if value is None and allow_plain and isinstance(item, dict):
        # v5 walking puts duration beside cost; cost is preferred when both exist.
        value = item.get("duration")
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _distance(item: object) -> int | None:
    value = item.get("distance") if isinstance(item, dict) else None
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _suggestion(item: dict) -> PlaceSuggestion | None:
    name = _text(item.get("name"))
    location = _text(item.get("location"))
    if not name or not location:
        return None
    try:
        longitude, latitude = map(float, location.split(","))
    except ValueError:
        return None
    if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        return None

    district = _text(item.get("district"))
    return PlaceSuggestion(
        suggestion_id=_text(item.get("id")) or f"{name}@{longitude:.6f},{latitude:.6f}",
        name=name,
        district=district,
        address=_text(item.get("address")) or district,
        longitude=longitude,
        latitude=latitude,
        typecode=_text(item.get("typecode")),
    )


def _venue(item: dict, city_code: str, kind: VenueKind) -> Venue | None:
    name = _text(item.get("name"))
    location = _text(item.get("location"))
    if not name or not location:
        return None
    try:
        longitude, latitude = map(float, location.split(","))
    except ValueError:
        return None
    if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        return None

    business_value = item.get("business")
    business = business_value if isinstance(business_value, dict) else {}
    biz_ext_value = item.get("biz_ext")
    biz_ext = biz_ext_value if isinstance(biz_ext_value, dict) else {}
    # v5 returns cost/rating inside ``business``; keep the v3 ``biz_ext`` fallback.
    cost_yuan = _number(business.get("cost"))
    if cost_yuan is None:
        cost_yuan = _number(biz_ext.get("cost"))
    rating = _number(business.get("rating"))
    if rating is None:
        rating = _number(biz_ext.get("rating"))
    address = _text(item.get("address")) or name
    return Venue(
        poi_id=_text(item.get("id")) or f"{name}@{longitude:.6f},{latitude:.6f}",
        name=name,
        address=address,
        longitude=longitude,
        latitude=latitude,
        city_code=city_code,
        kind=kind,
        cost_yuan=cost_yuan,
        rating=rating,
        open_hours=_text(business.get("opentime_week")) or _text(business.get("opentime_today")) or None,
        accessibility=classify_accessibility(name, address),
    )


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _service_error(payload: dict) -> AmapServiceError:
    code = str(payload.get("infocode"))
    if code in _KEY_ERROR_CODES:
        return AmapServiceError("高德鉴权失败，请核对 Web 服务 Key 和访问限制。")
    if code in _LIMIT_ERROR_CODES:
        return AmapServiceError("高德请求达到限额，请检查服务配额或稍后重试。")
    return AmapServiceError("高德未能完成查询，请核对服务配置或稍后重试。")

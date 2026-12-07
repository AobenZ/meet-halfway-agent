import argparse
from dataclasses import asdict
from datetime import date, datetime, timedelta
import json
import math
import sys

from .amap import AmapClient, AmapServiceError
from .config import get_amap_key
from .models import Itinerary, RouteEstimate
from .planning import PlanOptions
from .service import (
    ComparisonReport,
    ComparisonRequest,
    compare_addresses,
    plan_addresses,
)


MODE_LABELS = {
    "transit": "公共交通",
    "driving": "驾车",
    "taxi": "打车",
    "bicycling": "骑行",
    "walking": "步行",
}
COMPARISON_LABELS = {
    "eligible": "符合当前条件",
    "over_limit": "超出单程上限",
    "no_route": "无可用路线",
    "upstream_error": "地图查询暂不可用",
}
PLAN_STATUS_LABELS = {
    "ok": "符合当前条件",
    "pending": "待确认",
    "over_limit": "超出单程上限",
    "over_budget": "超出预算",
    "closed": "预计不在营业时段",
    "no_route": "无可用路线",
    "upstream_error": "地图查询暂不可用",
}


def _nonempty(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("请输入非空的城市或地点。")
    return value.strip()


def _meet_time(value: str) -> datetime:
    for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(value, pattern)
        except ValueError:
            continue
    raise argparse.ArgumentTypeError("见面时间格式应为 YYYY-MM-DD HH:MM。")


def _budget(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("预算应为数字。") from None
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("预算必须大于或等于零。")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m meet_halfway",
        description="查询同城两个人到会合点的路线估时，并可生成用餐与活动方案。",
    )
    parser.add_argument("--city", required=True, type=_nonempty, help="例如上海。")
    parser.add_argument("--origin-a", required=True, type=_nonempty, help="A 的出发地点。")
    parser.add_argument("--origin-b", required=True, type=_nonempty, help="B 的出发地点。")
    parser.add_argument("--mode-a", required=True, choices=MODE_LABELS, help="A 的交通方式。")
    parser.add_argument("--mode-b", required=True, choices=MODE_LABELS, help="B 的交通方式。")
    parser.add_argument("--candidate", action="append", default=[], type=_nonempty, help="候选会合点，可重复传入。")
    parser.add_argument("--preferred", type=_nonempty, help="用户提议的会合点，结果会标明来源。")
    parser.add_argument("--max-one-way-minutes", type=int, help="分别适用于双方的单程时间上限。")
    parser.add_argument(
        "--meet-time",
        type=_meet_time,
        help="见面日期和时间，例如 2026-12-12 18:30；提供后生成用餐与活动方案。",
    )
    parser.add_argument("--budget", type=_budget, help="每人餐饮与活动预算（元）。")
    parser.add_argument("--dining", type=_nonempty, help="餐饮偏好关键词，例如 火锅、日料。")
    parser.add_argument("--activity", type=_nonempty, help="饭后活动偏好关键词，例如 桌游、公园。")
    parser.add_argument(
        "--fixed",
        action="store_true",
        help="把 --preferred 设为固定会合点，在周边寻找餐厅与活动。",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON，用时单位为秒。")
    return parser


def _format_duration(seconds: int) -> str:
    minutes, remainder = divmod(seconds, 60)
    return f"{minutes} 分 {remainder} 秒"


def _format_leg(route: RouteEstimate, excess: int | None) -> str:
    if route.duration_seconds is None:
        return route.message or COMPARISON_LABELS.get(route.status, "地图未返回可用的估时")
    result = _format_duration(route.duration_seconds)
    if excess is not None:
        result += f"，超出上限 {_format_duration(excess)}"
    return result


def _format_yuan(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _cost_label(cost: float | None) -> str:
    return "人均价格待确认" if cost is None else f"人均 {_format_yuan(cost)} 元"


def _hours_label(text: str | None) -> str:
    return f"营业 {text}" if text else "营业时间待确认"


def _clock(value: datetime, meet_date: date) -> str:
    if value.date() == meet_date:
        return value.strftime("%H:%M")
    return value.strftime("%m-%d %H:%M")


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"无法序列化 {type(value).__name__}。")


def _print_comparison(report: ComparisonReport) -> None:
    print("高德路线估时 · 以查询时的结果为准")
    origin_a = report.traveler_a.origin
    origin_b = report.traveler_b.origin
    print(f"A  {origin_a.address}（{MODE_LABELS[report.traveler_a.mode]}）")
    print(f"B  {origin_b.address}（{MODE_LABELS[report.traveler_b.mode]}）")
    if report.max_one_way_seconds is not None:
        print(f"双方的单程上限为 {_format_duration(report.max_one_way_seconds)}")
    for comparison in report.comparisons:
        place = comparison.candidate.place
        flag = " · 用户提议" if comparison.candidate.proposed else ""
        print(f"\n{place.name}{flag} · {COMPARISON_LABELS[comparison.status]}")
        print(f"  地点  {place.address}")
        print(f"  A  {_format_leg(comparison.route_a, comparison.over_limit_a_seconds)}")
        print(f"  B  {_format_leg(comparison.route_b, comparison.over_limit_b_seconds)}")
        if comparison.longest_seconds is not None and comparison.total_seconds is not None:
            longest = _format_duration(comparison.longest_seconds)
            total = _format_duration(comparison.total_seconds)
            print(f"  最长单程 {longest} · 两人合计 {total}")
    for entry in report.unresolved:
        flag = " · 用户提议" if entry.proposed else ""
        print(f"\n{entry.name}{flag} · 暂无法核对")
        print(f"  {entry.message}")


def _print_plan(index: int, itinerary: Itinerary, meet_date: date) -> None:
    area = itinerary.area.candidate.place
    flag = " · 用户提议" if itinerary.area.candidate.proposed else ""
    print(f"\n方案 {index} · {area.name}{flag} · {PLAN_STATUS_LABELS[itinerary.status]}")
    print(f"  会合点  {itinerary.meeting_place.address}")
    print(f"  A  {_format_leg(itinerary.route_a, itinerary.over_limit_a_seconds)}")
    print(f"  B  {_format_leg(itinerary.route_b, itinerary.over_limit_b_seconds)}")

    restaurant = itinerary.restaurant
    activity = itinerary.activity
    if restaurant is not None:
        print(f"  餐厅  {restaurant.name} · {_cost_label(restaurant.cost_yuan)} · {_hours_label(restaurant.open_hours)}")
    if activity is not None:
        print(f"  活动  {activity.name} · {_cost_label(activity.cost_yuan)} · {_hours_label(activity.open_hours)}")

    walk_to_restaurant = itinerary.walk_to_restaurant
    if (
        walk_to_restaurant is not None
        and walk_to_restaurant.duration_seconds is not None
        and itinerary.dining_start is not None
    ):
        walk_start = itinerary.dining_start - timedelta(seconds=walk_to_restaurant.duration_seconds)
        target = restaurant.name if restaurant is not None else "餐厅"
        print(
            f"  {_clock(walk_start, meet_date)}–{_clock(itinerary.dining_start, meet_date)}"
            f"  从会合点步行到{target}"
        )

    if restaurant is not None and itinerary.dining_start and itinerary.dining_end:
        print(
            f"  {_clock(itinerary.dining_start, meet_date)}–{_clock(itinerary.dining_end, meet_date)}"
            f"  在{restaurant.name}用餐"
        )

    walk_to_activity = itinerary.walk_to_activity
    if (
        walk_to_activity is not None
        and walk_to_activity.duration_seconds is not None
        and itinerary.dining_end is not None
        and itinerary.activity_start is not None
    ):
        target = activity.name if activity is not None else "活动场所"
        print(
            f"  {_clock(itinerary.dining_end, meet_date)}–{_clock(itinerary.activity_start, meet_date)}"
            f"  步行到{target}"
        )

    if activity is not None and itinerary.activity_start and itinerary.activity_end:
        print(
            f"  {_clock(itinerary.activity_start, meet_date)}–{_clock(itinerary.activity_end, meet_date)}"
            f"  在{activity.name}活动"
        )

    if itinerary.total_cost_yuan is not None:
        print(f"  预计人均 {_format_yuan(itinerary.total_cost_yuan)} 元")
    else:
        print("  预计人均费用 待确认")

    for item in itinerary.pending:
        print(f"  待确认  {item}")
    for item in itinerary.issues:
        print(f"  说明  {item}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_one_way_minutes is not None and args.max_one_way_minutes < 0:
        parser.error("单程时间上限必须大于或等于零。")

    if not args.candidate and not args.preferred:
        parser.error("请至少提供一个 --candidate 或 --preferred 会合点。")
    if args.fixed and not args.preferred:
        parser.error("使用 --fixed 时需要通过 --preferred 指定固定会合点。")
    if args.fixed and args.candidate:
        parser.error("使用 --fixed 时只使用 --preferred，请勿同时传入 --candidate。")

    planning = args.meet_time is not None
    if not planning and (args.budget is not None or args.dining or args.activity or args.fixed):
        parser.error("生成用餐与活动方案需要同时提供 --meet-time。")

    api_key = get_amap_key()
    if not api_key:
        print(
            "请配置 AMAP_WEB_KEY：可填写项目根目录的 .env，或设置同名环境变量。",
            file=sys.stderr,
        )
        return 1

    cap = args.max_one_way_minutes
    limit = cap * 60 if cap is not None else None
    request = ComparisonRequest(
        city=args.city,
        origin_a=args.origin_a,
        origin_b=args.origin_b,
        mode_a=args.mode_a,
        mode_b=args.mode_b,
        candidates=tuple(args.candidate),
        preferred=args.preferred,
        max_one_way_seconds=limit,
    )

    plans: list[Itinerary] = []
    try:
        client = AmapClient(api_key)
        if planning:
            options = PlanOptions(
                meet_time=args.meet_time,
                budget_yuan=args.budget,
                dining=args.dining,
                activity=args.activity,
                fixed=args.fixed,
            )
            plan_report = plan_addresses(client, request, options)
            report = plan_report.comparison
            plans = plan_report.plans
        else:
            report = compare_addresses(client, request)
    except (ValueError, AmapServiceError) as error:
        print(str(error), file=sys.stderr)
        return 1

    if args.json:
        if planning:
            payload = {
                "source": "amap",
                "comparison": asdict(report),
                "plans": [asdict(plan) for plan in plans],
            }
        else:
            payload = {"source": "amap", **asdict(report)}
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default))
    else:
        _print_comparison(report)
        if planning:
            meet_date = args.meet_time.date()
            if plans:
                for index, itinerary in enumerate(plans, start=1):
                    _print_plan(index, itinerary, meet_date)
            else:
                print("\n没有可生成方案的会合点。")

    return 0 if any(comparison.status != "upstream_error" for comparison in report.comparisons) else 1

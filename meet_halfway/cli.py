import argparse
from dataclasses import asdict
import json
import os
import sys

from .amap import AmapClient, AmapServiceError
from .models import RouteEstimate
from .service import ComparisonRequest, compare_addresses


MODE_LABELS = {"transit": "公共交通", "driving": "驾车"}
COMPARISON_LABELS = {
    "eligible": "符合当前条件",
    "over_limit": "超出单程上限",
    "no_route": "无可用路线",
    "upstream_error": "地图查询暂不可用",
}


def _nonempty(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("请输入非空的城市或地点。")
    return value.strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m meet_halfway", description="查询同城两个人到会合点的路线估时。",
    )
    parser.add_argument("--city", required=True, type=_nonempty, help="例如上海。")
    parser.add_argument("--origin-a", required=True, type=_nonempty, help="A 的出发地点。")
    parser.add_argument("--origin-b", required=True, type=_nonempty, help="B 的出发地点。")
    parser.add_argument("--mode-a", required=True, choices=MODE_LABELS, help="A 的交通方式。")
    parser.add_argument("--mode-b", required=True, choices=MODE_LABELS, help="B 的交通方式。")
    parser.add_argument("--candidate", action="append", default=[], type=_nonempty, help="候选会合点，可重复传入。")
    parser.add_argument("--preferred", type=_nonempty, help="用户提议的会合点，结果会标明来源。")
    parser.add_argument("--max-one-way-minutes", type=int, help="分别适用于双方的单程时间上限。")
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


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_one_way_minutes is not None and args.max_one_way_minutes < 0:
        parser.error("单程时间上限必须大于或等于零。")

    if not args.candidate and not args.preferred:
        parser.error("请至少提供一个 --candidate 或 --preferred 会合点。")

    api_key = os.environ.get("AMAP_WEB_KEY", "").strip()
    if not api_key:
        print("请设置 AMAP_WEB_KEY 为高德 Web 服务 Key。", file=sys.stderr)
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
    try:
        report = compare_addresses(AmapClient(api_key), request)
    except (ValueError, AmapServiceError) as error:
        print(str(error), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"source": "amap", **asdict(report)}, ensure_ascii=False, indent=2))
    else:
        print("高德路线估时 · 以查询时的结果为准")
        origin_a = report.traveler_a.origin
        origin_b = report.traveler_b.origin
        origin_a_mode = MODE_LABELS[args.mode_a]
        origin_b_mode = MODE_LABELS[args.mode_b]
        print(f"A  {origin_a.address}（{origin_a_mode}）")
        print(f"B  {origin_b.address}（{origin_b_mode}）")
        if limit is not None:
            print(f"双方的单程上限为 {_format_duration(limit)}")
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

    return 0 if any(comparison.status != "upstream_error" for comparison in report.comparisons) else 1

import logging

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp_server.config import Settings
from mcp_server.domain.planner import plan_outing_async
from mcp_server.domain.reviser import revise_outing_async
from mcp_server.models import Course, CoursePlan, Stop, WeatherInfo

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
settings = Settings.from_env()
mcp = FastMCP("오늘뭐해?", host=settings.mcp_host, port=settings.mcp_port, stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(
    enable_dns_rebinding_protection=False,
))


STATIC_DISCLAIMERS = {
    "식사·카페 등 메뉴에 따라 달라지는 비용은 업종별 추정 범위이며 실제 금액과 다를 수 있습니다.",
    "영업시간·휴무·행사 일정은 공공데이터 기준이므로 방문 전 확인 링크로 재확인해 주세요.",
    "제외 조건은 키워드 기준 배제이며 알레르기·식재료 안전을 의학적으로 보장하지 않으므로 매장에 재확인해 주세요.",
    "장소·사진 출처: 한국관광공사 TourAPI, 서울시 문화행사 정보; 예보 출처: 기상청 단기예보. 공공기관의 후원·보증을 의미하지 않습니다.",
}


def compact_summary(text: str | None, limit: int = 75) -> str | None:
    if not text:
        return None
    if len(text) <= limit:
        return text
    prefix = text[:limit]
    if not text[limit].isspace() and not prefix[-1:].isspace():
        words = prefix.rsplit(maxsplit=1)
        if len(words) == 2:
            prefix = words[0]
    return prefix.rstrip() + "…"


def compact_stop_line(stop: Stop) -> str:
    env = "실내" if stop.indoor else "실외"
    summary = compact_summary(stop.spot_summary, 55)
    fee = stop.fee_label.replace("~", "-").replace(" (업종별 추정)", "")
    line = f"{stop.order}. {stop.name}({stop.category_label}/{env}, {stop.start_time}-{stop.end_time}, {fee})"
    if summary:
        line += f" - {summary}"
    if stop.plan_b:
        line += f" [플랜B: {stop.plan_b.name}]"
    return line


def compact_course(course: Course) -> dict:
    item = {
        "id": course.course_id,
        "title": f"{course.axis_label}({course.district_name})",
        "time": f"{course.start_time}-{course.end_time}({course.total_duration_min}분)",
        "walk": f"약 {course.total_walk_min_estimate}분({course.total_walk_m_estimate}m)",
        "cost": f"총 {course.cost_total_min:,}-{course.cost_total_max:,}원 / 인당 {course.cost_per_person_min:,}-{course.cost_per_person_max:,}원",
        "stops": [compact_stop_line(stop) for stop in course.stops],
    }
    if course.relaxed_note:
        item["relaxed_note"] = course.relaxed_note
    return item


def compact_weather(weather: WeatherInfo) -> str:
    if weather.status in {"out_of_range", "fetch_failed"}:
        return f"{weather.label} ({weather.status})"
    parts = [weather.label]
    if weather.temperature_c is not None:
        parts.append(f"{weather.temperature_c}°C")
    if weather.precipitation_prob is not None:
        parts.append(f"강수{weather.precipitation_prob}%")
    if weather.precipitation_type not in {None, "없음"}:
        parts.append(weather.precipitation_type)
    if weather.wind_ms is not None:
        parts.append(f"바람{weather.wind_ms}m/s")
    if weather.base_time_kst:
        parts.append(f"발표 {weather.base_time_kst} KST")
    result = " · ".join(parts)
    if weather.adjustment_note:
        result += f" / {weather.adjustment_note}"
    return result


def compact_tool_response(plan: CoursePlan) -> dict:
    assumptions = plan.applied_assumptions
    pick = plan.top_pick
    result = {
        "course_code": plan.course_code,
        "board_url": plan.board_url,
        "top_pick": f"{pick.course_id}안: {pick.reason}" if pick.course_id else pick.reason,
        "date": assumptions.date_confirmed,
        "start": assumptions.start_time_confirmed,
        "basis": assumptions.meeting_basis,
        "sunset": assumptions.sunset_time_kst,
        "weather": compact_weather(plan.weather),
    }
    if assumptions.start_time_notice:
        result["start_time_notice"] = assumptions.start_time_notice
    if assumptions.defaults_applied:
        result["defaults"] = assumptions.defaults_applied
    if plan.parent_course_code:
        result["parent_course_code"] = plan.parent_course_code
    if plan.diff_summary:
        result["diff"] = plan.diff_summary.model_dump(mode="json", exclude_none=True)
    result["courses"] = [compact_course(course) for course in plan.courses]
    if plan.relaxed_alternatives:
        result["relaxed_alternatives"] = [compact_course(course) for course in plan.relaxed_alternatives]
    result["edit_template_line"] = plan.edit_template_line
    notes = [note for note in plan.disclaimers if note not in STATIC_DISCLAIMERS]
    if notes:
        result["notes"] = notes
    return result


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


@mcp.tool(description="새 외출 조건으로 서울·경기 완성형 코스 최대 3안과 1순위 추천, 적용 가정, 근처 대안, 코스 보드를 설계합니다. 막연한 요청이나 지역 미지정은 권역 위임으로 처리합니다. 확정 날짜와 KST 시각을 전달하며 누락 조건은 결과에 고지합니다. 이동 수치는 공공 좌표 기반 추정입니다.")
async def plan_outing(
    region_or_origin: str | None = None,
    is_origin_specific: bool = False,
    delegate_district: bool = False,
    date: str | None = None,
    start_time: str | None = None,
    end_time_limit: str | None = None,
    duration_hours: float | None = None,
    companion_type: str = "couple",
    party_size: int = 2,
    budget_amount: int | None = None,
    budget_scope: str = "total",
    budget_is_hard_cap: bool = False,
    transport: str = "walk",
    preferences: list[str] | None = None,
    exclusions: list[str] | None = None,
    variant: int = 0,
) -> dict:
    values = dict(region_or_origin=region_or_origin, is_origin_specific=is_origin_specific, delegate_district=delegate_district, date=date, start_time=start_time, end_time_limit=end_time_limit, duration_hours=duration_hours, companion_type=companion_type, party_size=party_size, budget_amount=budget_amount, budget_scope=budget_scope, budget_is_hard_cap=budget_is_hard_cap, transport=transport, preferences=preferences, exclusions=exclusions, variant=variant)
    return compact_tool_response(await plan_outing_async(**values))


@mcp.tool(description="기존 코스 보드 링크·코스 코드·코스 컨텍스트 스냅샷을 참조해 코스 스팟 교체(replace_spot), 외출 조건 자유 개선(modify_request), 명시적인 다른 조합 요청(surprise_variant)을 수행합니다. 대상 스팟 순서는 1부터 시작합니다. 원본 보드는 유지하고 새 코스 코드·보드와 변경 전후 차이를 제공합니다. 참조 없는 변경 요청은 보드의 복사 버튼으로 다시 보내도록 안내하세요.")
async def revise_outing(
    course_code: str,
    mode: str = "replace_spot",
    target_course_id: str | None = None,
    target_stop_index: int | None = None,
    reason_or_changes: str = "",
    duration_hours: float | None = None,
    start_time: str | None = None,
    end_time_limit: str | None = None,
    budget_amount: int | None = None,
    budget_scope: str | None = None,
    budget_is_hard_cap: bool | None = None,
    preferences: list[str] | None = None,
    exclusions: list[str] | None = None,
) -> dict:
    return compact_tool_response(await revise_outing_async(course_code, mode, target_course_id, target_stop_index, reason_or_changes, duration_hours=duration_hours, start_time=start_time, end_time_limit=end_time_limit, budget_amount=budget_amount, budget_scope=budget_scope, budget_is_hard_cap=budget_is_hard_cap, preferences=preferences, exclusions=exclusions))


app = mcp.streamable_http_app()


def main() -> None:
    import uvicorn
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port, access_log=False)


if __name__ == "__main__":
    main()

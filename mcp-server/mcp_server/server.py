import logging

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp_server.config import Settings
from mcp_server.domain.planner import plan_outing_async
from mcp_server.domain.reviser import revise_outing_async

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
settings = Settings.from_env()
mcp = FastMCP("오늘뭐해?", host=settings.mcp_host, port=settings.mcp_port, stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(
    enable_dns_rebinding_protection=False,
))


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
    return (await plan_outing_async(**values)).model_dump(mode="json")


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
    return (await revise_outing_async(course_code, mode, target_course_id, target_stop_index, reason_or_changes, duration_hours=duration_hours, start_time=start_time, end_time_limit=end_time_limit, budget_amount=budget_amount, budget_scope=budget_scope, budget_is_hard_cap=budget_is_hard_cap, preferences=preferences, exclusions=exclusions)).model_dump(mode="json")


app = mcp.streamable_http_app()


def main() -> None:
    import uvicorn
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port, access_log=False)


if __name__ == "__main__":
    main()

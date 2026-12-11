import re
from datetime import datetime
from urllib.parse import urlparse

import httpx

from mcp_server.config import Settings
from mcp_server.domain.constraints import estimate_walk, excluded, violations
from mcp_server.domain.districts import resolve_district
from mcp_server.domain.planner import Services, _plan, edit_template, fetch_district, map_plan_b, new_identity, place_from_stop, preference_score, replacement_valid, verify_course
from mcp_server.domain.weather_sun import KST
from mcp_server.models import Course, CoursePlan, DiffSummary, OutingRequest


def cost_range(course: Course | None) -> str | None:
    return f"총 {course.cost_total_min:,}~{course.cost_total_max:,}원" if course else None


def parse_changes(reason: str, request: OutingRequest) -> dict:
    changes = {}
    duration = re.search(r"(\d+(?:\.\d+)?)\s*시간", reason)
    if duration:
        changes["duration_hours"] = float(duration.group(1))
    preferences = list(request.preferences)
    for removed, added in re.findall(r"([가-힣]+)\s*대신\s*([가-힣]+)", reason):
        preferences = [preference for preference in preferences if removed not in preference]
        preferences.append(added)
    if preferences != request.preferences:
        changes["preferences"] = sorted(set(preferences))
    exclusions = re.findall(r"([가-힣]+)\s*제외", reason)
    if exclusions:
        changes["exclusions"] = sorted(set(request.exclusions) | set(exclusions))
    return changes


async def _revise(services: Services, course_code: str, mode: str, target_course_id: str | None, target_stop_index: int | None, reason_or_changes: str, changes: dict, now: datetime) -> CoursePlan:
    if mode not in {"replace_spot", "modify_request", "surprise_variant"}:
        raise ValueError("지원되는 변경 방식은 replace_spot, modify_request, surprise_variant입니다.")
    if "/c/" in course_code:
        course_code = urlparse(course_code).path.rstrip("/").split("/")[-1]
    original = await services.store.get(course_code)
    request_values = original.request.model_dump()
    previous = next((course for course in original.courses if course.course_id == (target_course_id or original.top_pick.course_id)), None)
    supplied = {key: value for key, value in changes.items() if value is not None}
    allowed = {"duration_hours", "start_time", "end_time_limit", "budget_amount", "budget_scope", "budget_is_hard_cap", "preferences", "exclusions"}
    if set(supplied) - allowed:
        raise ValueError("지원되지 않는 외출 조건 변경입니다.")
    merged = parse_changes(reason_or_changes, original.request)
    merged.update(supplied)
    if "exclusions" in merged:
        merged["exclusions"] = sorted(set(original.request.exclusions) | set(merged["exclusions"]))
    if mode == "surprise_variant":
        if supplied:
            raise ValueError("서프라이즈 재추천은 동일 외출 조건에서 수행합니다. 조건 변경은 modify_request로 요청해 주세요.")
        request_values["variant"] += 1
        excluded_ids = {stop.place_id for course in [*original.courses, *original.relaxed_alternatives] for stop in course.stops}
        updated = await _plan(services, request_values, now, exclude_ids=excluded_ids, persist=False)
        summary = "변형 인덱스를 높여 기존 스팟과 겹치지 않는 다른 조합을 설계했습니다."
    elif mode == "modify_request":
        if not merged:
            raise ValueError("바꿀 외출 조건을 duration_hours, preferences 등의 구조화된 항목으로 함께 보내 주세요.")
        request_values.update(merged)
        updated = await _plan(services, request_values, now, persist=False)
        summary = "기존 확정 외출 조건에서 요청한 항목을 갱신해 새 코스 제안 세트를 설계했습니다."
    else:
        if target_course_id not in {"A", "B", "C"} or target_stop_index is None:
            raise ValueError("코스 보드의 이 장소 변경 요청 복사로 대상 코스와 1부터 시작하는 스팟 순서를 보내 주세요.")
        previous = next((course for course in original.courses if course.course_id == target_course_id), None)
        if previous is None or not 1 <= target_stop_index <= len(previous.stops):
            raise ValueError("변경할 코스 스팟을 찾지 못했습니다.")
        if any(key != "exclusions" for key in merged):
            raise ValueError("시간·예산·선호 변경은 modify_request로 요청해 주세요.")
        request_values.update(merged)
        request = OutingRequest.model_validate(request_values)
        district = resolve_district(previous.district_name)
        pool, weather = await fetch_district(services, district, request, now)
        used = {stop.place_id for stop in previous.stops}
        target = previous.stops[target_stop_index - 1]
        alternatives = sorted((place for place in pool if place.place_id not in used and place.category == target.category and not excluded(place, request.exclusions)), key=lambda place: (-preference_score(place, request.preferences), estimate_walk(target.lat, target.lng, place.lat, place.lng)[1], place.place_id))
        replacement = None
        for place in alternatives:
            candidate = replacement_valid(previous, target_stop_index - 1, place, pool, request, district, weather)
            if candidate is None:
                continue
            map_plan_b(candidate, pool, request, district, weather)
            if all(stop.plan_b for stop in candidate.stops) and await verify_course(candidate, services.walk, 10 if weather.status == "severe" else 15):
                replacement = candidate
                break
        if replacement is None:
            raise ValueError("동선·예산·시간 상한을 검증한 교체 스팟이 없습니다. 조건을 넓혀 자유 개선을 요청해 주세요.")
        updated = original.model_copy(deep=True)
        updated.request = request
        updated.weather = weather
        updated.applied_assumptions.weather_base_time_kst = weather.base_time_kst
        updated.courses = [replacement if course.course_id == target_course_id else course for course in updated.courses]
        updated.courses = [course for course in updated.courses if not violations(course, request, 10 if weather.status == "severe" else 15) and not any(excluded(place_from_stop(stop), request.exclusions) for stop in course.stops)]
        updated.relaxed_alternatives = []
        updated.top_pick.course_id = replacement.course_id
        updated.top_pick.reason = f"{replacement.course_id}안의 대상 스팟만 교체하고 나머지 스팟과 방문 순서를 유지했습니다."
        updated.edit_template_line = edit_template(request)
        new_identity(updated, services.settings.course_board_base_url, now)
        summary = f"{target_course_id}안 {target_stop_index}번 스팟을 교체하고 나머지 스팟과 방문 순서를 유지했습니다."
    current = next((course for course in updated.courses if previous and course.course_id == previous.course_id), updated.courses[0] if updated.courses else None)
    updated.parent_course_code = original.course_code
    updated.diff_summary = DiffSummary(
        mode=mode, target_course_id=target_course_id, replaced_stop_order=target_stop_index if mode == "replace_spot" else None,
        previous_stop_name=previous.stops[target_stop_index - 1].name if mode == "replace_spot" and previous else None,
        new_stop_name=current.stops[target_stop_index - 1].name if mode == "replace_spot" and current else None,
        previous_end_time=previous.end_time if previous else None, new_end_time=current.end_time if current else None,
        previous_cost_range=cost_range(previous), new_cost_range=cost_range(current), summary_text=summary,
    )
    if mode == "replace_spot":
        await services.tour.enrich_selected_summaries([stop for course in [*updated.courses, *updated.relaxed_alternatives] for stop in course.stops])
    return await services.store.save(updated)


async def revise_outing_async(course_code: str, mode: str = "replace_spot", target_course_id: str | None = None, target_stop_index: int | None = None, reason_or_changes: str = "", *, services: Services | None = None, now: datetime | None = None, **changes) -> CoursePlan:
    now = (now or datetime.now(KST)).astimezone(KST)
    if services:
        return await _revise(services, course_code, mode, target_course_id, target_stop_index, reason_or_changes, changes, now)
    settings = Settings.from_env()
    async with httpx.AsyncClient(follow_redirects=False) as http:
        return await _revise(Services.create(http, settings), course_code, mode, target_course_id, target_stop_index, reason_or_changes, changes, now)

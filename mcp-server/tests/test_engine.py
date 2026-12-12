import asyncio
import ast
import io
import json
import logging
import sqlite3
import tokenize
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from mcp_server.clients.board_store import BoardStore, BoardStoreError
from mcp_server.clients.cache import TTLCache
from mcp_server.clients.kakao_walk import KakaoWalkClient, WalkVerdict
from mcp_server.clients.kma_weather import KMAWeatherClient, latest_base
from mcp_server.clients.seoul_events import SeoulEventsClient
from mcp_server.clients.tour_api import TourAPIClient
from mcp_server.config import Settings, load_dotenv
from mcp_server.domain.constraints import budget_limit, budget_soft_cap, clean_multiline, concise_menu, concise_summary, estimate_walk, fits_hours, minutes, parse_fee, parse_hours, schedule_restrictions, violations
from mcp_server.domain.districts import DISTRICTS, EXTRA_LOCALITIES, ORIGINS, lat_lng_to_kma_grid, resolve_district, resolve_district_dynamic, resolve_origin
from mcp_server.domain.planner import Services, build_course, candidate_courses, normalize_request, place_from_stop, plan_outing_async, preference_score
from mcp_server.domain.reviser import revise_outing_async
from mcp_server.domain.weather_sun import KST, classify_weather, sunset_time
from mcp_server.models import CoursePlan, Place, WeatherInfo

NOW = datetime(2026, 12, 11, 13, 7, tzinfo=KST)


class PublicAPIs:
    def __init__(self):
        self.saved = {}
        self.overview = "공공데이터 장소 소개입니다.<br>문화와 여유를 즐겨보세요."
        self.queried_centers = set()
        self.summary_content_ids = set()
        self.kakao_calls = 0
        self.walk_mode = "verified"
        self.temperature = 18
        self.precipitation = 0
        self.fail_tour = False
        self.fail_weather = False
        self.reject_store = False
        self.unreachable_store = False

    def __call__(self, request):
        path = request.url.path
        if request.url.host == "board.test":
            if self.unreachable_store:
                raise httpx.ConnectError("unreachable", request=request)
            if self.reject_store:
                return httpx.Response(401, json={"error": "unauthorized"})
            if request.method == "POST":
                plan = json.loads(request.content)
                assert request.headers["authorization"] == "Bearer test-store-key"
                assert plan["course_code"] not in self.saved
                self.saved[plan["course_code"]] = plan
                return httpx.Response(201, json={"course_code": plan["course_code"], "board_url": plan["board_url"]})
            code = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.saved[code]) if code in self.saved else httpx.Response(404, json={"error": "not_found"})
        if "routing/walk" in path:
            self.kakao_calls += 1
            assert request.headers["authorization"] == "KakaoAK test-kakao-key"
            if self.walk_mode == "timeout":
                raise httpx.ReadTimeout("slow", request=request)
            if self.walk_mode == "no_route":
                return httpx.Response(200, json={"status": "NO_ROUTE"})
            duration = 901 if self.walk_mode == "exceeded" else 511
            return httpx.Response(200, json={"status": "OK", "route": {"properties": {"totalDistance": 987654321, "totalTime": duration}, "private_marker": "KAKAO_PAYLOAD_SENTINEL"}})
        if "VilageFcst" in path:
            if self.fail_weather:
                raise httpx.ReadTimeout("slow", request=request)
            items = [{"category": category, "fcstDate": (NOW.date() + timedelta(days=offset)).strftime("%Y%m%d"), "fcstTime": f"{hour:02d}00", "fcstValue": str(value)} for offset in range(4) for hour in range(24) for category, value in {"TMP": self.temperature, "POP": 70 if self.precipitation else 10, "PTY": self.precipitation, "WSD": 2.3}.items()]
            return httpx.Response(200, json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": items}}}})
        if "culturalEventInfo" in path:
            return httpx.Response(200, json={"culturalEventInfo": {"RESULT": {"CODE": "INFO-000"}, "row": []}})
        if "KorService2" in path:
            if self.fail_tour:
                raise httpx.ReadTimeout("slow", request=request)
            params = request.url.params
            if "detailCommon2" in path:
                self.summary_content_ids.add(params["contentId"])
                return httpx.Response(200, json={"response": {"header": {"resultCode": "0000"}, "body": {"items": {"item": [{"overview": self.overview}]}}}})
            if "locationBasedList2" in path:
                lat, lng = float(params["mapY"]), float(params["mapX"])
                self.queried_centers.add((lat, lng))
            else:
                district = resolve_district(params.get("keyword", "성수"))
                lat, lng = district.lat, district.lng
            content_type = int(params["contentTypeId"])
            center_id = f"{lat:.4f}_{lng:.4f}"
            rows = []
            for index in range(10 if content_type == 39 else 5):
                title = f"{'카페' if index % 2 else '식당'} {index}" if content_type == 39 else f"{content_type} 공공 장소 {index}"
                rows.append({"contentid": f"{center_id}_{content_type}_{index}", "contenttypeid": str(content_type), "title": title, "mapy": str(lat + index * 0.00022), "mapx": str(lng + (content_type % 5) * 0.00018), "addr1": "서울·경기 공공 장소 주소", "cpyrhtDivCd": "Type3" if index % 2 else "Type1", "firstimage": "https://public.test/photo.jpg", "usetime": "10:00~22:00"})
            return httpx.Response(200, json={"response": {"header": {"resultCode": "0000"}, "body": {"items": {"item": rows}}}})
        raise AssertionError(f"unexpected public API: {request.url.host} {path}")


@pytest.fixture
async def engine(tmp_path):
    api = PublicAPIs()
    settings = Settings(data_go_kr_service_key="test-public-key", seoul_open_api_key="test-seoul-key", kakao_rest_api_key="test-kakao-key", course_board_base_url="https://board.test", course_store_api_token="test-store-key", local_fallback_db_path=str(tmp_path / "plans.db"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as http:
        cache = TTLCache()
        services = Services(TourAPIClient(http, settings.data_go_kr_service_key, cache), SeoulEventsClient(http, settings.seoul_open_api_key, cache), KMAWeatherClient(http, settings.data_go_kr_service_key, cache), KakaoWalkClient(http, settings.kakao_rest_api_key), BoardStore(http, settings), settings)
        yield services, api


async def outing(services, **overrides):
    values = dict(region_or_origin="성수", date="2026-12-12", start_time="14:00", duration_hours=5, budget_amount=100000, budget_is_hard_cap=True, preferences=["전시", "카페"])
    values.update(overrides)
    return await plan_outing_async(services=services, now=NOW, **values)


def assert_valid(plan):
    for course in plan.courses:
        assert not violations(course, plan.request, 10 if plan.weather.status == "severe" else 15)
        assert course.cost_total_max == course.cost_per_person_max * plan.request.party_size
        assert course.total_duration_min == sum(stop.stay_min for stop in course.stops) + sum(leg.walk_min_estimate for leg in course.legs)
        assert all(stop.plan_b for stop in course.stops)
        for leg in course.legs:
            distance, duration = estimate_walk(leg.from_lat, leg.from_lng, leg.to_lat, leg.to_lng)
            assert (leg.walk_m_estimate, leg.walk_min_estimate) == (distance, duration)


async def test_scenario_1_couple_and_deterministic_reexecution(engine):
    services, api = engine
    first = await outing(services)
    second = await outing(services)
    assert len(first.courses) == 3
    assert_valid(first)
    assert first.courses == second.courses
    assert first.top_pick == second.top_pick
    assert first.course_code != second.course_code
    assert first.top_pick.course_id == "B"
    assert {course.axis_label for course in first.courses} == {"이동 최소", "요청 활동·전시 포함", "최저 예상 비용"}
    assert len(api.queried_centers) == 1
    assert CoursePlan.model_validate(api.saved[first.course_code]) == first


async def test_diverse_courses_repeat_and_follow_preferences(engine):
    from mcp_server.server import compact_tool_response

    services, _ = engine
    first = await outing(services, duration_hours=4.5)
    repeat = await outing(services, duration_hours=4.5)
    other = await outing(services, duration_hours=4.5, preferences=["맛집", "산책"])
    assert_valid(first)
    assert first.courses == repeat.courses
    assert [len(course.stops) for course in first.courses] == [3, 3, 3]
    ids = {stop.place_id for course in first.courses for stop in course.stops}
    assert len(ids) == 9
    assert len(json.dumps(compact_tool_response(first), ensure_ascii=False)) < 2500
    assert ids != {stop.place_id for course in other.courses for stop in course.stops}
    assert {"cafe", "exhibition"} <= {stop.category for stop in first.courses[1].stops}
    assert {"restaurant", "attraction"} <= {stop.category for stop in other.courses[1].stops}


def test_street_penalty_and_companion_affinity():
    district = resolve_district("성수")
    weather = WeatherInfo(status="normal", label="보통")
    request, _ = normalize_request({"duration_hours": 2}, NOW)
    categories = {"거리": "attraction", "산책길": "attraction", "관광특구": "attraction", "공원": "attraction", "카페": "cafe", "식당": "restaurant", "체험": "activity"}
    pool = [Place(place_id=name, name=name, category=category, indoor=category != "attraction", lat=district.lat, lng=district.lng) for name, category in categories.items()]
    streets = {"거리", "산책길", "관광특구"}
    first = candidate_courses(pool[:4], request, district, "A", weather)[0]
    assert len(streets.intersection(stop.name for stop in first.stops)) == 1
    couple = candidate_courses(pool, request, district, "A", weather, used_place_ids={"거리"})[0]
    friends = candidate_courses(pool, request.model_copy(update={"companion_type": "friends"}), district, "A", weather, used_place_ids={"거리"})[0]
    assert {stop.name for stop in couple.stops} == {"카페", "공원"}
    assert {stop.name for stop in friends.stops} == {"식당", "체험"}


async def test_scenario_1_friends_origin_end_cap(engine):
    services, _ = engine
    plan = await outing(services, region_or_origin="홍대입구역", is_origin_specific=True, party_size=4, companion_type="friends", duration_hours=3, end_time_limit="17:00", budget_amount=30000, budget_scope="per_person", preferences=["밥", "체험"])
    assert len(plan.courses) == 3
    assert_valid(plan)
    for course in plan.courses:
        assert course.legs[0].from_name == "홍대입구역"
        assert (course.legs[0].from_lat, course.legs[0].from_lng) == resolve_origin("홍대입구역")
        assert len(course.legs) == len(course.stops)
        assert course.end_time <= "17:00"
        assert course.cost_per_person_max <= 30000


async def test_scenario_2_delegation_only_three_districts(engine):
    services, api = engine
    plan = await plan_outing_async(services=services, now=NOW, date="2026-12-12")
    assert len(plan.courses) == 3
    assert len({course.district_name for course in plan.courses}) == 3
    assert len(api.queried_centers) == 3
    assert plan.applied_assumptions.start_time_notice
    assert plan.applied_assumptions.start_time_confirmed == "14:00"
    for value in ("2026-12-12", "14:00", "KST", "4시간", "도보", "100,000"):
        assert value in plan.edit_template_line
    assert_valid(plan)


async def test_scenario_2_specific_region_missing_start(engine):
    services, _ = engine
    plan = await plan_outing_async(services=services, now=NOW, region_or_origin="성수", date="2026-12-12", duration_hours=3)
    assert len(plan.courses) == 3
    assert {course.district_name for course in plan.courses} == {"성수"}
    assert "시작 시각을 지정하지 않으셔서 2026-12-12 14:00" in plan.applied_assumptions.start_time_notice


async def test_scenario_3_1_replace_only_one_stop_original_immutable(engine):
    services, api = engine
    original = await outing(services)
    snapshot = json.dumps(api.saved[original.course_code], sort_keys=True)
    target = original.courses[1]
    updated = await revise_outing_async(original.board_url, target_course_id="B", target_stop_index=2, reason_or_changes="줄이 길어서 다른 곳", services=services, now=NOW)
    changed = next(course for course in updated.courses if course.course_id == "B")
    assert updated.course_code != original.course_code
    assert updated.parent_course_code == original.course_code
    assert changed.stops[1].place_id != target.stops[1].place_id
    assert [stop.place_id for index, stop in enumerate(changed.stops) if index != 1] == [stop.place_id for index, stop in enumerate(target.stops) if index != 1]
    assert updated.courses[0] == original.courses[0]
    assert updated.courses[2] == original.courses[2]
    assert json.dumps(api.saved[original.course_code], sort_keys=True) == snapshot
    assert updated.diff_summary.previous_stop_name == target.stops[1].name
    assert updated.diff_summary.new_stop_name == changed.stops[1].name
    assert_valid(updated)


async def test_scenario_3_2_modify_merges_and_preserves_exclusion_union(engine):
    services, _ = engine
    original = await outing(services, exclusions=["해산물"])
    updated = await revise_outing_async(original.course_code, mode="modify_request", duration_hours=3, preferences=["체험", "카페"], exclusions=["매운 음식"], services=services, now=NOW)
    assert updated.request.duration_hours == 3
    assert updated.request.date == original.request.date
    assert updated.request.exclusions == ["매운 음식", "해산물"]
    assert updated.parent_course_code == original.course_code
    assert updated.diff_summary.mode == "modify_request"
    assert len(updated.courses) == 3
    assert_valid(updated)


async def test_scenario_3_3_surprise_has_no_previous_stops(engine):
    services, _ = engine
    original = await outing(services)
    updated = await revise_outing_async(original.course_code, mode="surprise_variant", services=services, now=NOW)
    previous = {stop.place_id for course in original.courses for stop in course.stops}
    current = {stop.place_id for course in updated.courses for stop in course.stops}
    assert updated.request.variant == original.request.variant + 1
    assert len(updated.courses) == 3
    assert previous.isdisjoint(current)
    assert updated.parent_course_code == original.course_code
    assert_valid(updated)


async def test_budget_upper_bound_and_relaxed_separation(engine):
    services, _ = engine
    plan = await outing(services, budget_amount=1000)
    assert not plan.courses
    assert plan.top_pick.course_id is None
    assert plan.relaxed_alternatives
    assert all(course.cost_total_max > 1000 and "초과" in course.relaxed_note for course in plan.relaxed_alternatives)


async def test_exclusion_union_filters_normal_and_nearby_alternatives(engine):
    services, _ = engine
    plan = await outing(services, exclusions=["카페", "식당"])
    for course in plan.courses:
        for stop in course.stops:
            assert stop.category not in {"cafe", "restaurant"}
            assert not stop.plan_b or ("카페" not in stop.plan_b.name and "식당" not in stop.plan_b.name)


@pytest.mark.parametrize("temperature,precipitation", [(31, 0), (2, 0), (18, 1), (5, 3)])
async def test_severe_weather_adjustments(engine, temperature, precipitation):
    services, api = engine
    api.temperature, api.precipitation = temperature, precipitation
    plan = await outing(services)
    assert plan.weather.status == "severe"
    assert "10분" in plan.weather.adjustment_note
    assert plan.courses
    for course in plan.courses:
        assert all(leg.walk_min_estimate <= 10 for leg in course.legs)
        assert sum(stop.indoor for stop in course.stops) / len(course.stops) >= 0.5


async def test_weather_out_of_range_and_failure_are_distinct(engine):
    services, api = engine
    distant = await outing(services, date="2026-12-19")
    assert distant.weather.status == "out_of_range"
    assert distant.weather.temperature_c is None
    assert distant.weather.base_time_kst is None
    api.fail_weather = True
    failed = await outing(services)
    assert failed.weather.status == "fetch_failed"
    assert failed.courses


@pytest.mark.parametrize("walk_mode", ["no_route", "exceeded"])
async def test_kakao_rejected_routes_never_enter_courses(engine, walk_mode):
    services, api = engine
    api.walk_mode = walk_mode
    plan = await outing(services)
    assert not plan.courses
    assert not plan.relaxed_alternatives
    assert api.kakao_calls > 3


async def test_timeout_fallback_and_zero_kakao_payload_leakage(engine, caplog):
    services, api = engine
    caplog.set_level(logging.DEBUG)
    plan = await outing(services)
    assert api.kakao_calls
    public = plan.model_dump_json() + json.dumps(api.saved) + caplog.text + repr(services.tour.cache._values)
    assert "KAKAO_PAYLOAD_SENTINEL" not in public
    assert "987654321" not in public
    assert "test-kakao-key" not in public
    assert "test-public-key" not in public
    assert "test-seoul-key" not in public
    assert "test-store-key" not in public
    assert all(leg.verification_status == "verified_walk_route" for course in plan.courses for leg in course.legs)
    api.walk_mode = "timeout"
    fallback = await outing(services)
    assert len(fallback.courses) == 3
    assert all(leg.verification_status == "estimated_fallback" for course in fallback.courses for leg in course.legs)
    assert_valid(fallback)


async def test_two_stage_route_verification_uses_backup(engine):
    services, _ = engine
    services.walk.verify = AsyncMock(side_effect=[WalkVerdict.NO_ROUTE] + [WalkVerdict.VERIFIED_WITHIN_LIMIT] * 100)
    plan = await outing(services)
    assert len(plan.courses) == 3
    assert services.walk.verify.await_count > sum(len(course.legs) for course in plan.courses)
    assert_valid(plan)


async def test_tour_failure_is_honest_and_not_fabricated(engine):
    services, api = engine
    api.fail_tour = True
    plan = await outing(services)
    assert not plan.courses
    assert any("조회에 실패" in notice for notice in plan.disclaimers)


async def test_sqlite_roundtrip_revision_and_no_payload_persistence(engine):
    services, api = engine
    api.unreachable_store = True
    original = await outing(services)
    fresh_store = BoardStore(services.store.http, services.settings)
    assert (await fresh_store.get(original.course_code)) == original
    services.store = fresh_store
    updated = await revise_outing_async(original.course_code, mode="modify_request", duration_hours=3, services=services, now=NOW)
    assert updated.parent_course_code == original.course_code
    assert (await fresh_store.get(original.course_code)) == original
    with sqlite3.connect(services.settings.local_fallback_db_path) as database:
        stored = database.execute("SELECT payload FROM plans").fetchall()
    assert len(stored) == 2
    assert all("KAKAO_PAYLOAD_SENTINEL" not in row[0] and "987654321" not in row[0] for row in stored)


async def test_remote_auth_failure_never_silently_falls_back(engine):
    services, api = engine
    api.reject_store = True
    with pytest.raises(BoardStoreError, match="저장에 실패"):
        await outing(services)
    assert not Path(services.settings.local_fallback_db_path).exists()


async def test_cache_thread_async_safe_expiration_and_public_only():
    cache = TTLCache(ttl_seconds=0.02)
    calls = 0
    async def fetch():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.005)
        return ["public"]
    results = await asyncio.gather(*(cache.get_or_fetch("tour_api", ("x",), fetch) for _ in range(8)))
    assert calls == 1
    results[0].append("changed")
    assert await cache.get_or_fetch("tour_api", ("x",), fetch) == ["public"]
    await asyncio.sleep(0.03)
    assert await cache.get_or_fetch("tour_api", ("x",), fetch) == ["public"]
    assert calls == 2
    with pytest.raises(ValueError, match="공공 API"):
        await cache.get_or_fetch("kakao", (), fetch)
    values = await asyncio.gather(*(asyncio.to_thread(lambda: asyncio.run(cache.get_or_fetch("tour_api", ("thread",), fetch))) for _ in range(4)))
    assert values == [["public"]] * 4
    assert calls == 3


def test_hours_full_visit_and_unknown_event_fee():
    place = Place(place_id="event", source="seoul_event", name="전시", category="exhibition", indoor=True, lat=37.54, lng=127.05, opens_min=840, closes_min=1020, event_start="2026-12-12", event_end="2026-12-13")
    assert fits_hours(place, "2026-12-12", 840, 1020)
    assert not fits_hours(place, "2026-12-12", 1000, 1050)
    assert not fits_hours(place, "2026-12-14", 840, 900)
    assert parse_fee("", "exhibition")[0] == "check_required"
    assert parse_fee("무료", "exhibition")[:3] == ("official", 0, 0)


@pytest.mark.parametrize("hour,minute,expected", [(2, 9, ("20261210", "2300")), (2, 10, ("20261211", "0200")), (0, 5, ("20261210", "2300")), (23, 10, ("20261211", "2300"))])
def test_kma_latest_publication_kst(hour, minute, expected):
    assert latest_base(NOW.replace(hour=hour, minute=minute)) == expected


def test_sunset_and_four_season_boundaries():
    assert 1020 <= minutes(sunset_time(NOW.date(), 37.5445, 127.056)) <= 1050
    assert minutes(sunset_time(NOW.date().replace(month=6), 37.5445, 127.056)) > 1140
    for temperature, status in [(12, "pleasant"), (26, "pleasant"), (11, "normal"), (30, "normal")]:
        assert classify_weather(temperature, 0, 0, 1, "x").status == status


def test_defaults_input_validation_and_district_aliases():
    request, assumptions = normalize_request({}, NOW)
    assert request.start_time == "13:30"
    assert assumptions.start_time_notice
    assert resolve_district("홍대입구역").name == "홍대·연남"
    assert len(DISTRICTS) >= 12
    with pytest.raises(ValueError, match="서울·경기"):
        resolve_district("부산")
    with pytest.raises(ValidationError):
        normalize_request({"party_size": 0}, NOW)
    with pytest.raises(ValidationError):
        normalize_request({"transport": "car"}, NOW)
    with pytest.raises(ValueError, match="종료 시각"):
        normalize_request({"start_time": "14:00", "end_time_limit": "13:00"}, NOW)


async def test_revision_reference_and_index_validation(engine):
    services, _ = engine
    with pytest.raises(ValueError, match="코스 코드"):
        await revise_outing_async("", services=services, now=NOW)
    original = await outing(services)
    with pytest.raises(ValueError, match="스팟"):
        await revise_outing_async(original.course_code, target_course_id="A", target_stop_index=0, services=services, now=NOW)


def test_dotenv_preserves_environment_and_settings_repr_hides_secrets(tmp_path, monkeypatch):
    path = tmp_path / "local.env"
    path.write_text('DATA_GO_KR_SERVICE_KEY="local-secret"\nSEOUL_OPEN_API_KEY=local-seoul\n')
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "existing")
    monkeypatch.delenv("SEOUL_OPEN_API_KEY", raising=False)
    load_dotenv(path)
    import os
    assert os.environ["DATA_GO_KR_SERVICE_KEY"] == "existing"
    assert os.environ["SEOUL_OPEN_API_KEY"] == "local-seoul"
    assert "local-secret" not in repr(Settings(data_go_kr_service_key="local-secret"))
    monkeypatch.setattr("mcp_server.config.load_dotenv", lambda: None)
    monkeypatch.setenv("MCP_PORT", "8080")
    with pytest.raises(ValueError, match="8080"):
        Settings.from_env()


async def test_mcp_tools_exact_contract_and_health(monkeypatch):
    monkeypatch.setattr(Settings, "from_env", lambda: Settings())
    from mcp_server.server import app, mcp
    tools = {tool.name: tool for tool in await mcp.list_tools()}
    assert set(tools) == {"plan_outing", "revise_outing"}
    assert set(tools["plan_outing"].inputSchema["properties"]) == {"region_or_origin", "is_origin_specific", "delegate_district", "date", "start_time", "end_time_limit", "duration_hours", "companion_type", "party_size", "budget_amount", "budget_scope", "budget_is_hard_cap", "transport", "preferences", "exclusions", "variant"}
    assert mcp.settings.host == "0.0.0.0"
    assert mcp.settings.port == 8000
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/health").json() == {"ok": True}
        initialized = client.post("/mcp", headers={"Accept": "application/json, text/event-stream"}, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
        assert initialized.status_code == 200
        assert "result" in initialized.json()
        assert "mcp-session-id" not in initialized.headers
        body = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        headers = {"Accept": "application/json, text/event-stream", "Host": "mcp-today-outing.agentflow.svc.cluster.local:8000"}
        assert client.post("/mcp", headers=headers, json=body).status_code == 200
        for host in ("mcp-48dec8db-random.k8s.internal:8000", "10.244.0.15:8000", "untrusted.example:8000"):
            headers["Host"] = host
            assert client.post("/mcp", headers=headers, json=body).status_code == 200


def test_compact_summary():
    from mcp_server.server import compact_summary

    assert compact_summary(None) is None
    assert compact_summary("") is None
    assert compact_summary("서울 여행", 5) == "서울 여행"
    assert compact_summary("서울 여행 코스", 5) == "서울 여행…"
    assert compact_summary("서울 여행 코스", 4) == "서울…"
    assert compact_summary("가" * 76) == "가" * 75 + "…"


def test_compact_weather():
    from mcp_server.models import WeatherInfo
    from mcp_server.server import compact_weather

    weather = WeatherInfo(status="normal", label="흐림", temperature_c=0, precipitation_prob=0,
                          precipitation_type="없음", wind_ms=0)
    assert compact_weather(weather) == "흐림 · 0.0°C · 강수0% · 바람0.0m/s"
    weather.precipitation_type = "비"
    weather.adjustment_note = "실내 위주"
    assert compact_weather(weather) == "흐림 · 0.0°C · 강수0% · 비 · 바람0.0m/s / 실내 위주"
    for status in ("out_of_range", "fetch_failed"):
        assert compact_weather(WeatherInfo(status=status, label="예보 없음")) == f"예보 없음 ({status})"


@pytest.mark.parametrize("stop_count, limit", [(3, 2500), (5, 3300)])
async def test_compact_tools_preserve_full_board(engine, monkeypatch, stop_count, limit):
    from mcp_server.domain import planner
    from mcp_server import server

    services, api = engine
    api.overview += " 코스 보드에 표시할 상세 소개입니다."
    if stop_count == 5:
        monkeypatch.setattr(planner, "STAY_RANGES", dict.fromkeys(planner.STAY_RANGES, (60, 60)))
    plan = await outing(services, start_time=None, duration_hours=5 if stop_count == 5 else 4.5,
                        budget_amount=200000 if stop_count == 5 else 100000)
    monkeypatch.setattr(server, "plan_outing_async", AsyncMock(return_value=plan))
    result = await server.plan_outing()
    assert result == server.compact_tool_response(plan)
    payload = json.dumps(result, ensure_ascii=False)
    assert [course["id"] for course in result["courses"]] == ["A", "B", "C"]
    assert all(len(course["stops"]) == stop_count for course in result["courses"])
    assert len(payload) < limit
    assert not {"parent_course_code", "diff", "relaxed_alternatives", "notes", "disclaimers"} & result.keys()
    for key in ("course_code", "board_url", "edit_template_line"):
        assert result[key] == getattr(plan, key)
    assert result["top_pick"] == f"{plan.top_pick.course_id}안: {plan.top_pick.reason}"
    assert result["start_time_notice"] == plan.applied_assumptions.start_time_notice
    assert result["defaults"] == plan.applied_assumptions.defaults_applied
    assert plan.weather.label in result["weather"]
    assert f"발표 {plan.weather.base_time_kst} KST" in result["weather"]
    warning = "일부 장소 조회에 실패했습니다."
    partial = plan.model_copy(update={"disclaimers": [warning, *plan.disclaimers]})
    assert server.compact_tool_response(partial)["notes"] == [warning]
    for key in ("spot_overview", "image_url", "image_copyright_type", "detail_url", "kakao_directions_url",
                "address", "hours_note", "legs", "lat", "lng", "plan_b", "cost_basis_note", "weather_fit_note",
                "totalDistance", "totalTime", "private_marker"):
        assert f'"{key}"' not in payload
    assert "KAKAO_PAYLOAD_SENTINEL" not in payload
    stored = api.saved[plan.course_code]
    assert stored == plan.model_dump(mode="json")
    for course, full in zip(result["courses"], stored["courses"], strict=True):
        assert full["legs"]
        for stop, original in zip(course["stops"], full["stops"], strict=True):
            assert original["spot_overview"] and original["image_url"]
            assert original["lat"] and original["lng"] and original["plan_b"]["address"]
            assert stop.endswith(f" [플랜B: {original['plan_b']['name']}]")
            assert server.compact_summary(original["spot_summary"], 55) in stop


async def test_compact_revision_preserves_full_board(engine, monkeypatch):
    from mcp_server import server

    services, api = engine
    plan = await outing(services)
    revised = await revise_outing_async(plan.course_code, mode="modify_request", duration_hours=3, services=services, now=NOW)
    monkeypatch.setattr(server, "revise_outing_async", AsyncMock(return_value=revised))
    updated = await server.revise_outing(plan.course_code, mode="modify_request", duration_hours=3)
    assert updated == server.compact_tool_response(revised)
    assert updated["parent_course_code"] == plan.course_code
    assert updated["diff"] == revised.diff_summary.model_dump(mode="json", exclude_none=True)
    assert api.saved[revised.course_code] == revised.model_dump(mode="json")


def test_source_files_have_zero_comments_or_docstrings():
    package = Path(__file__).resolve().parents[1]
    for path in [*package.joinpath("mcp_server").rglob("*.py"), *package.joinpath("tests").rglob("*.py")]:
        source = path.read_text()
        assert not [token for token in tokenize.generate_tokens(io.StringIO(source).readline) if token.type == tokenize.COMMENT], str(path)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                assert ast.get_docstring(node) is None, str(path)
    for name in ("Dockerfile", "pyproject.toml"):
        assert not any(line.lstrip().startswith(chr(35)) for line in package.parent.joinpath(name).read_text().splitlines())


async def test_seoul_event_dates_coordinates_fees_and_preserved_fields():
    district = resolve_district("성수")
    row = {"TITLE": "기간 한정 전시", "STRTDATE": "2026-12-12 00:00:00", "END_DATE": "2026-12-13 00:00:00", "LAT": str(district.lat), "LOT": str(district.lng), "USE_FEE": "", "PRO_TIME": "14:00~16:00", "ORG_LINK": "https://public.test/event", "MAIN_IMG": "https://public.test/event.jpg", "PLACE": "성수 문화시설", "CODENAME": "전시/미술"}
    rows = [row, {**row, "TITLE": "지난 행사", "END_DATE": "2026-12-10"}, {**row, "TITLE": "먼 행사", "LAT": "37.1"}, {**row, "TITLE": "무료 전시", "USE_FEE": "무료"}]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"culturalEventInfo": {"row": rows}}))) as http:
        client = SeoulEventsClient(http, "test-key", TTLCache())
        places = await client.places(district, "2026-12-12")
    assert len(places) == 2
    unknown = next(place for place in places if place.name == "기간 한정 전시")
    assert unknown.fee_type == "check_required"
    assert unknown.fee_label == "요금 확인 필요"
    assert unknown.hours_note == row["PRO_TIME"]
    assert unknown.detail_url == row["ORG_LINK"]
    assert unknown.image_url == row["MAIN_IMG"]
    assert fits_hours(unknown, "2026-12-12", 840, 960)
    assert not fits_hours(unknown, "2026-12-12", 900, 970)
    assert next(place for place in places if place.name == "무료 전시").cost_max == 0


async def test_tour_keyword_fallback_detail_hours_and_rights():
    district = resolve_district("성수")
    requested = []
    def respond(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        requested.append(endpoint)
        content_type = int(request.url.params["contentTypeId"])
        rows = []
        if content_type == 39 and endpoint == "searchKeyword2":
            rows = [{"contentid": "123", "contenttypeid": "39", "title": "공공 카페", "mapy": str(district.lat), "mapx": str(district.lng), "cpyrhtDivCd": "Type3", "firstimage": "https://public.test/original.jpg"}]
        if endpoint == "detailIntro2":
            rows = [{"opentimefood": "10:00~22:00 브레이크타임 15:00~17:00", "restdatefood": "매주 월요일"}]
        return httpx.Response(200, json={"response": {"body": {"items": {"item": rows}}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        places = await TourAPIClient(http, "test-key", TTLCache()).places(district, "2026-12-12")
    assert len(places) == 1
    assert "searchKeyword2" in requested
    assert "detailIntro2" in requested
    cafe = places[0]
    assert cafe.image_copyright_type == "Type3"
    assert cafe.image_url == "https://public.test/original.jpg"
    assert not fits_hours(cafe, "2026-12-14", 660, 720)
    assert not fits_hours(cafe, "2026-12-12", 890, 950)
    assert fits_hours(cafe, "2026-12-12", 660, 720)


async def test_explicit_end_cap_can_use_twenty_minute_tolerance(engine):
    services, _ = engine
    plan = await outing(services, end_time_limit="18:45")
    assert len(plan.courses) == 3
    assert all(course.end_time <= "18:45" and course.total_duration_min >= 280 for course in plan.courses)
    assert_valid(plan)


async def test_two_normal_courses_do_not_include_relaxed_alternatives(engine):
    services, _ = engine
    call_count = 0
    async def verdict(*args):
        nonlocal call_count
        call_count += 1
        return WalkVerdict.NO_ROUTE if call_count <= 4 else WalkVerdict.VERIFIED_WITHIN_LIMIT
    services.walk.verify = AsyncMock(side_effect=verdict)
    plan = await outing(services)
    assert len(plan.courses) == 2
    assert not plan.relaxed_alternatives
    assert_valid(plan)


async def test_variant_rotation_is_deterministic_and_changes_combinations(engine):
    services, _ = engine
    first = await outing(services, variant=0)
    rotated = await outing(services, variant=1)
    repeated = await outing(services, variant=1)
    assert rotated.courses == repeated.courses
    assert [course.stops for course in first.courses] != [course.stops for course in rotated.courses]


async def test_unknown_event_fee_cannot_satisfy_hard_budget(engine):
    services, _ = engine
    place = Place(place_id="seoul_unknown", source="seoul_event", name="요금 미확인 행사", category="exhibition", indoor=True, lat=37.5445, lng=127.056, fee_type="check_required", fee_label="요금 확인 필요", cost_min=0, cost_max=20000, opens_min=600, closes_min=1320, event_start="2026-12-12", event_end="2026-12-13")
    services.events.places = AsyncMock(return_value=[place])
    plan = await outing(services)
    assert len(plan.courses) == 3
    assert all(stop.place_id != place.place_id for course in plan.courses for stop in course.stops)
    assert all(stop.plan_b.place_id != place.place_id for course in plan.courses for stop in course.stops if stop.plan_b)


async def test_sparse_pool_reduces_stop_count_only_in_relaxed_alternatives(engine):
    services, _ = engine
    place = Place(place_id="tour_only", name="공공 전시", category="exhibition", indoor=True, lat=37.5445, lng=127.056, fee_type="official", fee_label="무료", cost_min=0, cost_max=0)
    services.tour.places = AsyncMock(return_value=[place])
    services.events.places = AsyncMock(return_value=[])
    plan = await outing(services, duration_hours=2)
    assert not plan.courses
    assert len(plan.relaxed_alternatives) == 1
    assert len(plan.relaxed_alternatives[0].stops) == 1
    assert "스팟 수" in plan.relaxed_alternatives[0].relaxed_note


async def test_radius_relaxation_does_not_relax_end_time_or_exclusions(engine):
    services, _ = engine
    near = Place(place_id="tour_near", name="공공 카페", category="cafe", indoor=True, lat=37.5445, lng=127.056, cost_max=12000)
    far = Place(place_id="tour_far", name="공공 전시", category="exhibition", indoor=True, lat=37.562, lng=127.056, cost_max=15000)
    neighbor = far.model_copy(update={"place_id": "tour_far_neighbor", "name": "근처 전시", "lat": 37.5622})
    async def places(district, target, radius_m=1600):
        return [near] if radius_m == 1600 else [near, far, neighbor]
    services.tour.places = AsyncMock(side_effect=places)
    services.events.places = AsyncMock(return_value=[])
    plan = await outing(services, duration_hours=3, end_time_limit="17:00", exclusions=["공공 카페"])
    assert not plan.courses
    assert plan.relaxed_alternatives
    assert all("탐색 반경" in course.relaxed_note for course in plan.relaxed_alternatives)
    assert all(course.end_time <= "17:00" for course in plan.relaxed_alternatives)
    assert all(stop.place_id != near.place_id for course in plan.relaxed_alternatives for stop in course.stops)


async def test_objective_axes_have_measurable_differences(engine):
    services, _ = engine
    plan = await outing(services)
    courses = {course.course_id: course for course in plan.courses}
    assert set(courses) == {"A", "B", "C"}
    assert courses["A"].total_walk_min_estimate == min(course.total_walk_min_estimate for course in plan.courses)
    assert courses["C"].cost_total_max == min(course.cost_total_max for course in plan.courses)
    assert any(stop.category == "exhibition" for stop in courses["B"].stops)
    assert any(stop.category == "cafe" for stop in courses["B"].stops)


async def test_weather_ignores_textual_precipitation_categories():
    items = [{"category": category, "fcstDate": "20261212", "fcstTime": "1400", "fcstValue": value} for category, value in {"TMP": "8", "POP": "30", "PTY": "0", "WSD": "1.2", "PCP": "강수없음", "SNO": "적설없음"}.items()]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": items}}}}))) as http:
        weather = await KMAWeatherClient(http, "test", TTLCache()).weather(resolve_district("성수"), "2026-12-12", "14:00", 4, NOW)
    assert weather.status == "normal"
    assert weather.temperature_c == 8
    assert weather.base_time_kst


async def test_production_services_verify_kakao_routes():
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "OK", "route": {"properties": {"totalDistance": 1000, "totalTime": 900}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        services = Services.create(http, Settings(kakao_rest_api_key="test-kakao-key"))
        verdict = await services.walk.verify(37.54, 127.05, 37.55, 127.06)
    assert verdict == WalkVerdict.VERIFIED_WITHIN_LIMIT
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url).split("?")[0] == "https://dapi.kakao.com/v2/routing/walk"
    assert dict(request.url.params) == {"start_x": "127.050000", "start_y": "37.540000", "end_x": "127.060000", "end_y": "37.550000"}
    assert request.headers["authorization"] == "KakaoAK test-kakao-key"


@pytest.mark.parametrize("payload,expected", [
    ({"status": "OK", "route": {"properties": {"totalDistance": 1000, "totalTime": 900}}}, WalkVerdict.VERIFIED_WITHIN_LIMIT),
    ({"status": "OK", "route": {"properties": {"totalDistance": 1000, "totalTime": 901}}}, WalkVerdict.EXCEEDED_LIMIT),
    ({"status": "NO_ROUTE", "route": {"properties": {"totalDistance": 1, "totalTime": 1}}}, WalkVerdict.NO_ROUTE),
    ({"status": "OK"}, WalkVerdict.NO_ROUTE),
    ({"status": "OK", "route": None}, WalkVerdict.NO_ROUTE),
    ({"status": "OK", "route": {"properties": {"totalDistance": 1, "totalTime": -1}}}, WalkVerdict.TIMEOUT_OR_ERROR),
    ({"status": "OK", "route": {"properties": {"totalDistance": 1, "totalTime": "invalid"}}}, WalkVerdict.TIMEOUT_OR_ERROR),
    ({"status": "OK", "route": {"properties": {"totalDistance": 1}}}, WalkVerdict.TIMEOUT_OR_ERROR),
    ({"status": "OK", "route": {"properties": {"totalTime": 0}}}, WalkVerdict.VERIFIED_WITHIN_LIMIT),
    ({"status": "OK", "route": {"totalTime": 900}}, WalkVerdict.VERIFIED_WITHIN_LIMIT),
    ({"status": "OK", "route": {"properties": {"totalTime": 901}, "totalTime": 0}}, WalkVerdict.EXCEEDED_LIMIT),
    ({"status": "OK", "route": {"properties": {"totalTime": None}, "totalTime": 0}}, WalkVerdict.TIMEOUT_OR_ERROR),
    ({"status": "OK", "route": [1]}, WalkVerdict.TIMEOUT_OR_ERROR),
    *[({"status": "OK", "route": {"properties": {"totalTime": value}}}, WalkVerdict.TIMEOUT_OR_ERROR) for value in (True, "901", "NaN", "Infinity", float("nan"), 1e309, -1e309)],
])
async def test_kakao_verdict_schema_and_response_closed(payload, expected):
    response = httpx.Response(200, content=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    response.aclose = AsyncMock(wraps=response.aclose)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as http:
        verdict = await KakaoWalkClient(http, "test").verify(37.54, 127.05, 37.55, 127.06)
    assert verdict == expected
    response.aclose.assert_awaited()
    assert response.is_closed


async def test_plan_b_ineligible_candidates_do_not_consume_route_backups(engine, monkeypatch):
    from mcp_server.domain import planner
    services, _ = engine
    original = planner.map_plan_b
    rejected = 0
    def map_with_unavailable_first_candidates(course, *args):
        nonlocal rejected
        rejected += 1
        if rejected <= 2:
            return
        original(course, *args)
    monkeypatch.setattr(planner, "map_plan_b", map_with_unavailable_first_candidates)
    plan = await outing(services)
    assert len(plan.courses) == 3
    assert all(stop.plan_b for course in plan.courses for stop in course.stops)


async def test_dinner_preference_gets_a_meal_in_dinner_window(engine):
    services, _ = engine
    plan = await outing(services, start_time="14:00", duration_hours=6, budget_is_hard_cap=False, preferences=["저녁", "2차"])
    assert plan.courses
    assert any(stop.category == "restaurant" and "17:30" <= stop.start_time <= "20:30" for course in plan.courses for stop in course.stops)


async def test_tour_balances_food_before_detail_requests():
    district = resolve_district("성수")
    details = []
    def respond(request):
        params = request.url.params
        rows = []
        if request.url.path.endswith("locationBasedList2"):
            assert params["numOfRows"] == "100"
            if params["contentTypeId"] == "39":
                rows = [{"contentid": str(i), "title": "식당" if i < 25 else "카페", "mapy": district.lat + i * 0.0001, "mapx": district.lng} for i in range(40)]
        elif request.url.path.endswith("detailIntro2"):
            details.append(int(params["contentId"]))
        return httpx.Response(200, json={"response": {"body": {"items": {"item": rows}}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        places = await TourAPIClient(http, "test", TTLCache()).places(district, "2026-12-12")
    assert sorted(details) == [*range(11), *range(25, 36)]
    assert sum(place.category == "cafe" for place in places) == 11


async def test_tour_detail_limit_prioritizes_nearby_places():
    district = resolve_district("성수")
    rows = [{"contentid": str(index), "contenttypeid": "39", "title": f"식당 {index}", "mapy": str(district.lat + (0.01 if index < 22 else 0.0001)), "mapx": str(district.lng), "usetime": "10:00~22:00"} for index in range(23)]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"response": {"body": {"items": {"item": rows if request.url.params.get("contentTypeId") == "39" else []}}}}))) as http:
        places = await TourAPIClient(http, "test", TTLCache()).places(district, "2026-12-12")
    assert len(places) == 22
    assert "tour_22" in {place.place_id for place in places}


@pytest.mark.parametrize("hour,minute,expected", [(1, 30, "14:00"), (9, 59, "14:00"), (10, 1, "10:30"), (13, 10, "13:30")])
def test_omitted_start_defaults_at_dawn_and_rounds_after_ten(hour, minute, expected):
    request, assumptions = normalize_request({}, NOW.replace(hour=hour, minute=minute))
    assert request.start_time == expected
    assert expected in assumptions.start_time_notice
    assert f"시작 시각: {expected} KST" in assumptions.defaults_applied
    explicit, assumptions = normalize_request({"start_time": "02:00"}, NOW.replace(hour=1))
    assert explicit.start_time == "02:00"
    assert assumptions.start_time_notice is None


@pytest.mark.parametrize("party_size,expected", [(2, 100000), (4, 200000)])
def test_default_total_budget_scales_with_party_size(party_size, expected):
    request, assumptions = normalize_request({"party_size": party_size, "budget_scope": "per_person"}, NOW)
    assert request.budget_amount == expected
    assert request.budget_scope == "total"
    assert f"예산: 총 {expected:,}원 참고 기준 (인당 50,000원)" in assumptions.defaults_applied


@pytest.mark.parametrize("amount,scope,party_size,expected", [(100000, "total", 2, 150000), (200000, "total", 2, 300000), (300000, "total", 2, 400000), (10000, "total", 2, 15000), (50000, "per_person", 2, 150000)])
def test_budget_soft_cap_and_normal_course_rejection(amount, scope, party_size, expected):
    request, _ = normalize_request({"budget_amount": amount, "budget_scope": scope, "party_size": party_size, "duration_hours": 2}, NOW)
    assert budget_soft_cap(request) == expected
    place = Place(place_id="tour_budget", name="공공 전시", category="exhibition", indoor=True, lat=37.5445, lng=127.056)
    course = build_course([place], request, resolve_district("성수"), "C", WeatherInfo(status="normal", label="보통"), minimum_stops=1)
    course.cost_total_max = expected
    assert not violations(course, request)
    course.cost_total_max = expected + 1
    assert any("예산 상한" in problem for problem in violations(course, request))
    hard = request.model_copy(update={"budget_is_hard_cap": True})
    course.cost_total_max = budget_limit(hard) + 1
    assert any("예산 상한" in problem for problem in violations(course, hard))


@pytest.mark.parametrize("keyword", ["쇼핑", "소품", "편집샵", "플래그십", "스토어", "백화점", "팝업"])
def test_generic_shopping_priority_respects_explicit_preferences(keyword):
    place = Place(place_id="tour_shop", name="공공 상점", category="shopping", indoor=True, lat=37.5445, lng=127.056)
    assert preference_score(place, []) == -1
    assert preference_score(place, [keyword]) >= 0
    assert preference_score(place.model_copy(update={"category": "cafe"}), []) == 0


async def test_shopping_noise_filtered_before_detail_slice_and_concurrency_bounded():
    district = resolve_district("성수")
    active = {"list": 0, "detail": 0}
    peak = dict(active)
    enriched = []
    async def respond(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        kind = "detail" if endpoint == "detailIntro2" else "list"
        active[kind] += 1
        peak[kind] = max(peak[kind], active[kind])
        await asyncio.sleep(0.001)
        active[kind] -= 1
        content_type = int(request.url.params["contentTypeId"])
        rows = []
        if endpoint == "locationBasedList2":
            names = ["성수베리뉴약국", "타이틀리스트 시티투어밴", *[f"공공 소품점 {index}" for index in range(14)]]
            rows = [{"contentid": f"{content_type}_{index}", "contenttypeid": content_type, "title": name, "mapy": district.lat, "mapx": district.lng} for index, name in enumerate(names)]
        elif endpoint == "detailIntro2":
            enriched.append(request.url.params["contentId"])
            rows = [{"usetime": "10:00~22:00", "eventstartdate": "20261211", "eventenddate": "20261213", "program": "공연<br/>체험", "saleitem": "수공예<br>소품"}]
        return httpx.Response(200, json={"response": {"header": {"resultCode": "0000"}, "body": {"items": {"item": rows}}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = TourAPIClient(http, "test", TTLCache())
        places = await client.places(district, "2026-12-12")
        row = {"contentid": "noise", "title": "공공 상점", "cat3": "골프", "mapy": district.lat, "mapx": district.lng}
        assert client._normalize(row, district, 38) is None
    assert peak == {"list": 6, "detail": 8}
    assert len([place for place in places if place.category == "shopping"]) == 12
    assert all(not any(word in place.name for word in ("약국", "시티투어밴")) for place in places)
    assert all(not identity.endswith(("_0", "_1")) for identity in enriched)
    assert all(place.summary == "수공예 소품" for place in places if place.category == "shopping")
    assert any(place.summary == "공연 체험" for place in places)


@pytest.mark.parametrize("failure", ["http", "result"])
async def test_tour_transient_failure_retries_once_without_warning(failure, monkeypatch):
    attempts = 0
    sleep = AsyncMock()
    monkeypatch.setattr("mcp_server.clients.tour_api.asyncio.sleep", sleep)
    def respond(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            if failure == "http":
                raise httpx.ReadTimeout("temporary", request=request)
            return httpx.Response(200, json={"response": {"header": {"resultCode": "9999"}}})
        return httpx.Response(200, json={"response": {"header": {"resultCode": "0000"}, "body": {"items": {"item": [{"title": "공공 장소"}]}}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = TourAPIClient(http, "test", TTLCache())
        assert await client._items("locationBasedList2") == [{"title": "공공 장소"}]
        assert await client._items("locationBasedList2") == [{"title": "공공 장소"}]
        assert not client.warnings
    assert attempts == 2
    sleep.assert_awaited_once_with(0.25)


async def test_selected_summaries_merge_menu_deduplicate_and_cache():
    district = resolve_district("성수")
    calls = []
    def respond(request):
        calls.append(request)
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if endpoint == "detailCommon2":
            rows = [{"overview": "지역 재료로 만든 요리를 즐기는 공간입니다.<br/>계절의 맛을 만나요. 세 번째 문장은 제외합니다."}]
        elif endpoint == "detailIntro2":
            rows = [{"firstmenu": "버섯<br>파스타", "treatmenu": "샐러드 &amp; 수프", "opentimefood": "10:00~22:00"}]
        else:
            rows = [{"contentid": "menu", "title": "공공 식당", "mapy": district.lat, "mapx": district.lng}] if request.url.params.get("contentTypeId") == "39" else []
        return httpx.Response(200, json={"response": {"body": {"items": {"item": rows}}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = TourAPIClient(http, "test", TTLCache())
        places = await client.places(district, "2026-12-12")
        request, _ = normalize_request({"duration_hours": 1}, NOW)
        course = build_course(places, request, district, "A", WeatherInfo(status="normal", label="보통"), minimum_stops=1)
        stop = course.stops[0]
        assert stop.spot_summary == "대표 메뉴: 버섯 파스타 / 샐러드 & 수프"
        duplicate = stop.model_copy(deep=True)
        await client.enrich_selected_summaries([stop, duplicate])
        first = stop.spot_summary
        await client.enrich_selected_summaries([stop, duplicate])
    assert stop.spot_summary == duplicate.spot_summary == first
    assert stop.spot_overview == duplicate.spot_overview == "지역 재료로 만든 요리를 즐기는 공간입니다.\n계절의 맛을 만나요. 세 번째 문장은 제외합니다.\n대표 메뉴: 버섯 파스타 / 샐러드 & 수프"
    assert first == "지역 재료로 만든 요리를 즐기는 공간입니다. 계절의 맛을 만나요. · 대표 메뉴: 버섯 파스타 / 샐러드 & 수프"
    assert "세 번째" not in first and "<" not in first and len(first) <= 130
    common_calls = [request for request in calls if request.url.path.endswith("detailCommon2")]
    assert len(common_calls) == 1
    assert dict(common_calls[0].url.params).get("contentId") == "menu"
    assert common_calls[0].extensions["timeout"]["read"] == 5
    assert client.cache.ttl_seconds == 900


@pytest.mark.parametrize("overview", [None, "", "소개입니다. " * 100, "긴 소개 " * 100])
async def test_summary_failure_empty_and_long_overview_are_graceful(engine, overview, monkeypatch):
    services, _ = engine
    plan = await outing(services)
    stop = plan.courses[0].stops[0]
    stop.spot_summary = "대표 메뉴: 계절 요리"
    attempts = 0
    async def respond(request):
        nonlocal attempts
        attempts += 1
        if overview is None:
            raise httpx.ReadTimeout("temporary", request=request)
        return httpx.Response(200, json={"response": {"body": {"items": {"item": [{"overview": overview}]}}}})
    monkeypatch.setattr("mcp_server.clients.tour_api.asyncio.sleep", AsyncMock())
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = TourAPIClient(http, "test", TTLCache())
        await client.enrich_selected_summaries([stop])
        assert not client.warnings
    assert attempts == (2 if overview is None else 1)
    assert "대표 메뉴: 계절 요리" in stop.spot_summary
    assert len(stop.spot_summary) <= 150 + len(" · 대표 메뉴: 계절 요리")
    assert stop.spot_overview == (clean_multiline(overview) + "\n대표 메뉴: 계절 요리" if overview else None)


@pytest.mark.parametrize("program,extra,expected", [("재즈<br/>공연 &amp; 체험", "무시", "재즈 공연 & 체험"), ("", "지역<br>문화 체험", "지역 문화 체험"), ("문화" * 100, "", "…"), ("지역 문화를 만납니다. 다양한 작품을 감상해요. 세 번째 문장입니다.", "", "지역 문화를 만납니다. 다양한 작품을 감상해요."), ("", "<p>지역 문화를 만납니다.</p><br>다양한 작품을 감상해요. 세 번째 문장은 &amp; 특별 프로그램을 소개합니다.", "지역 문화를 만납니다. 다양한 작품을 감상해요.")])
async def test_seoul_summary_uses_program_or_description_without_extra_calls(program, extra, expected):
    district = resolve_district("성수")
    calls = 0
    def respond(request):
        nonlocal calls
        calls += 1
        row = {"TITLE": "공공 문화행사", "STRTDATE": "2026-12-11", "END_DATE": "2026-12-13", "LAT": district.lat, "LOT": district.lng, "CODENAME": "전시/미술", "PROGRAM": program, "ETC_DESC": extra, "PRO_TIME": "10:00~22:00"}
        return httpx.Response(200, json={"culturalEventInfo": {"row": [row]}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        places = await SeoulEventsClient(http, "test", TTLCache()).places(district, "2026-12-12")
    assert calls == 1
    assert places[0].summary == f"전시/미술 · {expected}"
    full = clean_multiline(program) or clean_multiline(extra)
    assert places[0].overview == (full if len(full) > len(places[0].summary) else None)
    request, _ = normalize_request({"duration_hours": 1}, NOW)
    course = build_course(places, request, district, "A", WeatherInfo(status="normal", label="보통"), minimum_stops=1)
    assert course.stops[0].spot_summary == places[0].summary
    assert course.stops[0].spot_overview == places[0].overview
    assert place_from_stop(course.stops[0]).overview == places[0].overview


async def test_relaxed_budget_prefers_within_cap_and_ultralow_fallback(engine):
    services, _ = engine
    affordable = await outing(services, budget_amount=35000, duration_hours=4)
    assert not affordable.courses
    assert affordable.relaxed_alternatives
    assert all(course.cost_total_max <= budget_soft_cap(affordable.request) for course in affordable.relaxed_alternatives)
    ultra = await outing(services, budget_amount=10000, duration_hours=4)
    assert not ultra.courses
    assert 1 <= len(ultra.relaxed_alternatives) <= 3
    assert all(course.cost_total_max > 15000 for course in ultra.relaxed_alternatives)
    for course in ultra.relaxed_alternatives:
        assert "최대 15,000원" in course.relaxed_note and "구성 가능한 코스가 없어" in course.relaxed_note
        assert course.relaxed_note.count("초과") == 1
        assert f"예산 상한 {course.cost_total_max - budget_limit(ultra.request):,}원 초과" in course.relaxed_note
        assert "조건을 조금 넓힌 참고 대안" not in course.relaxed_note
        assert course.relaxed_note.endswith(").")
    assert [course.cost_total_max for course in ultra.relaxed_alternatives] == sorted(course.cost_total_max for course in ultra.relaxed_alternatives)


async def test_summaries_saved_for_final_courses_alternatives_and_revisions(engine):
    services, api = engine
    original = await outing(services)
    assert api.summary_content_ids == {stop.place_id.removeprefix("tour_") for course in [*original.courses, *original.relaxed_alternatives] for stop in course.stops}
    revised = await revise_outing_async(original.course_code, target_course_id="A", target_stop_index=1, services=services, now=NOW)
    relaxed = await outing(services, budget_amount=10000, duration_hours=4)
    for plan in (original, revised, relaxed):
        assert all(stop.spot_summary for course in [*plan.courses, *plan.relaxed_alternatives] for stop in course.stops)
        assert CoursePlan.model_validate(api.saved[plan.course_code]) == plan


async def test_soft_budget_rejects_320000_normal_course(engine):
    services, _ = engine
    pool = [Place(place_id=f"tour_expensive_{index}", name=f"공공 체험 {index}", category="activity", indoor=True, lat=37.5445 + index * 0.0001, lng=127.056, cost_min=60000, cost_max=80000) for index in range(3)]
    services.tour.places = AsyncMock(return_value=pool)
    services.events.places = AsyncMock(return_value=[])
    plan = await outing(services, budget_amount=100000, budget_is_hard_cap=False, duration_hours=4)
    assert not plan.courses
    assert plan.relaxed_alternatives
    assert all(course.cost_total_max == 320000 for course in plan.relaxed_alternatives)
    assert all("최대 150,000원" in course.relaxed_note for course in plan.relaxed_alternatives)


@pytest.mark.parametrize("first,second", [
    ("성수동 수제화거리는 장인들의 작업장과 다양한 구두 매장이 모여 있어 수제화의 제작 과정과 문화를 살펴볼 수 있는 거리다.", "주변 공방도 둘러볼 수 있다."),
    ("어니언 성수는 오래된 공장의 구조와 분위기를 살려 다양한 빵과 커피를 함께 즐길 수 있도록 만든 성수동의 대표적인 카페입니다.", "계절별 빵을 만나보세요."),
    ("성수의 문화를 만나요.", "다양한 공방을 둘러볼 수 있습니다."),
    ("전시를 보세요!", "새로운 작품이 궁금한가요?"),
])
async def test_tour_overview_keeps_complete_sentences(first, second):
    district = resolve_district("성수")
    overview = f"<p>{first}</p>&lt;BR /&gt;{second} 아직 끝나지 않은 설명"
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"response": {"body": {"items": {"item": [{"overview": overview}]}}}}))) as http:
        client = TourAPIClient(http, "test", TTLCache())
        place = client._normalize({"contentid": "sentence", "title": "성수 공공 장소", "mapy": district.lat, "mapx": district.lng, "firstmenu": "커피 / 빵"}, district, 39)
        request, _ = normalize_request({"duration_hours": 1}, NOW)
        stop = build_course([place], request, district, "A", WeatherInfo(status="normal", label="보통"), minimum_stops=1).stops[0]
        await client.enrich_selected_summaries([stop])
    expected = first + " " + second if len(first) < 38 and len(first + " " + second) <= 135 else first
    assert stop.spot_summary == expected + " · 대표 메뉴: 커피 / 빵"
    assert stop.spot_overview == first + "\n" + second + " 아직 끝나지 않은 설명\n대표 메뉴: 커피 / 빵"


@pytest.mark.parametrize("overview", ["<p>커피와 빵을 즐기는 공간입니다.</p>", "<p>커피 / 빵을 즐기는 공간입니다.</p>", "<p>커피 / 빵을 즐기는 공간입니다.</p><BR>" + "다양한 계절 메뉴와 지역 재료를 소개합니다. " * 20])
async def test_tour_overview_hides_redundant_text_and_menu(engine, overview):
    services, _ = engine
    stop = (await outing(services)).courses[0].stops[0]
    stop.spot_summary = "대표 메뉴: 커피 / 빵"
    stop.spot_overview = "이전 개요"
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"response": {"body": {"items": {"item": [{"overview": overview}]}}}}))) as http:
        client = TourAPIClient(http, "test", TTLCache())
        await client.enrich_selected_summaries([stop])
    full = clean_multiline(overview)
    short = concise_summary(overview)
    expected = short if "커피 / 빵" in short else short + " · 대표 메뉴: 커피 / 빵"
    assert stop.spot_summary == expected
    assert stop.spot_overview == (full if len(full) > len(short) + 10 else None)


def test_summary_length_limits_preserve_sentence_and_word_boundaries():
    first = "아름다운 공간에서 " * 4 + "문화를 만납니다."
    assert 38 <= len(first) <= 150
    assert concise_summary(first + " 다음 문장입니다.") == first
    second = "다양한 작품을 " * 20 + "만나요."
    assert len("소개입니다. " + second) > 135
    assert concise_summary("소개입니다. " + second) == "소개입니다."
    long_sentence = "성수동의 다양한 공방과 문화를 " * 15 + "소개합니다."
    summary = concise_summary(long_sentence)
    assert len(summary) <= 150 and summary.endswith("…")
    assert long_sentence.startswith(summary[:-1] + " ")
    assert concise_summary("평점은 4.5입니다. 다음 문장입니다.") == "평점은 4.5입니다. 다음 문장입니다."
    assert concise_summary("첫 문장입니다.둘째 문장입니다.") == "첫 문장입니다. 둘째 문장입니다."


@pytest.mark.parametrize("separator", [" / ", ", "])
def test_long_menu_trims_at_item_boundary(separator):
    first = "계절 채소와 버섯을 곁들인 파스타"
    second = "신선한 재료로 만든 샐러드"
    menu = separator.join((first, second, "오늘의 특별한 메뉴 " * 10))
    assert concise_menu(menu) == separator.join((first, second)) + "…"


async def test_tour_multiline_hours_fees_and_address_are_sanitized():
    district = resolve_district("성수")
    hours = "[평일]<br>- 08:00~22:00<br>[주말]<br>- 09:00~22:00"
    async with httpx.AsyncClient() as http:
        client = TourAPIClient(http, "", TTLCache())
        place = client._normalize({"contentid": "hours", "title": "공공 카페", "mapy": district.lat, "mapx": district.lng, "opentimefood": hours, "restdatefood": "<b>매주 월요일</b>", "breaktime": "&lt;BR/&gt;15:00~17:00", "usefee": "<b>5,000원</b>&lt;br&gt;음료 포함", "addr1": "<b>서울</b>&nbsp;성동구", "addr2": "&lt;i&gt;1층&lt;/i&gt;"}, district, 39)
    assert place.hours_note == "[평일]\n- 08:00~22:00\n[주말]\n- 09:00~22:00\n매주 월요일\n브레이크타임 15:00~17:00"
    assert "<" not in place.hours_note + place.fee_label + place.address
    assert parse_hours(place.hours_note) == (480, 1320)
    assert schedule_restrictions(place.hours_note) == ([0], [(900, 1020)])
    assert (place.opens_min, place.closes_min) == (480, 1320)
    assert place.closed_weekdays == [0] and place.break_intervals == [(900, 1020)]
    assert place.cost_min == place.cost_max == 5000
    assert place.fee_label == "5,000원\n음료 포함"
    assert place.address == "서울 성동구 1층"
    assert clean_multiline(" <b>[평일]</b>&lt;BR /&gt;\n<br/> 08:00~22:00 <BR>\n ") == "[평일]\n08:00~22:00"


async def test_seoul_event_sanitizes_multiline_fields():
    district = resolve_district("성수")
    row = {"TITLE": "<b>공공 행사</b>", "STRTDATE": "2026-12-11", "END_DATE": "2026-12-13", "LAT": district.lat, "LOT": district.lng, "PRO_TIME": "[평일]&lt;br&gt;08:00~22:00<BR/>매주 월요일<br>브레이크타임<br>15:00~17:00", "USE_FEE": "<b>5,000원</b><br>재료 포함", "PLACE": "<b>서울</b>&nbsp;성동구<br>문화시설"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"culturalEventInfo": {"row": [row]}}))) as http:
        place, = await SeoulEventsClient(http, "test", TTLCache()).places(district, "2026-12-12")
    assert place.name == "공공 행사"
    assert place.address == "서울 성동구 문화시설"
    assert place.fee_label == "5,000원\n재료 포함"
    assert place.hours_note == "[평일]\n08:00~22:00\n매주 월요일\n브레이크타임\n15:00~17:00"
    assert parse_hours(place.hours_note) == (480, 1320)
    assert place.closed_weekdays == [0] and place.break_intervals == [(900, 1020)]


def test_representative_aliases_and_origins_keep_priority():
    assert len(DISTRICTS) == 12
    for district in DISTRICTS:
        for name in (district.name, *district.aliases):
            assert resolve_district(name) is district
    for name, coords in ORIGINS.items():
        assert resolve_origin(name) == coords
    gu = "강남 강동 강북 강서 관악 광진 구로 금천 노원 도봉 동대문 동작 마포 서대문 서초 성동 성북 송파 양천 영등포 용산 은평 종로 중 중랑".split()
    cities = "수원 용인 성남 고양 파주 김포 부천 광명 안양 과천 의왕 군포 안산 시흥 화성 오산 평택 안성 이천 여주 광주 하남 구리 남양주 의정부 양주 동두천 포천 연천 가평 양평".split()
    assert all(EXTRA_LOCALITIES[name + "구"][2] == "seoul" for name in gu)
    assert all(EXTRA_LOCALITIES[name][2] == "gyeonggi" for name in cities)


@pytest.mark.parametrize("name,grid", [("노원", (61, 129)), ("공릉", (61, 128)), ("합정", (59, 126))])
async def test_local_district_and_station_without_network(name, grid):
    district = await resolve_district_dynamic(name, None)
    assert district.name == name and district.region == "seoul"
    assert (district.nx, district.ny) == grid
    assert resolve_origin(name + "역") == (district.lat, district.lng)
    assert resolve_district(name + "역").lat == district.lat


def test_kma_projection_reference_points():
    assert lat_lng_to_kma_grid(38, 126) == (43, 136)
    assert lat_lng_to_kma_grid(37.5665, 126.978) == (60, 127)
    assert lat_lng_to_kma_grid(37.2636, 127.0286) == (61, 120)


@pytest.mark.parametrize("code,region", [(1, "seoul"), (31, "gyeonggi")])
async def test_parallel_keyword_resolution(code, region):
    started = set()
    ready = asyncio.Event()

    class Tour:
        async def _items(self, endpoint, *, quiet, keyword, areaCode):
            assert (endpoint, quiet, keyword) == ("searchKeyword2", True, "새로운 동네")
            started.add(areaCode)
            if started == {1, 31}:
                ready.set()
            await ready.wait()
            if areaCode != code:
                return [{"mapy": 35, "mapx": 127}]
            return [None, {}, {"mapy": "bad", "mapx": "127"}, {"mapy": 37, "mapx": 128},
                    {"mapy": "37.4", "mapx": "126.9"}, {"mapy": 37.6, "mapx": 127.1}]

    district = await asyncio.wait_for(resolve_district_dynamic("  새로운   동네 ", Tour()), 1)
    assert (district.name, district.region) == ("새로운 동네", region)
    assert (district.lat, district.lng) == pytest.approx((37.5, 127))
    assert (district.nx, district.ny) == lat_lng_to_kma_grid(37.5, 127)


@pytest.mark.parametrize("name", ["부산", "제주", "대구", "대전", "광주광역시", "울산", "인천 중구", "강릉", "속초", "경주", "전주", "여수"])
async def test_unsupported_district_skips_network(name):
    with pytest.raises(ValueError, match="서울·경기 지역명을 확인하지 못했습니다"):
        await resolve_district_dynamic(name, None)


async def test_no_valid_keyword_coordinates():
    tour = AsyncMock()
    tour._items.return_value = [{"mapy": "NaN", "mapx": 127}, {"mapy": 38.4, "mapx": 127}]
    with pytest.raises(ValueError, match="서울·경기"):
        await resolve_district_dynamic("없는동네", tour)
    assert resolve_district("경기도 광주시").region == "gyeonggi"


async def test_cached_places_bypass_occupied_slots(engine):
    services, _ = engine
    tour = services.tour
    plan = await outing(services)
    tour.list_slots = asyncio.Semaphore(0)
    tour.detail_slots = asyncio.Semaphore(0)
    repeated = await asyncio.wait_for(outing(services), 5)
    assert repeated.courses == plan.courses


async def test_expanded_radius_once_across_axes(engine, monkeypatch):
    from mcp_server.domain import planner

    services, _ = engine
    original = await outing(services)
    fetch = AsyncMock(wraps=planner.fetch_district)
    monkeypatch.setattr(planner, "fetch_district", fetch)
    expanded = []

    def candidates(pool, request, district, axis, weather, **kwargs):
        if kwargs.get("radius_m") != 2400:
            return []
        expanded.append(district.name)
        return original.courses.copy()

    monkeypatch.setattr(planner, "candidate_courses", candidates)
    plan = await outing(services)
    assert [call.kwargs.get("radius_m", 1600) for call in fetch.await_args_list] == [1600, 2400]
    assert expanded == ["성수"]
    assert {course.course_id for course in plan.relaxed_alternatives} == {"A", "B", "C"}


async def test_dynamic_revision_uses_saved_stops_when_search_is_empty(engine, monkeypatch):
    services, _ = engine
    items = services.tour._items
    rows = [{"mapy": 37.58, "mapx": 126.95}]

    async def search(endpoint, **params):
        if endpoint == "searchKeyword2" and "contentTypeId" not in params:
            return rows if params["areaCode"] == 1 else []
        return await items(endpoint, **params)

    monkeypatch.setattr(services.tour, "_items", search)
    original = await outing(services, region_or_origin="무악재")
    rows.clear()
    revised = await revise_outing_async(original.course_code, target_course_id="A", target_stop_index=1, services=services, now=NOW)
    assert revised.courses[0].district_name == "무악재"
    assert revised.courses[0].stops[0].place_id != original.courses[0].stops[0].place_id
    assert_valid(revised)


def test_shared_http_is_loop_local():
    async def client():
        first = Services.shared()
        second = Services.shared()
        assert first.tour.http is second.tour.http
        assert first.tour is not second.tour
        assert not first.tour.http.follow_redirects
        return first.tour.http

    first = asyncio.run(client())
    second = asyncio.run(client())
    assert first is not second
    asyncio.run(first.aclose())
    asyncio.run(second.aclose())


async def test_cache_prunes_expired_entries_only_at_capacity():
    cache = TTLCache(max_entries=2)
    fetch = AsyncMock(return_value=["fresh"])
    await cache.get_or_fetch("tour_api", ("live",), fetch)
    entries = cache._values
    entries[("tour_api", "expired")] = (0, ["expired"])
    assert await cache.get_or_fetch("tour_api", ("live",), fetch) == ["fresh"]
    assert cache._values is entries and len(entries) == 2
    await cache.get_or_fetch("tour_api", ("new",), fetch)
    assert set(cache._values) == {("tour_api", "live"), ("tour_api", "new")}
    assert fetch.await_count == 2

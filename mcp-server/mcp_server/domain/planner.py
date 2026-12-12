import asyncio
import hashlib
from dataclasses import dataclass
from datetime import date as Date, datetime, timedelta
from uuid import uuid4

import httpx

from mcp_server.clients.board_store import BoardStore
from mcp_server.clients.kakao_walk import KakaoWalkClient, WalkVerdict
from mcp_server.clients.kma_weather import KMAWeatherClient
from mcp_server.clients.seoul_events import SeoulEventsClient
from mcp_server.clients.tour_api import TourAPIClient
from mcp_server.config import Settings
from mcp_server.domain.constraints import CATEGORY_LABELS, STAY_RANGES, budget_limit, budget_soft_cap, clock, directions, estimate_walk, excluded, fits_hours, haversine, minutes, parse_hours, rhythm_penalty, schedule_restrictions, violations
from mcp_server.domain.districts import DISTRICTS, District, resolve_district_dynamic, resolve_origin, select_districts
from mcp_server.domain.weather_sun import KST, sunset_time
from mcp_server.models import AppliedAssumptions, Course, CoursePlan, Leg, OutingRequest, Place, PlanB, Stop, TopPick, WeatherInfo

AXES = {"A": "이동 최소", "B": "요청 활동·전시 포함", "C": "최저 예상 비용"}


@dataclass
class Services:
    tour: TourAPIClient
    events: SeoulEventsClient
    weather: KMAWeatherClient
    walk: KakaoWalkClient
    store: BoardStore
    settings: Settings

    @classmethod
    def shared(cls) -> "Services":
        loop = asyncio.get_running_loop()
        http = getattr(loop, "_outing_http", None)
        if http is None or http.is_closed:
            http = httpx.AsyncClient(limits=httpx.Limits(max_keepalive_connections=30, max_connections=60), follow_redirects=False)
            loop._outing_http = http
        return cls.create(http, Settings.from_env())

    @classmethod
    def create(cls, http: httpx.AsyncClient, settings: Settings) -> "Services":
        return cls(TourAPIClient(http, settings.data_go_kr_service_key), SeoulEventsClient(http, settings.seoul_open_api_key), KMAWeatherClient(http, settings.data_go_kr_service_key), KakaoWalkClient(http, settings.kakao_rest_api_key), BoardStore(http, settings), settings)


def normalize_request(values: dict, now: datetime) -> tuple[OutingRequest, AppliedAssumptions]:
    values = dict(values)
    defaults = []
    if values.get("date") is None:
        values["date"] = now.date().isoformat()
        defaults.append("날짜: 오늘 KST")
    target = Date.fromisoformat(values["date"])
    omitted_start = values.get("start_time") is None
    if omitted_start:
        if target == now.date() and now.hour >= 10:
            rounded = now.replace(second=0, microsecond=0) + timedelta(minutes=(-now.minute) % 30)
            if rounded < now:
                rounded += timedelta(minutes=30)
            if rounded.date() != target:
                raise ValueError("오늘 남은 시간이 부족합니다. 다음 날짜와 시작 시각을 지정해 주세요.")
            values["start_time"] = rounded.strftime("%H:%M")
        else:
            values["start_time"] = "14:00"
        defaults.append(f"시작 시각: {values['start_time']} KST")
    if values.get("duration_hours") is None:
        values["duration_hours"] = 4.0
        defaults.append("소요 시간: 4시간")
    if values.get("budget_amount") is None:
        default_budget = 50_000 * max(1, int(values.get("party_size") or 2))
        values["budget_amount"] = default_budget
        values["budget_scope"] = "total"
        defaults.append(f"예산: 총 {default_budget:,}원 참고 기준 (인당 50,000원)")
    for key in ("preferences", "exclusions"):
        values[key] = sorted({word.strip() for word in values.get(key) or [] if word.strip()})
    if not values.get("region_or_origin") or values.get("region_or_origin") in {"알아서 골라줘", "서울", "경기", "서울·경기"}:
        values["delegate_district"] = True
    request = OutingRequest.model_validate(values)
    if minutes(request.start_time) + request.duration_hours * 60 - 20 >= 1440:
        raise ValueError("당일 외출 코스만 지원합니다. 날짜·시작 시각·소요 시간을 조정해 주세요.")
    if request.end_time_limit and minutes(request.end_time_limit) <= minutes(request.start_time):
        raise ValueError("종료 시각은 같은 날 시작 시각 이후여야 합니다.")
    if request.is_origin_specific:
        if request.delegate_district:
            raise ValueError("출발지 기준 외출은 희망 권역을 함께 확인해 주세요.")
        resolve_origin(request.region_or_origin or "")
    basis = f"{request.region_or_origin} 출발지→첫 스팟 이동 포함" if request.is_origin_specific else f"{request.region_or_origin or '선정 권역'} 첫 스팟 집결 기준"
    notice = None
    if omitted_start:
        notice = f"시작 시각을 지정하지 않으셔서 {request.date} {request.start_time} {'출발지 출발' if request.is_origin_specific else '첫 장소 집결'} 기준으로 설계했어요. 실제 만나는 시각이나 소요 시간이 다르면 알려주세요!"
    return request, AppliedAssumptions(date_confirmed=request.date, start_time_confirmed=request.start_time, meeting_basis=basis, defaults_applied=defaults, start_time_notice=notice)


def preference_score(place: Place, preferences: list[str]) -> int:
    text = " ".join((place.name, CATEGORY_LABELS[place.category], *place.tags))
    aliases = {"맛집": "식당", "밥": "식당", "식사": "식당", "저녁": "식당", "점심": "식당", "2차": "카페", "놀": "체험", "공원": "산책"}
    shopping_penalty = int(place.category == "shopping" and not any(word in pref for pref in preferences for word in ("쇼핑", "소품", "편집샵", "플래그십", "스토어", "백화점", "팝업")))

    def matches(pref):
        if aliases.get(pref, pref) == "카페":
            return place.category == "cafe"
        return (pref in text or aliases.get(pref, pref) in text
                or any(tag in pref and tag in text for tag in ("전시", "카페", "산책", "체험", "식당", "쇼핑"))
                or ("실내" in pref and place.indoor))

    return 5 * sum(matches(pref) for pref in preferences) - shopping_penalty


def place_from_stop(stop: Stop) -> Place:
    opening, closing = parse_hours(stop.hours_note)
    closed, breaks = schedule_restrictions(stop.hours_note)
    return Place(place_id=stop.place_id, source=stop.source, name=stop.name, category=stop.category, indoor=stop.indoor, address=stop.address, lat=stop.lat, lng=stop.lng, fee_type=stop.fee_type, fee_label=stop.fee_label, cost_min=stop.cost_per_person_min, cost_max=stop.cost_per_person_max, hours_note=stop.hours_note, opens_min=opening, closes_min=closing, closed_weekdays=closed, break_intervals=breaks, detail_url=stop.detail_url, image_url=stop.image_url, image_copyright_type=stop.image_copyright_type, summary=stop.spot_summary, overview=stop.spot_overview)


def make_leg(name: str, lat: float, lng: float, destination: Place) -> Leg:
    distance, duration = estimate_walk(lat, lng, destination.lat, destination.lng)
    return Leg(from_name=name, to_name=destination.name, from_lat=lat, from_lng=lng, to_lat=destination.lat, to_lng=destination.lng, walk_min_estimate=duration, walk_m_estimate=distance, verification_label=f"도보 추정(약 {duration}분, 조회 지연)")


def route_legs(places: list[Place], request: OutingRequest) -> list[Leg]:
    legs = []
    if request.is_origin_specific:
        lat, lng = resolve_origin(request.region_or_origin or "")
        legs.append(make_leg(request.region_or_origin or "출발지", lat, lng, places[0]))
    legs.extend(make_leg(first.name, first.lat, first.lng, second) for first, second in zip(places, places[1:]))
    return legs


def build_course(places: list[Place], request: OutingRequest, district: District, course_id: str, weather: WeatherInfo, fixed_stays: list[int] | None = None, minimum_stops: int = 2, radius_m: int = 1600) -> Course | None:
    if not minimum_stops <= len(places) <= 5 or len({place.place_id for place in places}) != len(places):
        return None
    if any(excluded(place, request.exclusions) or haversine(district.lat, district.lng, place.lat, place.lng) > radius_m for place in places):
        return None
    legs = route_legs(places, request)
    travel = sum(leg.walk_min_estimate for leg in legs)
    desired = round(request.duration_hours * 60) - travel
    if request.end_time_limit:
        desired = min(desired, minutes(request.end_time_limit) - minutes(request.start_time) - travel)
    bounds = [STAY_RANGES[place.category] for place in places]
    candidates = []
    if fixed_stays:
        if len(fixed_stays) != len(places) or any(not low <= stay <= high for stay, (low, high) in zip(fixed_stays, bounds)):
            return None
        candidates.append(fixed_stays)
    else:
        for ordering in (list(range(len(places))), list(reversed(range(len(places))))):
            stays = [bound[0] for bound in bounds]
            remaining = max(0, desired - sum(stays))
            while remaining:
                changed = False
                for index in ordering:
                    addition = min(5, bounds[index][1] - stays[index], remaining)
                    stays[index] += addition
                    remaining -= addition
                    changed |= addition > 0
                if not changed:
                    break
            candidates.append(stays)
    for stays in candidates:
        cursor = minutes(request.start_time)
        stops = []
        for index, (place, stay) in enumerate(zip(places, stays)):
            if index or request.is_origin_specific:
                leg_index = index if request.is_origin_specific else index - 1
                cursor += legs[leg_index].walk_min_estimate
            finish = cursor + stay
            if not fits_hours(place, request.date, cursor, finish):
                break
            stops.append(Stop(
                order=index + 1, place_id=place.place_id, source=place.source, name=place.name,
                category=place.category, category_label=CATEGORY_LABELS[place.category], indoor=place.indoor,
                address=place.address, lat=place.lat, lng=place.lng, start_time=clock(cursor), end_time=clock(finish), stay_min=stay,
                fee_type=place.fee_type, fee_label=place.fee_label, cost_per_person_min=place.cost_min, cost_per_person_max=place.cost_max,
                hours_note=place.hours_note, detail_url=place.detail_url or f"https://map.kakao.com/link/search/{place.name}",
                kakao_directions_url=directions(place.name, place.lat, place.lng), image_url=place.image_url,
                image_copyright_type=place.image_copyright_type, spot_summary=place.summary, spot_overview=place.overview,
            ))
            cursor = finish
        if len(stops) != len(places):
            continue
        low, high = sum(place.cost_min for place in places), sum(place.cost_max for place in places)
        return Course(
            course_id=course_id, title=f"{district.name} {AXES[course_id]} 코스", axis_label=AXES[course_id], district_name=district.name,
            start_time=request.start_time, end_time=clock(cursor), total_duration_min=cursor - minutes(request.start_time),
            total_walk_min_estimate=travel, total_walk_m_estimate=sum(leg.walk_m_estimate for leg in legs),
            cost_total_min=low * request.party_size, cost_total_max=high * request.party_size,
            cost_per_person_min=low, cost_per_person_max=high,
            cost_basis_note="업종별 예상 비용 범위 + 공공데이터 공식 요금 합산; 확인되지 않은 공식 요금은 상한 검증 불가",
            weather_fit_note=weather.adjustment_note or ("일몰 전 야외 산책을 우선 고려했습니다." if weather.status == "pleasant" else "실내·실외 균형 구성"),
            stops=stops, legs=legs,
        )
    return None


COMPANION_AFFINITIES = {
    "couple": {"cafe": 4, "exhibition": 3, "attraction": 2, "restaurant": 1},
    "friends": {"restaurant": 4, "activity": 3, "cafe": 2, "exhibition": 1},
}


def candidate_courses(pool: list[Place], request: OutingRequest, district: District, axis: str, weather: WeatherInfo, minimum_stops: int = 2, radius_m: int = 1600, used_place_ids: set[str] | None = None) -> list[Course]:
    limit = 10 if weather.status == "severe" else 15
    sunset = sunset_time(Date.fromisoformat(request.date), district.lat, district.lng)
    used = used_place_ids or set()
    affinity = COMPANION_AFFINITIES.get(request.companion_type, COMPANION_AFFINITIES["couple"])
    scores = {place.place_id: preference_score(place, request.preferences) + affinity.get(place.category, 0) for place in pool}
    matches = {place.place_id: {pref for pref in request.preferences if preference_score(place, [pref]) > 0} for place in pool}
    streets = {place.place_id for place in pool if place.category in {"attraction", "activity"} and any(word in place.name for word in ("거리", "길", "특구"))}
    previous_street = bool(streets & used)
    pool = sorted((place for place in pool if not excluded(place, request.exclusions)), key=lambda place: (
        place.place_id in used, -scores[place.place_id],
        hashlib.sha256(f"{request.variant}:{place.place_id}".encode()).hexdigest() if request.variant else place.place_id,
    ))[:60]

    def rank(path, travel, costs, meal_penalty=0):
        identity = tuple(place.place_id for place in path)
        overlap = len(used.intersection(identity))
        street_penalty = max(0, len(streets.intersection(identity)) + previous_street - 1)
        coverage = len(set().union(*(matches[key] for key in identity)))
        score = sum(scores[key] for key in identity) / len(identity)
        if axis == "A":
            objective = (travel - 3 * coverage, travel, -score, costs)
        elif axis == "B":
            activities = sum(place.category in {"activity", "exhibition"} for place in path)
            objective = (-coverage, -activities, -score, travel)
        else:
            objective = (costs, -coverage, -score, travel)
        rotation = hashlib.sha256(f"{request.variant}:{identity}".encode()).hexdigest() if request.variant else identity
        return (overlap, street_penalty, meal_penalty, *objective), rotation

    def course_key(course):
        objective, rotation = rank(course.stops, course.total_walk_min_estimate, course.cost_total_max)
        rhythm = sum(rhythm_penalty(stop.category, minutes(stop.start_time)) for stop in course.stops)
        indoor = sum(stop.indoor for stop in course.stops) / len(course.stops)
        outdoor_day = sum(not stop.indoor and minutes(stop.end_time) <= minutes(sunset) for stop in course.stops)
        weather_penalty = -indoor * 10 if weather.status == "severe" else -outdoor_day * 2 if weather.status == "pleasant" else 0
        dinner_penalty = dinner and not any(stop.category == "restaurant" and 1050 <= minutes(stop.start_time) <= 1230 for stop in course.stops)
        return (dinner_penalty, objective, weather_penalty, rhythm, abs(course.total_duration_min - request.duration_hours * 60), rotation)

    cap = budget_limit(request) if request.budget_is_hard_cap else budget_soft_cap(request)
    dinner = "저녁" in request.preferences
    start = minutes(request.start_time)
    paths: list[list[Place]] = [[]]
    results = []
    for depth in range(1, 6):
        expanded = []
        for path in paths:
            for place in pool:
                if any(previous.place_id == place.place_id for previous in path):
                    continue
                if sum(previous.category == place.category for previous in path) >= (1 if place.category == "restaurant" else 2):
                    continue
                if path and estimate_walk(path[-1].lat, path[-1].lng, place.lat, place.lng)[1] > limit:
                    continue
                proposal = [*path, place]
                if cap is not None and (sum(item.cost_max for item in proposal) * request.party_size > cap or (request.budget_is_hard_cap and any(item.fee_type == "check_required" for item in proposal))):
                    continue
                if request.is_origin_specific and not path:
                    origin_lat, origin_lng = resolve_origin(request.region_or_origin or "")
                    if estimate_walk(origin_lat, origin_lng, place.lat, place.lng)[1] > limit:
                        continue
                expanded.append(proposal)

        def score_path(path):
            legs = route_legs(path, request)
            travel = sum(leg.walk_min_estimate for leg in legs)
            costs = sum(place.cost_max for place in path)
            indoor = sum(place.indoor for place in path)
            meal_penalty = 0
            if dinner:
                latest = start
                for index, place in enumerate(path):
                    if index or request.is_origin_specific:
                        latest += legs[index if request.is_origin_specific else index - 1].walk_min_estimate
                    if place.category == "restaurant":
                        meal_penalty = 1 if latest < 1050 else -1
                        break
                    latest += STAY_RANGES[place.category][1]
            key = (-indoor if weather.status == "severe" else 0, rank(path, travel, costs, meal_penalty))
            return key, travel, path

        ranked = sorted(map(score_path, expanded), key=lambda item: item[0])
        if axis == "C" and len(ranked) > 120:
            ranked = ranked[:90] + sorted(ranked[90:], key=lambda item: item[1])[:30]
        paths = [path for _, _, path in ranked[:120]]
        if depth >= minimum_stops:
            for path in paths:
                course = build_course(path, request, district, axis, weather, minimum_stops=minimum_stops, radius_m=radius_m)
                if course and abs(course.total_duration_min - request.duration_hours * 60) <= 20:
                    results.append(course)
    return sorted(results, key=course_key)


def replacement_valid(course: Course, index: int, replacement: Place, pool: list[Place], request: OutingRequest, district: District, weather: WeatherInfo) -> Course | None:
    by_id = {place.place_id: place for place in pool}
    places = []
    for stop in course.stops:
        place = place_from_stop(stop)
        fresh = by_id.get(stop.place_id)
        if fresh:
            place = place.model_copy(update={key: getattr(fresh, key) for key in ("opens_min", "closes_min", "event_start", "event_end", "closed_weekdays", "break_intervals", "tags")})
        places.append(place)
    places[index] = replacement
    stays = [stop.stay_min for stop in course.stops]
    travel = sum(leg.walk_min_estimate for leg in route_legs(places, request))
    excess = max(0, travel - course.total_walk_min_estimate)
    stays[index] = max(STAY_RANGES[replacement.category][0], stays[index] - excess)
    candidate = build_course(places, request, district, course.course_id, weather, stays)
    if candidate and not violations(candidate, request, 10 if weather.status == "severe" else 15):
        return candidate
    return None


def map_plan_b(course: Course, pool: list[Place], request: OutingRequest, district: District, weather: WeatherInfo) -> None:
    used = {stop.place_id for stop in course.stops}
    for index, stop in enumerate(course.stops):
        compatible = {stop.category} if stop.category == "restaurant" else {"cafe", "exhibition", "activity", "shopping", "attraction"}
        alternatives = sorted((place for place in pool if place.place_id not in used and place.category in compatible and not excluded(place, request.exclusions)), key=lambda place: (place.category != stop.category, place.indoor != stop.indoor, estimate_walk(stop.lat, stop.lng, place.lat, place.lng)[1], place.place_id))
        for place in alternatives:
            walk = estimate_walk(stop.lat, stop.lng, place.lat, place.lng)[1]
            if walk > (10 if weather.status == "severe" else 15):
                continue
            if not replacement_valid(course, index, place, pool, request, district, weather):
                continue
            stop.plan_b = PlanB(place_id=place.place_id, source=place.source, name=place.name, category_label=CATEGORY_LABELS[place.category], address=place.address, lat=place.lat, lng=place.lng, walk_min_estimate=walk, fee_label=place.fee_label, kakao_directions_url=directions(place.name, place.lat, place.lng))
            break


async def verify_course(course: Course, walk: KakaoWalkClient, limit: int) -> bool:
    verdicts = await asyncio.gather(*(walk.verify(leg.from_lat, leg.from_lng, leg.to_lat, leg.to_lng, limit) for leg in course.legs))
    if any(verdict in {WalkVerdict.NO_ROUTE, WalkVerdict.EXCEEDED_LIMIT} for verdict in verdicts):
        return False
    for leg, verdict in zip(course.legs, verdicts):
        if verdict == WalkVerdict.VERIFIED_WITHIN_LIMIT:
            leg.verification_status = "verified_walk_route"
            leg.verification_label = "도보 실제 경로 조회"
    return True


def new_identity(plan: CoursePlan, base_url: str, now: datetime) -> None:
    plan.course_code = f"tc_{plan.request.date.replace('-', '')}_{uuid4().hex[:12]}"
    plan.created_at_kst = now.isoformat()
    plan.board_url = f"{base_url}/c/{plan.course_code}"


def edit_template(request: OutingRequest) -> str:
    companion = {"couple": "연인", "flirt": "썸·소개팅", "friends": "친구 모임"}[request.companion_type]
    scope = "총" if request.budget_scope == "total" else "인당"
    return f"[지역: {request.region_or_origin or '권역 위임'} / 일시: {request.date} {request.start_time} KST / 종료 상한: {request.end_time_limit or '미지정'} / 소요시간: {request.duration_hours:g}시간 / 동행: {companion} {request.party_size}명 / 예산: {scope} {request.budget_amount:,}원{' 이내' if request.budget_is_hard_cap else ' 참고'} / 이동: 도보 / 선호·제외: {', '.join(request.preferences) or '선호 없음'} 선호, {', '.join(request.exclusions) or '제외 없음'} 제외]"


async def fetch_district(services: Services, district: District, request: OutingRequest, now: datetime, radius_m: int = 1600) -> tuple[list[Place], WeatherInfo]:
    tour, events, weather = await asyncio.gather(services.tour.places(district, request.date, radius_m), services.events.places(district, request.date, radius_m), services.weather.weather(district, request.date, request.start_time, request.duration_hours, now))
    pool = {}
    coordinates = set()
    for place in sorted([*tour, *events], key=lambda place: place.place_id):
        identity = (place.name.replace(" ", ""), round(place.lat, 4), round(place.lng, 4))
        if identity not in coordinates:
            pool[place.place_id] = place
            coordinates.add(identity)
    return list(pool.values()), weather


async def _plan(services: Services, values: dict, now: datetime, exclude_ids: set[str] | None = None, persist: bool = True, original_course: Course | None = None) -> CoursePlan:
    request, assumptions = normalize_request(values, now)
    if request.delegate_district:
        districts = select_districts(request.companion_type, request.preferences, variant=request.variant)
        if request.region_or_origin in {"서울", "경기"}:
            desired_region = "seoul" if request.region_or_origin == "서울" else "gyeonggi"
            restricted = [district for district in districts if district.region == desired_region]
            restricted.extend(district for district in DISTRICTS if district.region == desired_region and district not in restricted)
            districts = restricted[:3]
        seed = districts[0]
        seed_weather = await services.weather.weather(seed, request.date, request.start_time, request.duration_hours, now)
        if seed_weather.status == "severe":
            ranked = select_districts(request.companion_type, request.preferences, severe=True, variant=request.variant)
            if request.region_or_origin in {"서울", "경기"}:
                ranked = [district for district in ranked if district.region == desired_region]
                ranked.extend(district for district in sorted(DISTRICTS, key=lambda district: (-district.indoor_score, district.name)) if district.region == desired_region and district not in ranked)
            districts = [seed, *[district for district in ranked if district != seed][:2]]
    else:
        districts = [await resolve_district_dynamic(request.region_or_origin or "", services.tour, original_course)]
    fetched = await asyncio.gather(*(fetch_district(services, district, request, now) for district in districts))
    if request.delegate_district and any(result[1].status == "severe" for result in fetched):
        pairs = sorted(zip(districts, fetched), key=lambda pair: (-pair[0].indoor_score, pair[0].name))
        districts = [pair[0] for pair in pairs]
        fetched = [pair[1] for pair in pairs]
    weather = max((result[1] for result in fetched), key=lambda result: {"severe": 4, "fetch_failed": 3, "out_of_range": 2, "normal": 1, "pleasant": 0}[result.status])
    if len(districts) > 1:
        weather.adjustment_note = (weather.adjustment_note or "") + " 권역별 예보 중 가장 보수적인 기상 상태를 적용했습니다."
    assumptions.weather_base_time_kst = weather.base_time_kst
    assumptions.sunset_time_kst = sunset_time(Date.fromisoformat(request.date), districts[0].lat, districts[0].lng)
    courses, relaxed = [], []
    used_combinations = set()
    used_place_ids: set[str] = set()
    unavailable_b = False
    for axis_index, axis in enumerate(AXES):
        district_index = axis_index if request.delegate_district else 0
        district = districts[district_index]
        pool = [place for place in fetched[district_index][0] if place.place_id not in (exclude_ids or set())]
        candidates = candidate_courses(pool, request, district, axis, weather, used_place_ids=used_place_ids)
        if not candidates:
            candidates = candidate_courses(pool, request.model_copy(update={"budget_is_hard_cap": False, "budget_amount": None}), district, "C", weather, used_place_ids=used_place_ids)
            for candidate in candidates:
                candidate.course_id = axis
                candidate.axis_label = AXES[axis]
                candidate.title = f"{district.name} {AXES[axis]} 코스"
        normal, budget_relaxed = [], []
        candidate_combinations = set()
        for course in candidates:
            identity = tuple(sorted(stop.place_id for stop in course.stops))
            if identity in used_combinations or identity in candidate_combinations:
                continue
            candidate_combinations.add(identity)
            problems = violations(course, request, 10 if weather.status == "severe" else 15)
            if not problems:
                normal.append(course)
            elif all(problem.startswith(("예산 상한", "공식 요금")) for problem in problems):
                course.relaxed_note = "조건을 조금 넓힌 참고 대안: " + "; ".join(problems)
                budget_relaxed.append(course)
        selected = None
        verified_candidates = 0
        for candidate in normal:
            map_plan_b(candidate, fetched[district_index][0], request, district, weather)
            if any(stop.plan_b is None for stop in candidate.stops):
                unavailable_b = True
                continue
            verified_candidates += 1
            if await verify_course(candidate, services.walk, 10 if weather.status == "severe" else 15):
                selected = candidate
                break
            if verified_candidates == 2:
                break
        if selected:
            used_combinations.add(tuple(sorted(stop.place_id for stop in selected.stops)))
            courses.append(selected)
            if not request.delegate_district:
                used_place_ids.update(stop.place_id for stop in selected.stops)
        elif budget_relaxed:
            soft_cap = budget_soft_cap(request)
            budget_relaxed.sort(key=lambda course: (soft_cap is not None and course.cost_total_max > soft_cap, course.cost_total_max))
            for candidate in budget_relaxed[:3]:
                if await verify_course(candidate, services.walk, 10 if weather.status == "severe" else 15):
                    map_plan_b(candidate, pool, request.model_copy(update={"budget_is_hard_cap": False}), district, weather)
                    relaxed.append(candidate)
                    used_combinations.add(tuple(sorted(stop.place_id for stop in candidate.stops)))
                    break
    soft_cap = budget_soft_cap(request)
    if len(courses) <= 1 and not any(soft_cap is None or course.cost_total_max <= soft_cap for course in relaxed):
        expanded_by_district = {}
        relaxed_request = request.model_copy(update={"budget_is_hard_cap": False, "budget_amount": None})
        for axis_index, axis in enumerate(AXES):
            if any(course.course_id == axis for course in courses):
                continue
            district_index = axis_index if request.delegate_district else 0
            district = districts[district_index]
            pool = [place for place in fetched[district_index][0] if place.place_id not in (exclude_ids or set())]
            candidates = [course for course in candidate_courses(pool, relaxed_request, district, axis, weather, minimum_stops=1) if len(course.stops) == 1]
            relaxation = "스팟 수를 1곳으로 완화"
            if not any(soft_cap is None or course.cost_total_max <= soft_cap for course in candidates) and pool:
                if district.name not in expanded_by_district:
                    expanded_pool, _ = await fetch_district(services, district, request, now, radius_m=2400)
                    expanded_pool = [place for place in expanded_pool if place.place_id not in (exclude_ids or set())]
                    expanded_candidates = candidate_courses(expanded_pool, relaxed_request, district, "C", weather, radius_m=2400)
                    expanded_candidates.sort(key=lambda course: course.cost_total_max)
                    expanded_by_district[district.name] = expanded_pool, expanded_candidates
                _, ranked = expanded_by_district[district.name]
                expanded_candidates = [course.model_copy(deep=True) for course in ranked[:3]]
                for candidate in expanded_candidates:
                    candidate.course_id = axis
                    candidate.axis_label = AXES[axis]
                    candidate.title = f"{district.name} {AXES[axis]} 코스"
                    candidate.relaxed_note = "탐색 반경을 1.6km에서 2.4km로 완화"
                candidates.extend(expanded_candidates)
            candidates.sort(key=lambda course: (soft_cap is not None and course.cost_total_max > soft_cap, course.cost_total_max))
            for candidate in candidates[:3]:
                identity = tuple(sorted(stop.place_id for stop in candidate.stops))
                problems = violations(candidate, request, 10 if weather.status == "severe" else 15)
                if identity in used_combinations or any(not problem.startswith(("예산 상한", "공식 요금")) for problem in problems):
                    continue
                if await verify_course(candidate, services.walk, 10 if weather.status == "severe" else 15):
                    candidate.relaxed_note = "조건을 조금 넓힌 참고 대안: " + "; ".join([candidate.relaxed_note or relaxation, *problems])
                    relaxed.append(candidate)
                    used_combinations.add(identity)
                    break
    within_cap = [course for course in relaxed if soft_cap is None or course.cost_total_max <= soft_cap]
    cheapest_by_axis = {}
    for course in sorted(within_cap or relaxed, key=lambda course: course.cost_total_max):
        cheapest_by_axis.setdefault(course.course_id, course)
    relaxed = list(cheapest_by_axis.values())[:3]
    if not within_cap and soft_cap is not None:
        for course in relaxed:
            overrun = course.cost_total_max - budget_limit(request)
            details = (course.relaxed_note or "").removeprefix("조건을 조금 넓힌 참고 대안: ").split("; ")
            details = [detail for detail in details if detail and not detail.startswith("예산 상한")]
            details.insert(0, f"예산 상한 {overrun:,}원 초과")
            course.relaxed_note = f"예산 허용 범위(최대 {soft_cap:,}원) 내 구성 가능한 코스가 없어 최저 예상 비용 참고 대안을 표시합니다 ({'; '.join(details)})."
    preferred = next((course for course in courses if course.course_id == "B"), None) if request.preferences else None
    top = preferred or (min(courses, key=lambda course: (course.cost_total_max, course.total_walk_min_estimate, course.course_id)) if courses else None)
    disclaimers = [
        "식사·카페 등 메뉴에 따라 달라지는 비용은 업종별 추정 범위이며 실제 금액과 다를 수 있습니다.",
        "영업시간·휴무·행사 일정은 공공데이터 기준이므로 방문 전 확인 링크로 재확인해 주세요.",
        "제외 조건은 키워드 기준 배제이며 알레르기·식재료 안전을 의학적으로 보장하지 않으므로 매장에 재확인해 주세요.",
        "장소·사진 출처: 한국관광공사 TourAPI, 서울시 문화행사 정보; 예보 출처: 기상청 단기예보. 공공기관의 후원·보증을 의미하지 않습니다.",
    ]
    disclaimers.extend(sorted(services.tour.warnings | services.events.warnings))
    if len(courses) < 3:
        disclaimers.append(f"절대 상한을 검증한 정상 코스는 {len(courses)}개입니다. 공공 장소 후보 부족 또는 조건·동선 검증 탈락으로 3안을 채우지 않았습니다.")
    if unavailable_b:
        disclaimers.append("근처 대안을 검증하지 못한 일부 후보는 정상 코스에서 제외했습니다.")
    plan = CoursePlan(
        course_code="", created_at_kst=now.isoformat(), board_url="", request=request, applied_assumptions=assumptions,
        weather=weather, top_pick=TopPick(course_id=top.course_id if top else None, reason=f"{top.course_id}안은 {top.axis_label}을 반영하고 총 {top.cost_total_max:,}원 이내의 추정 비용으로 절대 상한을 충족한 코스입니다." if top else "현재 조건에서 절대 상한을 검증한 코스가 없어 조건 조정이 필요합니다."),
        courses=courses, relaxed_alternatives=relaxed if len(courses) <= 1 else [], edit_template_line=edit_template(request), disclaimers=disclaimers,
    )
    new_identity(plan, services.settings.course_board_base_url, now)
    await services.tour.enrich_selected_summaries([stop for course in [*plan.courses, *plan.relaxed_alternatives] for stop in course.stops])
    return await services.store.save(plan) if persist else plan


async def plan_outing_async(*, services: Services | None = None, now: datetime | None = None, **values) -> CoursePlan:
    now = (now or datetime.now(KST)).astimezone(KST)
    if services is not None:
        return await _plan(services, values, now)
    return await _plan(Services.shared(), values, now)

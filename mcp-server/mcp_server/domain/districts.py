import asyncio
import math
import re
from dataclasses import dataclass
from statistics import median

from mcp_server.models import Course


@dataclass(frozen=True)
class District:
    name: str
    lat: float
    lng: float
    nx: int
    ny: int
    region: str
    vibe_tags: tuple[str, ...]
    indoor_score: int
    aliases: tuple[str, ...]


DISTRICTS = (
    District("성수", 37.5445, 127.0560, 61, 126, "seoul", ("전시", "카페", "연인"), 9, ("성수동", "성수역", "서울숲")),
    District("홍대·연남", 37.5575, 126.9245, 59, 127, "seoul", ("친구", "활동", "카페"), 8, ("홍대", "연남", "홍대입구역", "연남동", "홍대입구")),
    District("익선·종로", 37.5730, 126.9900, 60, 127, "seoul", ("한옥", "카페", "썸"), 8, ("익선", "종로", "익선동", "종로3가역")),
    District("을지로", 37.5660, 126.9920, 60, 127, "seoul", ("전시", "친구", "실내"), 9, ("을지로3가역",)),
    District("강남·신사", 37.5190, 127.0230, 61, 126, "seoul", ("쇼핑", "실내", "썸"), 10, ("강남", "신사", "가로수길", "신사역")),
    District("잠실·석촌", 37.5100, 127.1030, 62, 126, "seoul", ("산책", "호수", "연인"), 7, ("잠실", "석촌", "석촌호수", "잠실역")),
    District("한남·이태원", 37.5350, 126.9980, 60, 126, "seoul", ("전시", "연인", "카페"), 8, ("한남", "이태원", "한남동", "이태원역")),
    District("북촌·삼청", 37.5820, 126.9830, 60, 127, "seoul", ("산책", "한옥", "전시"), 6, ("북촌", "삼청", "안국역", "삼청동")),
    District("여의도", 37.5250, 126.9250, 59, 126, "seoul", ("산책", "쇼핑", "친구"), 8, ("여의도역", "여의나루역")),
    District("수원 행궁동", 37.2830, 127.0150, 60, 121, "gyeonggi", ("산책", "한옥", "카페"), 6, ("수원", "행궁동", "수원화성")),
    District("분당 정자·판교", 37.3660, 127.1080, 62, 123, "gyeonggi", ("카페", "실내", "연인"), 9, ("분당", "정자", "판교", "정자역")),
    District("일산 호수공원", 37.6580, 126.7660, 56, 129, "gyeonggi", ("산책", "호수", "친구"), 5, ("일산", "호수공원", "정발산역")),
)

ORIGINS = {
    "홍대입구역": (37.5572, 126.9245),
    "성수역": (37.5446, 127.0559),
    "안국역": (37.5765, 126.9855),
    "신사역": (37.5163, 127.0203),
    "잠실역": (37.5133, 127.1002),
    "여의도역": (37.5216, 126.9243),
    "정자역": (37.3660, 127.1080),
    "을지로3가역": (37.5663, 126.9921),
    "종로3가역": (37.5716, 126.9918),
    "이태원역": (37.5345, 126.9946),
    "여의나루역": (37.5271, 126.9329),
    "정발산역": (37.6595, 126.7735),
}


EXTRA_LOCALITIES = {
    alias: (lat, lng, region)
    for region, entries in (
        ("seoul", (
            ("강남구", 37.5172, 127.0473), ("강동구", 37.5301, 127.1238),
            ("강북구 강북", 37.6396, 127.0257), ("강서구 강서", 37.5509, 126.8495),
            ("관악구 관악", 37.4784, 126.9516), ("광진구 광진", 37.5385, 127.0823),
            ("구로구", 37.4955, 126.8876), ("금천구 금천", 37.4569, 126.8955),
            ("노원구", 37.6542, 127.0568), ("도봉구", 37.6688, 127.0471),
            ("동대문구", 37.5744, 127.0397), ("동작구 동작", 37.5124, 126.9393),
            ("마포구", 37.5663, 126.9016), ("서대문구", 37.5791, 126.9368),
            ("서초구", 37.4836, 127.0327), ("성동구 성동", 37.5634, 127.0369),
            ("성북구 성북", 37.5894, 127.0167), ("송파구", 37.5145, 127.1059),
            ("양천구 양천", 37.5170, 126.8665), ("영등포구", 37.5264, 126.8963),
            ("용산구", 37.5325, 126.9905), ("은평구 은평", 37.6027, 126.9291),
            ("종로구", 37.5735, 126.9790), ("중구", 37.5641, 126.9979),
            ("중랑구", 37.6063, 127.0928), ("노원 노원역", 37.65627, 127.06328),
            ("공릉 공릉동 공릉역", 37.62574, 127.07290), ("합정 합정역", 37.54946, 126.91381),
            ("망원 망원동 망원역", 37.55609, 126.91005), ("상수 상수역", 37.54772, 126.92285),
            ("건대 건대입구 건대입구역", 37.54037, 127.06919), ("혜화 혜화역 대학로", 37.58234, 127.00184),
            ("신촌 신촌역", 37.55513, 126.93693), ("이대 이대역", 37.55673, 126.94601),
            ("명동 명동역", 37.56099, 126.98633), ("용산 용산역", 37.52985, 126.96456),
            ("신용산 신용산역", 37.52917, 126.96789), ("서울역", 37.5559, 126.9723),
            ("압구정", 37.52707, 127.02846), ("청담", 37.51937, 127.05335),
            ("삼성", 37.50884, 127.06316), ("코엑스", 37.5125, 127.0590),
            ("선릉", 37.50429, 127.04820), ("역삼", 37.50062, 127.03646),
            ("교대", 37.49396, 127.01467), ("서초", 37.49190, 127.00792),
            ("사당", 37.47696, 126.98165), ("영등포", 37.51550, 126.90763),
            ("문래 문래동", 37.51793, 126.89476), ("목동", 37.52607, 126.86493),
            ("마곡", 37.56018, 126.82545), ("마포", 37.53957, 126.94593),
            ("공덕", 37.54260, 126.95210), ("왕십리", 37.56124, 127.03695),
            ("성신여대", 37.59261, 127.01644), ("수유", 37.63805, 127.02573),
            ("창동", 37.65309, 127.04727), ("도봉", 37.67956, 127.04560),
            ("강동", 37.53580, 127.13248), ("천호", 37.53864, 127.12331),
            ("송파", 37.49970, 127.11218), ("방이", 37.50886, 127.12613),
            ("구로", 37.50304, 126.88197), ("신림", 37.48420, 126.92972),
            ("샤로수길", 37.4785, 126.9545), ("연신내", 37.61923, 126.92104),
            ("불광", 37.61055, 126.92982), ("연희동", 37.5668, 126.9307),
            ("서촌", 37.5794, 126.9694), ("경복궁", 37.57576, 126.97353),
            ("광화문", 37.57153, 126.97717), ("시청", 37.56572, 126.97709),
            ("동대문", 37.57169, 127.01093), ("청량리", 37.57996, 127.04459),
            ("회기", 37.58946, 127.05758), ("경희대", 37.5936, 127.0527),
            ("외대", 37.59607, 127.06355), ("중랑", 37.59492, 127.07612),
            ("상봉", 37.59558, 127.08572), ("노량진", 37.51353, 126.94101),
            ("동작역", 37.5029, 126.9803), ("서대문", 37.5658, 126.9666),
        )),
        ("gyeonggi", (
            ("수원", 37.2636, 127.0286), ("수원역", 37.2657, 127.0001),
            ("광교", 37.2850, 127.0571), ("영통", 37.25157, 127.07139),
            ("용인", 37.2411, 127.1776), ("기흥", 37.27506, 127.11591),
            ("수지", 37.3221, 127.0978), ("성남", 37.4200, 127.1267),
            ("분당", 37.3828, 127.1189), ("판교", 37.39476, 127.11122),
            ("서현", 37.38513, 127.12359), ("야탑", 37.41119, 127.12872),
            ("고양", 37.6584, 126.8320), ("일산", 37.6820, 126.7701),
            ("화정", 37.63459, 126.83265), ("파주", 37.7602, 126.7800),
            ("헤이리", 37.7890, 126.6994), ("김포", 37.6153, 126.7156),
            ("부천", 37.5034, 126.7660), ("광명", 37.4786, 126.8646),
            ("안양", 37.3943, 126.9568), ("범계", 37.38979, 126.95081),
            ("평촌", 37.39429, 126.96388), ("과천", 37.4292, 126.9876),
            ("의왕", 37.3449, 126.9683), ("군포", 37.3617, 126.9352),
            ("산본", 37.35810, 126.93327), ("안산", 37.3219, 126.8309),
            ("시흥", 37.3801, 126.8029), ("화성", 37.1995, 126.8313),
            ("동탄", 37.2003, 127.0956), ("오산", 37.1498, 127.0772),
            ("평택", 36.9921, 127.1129), ("안성", 37.0080, 127.2797),
            ("이천", 37.2720, 127.4350), ("여주", 37.2983, 127.6370),
            ("광주", 37.4294, 127.2551), ("하남", 37.5393, 127.2148),
            ("미사", 37.56093, 127.19388), ("구리", 37.5943, 127.1296),
            ("남양주", 37.6360, 127.2165), ("다산", 37.6241, 127.1500),
            ("의정부", 37.7381, 127.0337), ("양주", 37.7853, 127.0458),
            ("동두천", 37.9037, 127.0606), ("포천", 37.8949, 127.2003),
            ("연천", 38.0964, 127.0750), ("가평", 37.8315, 127.5095),
            ("양평", 37.4917, 127.4876),
        )),
    )
    for names, lat, lng in entries
    for alias in names.split()
}

UNSUPPORTED = re.compile(
    r"부산|제주|대구|대전|광주\s*광역시|울산|인천|강릉|속초|경주|전주|여수|세종시|세종특별자치시|"
    r"강원|충청|충북|충남|전라|전북|전남|경상|경북|경남|춘천|원주|청주|천안|포항|창원|목포|순천|군산|안동|김해|서귀포"
)
LOCATION_ERROR = "서울·경기 지역명을 확인하지 못했습니다. 예: 성수, 합정, 노원, 공릉, 수원 행궁동"


def lat_lng_to_kma_grid(lat: float, lng: float) -> tuple[int, int]:
    radius = 6371.00877 / 5.0
    first, second = math.radians(30), math.radians(60)

    def tangent(angle):
        return math.tan(math.pi / 4 + angle / 2)

    cone = math.log(math.cos(first) / math.cos(second)) / math.log(tangent(second) / tangent(first))
    scale = radius * math.cos(first) * tangent(first) ** cone / cone
    origin = scale / tangent(math.radians(38)) ** cone
    distance = scale / tangent(math.radians(lat)) ** cone
    theta = math.radians(lng - 126) * cone
    return math.floor(distance * math.sin(theta) + 43.5), math.floor(origin - distance * math.cos(theta) + 136.5)


def _district(name: str, lat: float, lng: float, region: str) -> District:
    return District(name, lat, lng, *lat_lng_to_kma_grid(lat, lng), region, (), 0, ())


def _locality(text: str) -> str | None:
    for word in reversed(text.split()):
        if word in EXTRA_LOCALITIES:
            return word
        if word.endswith("역") and word[:-1] in EXTRA_LOCALITIES:
            return word[:-1]
    return max((name for name in EXTRA_LOCALITIES if name in text), key=len, default=None)


def resolve_district(text: str) -> District:
    if UNSUPPORTED.search(text):
        raise ValueError(LOCATION_ERROR)
    matches = [(len(alias), district) for district in DISTRICTS for alias in (district.name, *district.aliases) if alias in text]
    if matches:
        return max(matches, key=lambda item: item[0])[1]
    if name := _locality(text):
        return _district(name, *EXTRA_LOCALITIES[name])
    raise ValueError(LOCATION_ERROR)


def resolve_origin(text: str) -> tuple[float, float]:
    for alias, coords in sorted(ORIGINS.items(), key=lambda item: -len(item[0])):
        if alias in text:
            return coords
    if not UNSUPPORTED.search(text) and (name := _locality(text)):
        return EXTRA_LOCALITIES[name][:2]
    raise ValueError("출발지 좌표를 확인할 수 없습니다. 지원되는 역 이름 또는 첫 스팟 집결 기준으로 요청해 주세요.")


def _coordinates(rows):
    for row in rows:
        try:
            lat, lng = float(row["mapy"]), float(row["mapx"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if 36.8 <= lat <= 38.3 and 126.3 <= lng <= 127.9:
            yield lat, lng


async def resolve_district_dynamic(text: str, tour_client, original_course: Course | None = None) -> District:
    keyword = " ".join(text.split())
    try:
        return resolve_district(keyword)
    except ValueError:
        if not keyword or UNSUPPORTED.search(keyword):
            raise
    results = await asyncio.gather(*(
        tour_client._items("searchKeyword2", quiet=True, keyword=keyword, areaCode=code)
        for code in (1, 31)
    ))
    areas = [(region, list(_coordinates(rows))) for region, rows in zip(("seoul", "gyeonggi"), results)]
    preferred = "gyeonggi" if keyword.startswith("경기") else "seoul"
    region, points = max(areas, key=lambda area: (len(area[1]), area[0] == preferred))
    if points:
        return _district(keyword, *(median(axis) for axis in zip(*points)), region)
    if original_course and original_course.stops:
        stops = original_course.stops
        lat, lng = median(stop.lat for stop in stops), median(stop.lng for stop in stops)
        if not (37.42 <= lat <= 37.71 and 126.76 <= lng <= 127.19):
            region = "gyeonggi"
        else:
            region = next(("gyeonggi" if stop.address.startswith("경기") else "seoul"
                           for stop in stops if stop.address.startswith(("경기", "서울"))), preferred)
        return _district(original_course.district_name, lat, lng, region)
    raise ValueError(LOCATION_ERROR)


def select_districts(companion_type: str, preferences: list[str], severe: bool = False, variant: int = 0) -> list[District]:
    companion = {"couple": "연인", "flirt": "썸", "friends": "친구"}[companion_type]
    ranked = sorted(DISTRICTS, key=lambda district: (
        -(sum(any(tag in pref or pref in tag for tag in district.vibe_tags) for pref in preferences) * 4
          + (companion in district.vibe_tags) * 3 + district.indoor_score * (2 if severe else 0)),
        district.name,
    ))
    offset = variant * 3 % len(ranked)
    return (ranked[offset:] + ranked[:offset])[:3]

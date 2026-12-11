from dataclasses import dataclass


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


def resolve_district(text: str) -> District:
    matches = [(len(alias), district) for district in DISTRICTS for alias in (district.name, *district.aliases) if alias in text]
    if not matches:
        raise ValueError("서울·경기 대표 외출 권역을 지정해 주세요. 예: 성수, 홍대·연남, 수원 행궁동")
    return max(matches, key=lambda item: item[0])[1]


def resolve_origin(text: str) -> tuple[float, float]:
    for alias, coords in sorted(ORIGINS.items(), key=lambda item: -len(item[0])):
        if alias in text:
            return coords
    raise ValueError("출발지 좌표를 확인할 수 없습니다. 지원되는 역 이름 또는 첫 스팟 집결 기준으로 요청해 주세요.")


def select_districts(companion_type: str, preferences: list[str], severe: bool = False, variant: int = 0) -> list[District]:
    companion = {"couple": "연인", "flirt": "썸", "friends": "친구"}[companion_type]
    ranked = sorted(DISTRICTS, key=lambda district: (
        -(sum(any(tag in pref or pref in tag for tag in district.vibe_tags) for pref in preferences) * 4
          + (companion in district.vibe_tags) * 3 + district.indoor_score * (2 if severe else 0)),
        district.name,
    ))
    offset = variant * 3 % len(ranked)
    return (ranked[offset:] + ranked[:offset])[:3]

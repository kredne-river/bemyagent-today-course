import math
import re
from html import unescape
from datetime import date
from urllib.parse import quote

from mcp_server.models import Course, OutingRequest, Place

CATEGORY_LABELS = {"restaurant": "식당", "cafe": "카페", "exhibition": "전시·행사", "attraction": "관광·산책", "activity": "체험", "shopping": "쇼핑"}
COST_RANGES = {"restaurant": (15000, 22000), "cafe": (6000, 12000), "exhibition": (0, 20000), "attraction": (0, 5000), "activity": (10000, 25000), "shopping": (0, 15000)}
STAY_RANGES = {"restaurant": (45, 80), "cafe": (45, 100), "exhibition": (60, 120), "attraction": (30, 80), "activity": (60, 120), "shopping": (30, 75)}


def clean_public_text(value: object, limit: int = 130) -> str:
    text = re.sub(r"<[^>]*>", " ", unescape(str(value or "")))
    return " ".join(text.split())[:limit].rstrip()


def clean_multiline(value: object) -> str:
    text = re.sub(r"<br\s*/?>", "\n", unescape(str(value or "")), flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return "\n".join(line for raw in text.splitlines() if (line := " ".join(raw.split())))


def concise_summary(value: object) -> str:
    text = " ".join(clean_multiline(value).split())
    sentences = re.findall(r".+?[.!?。](?=\s|$|[^\d\s])", text)
    summary = sentences[0].strip() if sentences else text
    if len(summary) < 38 and len(sentences) > 1:
        combined = summary + " " + sentences[1].strip()
        if len(combined) <= 135:
            summary = combined
    if len(summary) > 150:
        words = summary.split()
        kept = []
        for word in words:
            if len(" ".join([*kept, word])) > 149:
                break
            kept.append(word)
        summary = " ".join(kept) + "…"
    return summary


def concise_menu(value: object) -> str:
    text = " ".join(clean_multiline(value).split())
    if len(text) <= 60:
        return text
    boundaries = [match.start() for match in re.finditer(r"[/,]", text) if match.start() <= 60]
    if boundaries:
        return text[:boundaries[-1]].rstrip() + "…"
    words = text.split()
    kept = []
    for word in words:
        if len(" ".join([*kept, word])) > 59:
            break
        kept.append(word)
    return " ".join(kept) + "…"


def minutes(value: str) -> int:
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def clock(value: int) -> str:
    if not 0 <= value < 1440:
        raise ValueError("당일 외출 코스만 지원합니다.")
    return f"{value // 60:02d}:{value % 60:02d}"


def haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    latitude = math.radians(lat2 - lat1)
    longitude = math.radians(lng2 - lng1)
    value = math.sin(latitude / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(longitude / 2) ** 2
    return 6371000 * 2 * math.asin(min(1, math.sqrt(value)))


def estimate_walk(lat1: float, lng1: float, lat2: float, lng2: float) -> tuple[int, int]:
    distance = math.ceil(haversine(lat1, lng1, lat2, lng2) * 1.32)
    return distance, math.ceil(distance / 70)


def directions(name: str, lat: float, lng: float) -> str:
    return f"https://map.kakao.com/link/to/{quote(name, safe='')},{lat},{lng}"


def parse_hours(text: str) -> tuple[int | None, int | None]:
    match = re.search(r"(\d{1,2}):([0-5]\d)\s*[~∼～–—-]\s*(\d{1,2}):([0-5]\d)", text)
    if not match:
        return None, None
    h1, m1, h2, m2 = map(int, match.groups())
    start, end = h1 * 60 + m1, h2 * 60 + m2
    return (start, end) if 0 <= start < end <= 1440 else (None, None)


def schedule_restrictions(text: str) -> tuple[list[int], list[tuple[int, int]]]:
    closed = [index for index, day in enumerate("월화수목금토일") if re.search(rf"(?:매주\s*)?{day}요일", text)]
    match = re.search(r"(?:브레이크\s*타임|break\s*time)\s*[:：]?\s*(\d{1,2}:\d{2}\s*[~∼～–—-]\s*\d{1,2}:\d{2})", text, re.IGNORECASE)
    start, end = parse_hours(match.group(1) if match else "")
    return closed, [(start, end)] if start is not None and end is not None else []


def parse_fee(text: str, category: str) -> tuple[str, int, int, str]:
    if text.strip() in {"무료", "무료입장", "0", "0원"}:
        return "official", 0, 0, "무료 (공식 요금)"
    amounts = [int(value.replace(",", "")) for value in re.findall(r"(\d[\d,]*)\s*원", text)]
    if amounts:
        return "official", min(amounts), max(amounts), text
    low, high = COST_RANGES[category]
    return "check_required", low, high, text.strip() or "요금 확인 필요"


def excluded(place: Place, exclusions: list[str]) -> bool:
    searchable = " ".join((place.name, place.category, CATEGORY_LABELS[place.category], place.address, *place.tags)).casefold()
    return any(keyword.strip().casefold() in searchable for keyword in exclusions if keyword.strip())


def fits_hours(place: Place, target: str, start: int, end: int) -> bool:
    if date.fromisoformat(target).weekday() in place.closed_weekdays:
        return False
    if any(start < close and end > opening for opening, close in place.break_intervals):
        return False
    if place.event_start and date.fromisoformat(target) < date.fromisoformat(place.event_start):
        return False
    if place.event_end and date.fromisoformat(target) > date.fromisoformat(place.event_end):
        return False
    if place.source == "seoul_event" and (place.opens_min is None or place.closes_min is None):
        return False
    if place.opens_min is not None and start < place.opens_min:
        return False
    if place.closes_min is not None and end > place.closes_min:
        return False
    return end < 1440


def budget_limit(request: OutingRequest) -> int | None:
    if request.budget_amount is None:
        return None
    return request.budget_amount * (request.party_size if request.budget_scope == "per_person" else 1)


def budget_soft_cap(request: OutingRequest) -> int | None:
    limit = budget_limit(request)
    return min((limit * 3) // 2, limit + 100_000) if limit is not None else None


def violations(course: Course, request: OutingRequest, max_walk: int = 15) -> list[str]:
    reasons = []
    if any(leg.walk_min_estimate > max_walk for leg in course.legs):
        reasons.append(f"구간 도보 {max_walk}분 상한 초과")
    if request.end_time_limit and minutes(course.end_time) > minutes(request.end_time_limit):
        reasons.append("종료 시각 상한 초과")
    if abs(course.total_duration_min - request.duration_hours * 60) > 20:
        reasons.append("소요 시간 ±20분 초과")
    cap = budget_limit(request)
    allowed = cap if request.budget_is_hard_cap else budget_soft_cap(request)
    if allowed is not None and course.cost_total_max > allowed:
        reasons.append(f"예산 상한 {course.cost_total_max - allowed:,}원 초과")
    if request.budget_is_hard_cap and cap is not None:
        if any(stop.fee_type == "check_required" for stop in course.stops):
            reasons.append("공식 요금 확인 필요: 예산 상한 검증 불가")
    return reasons


def rhythm_penalty(category: str, start: int) -> int:
    if category == "restaurant":
        if 690 <= start <= 840 or 1050 <= start <= 1230:
            return -3
        return 8 if 900 <= start < 1020 else 3
    return -1 if 900 <= start < 1020 and category in {"cafe", "exhibition", "activity"} else 0

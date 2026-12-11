import math
from datetime import date, datetime, timedelta, timezone

from mcp_server.models import WeatherInfo

KST = timezone(timedelta(hours=9))


def classify_weather(temperature: float, precipitation: int, probability: int, wind: float, base_time: str) -> WeatherInfo:
    severe = precipitation != 0 or temperature >= 31 or temperature <= 2
    status = "severe" if severe else "pleasant" if 12 <= temperature <= 26 else "normal"
    return WeatherInfo(
        status=status,
        label={"severe": "악천후", "pleasant": "쾌적한 기상", "normal": "보통 기상"}[status],
        temperature_c=temperature, precipitation_prob=probability,
        precipitation_type={0: "없음", 1: "비", 2: "비/눈", 3: "눈", 4: "소나기"}.get(precipitation, "강수"),
        wind_ms=wind, base_time_kst=base_time,
        adjustment_note="비·눈·폭염·한파에 대비해 실내 비중을 높이고 구간 도보 상한을 10분으로 줄였습니다." if severe else None,
    )


def sunset_time(target: date, lat: float, lng: float) -> str:
    day = target.timetuple().tm_yday
    approximate = day + (18 - lng / 15) / 24
    anomaly = 0.9856 * approximate - 3.289
    longitude = (anomaly + 1.916 * math.sin(math.radians(anomaly)) + 0.020 * math.sin(2 * math.radians(anomaly)) + 282.634) % 360
    ascension = math.degrees(math.atan(0.91764 * math.tan(math.radians(longitude)))) % 360
    ascension += math.floor(longitude / 90) * 90 - math.floor(ascension / 90) * 90
    declination_sin = 0.39782 * math.sin(math.radians(longitude))
    declination_cos = math.cos(math.asin(declination_sin))
    hour_cos = (math.cos(math.radians(90.833)) - declination_sin * math.sin(math.radians(lat))) / (declination_cos * math.cos(math.radians(lat)))
    hour = math.degrees(math.acos(max(-1, min(1, hour_cos)))) / 15
    local_mean = hour + ascension / 15 - 0.06571 * approximate - 6.622
    minutes = round(((local_mean - lng / 15 + 9) % 24) * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"

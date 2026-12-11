from datetime import date, datetime, timedelta
from urllib.parse import unquote

import httpx

from mcp_server.clients.cache import PUBLIC_CACHE, TTLCache
from mcp_server.domain.districts import District
from mcp_server.domain.weather_sun import KST, classify_weather
from mcp_server.models import WeatherInfo


def latest_base(now: datetime) -> tuple[str, str]:
    available = now.astimezone(KST) - timedelta(minutes=10)
    for offset in (0, 1):
        day = available.date() - timedelta(days=offset)
        for hour in (23, 20, 17, 14, 11, 8, 5, 2):
            candidate = datetime.combine(day, datetime.min.time(), KST).replace(hour=hour)
            if candidate <= available:
                return candidate.strftime("%Y%m%d"), candidate.strftime("%H%M")
    raise ValueError("예보 발표 시각 계산 실패")


class KMAWeatherClient:
    def __init__(self, http: httpx.AsyncClient, service_key: str, cache: TTLCache = PUBLIC_CACHE):
        self.http = http
        self.service_key = service_key
        self.cache = cache

    async def weather(self, district: District, target_date: str, start_time: str, duration_hours: float, now: datetime | None = None) -> WeatherInfo:
        now = now or datetime.now(KST)
        target = date.fromisoformat(target_date)
        if target > now.date() + timedelta(days=3):
            return WeatherInfo(status="out_of_range", label="예보 범위 밖", adjustment_note="단기예보 제공 범위 밖으로 표준 구성을 적용했습니다.")
        failed = WeatherInfo(status="fetch_failed", label="기상 조회 실패", adjustment_note="기상 예보를 확인하지 못해 표준 구성을 적용했습니다.")
        if not self.service_key or target < now.date():
            return failed
        base_date, base_time = latest_base(now)
        async def fetch():
            response = await self.http.get("https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst", params={
                "serviceKey": unquote(self.service_key), "pageNo": 1, "numOfRows": 1200, "dataType": "JSON",
                "base_date": base_date, "base_time": base_time, "nx": district.nx, "ny": district.ny,
            }, timeout=8)
            response.raise_for_status()
            data = response.json()["response"]
            if str(data.get("header", {}).get("resultCode", "00")) != "00":
                raise ValueError("예보 조회 실패")
            return data["body"]["items"]["item"]
        try:
            items = await self.cache.get_or_fetch("kma_weather", (district.nx, district.ny, base_date, base_time), fetch)
            start = int(start_time[:2]) * 60 + int(start_time[3:])
            end = start + round(duration_hours * 60)
            groups = {}
            for item in items:
                if item["category"] not in {"TMP", "POP", "PTY", "WSD"}:
                    continue
                if str(item["fcstDate"]) != target.strftime("%Y%m%d"):
                    continue
                stamp = str(item["fcstTime"])
                minute = int(stamp[:2]) * 60 + int(stamp[2:])
                if start // 60 * 60 <= minute <= end:
                    groups.setdefault(minute, {})[item["category"]] = float(item["fcstValue"])
            values = [value for value in groups.values() if all(key in value for key in ("TMP", "POP", "PTY", "WSD"))]
            if not values:
                return failed
            temperatures = [value["TMP"] for value in values]
            temperature = min(temperatures) if min(temperatures) <= 2 else max(temperatures) if max(temperatures) >= 31 else sum(temperatures) / len(temperatures)
            return classify_weather(temperature, int(max(value["PTY"] for value in values)), int(max(value["POP"] for value in values)), max(value["WSD"] for value in values), f"{base_date[:4]}-{base_date[4:6]}-{base_date[6:]} {base_time[:2]}:{base_time[2:]}")
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return failed

import hashlib
from datetime import date
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from mcp_server.clients.cache import PUBLIC_CACHE, TTLCache
from mcp_server.domain.constraints import clean_multiline, concise_summary, haversine, parse_fee, parse_hours, schedule_restrictions
from mcp_server.domain.districts import District
from mcp_server.models import Place


class SeoulEventsClient:
    def __init__(self, http: httpx.AsyncClient, api_key: str, cache: TTLCache = PUBLIC_CACHE):
        self.http = http
        self.api_key = api_key
        self.cache = cache
        self.warnings: set[str] = set()

    async def places(self, district: District, target_date: str, radius_m: int = 1600) -> list[Place]:
        if district.region != "seoul":
            return []
        if not self.api_key:
            self.warnings.add("서울시 문화행사 인증 정보가 없어 행사 조회를 생략했습니다.")
            return []
        async def fetch():
            response = await self.http.get(f"http://openapi.seoul.go.kr:8088/{quote(self.api_key, safe='')}/json/culturalEventInfo/1/200/", timeout=8)
            response.raise_for_status()
            data = response.json()["culturalEventInfo"]
            if data.get("RESULT", {}).get("CODE", "INFO-000") != "INFO-000":
                raise ValueError("문화행사 조회 실패")
            return data.get("row", [])
        try:
            rows = await self.cache.get_or_fetch("seoul_events", ("culturalEventInfo",), fetch)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            self.warnings.add("서울시 문화행사 조회에 실패했습니다. 확인된 다른 공공 장소만 사용합니다.")
            return []
        places = []
        for row in rows:
            try:
                start = str(row["STRTDATE"])[:10]
                end = str(row["END_DATE"])[:10]
                if not date.fromisoformat(start) <= date.fromisoformat(target_date) <= date.fromisoformat(end):
                    continue
                lat, lng = float(row["LAT"]), float(row["LOT"])
                if abs(lat) > 90 and abs(lng) <= 90:
                    lat, lng = lng, lat
                if haversine(district.lat, district.lng, lat, lng) > radius_m:
                    continue
                name = " ".join(clean_multiline(row["TITLE"]).split())
                category = "activity" if any(word in str(row.get("CODENAME", "")) for word in ("체험", "교육")) else "exhibition"
                fee_type, low, high, fee_label = parse_fee(clean_multiline(row.get("USE_FEE")), category)
                hours = clean_multiline(row.get("PRO_TIME"))
                opening, closing = parse_hours(hours)
                weekdays, breaks = schedule_restrictions(hours)
                identity = "|".join((name, start, end, str(lat), str(lng)))
                overview = clean_multiline(row.get("PROGRAM")) or clean_multiline(row.get("ETC_DESC"))
                summary = " · ".join(filter(None, (" ".join(clean_multiline(row.get("CODENAME")).split()), concise_summary(overview)))) or None
                places.append(Place(
                    place_id="seoul_" + hashlib.sha256(identity.encode()).hexdigest()[:16], source="seoul_event",
                    name=name, category=category, indoor="야외" not in str(row.get("PLACE", "")),
                    address=" ".join(clean_multiline(row.get("PLACE")).split()), lat=lat, lng=lng,
                    fee_type=fee_type, fee_label=fee_label, cost_min=low, cost_max=high,
                    hours_note=hours or "행사 시간 확인 필요", opens_min=opening, closes_min=closing,
                    closed_weekdays=weekdays, break_intervals=breaks,
                    event_start=start, event_end=end, detail_url=str(row.get("ORG_LINK") or ""),
                    image_url=row.get("MAIN_IMG") or None, image_copyright_type="Type1",
                    summary=summary, overview=overview if len(overview) > len(summary or "") else None,
                    tags=[str(row.get("CODENAME") or ""), str(row.get("PROGRAM") or "")],
                ))
            except (KeyError, ValueError, TypeError, ValidationError):
                continue
        return sorted(places, key=lambda place: place.place_id)

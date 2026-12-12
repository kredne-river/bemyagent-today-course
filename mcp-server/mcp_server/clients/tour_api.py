import asyncio
from datetime import date
from urllib.parse import quote, unquote

import httpx
from pydantic import ValidationError

from mcp_server.clients.cache import PUBLIC_CACHE, TTLCache
from mcp_server.domain.constraints import COST_RANGES, clean_multiline, clean_public_text, concise_menu, concise_summary, haversine, parse_fee, parse_hours, schedule_restrictions
from mcp_server.domain.districts import District
from mcp_server.models import Place, Stop

BASE_URL = "https://apis.data.go.kr/B551011/KorService2"
CONTENT_TYPES = {39: "restaurant", 14: "exhibition", 12: "attraction", 28: "activity", 38: "shopping", 15: "exhibition"}

NOISE_KEYWORDS = ("약국", "병원", "의원", "치과", "한의원", "마트", "슈퍼", "편의점", "주유소", "세탁", "부동산", "은행", "골프", "시티투어밴", "면세점", "렌터카", "카센터", "주차장", "대리점", "안경", "이동통신", "우체국", "주민센터", "행정복지센터", "구청", "경찰서", "소방서", "모텔", "호텔", "게스트하우스", "호스텔", "리조트", "펜션")


class TourAPIClient:
    def __init__(self, http: httpx.AsyncClient, service_key: str, cache: TTLCache = PUBLIC_CACHE):
        self.http = http
        self.service_key = service_key
        self.cache = cache
        self.warnings: set[str] = set()
        self.detail_slots = asyncio.Semaphore(8)
        self.list_slots = asyncio.Semaphore(6)

    async def _items(self, endpoint: str, *, quiet: bool = False, **params) -> list[dict]:
        if not self.service_key:
            if not quiet:
                self.warnings.add("한국관광공사 TourAPI 인증 정보가 없어 장소를 조회하지 못했습니다.")
            return []
        async def fetch():
            slots = self.list_slots if endpoint in {"locationBasedList2", "searchKeyword2"} else self.detail_slots
            async with slots:
                for attempt in range(2):
                    try:
                        response = await self.http.get(f"{BASE_URL}/{endpoint}", params={
                            "serviceKey": unquote(self.service_key), "MobileOS": "ETC", "MobileApp": "TodayOuting",
                            "_type": "json", "numOfRows": 80, "pageNo": 1, **params,
                        }, timeout=5 if endpoint == "detailCommon2" else 4 if endpoint == "detailIntro2" else 8)
                        response.raise_for_status()
                        data = response.json()["response"]
                        if str(data.get("header", {}).get("resultCode", "0000")) not in {"0000", "00"}:
                            raise ValueError("공공 API 조회 실패")
                        break
                    except (httpx.HTTPError, ValueError):
                        if attempt:
                            raise
                        await asyncio.sleep(0.25)
            items = data.get("body", {}).get("items") or {}
            result = items.get("item", []) if isinstance(items, dict) else []
            return [result] if isinstance(result, dict) else result
        try:
            return await self.cache.get_or_fetch("tour_api", (endpoint, *sorted(params.items())), fetch)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            if not quiet:
                self.warnings.add("한국관광공사 TourAPI 일부 조회에 실패했습니다. 확인된 공공 장소만 사용합니다.")
            return []

    def _normalize(self, item: dict, district: District, content_type: int, radius_m: int = 1600, require_event_dates: bool = True) -> Place | None:
        try:
            actual_type = int(item.get("contenttypeid") or content_type)
            if actual_type not in CONTENT_TYPES or not item.get("contentid") or not item.get("title"):
                return None
            category = CONTENT_TYPES[actual_type]
            title = clean_public_text(item["title"], 300)
            searchable = " ".join((title, str(item.get("cat3") or "")))
            if any(word in searchable for word in NOISE_KEYWORDS):
                return None
            if actual_type == 39 and (item.get("cat3") == "A05020900" or any(word in title.casefold() for word in ("카페", "커피", "디저트", "cafe", "coffee", "다방", "찻집"))):
                category = "cafe"
            lat, lng = float(item["mapy"]), float(item["mapx"])
            if haversine(district.lat, district.lng, lat, lng) > radius_m:
                return None
            low, high = COST_RANGES[category]
            rights = item.get("cpyrhtDivCd", "unknown")
            hours = clean_multiline(item.get("opentimefood") or item.get("usetimeculture") or item.get("usetime"))
            opening, closing = parse_hours(hours)
            fee_type, fee_label = "estimated", f"인당 {low:,}~{high:,}원 (업종별 추정)"
            fee = item.get("usefee") or item.get("usefeeLeports") or item.get("usefeeleports") or item.get("usetimefestival")
            if fee:
                fee_type, low, high, fee_label = parse_fee(clean_multiline(fee), category)
            elif actual_type == 15:
                fee_type, low, high, fee_label = parse_fee("", category)
            closed = clean_multiline(item.get("restdatefood") or item.get("restdateculture") or item.get("restdate"))
            break_text = clean_multiline(item.get("breaktime"))
            hours_note = "\n".join(part for part in (hours, closed, f"브레이크타임 {break_text}" if break_text else "") if part)
            weekdays, breaks = schedule_restrictions(hours_note)
            event_start = item.get("eventstartdate")
            event_end = item.get("eventenddate")
            if actual_type == 15 and require_event_dates and (not event_start or not event_end):
                return None
            if event_start:
                event_start = date.fromisoformat(str(event_start)).isoformat()
            if event_end:
                event_end = date.fromisoformat(str(event_end)).isoformat()
            summary = None
            if actual_type == 39:
                menus = list(dict.fromkeys(text for key in ("firstmenu", "treatmenu") if (text := " ".join(clean_multiline(item.get(key)).split()))))
                if menus:
                    summary = "대표 메뉴: " + concise_menu(" / ".join(menus))
            elif actual_type == 38:
                summary = concise_summary(item.get("saleitem")) or None
            elif actual_type == 15:
                summary = concise_summary(item.get("program")) or None
            return Place(
                place_id=f"tour_{item['contentid']}", name=title, category=category,
                indoor=category in {"restaurant", "cafe", "exhibition", "shopping", "activity"},
                address=" ".join(" ".join(clean_multiline(item.get(key)).split()) for key in ("addr1", "addr2")).strip(),
                lat=lat, lng=lng, fee_type=fee_type, cost_min=low, cost_max=high, fee_label=fee_label,
                hours_note=hours_note or "방문 전 영업시간·휴무 확인 필요", opens_min=opening, closes_min=closing,
                event_start=event_start, event_end=event_end, closed_weekdays=weekdays,
                break_intervals=breaks,
                detail_url=f"https://map.kakao.com/link/search/{quote(title, safe='')}",
                image_url=item.get("firstimage") or None,
                image_copyright_type=rights if rights in {"Type1", "Type3"} else "unknown",
                summary=summary,
                tags=[str(item.get("overview") or ""), str(item.get("cat3") or "")],
            )
        except (KeyError, ValueError, TypeError, ValidationError):
            return None

    async def places(self, district: District, target_date: str, radius_m: int = 1600) -> list[Place]:
        async def fetch_type(content_type):
            batch = await self._items("locationBasedList2", numOfRows=100, mapX=district.lng, mapY=district.lat, radius=radius_m, contentTypeId=content_type, arrange="E")
            def candidates(rows):
                return {place.place_id: (item, place) for item in rows if isinstance(item, dict)
                        and (place := self._normalize(item, district, content_type, radius_m, require_event_dates=False))}
            unique = candidates(batch)
            if not unique:
                fallback = await self._items("searchKeyword2", keyword=district.name.split("·")[0], contentTypeId=content_type, areaCode=1 if district.region == "seoul" else 31)
                unique = candidates(fallback)
            ranked = sorted(unique.values(), key=lambda pair: (haversine(district.lat, district.lng, pair[1].lat, pair[1].lng), pair[1].place_id))
            if content_type == 39:
                cafes = [item for item, place in ranked if place.category == "cafe"]
                restaurants = [item for item, place in ranked if place.category == "restaurant"]
                batch = (cafes[:11] + restaurants[:11] + cafes[11:] + restaurants[11:])[:22]
            else:
                batch = [item for item, place in ranked[:12]]
            async def enrich(item):
                if not item.get("contentid"):
                    return None
                if content_type == 15 or not any(item.get(key) for key in ("usetime", "opentimefood", "usetimeculture")):
                    details = await self._items("detailIntro2", contentId=item["contentid"], contentTypeId=content_type)
                    if details and isinstance(details[0], dict):
                        item = {**item, **details[0]}
                if content_type == 15:
                    item = {**item, "usetime": item.get("playtime") or item.get("usetime") or ""}
                place = self._normalize(item, district, content_type, radius_m)
                if place and ((place.event_start and target_date < place.event_start) or (place.event_end and target_date > place.event_end)):
                    return None
                return place
            return await asyncio.gather(*(enrich(item) for item in batch))
        batches = await asyncio.gather(*(fetch_type(content_type) for content_type in CONTENT_TYPES))
        places = {}
        for batch in batches:
            for place in batch:
                if place is not None:
                    places[place.place_id] = place
        return sorted(places.values(), key=lambda place: place.place_id)

    async def enrich_selected_summaries(self, stops: list[Stop]) -> None:
        selected: dict[str, list[Stop]] = {}
        for stop in stops:
            if stop.source == "tour_api" and stop.place_id.startswith("tour_"):
                selected.setdefault(stop.place_id, []).append(stop)
        async def enrich(place_id, matching):
            rows = await self._items("detailCommon2", quiet=True, contentId=place_id.removeprefix("tour_"))
            full_overview = clean_multiline(rows[0].get("overview")) if rows and isinstance(rows[0], dict) else ""
            overview = concise_summary(full_overview)
            for stop in matching:
                existing = " ".join(clean_multiline(stop.spot_summary).split())
                if overview:
                    detail = existing.removeprefix("대표 메뉴: ")
                    if existing and detail not in overview and overview not in existing:
                        stop.spot_summary = f"{overview} · {existing}"
                    else:
                        stop.spot_summary = overview if not existing or detail in overview else existing
                    stop.spot_overview = None
                    if len(full_overview) > len(overview) + 10:
                        suffix = existing.removeprefix(overview).removeprefix(" · ")
                        detail = suffix.removeprefix("대표 메뉴: ")
                        stop.spot_overview = full_overview
                        if detail and detail not in " ".join(full_overview.split()):
                            stop.spot_overview += "\n" + suffix
                else:
                    stop.spot_summary = existing or None
        await asyncio.gather(*(enrich(place_id, matching) for place_id, matching in selected.items()))

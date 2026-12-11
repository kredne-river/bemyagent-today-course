from enum import StrEnum
from math import isfinite

import httpx


class WalkVerdict(StrEnum):
    VERIFIED_WITHIN_LIMIT = "verified_within_limit"
    EXCEEDED_LIMIT = "exceeded_limit"
    NO_ROUTE = "no_route"
    TIMEOUT_OR_ERROR = "timeout_or_error"


class KakaoWalkClient:
    def __init__(self, http: httpx.AsyncClient, api_key: str):
        self.http = http
        self.api_key = api_key

    async def verify(self, from_lat: float, from_lng: float, to_lat: float, to_lng: float, limit_min: int = 15) -> WalkVerdict:
        if not self.api_key:
            return WalkVerdict.TIMEOUT_OR_ERROR
        response = None
        payload = None
        try:
            response = await self.http.get("https://dapi.kakao.com/v2/routing/walk", params={
                "start_x": f"{from_lng:.6f}", "start_y": f"{from_lat:.6f}",
                "end_x": f"{to_lng:.6f}", "end_y": f"{to_lat:.6f}",
            }, headers={"Authorization": f"KakaoAK {self.api_key}"}, timeout=4)
            response.raise_for_status()
            payload = response.json()
            if payload.get("status") != "OK":
                return WalkVerdict.NO_ROUTE
            route = payload.get("route")
            if not route:
                return WalkVerdict.NO_ROUTE
            properties = route.get("properties") if isinstance(route, dict) else None
            raw_duration = properties.get("totalTime") if isinstance(properties, dict) and "totalTime" in properties else (route.get("totalTime") if isinstance(route, dict) else None)
            if isinstance(raw_duration, bool) or not isinstance(raw_duration, (int, float)):
                return WalkVerdict.TIMEOUT_OR_ERROR
            duration = float(raw_duration)
            if not isfinite(duration) or duration < 0:
                return WalkVerdict.TIMEOUT_OR_ERROR
            return WalkVerdict.VERIFIED_WITHIN_LIMIT if duration <= limit_min * 60 else WalkVerdict.EXCEEDED_LIMIT
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            return WalkVerdict.TIMEOUT_OR_ERROR
        finally:
            payload = None
            if response is not None:
                await response.aclose()
            response = None

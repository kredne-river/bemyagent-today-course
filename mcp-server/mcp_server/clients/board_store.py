import asyncio
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from mcp_server.config import Settings
from mcp_server.models import CoursePlan


class BoardStoreError(RuntimeError):
    pass


class BoardStore:
    def __init__(self, http: httpx.AsyncClient, settings: Settings):
        self.http = http
        self.settings = settings
        self.base_url = settings.course_board_base_url
        self.is_local = urlparse(self.base_url).hostname in {"localhost", "127.0.0.1", "::1"}

    def _local_save(self, plan: CoursePlan) -> None:
        path = Path(self.settings.local_fallback_db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path, timeout=15) as database:
            database.execute("CREATE TABLE IF NOT EXISTS plans (code TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            existing = database.execute("SELECT payload FROM plans WHERE code = ?", (plan.course_code,)).fetchone()
            payload = plan.model_dump_json()
            if existing and existing[0] != payload:
                raise BoardStoreError("이미 발급된 코스 코드는 덮어쓸 수 없습니다.")
            database.execute("INSERT OR IGNORE INTO plans(code, payload) VALUES (?, ?)", (plan.course_code, payload))

    def _local_get(self, code: str) -> CoursePlan | None:
        path = Path(self.settings.local_fallback_db_path)
        if not path.exists():
            return None
        with sqlite3.connect(path, timeout=15) as database:
            try:
                row = database.execute("SELECT payload FROM plans WHERE code = ?", (code,)).fetchone()
            except sqlite3.OperationalError:
                return None
        return CoursePlan.model_validate_json(row[0]) if row else None

    async def save(self, plan: CoursePlan) -> CoursePlan:
        headers = {"Authorization": f"Bearer {self.settings.course_store_api_token}"} if self.settings.course_store_api_token else {}
        try:
            response = await self.http.post(f"{self.base_url}/api/plans", json=plan.model_dump(mode="json"), headers=headers, timeout=8)
            response.raise_for_status()
            data = response.json()
            if data.get("course_code") != plan.course_code or data.get("board_url") != plan.board_url:
                raise BoardStoreError("코스 보드 저장 확인 정보가 일치하지 않습니다.")
            return plan
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError):
            plan.disclaimers.append("코스 보드에 연결하지 못해 로컬 SQLite에 보관했습니다. 외부 공유 링크는 코스 보드 연결 후 사용할 수 있습니다.")
            await asyncio.to_thread(self._local_save, plan)
            return plan
        except (httpx.HTTPStatusError, ValueError):
            if self.is_local:
                plan.disclaimers.append("로컬 코스 보드 대신 SQLite에 보관했습니다. 외부 공유 링크는 제공되지 않습니다.")
                await asyncio.to_thread(self._local_save, plan)
                return plan
            raise BoardStoreError("코스 보드 저장에 실패했습니다. 인증 및 저장소 상태를 확인해 주세요.") from None

    async def get(self, code: str) -> CoursePlan:
        if not re.fullmatch(r"tc_\d{8}_[a-f0-9]{6,32}", code):
            raise ValueError("유효한 코스 코드가 필요합니다. 코스 보드 복사 버튼으로 보내 주세요.")
        try:
            response = await self.http.get(f"{self.base_url}/api/plans/{code}", timeout=8)
            if response.status_code == 404:
                local = await asyncio.to_thread(self._local_get, code)
                if local:
                    return local
                raise BoardStoreError("코스를 찾지 못했습니다. 기존 코스 보드에서 다시 복사해 주세요.")
            response.raise_for_status()
            return CoursePlan.model_validate(response.json())
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError):
            local = await asyncio.to_thread(self._local_get, code)
            if local:
                return local
            raise BoardStoreError("코스 보드에 연결할 수 없으며 로컬 코스도 없습니다.") from None
        except (httpx.HTTPStatusError, ValueError, ValidationError):
            if self.is_local:
                local = await asyncio.to_thread(self._local_get, code)
                if local:
                    return local
            raise BoardStoreError("원본 코스 조회에 실패했습니다.") from None

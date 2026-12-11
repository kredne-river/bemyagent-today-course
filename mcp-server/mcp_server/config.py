import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: Path | None = None) -> None:
    candidates = [path] if path else [Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"]
    for candidate in candidates:
        if candidate is None or not candidate.is_file():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.removeprefix("export ").partition("=")
            key = key.strip()
            if separator and key.isidentifier():
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                os.environ.setdefault(key, value)
        break


@dataclass(frozen=True)
class Settings:
    data_go_kr_service_key: str = field(default="", repr=False)
    seoul_open_api_key: str = field(default="", repr=False)
    kakao_rest_api_key: str = field(default="", repr=False)
    course_board_base_url: str = "http://localhost:8787"
    course_store_api_token: str = field(default="", repr=False)
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8000
    local_fallback_db_path: str = "/tmp/today_course_local.db"

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        port = int(os.getenv("MCP_PORT", "8000"))
        if port == 8080 or not 1024 <= port <= 65535:
            raise ValueError("MCP_PORT는 8080을 제외한 1024~65535 범위여야 합니다.")
        return cls(
            data_go_kr_service_key=os.getenv("DATA_GO_KR_SERVICE_KEY", ""),
            seoul_open_api_key=os.getenv("SEOUL_OPEN_API_KEY", ""),
            kakao_rest_api_key=os.getenv("KAKAO_REST_API_KEY", ""),
            course_board_base_url=os.getenv("COURSE_BOARD_BASE_URL", "http://localhost:8787").rstrip("/"),
            course_store_api_token=os.getenv("COURSE_STORE_API_TOKEN", ""),
            mcp_host=os.getenv("MCP_HOST", "0.0.0.0"),
            mcp_port=port,
            local_fallback_db_path=os.getenv("LOCAL_FALLBACK_DB_PATH", "/tmp/today_course_local.db"),
        )

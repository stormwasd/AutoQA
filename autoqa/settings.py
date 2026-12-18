from functools import lru_cache
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def origin(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
        raise ValueError("仅支持不含凭据的 HTTP(S) 地址")
    port = parsed.port
    host = parsed.hostname.lower()
    host = f"[{host}]" if ":" in host else host
    if port and port != {"http": 80, "https": 443}[parsed.scheme]:
        host = f"{host}:{port}"
    return f"{parsed.scheme}://{host}"


class Target(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    base_url: str
    resource_group: str = Field(min_length=1, max_length=100)
    extra_browser_origins: list[str] = Field(default_factory=list)
    secret_names: set[str] = Field(default_factory=set)
    performance_enabled: bool = False

    @model_validator(mode="after")
    def validate_urls(self) -> Self:
        for url in [self.base_url, *self.extra_browser_origins]:
            if any(c in url for c in "?#\\") or any(ord(c) <= 32 for c in url):
                raise ValueError("测试环境地址不能包含查询、锚点或空格")
            origin(url)
            if urlsplit(url).path not in {"", "/"} or urlsplit(url).query or urlsplit(url).fragment:
                raise ValueError("测试环境地址必须为源地址，不包含路径、查询参数或锚点")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AUTOQA_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./autoqa.sqlite3"
    broker_url: str = "redis://127.0.0.1:6379/0"
    evidence_dir: Path = Path("data")
    s3_bucket: str = ""
    s3_endpoint_url: str | None = None
    session_secure: bool = False
    session_hours: int = Field(default=24, ge=1, le=168)
    dev_inline: bool = False
    targets: dict[str, Target] = Field(default_factory=dict)
    test_secrets: dict[str, SecretStr] = Field(default_factory=dict)

    model_base_url: str = ""
    model_api_key: SecretStr = SecretStr("")
    model_name: str = ""
    config_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def validate_storage(self) -> Self:
        if self.database_url.startswith("sqlite") and self.dev_inline is False:
            raise ValueError("多 Worker 模式需要 PostgreSQL，SQLite 仅支持 dev_inline")
        return self


@lru_cache
def settings() -> Settings:
    return Settings()

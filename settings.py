"""
애플리케이션 전역 설정 관리 모듈.

- .env 파일에 정의된 환경변수를 pydantic Settings로 로딩
- DB 설정, 로깅 레벨, 배치 크기 등 공통 설정을 한 곳에서 관리
"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class AppSettings(BaseSettings):
    # ==========================
    # DB 설정
    # ==========================
    DB_SERVER: str = Field(default="localhost")
    DB_USER: str = Field(default="root")
    DB_PASSWORD: str = Field(default="")
    DB_PORT: int = Field(default=3306)
    DB_NAME: str = Field(default="assistant")
    DB_CHARSET: str = Field(default="utf8")
    ESPEC_KEY: str = Field(default="")

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


# 전역 settings 인스턴스
settings = AppSettings()

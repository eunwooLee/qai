from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class AppSettings(BaseSettings):
    # ==========================
    # ADAM DB 설정
    # ==========================
    ADAM_SERVER: str = Field(default="localhost")
    ADAM_USER: str = Field(default="root")
    ADAM_PASSWORD: str = Field(default="")
    ADAM_PORT: int = Field(default=3306)
    ADAM_NAME: str = Field(default="assistant")
    ADAM_CHARSET: str = Field(default="utf8")
    # ==========================
    # EVE DB 설정
    # ==========================
    EVE_HOST: str = Field(default="localhost")
    EVE_USER: str = Field(default="root")
    EVE_PASSWORD: str = Field(default="")
    EVE_PORT: int = Field(default=3306)
    EVE_DATABASE: str = Field(default="qai")
    EVE_CHARSET: str = Field(default="utf8")

    ESPEC_KEY: str = Field(default="")

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",  # 정의되지 않은 env 값 무시
    )


# 전역 settings 인스턴스
settings = AppSettings()

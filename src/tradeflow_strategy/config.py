"""Strategy의 모의·실전 실행 설정과 DB 접속 정보를 읽습니다."""

from functools import lru_cache
from os import getenv
from typing import Literal
import re

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    """실행 모드에 맞는 전용 DB와 계정만 사용하도록 검사합니다."""

    model_config = SettingsConfigDict(
        env_prefix="TRADEFLOW_STRATEGY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    # 기본 실행은 모의투자입니다. 실전은 별도 환경 파일이나 컨테이너 설정으로 지정합니다.
    mode: Literal["paper", "live"] = "paper"
    database_url: SecretStr = Field(min_length=1)

    # 로컬 검증 종목은 values에서 주입하며 전체 시장/전략별 공급자로 확장합니다.
    market_scope: Literal["configured", "all_krw"] = "configured"
    market_codes: str = ""
    candle_history_count: int = Field(default=200, ge=2, le=2000)
    market_refresh_seconds: float = Field(default=300, gt=0, allow_inf_nan=False)
    candle_rest_check_seconds: float = Field(default=3, gt=0, allow_inf_nan=False)
    candle_initial_confirm_delay_seconds: float = Field(default=3, ge=0, allow_inf_nan=False)
    websocket_reconnect_seconds: float = Field(default=5, gt=0, allow_inf_nan=False)
    public_rest_spacing_seconds: float = Field(default=0.125, ge=0.1, allow_inf_nan=False)

    def effective_candle_history_count(self) -> int:
        # 작은 수집 설정도 허용 전략 전체의 준비 구간보다 낮아지지 않게 합니다.
        from tradeflow_strategy.signals.parameters import maximum_required_candles
        return max(self.candle_history_count, maximum_required_candles())

    def configured_markets(self) -> tuple[str, ...]:
        values = tuple(code.strip() for code in self.market_codes.split(",") if code.strip())
        if len(set(values)) != len(values) or any(not re.fullmatch(r"KRW-[A-Z0-9]{1,20}", code) for code in values):
            raise ValueError("중복 없는 KRW 종목 코드가 필요합니다.")
        return values

    @model_validator(mode="after")
    def validate_database_mode(self) -> "Settings":
        """모의 프로세스가 실전 DB에 잘못 연결되는 설정을 거절합니다."""
        try:
            url = make_url(self.database_url.get_secret_value())
        except ArgumentError:
            raise ValueError("DB 접속 주소 형식이 올바르지 않습니다.") from None
        expected = f"tradeflow_strategy_{self.mode}"
        if url.username != expected or url.database != expected:
            raise ValueError(f"{self.mode} 모드는 DB명과 계정명이 모두 {expected}여야 합니다.")
        return self


# 호스트에서는 .env가 기본이며, 실전 확인 시 TRADEFLOW_STRATEGY_ENV_FILE=.env.live를 지정합니다.
@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(_env_file=getenv("TRADEFLOW_STRATEGY_ENV_FILE", ".env"))

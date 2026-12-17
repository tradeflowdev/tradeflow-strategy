"""원본/보정 출처와 REST 확인 경계를 서비스 소유 DB에 보존합니다."""
from datetime import datetime
from decimal import Decimal
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column
from tradeflow_strategy.database import Base


class Market(Base):
    __tablename__ = "markets"
    code: Mapped[str] = mapped_column(String(24), primary_key=True)
    korean_name: Mapped[str] = mapped_column(String(128))
    english_name: Mapped[str] = mapped_column(String(128))
    listed: Mapped[bool] = mapped_column(Boolean)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CandleRow(Base):
    __tablename__ = "market_candles"
    market: Mapped[str] = mapped_column(String(24), primary_key=True)
    frame: Mapped[str] = mapped_column(String(4), primary_key=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    opening: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    high: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    low: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    closing: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    volume: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    value: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    source: Mapped[str] = mapped_column(String(12))
    is_final: Mapped[bool] = mapped_column(Boolean)
    event_ms: Mapped[int] = mapped_column(BigInteger)
    rest_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("frame IN ('15m','1h','4h','1d','1w')", name="candle_frame"),
        CheckConstraint("source IN ('rest','ws','synthetic')", name="candle_source"),
        CheckConstraint("opening > 0 AND closing > 0 AND low > 0 AND high >= opening AND high >= closing AND low <= opening AND low <= closing AND high >= low", name="candle_prices"),
        CheckConstraint("volume >= 0 AND value >= 0 AND event_ms >= 0", name="candle_amounts"),
        CheckConstraint("(source = 'ws' AND NOT is_final AND rest_checked_at IS NULL) OR (source IN ('rest','synthetic') AND is_final AND rest_checked_at IS NOT NULL)", name="candle_confirmation"),
        CheckConstraint("source != 'synthetic' OR (opening = high AND high = low AND low = closing AND volume = 0 AND value = 0)", name="candle_synthetic"),
    )


class Stream(Base):
    __tablename__ = "market_streams"
    market: Mapped[str] = mapped_column(String(24), primary_key=True)
    frame: Mapped[str] = mapped_column(String(4), primary_key=True)
    # 거래소 확인 완료 경계와 장애 상태를 구분해 누락을 무체결로 오판하지 않습니다.
    confirmed_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    coverage_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 상장 이전 등 원본이 없는 구간도 REST 확인 완료 여부를 별도로 남깁니다.
    history_checked_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_rest_ok: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ws_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(32))

    ws_connected: Mapped[bool | None] = mapped_column(Boolean)
    last_ws_error: Mapped[str | None] = mapped_column(String(32))

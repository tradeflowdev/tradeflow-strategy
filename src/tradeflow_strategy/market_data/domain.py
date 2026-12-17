"""과거·실시간이 공유하는 UTC 시간 경계와 REST 확인 후 보정 정책입니다."""
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import re

FRAMES = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1),
          "4h": timedelta(hours=4), "1d": timedelta(days=1), "1w": timedelta(days=7)}


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("시간대가 있는 시각이 필요합니다.")
    return value.astimezone(UTC)


def boundary(value: datetime, frame: str) -> datetime:
    value = utc(value)
    step = FRAMES[frame]
    if frame == "1w":
        return value.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=value.weekday())
    midnight = value.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight + ((value - midnight) // step) * step


@dataclass(frozen=True)
class Candle:
    market: str
    frame: str
    opened_at: datetime
    opening: Decimal
    high: Decimal
    low: Decimal
    closing: Decimal
    volume: Decimal
    value: Decimal
    source: str
    event_ms: int = 0
    is_final: bool = False

    def __post_init__(self):
        # 형식과 OHLC 범위를 확인하고 모든 가격/수량은 Decimal로 유지합니다.
        if not re.fullmatch(r"KRW-[A-Z0-9]{1,20}", self.market) or self.frame not in FRAMES:
            raise ValueError("지원하는 KRW 종목/시간봉이 필요합니다.")
        if boundary(self.opened_at, self.frame) != self.opened_at:
            raise ValueError("캔들 시작 경계가 올바르지 않습니다.")
        prices = (self.opening, self.high, self.low, self.closing)
        if any(not isinstance(p, Decimal) or not p.is_finite() or p <= 0 for p in prices):
            raise ValueError("유효한 OHLC가 필요합니다.")
        if self.high < max(prices) or self.low > min(prices):
            raise ValueError("OHLC 범위가 올바르지 않습니다.")
        if any(not isinstance(p, Decimal) or not p.is_finite() or p < 0 for p in (self.volume, self.value)):
            raise ValueError("유효한 거래량/대금이 필요합니다.")
        if self.source not in {"rest", "ws", "synthetic"} or type(self.event_ms) is not int or self.event_ms < 0:
            raise ValueError("데이터 출처가 올바르지 않습니다.")
        if self.source == "synthetic":
            if len(set(prices)) != 1 or self.volume != 0 or self.value != 0 or not self.is_final:
                raise ValueError("보정 캔들 정책과 다릅니다.")
        elif self.volume <= 0 or self.value <= 0:
            raise ValueError("원본 캔들에 체결량이 없습니다.")


@dataclass(frozen=True)
class VerifiedRange:
    """REST 전체 페이지 조회를 완료한 구간입니다. WS 무응답만으로 만들지 않습니다."""
    market: str
    frame: str
    start: datetime
    end: datetime
    originals: tuple[Candle, ...]
    previous: Candle | None
    checked_at: datetime


def fill_verified(window: VerifiedRange) -> list[Candle]:
    # 완료된 UTC 구간만 처리합니다. 조회 실패나 덜 받은 페이지는 이 함수에 전달하지 않습니다.
    start, end = utc(window.start), utc(window.end)
    if (start >= end or boundary(start, window.frame) != start or boundary(end, window.frame) != end
            or end > utc(window.checked_at)):
        raise ValueError("REST로 확인한 완료 구간이 필요합니다.")
    values = {}
    for candle in window.originals:
        if (candle.market, candle.frame, candle.source) != (window.market, window.frame, "rest"):
            raise ValueError("원본 조회 대상이 다릅니다.")
        if not start <= candle.opened_at < end or candle.opened_at in values:
            raise ValueError("중복/구간 밖 캔들입니다.")
        values[candle.opened_at] = candle
    previous = window.previous
    if previous and ((previous.market, previous.frame, previous.source) != (window.market, window.frame, "rest")
                     or previous.opened_at >= start):
        raise ValueError("같은 시계열의 이전 원본 종가가 필요합니다.")
    closing = previous.closing if previous else None
    result = []
    current = start
    while current < end:
        if current in values:
            row = replace(values[current], is_final=True)
            closing = row.closing
            result.append(row)
        elif closing is not None:
            result.append(Candle(window.market, window.frame, current, closing, closing, closing, closing,
                                 Decimal(0), Decimal(0), "synthetic", is_final=True))
        # 최초 종가가 없으면 빈 구간을 임의 가격으로 채우지 않습니다.
        current += FRAMES[window.frame]
    return result

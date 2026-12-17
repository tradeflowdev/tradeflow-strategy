"""Decimal로 초기 seed와 지표 시계열을 계산합니다. 부족한 앞 구간은 None입니다."""
from decimal import Decimal


def sma(values: list[Decimal], period: int) -> list[Decimal | None]:
    """누적 합에서 지난 값을 빼며 최근 N개 산술평균을 계산합니다."""
    result: list[Decimal | None] = [None] * len(values)
    total = Decimal(0)
    for index, value in enumerate(values):
        total += value
        if index >= period:
            total -= values[index-period]
        if index >= period-1:
            result[index] = total / period
    return result


def ema(values: list[Decimal], period: int) -> list[Decimal | None]:
    """최초 N개 SMA를 seed로 사용하고 이후 지수 평활합니다."""
    result: list[Decimal | None] = [None] * len(values)
    if len(values) < period:
        return result
    previous = sum(values[:period], Decimal(0))/period
    result[period-1] = previous
    alpha = Decimal(2)/(period+1)
    for index in range(period, len(values)):
        previous += alpha*(values[index]-previous)
        result[index] = previous
    return result


def rsi(values: list[Decimal], period: int) -> list[Decimal | None]:
    """최초 변화 N개의 평균 상승/하락에서 Wilder RSI를 계산합니다."""
    result: list[Decimal | None] = [None] * len(values)
    if len(values) <= period:
        return result
    differences = [right-left for left, right in zip(values, values[1:])]
    gains = [max(value, Decimal(0)) for value in differences]
    losses = [max(-value, Decimal(0)) for value in differences]
    gain = sum(gains[:period], Decimal(0))/period
    loss = sum(losses[:period], Decimal(0))/period
    # Wilder 평활과 0/0 평탄 구간을 명시해 NaN/임의 신호를 만들지 않습니다.
    for index in range(period, len(values)):
        if index > period:
            gain = (gain*(period-1)+gains[index-1])/period
            loss = (loss*(period-1)+losses[index-1])/period
        result[index] = (Decimal(50) if gain == loss == 0 else
                         Decimal(100) if loss == 0 else Decimal(100)*gain/(gain+loss))
    return result


def bands(values: list[Decimal], period: int, multiplier: Decimal):
    """현재 완성 캔들을 포함한 모집단 표준편차 밴드를 계산합니다."""
    centers = sma(values, period)
    result = [None] * len(values)
    for index in range(period-1, len(values)):
        mean = centers[index]
        variance = sum(((value-mean)**2 for value in values[index-period+1:index+1]), Decimal(0))/period
        deviation = variance.sqrt()*multiplier
        result[index] = (mean-deviation, mean, mean+deviation)
    return result

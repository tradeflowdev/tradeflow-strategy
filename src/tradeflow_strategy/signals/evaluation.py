"""완성된 연속 구간만 평가하며 주문/이벤트를 생성하지 않는 순수 함수입니다."""
from datetime import datetime
from decimal import Decimal, localcontext
from hashlib import sha256
import json

from tradeflow_strategy.market_data.domain import Candle, FRAMES, boundary, utc
from . import indicators
from .parameters import SMA, RSI, MACD, Donchian, Bollinger, Parameters, required_candles, settling_steps

VERSION = "signals-v1"


def crossing(previous: Decimal, current: Decimal, previous_line: Decimal, current_line: Decimal) -> str:
    if previous <= previous_line and current > current_line:
        return "buy"
    if previous >= previous_line and current < current_line:
        return "sell"
    return "hold"


def deferred(params: Parameters, reason: str, *, available: int = 0) -> dict:
    return {"status": "deferred", "reason": reason, "signal": None,
            "required_candles": required_candles(params), "available_candles": available}


def evaluate(params: Parameters, candles: list[Candle], *, market: str, frame: str, end: datetime) -> dict:
    # end는 마지막 평가 캔들의 종료 경계입니다. 임의 정렬/보간으로 누락을 숨기지 않습니다.
    end = utc(end)
    needed = required_candles(params)
    rows = candles[-needed:]
    if len(rows) < needed:
        return deferred(params, "insufficient_history", available=len(rows))
    start = end-FRAMES[frame]*needed
    if boundary(end, frame) != end or any(
            row.market != market or row.frame != frame or not row.is_final or row.source not in {"rest", "synthetic"}
            or row.opened_at != start+FRAMES[frame]*index for index, row in enumerate(rows)):
        return deferred(params, "unconfirmed_or_discontinuous", available=len(rows))
    with localcontext() as ctx:
        # 중간 계산은 float를 거치지 않으며 호출자의 Decimal 전역 설정에도 의존하지 않습니다.
        ctx.prec = 50
        values = [row.closing for row in rows]
        if isinstance(params, SMA):
            short, long = indicators.sma(values, params.short), indicators.sma(values, params.long)
            signal = crossing(short[-2], short[-1], long[-2], long[-1])
            previous, current = {"short": short[-2], "long": long[-2]}, {"short": short[-1], "long": long[-1]}
        elif isinstance(params, RSI):
            series = indicators.rsi(values, params.period)
            signal = ("buy" if series[-2] <= params.oversold and series[-1] > params.oversold else
                      "sell" if series[-2] >= params.overbought and series[-1] < params.overbought else "hold")
            previous, current = {"rsi": series[-2]}, {"rsi": series[-1]}
        elif isinstance(params, MACD):
            short, long = indicators.ema(values, params.short), indicators.ema(values, params.long)
            skip = params.long-1+max(settling_steps(Decimal(2)/(params.short+1)),
                                    settling_steps(Decimal(2)/(params.long+1)))
            # 안정된 가격 EMA 이후의 MACD만 시그널선 초기화에 사용합니다.
            macd = [short[i]-long[i] for i in range(skip, len(values))]
            line = indicators.ema(macd, params.signal)
            signal = crossing(macd[-2], macd[-1], line[-2], line[-1])
            previous, current = {"macd": macd[-2], "signal": line[-2]}, {"macd": macd[-1], "signal": line[-1]}
        elif isinstance(params, Donchian):
            # 각 평가 대상 앞 N개만 사용해 현재 고가/저가가 자신의 채널을 바꾸지 않게 합니다.
            channels = [(min(row.low for row in rows[i-params.period:i]),
                         max(row.high for row in rows[i-params.period:i])) for i in (len(rows)-2, len(rows)-1)]
            signal = ("buy" if values[-2] <= channels[0][1] and values[-1] > channels[1][1] else
                      "sell" if values[-2] >= channels[0][0] and values[-1] < channels[1][0] else "hold")
            previous = {"lower": channels[0][0], "upper": channels[0][1]}
            current = {"lower": channels[1][0], "upper": channels[1][1]}
        elif isinstance(params, Bollinger):
            bands = indicators.bands(values, params.period, Decimal(str(params.multiplier)))
            prev, now = bands[-2], bands[-1]
            inside = now[0] <= values[-1] <= now[2]
            signal = ("buy" if inside and values[-2] < prev[0] else
                      "sell" if inside and values[-2] > prev[2] else "hold")
            previous = dict(zip(("lower", "middle", "upper"), prev))
            current = dict(zip(("lower", "middle", "upper"), now))
        else:
            raise ValueError("지원하는 전략이 필요합니다.")
    payload = {"version": VERSION, "parameters": params.model_dump(), "market": market, "frame": frame,
               "opened_at": rows[-1].opened_at.isoformat()}
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"))
    evaluation_key = sha256(canonical(payload).encode()).hexdigest()
    content = [[row.opened_at.isoformat(), row.source]+[format(getattr(row, key), "f")
               for key in ("opening", "high", "low", "closing", "volume", "value")] for row in rows]
    # 같은 캔들 재조회는 같은 평가 키를 사용하고 원본 정정은 별도 입력 지문으로 드러냅니다.
    fingerprint = sha256(canonical(content).encode()).hexdigest()
    return {"status": "ready", "reason": None, "signal": signal,
            "required_candles": needed, "available_candles": len(rows),
            "opened_at": rows[-1].opened_at, "evaluation_key": evaluation_key,
            "input_fingerprint": fingerprint,
            "signal_key": sha256(f"{evaluation_key}:{signal}".encode()).hexdigest() if signal != "hold" else None,
            "previous": {k: format(v, "f") for k, v in previous.items()},
            "current": {k: format(v, "f") for k, v in current.items()},
            "synthetic_count": sum(row.source == "synthetic" for row in rows)}

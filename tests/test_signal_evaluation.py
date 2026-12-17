"""계산의 알려진 값·경계·Warm-up 부족·선택지 변조를 검증합니다."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D, localcontext
import pytest
from pydantic import TypeAdapter, ValidationError
from tradeflow_strategy.market_data.domain import Candle
from tradeflow_strategy.signals.parameters import (
    SMA, RSI, MACD, Donchian, Bollinger, StrategyParameters, catalog, required_candles,
    maximum_required_candles, settling_steps, SEED_WEIGHT_LIMIT,
)
from tradeflow_strategy.signals.indicators import sma, ema, rsi, bands
from tradeflow_strategy.signals.evaluation import crossing, evaluate

START = datetime(2026, 1, 1, tzinfo=UTC)
STEP = timedelta(minutes=15)


def candles(values):
    return [Candle("KRW-BTC", "15m", START+i*STEP, D(value), D(value), D(value), D(value),
                   D(1), D(value), "rest", is_final=True) for i, value in enumerate(values)]


def run(params, values):
    rows = candles(values)
    return evaluate(params, rows, market="KRW-BTC", frame="15m", end=START+len(rows)*STEP)


def test_known_arithmetic_and_seed_values():
    values = list(map(D, [1, 2, 3, 4, 5]))
    assert sma(values, 3) == [None, None, D(2), D(3), D(4)]
    assert ema(values, 3) == [None, None, D(2), D(3), D(4)]
    assert rsi([D(10)]*6, 3)[-1] == 50
    assert rsi(values, 3)[-1] == 100
    assert rsi(list(reversed(values)), 3)[-1] == 0
    assert abs(rsi(list(map(D, [10, 11, 10, 11, 10])), 3)[-1]-D(400)/9) < D("1e-24")
    lower, middle, upper = bands(list(map(D, [1, 3])), 2, D(2))[-1]
    assert (lower, middle, upper) == (0, 2, 4)  # 모집단 분산=1, 표본 분산=2와 구분합니다.


def test_dropdown_options_reject_arbitrary_values_and_extra_fields():
    adapter = TypeAdapter(StrategyParameters)
    for cls in (SMA, RSI, MACD, Donchian, Bollinger):
        for name, values in cls.choices.items():
            for value in values:
                assert getattr(adapter.validate_python({"kind": cls().kind, name: value}), name) == value
    for payload in [dict(kind="sma", short=7), dict(kind="rsi", period=14.0),
                    dict(kind="rsi", oversold=True), dict(kind="macd", long=36),
                    dict(kind="donchian", period="20"), dict(kind="bollinger", multiplier=2.1),
                    dict(kind="sma", enabled=True)]:
        with pytest.raises(ValidationError):
            adapter.validate_python(payload)
    assert catalog()["maximum_required_candles"] == 537


def test_warmup_bounds_cover_every_allowed_maximum():
    assert required_candles(SMA(long=200)) == 201
    assert required_candles(Donchian(period=55)) == 57
    with localcontext() as ctx:
        ctx.prec = 50
        for period in (7, 14, 21, 28):
            alpha = D(1)/period
            k = settling_steps(alpha)
            assert (1-alpha)**k <= SEED_WEIGHT_LIMIT < (1-alpha)**(k-1)
    for params in (SMA(long=200), RSI(period=28), MACD(long=35, signal=12), Donchian(period=55), Bollinger(period=50)):
        needed = required_candles(params)
        assert needed <= maximum_required_candles()
        assert run(params, [100]*(needed-1))["status"] == "deferred"
        assert run(params, [100]*needed)["signal"] == "hold"


@pytest.mark.parametrize("params", [SMA(short=5), RSI(), MACD(), Donchian(), Bollinger()])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_real_calculation_detects_crossing_and_not_held_condition(params, side):
    needed = required_candles(params)
    # 급락/급등 뒤 복귀는 RSI/밴드에, 추세 교차는 SMA/MACD/채널에 입력합니다.
    if isinstance(params, (RSI, Bollinger)):
        last = [50, 100] if side == "buy" else [150, 100]
    else:
        last = [90, 120] if side == "buy" else [110, 80]
    result = run(params, [100]*(needed-2)+last)
    assert result["signal"] == side
    assert result["evaluation_key"] and result["input_fingerprint"] and result["signal_key"]
    # 같은 평가 요청은 키가 안정적이며 새 이벤트를 만들지 않습니다.
    assert run(params, [100]*(needed-2)+last) == result
    following = run(params, [100]*(needed-2)+last+[last[-1]])
    assert following["signal"] == "hold"


def test_equality_and_bollinger_overshoot_boundaries():
    assert crossing(D(1), D(2), D(1), D(1)) == "buy"
    assert crossing(D(2), D(1), D(2), D(1)) == "hold"
    assert crossing(D(2), D(1), D(2), D(2)) == "sell"
    p = Bollinger(period=10)
    assert run(p, [100]*9+[50, 1000])["signal"] == "hold"
    assert run(p, [100]*9+[150, 1])["signal"] == "hold"


def test_gap_provisional_and_corrections_are_not_silently_accepted():
    params = SMA(short=5)
    rows = candles([100]*49+[90, 120])
    end = START+51*STEP
    result = evaluate(params, rows, market="KRW-BTC", frame="15m", end=end)
    for invalid in (rows[:-1], rows[:-2]+[rows[-1], rows[-2]],
                    rows[:-1]+[replace(rows[-1], source="ws", is_final=False)]):
        assert evaluate(params, invalid, market="KRW-BTC", frame="15m", end=end)["status"] == "deferred"
    changed = rows[:-1]+[replace(rows[-1], opening=D(121), high=D(121), low=D(121), closing=D(121))]
    corrected = evaluate(params, changed, market="KRW-BTC", frame="15m", end=end)
    assert corrected["evaluation_key"] == result["evaluation_key"]
    assert corrected["input_fingerprint"] != result["input_fingerprint"]


def test_bollinger_touch_counts_as_return_but_jump_across_does_not(monkeypatch):
    from tradeflow_strategy.signals import indicators
    p = Bollinger(period=10)
    def levels(values, period, multiplier):
        return [None]*(len(values)-2)+[(D(80), D(100), D(120)), (D(90), D(110), D(130))]
    monkeypatch.setattr(indicators, "bands", levels)
    assert run(p, [100]*9+[50, 90])["signal"] == "buy"
    assert run(p, [100]*9+[150, 130])["signal"] == "sell"
    assert run(p, [100]*9+[50, 131])["signal"] == "hold"


def test_donchian_excludes_current_extreme_and_synthetic_is_indicator_input():
    p = Donchian()
    rows = candles([100]*21+[120])
    rows[-1] = replace(rows[-1], high=D(1000))
    assert evaluate(p, rows, market="KRW-BTC", frame="15m", end=START+22*STEP)["signal"] == "buy"
    rows = [replace(row, source="synthetic", volume=D(0), value=D(0)) for row in candles([100]*22)]
    result = evaluate(p, rows, market="KRW-BTC", frame="15m", end=START+22*STEP)
    assert result["status"] == "ready" and result["signal"] == "hold" and result["synthetic_count"] == 22

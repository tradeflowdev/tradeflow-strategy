"""드롭다운 선택지·기본값과 초기값 감쇠에 필요한 준비 구간입니다."""
from decimal import Decimal, ROUND_CEILING, localcontext
from typing import Annotated, ClassVar, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

# 초기 seed의 잔존 가중치를 제한합니다. 수익성이나 지표 오차율 보장은 아닙니다.
SEED_WEIGHT_LIMIT = Decimal("1e-8")


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    choices: ClassVar[dict[str, tuple[int | float, ...]]] = {}

    @model_validator(mode="after")
    def allowed_choices(self):
        # 직접 입력/변조 요청도 화면과 같은 유한한 선택지만 허용합니다.
        for name, choices in self.choices.items():
            if getattr(self, name) not in choices:
                raise ValueError(f"{name}은 허용된 선택지여야 합니다.")
        return self


class SMA(Parameters):
    kind: Literal["sma"] = "sma"
    short: int = 20
    long: int = 50
    choices = {"short": (5, 10, 20, 30), "long": (50, 60, 100, 120, 200)}


class RSI(Parameters):
    kind: Literal["rsi"] = "rsi"
    period: int = 14
    oversold: int = 30
    overbought: int = 70
    choices = {"period": (7, 14, 21, 28), "oversold": (20, 25, 30, 35),
               "overbought": (65, 70, 75, 80)}


class MACD(Parameters):
    kind: Literal["macd"] = "macd"
    short: int = 12
    long: int = 26
    signal: int = 9
    choices = {"short": (8, 10, 12, 15), "long": (20, 26, 30, 35),
               "signal": (5, 7, 9, 12)}


class Donchian(Parameters):
    kind: Literal["donchian"] = "donchian"
    period: int = 20
    choices = {"period": (10, 20, 30, 40, 55)}


class Bollinger(Parameters):
    kind: Literal["bollinger"] = "bollinger"
    period: int = 20
    multiplier: float = 2.0
    choices = {"period": (10, 15, 20, 30, 50), "multiplier": (1.5, 2.0, 2.5, 3.0)}


StrategyParameters = Annotated[SMA | RSI | MACD | Donchian | Bollinger, Field(discriminator="kind")]
TYPES = (SMA, RSI, MACD, Donchian, Bollinger)


def settling_steps(alpha: Decimal) -> int:
    # (1-alpha)^k <= 한도인 최소 정수 k를 계산합니다.
    with localcontext() as ctx:
        ctx.prec = 50
        return int((SEED_WEIGHT_LIMIT.ln() / (1-alpha).ln()).to_integral_value(rounding=ROUND_CEILING))


def required_candles(params: Parameters) -> int:
    with localcontext() as ctx:
        ctx.prec = 50
        if isinstance(params, SMA):
            return params.long + 1
        if isinstance(params, RSI):
            return params.period + 2 + settling_steps(Decimal(1)/params.period)
        if isinstance(params, MACD):
            # 가격 EMA가 안정된 뒤 MACD 시그널 seed를 만들고 다시 안정화합니다.
            price_steps = max(settling_steps(Decimal(2)/(params.short+1)),
                              settling_steps(Decimal(2)/(params.long+1)))
            return params.long + price_steps + params.signal + settling_steps(Decimal(2)/(params.signal+1))
        if isinstance(params, Donchian):
            return params.period + 2
        if isinstance(params, Bollinger):
            return params.period + 1
    raise ValueError("지원하지 않는 전략입니다.")


def maximum_required_candles() -> int:
    return max(required_candles(cls(**{key: max(values) for key, values in cls.choices.items()}))
               for cls in TYPES)


def catalog() -> dict:
    # UI가 옵션/기본값을 별도로 복사하지 않아도 되는 공개 계약입니다.
    return {"seed_weight_limit": str(SEED_WEIGHT_LIMIT),
            "maximum_required_candles": maximum_required_candles(),
            "strategies": [{"kind": cls().kind, "parameters": {
                name: {"choices": list(values), "default": getattr(cls(), name)}
                for name, values in cls.choices.items()},
                "default_required_candles": required_candles(cls())} for cls in TYPES]}

"""공개 시장 지표 평가만 제공하며 개인 전략·주문을 시작하지 않습니다."""
from datetime import UTC, datetime, timedelta
from typing import Literal
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from fastapi import HTTPException
from tradeflow_strategy.config import get_settings
from tradeflow_strategy.market_data.domain import Candle, boundary, FRAMES
from .parameters import StrategyParameters, catalog, required_candles
from .evaluation import deferred, evaluate

router = APIRouter(prefix="/signals", tags=["signal-evaluation"])


class EvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    market: str = Field(pattern=r"^KRW-[A-Z0-9]{1,20}$", max_length=24)
    frame: Literal["15m", "1h", "4h", "1d"]
    strategy: StrategyParameters


@router.get("/catalog")
def parameter_catalog():
    return catalog()


def evaluate_stored(request: EvaluationRequest, sessions, settings, *, now: datetime):
    from tradeflow_strategy.market_data.models import CandleRow, Market, Stream
    params = request.strategy
    needed = required_candles(params)
    target = boundary(now-timedelta(seconds=settings.candle_initial_confirm_delay_seconds), request.frame)
    # 시장/확인 경계/캔들을 같은 읽기 스냅샷에서 대조합니다.
    with sessions() as session:
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        session.execute(text("SET TRANSACTION READ ONLY"))
        market = session.get(Market, request.market)
        if not market or not market.listed:
            return deferred(params, "market_unavailable")
        if not timedelta(0) <= now-market.checked_at <= timedelta(seconds=settings.market_refresh_seconds):
            return deferred(params, "market_catalog_stale")
        stream = session.get(Stream, (request.market, request.frame))
        if (not stream or stream.last_error or not stream.last_rest_ok or stream.last_rest_ok > now
                or not stream.confirmed_through or stream.confirmed_through < target):
            return deferred(params, "confirmation_unavailable")
        rows = session.scalars(select(CandleRow).where(
            CandleRow.market == request.market, CandleRow.frame == request.frame,
            CandleRow.opened_at >= target-FRAMES[request.frame]*needed,
            CandleRow.opened_at < target).order_by(CandleRow.opened_at)).all()
        if any(not row.rest_checked_at or row.rest_checked_at > now for row in rows):
            return deferred(params, "confirmation_unavailable", available=len(rows))
        candles = [Candle(row.market, row.frame, row.opened_at, row.opening, row.high, row.low, row.closing,
                          row.volume, row.value, row.source, row.event_ms, row.is_final) for row in rows]
        return evaluate(params, candles, market=request.market, frame=request.frame, end=target)


@router.post("/evaluate")
def evaluate_signal(request: EvaluationRequest):
    from tradeflow_strategy.database import SessionLocal
    try:
        result = evaluate_stored(request, SessionLocal, get_settings(), now=datetime.now(UTC))
        return {"purpose": "signal_evaluation_only", "emits_events": False, "trend_filter_applied": False,
                "parameters": request.strategy.model_dump(), **result}
    except SQLAlchemyError:
        raise HTTPException(503, "신호 평가 DB를 확인할 수 없습니다.") from None
    except ValueError:
        # 저장 데이터 오류를 0/정상 신호로 바꾸거나 원문을 노출하지 않습니다.
        return {"purpose": "signal_evaluation_only", "emits_events": False, "trend_filter_applied": False,
                **deferred(request.strategy, "invalid_data")}

"""공개 데이터의 읽기 API입니다. 수집/보정 상태를 드러내고 주문 가격으로 제공하지 않습니다."""
from datetime import UTC,datetime,timedelta
from typing import Literal
from fastapi import APIRouter,HTTPException,Query
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from .domain import boundary
from tradeflow_strategy.config import get_settings

router=APIRouter(prefix="/market-data",tags=["market-data"])


@router.get("/markets")
def markets():
    from tradeflow_strategy.database import SessionLocal
    from .models import Market
    try:
        with SessionLocal() as session:
            rows=session.scalars(select(Market).order_by(Market.code)).all()
            checked=min((r.checked_at for r in rows),default=None)
            current=bool(checked and datetime.now(UTC)-checked < timedelta(
                seconds=get_settings().market_refresh_seconds))
            return {"is_current":current,"markets":[dict(code=r.code,korean_name=r.korean_name,english_name=r.english_name,
                                    listed=r.listed,checked_at=r.checked_at) for r in rows]}
    except SQLAlchemyError:
        raise HTTPException(503,"시장 데이터 DB를 확인할 수 없습니다.") from None


@router.get("/candles/{market}/{frame}")
def candles(market:str,frame:Literal["15m","1h","4h","1d","1w"],
            limit:int=Query(default=200,ge=1,le=2000),confirmed_only:bool=True):
    import re
    if not re.fullmatch(r"KRW-[A-Z0-9]{1,20}",market):
        raise HTTPException(422,"KRW 종목 코드가 필요합니다.")
    from tradeflow_strategy.database import SessionLocal
    from .models import CandleRow,Stream
    try:
        with SessionLocal() as session:
            statement=select(CandleRow).where(CandleRow.market==market,CandleRow.frame==frame)
            if confirmed_only:
                statement=statement.where(CandleRow.is_final==True)
            rows=session.scalars(statement.order_by(CandleRow.opened_at.desc()).limit(limit)).all()
            stream=session.get(Stream,(market,frame))
            expected=boundary(datetime.now(UTC)-timedelta(
                seconds=get_settings().candle_initial_confirm_delay_seconds),frame)
            current=bool(stream and stream.coverage_start and stream.confirmed_through
                         and stream.confirmed_through>=expected and not stream.last_error)
            return {
                "purpose":"indicators_only","is_current":current,
                "coverage_start":stream.coverage_start if stream else None,
                "confirmed_through":stream.confirmed_through if stream else None,
                "last_rest_ok":stream.last_rest_ok if stream else None,
                "rest_error":stream.last_error if stream else None,
                "ws_connected_last_report":stream.ws_connected if stream else None,
                "ws_error_last_report":stream.last_ws_error if stream else None,
                "candles":[dict(opened_at=r.opened_at,source=r.source,is_synthetic=r.source=="synthetic",
                    is_final=r.is_final,rest_checked_at=r.rest_checked_at,
                    **{key:format(getattr(r,key),"f") for key in
                       ("opening","high","low","closing","volume","value")}) for r in reversed(rows)],
            }
    except SQLAlchemyError:
        raise HTTPException(503,"시장 데이터 DB를 확인할 수 없습니다.") from None

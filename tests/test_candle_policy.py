"""보정은 REST 확인 이후에만 수행하고 과거/실시간이 같은 함수를 사용합니다."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
import pytest
from tradeflow_strategy.market_data.domain import Candle, VerifiedRange, fill_verified, boundary

START = datetime(2026,12,1,tzinfo=UTC)
STEP = timedelta(minutes=15)
def candle(at=START, source="rest"):
    return Candle("KRW-BTC","15m",at,D(10),D(12),D(9),D(11),D(2),D(22),source)

def test_verified_no_trade_uses_previous_close_and_preserves_originals():
    original = candle(START+STEP)
    result = fill_verified(VerifiedRange("KRW-BTC","15m",START,START+STEP*3,
        (original,),candle(START-STEP),START+STEP*3))
    assert [r.source for r in result]==["synthetic","rest","synthetic"]
    assert result[0].opening==result[0].closing==D(11)
    assert result[0].volume==result[0].value==0
    assert all(r.is_final for r in result)

def test_missing_previous_close_never_invents_price():
    result=fill_verified(VerifiedRange("KRW-BTC","15m",START,START+STEP*3,
        (candle(START+STEP),),None,START+STEP*3))
    assert len(result)==2 and result[0].opened_at==START+STEP

def test_ws_data_is_not_rest_proof_and_unfinished_range_is_rejected():
    with pytest.raises(ValueError):
        fill_verified(VerifiedRange("KRW-BTC","15m",START,START+STEP,
            (candle(source="ws"),),None,START+STEP))
    with pytest.raises(ValueError):
        fill_verified(VerifiedRange("KRW-BTC","15m",START,START+STEP,
            (),None,START))

def test_week_boundary_uses_monday_utc_and_synthetic_contract():
    assert boundary(datetime(2026,12,17,9,tzinfo=UTC),"1w")==datetime(2026,12,14,tzinfo=UTC)
    with pytest.raises(ValueError):replace(candle(),source="synthetic",is_final=True)

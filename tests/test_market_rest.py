"""REST 페이지 완료 전에는 무체결 보정 증거를 만들지 않는지 검증합니다."""
from datetime import UTC,datetime,timedelta
import json
import httpx
import pytest
from tradeflow_strategy.market_data.upbit import RestClient,MarketDataError
from tradeflow_strategy.market_data.domain import fill_verified

START=datetime(2026,12,1,tzinfo=UTC)
STEP=timedelta(minutes=15)
def raw(at):
    return dict(market="KRW-BTC",candle_date_time_utc=at.isoformat(),
        opening_price=10,high_price=12,low_price=9,trade_price=11,
        candle_acc_trade_volume=2,candle_acc_trade_price=22,timestamp=1000)

def test_pagination_confirms_gap_and_fetches_previous_original():
    calls=[]
    def handler(request):
        calls.append(request)
        assert request.headers.get("Authorization") is None and request.method=="GET"
        rows=[raw(START+STEP),raw(START)] if len(calls)==1 else [raw(START-STEP*2)]
        return httpx.Response(200,json=rows)
    client=RestClient(transport=httpx.MockTransport(handler),spacing_seconds=0)
    try:
        result=client.verified_range("KRW-BTC","15m",START-STEP,START+STEP*2)
        assert len(calls)==2
        assert calls[1].url.params["to"]==START.isoformat()
        assert [r.source for r in fill_verified(result)]==["synthetic","rest","rest"]
    finally:client.close()

def test_failed_second_page_is_not_empty_history():
    calls=[]
    def handler(request):
        calls.append(request)
        return httpx.Response(200,json=[raw(START)]) if len(calls)==1 else httpx.Response(503)
    client=RestClient(transport=httpx.MockTransport(handler),spacing_seconds=0)
    try:
        with pytest.raises(MarketDataError) as error:
            client.verified_range("KRW-BTC","15m",START,START+STEP)
        assert error.value.kind=="upstream"
    finally:client.close()

@pytest.mark.parametrize("case",["duplicate","future","invalid_price","non_list"])
def test_uncertain_response_fails_closed(case):
    row=raw(START)
    data=[row]
    if case=="duplicate":data=[row,row]
    elif case=="future":data=[raw(START+STEP)]
    elif case=="invalid_price":row["high_price"]=1
    else:data={"error":"do not echo"}
    client=RestClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,json=data)),spacing_seconds=0)
    try:
        with pytest.raises(MarketDataError):
            client.verified_range("KRW-BTC","15m",START,START+STEP)
    finally:client.close()

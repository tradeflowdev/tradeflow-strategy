"""공개 REST/WS 데이터만 읽습니다. 키·주문 API와 연결하지 않습니다."""
from datetime import UTC, datetime
from contextlib import asynccontextmanager
from decimal import Decimal
import json
import time
from threading import Lock
from uuid import uuid4
import httpx

from .domain import Candle, FRAMES, VerifiedRange, boundary, utc

PATHS = {"15m":"minutes/15", "1h":"minutes/60", "4h":"minutes/240", "1d":"days", "1w":"weeks"}
WS_FRAMES = {"candle.15m":"15m", "candle.60m":"1h", "candle.240m":"4h"}


class MarketDataError(Exception):
    def __init__(self, kind):
        self.kind = kind
        super().__init__("시장 데이터를 확인할 수 없습니다.")


def decode(raw):
    # JSON 숫자를 float로 거치지 않아 가격/거래량 정밀도를 보존합니다.
    return json.loads(raw, parse_float=Decimal, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))


def parse_candle(item, market, frame, source):
    try:
        if not isinstance(item, dict) or item["market" if source=="rest" else "code"] != market:
            raise ValueError()
        stamp = datetime.fromisoformat(item["candle_date_time_utc"])
        stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else utc(stamp)
        def number(key):
            value=item[key]
            if isinstance(value,(bool,float)) or not isinstance(value,(int,str,Decimal)):
                raise ValueError()
            result=Decimal(value)
            # DB 정밀도를 벗어나는 값을 반올림해서 저장하지 않습니다.
            if not result.is_finite() or result.as_tuple().exponent < -18 or result.adjusted() >= 20:
                raise ValueError()
            return result
        return Candle(market,frame,stamp,number("opening_price"),number("high_price"),
                      number("low_price"),number("trade_price"),number("candle_acc_trade_volume"),
                      number("candle_acc_trade_price"),source,item["timestamp"])
    except (KeyError,ValueError,TypeError,ArithmeticError):
        raise MarketDataError("invalid_response") from None


class RestClient:
    def __init__(self, *, transport=None, spacing_seconds=0.125):
        self.http = httpx.Client(base_url="https://api.upbit.com", transport=transport,
                                 follow_redirects=False, trust_env=False)
        self.spacing_seconds = spacing_seconds
        self.lock = Lock()
        self.next_request = 0.0

    def close(self):
        self.http.close()

    def get(self, path, **params):
        # 한 Worker의 연속 페이지 조회를 공식 초당10회보다 낮게 제한합니다.
        with self.lock:
            pause=self.next_request-time.monotonic()
            if pause>0:
                time.sleep(pause)
            self.next_request=time.monotonic()+self.spacing_seconds
            try:
                response=self.http.get(path,params=params)
            except httpx.RequestError:
                raise MarketDataError("network") from None
        if response.status_code!=200:
            raise MarketDataError("rate_limited" if response.status_code in {418,429} else "upstream")
        try:
            return decode(response.content)
        except (ValueError,TypeError):
            raise MarketDataError("invalid_response") from None

    def markets(self):
        values=self.get("/v1/market/all")
        try:
            if not isinstance(values,list):
                raise ValueError()
            rows=[{"code":r["market"],"korean_name":r["korean_name"],"english_name":r["english_name"]}
                  for r in values if isinstance(r,dict) and isinstance(r.get("market"),str) and r["market"].startswith("KRW-")]
            if not rows or len({r["code"] for r in rows})!=len(rows):
                raise ValueError()
            for row in rows:
                import re
                if (not re.fullmatch(r"KRW-[A-Z0-9]{1,20}",row["code"])
                        or any(not isinstance(row[k],str) or not 0<len(row[k])<=128 for k in ("korean_name","english_name"))):
                    raise ValueError()
            return rows
        except (ValueError,KeyError,TypeError):
            raise MarketDataError("invalid_response") from None

    def verified_range(self, market, frame, start, end):
        start,end=utc(start),utc(end)
        slots=(end-start)//FRAMES[frame]
        if (slots<=0 or boundary(start,frame)!=start or boundary(end,frame)!=end
                or end>datetime.now(UTC)):
            raise ValueError("완료된 시간봉 구간을 지정해 주세요.")
        cursor=end
        found={}
        previous=None
        # 페이지가 요청 범위 이전까지 도달하거나 완전히 소진되어야 보정 증거가 됩니다.
        for _ in range(slots+2):
            data=self.get("/v1/candles/"+PATHS[frame],market=market,to=cursor.isoformat(),count=200)
            if not isinstance(data,list) or len(data)>200:
                raise MarketDataError("incomplete_page")
            if not data:
                break
            page=[parse_candle(row,market,frame,"rest") for row in data]
            stamps=[row.opened_at for row in page]
            if len(set(stamps))!=len(stamps) or any(at>=cursor for at in stamps):
                raise MarketDataError("incomplete_page")
            for row in page:
                if row.opened_at<start and (previous is None or row.opened_at>previous.opened_at):
                    previous=row
                elif start<=row.opened_at<end:
                    if row.opened_at in found:
                        raise MarketDataError("incomplete_page")
                    found[row.opened_at]=row
            if previous is not None:
                break
            oldest=min(stamps)
            if oldest>=cursor:
                raise MarketDataError("incomplete_page")
            cursor=oldest
        else:
            raise MarketDataError("incomplete_page")
        return VerifiedRange(market,frame,start,end,tuple(found.values()),previous,datetime.now(UTC))


@asynccontextmanager
async def websocket(codes):
    from websockets.asyncio.client import connect
    # 공개 주소만 사용하며 키나 환경 프록시를 전달하지 않습니다.
    async with connect("wss://api.upbit.com/websocket/v1", proxy=None) as connection:
        await connection.send(json.dumps([{"ticket":str(uuid4())}]+[
            {"type":kind,"codes":list(codes)} for kind in WS_FRAMES
        ]))
        yield connection

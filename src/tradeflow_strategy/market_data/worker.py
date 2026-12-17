"""별도 프로세스의 공개 시장 수집 Worker입니다. API 프로세스에서 자동 시작하지 않습니다."""
import asyncio
from datetime import UTC, datetime, timedelta
import signal
import time
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from .domain import FRAMES, boundary
from .models import Market
from .store import CandleStore
from .upbit import MarketDataError, RestClient, WS_FRAMES, decode, parse_candle, websocket


class Subscriptions:
    """전략별 DB 구독 공급자를 나중에 주입할 수 있는 선택 경계입니다."""
    def __init__(self, settings, sessions):
        self.settings,self.sessions=settings,sessions

    def current(self):
        with self.sessions() as session:
            listed=set(session.scalars(select(Market.code).where(Market.listed==True)))
        configured=self.settings.configured_markets()
        return tuple(sorted(listed if self.settings.market_scope=="all_krw" else listed.intersection(configured)))


class Collector:
    def __init__(self, settings, sessions, *, subscriptions=None, rest=None, socket=websocket):
        self.settings=settings
        self.store=CandleStore(sessions)
        self.subscriptions=subscriptions or Subscriptions(settings,sessions)
        self.rest=rest or RestClient(spacing_seconds=settings.public_rest_spacing_seconds)
        self.socket=socket
        self.codes=()
        self.stop=asyncio.Event()
        self.force_repair=False

    async def pause(self, seconds):
        try:
            await asyncio.wait_for(self.stop.wait(),seconds)
        except TimeoutError:
            pass

    async def repair_once(self):
        # 설정/DB 구독 공급자를 재평가하며 로컬 두 종목을 코드에 고정하지 않습니다.
        self.codes=await asyncio.to_thread(self.subscriptions.current)
        now=datetime.now(UTC)-timedelta(seconds=self.settings.candle_initial_confirm_delay_seconds)
        force,self.force_repair=self.force_repair,False
        for market in self.codes:
            for frame in FRAMES:
                if self.stop.is_set():
                    return
                try:
                    await asyncio.to_thread(self.store.repair,self.rest,market,frame,
                        target=boundary(now,frame),history=self.settings.effective_candle_history_count(),force=force)
                except MarketDataError as error:
                    await asyncio.to_thread(self.store.rest_failure,market,frame,error.kind)
                except SQLAlchemyError:
                    # DB/응답 원문을 로그에 넣지 않고 복구를 기다립니다. 성공 경계는 진행되지 않습니다.
                    print("market_data database_unavailable",flush=True)

    async def rest_loop(self):
        next_markets=0.0
        while not self.stop.is_set():
            try:
                if time.monotonic()>=next_markets:
                    try:
                        rows=await asyncio.to_thread(self.rest.markets)
                        await asyncio.to_thread(self.store.markets,rows)
                    except MarketDataError as error:
                        print("market_catalog "+error.kind,flush=True)
                    next_markets=time.monotonic()+self.settings.market_refresh_seconds
                await self.repair_once()
            except SQLAlchemyError:
                print("market_data database_unavailable",flush=True)
            await self.pause(self.settings.candle_rest_check_seconds)

    async def ws_loop(self):
        from websockets.exceptions import WebSocketException
        while not self.stop.is_set():
            codes=self.codes
            if not codes:
                await self.pause(self.settings.websocket_reconnect_seconds)
                continue
            changed=False
            try:
                async with self.socket(codes) as connection:
                    await asyncio.to_thread(self.store.connection,codes,True)
                    self.force_repair=True
                    while not self.stop.is_set():
                        if codes!=self.codes:
                            changed=True
                            break
                        try:
                            raw=await asyncio.wait_for(connection.recv(),self.settings.candle_rest_check_seconds)
                        except TimeoutError:
                            continue
                        try:
                            item=decode(raw)
                            frame=WS_FRAMES[item["type"]]
                            market=item["code"]
                            if market not in codes:
                                raise ValueError()
                            candle=parse_candle(item,market,frame,"ws")
                        except (KeyError,ValueError,TypeError):
                            raise MarketDataError("invalid_response") from None
                        await asyncio.to_thread(self.store.provisional,candle)
            except (WebSocketException,OSError,TimeoutError,MarketDataError,SQLAlchemyError,ValueError):
                # 연결 끊김은 무체결 증거가 아닙니다. REST 복구 성공 전에 보정하지 않습니다.
                print("market_websocket disconnected",flush=True)
            finally:
                try:
                    await asyncio.to_thread(self.store.connection,codes,False,None if changed else "disconnected")
                except SQLAlchemyError:
                    pass
                self.force_repair=True
            if not changed:
                await self.pause(self.settings.websocket_reconnect_seconds)

    async def run(self):
        try:
            await asyncio.gather(self.rest_loop(),self.ws_loop())
        finally:
            self.rest.close()


def main():
    from tradeflow_strategy.config import get_settings
    from tradeflow_strategy.database import SessionLocal
    settings=get_settings()
    settings.configured_markets()
    if settings.market_scope=="configured" and not settings.configured_markets():
        raise SystemExit("수집 종목을 명시해 주세요.")
    async def run():
        collector=Collector(settings,SessionLocal)
        loop=asyncio.get_running_loop()
        for sig in (signal.SIGINT,signal.SIGTERM):
            loop.add_signal_handler(sig,collector.stop.set)
        await collector.run()
    asyncio.run(run())


if __name__=="__main__":
    main()

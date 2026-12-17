"""최초 REST 확인 지연과 구독 공급자 재평가만 결정적으로 검증합니다."""
import asyncio
from datetime import UTC,datetime
from types import SimpleNamespace
from threading import Lock
import pytest

def test_confirm_delay_subscription_change_and_rest_failure(monkeypatch):
    monkeypatch.setenv("TRADEFLOW_STRATEGY_ENV_FILE","/dev/null")
    monkeypatch.setenv("TRADEFLOW_STRATEGY_DATABASE_URL",
        "postgresql+psycopg://tradeflow_strategy_paper:unused@localhost/tradeflow_strategy_paper")
    from tradeflow_strategy.config import get_settings
    get_settings.cache_clear()
    from tradeflow_strategy.market_data import worker
    from tradeflow_strategy.market_data.upbit import MarketDataError
    class Clock:
        value=datetime(2026,12,1,0,15,2,tzinfo=UTC)
        @classmethod
        def now(cls,tz):return cls.value
    monkeypatch.setattr(worker,"datetime",Clock)
    subscribed=["KRW-BTC"]
    calls,failures=[],[]
    def repair(client,market,frame,**kwargs):
        calls.append((market,frame,kwargs["target"]))
        if frame=="1h":raise MarketDataError("network")
    collector=worker.Collector.__new__(worker.Collector)
    collector.settings=SimpleNamespace(candle_initial_confirm_delay_seconds=3,candle_history_count=200)
    collector.store=SimpleNamespace(repair=repair,rest_failure=lambda *args:failures.append(args))
    collector.subscriptions=SimpleNamespace(current=lambda:tuple(subscribed))
    collector.force_repair=False;collector.rest=object();collector.stop=asyncio.Event()
    asyncio.run(collector.repair_once())
    target=next(t for m,f,t in calls if f=="15m")
    assert target==datetime(2026,12,1,0,0,tzinfo=UTC)
    assert failures==[("KRW-BTC","1h","network")]
    Clock.value=datetime(2026,12,1,0,15,3,tzinfo=UTC)
    subscribed.append("KRW-ETH");calls.clear()
    asyncio.run(collector.repair_once())
    assert collector.codes==("KRW-BTC","KRW-ETH") and len(calls)==10
    assert next(t for m,f,t in calls if f=="15m")==datetime(2026,12,1,0,15,tzinfo=UTC)
    get_settings.cache_clear()

def test_ws_disconnect_requests_repair_without_synthesizing(monkeypatch):
    monkeypatch.setenv("TRADEFLOW_STRATEGY_ENV_FILE","/dev/null")
    monkeypatch.setenv("TRADEFLOW_STRATEGY_DATABASE_URL",
        "postgresql+psycopg://tradeflow_strategy_paper:unused@localhost/tradeflow_strategy_paper")
    from tradeflow_strategy.config import get_settings
    get_settings.cache_clear()
    from tradeflow_strategy.market_data.worker import Collector
    calls,delays=[],[]
    class Broken:
        async def __aenter__(self):raise OSError("do-not-log-origin")
        async def __aexit__(self,*args):pass
    collector=Collector.__new__(Collector)
    collector.codes=("KRW-BTC","KRW-ETH");collector.stop=asyncio.Event()
    collector.settings=SimpleNamespace(websocket_reconnect_seconds=5)
    collector.store=SimpleNamespace(connection=lambda *args:calls.append(args))
    collector.socket=lambda codes:Broken()
    collector.force_repair=False
    async def pause(seconds):
        delays.append(seconds);collector.stop.set()
    collector.pause=pause
    asyncio.run(collector.ws_loop())
    assert calls==[(("KRW-BTC","KRW-ETH"),False,"disconnected")]
    assert delays==[5] and collector.force_repair
    get_settings.cache_clear()

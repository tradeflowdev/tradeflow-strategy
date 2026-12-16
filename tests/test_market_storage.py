"""서비스 migration과 REST/WS/보정 저장 경계를 실제 PostgreSQL에서 검증합니다."""
from dataclasses import replace
from datetime import UTC,datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
import os
from uuid import uuid4
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine,select,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema,DropSchema
from tradeflow_strategy.market_data.domain import Candle,VerifiedRange

START=datetime(2026,12,1,tzinfo=UTC)
STEP=timedelta(minutes=15)
def candle(at=START,source="rest",stamp=1000):
    return Candle("KRW-BTC","15m",at,D(10),D(12),D(9),D(11),D(2),D(22),source,stamp)

@pytest.fixture
def db(monkeypatch):
    raw=os.getenv("TRADEFLOW_TEST_MIGRATION_DATABASE_URL")
    if not raw:pytest.skip("명시적인 로컬 테스트 DB가 필요합니다.")
    url=make_url(raw)
    assert url.drivername=="postgresql+psycopg" and url.host in {"127.0.0.1","localhost"}
    assert url.database in {"postgres","tradeflow_migration_test"}
    monkeypatch.setenv("TRADEFLOW_STRATEGY_ENV_FILE","/dev/null")
    monkeypatch.setenv("TRADEFLOW_STRATEGY_DATABASE_URL",
        "postgresql+psycopg://tradeflow_strategy_paper:unused@localhost/tradeflow_strategy_paper")
    from tradeflow_strategy.config import get_settings
    get_settings.cache_clear()
    from tradeflow_strategy.market_data.store import CandleStore
    admin=create_engine(url,hide_parameters=True)
    schema="tf20_test_"+uuid4().hex
    with admin.begin() as c:c.execute(CreateSchema(schema))
    engine=create_engine(url,hide_parameters=True,connect_args={"options":f"-c search_path={schema} -c statement_timeout=10000"})
    root=Path(__file__).resolve().parents[1]
    cfg=Config(str(root/"alembic.ini"));cfg.set_main_option("script_location",str(root/"alembic"))
    try:
        with engine.connect() as c:
            cfg.attributes["connection"]=c;command.upgrade(cfg,"head");command.check(cfg)
        sessions=sessionmaker(engine,expire_on_commit=False)
        yield SimpleNamespace(engine=engine,sessions=sessions,store=CandleStore(sessions),cfg=cfg)
    finally:
        engine.dispose()
        with admin.begin() as c:c.execute(DropSchema(schema,cascade=True))
        admin.dispose();get_settings.cache_clear()

class Rest:
    def __init__(self,rows=(),previous=None):
        self.rows,self.previous=rows,previous
    def verified_range(self,market,frame,start,end):
        return VerifiedRange(market,frame,start,end,self.rows,self.previous,datetime.now(UTC))

def test_rest_fill_then_late_original_replaces_synthetic(db):
    from tradeflow_strategy.market_data.models import CandleRow
    db.store.repair(Rest(previous=candle(START-STEP*2)),"KRW-BTC","15m",target=START+STEP,history=2)
    with db.sessions() as s:assert s.get(CandleRow,("KRW-BTC","15m",START)).source=="synthetic"
    db.store.repair(Rest((candle(),),candle(START-STEP)),"KRW-BTC","15m",target=START+STEP,history=2,force=True)
    with db.sessions() as s:
        row=s.get(CandleRow,("KRW-BTC","15m",START))
        assert row.source=="rest" and row.is_final and row.rest_checked_at
    # 확정 원본은 더 늦게 도착한 WS나 이전 timestamp로 덮어쓰지 않습니다.
    db.store.provisional(replace(candle(source="ws",stamp=9000),closing=D(12)))
    with db.sessions() as s:assert s.get(CandleRow,("KRW-BTC","15m",START)).closing==11

def test_provisional_out_of_order_and_failed_repair_keep_unconfirmed(db):
    from tradeflow_strategy.market_data.models import CandleRow,Stream
    from tradeflow_strategy.market_data.upbit import MarketDataError
    db.store.provisional(candle(source="ws",stamp=1000))
    db.store.provisional(replace(candle(source="ws",stamp=900),closing=D(12)))
    class Failed:
        def verified_range(self,*args):raise MarketDataError("network")
    with pytest.raises(MarketDataError):
        db.store.repair(Failed(),"KRW-BTC","15m",target=START+STEP,history=2)
    db.store.rest_failure("KRW-BTC","15m","network")
    db.store.connection(("KRW-BTC",),False,"disconnected")
    with db.sessions() as s:
        row=s.get(CandleRow,("KRW-BTC","15m",START))
        stream=s.get(Stream,("KRW-BTC","15m"))
        assert row.closing==11 and not row.is_final and row.rest_checked_at is None
        assert stream.confirmed_through is None and stream.last_error=="network"
        assert stream.ws_connected is False

def test_no_seed_no_arbitrary_candle_and_migration_reapply(db):
    db.store.repair(Rest(),"KRW-BTC","15m",target=START+STEP,history=2)
    with db.engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM market_candles"))==0
        db.cfg.attributes["connection"]=c;c.commit()
        command.upgrade(db.cfg,"head");command.check(db.cfg)
        command.downgrade(db.cfg,"base");command.upgrade(db.cfg,"head");command.check(db.cfg)

def test_market_subscription_provider_supports_all_and_reloaded_selection(db):
    from tradeflow_strategy.config import Settings
    from tradeflow_strategy.market_data.worker import Subscriptions
    settings=Settings(_env_file=None,
        database_url="postgresql+psycopg://tradeflow_strategy_paper:unused@localhost/tradeflow_strategy_paper",
        market_codes="KRW-BTC,KRW-ETH")
    db.store.markets([dict(code=code,korean_name=code,english_name=code) for code in ("KRW-BTC","KRW-ETH","KRW-XRP")])
    source=Subscriptions(settings,db.sessions)
    assert source.current()==("KRW-BTC","KRW-ETH")
    settings.market_scope="all_krw"
    assert source.current()==("KRW-BTC","KRW-ETH","KRW-XRP")
    db.store.markets([dict(code="KRW-ETH",korean_name="eth",english_name="eth")])
    assert source.current()==("KRW-ETH",)

def test_rest_behind_known_ws_never_turns_trade_into_zero_volume(db):
    from tradeflow_strategy.market_data.models import CandleRow,Stream
    from tradeflow_strategy.market_data.upbit import MarketDataError
    db.store.provisional(candle(source="ws",stamp=2000))
    for source in (Rest(previous=candle(START-STEP*2)),Rest((replace(candle(stamp=1000),volume=D(1),value=D(11)),),candle(START-STEP*2))):
        with pytest.raises(MarketDataError):
            db.store.repair(source,"KRW-BTC","15m",target=START+STEP,history=2)
    with db.sessions() as s:
        row=s.get(CandleRow,("KRW-BTC","15m",START))
        assert row.source=="ws" and not row.is_final and row.volume==2
        assert s.get(Stream,("KRW-BTC","15m")).confirmed_through is None

def test_read_api_distinguishes_provisional_and_indicator_only_data(db,monkeypatch):
    from fastapi.testclient import TestClient
    from tradeflow_strategy import database
    from tradeflow_strategy.main import app
    monkeypatch.setattr(database,"SessionLocal",db.sessions)
    db.store.provisional(candle(source="ws"))
    with TestClient(app) as client:
        response=client.get("/market-data/candles/KRW-BTC/15m")
        assert response.status_code==200 and response.headers["cache-control"]=="no-store"
        body=response.json()
        assert body["purpose"]=="indicators_only" and not body["is_current"] and body["candles"]==[]
        body=client.get("/market-data/candles/KRW-BTC/15m?confirmed_only=false").json()
        assert body["candles"][0]["source"]=="ws" and not body["candles"][0]["is_final"]
        assert client.get("/market-data/candles/INVALID/15m").status_code==422

def test_rest_and_ws_timestamps_are_not_treated_as_shared_sequence(db):
    from tradeflow_strategy.market_data.models import CandleRow
    db.store.provisional(candle(source="ws",stamp=2000))
    db.store.repair(Rest((candle(stamp=1000),),candle(START-STEP*2)),
                    "KRW-BTC","15m",target=START+STEP,history=2)
    with db.sessions() as s:
        row=s.get(CandleRow,("KRW-BTC","15m",START))
        assert row.source=="rest" and row.is_final

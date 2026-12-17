"""실제 PostgreSQL의 확인 경계·누락·과거 보충과 공개 평가 API를 검증합니다."""
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from fastapi.testclient import TestClient
from sqlalchemy import select
from tradeflow_strategy.signals.parameters import SMA, required_candles, maximum_required_candles
from tradeflow_strategy.signals.routes import EvaluationRequest, evaluate_stored
from tradeflow_strategy.market_data.domain import Candle, VerifiedRange
from test_market_storage import db, Rest, candle, START, STEP


def seed(db):
    from tradeflow_strategy.market_data.models import Market, CandleRow, Stream
    needed = required_candles(SMA(short=5))
    target = START+needed*STEP
    now = target+timedelta(seconds=3)
    with db.sessions.begin() as s:
        s.add(Market(code="KRW-BTC", korean_name="btc", english_name="btc", listed=True, checked_at=now))
        for i, price in enumerate([100]*(needed-2)+[90, 120]):
            row = Candle("KRW-BTC", "15m", START+i*STEP, D(price), D(price), D(price), D(price),
                         D(1), D(price), "rest", is_final=True)
            s.add(CandleRow(**asdict(row), rest_checked_at=now))
        s.add(Stream(market="KRW-BTC", frame="15m", coverage_start=START, confirmed_through=target,
                     last_rest_ok=now))
    return now


def test_stored_evaluation_and_api_fail_closed(db, monkeypatch):
    from tradeflow_strategy import database
    from tradeflow_strategy.config import get_settings
    from tradeflow_strategy.signals import routes
    from tradeflow_strategy.market_data.models import CandleRow, Stream, Market
    from tradeflow_strategy.main import app
    now = seed(db)
    class Clock:
        @classmethod
        def now(cls, tz):
            return now
    monkeypatch.setattr(routes, "datetime", Clock)
    monkeypatch.setattr(database, "SessionLocal", db.sessions)
    payload = {"market": "KRW-BTC", "frame": "15m", "strategy": {"kind": "sma", "short": 5}}
    with TestClient(app) as client:
        result = client.post("/signals/evaluate", json=payload)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        body = result.json()
        assert body["signal"] == "buy" and body["status"] == "ready"
        assert not body["emits_events"] and not body["trend_filter_applied"]
        assert client.get("/signals/catalog").json()["maximum_required_candles"] == 537
        for invalid in (dict(payload, user_id=1), dict(payload, frame="1w"),
                        dict(payload, strategy={"kind": "sma", "short": 7})):
            assert client.post("/signals/evaluate", json=invalid).status_code == 422
        # 같은 요청은 읽기 전용이며 임의 신호/업무 행을 적재하지 않습니다.
        assert client.post("/signals/evaluate", json=payload).json() == body
        with db.sessions.begin() as s:
            s.get(Stream, ("KRW-BTC", "15m")).last_error = "network"
        assert client.post("/signals/evaluate", json=payload).json()["reason"] == "confirmation_unavailable"
        with db.sessions.begin() as s:
            s.get(Stream, ("KRW-BTC", "15m")).last_error = None
            s.delete(s.get(CandleRow, ("KRW-BTC", "15m", START+STEP*10)))
        assert client.post("/signals/evaluate", json=payload).json()["signal"] is None
        with db.sessions.begin() as s:
            s.get(Market, "KRW-BTC").checked_at = now-timedelta(seconds=301)
        assert client.post("/signals/evaluate", json=payload).json()["reason"] == "market_catalog_stale"


def test_older_gap_and_provisional_do_not_pass_even_with_enough_rows(db):
    from tradeflow_strategy.config import get_settings
    from tradeflow_strategy.market_data.models import CandleRow
    now = seed(db)
    req = EvaluationRequest(market="KRW-BTC", frame="15m", strategy={"kind": "sma", "short": 5})
    with db.sessions.begin() as s:
        row = s.get(CandleRow, ("KRW-BTC", "15m", START+STEP*10))
        row.source, row.is_final, row.rest_checked_at = "ws", False, None
    assert evaluate_stored(req, db.sessions, get_settings(), now=now)["signal"] is None
    with db.sessions.begin() as s:
        row = s.get(CandleRow, ("KRW-BTC", "15m", START+STEP*10))
        row.opened_at = START-STEP
        row.source, row.is_final, row.rest_checked_at = "rest", True, now
    assert evaluate_stored(req, db.sessions, get_settings(), now=now)["signal"] is None


def test_history_increase_backfills_existing_stream_without_rewinding(db):
    from tradeflow_strategy.market_data.models import Stream, CandleRow
    from tradeflow_strategy.config import Settings
    from tradeflow_strategy.market_data.upbit import MarketDataError
    import pytest
    target = START+STEP
    db.store.repair(Rest(previous=candle(START-STEP*2)), "KRW-BTC", "15m", target=target, history=2)
    with db.sessions() as s:
        old = s.get(Stream, ("KRW-BTC", "15m")).confirmed_through
    class Failed:
        def verified_range(self, *args):
            raise MarketDataError("network")
    with pytest.raises(MarketDataError):
        db.store.repair(Failed(), "KRW-BTC", "15m", target=target, history=537)
    class Full:
        def verified_range(self, market, frame, start, end):
            return VerifiedRange(market, frame, start, end, (), replace(candle(start-STEP)), datetime.now(UTC))
    db.store.repair(Full(), "KRW-BTC", "15m", target=target, history=537)
    with db.sessions() as s:
        stream = s.get(Stream, ("KRW-BTC", "15m"))
        assert stream.confirmed_through == old
        assert stream.coverage_start == target-STEP*537
        assert len(s.scalars(select(CandleRow)).all()) == 537
    settings = Settings(_env_file=None,
        database_url="postgresql+psycopg://tradeflow_strategy_paper:unused@localhost/tradeflow_strategy_paper")
    assert settings.candle_history_count == 200 and settings.effective_candle_history_count() == maximum_required_candles()
    settings.candle_history_count = 700
    assert settings.effective_candle_history_count() == 700


def test_prelisting_empty_history_does_not_starve_new_candles(db):
    from tradeflow_strategy.market_data.models import Stream
    target = START+STEP
    # 이전 종가가 없는 신규 시장도 최초 실제 캔들 이후의 최신 수집을 지속해야 합니다.
    db.store.repair(Rest((candle(),)), "KRW-BTC", "15m", target=target, history=2)
    requests = []
    class OlderEmpty:
        def verified_range(self, market, frame, start, end):
            requests.append((start, end))
            return VerifiedRange(market, frame, start, end, (), None, datetime.now(UTC))
    db.store.repair(OlderEmpty(), "KRW-BTC", "15m", target=target, history=537)
    with db.sessions() as s:
        stream = s.get(Stream, ("KRW-BTC", "15m"))
        assert stream.history_checked_from == target-STEP*537
        assert stream.coverage_start == START and stream.last_error is None
    db.store.repair(Rest((candle(), candle(target)), candle(START-STEP)),
                    "KRW-BTC", "15m", target=target+STEP, history=537)
    with db.sessions() as s:
        assert s.get(Stream, ("KRW-BTC", "15m")).confirmed_through == target+STEP
    assert len(requests) == 1

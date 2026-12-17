"""REST 확인과 보정을 원자적으로 저장하며 WS가 확정 캔들을 덮어쓰지 않게 합니다."""
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import blake2b
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from .domain import Candle, FRAMES, boundary, fill_verified
from .models import CandleRow, Market, Stream
from .upbit import MarketDataError


def lock_stream(session, market, frame):
    # 동일 시계열의 REST 복구/WS 쓰기를 여러 프로세스에서도 DB 잠금으로 분담합니다.
    key=int.from_bytes(blake2b(f"{market}:{frame}".encode(),digest_size=8).digest(),"big",signed=True)
    return session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"),{"key":key})


class CandleStore:
    def __init__(self, sessions):
        self.sessions=sessions

    def markets(self, rows):
        now=datetime.now(UTC)
        with self.sessions.begin() as session:
            # 완전한 종목 응답을 받은 뒤에만 목록에서 사라진 종목을 표시합니다.
            session.execute(update(Market).values(listed=False,checked_at=now))
            for row in rows:
                values=dict(row,listed=True,checked_at=now)
                session.execute(insert(Market).values(**values).on_conflict_do_update(
                    index_elements=[Market.code],set_=values))

    def repair(self, client, market, frame, *, target, history, force=False):
        with self.sessions.begin() as session:
            if not lock_stream(session,market,frame):
                return False
            stream=session.get(Stream,(market,frame))
            if stream is None:
                stream=Stream(market=market,frame=frame)
                session.add(stream)
                session.flush()
            desired_start = target-history*FRAMES[frame]
            checked_from = stream.history_checked_from or stream.coverage_start
            backfill = bool(checked_from and checked_from > desired_start)
            if (stream.confirmed_through and stream.confirmed_through >= target
                    and not force and not stream.last_error and not backfill):
                return True
            # 수집 목표가 늘면 현재 경계를 되돌리지 않고 과거 준비 구간부터 보충합니다.
            if backfill:
                start = desired_start
                end = min(checked_from, start+history*FRAMES[frame])
            else:
                # 마지막 완료 캔들도 재확인해 지연 원본이 보정을 대체할 수 있게 합니다.
                start = (stream.confirmed_through-FRAMES[frame] if stream.confirmed_through else desired_start)
                if start >= target:
                    return True
                end = min(target, start+history*FRAMES[frame])
            window=client.verified_range(market,frame,start,end)
            if (window.market,window.frame,window.start,window.end)!=(market,frame,start,end):
                raise MarketDataError("incomplete_page")
            if stream.coverage_start and stream.coverage_start < start and window.previous is None:
                raise MarketDataError("rest_history_conflict")
            rows=fill_verified(window)
            for row in rows:
                old=session.get(CandleRow,(market,frame,row.opened_at))
                # 이미 받은 체결 원본과 REST가 충돌하면 무체결로 보정하거나 성급히 확정하지 않습니다.
                if old and old.source in {"rest","ws"} and row.source=="synthetic":
                    raise MarketDataError("rest_history_conflict")
                if old and old.source=="ws" and row.source=="rest" and (
                        row.volume<old.volume or row.value<old.value or row.high<old.high or row.low>old.low):
                    raise MarketDataError("rest_not_caught_up")
                values=asdict(row)|{"rest_checked_at":window.checked_at}
                session.execute(insert(CandleRow).values(**values).on_conflict_do_update(
                    index_elements=[CandleRow.market,CandleRow.frame,CandleRow.opened_at],set_=values))
            if rows:
                earliest=min(r.opened_at for r in rows)
                stream.coverage_start=min(stream.coverage_start,earliest) if stream.coverage_start else earliest
            stream.confirmed_through=max(stream.confirmed_through,end) if stream.confirmed_through else end
            stream.history_checked_from = min(checked_from, start) if checked_from else start
            stream.last_rest_ok=window.checked_at
            stream.last_error=None if stream.coverage_start else "no_previous_close"
            return True

    def provisional(self, candle:Candle):
        if candle.source!="ws" or candle.is_final or candle.opened_at>boundary(datetime.now(UTC),candle.frame):
            raise ValueError("현재/과거 WS 원본만 임시 갱신할 수 있습니다.")
        with self.sessions.begin() as session:
            if not lock_stream(session,candle.market,candle.frame):
                return False
            values=asdict(candle)|{"rest_checked_at":None}
            statement=insert(CandleRow).values(**values)
            session.execute(statement.on_conflict_do_update(
                index_elements=[CandleRow.market,CandleRow.frame,CandleRow.opened_at],
                set_=values,where=(CandleRow.is_final==False)&(CandleRow.event_ms<=candle.event_ms)))
            # REST보다 먼저 도착한 이벤트도 상태 행을 만들되 확인 완료라고 표시하지 않습니다.
            session.execute(insert(Stream).values(market=candle.market,frame=candle.frame,
                            last_ws_at=datetime.now(UTC),ws_connected=True).on_conflict_do_update(
                index_elements=[Stream.market,Stream.frame],
                set_={"last_ws_at":datetime.now(UTC),"ws_connected":True,"last_ws_error":None}))
            return True

    def rest_failure(self, market, frame, kind):
        with self.sessions.begin() as session:
            session.execute(insert(Stream).values(market=market,frame=frame,last_error=kind).on_conflict_do_update(
                index_elements=[Stream.market,Stream.frame],set_={"last_error":kind}))

    def connection(self, markets, connected, error=None):
        with self.sessions.begin() as session:
            for market in markets:
                for frame in ("15m","1h","4h"):
                    session.execute(insert(Stream).values(market=market,frame=frame,
                                    ws_connected=connected,last_ws_error=error).on_conflict_do_update(
                        index_elements=[Stream.market,Stream.frame],
                        set_={"ws_connected":connected,"last_ws_error":error}))

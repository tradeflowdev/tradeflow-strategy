# TradeFlow Strategy

## 시장 데이터 기반 (TF-20)

현재 실전 Strategy의 공개 Upbit KRW 종목과 OHLCV를 수집합니다. 전략 생성/활성화·지표/신호·주문·자금 배정·사용자 UI는 이번 범위가 아닙니다. Upbit 키/Identity 비밀값 없이 자신의 모드별 DB만 사용하며 같은 코드를 paper/live 전용 DB에서 사용할 수 있습니다. 현재 kind 배포는 live뿐입니다.

API와 수집 Worker는 같은 tradeflow-strategy 이미지의 별도 프로세스/release입니다.

    uvicorn tradeflow_strategy.main:app --host 0.0.0.0 --port 8000
    python -m tradeflow_strategy.market_data.worker

API는 Worker를 자동 시작하지 않습니다. Worker에는 HTTP Service/호스트 포트를 만들지 않습니다. Secret/이미지 준비는 Infra README, Helm 실행은 GitOps README를 따릅니다.

## 설정

TRADEFLOW_STRATEGY_ 접두사의 환경변수나 모드별 .env/.env.live로 지정합니다. 원본 인증값은 저장소에 넣지 않습니다.

| 설정 | 기본/로컬 선택 | 의미 |
| --- | --- | --- |
| MARKET_SCOPE | configured | configured 또는 all_krw |
| MARKET_CODES | 기본 비어 있음, 로컬 KRW-BTC,KRW-ETH | 로컬 개발·검증용 두 종목. Worker 실행 시 configured 모드는 목록 명시 필요 |
| CANDLE_HISTORY_COUNT | 200 | 시간봉별 초기 구간 개수 및 복구 청크 크기(2~2000) |
| MARKET_REFRESH_SECONDS | 300 | 시장 목록 갱신 주기 |
| CANDLE_REST_CHECK_SECONDS | 3 | 확정/복구 대상 확인 루프 간격 |
| CANDLE_INITIAL_CONFIRM_DELAY_SECONDS | 3 | 종료 후 최초 REST 확인이 가능한 시점. 확정 보장이 아님 |
| WEBSOCKET_RECONNECT_SECONDS | 5 | 연결 장애 후 재연결 대기 |
| PUBLIC_REST_SPACING_SECONDS | 0.125 | 한 Worker의 REST 요청 간격. candle 그룹 초당10회보다 낮게 제한 |

로컬 두 종목을 코드에 고정하지 않습니다. all_krw는 현재 listed KRW 목록을 사용하고, Subscriptions.current() 공급자를 주입/교체하면 향후 전략별 DB 수요를 반영할 수 있습니다. 공급자는 주기적으로 재평가하며 목록이 바뀌면 WS 구독도 갱신합니다. 실제 전략별 수요 테이블/관리 API는 후속 기능입니다. 전체 시장의 운영 용량/쿼터 검증은 이번에 수행하지 않습니다.

## 수집·확정·보정 정책

- REST는 과거 15분/1시간/4시간/일/주봉을 조회합니다. WS는 지원되는 15분/1시간/4시간의 임시 원본을 갱신하고 일/주봉은 REST로 확인합니다.
- UTC 시간 경계를 사용하며 일봉은 UTC00시, 주봉은 월요일 UTC00시입니다. 숫자는 JSON에서 Decimal로 읽으며 float를 경유하거나 DB 정밀도를 벗어난 값을 반올림하지 않습니다.
- 완료 시각+설정 지연 이후, REST가 전체 페이지를 요청 구간 이전까지 확인하거나 소진한 뒤에만 확정합니다. 페이지 실패/중복/진행 불능은 빈 응답으로 취급하지 않습니다.
- 무체결로 확인한 구간만 직전 원본 종가로 OHLC를 채우고 거래량/대금0·source=synthetic으로 저장합니다. 과거 초기 수집과 실시간 종료/재연결 복구에 같은 함수를 사용합니다.
- 이전 종가가 없으면 임의 가격을 만들지 않습니다. 최초 원본 이전 구간은 비워두고 coverage_start를 표시하며 데이터가 아직 없으면 no_previous_close 상태입니다.
- WS 연결 중단은 무체결 증거가 아닙니다. 마지막 REST 완료 경계부터 다시 조회하고 오류 때 경계를 진행하지 않습니다. REST와 이미 받은 원본 체결이 충돌하면 재확인을 기다립니다.
- 같은 캔들은 기본키로 upsert합니다. WS에서는 이전 timestamp 갱신을 거절하고 REST 확정 행은 WS가 덮어쓰지 않습니다. REST/WS timestamp를 같은 순번으로 비교하지 않으며 거래량/대금/가격 범위로 REST 지연을 검사합니다.
- 재확인 시 직전 완료 캔들도 함께 조회하므로 늦게 확인된 원본은 보정 캔들을 대체할 수 있습니다. 이미 알고 있는 실제 체결을 보정 캔들로 낮추지는 않습니다.
- 확정은 구간 종료와 REST 확인의 의미이며 거래소의 사후 정정까지 불변이라는 보장은 아닙니다. 향후 신호 엔진은 시계열/캔들/방향별 별도 중복 방지가 필요합니다.

## 저장과 조회

Alembic0001이 markets, market_candles, market_streams를 서비스 기본 public 스키마에 생성합니다. 원본/보정 출처·REST 확인 시각·완료 경계·연결/REST 오류를 구분하고 DB 변경과 경계 갱신은 같은 트랜잭션으로 처리합니다. 기존 서비스 DB나 다른 모드 DB에는 접근하지 않습니다.

- GET /market-data/markets: 종목/거래지원 목록 표시·확인 시각·목록의 최신 여부
- GET /market-data/candles/{market}/{frame}?limit=200: 기본적으로 REST 확인 완료 캔들만 오래된 순으로 반환
- confirmed_only=false: 확인 전 WS 원본도 포함

응답은 source(rest/ws/synthetic), is_synthetic, is_final, rest_checked_at, coverage_start, confirmed_through, is_current를 제공합니다. ws_connected_last_report는 마지막 연결 보고이며 현재 연결 상태의 영구 보장이 아닙니다. 오류/수집 중단 후에는 확인 경계와 조회 시각을 함께 봅니다. 필요한 지표 기간의 데이터 개수/coverage_start도 확인해야 하며 is_current만으로 지표 준비 완료를 판단하지 않습니다. 응답은 no-store입니다.

purpose=indicators_only이며 특히 보정 캔들을 실제 체결/주문 가능 가격으로 사용하지 않습니다. Trading의 현재가·호가 수집이나 거래소 실행 경계와 공유하지 않습니다. 미확정 가격/빈 데이터를 정상 가격으로 반환하지 않습니다.

## 검증

Python3.12에서 서비스 개발 환경을 준비합니다.

    python3.12 -m venv .venv
    .venv/bin/python -m pip install -e '.[dev]'
    .venv/bin/python -m pytest -q tests/test_candle_policy.py tests/test_market_rest.py tests/test_market_worker.py

실제 PostgreSQL 경계/마이그레이션/API 검증은 localhost의 postgres 또는 tradeflow_migration_test DB URL을 TRADEFLOW_TEST_MIGRATION_DATABASE_URL에 명시하고 tests/test_market_storage.py를 실행합니다. 고유 임시 스키마만 만들고 제거하며 서비스 public/PVC를 초기화하지 않습니다. CI도 일회용 PostgreSQL로 같은 테스트를 수행합니다. 로컬 두 종목의 실제 공개 REST/WS 수집을 별도로 확인하고 대규모 운영 스트레스/장애 검증은 하지 않습니다.

공식 계약: https://docs.upbit.com/kr/reference/websocket-candle , https://docs.upbit.com/kr/reference/list-candles-minutes , https://docs.upbit.com/kr/reference/list-candles-days , https://docs.upbit.com/kr/reference/list-candles-weeks

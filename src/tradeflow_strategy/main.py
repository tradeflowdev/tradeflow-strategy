"""Strategy 서비스의 HTTP API 진입점입니다."""

from fastapi import FastAPI
from tradeflow_strategy.market_data.routes import router as market_router
from tradeflow_strategy.signals.routes import router as signal_router


# Uvicorn이 불러와 실행할 앱입니다. 제목과 버전은 API 문서에도 표시됩니다.
app = FastAPI(
    title="TradeFlow Strategy API",
    version="0.1.0",
)


# API는 조회만 제공하고 별도 Worker를 자동 실행하지 않습니다.
app.include_router(market_router)
app.include_router(signal_router)


# HTTP 요청을 처리할 수 있는지 확인하는 생존 상태 검사입니다.
# 외부 시스템 장애로 앱을 불필요하게 재시작하지 않도록 DB는 검사하지 않습니다.
@app.get("/health/live", tags=["health"], summary="서비스 생존 상태 확인")
async def health_live() -> dict[str, str]:
    return {"status": "ok"}

@app.middleware("http")
async def market_cache_policy(request, call_next):
    # 수집/확인 상태가 오래된 캐시에서 최신으로 표시되지 않게 합니다.
    response = await call_next(request)
    if request.url.path.startswith(("/market-data", "/signals")):
        response.headers["Cache-Control"] = "no-store"
    return response

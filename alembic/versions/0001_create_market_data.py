"""공개 종목·캔들과 REST 확인 경계를 생성합니다.

Revision ID: 0001
Revises:
Create Date: 2026-12-17 01:58:29.069152
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa



# 현재 변경 이력과 직전 이력을 연결해 마이그레이션 적용 순서를 정합니다.
revision: str = '0001'
down_revision: str | Sequence[str] | None = None

# 분기 이름과 추가 의존 이력은 필요한 경우 Alembic이 채웁니다.
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """이 버전의 DB 구조 변경을 적용합니다."""
    # 원본/보정 출처와 확인 상태는 앱 데이터와 함께 운영에서도 사용합니다.
    op.create_table('market_candles',
    sa.Column('market', sa.String(length=24), nullable=False),
    sa.Column('frame', sa.String(length=4), nullable=False),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('opening', sa.Numeric(precision=38, scale=18), nullable=False),
    sa.Column('high', sa.Numeric(precision=38, scale=18), nullable=False),
    sa.Column('low', sa.Numeric(precision=38, scale=18), nullable=False),
    sa.Column('closing', sa.Numeric(precision=38, scale=18), nullable=False),
    sa.Column('volume', sa.Numeric(precision=38, scale=18), nullable=False),
    sa.Column('value', sa.Numeric(precision=38, scale=18), nullable=False),
    sa.Column('source', sa.String(length=12), nullable=False),
    sa.Column('is_final', sa.Boolean(), nullable=False),
    sa.Column('event_ms', sa.BigInteger(), nullable=False),
    sa.Column('rest_checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("(source = 'ws' AND NOT is_final AND rest_checked_at IS NULL) OR (source IN ('rest','synthetic') AND is_final AND rest_checked_at IS NOT NULL)", name=op.f('ck_market_candles_candle_confirmation')),
    sa.CheckConstraint("frame IN ('15m','1h','4h','1d','1w')", name=op.f('ck_market_candles_candle_frame')),
    sa.CheckConstraint("source != 'synthetic' OR (opening = high AND high = low AND low = closing AND volume = 0 AND value = 0)", name=op.f('ck_market_candles_candle_synthetic')),
    sa.CheckConstraint("source IN ('rest','ws','synthetic')", name=op.f('ck_market_candles_candle_source')),
    sa.CheckConstraint('opening > 0 AND closing > 0 AND low > 0 AND high >= opening AND high >= closing AND low <= opening AND low <= closing AND high >= low', name=op.f('ck_market_candles_candle_prices')),
    sa.CheckConstraint('volume >= 0 AND value >= 0 AND event_ms >= 0', name=op.f('ck_market_candles_candle_amounts')),
    sa.PrimaryKeyConstraint('market', 'frame', 'opened_at', name=op.f('pk_market_candles'))
    )
    op.create_table('market_streams',
    sa.Column('market', sa.String(length=24), nullable=False),
    sa.Column('frame', sa.String(length=4), nullable=False),
    sa.Column('confirmed_through', sa.DateTime(timezone=True), nullable=True),
    sa.Column('coverage_start', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_rest_ok', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_ws_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_error', sa.String(length=32), nullable=True),
    sa.Column('ws_connected', sa.Boolean(), nullable=True),
    sa.Column('last_ws_error', sa.String(length=32), nullable=True),
    sa.PrimaryKeyConstraint('market', 'frame', name=op.f('pk_market_streams'))
    )
    op.create_table('markets',
    sa.Column('code', sa.String(length=24), nullable=False),
    sa.Column('korean_name', sa.String(length=128), nullable=False),
    sa.Column('english_name', sa.String(length=128), nullable=False),
    sa.Column('listed', sa.Boolean(), nullable=False),
    sa.Column('checked_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('code', name=op.f('pk_markets'))
    )


def downgrade() -> None:
    """이 버전의 DB 구조 변경을 되돌립니다."""
    # 명시적 되돌리기에서만 시장 데이터 테이블을 제거합니다.
    op.drop_table('markets')
    op.drop_table('market_streams')
    op.drop_table('market_candles')

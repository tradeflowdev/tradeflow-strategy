"""필요 과거 구간 확인과 실제 가격 보유 범위를 구분합니다."""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    # 기존 행/가격을 덮어쓰지 않고 다음 REST 보충 때 확인 시작점을 기록합니다.
    op.add_column("market_streams", sa.Column("history_checked_from", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("market_streams", "history_checked_from")

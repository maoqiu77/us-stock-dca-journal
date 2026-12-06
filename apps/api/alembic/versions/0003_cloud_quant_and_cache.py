"""Persistent execution leases and shared public market cache."""
import sqlalchemy as sa
from alembic import context, op

from app.core.db.models import MarketDataCache

revision = "0003_cloud_quant_and_cache"
down_revision = "0002_cloud_byok_tables"
branch_labels = None
depends_on = None


def _columns():
    return (
        sa.Column("estimated_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("actual_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("execution_generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("lease_token", sa.String(64)),
        sa.Column("lease_expires_at", sa.String(64)),
    )


def upgrade():
    bind = op.get_bind()
    offline = context.is_offline_mode()
    MarketDataCache.__table__.create(bind, checkfirst=not offline)
    existing = set() if offline else {col['name'] for col in sa.inspect(bind).get_columns('quant_analysis_runs')}
    for column in _columns():
        if column.name not in existing:
            op.add_column('quant_analysis_runs', column)


def downgrade():
    bind = op.get_bind()
    offline = context.is_offline_mode()
    # SQLite 3.35+ native DROP COLUMN preserves referencing QuantStep rows.
    existing = {col.name for col in _columns()} if offline else {
        col['name'] for col in sa.inspect(bind).get_columns('quant_analysis_runs')
    }
    with op.batch_alter_table('quant_analysis_runs', recreate='never') as batch:
        for column in reversed(_columns()):
            if column.name in existing:
                batch.drop_column(column.name)
    MarketDataCache.__table__.drop(bind, checkfirst=not offline)

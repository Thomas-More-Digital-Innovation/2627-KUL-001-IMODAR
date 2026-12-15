"""record the warehouse version access rules belong to"""

import sqlalchemy as sa
from alembic import op

revision = "0008_access_generation"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "warehouse_generations",
        sa.Column("warehouse", sa.String(length=1024), nullable=False),
        sa.Column("version", sa.String(length=255), nullable=False),
        sa.Column("committed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("warehouse", name=op.f("pk_warehouse_generations")),
    )


def downgrade() -> None:
    op.drop_table("warehouse_generations")

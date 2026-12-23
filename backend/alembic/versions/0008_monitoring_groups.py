"""Municipal monitoring groups and bounded subscription scheduling."""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "monitoring_groups",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("is_municipality", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "name", name="uq_monitoring_group_owner_name"),
    )
    op.create_index("ix_monitoring_groups_user_id", "monitoring_groups", ["user_id"])
    op.create_table(
        "monitoring_group_sources",
        sa.Column("group_id", sa.Integer, sa.ForeignKey("monitoring_groups.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("subscription_id", sa.Integer, sa.ForeignKey("subscriptions.id", ondelete="CASCADE"), primary_key=True),
    )
    op.create_index("ix_monitoring_group_sources_subscription_id", "monitoring_group_sources", ["subscription_id"])
    op.add_column("subscriptions", sa.Column("next_check_at", sa.DateTime(timezone=True)))
    op.add_column("subscriptions", sa.Column("last_error", sa.Text))
    op.create_index("ix_subscriptions_next_check_at", "subscriptions", ["next_check_at"])


def downgrade():
    op.drop_index("ix_subscriptions_next_check_at", "subscriptions")
    op.drop_column("subscriptions", "last_error")
    op.drop_column("subscriptions", "next_check_at")
    op.drop_table("monitoring_group_sources")
    op.drop_table("monitoring_groups")

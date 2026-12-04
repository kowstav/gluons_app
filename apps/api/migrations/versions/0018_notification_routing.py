"""Preserve role routing, confirmed email sends and explicit acknowledgement."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0018_notification_routing"
down_revision = "0017_trial_handoffs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("recipient_role", sa.String(20)))
    for name in ("deliver_after", "escalate_after", "escalated_at", "acknowledged_at"):
        op.add_column("notifications", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column("notifications", sa.Column("acknowledged_by", sa.String(40)))
    op.add_column("notifications", sa.Column("emailed_user_ids", ARRAY(sa.String(40)), server_default="{}", nullable=False))


def downgrade() -> None:
    for name in ("emailed_user_ids", "acknowledged_by", "acknowledged_at", "escalated_at", "escalate_after", "deliver_after", "recipient_role"):
        op.drop_column("notifications", name)

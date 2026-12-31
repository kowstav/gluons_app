"""Signed-in Apple devices that may receive alerts, and which devices an alert already reached.

The version running before this migration ignores the new table and the new column has a safe default.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0025_app_devices"
down_revision = "0024_separate_lockouts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_devices",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.String(40), sa.ForeignKey("identity_sessions.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("push_token", sa.String(200), nullable=False),
        sa.Column("platform", sa.String(10), nullable=False),
        sa.Column("environment", sa.String(12), nullable=False),
        sa.Column("app_version", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_app_devices_user_id", "app_devices", ["user_id"])
    op.create_index("ix_app_devices_push_token", "app_devices", ["push_token"])
    op.execute("ALTER TABLE app_devices ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE app_devices FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY own_device ON app_devices FOR ALL TO gluons_app
        USING (user_id = current_setting('app.user_id', true))
        WITH CHECK (user_id = current_setting('app.user_id', true))""")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app_devices TO gluons_app")
    # The worker reads devices to deliver, and removes the ones Apple says are gone. It never adds one.
    op.execute("CREATE POLICY system_read ON app_devices FOR SELECT TO gluons_system USING (true)")
    op.execute("CREATE POLICY system_remove ON app_devices FOR DELETE TO gluons_system USING (true)")
    op.execute("REVOKE ALL ON app_devices FROM gluons_system")
    op.execute("GRANT SELECT, DELETE ON app_devices TO gluons_system")
    op.add_column("notifications", sa.Column("pushed_device_ids", ARRAY(sa.String(40)), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("notifications", "pushed_device_ids")
    op.drop_table("app_devices")

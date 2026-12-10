"""Per-business provider webhook endpoints and verified provider events.

Both tables are tenant data under forced RLS for `gluons_app`. The system role may only read
them: endpoint rows to route an incoming delivery to its business before verification, and event
rows to find businesses with events past retention. It never writes them.

Revision ID: 0023_provider_webhooks
Revises: 0022_discovery_sessions
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0023_provider_webhooks"
down_revision = "0022_discovery_sessions"
branch_labels = None
depends_on = None
TABLES = ("provider_webhook_endpoints", "provider_webhook_events")


def _json(default: str = "{}") -> sa.TextClause:
    return sa.text(f"'{default}'::jsonb")


def _now() -> sa.TextClause:
    return sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "provider_webhook_endpoints",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.String(40), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("connection_id", sa.String(40), sa.ForeignKey("connections.id"), nullable=False),
        sa.Column("environment", sa.String(20), nullable=False),
        sa.Column("secret_ref", sa.String(40)),
        sa.Column("secret_source", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("created_by", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.Column("last_event_at", sa.DateTime(timezone=True)),
        sa.Column("last_failure_at", sa.DateTime(timezone=True)),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_index("ix_provider_webhook_endpoints_tenant_id", "provider_webhook_endpoints", ["tenant_id"])
    op.create_index("ix_provider_webhook_endpoints_connection_id", "provider_webhook_endpoints", ["connection_id"])
    op.create_table(
        "provider_webhook_events",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.String(40), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("endpoint_id", sa.String(40), sa.ForeignKey("provider_webhook_endpoints.id"), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("connection_id", sa.String(40), nullable=False),
        sa.Column("environment", sa.String(20), nullable=False),
        sa.Column("external_event_id", sa.String(300), nullable=False),
        sa.Column("event_type", sa.String(120), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("signature_scheme", sa.String(40), nullable=False),
        sa.Column("payload", JSONB()),
        sa.Column("summary", JSONB(), nullable=False, server_default=_json()),
        sa.Column("status", sa.String(30), nullable=False, server_default="received"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(200)),
        sa.Column("dispatched", JSONB(), nullable=False, server_default=_json("[]")),
        sa.Column("readback", JSONB(), nullable=False, server_default=_json()),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("tenant_id", "provider", "external_event_id", name="uq_provider_webhook_event"),
    )
    op.create_index("ix_provider_webhook_events_tenant_id", "provider_webhook_events", ["tenant_id"])
    op.create_index("ix_provider_webhook_events_endpoint_id", "provider_webhook_events", ["endpoint_id"])
    op.create_index("ix_provider_webhook_events_status", "provider_webhook_events", ["tenant_id", "status"])
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""CREATE POLICY tenant_isolation ON {table}
            USING (tenant_id = current_setting('app.tenant_id', true))
            WITH CHECK (tenant_id = current_setting('app.tenant_id', true))""")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO gluons_app")
        op.execute(f"CREATE POLICY system_read ON {table} FOR SELECT TO gluons_system USING (true)")
        op.execute(f"GRANT SELECT ON {table} TO gluons_system")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP POLICY IF EXISTS system_read ON {table}")
    op.drop_table("provider_webhook_events")
    op.drop_table("provider_webhook_endpoints")

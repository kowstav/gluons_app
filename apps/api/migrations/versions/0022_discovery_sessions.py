"""Server-held business discovery sessions and archetype links on launch plans.

The new table gets the same forced tenant isolation as the initial tables. Only the
application role is granted access: nothing in the worker reads discovery sessions.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0022_discovery_sessions"
down_revision = "0021_alert_routing"
branch_labels = None
depends_on = None


def _json(default: str = "{}") -> sa.TextClause:
    return sa.text(f"'{default}'::jsonb")


def upgrade() -> None:
    op.create_table(
        "discovery_sessions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.String(40), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("principal_id", sa.String(40), nullable=False),
        sa.Column("created_via", sa.String(20), nullable=False, server_default="web"),
        sa.Column("stage", sa.String(30), nullable=False, server_default="discovery"),
        sa.Column("chain_id", sa.String(64), nullable=False),
        sa.Column("chain_version", sa.String(20), nullable=False),
        sa.Column("archetype_id", sa.String(64)),
        sa.Column("current_question_id", sa.String(64)),
        sa.Column("answers_json", JSONB(), nullable=False, server_default=_json("[]")),
        sa.Column("warnings_acknowledged_json", JSONB(), nullable=False, server_default=_json("[]")),
        sa.Column("recommended_archetypes_json", JSONB(), nullable=False, server_default=_json()),
        sa.Column("status", sa.String(30), nullable=False, server_default="in_progress"),
        sa.Column("launch_plan_id", sa.String(40)),
        sa.Column("materialization", JSONB(), nullable=False, server_default=_json()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_index("ix_discovery_sessions_tenant_id", "discovery_sessions", ["tenant_id"])
    op.create_index("ix_discovery_sessions_owner_status", "discovery_sessions", ["tenant_id", "principal_id", "status"])
    op.execute("ALTER TABLE discovery_sessions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE discovery_sessions FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY tenant_isolation ON discovery_sessions
        USING (tenant_id = current_setting('app.tenant_id', true))
        WITH CHECK (tenant_id = current_setting('app.tenant_id', true))""")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON discovery_sessions TO gluons_app")

    op.add_column("launch_plans", sa.Column("archetype_id", sa.String(64)))
    op.add_column("launch_plans", sa.Column("discovery_session_id", sa.String(40)))
    op.create_index("ix_launch_plans_discovery_session_id", "launch_plans", ["discovery_session_id"])


def downgrade() -> None:
    op.drop_index("ix_launch_plans_discovery_session_id", table_name="launch_plans")
    op.drop_column("launch_plans", "discovery_session_id")
    op.drop_column("launch_plans", "archetype_id")
    op.drop_table("discovery_sessions")

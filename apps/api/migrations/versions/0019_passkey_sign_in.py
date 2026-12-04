"""Add browser-bound passkey sign-in and the authentication proof for recovery."""
import sqlalchemy as sa
from alembic import op

revision = "0019_passkey_sign_in"
down_revision = "0018_notification_routing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("identity_sessions", sa.Column("authentication_method", sa.String(20), server_default="legacy", nullable=False))
    op.create_table(
        "passkey_sign_in_challenges",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("browser_hash", sa.String(64), nullable=False),
        sa.Column("challenge", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_passkey_sign_in_challenges_expires_at", "passkey_sign_in_challenges", ["expires_at"])
    op.execute("ALTER TABLE passkey_sign_in_challenges ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE passkey_sign_in_challenges FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY passkey_sign_in_challenge_access ON passkey_sign_in_challenges FOR ALL TO gluons_app
        USING ((id = current_setting('app.passkey_sign_in_challenge', true) AND
                browser_hash = current_setting('app.passkey_sign_in_browser', true)) OR
               (current_setting('app.passkey_sign_in_cleanup', true) = '1' AND expires_at <= now()))
        WITH CHECK (id = current_setting('app.passkey_sign_in_challenge', true) AND
                    browser_hash = current_setting('app.passkey_sign_in_browser', true))""")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON passkey_sign_in_challenges TO gluons_app")
    op.execute("GRANT DELETE ON owner_passkeys TO gluons_app")


def downgrade() -> None:
    op.execute("REVOKE DELETE ON owner_passkeys FROM gluons_app")
    op.drop_table("passkey_sign_in_challenges")
    op.drop_column("identity_sessions", "authentication_method")

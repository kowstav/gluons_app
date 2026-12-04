"""Record the last accepted authenticator time step."""
import sqlalchemy as sa
from alembic import op

revision = "0020_mfa_single_use"
down_revision = "0019_passkey_sign_in"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("mfa_last_step", sa.BigInteger()))


def downgrade() -> None:
    op.drop_column("users", "mfa_last_step")

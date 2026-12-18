"""Store platform settings and assign configuration administrators."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users", sa.Column("is_admin", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.execute("UPDATE users SET is_admin = TRUE WHERE (SELECT COUNT(*) FROM users) = 1")
    config = op.create_table(
        "runtime_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
    )
    op.bulk_insert(config, [{"id": 1, "revision": 0}])


def downgrade():
    op.drop_table("runtime_config")
    op.drop_column("users", "is_admin")

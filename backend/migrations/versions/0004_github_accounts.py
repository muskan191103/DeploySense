"""Add account-scoped GitHub OAuth connections."""
from alembic import op
import sqlalchemy as sa

revision = "0004_github_accounts"
down_revision = "0003_sample_data_naming"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "github_accounts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("github_id", sa.Integer(), nullable=False),
        sa.Column("login", sa.String(255), nullable=False),
        sa.Column("avatar_url", sa.String(500), nullable=True),
        sa.Column("encrypted_access_token", sa.Text(), nullable=False),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("github_id", name="uq_github_accounts_github_id"),
    )
    op.create_index("ix_github_accounts_github_id", "github_accounts", ["github_id"])
    op.create_index("ix_github_accounts_login", "github_accounts", ["login"])
    metadata = sa.MetaData()
    old_repositories = sa.Table(
        "repositories", metadata,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), nullable=False),
    )
    with op.batch_alter_table("repositories", recreate="always", copy_from=old_repositories) as batch_op:
        batch_op.add_column(sa.Column("account_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_repositories_account_id", "github_accounts", ["account_id"], ["id"], ondelete="CASCADE")
        batch_op.create_unique_constraint("uq_repositories_account_full_name", ["account_id", "full_name"])
    op.create_index("ix_repositories_full_name", "repositories", ["full_name"], unique=False)
    op.create_index("ix_repositories_account_id", "repositories", ["account_id"])


def downgrade():
    op.drop_index("ix_repositories_account_id", table_name="repositories")
    op.drop_index("ix_repositories_full_name", table_name="repositories")
    with op.batch_alter_table("repositories", recreate="always") as batch_op:
        batch_op.drop_constraint("fk_repositories_account_id", type_="foreignkey")
        batch_op.drop_constraint("uq_repositories_account_full_name", type_="unique")
        batch_op.drop_column("account_id")
        batch_op.create_unique_constraint("uq_repositories_full_name_legacy", ["full_name"])
    op.drop_index("ix_github_accounts_login", table_name="github_accounts")
    op.drop_index("ix_github_accounts_github_id", table_name="github_accounts")
    op.drop_table("github_accounts")

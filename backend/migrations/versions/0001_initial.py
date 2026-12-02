"""Initial DeploySense schema."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("repositories", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("full_name", sa.String(255), nullable=False), sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()), sa.UniqueConstraint("full_name"))
    op.create_index("ix_repositories_full_name", "repositories", ["full_name"], unique=True)
    op.create_table("workflow_runs", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("repository_id", sa.Integer(), sa.ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False), sa.Column("github_id", sa.String(80), nullable=False), sa.Column("workflow_name", sa.String(255), nullable=False), sa.Column("branch", sa.String(255), nullable=False, server_default="main"), sa.Column("commit_sha", sa.String(64)), sa.Column("status", sa.String(40), nullable=False, server_default="completed"), sa.Column("conclusion", sa.String(40)), sa.Column("started_at", sa.DateTime(timezone=True), nullable=False), sa.Column("duration_seconds", sa.Integer(), nullable=False, server_default="0"), sa.Column("html_url", sa.String(500)), sa.Column("log_text", sa.Text(), nullable=False, server_default=""), sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()), sa.UniqueConstraint("repository_id", "github_id"))
    op.create_index("ix_workflow_runs_repository_id", "workflow_runs", ["repository_id"])
    op.create_index("ix_workflow_runs_github_id", "workflow_runs", ["github_id"])
    op.create_table("analyses", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("run_id", sa.Integer(), sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, unique=True), sa.Column("category", sa.String(80), nullable=False), sa.Column("confidence", sa.Float(), nullable=False), sa.Column("summary", sa.Text(), nullable=False), sa.Column("payload", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False))
    op.create_index("ix_analyses_category", "analyses", ["category"])
    op.create_table("evaluations", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("run_id", sa.Integer(), sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False), sa.Column("expected_category", sa.String(80), nullable=False), sa.Column("predicted_category", sa.String(80), nullable=False), sa.Column("summary_score", sa.Integer()), sa.Column("evidence_score", sa.Integer()), sa.Column("manual_seconds", sa.Integer()), sa.Column("assisted_seconds", sa.Integer()), sa.Column("synthetic", sa.Boolean(), nullable=False, server_default=sa.true()), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_evaluations_run_id", "evaluations", ["run_id"])

def downgrade():
    op.drop_table("evaluations")
    op.drop_table("analyses")
    op.drop_table("workflow_runs")
    op.drop_table("repositories")

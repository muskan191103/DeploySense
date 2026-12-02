"""Rename synthetic sample markers and identifiers."""
from alembic import op
import sqlalchemy as sa


revision = "0003_sample_data_naming"
down_revision = "0002_evaluator_feedback"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("repositories", "is_demo", new_column_name="is_synthetic", existing_type=sa.Boolean(), existing_nullable=False)
    op.alter_column("workflow_runs", "is_demo", new_column_name="is_synthetic", existing_type=sa.Boolean(), existing_nullable=False)

    connection = op.get_bind()
    connection.execute(sa.text("UPDATE workflow_runs SET github_id = 'sample-' || substr(github_id, 6) WHERE github_id LIKE 'demo-%'"))
    connection.execute(sa.text("UPDATE workflow_runs SET commit_sha = replace(commit_sha, 'demosha', 'samplesha') WHERE commit_sha LIKE 'demosha%'"))

    analyses = sa.Table("analyses", sa.MetaData(), autoload_with=connection)
    for row in connection.execute(sa.select(analyses.c.id, analyses.c.payload)).mappings():
        payload = row["payload"]
        if isinstance(payload, dict) and "demo" in str(payload.get("analysis_source", "")).lower():
            payload = dict(payload)
            payload["analysis_source"] = "synthetic sample fixture"
            connection.execute(sa.update(analyses).where(analyses.c.id == row["id"]).values(payload=payload))


def downgrade():
    connection = op.get_bind()
    connection.execute(sa.text("UPDATE workflow_runs SET github_id = 'demo-' || substr(github_id, 8) WHERE github_id LIKE 'sample-%'"))
    connection.execute(sa.text("UPDATE workflow_runs SET commit_sha = replace(commit_sha, 'samplesha', 'demosha') WHERE commit_sha LIKE 'samplesha%'"))

    analyses = sa.Table("analyses", sa.MetaData(), autoload_with=connection)
    for row in connection.execute(sa.select(analyses.c.id, analyses.c.payload)).mappings():
        payload = row["payload"]
        if isinstance(payload, dict) and payload.get("analysis_source") == "synthetic sample fixture":
            payload = dict(payload)
            payload["analysis_source"] = "synthetic demo fixture"
            connection.execute(sa.update(analyses).where(analyses.c.id == row["id"]).values(payload=payload))

    op.alter_column("workflow_runs", "is_synthetic", new_column_name="is_demo", existing_type=sa.Boolean(), existing_nullable=False)
    op.alter_column("repositories", "is_synthetic", new_column_name="is_demo", existing_type=sa.Boolean(), existing_nullable=False)

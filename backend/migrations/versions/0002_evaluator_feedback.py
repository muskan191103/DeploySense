"""Add human feedback dimensions to evaluations."""
from alembic import op
import sqlalchemy as sa

revision = "0002_evaluator_feedback"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("evaluations", sa.Column("clarity_score", sa.Integer(), nullable=True))
    op.add_column("evaluations", sa.Column("usefulness_score", sa.Integer(), nullable=True))
    op.add_column("evaluations", sa.Column("correctness_score", sa.Integer(), nullable=True))

def downgrade():
    op.drop_column("evaluations", "correctness_score")
    op.drop_column("evaluations", "usefulness_score")
    op.drop_column("evaluations", "clarity_score")

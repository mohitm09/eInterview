"""Score role matches from full resume embeddings.

Revision ID: 20261220_0004
Revises: 20261220_0003
Create Date: 2026-12-20
"""

from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa


revision: str = "20261220_0004"
down_revision: Union[str, None] = "20261220_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "candidate_assignments",
        sa.Column("resume_embedding", Vector(384), nullable=True),
    )
    op.execute("UPDATE candidate_assignments SET resume_score = NULL")


def downgrade() -> None:
    op.drop_column("candidate_assignments", "resume_embedding")

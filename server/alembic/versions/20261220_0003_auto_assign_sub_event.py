"""Persist automatic resume-based sub-event assignment.

Revision ID: 20261220_0003
Revises: 20261220_0002
Create Date: 2026-12-20
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261220_0003"
down_revision: Union[str, None] = "20261220_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "candidate_assignments",
        sa.Column(
            "auto_assign_sub_event",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("candidate_assignments", "auto_assign_sub_event")

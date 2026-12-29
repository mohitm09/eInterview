"""Add organization approval status for self-registration.

Revision ID: 20261229_0010
Revises: 20261227_0009
Create Date: 2026-12-29
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261229_0010"
down_revision: Union[str, None] = "20261227_0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "approval_status",
            sa.String(length=32),
            server_default="approved",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("organizations", "approval_status")

"""Track when interview questions are presented to candidates."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "20261221_0006"
down_revision: Union[str, None] = "20261220_0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "questions",
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("questions", "asked_at")

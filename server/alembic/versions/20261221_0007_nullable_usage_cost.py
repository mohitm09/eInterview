"""Allow unavailable provider cost to remain unknown."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "20261221_0007"
down_revision: Union[str, None] = "20261221_0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "llm_usage",
        "cost",
        existing_type=sa.Float(),
        server_default=None,
        nullable=True,
    )


def downgrade() -> None:
    op.execute("UPDATE llm_usage SET cost = 0 WHERE cost IS NULL")
    op.alter_column(
        "llm_usage",
        "cost",
        existing_type=sa.Float(),
        server_default="0",
        nullable=False,
    )

"""Mark scored candidates as shortlisted or not shortlisted."""

from typing import Sequence, Union

from alembic import op


revision: str = "20261220_0005"
down_revision: Union[str, None] = "20261220_0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE candidate_assignments
        SET status = CASE
            WHEN resume_score >= 60 AND sub_event_id IS NOT NULL THEN 'shortlisted'
            ELSE 'not_shortlisted'
        END
        WHERE resume_score IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE candidate_assignments
        SET status = 'resume_processed'
        WHERE status IN ('shortlisted', 'not_shortlisted')
        """
    )

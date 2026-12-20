"""Share candidate profiles across event assignments.

Revision ID: 20261220_0002
Revises: 20261208_0001
Create Date: 2026-12-20
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261220_0002"
down_revision: Union[str, None] = "20261208_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.rename_table("candidates", "candidate_assignments")
    op.execute(
        "ALTER TABLE candidate_assignments RENAME CONSTRAINT "
        "candidates_pkey TO candidate_assignments_pkey"
    )
    op.execute(
        "ALTER TABLE candidate_assignments RENAME CONSTRAINT "
        "candidates_interview_id_key TO candidate_assignments_interview_id_key"
    )

    op.create_table(
        "candidates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("phone", sa.String(length=50)),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("org_id", "email", name="uq_candidates_org_email"),
    )
    op.add_column(
        "candidate_assignments",
        sa.Column("candidate_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_candidate_assignments_candidate_id_candidates",
        "candidate_assignments",
        "candidates",
        ["candidate_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.execute(
        """
        INSERT INTO candidates (org_id, name, email, phone, password_hash, created_at)
        SELECT DISTINCT ON (e.org_id, lower(c.email))
            e.org_id, c.name, lower(c.email), c.phone, c.password_hash, c.created_at
        FROM candidate_assignments AS c
        JOIN events AS e ON e.id = c.event_id
        ORDER BY e.org_id, lower(c.email), c.id
        """
    )
    op.execute(
        """
        UPDATE candidate_assignments AS assignment
        SET candidate_id = candidate.id
        FROM events AS event, candidates AS candidate
        WHERE event.id = assignment.event_id
          AND candidate.org_id = event.org_id
          AND candidate.email = lower(assignment.email)
        """
    )

    op.execute(
        """
        WITH ranked AS (
            SELECT
                id,
                first_value(id) OVER (
                    PARTITION BY event_id, candidate_id
                    ORDER BY (resume_path IS NOT NULL) DESC, id
                ) AS keeper_id
            FROM candidate_assignments
        )
        UPDATE interviews AS interview
        SET candidate_id = ranked.keeper_id
        FROM ranked
        WHERE interview.candidate_id = ranked.id
          AND ranked.id <> ranked.keeper_id
        """
    )
    op.execute(
        """
        WITH ranked AS (
            SELECT
                id,
                first_value(id) OVER (
                    PARTITION BY event_id, candidate_id
                    ORDER BY (resume_path IS NOT NULL) DESC, id
                ) AS keeper_id
            FROM candidate_assignments
        )
        DELETE FROM candidate_assignments AS assignment
        USING ranked
        WHERE assignment.id = ranked.id
          AND ranked.id <> ranked.keeper_id
        """
    )

    op.alter_column("candidate_assignments", "candidate_id", nullable=False)
    op.create_unique_constraint(
        "uq_candidate_assignments_event_candidate",
        "candidate_assignments",
        ["event_id", "candidate_id"],
    )
    op.drop_column("candidate_assignments", "name")
    op.drop_column("candidate_assignments", "email")
    op.drop_column("candidate_assignments", "phone")
    op.drop_column("candidate_assignments", "password_hash")

    op.drop_constraint("interviews_candidate_id_fkey", "interviews", type_="foreignkey")
    op.alter_column(
        "interviews",
        "candidate_id",
        new_column_name="candidate_assignment_id",
    )
    op.create_foreign_key(
        "fk_interviews_candidate_assignment_id",
        "interviews",
        "candidate_assignments",
        ["candidate_assignment_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_candidate_assignments_event_candidate",
        "candidate_assignments",
        type_="unique",
    )
    op.drop_constraint(
        "fk_interviews_candidate_assignment_id",
        "interviews",
        type_="foreignkey",
    )
    op.alter_column(
        "interviews",
        "candidate_assignment_id",
        new_column_name="candidate_id",
    )
    op.create_foreign_key(
        "interviews_candidate_id_fkey",
        "interviews",
        "candidate_assignments",
        ["candidate_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.add_column("candidate_assignments", sa.Column("name", sa.String(length=200)))
    op.add_column("candidate_assignments", sa.Column("email", sa.String(length=320)))
    op.add_column("candidate_assignments", sa.Column("phone", sa.String(length=50)))
    op.add_column(
        "candidate_assignments",
        sa.Column("password_hash", sa.String(length=255)),
    )
    op.execute(
        """
        UPDATE candidate_assignments AS assignment
        SET name = candidate.name,
            email = candidate.email,
            phone = candidate.phone,
            password_hash = candidate.password_hash
        FROM candidates AS candidate
        WHERE candidate.id = assignment.candidate_id
        """
    )
    op.alter_column("candidate_assignments", "name", nullable=False)
    op.alter_column("candidate_assignments", "email", nullable=False)
    op.alter_column("candidate_assignments", "password_hash", nullable=False)
    op.drop_constraint(
        "fk_candidate_assignments_candidate_id_candidates",
        "candidate_assignments",
        type_="foreignkey",
    )
    op.drop_column("candidate_assignments", "candidate_id")

    op.rename_table("candidates", "candidate_profiles_rollback")
    op.rename_table("candidate_assignments", "candidates")
    op.drop_table("candidate_profiles_rollback")

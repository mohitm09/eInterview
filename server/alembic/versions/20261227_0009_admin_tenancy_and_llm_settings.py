"""Make admins single-tenant and store per-organization LLM settings.

Revision ID: 20261227_0009
Revises: 20261221_0008
Create Date: 2026-12-27

This migration intentionally removes all existing tenant data. It keeps the
admin@einterview.com account, if present, as the super admin.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261227_0009"
down_revision: Union[str, None] = "20261221_0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("llm_model", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "organizations",
        sa.Column("llm_api_key_encrypted", sa.Text(), nullable=True),
    )
    op.add_column(
        "admins",
        sa.Column(
            "is_super_admin",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )

    connection = op.get_bind()
    connection.execute(
        sa.text(
            """
            DO $$
            DECLARE
                root_id integer;
                root_org_id integer;
            BEGIN
                SELECT id, org_id
                INTO root_id, root_org_id
                FROM admins
                WHERE lower(email) = 'admin@einterview.com';

                IF root_id IS NULL THEN
                    DELETE FROM organizations;
                ELSE
                    DELETE FROM organizations WHERE id <> root_org_id;
                    DELETE FROM events WHERE org_id = root_org_id;
                    DELETE FROM candidates WHERE org_id = root_org_id;
                    DELETE FROM admins WHERE id <> root_id;
                    UPDATE organizations
                    SET name = 'System Administration',
                        llm_model = NULL,
                        llm_api_key_encrypted = NULL
                    WHERE id = root_org_id;
                    UPDATE admins
                    SET is_super_admin = true
                    WHERE id = root_id;
                END IF;
            END $$;
            """
        )
    )
    op.create_unique_constraint("uq_admins_org_id", "admins", ["org_id"])


def downgrade() -> None:
    op.drop_constraint("uq_admins_org_id", "admins", type_="unique")
    op.drop_column("admins", "is_super_admin")
    op.drop_column("organizations", "llm_api_key_encrypted")
    op.drop_column("organizations", "llm_model")

"""outreach templates: messages the team wrote once and sends to many people

A template keeps the team's own words with placeholders ({name}, {city}, {about}…)
that are filled in for each lead. Templates are shared by the workspace, so the
table has no owner column yet. A sent message remembers the template it came
from, as a plain id: deleting a template leaves the record of what was sent.

Additive: a new table and a nullable column.

Revision ID: 0010
Revises: 0009
Created: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "outreach_templates",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("invite_note", sa.Text(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("outreach_messages", sa.Column("template_id", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("outreach_messages", "template_id")
    op.drop_table("outreach_templates")

"""outreach messages: what the user sent each lead, from their own account

The app drafts the message and opens the conversation; the user sends it from
their own Instagram, Facebook or LinkedIn and confirms. This table is the record
of that confirmation — the words as sent, the channel and the address — so the
lead page can show the history and a second message to the same person is seen
coming.

Additive: a new table, nothing existing changes.

Revision ID: 0008
Revises: 0007
Created: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "outreach_messages",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "lead_id",
            sa.String(length=160),
            sa.ForeignKey("leads.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("tone", sa.String(length=32), nullable=False),
        sa.Column("language", sa.String(length=40), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("recipient", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_outreach_messages_lead_id", "outreach_messages", ["lead_id"])


def downgrade() -> None:
    op.drop_index("ix_outreach_messages_lead_id", table_name="outreach_messages")
    op.drop_table("outreach_messages")

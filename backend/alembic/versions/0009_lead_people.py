"""leads: the person behind a lead, across searches

One search merges the leads of one person (spec §45), but nothing connected the
searches: five searches that found the same Instagram profile stored five leads
and the Leads screen listed all five. `person_id` is shared by every lead of one
person; `profile_keys` holds what the person is recognised by (profile addresses,
handles, email, website), with a GIN index so a new lead finds its matches in one
lookup.

Additive: existing leads keep `person_id` null until the API links them on start
(`LeadService.link_people`), and a null person is the lead's own.

Revision ID: 0009
Revises: 0008
Created: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("leads", sa.Column("person_id", sa.String(length=160), nullable=True))
    op.add_column(
        "leads",
        sa.Column(
            "profile_keys",
            postgresql.ARRAY(sa.String()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.create_index("ix_leads_person_id", "leads", ["person_id"])
    op.create_index("ix_leads_profile_keys", "leads", ["profile_keys"], postgresql_using="gin")


def downgrade() -> None:
    op.drop_index("ix_leads_profile_keys", table_name="leads")
    op.drop_index("ix_leads_person_id", table_name="leads")
    op.drop_column("leads", "profile_keys")
    op.drop_column("leads", "person_id")

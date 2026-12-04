"""accounts, identities, private templates, spending ledger and job heartbeats

Prepares the service for more than one account (the AI assistant integration):

* `users.workspace_id` and `searches.workspace_id` — every account lives in a
  workspace; existing rows belong to the development workspace `ws_local`.
* `user_identities` — maps (provider, workspace, subject) to an account. Accounts
  are never matched by email.
* `outreach_templates.user_id` — templates become private to their author.
  Existing templates go to the oldest account (the development owner); if there
  are templates and no account yet, that owner is created as `user_demo`.
* `searches.idempotency_key` — a retried start finds the search it already made.
* `spend_entries` — money reserved and spent, for the spending caps.
* `jobs.instance_id`, `jobs.heartbeat_at` — so a job whose process died is
  recognised instead of being re-run.

Revision ID: 0011
Revises: 0010
Created: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ------------------------------------------------------------ workspaces
    op.add_column(
        "users",
        sa.Column(
            "workspace_id",
            sa.String(length=128),
            nullable=False,
            server_default=sa.text("'ws_local'"),
        ),
    )
    op.create_index("ix_users_workspace_id", "users", ["workspace_id"])
    op.add_column(
        "searches",
        sa.Column(
            "workspace_id",
            sa.String(length=128),
            nullable=False,
            server_default=sa.text("'ws_local'"),
        ),
    )
    op.create_index("ix_searches_workspace_id", "searches", ["workspace_id"])
    op.add_column("searches", sa.Column("idempotency_key", sa.String(length=128), nullable=True))
    op.create_index(
        "ux_searches_user_idempotency",
        "searches",
        ["user_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    # ------------------------------------------------------------ identities
    op.create_table(
        "user_identities",
        sa.Column("provider", sa.String(length=200), primary_key=True),
        sa.Column("workspace_id", sa.String(length=128), primary_key=True),
        sa.Column("subject", sa.String(length=200), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(length=64),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"])

    # ------------------------------------------------------ private templates
    op.add_column("outreach_templates", sa.Column("user_id", sa.String(length=64), nullable=True))
    op.execute(
        """
        INSERT INTO users (id) SELECT 'user_demo'
        WHERE EXISTS (SELECT 1 FROM outreach_templates)
          AND NOT EXISTS (SELECT 1 FROM users)
        """
    )
    op.execute(
        """
        UPDATE outreach_templates
        SET user_id = (SELECT id FROM users ORDER BY created_at, id LIMIT 1)
        WHERE user_id IS NULL
        """
    )
    op.alter_column("outreach_templates", "user_id", nullable=False)
    op.create_foreign_key(
        "outreach_templates_user_id_fkey",
        "outreach_templates",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_outreach_templates_user_id", "outreach_templates", ["user_id"])

    # ------------------------------------------------------------- spending
    op.create_table(
        "spend_entries",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("workspace_id", sa.String(length=128), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("search_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reserved_eur", sa.Numeric(12, 4), nullable=False),
        sa.Column("amount_eur", sa.Numeric(12, 4), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_spend_entries_created_at", "spend_entries", ["created_at"])
    op.create_index("ix_spend_entries_search_id", "spend_entries", ["search_id"])
    op.create_index("ix_spend_entries_status", "spend_entries", ["status"])
    op.create_index("ix_spend_entries_user_created", "spend_entries", ["user_id", "created_at"])
    op.create_index(
        "ix_spend_entries_workspace_created", "spend_entries", ["workspace_id", "created_at"]
    )

    # --------------------------------------------------------- job heartbeats
    op.add_column("jobs", sa.Column("instance_id", sa.String(length=64), nullable=True))
    op.add_column("jobs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "heartbeat_at")
    op.drop_column("jobs", "instance_id")
    op.drop_table("spend_entries")
    op.drop_index("ix_outreach_templates_user_id", table_name="outreach_templates")
    op.drop_constraint("outreach_templates_user_id_fkey", "outreach_templates", type_="foreignkey")
    op.drop_column("outreach_templates", "user_id")
    op.drop_table("user_identities")
    op.drop_index("ux_searches_user_idempotency", table_name="searches")
    op.drop_column("searches", "idempotency_key")
    op.drop_index("ix_searches_workspace_id", table_name="searches")
    op.drop_column("searches", "workspace_id")
    op.drop_index("ix_users_workspace_id", table_name="users")
    op.drop_column("users", "workspace_id")

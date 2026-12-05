"""stored dues bills, each settled exactly once

Revision ID: a7c9e1b3d5f6
Revises: f2a4c6e8b0d1
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "a7c9e1b3d5f6"
down_revision = "f2a4c6e8b0d1"
branch_labels = None
depends_on = None

Money = sa.Numeric(14, 2, asdecimal=False)


def upgrade() -> None:
    op.create_table(
        "dues_bills",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("bill_key", sa.String(80), nullable=False, unique=True),
        sa.Column("season_id", sa.Integer, sa.ForeignKey("finance_seasons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("member_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", sa.Integer, sa.ForeignKey("events.id", ondelete="SET NULL"), nullable=True),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("due_on", sa.Date, nullable=False),
        sa.Column("amount", Money, nullable=False, server_default="0"),
        sa.Column("text", sa.String(255), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("settled_how", sa.String(20), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_by_id", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("receipt_id", sa.Integer, sa.ForeignKey("dues_receipts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    for col in ("season_id", "member_id", "event_id", "status", "receipt_id"):
        op.create_index(f"ix_dues_bills_{col}", "dues_bills", [col])
    with op.batch_alter_table("dues_payments") as b:
        b.add_column(sa.Column("bill_id", sa.Integer, nullable=True))
        b.create_foreign_key("fk_dues_payments_bill_id", "dues_bills", ["bill_id"], ["id"], ondelete="SET NULL")
        # the database itself refuses a second settlement of a bill
        b.create_unique_constraint("uq_dues_payments_bill_id", ["bill_id"])


def downgrade() -> None:
    with op.batch_alter_table("dues_payments") as b:
        b.drop_constraint("uq_dues_payments_bill_id", type_="unique")
        b.drop_constraint("fk_dues_payments_bill_id", type_="foreignkey")
        b.drop_column("bill_id")
    op.drop_table("dues_bills")

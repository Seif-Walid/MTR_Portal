"""dues per event: receipts, installment schedule settings, mail log

Revision ID: d8e2f4a6b8c0
Revises: c5e7a9b1d3f4
"""

import sqlalchemy as sa
from alembic import op

revision = "d8e2f4a6b8c0"
down_revision = "c5e7a9b1d3f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("finance_seasons") as b:
        b.add_column(sa.Column("collect_day", sa.Integer(), nullable=False, server_default="1"))
        b.add_column(sa.Column("grace_days", sa.Integer(), nullable=False, server_default="7"))
        b.add_column(sa.Column("remind_every_days", sa.Integer(), nullable=False, server_default="7"))
        b.add_column(sa.Column("dues_mail_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("events") as b:
        b.add_column(sa.Column("dues_start", sa.Date(), nullable=True))

    op.create_table(
        "dues_receipts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("number", sa.String(30), nullable=True, unique=True),
        sa.Column("season_id", sa.Integer(), sa.ForeignKey("finance_seasons.id"), nullable=False),
        sa.Column("member_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("total", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("method_id", sa.Integer(), sa.ForeignKey("finance_options.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reference", sa.String(255), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="confirmed"),
        sa.Column("requested_lines", sa.Text(), nullable=True),
        sa.Column("proof", sa.LargeBinary(), nullable=True),
        sa.Column("proof_mime", sa.String(100), nullable=True),
        sa.Column("submitted_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("confirmed_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reject_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_dues_receipts_season_id", "dues_receipts", ["season_id"])
    op.create_index("ix_dues_receipts_member_id", "dues_receipts", ["member_id"])
    op.create_index("ix_dues_receipts_status", "dues_receipts", ["status"])

    op.create_table(
        "dues_mail_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("season_id", sa.Integer(), sa.ForeignKey("finance_seasons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("member_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("period_key", sa.String(40), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("delivered", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint("season_id", "member_id", "kind", "period_key"),
    )
    op.create_index("ix_dues_mail_log_season_id", "dues_mail_log", ["season_id"])
    op.create_index("ix_dues_mail_log_member_id", "dues_mail_log", ["member_id"])

    with op.batch_alter_table("dues_payments") as b:
        b.add_column(sa.Column("event_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("receipt_id", sa.Integer(), nullable=True))
        b.create_foreign_key("fk_dues_payments_event_id", "events", ["event_id"], ["id"], ondelete="SET NULL")
        b.create_foreign_key("fk_dues_payments_receipt_id", "dues_receipts", ["receipt_id"], ["id"], ondelete="SET NULL")
        b.create_index("ix_dues_payments_event_id", ["event_id"])
        b.create_index("ix_dues_payments_receipt_id", ["receipt_id"])


def downgrade() -> None:
    with op.batch_alter_table("dues_payments") as b:
        b.drop_index("ix_dues_payments_receipt_id")
        b.drop_index("ix_dues_payments_event_id")
        b.drop_constraint("fk_dues_payments_receipt_id", type_="foreignkey")
        b.drop_constraint("fk_dues_payments_event_id", type_="foreignkey")
        b.drop_column("receipt_id")
        b.drop_column("event_id")
    op.drop_table("dues_mail_log")
    op.drop_table("dues_receipts")
    with op.batch_alter_table("events") as b:
        b.drop_column("dues_start")
    with op.batch_alter_table("finance_seasons") as b:
        for c in ("dues_mail_enabled", "remind_every_days", "grace_days", "collect_day"):
            b.drop_column(c)

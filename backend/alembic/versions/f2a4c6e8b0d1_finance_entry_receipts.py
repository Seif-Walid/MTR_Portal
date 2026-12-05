"""finance entries carry a receipt photo, or the logger's word there was none

Revision ID: f2a4c6e8b0d1
Revises: e1f3a5c7d9b2
"""

import sqlalchemy as sa
from alembic import op

revision = "f2a4c6e8b0d1"
down_revision = "e1f3a5c7d9b2"
branch_labels = None
depends_on = None

FULL = ("spendings", "funding_lines", "cash_transfers")


def upgrade() -> None:
    for table in FULL:
        with op.batch_alter_table(table) as b:
            b.add_column(sa.Column("proof", sa.LargeBinary(), nullable=True))
            b.add_column(sa.Column("proof_mime", sa.String(100), nullable=True))
            b.add_column(sa.Column("proof_name", sa.String(255), nullable=True))
            b.add_column(sa.Column("no_receipt", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("dues_receipts") as b:
        b.add_column(sa.Column("proof_name", sa.String(255), nullable=True))
        b.add_column(sa.Column("no_receipt", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("dues_receipts") as b:
        b.drop_column("no_receipt")
        b.drop_column("proof_name")
    for table in FULL:
        with op.batch_alter_table(table) as b:
            for c in ("no_receipt", "proof_name", "proof_mime", "proof"):
                b.drop_column(c)

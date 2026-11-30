"""finance by event: an event's season and its own dues fee; funding per event

Revision ID: e1f3a5c7d9b2
Revises: d8e2f4a6b8c0
"""

import sqlalchemy as sa
from alembic import op

revision = "e1f3a5c7d9b2"
down_revision = "d8e2f4a6b8c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("events") as b:
        b.add_column(sa.Column("season_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("dues_monthly_fee", sa.Numeric(14, 2), nullable=False, server_default="0"))
        b.add_column(sa.Column("dues_months", sa.Integer(), nullable=False, server_default="0"))
        b.add_column(sa.Column("dues_one_time_fee", sa.Numeric(14, 2), nullable=False, server_default="0"))
        b.create_foreign_key("fk_events_season_id", "finance_seasons", ["season_id"], ["id"], ondelete="SET NULL")
        b.create_index("ix_events_season_id", ["season_id"])
    with op.batch_alter_table("funding_lines") as b:
        b.add_column(sa.Column("event_id", sa.Integer(), nullable=True))
        b.create_foreign_key("fk_funding_lines_event_id", "events", ["event_id"], ["id"], ondelete="SET NULL")
        b.create_index("ix_funding_lines_event_id", ["event_id"])

    conn = op.get_bind()
    # an event with a dues tier: that tier's season, and the tier's fee becomes its own
    conn.execute(sa.text("""
        UPDATE events SET
          season_id = (SELECT season_id FROM dues_tiers WHERE dues_tiers.id = events.dues_tier_id),
          dues_monthly_fee = (SELECT monthly_fee FROM dues_tiers WHERE dues_tiers.id = events.dues_tier_id),
          dues_months = (SELECT months FROM dues_tiers WHERE dues_tiers.id = events.dues_tier_id),
          dues_one_time_fee = (SELECT one_time_fee FROM dues_tiers WHERE dues_tiers.id = events.dues_tier_id)
        WHERE dues_tier_id IS NOT NULL
    """))
    # every other dated event: the season its start date falls in
    seasons = conn.execute(sa.text(
        "SELECT id, start_date, end_date FROM finance_seasons WHERE start_date IS NOT NULL")).all()

    def as_date(v):
        if v is None or hasattr(v, "year"):
            return v
        import datetime
        return datetime.date.fromisoformat(str(v)[:10])

    seasons = [(sid, as_date(a), as_date(b)) for sid, a, b in seasons]
    for eid, start in conn.execute(sa.text(
            "SELECT id, start_date FROM events WHERE season_id IS NULL AND start_date IS NOT NULL")).all():
        start = as_date(start)
        fits = [(a, sid) for sid, a, b in seasons if a <= start and (b is None or b >= start)]
        if fits:
            conn.execute(sa.text("UPDATE events SET season_id = :s WHERE id = :e"),
                         {"s": max(fits)[1], "e": eid})
    # an event's budget lines sit in the event's season
    conn.execute(sa.text("""
        UPDATE budget_lines SET season_id = (SELECT season_id FROM events WHERE events.id = budget_lines.event_id)
        WHERE event_id IS NOT NULL
          AND (SELECT season_id FROM events WHERE events.id = budget_lines.event_id) IS NOT NULL
    """))


def downgrade() -> None:
    with op.batch_alter_table("funding_lines") as b:
        b.drop_index("ix_funding_lines_event_id")
        b.drop_constraint("fk_funding_lines_event_id", type_="foreignkey")
        b.drop_column("event_id")
    with op.batch_alter_table("events") as b:
        b.drop_index("ix_events_season_id")
        b.drop_constraint("fk_events_season_id", type_="foreignkey")
        for c in ("dues_one_time_fee", "dues_months", "dues_monthly_fee", "season_id"):
            b.drop_column(c)

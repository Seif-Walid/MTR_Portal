"""Which season an event's money counts in, kept right automatically.

- A new event, or one whose start date moves, gets the season its start date
  falls in unless a season was set for it by hand (a hand-picked season stays
  put when the dates move).
- An event moved to another season takes its budget and funding lines along.
- A budget or funding line for an event always sits in that event's season.

Runs as an ORM hook, so every way of saving (event forms, the grids, the AI
assistant, imports) follows the same rules."""

from __future__ import annotations

from datetime import date

from sqlalchemy import event as sa_event, select, update
from sqlalchemy.orm import Session, attributes

from app.domains.events.models import Event
from app.domains.finance.models import BudgetLine, FinanceSeason, FundingLine


def season_on(db: Session, on: date | None) -> int | None:
    """The season a date falls in: the latest-starting dated season that
    started on or before it and hasn't ended before it."""
    if on is None:
        return None
    best: FinanceSeason | None = None
    for s in db.scalars(select(FinanceSeason).where(FinanceSeason.start_date.is_not(None))):
        if s.start_date > on or (s.end_date is not None and s.end_date < on):
            continue
        if best is None or s.start_date > best.start_date:
            best = s
    return best.id if best else None


def _old(obj, attr):
    hist = attributes.get_history(obj, attr)
    return hist.deleted[0] if hist.deleted else None


def _changed(obj, attr) -> bool:
    return attributes.get_history(obj, attr).has_changes()


@sa_event.listens_for(Session, "before_flush")
def _keep_seasons(session: Session, _ctx, _instances) -> None:
    with session.no_autoflush:
        moved: list[tuple[int, int]] = []
        for obj in list(session.new) + list(session.dirty):
            if not isinstance(obj, Event):
                continue
            is_new = obj in session.new
            if is_new and obj.season_id is None:
                obj.season_id = season_on(session, obj.start_date)
            elif not is_new and _changed(obj, "start_date") and not _changed(obj, "season_id"):
                # follow the dates only if the season was the dates' own pick
                if obj.season_id is None or obj.season_id == season_on(session, _old(obj, "start_date")):
                    obj.season_id = season_on(session, obj.start_date) or obj.season_id
            if not is_new and obj.id is not None and _changed(obj, "season_id") and obj.season_id is not None:
                moved.append((obj.id, obj.season_id))
        for event_id, season_id in moved:
            for model in (BudgetLine, FundingLine):
                session.execute(update(model).where(model.event_id == event_id).values(season_id=season_id))
        for obj in list(session.new) + list(session.dirty):
            if isinstance(obj, (BudgetLine, FundingLine)) and obj.event_id is not None:
                ev = session.get(Event, obj.event_id)
                if ev is not None and ev.season_id is not None and obj.season_id != ev.season_id:
                    obj.season_id = ev.season_id

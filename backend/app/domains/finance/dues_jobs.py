"""The daily dues mail job.

For every active season that has its dues mail turned on:
- on the season's collection day, each member with an installment falling due
  that month gets the collection notice ("this month please pay X");
- each member with an installment `grace_days` or more past due gets a late
  reminder, then another every `remind_every_days` while still late.

A mail is *claimed* in `dues_mail_log` (unique per season, member, kind and
period) and committed before it is sent, so however many workers or runs hit
the same day, each mail goes out once. The runner wakes hourly and runs once
the Cairo clock is past 09:00."""

from __future__ import annotations

import logging
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.domains.finance import billing, mails
from app.domains.finance.models import DuesMailLog, EnrollmentStatus, FinanceSeason, SeasonStatus
from app.domains.notifications.models import NotificationType
from app.domains.notifications.service import notify
from app.domains.users.models import User

log = logging.getLogger(__name__)
SEND_FROM_HOUR = 9


def cairo_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Africa/Cairo"))
    except Exception:  # no tz database in the image
        return datetime.now(timezone(timedelta(hours=2)))


def _collect_day(season: FinanceSeason) -> int:
    return min(max(season.collect_day or 1, 1), 28)


def _plan(db: Session, season: FinanceSeason, today: date, member_ids: set[int] | None) -> list[dict]:
    """What the job would send today for one season (no writes)."""
    accts = billing.accounts(db, season, member_ids)
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(set(accts))))} if accts else {}
    logged = {(r.member_id, r.kind, r.period_key) for r in db.scalars(
        select(DuesMailLog).where(DuesMailLog.season_id == season.id))}
    last_overdue = dict(db.execute(
        select(DuesMailLog.member_id, func.max(DuesMailLog.sent_on))
        .where(DuesMailLog.season_id == season.id, DuesMailLog.kind == "overdue")
        .group_by(DuesMailLog.member_id)).all())
    month_key = today.strftime("%Y-%m")
    out = []
    for uid, acct in accts.items():
        if acct.source == "none" or acct.status != EnrollmentStatus.ACTIVE or not acct.lines:
            continue
        member = users.get(uid)
        if member is None:
            continue
        st = billing.statement(acct, season, today)
        t = st["totals"]
        base = {"member_id": uid, "name": member.full_name, "email": member.email if member.is_active else None,
                "season_id": season.id, "season": season.name, "statement": st}
        noticed = False
        if today.day == _collect_day(season) and t["due_this_month"] > billing.CENT \
                and (uid, "notice", month_key) not in logged:
            out.append({**base, "kind": "notice", "period_key": month_key,
                        "amount": max(t["owed_now"], t["due_this_month"])})
            noticed = True
        if t["overdue"] > billing.CENT and not noticed and t["days_late"] >= (season.grace_days or 0):
            last = last_overdue.get(uid)
            if last is None or (today - last).days >= max(season.remind_every_days or 7, 1):
                key = today.isoformat()
                if (uid, "overdue", key) not in logged:
                    out.append({**base, "kind": "overdue", "period_key": key, "amount": t["owed_now"]})
    out.sort(key=lambda x: (x["kind"], x["name"].lower()))
    return out


def _seasons(db: Session, season_id: int | None, force: bool) -> list[FinanceSeason]:
    q = select(FinanceSeason).where(FinanceSeason.status == SeasonStatus.ACTIVE,
                                    FinanceSeason.start_date.is_not(None))
    if season_id is not None:
        q = q.where(FinanceSeason.id == season_id)
    return [s for s in db.scalars(q) if force or s.dues_mail_enabled]


def preview(db: Session, today: date, season_id: int | None = None) -> list[dict]:
    """Who the job would mail on `today`, with amounts — nothing sent."""
    out = []
    for season in _seasons(db, season_id, force=True):
        for item in _plan(db, season, today, None):
            st = item.pop("statement")
            item["lines"] = [{"event": ln["event"], "owed_now": ln["owed_now"],
                              "due_this_month": ln["due_this_month"], "days_late": ln["days_late"]}
                             for ln in st["lines"]]
            item["days_late"] = st["totals"]["days_late"]
            item["mail_enabled"] = bool(season.dues_mail_enabled)
            out.append(item)
    return out


def run_daily(db: Session, today: date, *, season_id: int | None = None, force: bool = False,
              member_ids: set[int] | None = None) -> list[dict]:
    """Send today's notices and reminders. `force` runs seasons whose mail is
    off (the treasurer's "send now"); `member_ids` limits who is mailed."""
    sent = []
    for season in _seasons(db, season_id, force):
        for item in _plan(db, season, today, member_ids):
            claim = DuesMailLog(season_id=season.id, member_id=item["member_id"], kind=item["kind"],
                                period_key=item["period_key"], sent_on=today, amount=item["amount"])
            db.add(claim)
            try:
                db.commit()
            except IntegrityError:  # another worker took it
                db.rollback()
                continue
            member = db.get(User, item["member_id"])
            st = item["statement"]
            build = mails.notice if item["kind"] == "notice" else mails.overdue
            subject, text, html = build(member, season, st, today)
            ok = bool(item["email"]) and mails.send(item["email"], subject, text, html)
            claim.delivered = ok
            notify(db, member.id,
                   NotificationType.DUES_NOTICE if item["kind"] == "notice" else NotificationType.DUES_OVERDUE,
                   subject)
            db.commit()
            sent.append({"member_id": member.id, "name": member.full_name, "kind": item["kind"],
                         "amount": item["amount"], "delivered": ok, "season": season.name})
    return sent


def write_bills(db: Session) -> None:
    """Write every active season's bills down (new months, fee changes, people
    who joined or left a team)."""
    from app.domains.finance import bills

    for season in db.scalars(select(FinanceSeason).where(FinanceSeason.status == "active")):
        bills.sync(db, season)
        db.commit()


# --- the runner ------------------------------------------------------------------------
_started = False


def _loop() -> None:
    from app.core.database import SessionLocal

    last_day: date | None = None
    while True:
        try:
            now = cairo_now()
            if now.hour >= SEND_FROM_HOUR and now.date() != last_day:
                with SessionLocal() as db:
                    write_bills(db)
                    done = run_daily(db, now.date())
                if done:
                    log.info("dues mail: %d sent", len(done))
                last_day = now.date()
        except Exception:
            log.exception("dues mail job failed")
        time.sleep(3600)


def start() -> None:
    """Start the hourly runner once per process (each uvicorn worker runs one;
    the mail log keeps them from double-sending)."""
    global _started
    if _started or not settings.dues_jobs_enabled or "pytest" in sys.modules:
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="dues-jobs").start()

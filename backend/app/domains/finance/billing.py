"""Dues billing per event: who owes what, month by month, and how far behind
they are.

Every event of a season that has a fee bills each person on its teams
separately — someone on two events owes both. A bill ("line") is the event's
monthly fee (less the member's loyalty discount) for its number of months,
starting in the event's `dues_start` month (else the season's start month),
each falling due on the season's `collect_day`. The one-time fee rides on the
first installment. A dues exception can put one person on a season fee preset
(a dues tier) instead.

Every installment is also stored as a `DuesBill` row (see bills.py). A
payment that settles a bill (`bill_id`) pays exactly that installment; the
amount a settled bill was settled at is what it costs, even if the fee moves
later.

Other payments pay off installments oldest first: a payment for an event pays that
event's installments; a payment with no event (spreadsheet-era rows) or one
left over after its event is paid up is spread over the member's other
installments by due date. What is still left is credit.

An installment is *upcoming* before its due date, *due* from it, and *overdue*
once `grace_days` have passed since it. Pure reads; nothing here writes."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domains.events.models import Event
from app.domains.events.service import team_member_user_ids
from app.domains.finance.models import (
    BillStatus,
    DuesBill,
    DuesDiscount,
    DuesEnrollment,
    DuesPayment,
    DuesTier,
    EnrollmentStatus,
    FinanceSeason,
)
from app.domains.users.models import User

CENT = 0.005


def _month_key(d: date) -> str:
    return d.strftime("%Y-%m")


def _add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def due_date(season: FinanceSeason, month_start: date) -> date:
    day = min(max(season.collect_day or 1, 1), 28)
    return month_start.replace(day=day)


@dataclass
class Installment:
    month: date  # first of the month it belongs to
    due_on: date
    amount: float
    paid: float = 0.0
    cancelled: bool = False  # withdrawn member: never falls due

    @property
    def unpaid(self) -> float:
        return 0.0 if self.cancelled else max(self.amount - self.paid, 0.0)


@dataclass(frozen=True)
class Fee:
    """What a bill charges: an event's own fee or a season preset."""
    key: tuple[str, int]  # ("event", id) | ("tier", id)
    name: str
    monthly_fee: float
    months: int
    one_time_fee: float

    @property
    def total(self) -> float:
        return (self.monthly_fee or 0) * (self.months or 0) + (self.one_time_fee or 0)


def tier_fee(t: DuesTier) -> Fee:
    return Fee(("tier", t.id), t.name, t.monthly_fee or 0, t.months or 0, t.one_time_fee or 0)


def event_fee(ev: Event, presets: dict[int, DuesTier]) -> Fee:
    """The event's own fee, named after the preset it was copied from while it
    still matches it."""
    monthly, months, once = ev.dues_monthly_fee or 0, ev.dues_months or 0, ev.dues_one_time_fee or 0
    p = presets.get(ev.dues_tier_id) if ev.dues_tier_id else None
    same = p is not None and (p.monthly_fee or 0, p.months or 0, p.one_time_fee or 0) == (monthly, months, once)
    return Fee(("event", ev.id), p.name if same else "Event fee", monthly, months, once)


def has_fee(ev: Event) -> bool:
    return bool((ev.dues_monthly_fee or 0) * (ev.dues_months or 0) + (ev.dues_one_time_fee or 0))


@dataclass
class Line:
    """One member's bill for one event (or a manual, event-less enrolment)."""
    event_id: int | None
    event_name: str
    tier: Fee
    monthly_fee: float
    discount: float
    installments: list[Installment]
    active: bool = True
    paid: float = 0.0


@dataclass
class Account:
    member_id: int
    lines: list[Line]
    maturity: int
    discount: float
    status: str
    tier_overridden: bool
    source: str  # "team" | "manual"
    note: str | None
    enrollment_id: int | None
    credit: float = 0.0
    # payment id -> [(event_id, month key, amount)] — what each payment paid off
    covers: dict[int, list[tuple[int | None, str, float]]] = field(default_factory=dict)
    payments: list[DuesPayment] = field(default_factory=list)
    # bill id -> (event_id, month key) for the bills this member's payments settle
    bill_of: dict[int, tuple[int | None, str]] = field(default_factory=dict)
    # (event_id, month key) -> amount a settled bill was settled at
    settled_at: dict[tuple[int | None, str], float] = field(default_factory=dict)


def _schedule(season: FinanceSeason, tier: Fee, fee: float, start: date | None) -> list[Installment]:
    if start is None:
        return []
    start = start.replace(day=1)
    months = tier.months or 0
    one_time = tier.one_time_fee or 0
    if months <= 0:
        return [Installment(start, due_date(season, start), one_time)] if one_time else []
    out = []
    for i in range(months):
        m = _add_months(start, i)
        out.append(Installment(m, due_date(season, m), fee + (one_time if i == 0 else 0)))
    return out


def season_events(db: Session, season: FinanceSeason) -> list[Event]:
    return list(db.scalars(select(Event).where(Event.season_id == season.id).order_by(Event.id)))


def _derived_events(db: Session, season: FinanceSeason) -> dict[int, list[Event]]:
    """{user id: [this season's events with a fee they are on a team of]}."""
    from app.domains.finance.service import event_team_ids

    out: dict[int, list[Event]] = defaultdict(list)
    for event in season_events(db, season):
        if not has_fee(event):
            continue
        uids: set[int] = set()
        for tid in event_team_ids(db, event.id):
            uids |= team_member_user_ids(db, tid)
        for uid in uids:
            out[uid].append(event)
    return out


def _net(payments: list[DuesPayment]) -> list[tuple[DuesPayment, float]]:
    """Positive payments with refunds taken off the latest ones first."""
    pos = [[p, float(p.amount or 0)] for p in payments if (p.amount or 0) > 0]
    refund = -sum(p.amount or 0 for p in payments if (p.amount or 0) < 0)
    for item in reversed(pos):
        if refund <= CENT:
            break
        take = min(item[1], refund)
        item[1] -= take
        refund -= take
    return [(p, amt) for p, amt in pos if amt > CENT]


def _apply(acct: Account, p: DuesPayment, amount: float, insts: list[tuple[Line, Installment]]) -> float:
    for line, inst in insts:
        if amount <= CENT:
            break
        if inst.unpaid <= CENT:
            continue
        take = min(inst.unpaid, amount)
        inst.paid += take
        line.paid += take
        amount -= take
        acct.covers.setdefault(p.id, []).append((line.event_id, _month_key(inst.month), take))
    return amount


def accounts(db: Session, season: FinanceSeason, member_ids: set[int] | None = None) -> dict[int, Account]:
    """Every member's bills for the season with their payments applied.
    `member_ids` narrows it to some members (still reads the event rosters)."""
    from app.domains.finance.service import discount_for, maturity_of

    tiers = {t.id: t for t in db.scalars(select(DuesTier).where(DuesTier.season_id == season.id))}
    discounts = list(db.scalars(select(DuesDiscount).where(DuesDiscount.season_id == season.id)))
    enrollments = {e.member_id: e for e in db.scalars(
        select(DuesEnrollment).where(DuesEnrollment.season_id == season.id))}
    derived = _derived_events(db, season)
    uids = set(derived) | set(enrollments)
    if member_ids is not None:
        uids &= member_ids
    members = {u.id: u for u in db.scalars(select(User).where(User.id.in_(uids)))} if uids else {}
    pq = select(DuesPayment).where(DuesPayment.season_id == season.id)
    if member_ids is not None:
        pq = pq.where(DuesPayment.member_id.in_(member_ids))
    payments: dict[int, list[DuesPayment]] = defaultdict(list)
    for p in db.scalars(pq.order_by(DuesPayment.paid_on, DuesPayment.id)):
        payments[p.member_id].append(p)

    bq = select(DuesBill).where(DuesBill.season_id == season.id)
    if member_ids is not None:
        bq = bq.where(DuesBill.member_id.in_(member_ids))
    bill_of: dict[int, dict[int, tuple[int | None, str]]] = defaultdict(dict)
    settled: dict[int, dict[tuple[int | None, str], float]] = defaultdict(dict)
    for b in db.scalars(bq):
        bill_of[b.member_id][b.id] = (b.event_id, b.month)
        if b.status == BillStatus.SETTLED:
            settled[b.member_id][(b.event_id, b.month)] = float(b.amount or 0)

    team_event_of: dict[int, int] = {}
    out: dict[int, Account] = {}
    for uid in uids:
        e = enrollments.get(uid)
        override = e.maturity_override if e is not None else None
        years = maturity_of(members.get(uid), override, season)
        disc = discount_for(years, discounts)
        status = e.status if e is not None else EnrollmentStatus.ACTIVE
        preset = tiers.get(e.tier_id) if e is not None and e.tier_id is not None else None
        override_tier = tier_fee(preset) if preset is not None else None
        override_event = None
        if e is not None and e.event_team_id is not None:
            if e.event_team_id not in team_event_of:
                from app.domains.events.models import EventCategory, EventTeam
                team_event_of[e.event_team_id] = db.scalar(
                    select(EventCategory.event_id).join(EventTeam, EventTeam.category_id == EventCategory.id)
                    .where(EventTeam.id == e.event_team_id))
            override_event = team_event_of[e.event_team_id]

        lines: list[Line] = []
        overridden = False
        for ev in derived.get(uid, []):
            tier = event_fee(ev, tiers)
            if override_tier is not None and (override_event is None or override_event == ev.id):
                overridden = True
                tier = override_tier
            fee = round((tier.monthly_fee or 0) * (1 - disc), 2)
            lines.append(Line(ev.id, ev.name, tier, fee, disc,
                              _schedule(season, tier, fee, ev.dues_start or season.start_date)))
        if not lines and override_tier is not None:
            # added by hand: billed under the event of the team they were
            # added for, else as the season's own dues
            ev = db.get(Event, override_event) if override_event is not None else None
            fee = round((override_tier.monthly_fee or 0) * (1 - disc), 2)
            lines.append(Line(ev.id if ev else None, ev.name if ev else f"{season.name} dues",
                              override_tier, fee, disc,
                              _schedule(season, override_tier, fee,
                                        (ev.dues_start if ev else None) or season.start_date)))

        acct = Account(uid, lines, years, disc, status, overridden,
                       "team" if derived.get(uid) else "manual", e.note if e is not None else None,
                       e.id if e is not None else None, payments=payments.get(uid, []),
                       bill_of=bill_of.get(uid, {}), settled_at=settled.get(uid, {}))
        _settle(acct)
        out[uid] = acct
    # payers on no roster still need their payments seen
    for uid, ps in payments.items():
        if uid not in out:
            acct = Account(uid, [], 0, 0.0, EnrollmentStatus.ACTIVE, False, "none", None, None, payments=ps,
                           bill_of=bill_of.get(uid, {}))
            _settle(acct)
            out[uid] = acct
    return out


def _settle(acct: Account) -> None:
    for line in acct.lines:
        for inst in line.installments:
            kept = acct.settled_at.get((line.event_id, _month_key(inst.month)))
            if kept is not None:
                inst.amount = kept

    # a payment that settles a bill pays that very installment first
    where = {(ln.event_id, _month_key(i.month)): (ln, i) for ln in acct.lines for i in ln.installments}
    leftovers: list[tuple[DuesPayment, float]] = []
    by_event: dict[int | None, list[DuesPayment]] = defaultdict(list)
    line_events = {ln.event_id for ln in acct.lines if ln.event_id is not None}
    for p in acct.payments:
        target = where.get(acct.bill_of.get(p.bill_id)) if p.bill_id is not None else None
        if target is not None and (p.amount or 0) > 0:
            left = _apply(acct, p, float(p.amount), [target])
            if left > CENT:
                leftovers.append((p, left))
            continue
        by_event[p.event_id if p.event_id in line_events else None].append(p)

    def ordered(lines: list[Line]) -> list[tuple[Line, Installment]]:
        return sorted(((ln, i) for ln in lines for i in ln.installments), key=lambda li: (li[1].due_on, li[0].event_id or 0))

    pool: list[tuple[DuesPayment, float]] = []
    for line in acct.lines:
        if line.event_id is None:
            continue
        for p, amt in _net(by_event.get(line.event_id, [])):
            left = _apply(acct, p, amt, ordered([line]))
            if left > CENT:
                pool.append((p, left))
    pool += _net(by_event.get(None, []))
    pool += leftovers
    pool.sort(key=lambda pa: (pa[0].paid_on, pa[0].id))
    every = ordered(acct.lines)
    credit = 0.0
    for p, amt in pool:
        credit += _apply(acct, p, amt, every)
    acct.credit = round(credit, 2)

    if acct.status != EnrollmentStatus.ACTIVE:
        for line in acct.lines:
            line.active = False
            for inst in line.installments:
                if inst.unpaid > CENT:
                    inst.cancelled = True


def inst_status(inst: Installment, season: FinanceSeason, today: date) -> str:
    if inst.cancelled and inst.paid <= CENT:
        return "cancelled"
    if inst.unpaid <= CENT:
        return "paid"
    if today < inst.due_on:
        return "partial" if inst.paid > CENT else "upcoming"
    if today >= inst.due_on + timedelta(days=season.grace_days or 0):
        return "overdue"
    return "due"


def line_out(line: Line, season: FinanceSeason, today: date) -> dict:
    insts = []
    owed_now = overdue = this_month = 0.0
    oldest_overdue: date | None = None
    for i in line.installments:
        st = inst_status(i, season, today)
        if st in ("due", "overdue"):
            owed_now += i.unpaid
        if st == "overdue":
            overdue += i.unpaid
            oldest_overdue = oldest_overdue or i.due_on
        if i.month.year == today.year and i.month.month == today.month:
            this_month += i.unpaid
        insts.append({"month": _month_key(i.month), "due_on": i.due_on.isoformat(),
                      "amount": round(i.amount, 2), "paid": round(i.paid, 2), "status": st})
    total = sum(i.amount for i in line.installments if not i.cancelled or i.paid > CENT)
    total = total if line.active else line.paid
    return {
        "event_id": line.event_id, "event": line.event_name, "tier": line.tier.name,
        "monthly_fee": line.monthly_fee, "discount": line.discount,
        "months": len(line.installments), "one_time_fee": line.tier.one_time_fee or 0,
        "total": round(total, 2), "paid": round(line.paid, 2),
        "remaining": round(max(total - line.paid, 0), 2),
        "owed_now": round(owed_now, 2), "overdue": round(overdue, 2),
        "due_this_month": round(this_month, 2),
        "oldest_overdue_due_on": oldest_overdue.isoformat() if oldest_overdue else None,
        "days_late": (today - oldest_overdue).days if oldest_overdue else 0,
        "installments": insts, "active": line.active,
    }


def statement(acct: Account, season: FinanceSeason, today: date) -> dict:
    lines = [line_out(ln, season, today) for ln in acct.lines]

    def s(k: str) -> float:
        return round(sum(ln[k] for ln in lines), 2)

    days_late = max((ln["days_late"] for ln in lines), default=0)
    return {
        "member_id": acct.member_id,
        "status": acct.status,
        "maturity": acct.maturity,
        "discount": acct.discount,
        "lines": lines,
        "credit": acct.credit,
        "totals": {
            "total": s("total"), "paid": round(sum(p.amount or 0 for p in acct.payments), 2),
            "remaining": s("remaining"), "owed_now": s("owed_now"), "overdue": s("overdue"),
            "due_this_month": s("due_this_month"), "days_late": days_late,
        },
    }


def member_statement(db: Session, season: FinanceSeason, member_id: int, today: date) -> dict:
    acct = accounts(db, season, {member_id}).get(member_id)
    if acct is None:
        acct = Account(member_id, [], 0, 0.0, EnrollmentStatus.ACTIVE, False, "none", None, None)
    return statement(acct, season, today)

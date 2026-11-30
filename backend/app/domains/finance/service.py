"""The finance books' derived figures — everything the old spreadsheet computed
with formulas: dues maturity / fees / balances and the monthly payment grid,
the season projection, cash balances per holder and method, and the dashboard
roll-ups. Pure reads; nothing here writes."""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domains.access import service as access
from app.domains.events.models import Event, EventCategory, EventTeam
from app.domains.events.service import team_member_user_ids
from app.domains.users.models import User
from app.domains.finance.models import (
    BudgetLine,
    CashTransfer,
    DuesDiscount,
    DuesEnrollment,
    DuesPayment,
    DuesTier,
    EnrollmentStatus,
    FinanceOption,
    FinanceParty,
    FinanceSeason,
    FundingLine,
    FundingStatus,
    OptionList,
    Payable,
    PayableStatus,
    SeasonStatus,
    Spending,
)

# How many monthly columns the dues grid shows when a season has no end date.
DEFAULT_SEASON_MONTHS = 10


# --- seasons -----------------------------------------------------------------
def seasons(db: Session) -> list[FinanceSeason]:
    return list(db.scalars(select(FinanceSeason).order_by(FinanceSeason.sort_order, FinanceSeason.id)))


def current_season(db: Session) -> FinanceSeason | None:
    """The season the books default to: the first active one that has a start
    date (a real season, not a team-wide bucket), else the first season."""
    all_seasons = seasons(db)
    for s in all_seasons:
        if s.status == SeasonStatus.ACTIVE and s.start_date is not None:
            return s
    return all_seasons[0] if all_seasons else None


def _months(start: date, count: int) -> list[date]:
    out, y, m = [], start.year, start.month
    for _ in range(count):
        out.append(date(y, m, 1))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def season_months(season: FinanceSeason) -> list[date]:
    """First-of-month dates the dues grid spans for a season."""
    if season.start_date is None:
        return []
    start = season.start_date.replace(day=1)
    if season.end_date is not None and season.end_date >= start:
        count = (season.end_date.year - start.year) * 12 + season.end_date.month - start.month + 1
    else:
        count = DEFAULT_SEASON_MONTHS
    return _months(start, count)


# --- dues --------------------------------------------------------------------
def _full_years(start: date, end: date) -> int:
    """Whole years from start to end (spreadsheet DATEDIF "Y")."""
    years = end.year - start.year
    if (end.month, end.day) < (start.month, start.day):
        years -= 1
    return max(years, 0)


def maturity_of(member: User | None, override: int | None, season: FinanceSeason) -> int:
    """Years with the team at the season start: the override if set, else
    counted from the member's first registration."""
    if override is not None:
        return override
    joined = member.joined_at if member is not None else None
    if joined is None:
        return 0
    return _full_years(joined.date(), season.start_date or date.today())


def maturity(enrollment: DuesEnrollment, season: FinanceSeason) -> int:
    return maturity_of(enrollment.member, enrollment.maturity_override, season)


def event_team_ids(db: Session, event_id: int) -> list[int]:
    return list(db.scalars(
        select(EventTeam.id)
        .join(EventCategory, EventCategory.id == EventTeam.category_id)
        .where(EventCategory.event_id == event_id, EventTeam.deleted_at.is_(None))
    ))


def discount_for(years: int, discounts: list[DuesDiscount]) -> float:
    best = 0.0
    for d in sorted(discounts, key=lambda d: d.min_years):
        if years >= d.min_years:
            best = d.discount
    return best


def dues_ledger(db: Session, season: FinanceSeason, today: date | None = None) -> dict:
    """The season's dues roster: every member who owes dues with their
    maturity, discount, per-event bills (see billing.py), what they paid each
    month, what they still owe and how late they are — plus the projection by
    segment and the totals."""
    from app.domains.finance import billing

    today = today or date.today()
    accts = billing.accounts(db, season)
    members = {u.id: u for u in db.scalars(select(User).where(User.id.in_(set(accts))))} if accts else {}
    payments = list(db.scalars(select(DuesPayment).where(DuesPayment.season_id == season.id)))
    months = season_months(season)
    month_keys = [m.strftime("%Y-%m") for m in months]

    paid_by_member: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for p in payments:
        paid_by_member[p.member_id][p.paid_on.strftime("%Y-%m")] += p.amount or 0

    rows = []
    segments: dict[tuple[int, float], dict] = {}
    unlisted = []
    for uid, acct in accts.items():
        member = members.get(uid)
        if acct.source == "none":
            unlisted.append({"member_id": uid, "name": member.full_name if member else f"#{uid}",
                             "paid": sum(p.amount or 0 for p in acct.payments)})
            continue
        st = billing.statement(acct, season, today)
        lines = st["lines"]
        active = acct.status == EnrollmentStatus.ACTIVE and bool(lines)
        paid = st["totals"]["paid"]
        expected = st["totals"]["total"] if active else paid
        tier_names = list(dict.fromkeys(ln["tier"] for ln in lines))
        rows.append({
            "enrollment_id": acct.enrollment_id,
            "member_id": uid,
            "name": member.full_name if member else "",
            "mtr_id": member.mtr_id if member else None,
            "tier": " + ".join(tier_names) if tier_names else None,
            "tier_overridden": acct.tier_overridden,
            "source": acct.source,
            "events": [ln["event"] for ln in lines if ln["event_id"] is not None],
            "joined_at": member.joined_at.date().isoformat() if member and member.joined_at else None,
            "maturity": acct.maturity,
            "maturity_overridden": False if acct.enrollment_id is None else any(
                e.maturity_override is not None for e in [db.get(DuesEnrollment, acct.enrollment_id)] if e),
            "discount": acct.discount,
            "monthly_fee": round(sum(ln["monthly_fee"] for ln in lines), 2),
            "status": acct.status,
            "months_due": max((ln["months"] for ln in lines), default=0),
            "monthly": {k: paid_by_member[uid].get(k, 0.0) for k in month_keys},
            "paid": paid,
            "expected": expected,
            "balance": round(expected - paid, 2),
            "owed_now": st["totals"]["owed_now"] if active else 0.0,
            "overdue": st["totals"]["overdue"] if active else 0.0,
            "days_late": st["totals"]["days_late"] if active else 0,
            "lines": lines,
            "note": acct.note,
        })
        if active:
            for ln, raw in zip(lines, acct.lines):
                fee = raw.tier
                seg = segments.setdefault((fee.key, acct.discount), {
                    "tier": raw.event_name if fee.key[0] == "event" else fee.name,
                    "fee": fee.name,
                    "discount": acct.discount,
                    "base": fee.monthly_fee or 0,
                    "monthly_fee": ln["monthly_fee"],
                    "months": fee.months or 0,
                    "one_time_fee": fee.one_time_fee or 0,
                    "members": 0,
                    "projected": 0.0,
                    "_order": (fee.key[0] != "event", raw.event_name if fee.key[0] == "event" else fee.name,
                               acct.discount),
                })
                seg["members"] += 1
                seg["projected"] += ln["total"]

    rows.sort(key=lambda r: (r["status"] != EnrollmentStatus.ACTIVE, r["name"].lower()))
    unlisted.sort(key=lambda r: r["name"].lower())
    projection = sorted(segments.values(), key=lambda s: s.pop("_order"))
    collected = sum(p.amount or 0 for p in payments)
    return {
        "season": _season_out(season),
        "months": month_keys,
        "rows": rows,
        "projection": projection,
        "totals": {
            "members": len(rows),
            "active": sum(1 for r in rows if r["status"] == EnrollmentStatus.ACTIVE),
            "projected": sum(s["projected"] for s in projection),
            "collected": collected,
            "expected": sum(r["expected"] for r in rows),
            "balance": sum(r["balance"] for r in rows),
            "owed_now": sum(r["owed_now"] for r in rows),
            "overdue": sum(r["overdue"] for r in rows),
            "late_members": sum(1 for r in rows if r["overdue"] > 0),
            # payments logged for members not enrolled this season
            "unenrolled_paid": collected - sum(r["paid"] for r in rows),
            "by_month": {k: sum(r["monthly"][k] for r in rows) for k in month_keys},
        },
        # paid this season but on no team and no exception row
        "unlisted_payers": unlisted,
        # this season's events and what each charges
        "events": [event_fee_out(ev) for ev in billing.season_events(db, season)],
    }


def event_fee_out(ev: Event) -> dict:
    return {
        "id": ev.id, "name": ev.name, "status": ev.status, "season_id": ev.season_id,
        "start_date": ev.start_date.isoformat() if ev.start_date else None,
        "tier_id": ev.dues_tier_id,
        "monthly_fee": ev.dues_monthly_fee or 0, "months": ev.dues_months or 0,
        "one_time_fee": ev.dues_one_time_fee or 0,
        "dues_start": ev.dues_start.isoformat() if ev.dues_start else None,
    }


# --- cash --------------------------------------------------------------------
HolderKey = tuple[str, int]  # ("user", id) or ("party", id) for a legacy holder


class Holders:
    """Resolves who holds a money row: its account, else the account linked to
    its legacy party (so linking a party later fixes every old row at once),
    else the legacy party itself."""

    def __init__(self, db: Session):
        self.db = db
        self.parties = {p.id: p for p in db.scalars(select(FinanceParty))}
        self._users: dict[int, User | None] = {}

    def key(self, user_id: int | None, party_id: int | None) -> HolderKey | None:
        if user_id is not None:
            return ("user", user_id)
        if party_id is not None:
            p = self.parties.get(party_id)
            if p is not None and p.user_id is not None:
                return ("user", p.user_id)
            return ("party", party_id)
        return None

    def user(self, uid: int) -> User | None:
        if uid not in self._users:
            self._users[uid] = self.db.get(User, uid)
        return self._users[uid]

    def out(self, key: HolderKey | None) -> dict | None:
        if key is None:
            return None
        kind, hid = key
        if kind == "user":
            u = self.user(hid)
            return {"kind": "user", "id": hid, "name": u.full_name if u else f"#{hid}", "legacy": False}
        p = self.parties.get(hid)
        return {"kind": "party", "id": hid, "name": p.name if p else f"#{hid}", "legacy": True}


def cash_holder_ids(db: Session) -> set[int]:
    """Accounts allowed to hold the team's money."""
    return access.users_with_privilege(db, "finance.handle_cash")


def _balances(db: Session, holders: Holders) -> dict[HolderKey, dict[int | None, float]]:
    bal: dict[HolderKey, dict[int | None, float]] = defaultdict(lambda: defaultdict(float))
    for t in db.scalars(select(CashTransfer)):
        to = holders.key(t.to_user_id, t.to_party_id)
        frm = holders.key(t.from_user_id, t.from_party_id)
        if to is not None:
            bal[to][t.to_method_id] += t.amount or 0
        if frm is not None:
            bal[frm][t.from_method_id] -= (t.amount or 0) + (t.fees or 0)
    for s in db.scalars(select(Spending)):
        k = holders.key(s.holder_id, s.paid_by_id)
        if k is not None:
            bal[k][s.method_id] -= s.net
    for p in db.scalars(select(DuesPayment)):
        k = holders.key(p.holder_id, p.received_by_id)
        if k is not None:
            bal[k][p.method_id] += p.amount or 0
    for f in db.scalars(select(FundingLine).where(FundingLine.received_on.is_not(None))):
        if f.holder_id is not None:
            bal[("user", f.holder_id)][f.method_id] += f.amount or 0
    return bal


def _methods(db: Session) -> list[FinanceOption]:
    return list(db.scalars(
        select(FinanceOption)
        .where(FinanceOption.list_key == OptionList.PAYMENT_METHOD)
        .order_by(FinanceOption.sort_order, FinanceOption.id)
    ))


def cash_balances(db: Session) -> dict:
    """Money each holder has, per payment method: hand-overs in − hand-overs
    out − fees − what they spent + dues and funding they received."""
    holders = Holders(db)
    bal = _balances(db, holders)
    keys = set(bal) | {("user", uid) for uid in cash_holder_ids(db)}
    # Each column carries the string `key` its cells are stored under, so the
    # client never has to rebuild it (str(None) is "None" here but
    # String(null) is "null" in JS, which once hid the Unspecified money).
    columns = [{"id": m.id, "key": str(m.id), "name": m.value} for m in _methods(db)]
    if any(None in by_method for by_method in bal.values()):
        columns.append({"id": None, "key": "none", "name": "Unspecified"})

    rows = []
    for k in keys:
        by_method = bal.get(k, {})
        h = holders.out(k)
        rows.append({
            "holder": h,
            "party_id": k[1] if k[0] == "party" else None,
            "user_id": k[1] if k[0] == "user" else None,
            "name": h["name"] + (" (legacy)" if h["legacy"] else ""),
            "cells": {c["key"]: by_method.get(c["id"], 0.0) for c in columns},
            "total": sum(by_method.values()),
        })
    rows.sort(key=lambda r: r["name"].lower())
    totals = {c["key"]: sum(r["cells"][c["key"]] for r in rows) for c in columns}
    return {"methods": columns, "rows": rows, "totals": totals, "total": sum(r["total"] for r in rows)}


def my_cash(db: Session, user: User) -> dict:
    """What the signed-in holder has on them, per method."""
    holders = Holders(db)
    by_method = _balances(db, holders).get(("user", user.id), {})
    methods = [{"id": m.id, "name": m.value, "amount": by_method.get(m.id, 0.0)} for m in _methods(db)]
    if by_method.get(None):
        methods.append({"id": None, "name": "Unspecified", "amount": by_method[None]})
    return {"methods": methods, "total": sum(by_method.values())}


# --- dashboard -----------------------------------------------------------------
def _season_out(s: FinanceSeason) -> dict:
    return {
        "id": s.id, "name": s.name, "status": s.status,
        "start_date": s.start_date.isoformat() if s.start_date else None,
        "end_date": s.end_date.isoformat() if s.end_date else None,
        "usd_rate": s.usd_rate,
        "collect_day": s.collect_day or 1,
        "grace_days": s.grace_days if s.grace_days is not None else 7,
        "remind_every_days": s.remind_every_days or 7,
        "dues_mail_enabled": bool(s.dues_mail_enabled),
    }


def _option_names(db: Session) -> dict[int, str]:
    return {o.id: o.value for o in db.scalars(select(FinanceOption))}


def dashboard(db: Session, season_id: int | None) -> dict:
    """The finance overview. `season_id` narrows every season-scoped figure to
    one season; None rolls up every season. Cash on hand is always global
    (money sits with a holder regardless of which season it's earmarked for)."""
    names = _option_names(db)
    all_seasons = seasons(db)
    scope = [s for s in all_seasons if season_id is None or s.id == season_id]
    scope_ids = {s.id for s in scope}

    budget = [b for b in db.scalars(select(BudgetLine)) if b.season_id in scope_ids]
    spend = [s for s in db.scalars(select(Spending)) if s.season_id in scope_ids]
    funding = [f for f in db.scalars(select(FundingLine)) if f.season_id in scope_ids]
    payments = [p for p in db.scalars(select(DuesPayment)) if p.season_id in scope_ids]
    payables = [
        p for p in db.scalars(select(Payable))
        if season_id is None or p.season_id == season_id
    ]

    projected_dues = sum(dues_ledger(db, s)["totals"]["projected"] for s in scope)
    plan_needed = sum(b.needed_cost for b in budget)
    plan_fmv = sum(b.fmv for b in budget)
    spent = sum(s.net for s in spend)
    collected = sum(p.amount or 0 for p in payments)
    funding_secured = sum(f.amount or 0 for f in funding if f.status == FundingStatus.SECURED)
    funding_expected = sum(f.amount or 0 for f in funding if f.status == FundingStatus.EXPECTED)
    owed = sum(p.amount or 0 for p in payables if p.status == PayableStatus.OWED)
    cash = cash_balances(db)

    per_season = []
    for s in scope:
        s_needed = sum(b.needed_cost for b in budget if b.season_id == s.id)
        s_spent = sum(x.net for x in spend if x.season_id == s.id)
        per_season.append({
            "season_id": s.id,
            "season": s.name,
            "fmv": sum(b.fmv for b in budget if b.season_id == s.id),
            "needed": s_needed,
            "spent": s_spent,
            "left": s_needed - s_spent,
            "status": _budget_status(s_needed, s_spent),
        })

    def group(rows, key, value):
        out: dict[str, float] = defaultdict(float)
        for r in rows:
            out[names.get(key(r), "Unassigned") if key(r) is not None else "Unassigned"] += value(r)
        return out

    sub_fmv = group(budget, lambda b: b.subsystem_id, lambda b: b.fmv)
    sub_needed = group(budget, lambda b: b.subsystem_id, lambda b: b.needed_cost)
    cat_needed = group(budget, lambda b: b.category_id, lambda b: b.needed_cost)
    cat_spent = group(spend, lambda s: s.category_id, lambda s: s.net)

    # keep pick-list order, then anything unassigned
    def ordered(list_key: str, keys: set[str]) -> list[str]:
        listed = [o.value for o in db.scalars(
            select(FinanceOption).where(FinanceOption.list_key == list_key)
            .order_by(FinanceOption.sort_order, FinanceOption.id)
        )]
        return [k for k in listed if k in keys] + sorted(k for k in keys if k not in listed)

    by_subsystem = [
        {"name": k, "fmv": sub_fmv.get(k, 0.0), "needed": sub_needed.get(k, 0.0)}
        for k in ordered(OptionList.SUBSYSTEM, set(sub_fmv) | set(sub_needed))
    ]
    by_category = [
        {"name": k, "needed": cat_needed.get(k, 0.0), "spent": cat_spent.get(k, 0.0)}
        for k in ordered(OptionList.CATEGORY, set(cat_needed) | set(cat_spent))
    ]

    monthly: dict[str, dict[str, float]] = defaultdict(lambda: {"collected": 0.0, "spent": 0.0})
    for p in payments:
        monthly[p.paid_on.strftime("%Y-%m")]["collected"] += p.amount or 0
    for s in spend:
        if s.spent_on is not None:
            monthly[s.spent_on.strftime("%Y-%m")]["spent"] += s.net

    event_names = {e.id: e.name for e in db.scalars(select(Event))}
    by_event: dict[str, dict[str, float]] = defaultdict(lambda: {"needed": 0.0, "spent": 0.0})
    for b in budget:
        by_event[event_names.get(b.event_id, "Team-wide")]["needed"] += b.needed_cost
    for s in spend:
        by_event[event_names.get(s.event_id, "Team-wide")]["spent"] += s.net

    funding_pipeline = sum(f.amount or 0 for f in funding) + projected_dues
    return {
        "seasons": [_season_out(s) for s in all_seasons],
        "season_id": season_id,
        "kpis": {
            "plan_needed": plan_needed,
            "plan_fmv": plan_fmv,
            "spent": spent,
            "dues_collected": collected,
            "funding_secured": funding_secured,
            "funding_expected": funding_expected,
            "cash_on_hand": cash["total"],
            "projected_dues": projected_dues,
            "dues_coverage": (projected_dues / plan_needed) if plan_needed else 0.0,
            "gap": plan_needed - funding_pipeline,
            "owed": owed,
        },
        "per_season": per_season,
        "by_subsystem": by_subsystem,
        "by_category": by_category,
        "by_event": [{"name": k, **v} for k, v in sorted(by_event.items(), key=lambda kv: -kv[1]["needed"])],
        "monthly": [{"month": k, **v} for k, v in sorted(monthly.items())],
        "funding": [
            {"id": f.id, "received_on": f.received_on.isoformat() if f.received_on else None,
             "source": f.source, "type": names.get(f.type_id) if f.type_id else None,
             "amount": f.amount, "status": f.status, "season_id": f.season_id}
            for f in funding
        ],
        "cash": cash,
    }


def _budget_status(needed: float, spent: float) -> str:
    if needed == 0 and spent == 0:
        return "empty"
    if spent > needed:
        return "over"
    if spent == 0:
        return "not started"
    return "on track"


def event_money(db: Session, event_id: int) -> dict:
    """What the books hold for one event: planned (from budget lines) and spent
    (from spendings). `has_books` is false when the event has no lines, in which
    case the event's own recorded totals are the only figures there are."""
    lines = list(db.scalars(select(BudgetLine).where(BudgetLine.event_id == event_id)))
    spend = list(db.scalars(select(Spending).where(Spending.event_id == event_id)))
    return {
        "has_books": bool(lines or spend),
        "planned_fmv": sum(b.fmv for b in lines),
        "planned_needed": sum(b.needed_cost for b in lines),
        "spent": sum(s.net for s in spend),
        "budget_lines": len(lines),
    }


# --- the season as the sum of its events ------------------------------------------
TEAM_WIDE = "Team-wide"


def _money_block(budget: list[BudgetLine], spend: list[Spending], funding: list[FundingLine],
                 dues_lines: list[dict]) -> dict:
    needed = sum(b.needed_cost for b in budget)
    secured = sum(f.amount or 0 for f in funding if f.status == FundingStatus.SECURED)
    expected = sum(f.amount or 0 for f in funding if f.status == FundingStatus.EXPECTED)
    projected = sum(ln["total"] for ln in dues_lines if ln["active"])
    return {
        "budget_lines": len(budget),
        "fmv": round(sum(b.fmv for b in budget), 2),
        "needed": round(needed, 2),
        "spent": round(sum(s.net for s in spend), 2),
        "funding_secured": round(secured, 2),
        "funding_expected": round(expected, 2),
        "funding_received": round(sum(f.amount or 0 for f in funding if f.received_on is not None), 2),
        "dues_projected": round(projected, 2),
        "dues_collected": round(sum(ln["paid"] for ln in dues_lines), 2),
        "dues_owed_now": round(sum(ln["owed_now"] for ln in dues_lines), 2),
        "dues_members": sum(1 for ln in dues_lines if ln["active"]),
        "dues_late": sum(1 for ln in dues_lines if ln["overdue"] > 0),
        # what the plan still lacks after funding (secured + expected) and projected dues
        "gap": round(needed - secured - expected - projected, 2),
    }


def _dues_lines_by_event(db: Session, season: FinanceSeason, today: date) -> dict[int | None, list[dict]]:
    from app.domains.finance import billing

    out: dict[int | None, list[dict]] = defaultdict(list)
    for acct in billing.accounts(db, season).values():
        for raw in acct.lines:
            out[raw.event_id].append(billing.line_out(raw, season, today))
    return out


def season_events_money(db: Session, season: FinanceSeason, today: date | None = None) -> dict:
    """The season's books event by event — each event's budget, spending,
    funding and dues — plus the team-wide bucket (everything tied to no
    event). The season's totals are the sum of these rows."""
    from app.domains.finance import billing

    today = today or date.today()
    events = billing.season_events(db, season)
    budget = list(db.scalars(select(BudgetLine).where(BudgetLine.season_id == season.id)))
    spend = list(db.scalars(select(Spending).where(Spending.season_id == season.id)))
    funding = list(db.scalars(select(FundingLine).where(FundingLine.season_id == season.id)))
    dues = _dues_lines_by_event(db, season, today)
    own = {ev.id for ev in events}

    def bucket(eid):  # rows of events from another season land in team-wide
        return eid if eid in own else None

    rows = []
    for ev in events:
        rows.append({
            "event_id": ev.id, "name": ev.name, "status": ev.status,
            "start_date": ev.start_date.isoformat() if ev.start_date else None,
            "fee": event_fee_out(ev),
            **_money_block([b for b in budget if bucket(b.event_id) == ev.id],
                           [x for x in spend if bucket(x.event_id) == ev.id],
                           [f for f in funding if bucket(f.event_id) == ev.id],
                           dues.get(ev.id, [])),
        })
    team = _money_block([b for b in budget if bucket(b.event_id) is None],
                        [x for x in spend if bucket(x.event_id) is None],
                        [f for f in funding if bucket(f.event_id) is None],
                        [ln for eid, lns in dues.items() if eid not in own for ln in lns])
    rows.append({"event_id": None, "name": TEAM_WIDE, "status": None, "start_date": None, "fee": None, **team})
    keys = [k for k, v in team.items() if isinstance(v, (int, float))]
    totals = {k: round(sum(r[k] for r in rows), 2) for k in keys}
    return {"season": _season_out(season), "rows": rows, "totals": totals}


def event_finance(db: Session, ev: Event, today: date | None = None) -> dict:
    """One event's money: its season, fee, and the same block as its row in
    the season view."""
    today = today or date.today()
    season = db.get(FinanceSeason, ev.season_id) if ev.season_id else None
    out = {"event_id": ev.id, "name": ev.name, "season": _season_out(season) if season else None,
           "fee": event_fee_out(ev)}
    if season is None:
        return {**out, **_money_block([], [], [], [])}
    q = lambda m: list(db.scalars(select(m).where(m.season_id == season.id, m.event_id == ev.id)))  # noqa: E731
    lines = _dues_lines_by_event(db, season, today).get(ev.id, [])
    return {**out, **_money_block(q(BudgetLine), q(Spending), q(FundingLine), lines)}


# --- a new season ------------------------------------------------------------------
ROLL_FORWARD = (BudgetLine, DuesTier, DuesDiscount)


def roll_forward(db: Session, source: FinanceSeason, name: str) -> tuple[FinanceSeason, dict[str, int]]:
    """Start a new season from an old one: a `planning` season with the same USD
    rate, carrying over the plan (budget lines) and the fee schedule (dues tiers
    and loyalty discounts). Money that actually moved — spendings, payments,
    funding — never carries over. Caller commits."""
    last = max((s.sort_order or 0 for s in db.scalars(select(FinanceSeason))), default=0)
    season = FinanceSeason(name=name, status=SeasonStatus.PLANNING, usd_rate=source.usd_rate, sort_order=last + 1)
    db.add(season)
    db.flush()
    copied: dict[str, int] = {}
    for model in ROLL_FORWARD:
        cols = [c.key for c in model.__table__.columns if c.key not in ("id", "season_id")]
        rows = list(db.scalars(select(model).where(model.season_id == source.id).order_by(model.id)))
        for r in rows:
            vals = {c: getattr(r, c) for c in cols}
            if "event_id" in vals:  # last season's events stay there: their plan carries over as team-wide
                vals["event_id"] = None
            db.add(model(season_id=season.id, **vals))
        copied[model.__tablename__] = len(rows)
    db.flush()
    return season, copied

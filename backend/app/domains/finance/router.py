"""The finance books over HTTP: computed views (finance.view), logging money
as the signed-in holder (finance.handle_cash) and the season setup
(finance.edit). The raw tables stay editable in the Advanced grids
(bulk/registry.py, finance.edit) for corrections."""

import json
from datetime import date
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.domains.access import service as access
from app.domains.audit import service as audit
from app.domains.auth.deps import DB, CurrentUser
from app.domains.events.models import Event, EventTeam
from app.domains.finance import billing, bills, dues_jobs, entries, proofs, receipts, service
from app.domains.finance import seasons as _seasons  # noqa: F401 - keeps event seasons in step
from app.domains.finance.models import (
    DuesPayment,
    DuesReceipt,
    DuesTier,
    ReceiptStatus,
    FinanceOption,
    FinanceParty,
    FinanceSeason,
    FundingLine,
    OptionList,
)
from app.domains.users.models import User

router = APIRouter(prefix="/finance", tags=["finance"])


def _season_or_current(db: DB, season_id: int | None) -> FinanceSeason:
    season = db.get(FinanceSeason, season_id) if season_id is not None else service.current_season(db)
    if season is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such season")
    return season


@router.get("/seasons")
def list_seasons(db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.view")
    current = service.current_season(db)
    return {
        "seasons": [service._season_out(s) for s in service.seasons(db)],
        "current_id": current.id if current else None,
    }


@router.get("/dashboard")
def dashboard(db: DB, user: CurrentUser, season_id: int | None = None) -> dict:
    """Roll-up of the books. Omit season_id for every season together."""
    access.require_privilege(db, user, "finance.view")
    if season_id is not None and db.get(FinanceSeason, season_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such season")
    return service.dashboard(db, season_id)


@router.get("/dues")
def dues(db: DB, user: CurrentUser, season_id: int | None = None) -> dict:
    """The season's dues roster with the monthly payment grid and projection."""
    access.require_privilege(db, user, "finance.view")
    season = _season_or_current(db, season_id)
    bills.sync(db, season)
    db.commit()
    return service.dues_ledger(db, season)


@router.get("/cash")
def cash(db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.view")
    return service.cash_balances(db)


@router.get("/events/{event_id}")
def event_money(event_id: int, db: DB, user: CurrentUser) -> dict:
    """One event's money: its season and fee, budget, spending, funding and
    dues. Finance viewers see every event; an event's managers see theirs."""
    from app.domains.events import service as events_service

    ev = db.get(Event, event_id)
    if ev is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such event")
    sees_books = access.has_privilege(db, user, "finance.view")
    manages = events_service.can_manage_event(db, user, event_id)
    if not sees_books and not manages:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only finance or this event's managers can see its money")
    out = {**service.event_money(db, event_id), **service.event_finance(db, ev)}
    out["can_edit_budget"] = access.has_privilege(db, user, "finance.edit") or manages
    out["can_edit_fee"] = access.has_privilege(db, user, "finance.edit")
    if sees_books and ev.season_id:
        season = db.get(FinanceSeason, ev.season_id)
        today = date.today()
        roster = []
        for uid, acct in billing.accounts(db, season).items():
            for raw in acct.lines:
                if raw.event_id == ev.id:
                    ln = billing.line_out(raw, season, today)
                    u = db.get(User, uid)
                    roster.append({"member_id": uid, "name": u.full_name if u else f"#{uid}",
                                   "mtr_id": u.mtr_id if u else None, "total": ln["total"], "paid": ln["paid"],
                                   "owed_now": ln["owed_now"], "days_late": ln["days_late"],
                                   "active": ln["active"]})
        out["dues_roster"] = sorted(roster, key=lambda r: (-r["days_late"], r["name"].lower()))
    return out


@router.get("/seasons/{season_id}/events")
def season_events(season_id: int, db: DB, user: CurrentUser) -> dict:
    """The season's books event by event, plus the team-wide bucket; the
    season's totals are their sum."""
    access.require_privilege(db, user, "finance.view")
    return service.season_events_money(db, _season_or_current(db, season_id))


class RollForwardIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


@router.post("/seasons/{season_id}/roll-forward")
def roll_forward(season_id: int, payload: RollForwardIn, db: DB, user: CurrentUser) -> dict:
    """Start the next season from this one (plan + fee schedule carried over)."""
    access.require_privilege(db, user, "finance.edit")
    source = db.get(FinanceSeason, season_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such season")
    name = payload.name.strip()
    if db.scalar(select(FinanceSeason.id).where(FinanceSeason.name == name)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"A season called “{name}” already exists")
    season, copied = service.roll_forward(db, source, name)
    audit.log(db, user.id, "finance", "season_rolled_forward", "finance_seasons", season.id,
              {"from": source.id, "copied": copied})
    db.commit()
    return {"id": season.id, "name": season.name, "copied": copied}


# --- logging money (the holder is always the signed-in account) ---------------
def _today() -> date:
    return date.today()


class ProofFields(BaseModel):
    """Every money form: a receipt file, or the box saying there was none."""

    proof: proofs.ProofFileIn | None = Field(default=None, description="Photo/PDF of the receipt, base64.")
    no_receipt: bool = Field(default=False, description="Tick only when there really was no receipt.")

    def proof_args(self) -> dict:
        f = proofs.decode(self.proof)
        proofs.require(f, self.no_receipt)
        return {"proof": f, "no_receipt": self.no_receipt and f is None}


class DuesLineIn(BaseModel):
    event_id: int | None = None
    amount: float


class DuesIn(ProofFields):
    member_id: int
    amount: float | None = Field(default=None, description="Split over the member's events oldest-due first when `lines` is not given.")
    lines: list[DuesLineIn] | None = Field(default=None, description="How much goes to each event the member owes for.")
    bill_ids: list[int] | None = Field(default=None, description="Settle exactly these bills (each pays what is still unpaid on it). A bill is settled only once.")
    method_id: int | None = None
    paid_on: date | None = None
    reference: str | None = Field(default=None, max_length=255)
    note: str | None = Field(default=None, max_length=2000)


class FundingIn(ProofFields):
    amount: float
    method_id: int | None = None
    received_on: date | None = None
    funding_id: int | None = Field(default=None, description="An expected funding line this money settles.")
    party_id: int | None = None
    party_name: str | None = Field(default=None, max_length=255, description="Creates a new contact with this name when party_id is not given.")
    source: str | None = Field(default=None, max_length=255)
    type_id: int | None = None
    note: str | None = Field(default=None, max_length=2000)


class SpendingIn(ProofFields):
    item: str = Field(min_length=1, max_length=255)
    amount: float | None = None
    count: float | None = None
    unit_cost: float | None = None
    method_id: int | None = None
    spent_on: date | None = None
    event_id: int | None = None
    event_team_id: int | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    payee_party_id: int | None = None
    payee_name: str | None = Field(default=None, max_length=255)
    receipt: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)


class HandoverIn(ProofFields):
    to_user_id: int
    amount: float
    fees: float | None = None
    from_method_id: int | None = None
    to_method_id: int | None = None
    on: date | None = None
    note: str | None = Field(default=None, max_length=2000)


def _edit_any(db: DB, user) -> bool:
    return access.has_privilege(db, user, "finance.edit")


@router.post("/money-in/dues")
def money_in_dues(payload: DuesIn, db: DB, user: CurrentUser) -> dict:
    """A member paid you dues: logs a numbered receipt (split over the events
    they owe for) and mails it to them."""
    access.require_privilege(db, user, "finance.handle_cash")
    r = receipts.record(
        db, user, member_id=payload.member_id, amount=payload.amount,
        lines=[ln.model_dump() for ln in payload.lines] if payload.lines else None,
        method_id=payload.method_id, paid_on=payload.paid_on or _today(),
        reference=payload.reference, note=payload.note, bill_ids=payload.bill_ids,
        **payload.proof_args())
    first = db.scalar(select(DuesPayment.id).where(DuesPayment.receipt_id == r.id).order_by(DuesPayment.id))
    db.commit()
    return {"kind": "dues", "id": first, "receipt_id": r.id, "number": r.number}


@router.post("/money-in/funding")
def money_in_funding(payload: FundingIn, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    f = entries.log_funding(db, user, amount=payload.amount, method_id=payload.method_id,
                            received_on=payload.received_on or _today(), funding_id=payload.funding_id,
                            party_id=payload.party_id, party_name=payload.party_name,
                            source=payload.source, type_id=payload.type_id, note=payload.note,
                            **payload.proof_args())
    db.commit()
    return {"kind": "funding", "id": f.id}


@router.post("/money-out")
def money_out(payload: SpendingIn, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    fields = payload.model_dump(exclude={"proof", "no_receipt"})
    s = entries.log_spending(db, user, **{**fields, "spent_on": payload.spent_on or _today()},
                             **payload.proof_args())
    db.commit()
    return {"kind": "spending", "id": s.id}


@router.post("/handover")
def handover(payload: HandoverIn, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    fields = payload.model_dump(exclude={"proof", "no_receipt"})
    t = entries.handover(db, user, **{**fields, "on": payload.on or _today()}, **payload.proof_args())
    db.commit()
    return {"kind": "handover", "id": t.id}


@router.get("/my-cash")
def my_cash(db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.view")
    return service.my_cash(db, user)


@router.get("/ledger")
def ledger(db: DB, user: CurrentUser, season_id: int | None = None,
           kind: Literal["dues", "funding", "spending", "handover"] | None = None,
           holder_id: int | None = None, mine: bool = False, limit: int = 300) -> dict:
    access.require_privilege(db, user, "finance.view")
    return entries.ledger(db, user, season_id=season_id, kind=kind, holder_id=holder_id, mine=mine,
                          can_edit_any=_edit_any(db, user), limit=min(max(limit, 1), 2000))


_EDITABLE_DOC = (
    "Change some fields of one logged money entry. The body holds only the fields "
    "to change. Allowed fields per kind — "
    + "; ".join(f"{k}: {', '.join(sorted(v))}" for k, v in entries.EDITABLE.items())
    + ". Dates are YYYY-MM-DD."
)


@router.patch("/entries/{kind}/{entry_id}", description=_EDITABLE_DOC)
def update_entry(kind: Literal["dues", "funding", "spending", "handover"], entry_id: int,
                 payload: dict, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    for k in ("paid_on", "spent_on", "received_on", "transferred_on"):
        if isinstance(payload.get(k), str):
            try:
                payload[k] = date.fromisoformat(payload[k])
            except ValueError:
                raise HTTPException(422, f"Bad date for {k}")
    entries.update_entry(db, user, kind, entry_id, payload, _edit_any(db, user))
    db.commit()
    return {"ok": True}


@router.put("/entries/{kind}/{entry_id}/proof")
def set_entry_proof(kind: Literal["dues", "funding", "spending", "handover"], entry_id: int,
                    payload: ProofFields, db: DB, user: CurrentUser) -> dict:
    """Attach the receipt to a logged entry afterwards, or say it had none."""
    access.require_privilege(db, user, "finance.handle_cash")
    f = proofs.decode(payload.proof)
    out = entries.set_proof(db, user, kind, entry_id, f, payload.no_receipt and f is None, _edit_any(db, user))
    db.commit()
    return out


@router.get("/entries/{kind}/{entry_id}/proof")
def get_entry_proof(kind: Literal["dues", "funding", "spending", "handover"], entry_id: int,
                    db: DB, user: CurrentUser) -> Response:
    access.require_privilege(db, user, "finance.view")
    obj = db.get(proofs.MODELS[kind], entry_id)
    if obj is None:
        raise HTTPException(404, "No such entry.")
    model, oid = (DuesReceipt, obj.receipt_id) if kind == "dues" else (proofs.MODELS[kind], obj.id)
    row = proofs.load_bytes(db, model, oid) if oid else None
    if row is None or not row.proof:
        raise HTTPException(404, "No receipt attached.")
    name = (row.proof_name or f"receipt-{kind}-{entry_id}").replace('"', "")
    return Response(row.proof, media_type=row.proof_mime or "application/octet-stream",
                    headers={"Content-Disposition": f'inline; filename="{name}"',
                             "Cache-Control": "private, no-store"})


@router.delete("/entries/{kind}/{entry_id}")
def delete_entry(kind: Literal["dues", "funding", "spending", "handover"], entry_id: int,
                 db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    entries.delete_entry(db, user, kind, entry_id, _edit_any(db, user))
    return {"ok": True}


@router.get("/form-options")
def form_options(db: DB, user: CurrentUser) -> dict:
    """Everything the money forms pick from, in one call: methods, categories
    (with their sub-categories), funding types, contacts, live events with their
    teams, the other cash holders, and the current season's people who owe dues
    (with what they still owe)."""
    access.require_privilege(db, user, "finance.view")
    opts = list(db.scalars(select(FinanceOption).order_by(FinanceOption.sort_order, FinanceOption.id)))

    def lst(key: str) -> list[dict]:
        return [{"id": o.id, "name": o.value} for o in opts if o.list_key == key]

    events = []
    for ev in db.scalars(select(Event).where(Event.status != "archived").order_by(Event.name)):
        teams = [db.get(EventTeam, tid) for tid in service.event_team_ids(db, ev.id)]
        events.append({"id": ev.id, "name": ev.name,
                       "teams": [{"id": t.id, "name": t.path_name} for t in teams if t is not None]})
    season = service.current_season(db)
    owing = []
    if season is not None:
        for r in service.dues_ledger(db, season)["rows"]:
            owing.append({"member_id": r["member_id"], "name": r["name"], "mtr_id": r["mtr_id"],
                          "tier": r["tier"], "monthly_fee": r["monthly_fee"], "balance": r["balance"],
                          "status": r["status"]})
    holder_ids = service.cash_holder_ids(db)
    holders = [{"id": u.id, "name": u.full_name, "me": u.id == user.id}
               for u in db.scalars(select(User).where(User.id.in_(holder_ids)).order_by(User.full_name))]
    expected = [{"id": f.id, "source": f.source, "amount": f.amount, "season_id": f.season_id}
                for f in db.scalars(select(FundingLine).where(FundingLine.received_on.is_(None)))]
    return {
        "methods": lst(OptionList.PAYMENT_METHOD),
        "categories": lst(OptionList.CATEGORY),
        "subcategories": lst(OptionList.SUBCATEGORY),
        "funding_types": lst(OptionList.FUNDING_TYPE),
        "contacts": [{"id": p.id, "name": p.name} for p in db.scalars(
            select(FinanceParty).where(FinanceParty.is_active, FinanceParty.user_id.is_(None))
            .order_by(FinanceParty.name))],
        "events": events,
        "holders": holders,
        "owing": owing,
        "expected_funding": expected,
        "season": service._season_out(season) if season else None,
        "can_handle_cash": access.has_privilege(db, user, "finance.handle_cash"),
        "can_edit": _edit_any(db, user),
    }


class EventTierIn(BaseModel):
    tier_id: int | None = None
    dues_start: date | None = Field(default=None, description="First month the event's dues fall due (omit to keep; null = season start).")


@router.put("/events/{event_id}/dues-tier")
def set_event_tier(event_id: int, payload: EventTierIn, db: DB, user: CurrentUser) -> dict:
    """Copy a season fee preset into this event's own fee (None: no dues), and
    put the event in that preset's season."""
    access.require_privilege(db, user, "finance.edit")
    ev = db.get(Event, event_id)
    if ev is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such event")
    fields = payload.model_fields_set or {"tier_id"}
    changes: dict = {}
    if "tier_id" in fields:
        changes.update(_apply_preset(db, ev, payload.tier_id))
    if "dues_start" in fields:
        ev.dues_start = payload.dues_start.replace(day=1) if payload.dues_start else None
        changes["dues_start"] = ev.dues_start.isoformat() if ev.dues_start else None
    audit.log(db, user.id, "finance", "event_dues", "events", ev.id, changes)
    db.commit()
    return {"ok": True}


def _apply_preset(db: DB, ev: Event, tier_id: int | None) -> dict:
    if tier_id is None:
        ev.dues_tier_id, ev.dues_monthly_fee, ev.dues_months, ev.dues_one_time_fee = None, 0, 0, 0
        return {"tier_id": None}
    tier = db.get(DuesTier, tier_id)
    if tier is None:
        raise HTTPException(422, "Unknown fee preset")
    ev.dues_tier_id = tier.id
    ev.dues_monthly_fee, ev.dues_months, ev.dues_one_time_fee = tier.monthly_fee or 0, tier.months or 0, tier.one_time_fee or 0
    if ev.season_id != tier.season_id:
        ev.season_id = tier.season_id
    return {"tier_id": tier.id, "season_id": ev.season_id}


class EventDuesIn(BaseModel):
    season_id: int | None = Field(default=None, description="The season the event's money counts in.")
    preset_id: int | None = Field(default=None, description="Copy this season fee preset into the fee.")
    monthly_fee: float | None = Field(default=None, ge=0)
    months: int | None = Field(default=None, ge=0, le=24)
    one_time_fee: float | None = Field(default=None, ge=0)
    dues_start: date | None = Field(default=None, description="First month dues fall due; null = season start.")


@router.put("/events/{event_id}/finance")
def set_event_finance(event_id: int, payload: EventDuesIn, db: DB, user: CurrentUser) -> dict:
    """An event's money settings: its season and what each member owes —
    a monthly fee for some months plus an optional one-time fee. Send only the
    fields to change. All fees zero: the event collects no dues."""
    access.require_privilege(db, user, "finance.edit")
    ev = db.get(Event, event_id)
    if ev is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such event")
    fields = payload.model_fields_set
    changes: dict = {}
    if "season_id" in fields:
        if payload.season_id is not None and db.get(FinanceSeason, payload.season_id) is None:
            raise HTTPException(422, "Unknown season")
        ev.season_id = payload.season_id
        changes["season_id"] = payload.season_id
    if "preset_id" in fields:
        changes.update(_apply_preset(db, ev, payload.preset_id))
    for f, attr in (("monthly_fee", "dues_monthly_fee"), ("months", "dues_months"), ("one_time_fee", "dues_one_time_fee")):
        if f in fields:
            setattr(ev, attr, getattr(payload, f) or 0)
            changes[f] = getattr(payload, f) or 0
    if "dues_start" in fields:
        ev.dues_start = payload.dues_start.replace(day=1) if payload.dues_start else None
        changes["dues_start"] = ev.dues_start.isoformat() if ev.dues_start else None
    audit.log(db, user.id, "finance", "event_finance", "events", ev.id, changes)
    db.commit()
    return service.event_fee_out(ev)


# --- dues: settings, statements, receipts, reminders ------------------------------
class DuesSettingsIn(BaseModel):
    collect_day: int | None = Field(default=None, ge=1, le=28)
    grace_days: int | None = Field(default=None, ge=0, le=60)
    remind_every_days: int | None = Field(default=None, ge=1, le=60)
    dues_mail_enabled: bool | None = None


@router.put("/seasons/{season_id}/dues-settings")
def dues_settings(season_id: int, payload: DuesSettingsIn, db: DB, user: CurrentUser) -> dict:
    """When dues fall due each month, when they count as late, how often a late
    member is reminded, and whether this season mails members at all."""
    access.require_privilege(db, user, "finance.edit")
    season = _season_or_current(db, season_id)
    changes = payload.model_dump(exclude_none=True)
    for k, v in changes.items():
        setattr(season, k, v)
    audit.log(db, user.id, "finance", "dues_settings", "finance_seasons", season.id, changes)
    db.commit()
    return service._season_out(season)


def _seasons_of(db: DB, member_id: int) -> list[FinanceSeason]:
    """Seasons a member has a bill or a payment in, newest first."""
    out = []
    for s in service.seasons(db):
        if s.start_date is None:
            continue
        has_pay = db.scalar(select(DuesPayment.id).where(DuesPayment.season_id == s.id,
                                                         DuesPayment.member_id == member_id).limit(1))
        has_rec = db.scalar(select(DuesReceipt.id).where(DuesReceipt.season_id == s.id,
                                                         DuesReceipt.member_id == member_id).limit(1))
        if has_pay or has_rec or billing.accounts(db, s, {member_id}).get(member_id):
            out.append(s)
    return sorted(out, key=lambda s: s.start_date, reverse=True)


def _dues_view(db: DB, member_id: int, season_id: int | None) -> dict:
    mine = _seasons_of(db, member_id)
    season = (db.get(FinanceSeason, season_id) if season_id is not None else None) \
        or next((s for s in mine if s.status == "active"), None) or (mine[0] if mine else None)
    if season is None:
        return {"seasons": [], "season": None, "statement": None, "receipts": [], "other_payments": []}
    today = date.today()
    acct = bills.sync(db, season, {member_id}).get(member_id)
    db.commit()  # the bills are now written down
    st = billing.statement(acct, season, today) if acct else billing.member_statement(db, season, member_id, today)
    bills.annotate(db, st, season, member_id)
    covers = acct.covers if acct else {}
    recs = list(db.scalars(select(DuesReceipt).where(DuesReceipt.season_id == season.id,
                                                    DuesReceipt.member_id == member_id)
                           .order_by(DuesReceipt.paid_on.desc(), DuesReceipt.id.desc())))
    events = {e.id: e.name for e in db.scalars(select(Event))}
    options = {o.id: o.value for o in db.scalars(select(FinanceOption))}
    loose = list(db.scalars(select(DuesPayment).where(
        DuesPayment.season_id == season.id, DuesPayment.member_id == member_id,
        DuesPayment.receipt_id.is_(None)).order_by(DuesPayment.paid_on.desc())))
    return {
        "seasons": [{"id": s.id, "name": s.name, "status": s.status} for s in mine],
        "season": service._season_out(season),
        "statement": st,
        "receipts": [receipts.receipt_out(db, r, names={"covers": covers}) for r in recs],
        # payments logged before receipts existed (or by correction): no number
        "other_payments": [
            {"id": p.id, "paid_on": p.paid_on.isoformat(), "amount": p.amount,
             "event": events.get(p.event_id) or f"{season.name} dues", "method": options.get(p.method_id),
             "months": sorted({m for (_e, m, _a) in covers.get(p.id, [])})}
            for p in loose
        ],
    }


@router.get("/me/dues")
def my_dues(db: DB, user: CurrentUser, season_id: int | None = None) -> dict:
    """Your own dues: what each event costs you this season, month by month,
    what you've paid (with receipts), what you owe now and how late it is."""
    out = _dues_view(db, user.id, season_id)
    out["methods"] = _methods(db)
    return out


def _methods(db) -> list[dict]:
    return [{"id": o.id, "name": o.value} for o in db.scalars(
        select(FinanceOption).where(FinanceOption.list_key == OptionList.PAYMENT_METHOD)
        .order_by(FinanceOption.sort_order, FinanceOption.id))]


@router.get("/members/{member_id}/dues")
def member_dues(member_id: int, db: DB, user: CurrentUser, season_id: int | None = None) -> dict:
    """One member's dues as they see them (finance view)."""
    access.require_privilege(db, user, "finance.view")
    if db.get(User, member_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such member")
    out = _dues_view(db, member_id, season_id)
    # a cash holder can mark this member's bills settled from here
    out["can_settle"] = access.has_privilege(db, user, "finance.handle_cash")
    if out["can_settle"]:
        out["methods"] = _methods(db)
    return out


@router.post("/me/report-payment")
async def report_payment(
    db: DB, user: CurrentUser,
    method_id: int = Form(...),
    paid_on: date = Form(...),
    amount: float | None = Form(None),
    lines: str | None = Form(None, description='JSON [{"event_id": 1, "amount": 600}]'),
    bill_ids: str | None = Form(None, description="JSON [12, 13] — the bills this proof is for"),
    reference: str | None = Form(None, max_length=255),
    note: str | None = Form(None, max_length=2000),
    season_id: int | None = Form(None),
    proof: UploadFile | None = File(None),
) -> dict:
    """Tell finance you paid (InstaPay, bank transfer, …) with a screenshot or
    reference. It waits for a finance member to confirm it; then you get the
    receipt by mail."""
    try:
        parsed = json.loads(lines) if lines else None
        bills_wanted = [int(b) for b in json.loads(bill_ids)] if bill_ids else None
    except (ValueError, TypeError):
        raise HTTPException(422, "Bad lines")
    data = None
    if proof is not None and proof.filename:
        data = await proof.read(receipts.MAX_PROOF + 1)
    r = receipts.report(db, user, season_id=season_id, amount=amount, lines=parsed, method_id=method_id,
                        paid_on=paid_on, reference=reference, note=note, proof=data,
                        proof_mime=proof.content_type if data else None, bill_ids=bills_wanted)
    db.commit()
    return {"id": r.id, "status": r.status}


@router.delete("/me/reports/{receipt_id}")
def withdraw_report(receipt_id: int, db: DB, user: CurrentUser) -> dict:
    """Take back a payment report that hasn't been confirmed yet."""
    r = db.get(DuesReceipt, receipt_id)
    if r is None or r.member_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such report")
    # conditional: a holder confirming it at this very moment wins
    gone = db.execute(delete(DuesReceipt).where(DuesReceipt.id == r.id, DuesReceipt.status == ReceiptStatus.PENDING)
                      .execution_options(synchronize_session=False)).rowcount
    if not gone:
        raise HTTPException(409, "Only a report still waiting can be withdrawn")
    db.commit()
    return {"ok": True}


def _receipt_for(db: DB, user, receipt_id: int, privilege: str) -> DuesReceipt:
    r = db.get(DuesReceipt, receipt_id)
    if r is None or (r.member_id != user.id and not access.has_privilege(db, user, privilege)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such receipt")
    return r


@router.get("/receipts/{receipt_id}/pdf")
def receipt_pdf(receipt_id: int, db: DB, user: CurrentUser) -> Response:
    r = _receipt_for(db, user, receipt_id, "finance.view")
    if r.status != ReceiptStatus.CONFIRMED:
        raise HTTPException(409, "Only a confirmed payment has a receipt")
    return Response(receipts.pdf(db, r), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{r.number}.pdf"'})


@router.get("/receipts/{receipt_id}/proof")
def receipt_proof(receipt_id: int, db: DB, user: CurrentUser) -> Response:
    r = _receipt_for(db, user, receipt_id, "finance.handle_cash")
    if r.proof is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No screenshot")
    return Response(r.proof, media_type=r.proof_mime or "application/octet-stream",
                    headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"})


@router.get("/pending-receipts")
def pending_receipts(db: DB, user: CurrentUser) -> dict:
    """Payments members reported that wait for a finance member to confirm."""
    access.require_privilege(db, user, "finance.handle_cash")
    rows = list(db.scalars(select(DuesReceipt).where(DuesReceipt.status == ReceiptStatus.PENDING)
                           .order_by(DuesReceipt.created_at)))
    return {"receipts": [receipts.receipt_out(db, r) for r in rows]}


class ConfirmIn(BaseModel):
    lines: list[DuesLineIn] | None = None
    method_id: int | None = None
    paid_on: date | None = None


@router.post("/receipts/{receipt_id}/confirm")
def confirm_receipt(receipt_id: int, payload: ConfirmIn, db: DB, user: CurrentUser) -> dict:
    """The money is in your account: confirm it (you become its holder) and
    the member gets the numbered receipt."""
    access.require_privilege(db, user, "finance.handle_cash")
    r = receipts.confirm(db, user, receipt_id,
                         lines=[ln.model_dump() for ln in payload.lines] if payload.lines else None,
                         method_id=payload.method_id, paid_on=payload.paid_on)
    db.commit()
    return {"id": r.id, "number": r.number}


class RejectIn(BaseModel):
    reason: str = Field(default="", max_length=500)


@router.post("/receipts/{receipt_id}/reject")
def reject_receipt(receipt_id: int, payload: RejectIn, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    receipts.reject(db, user, receipt_id, payload.reason)
    db.commit()
    return {"ok": True}


@router.get("/dues-mail/preview")
def dues_mail_preview(db: DB, user: CurrentUser, on: date | None = None, season_id: int | None = None) -> dict:
    """Who the daily dues mail would reach on a date (default today), with
    amounts — nothing is sent. Seasons with mail turned off are included."""
    access.require_privilege(db, user, "finance.view")
    on = on or dues_jobs.cairo_now().date()
    return {"date": on.isoformat(), "mails": dues_jobs.preview(db, on, season_id)}


class SendNowIn(BaseModel):
    season_id: int
    member_ids: list[int] | None = Field(default=None, description="Only these members (e.g. a test).")


@router.post("/dues-mail/send-now")
def dues_mail_send_now(payload: SendNowIn, db: DB, user: CurrentUser) -> dict:
    """Send today's due notices and late reminders for a season now, even if
    its daily mail is off. Each mail still goes at most once."""
    access.require_privilege(db, user, "finance.edit")
    sent = dues_jobs.run_daily(db, dues_jobs.cairo_now().date(), season_id=payload.season_id, force=True,
                               member_ids=set(payload.member_ids) if payload.member_ids else None)
    audit.log(db, user.id, "finance", "dues_mail_sent", "finance_seasons", payload.season_id,
              {"count": len(sent)})
    db.commit()
    return {"sent": sent}

"""The finance books over HTTP: computed views (finance.view), logging money
as the signed-in holder (finance.handle_cash) and the season setup
(finance.edit). The raw tables stay editable in the Advanced grids
(bulk/registry.py, finance.edit) for corrections."""

import json
from datetime import date
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.domains.access import service as access
from app.domains.audit import service as audit
from app.domains.auth.deps import DB, CurrentUser
from app.domains.events.models import Event, EventTeam
from app.domains.finance import billing, dues_jobs, entries, receipts, service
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
    return service.dues_ledger(db, _season_or_current(db, season_id))


@router.get("/cash")
def cash(db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.view")
    return service.cash_balances(db)


@router.get("/events/{event_id}")
def event_money(event_id: int, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.view")
    return service.event_money(db, event_id)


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


class DuesLineIn(BaseModel):
    event_id: int | None = None
    amount: float


class DuesIn(BaseModel):
    member_id: int
    amount: float | None = Field(default=None, description="Split over the member's events oldest-due first when `lines` is not given.")
    lines: list[DuesLineIn] | None = Field(default=None, description="How much goes to each event the member owes for.")
    method_id: int | None = None
    paid_on: date | None = None
    reference: str | None = Field(default=None, max_length=255)
    note: str | None = Field(default=None, max_length=2000)


class FundingIn(BaseModel):
    amount: float
    method_id: int | None = None
    received_on: date | None = None
    funding_id: int | None = Field(default=None, description="An expected funding line this money settles.")
    party_id: int | None = None
    party_name: str | None = Field(default=None, max_length=255, description="Creates a new contact with this name when party_id is not given.")
    source: str | None = Field(default=None, max_length=255)
    type_id: int | None = None
    note: str | None = Field(default=None, max_length=2000)


class SpendingIn(BaseModel):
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


class HandoverIn(BaseModel):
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
        reference=payload.reference, note=payload.note)
    first = db.scalar(select(DuesPayment.id).where(DuesPayment.receipt_id == r.id).order_by(DuesPayment.id))
    db.commit()
    return {"kind": "dues", "id": first, "receipt_id": r.id, "number": r.number}


@router.post("/money-in/funding")
def money_in_funding(payload: FundingIn, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    f = entries.log_funding(db, user, amount=payload.amount, method_id=payload.method_id,
                            received_on=payload.received_on or _today(), funding_id=payload.funding_id,
                            party_id=payload.party_id, party_name=payload.party_name,
                            source=payload.source, type_id=payload.type_id, note=payload.note)
    db.commit()
    return {"kind": "funding", "id": f.id}


@router.post("/money-out")
def money_out(payload: SpendingIn, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    s = entries.log_spending(db, user, **{**payload.model_dump(), "spent_on": payload.spent_on or _today()})
    db.commit()
    return {"kind": "spending", "id": s.id}


@router.post("/handover")
def handover(payload: HandoverIn, db: DB, user: CurrentUser) -> dict:
    access.require_privilege(db, user, "finance.handle_cash")
    t = entries.handover(db, user, **{**payload.model_dump(), "on": payload.on or _today()})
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
    """Which dues tier everyone on this event's teams owes (None: no dues)."""
    access.require_privilege(db, user, "finance.edit")
    ev = db.get(Event, event_id)
    if ev is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such event")
    if payload.tier_id is not None and db.get(DuesTier, payload.tier_id) is None:
        raise HTTPException(422, "Unknown tier")
    old = ev.dues_tier_id
    if "tier_id" in payload.model_fields_set or not payload.model_fields_set:
        ev.dues_tier_id = payload.tier_id
    if "dues_start" in payload.model_fields_set:
        ev.dues_start = payload.dues_start.replace(day=1) if payload.dues_start else None
    audit.log(db, user.id, "finance", "event_dues_tier", "events", ev.id,
              {"from": old, "to": ev.dues_tier_id,
               "dues_start": ev.dues_start.isoformat() if ev.dues_start else None})
    db.commit()
    return {"ok": True}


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
    acct = billing.accounts(db, season, {member_id}).get(member_id)
    st = billing.statement(acct, season, today) if acct else billing.member_statement(db, season, member_id, today)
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
    out["methods"] = [{"id": o.id, "name": o.value} for o in db.scalars(
        select(FinanceOption).where(FinanceOption.list_key == OptionList.PAYMENT_METHOD)
        .order_by(FinanceOption.sort_order, FinanceOption.id))]
    return out


@router.get("/members/{member_id}/dues")
def member_dues(member_id: int, db: DB, user: CurrentUser, season_id: int | None = None) -> dict:
    """One member's dues as they see them (finance view)."""
    access.require_privilege(db, user, "finance.view")
    if db.get(User, member_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such member")
    return _dues_view(db, member_id, season_id)


@router.post("/me/report-payment")
async def report_payment(
    db: DB, user: CurrentUser,
    method_id: int = Form(...),
    paid_on: date = Form(...),
    amount: float | None = Form(None),
    lines: str | None = Form(None, description='JSON [{"event_id": 1, "amount": 600}]'),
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
    except ValueError:
        raise HTTPException(422, "Bad lines")
    data = None
    if proof is not None and proof.filename:
        data = await proof.read(receipts.MAX_PROOF + 1)
    r = receipts.report(db, user, season_id=season_id, amount=amount, lines=parsed, method_id=method_id,
                        paid_on=paid_on, reference=reference, note=note, proof=data,
                        proof_mime=proof.content_type if data else None)
    db.commit()
    return {"id": r.id, "status": r.status}


@router.delete("/me/reports/{receipt_id}")
def withdraw_report(receipt_id: int, db: DB, user: CurrentUser) -> dict:
    """Take back a payment report that hasn't been confirmed yet."""
    r = db.get(DuesReceipt, receipt_id)
    if r is None or r.member_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such report")
    if r.status != ReceiptStatus.PENDING:
        raise HTTPException(409, "Only a report still waiting can be withdrawn")
    db.delete(r)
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

"""Stored dues bills and the one gate that settles them.

The billing engine (billing.py) works out every member's installments; `sync`
writes each one down as a `DuesBill` row with a plain-text description, so a
bill is a thing in the database with an id, not just a number on a screen.

A bill gets settled in one of three ways, and all three end in `settle`:
- a holder says it is paid (`receipts.record` with bill ids, or an amount
  that covers whole bills);
- a member uploads proof and a holder approves it (`receipts.confirm`);
- amount-only payments (spreadsheet era, partials) end up covering it in full
  (`sync` marks it `paid_earlier`).

`settle` flips a bill open→settled with a conditional UPDATE (`WHERE status =
'open'`). Two requests racing for the same bill — two holders, or a holder
logging cash while another approves the member's proof — can't both pass it:
the database lets one UPDATE match the row and the other matches nothing and
gets a 409. The payment line it writes carries `bill_id`, which is unique in
`dues_payments`, so even a code path that skipped the gate could not record a
second settlement."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domains.finance import billing
from app.domains.finance.models import (
    BillStatus,
    DuesBill,
    DuesPayment,
    DuesReceipt,
    FinanceSeason,
    ReceiptStatus,
    SettledHow,
)
from app.domains.users.models import User

CENT = billing.CENT


def bill_key(season_id: int, member_id: int, event_id: int | None, month: str) -> str:
    return f"s{season_id}-m{member_id}-e{event_id or 0}-{month}"


def _month_label(key: str) -> str:
    y, m = key.split("-")
    return date(int(y), int(m), 1).strftime("%B %Y")


def describe(event_name: str, month: str, member_name: str | None, amount: float) -> str:
    who = f" — {member_name}" if member_name else ""
    what = event_name if event_name.lower().endswith("dues") else f"{event_name} dues"
    return f"{what} for {_month_label(month)}{who}: {amount:,.2f}"[:255]


# --- writing the bills down ----------------------------------------------------------
def sync(db: Session, season: FinanceSeason, member_ids: set[int] | None = None) -> dict[int, billing.Account]:
    """Bring the stored bills in line with what the engine says is owed.

    New installments get a row; open bills follow fee or date changes; a bill
    no longer owed goes void (and comes back if it is owed again); an open bill
    that amount-only payments fully cover is settled as `paid_earlier`. A
    settled bill is never touched. Every change is a conditional UPDATE so a
    sync running next to a settlement can't undo it. Returns the accounts."""
    db.flush()
    accts = billing.accounts(db, season, member_ids)
    q = select(DuesBill).where(DuesBill.season_id == season.id)
    if member_ids is not None:
        q = q.where(DuesBill.member_id.in_(member_ids))
    existing = {b.bill_key: b for b in db.scalars(q)}
    names = {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_(set(accts))))} if accts else {}
    seen: set[str] = set()
    touched: list[DuesBill] = []
    for uid, acct in accts.items():
        for line in acct.lines:
            for inst in line.installments:
                month = billing._month_key(inst.month)
                key = bill_key(season.id, uid, line.event_id, month)
                seen.add(key)
                amount = round(inst.amount, 2)
                gone = inst.cancelled and inst.paid <= CENT
                text = describe(line.event_name, month, names.get(uid), amount)
                b = existing.get(key)
                if b is None:
                    if gone or amount <= CENT:
                        continue
                    b = _insert(db, DuesBill(
                        bill_key=key, season_id=season.id, member_id=uid, event_id=line.event_id,
                        month=month, due_on=inst.due_on, amount=amount, text=text, status=BillStatus.OPEN))
                    existing[key] = b
                    if b.status == BillStatus.SETTLED:
                        continue
                elif b.status == BillStatus.SETTLED:
                    continue
                elif gone or amount <= CENT:
                    db.execute(update(DuesBill).where(DuesBill.id == b.id, DuesBill.status == BillStatus.OPEN)
                               .values(status=BillStatus.VOID).execution_options(synchronize_session=False))
                    touched.append(b)
                    continue
                elif (b.status, float(b.amount or 0), b.due_on, b.text) != (BillStatus.OPEN, amount, inst.due_on, text):
                    db.execute(update(DuesBill)
                               .where(DuesBill.id == b.id, DuesBill.status.in_([BillStatus.OPEN, BillStatus.VOID]))
                               .values(status=BillStatus.OPEN, amount=amount, due_on=inst.due_on, text=text)
                               .execution_options(synchronize_session=False))
                    touched.append(b)
                if inst.unpaid <= CENT:
                    _flip(db, b.id, how=SettledHow.PAID_EARLIER, actor_id=None, receipt_id=None, amount=amount)
                    touched.append(b)
    for key, b in existing.items():
        if key not in seen and b.status == BillStatus.OPEN:
            db.execute(update(DuesBill).where(DuesBill.id == b.id, DuesBill.status == BillStatus.OPEN)
                       .values(status=BillStatus.VOID).execution_options(synchronize_session=False))
            touched.append(b)
    for b in touched:
        db.expire(b)
    return accts


def _insert(db: Session, b: DuesBill) -> DuesBill:
    """Add a bill; if another request wrote the same one first, use theirs."""
    try:
        with db.begin_nested():
            db.add(b)
            db.flush()
        return b
    except IntegrityError:
        return db.scalar(select(DuesBill).where(DuesBill.bill_key == b.bill_key))


# --- the gate ----------------------------------------------------------------------
def _flip(db: Session, bill_id: int, *, how: str, actor_id: int | None, receipt_id: int | None,
          amount: float) -> bool:
    """open → settled, atomically. True only for the one caller that won."""
    res = db.execute(
        update(DuesBill)
        .where(DuesBill.id == bill_id, DuesBill.status == BillStatus.OPEN)
        .values(status=BillStatus.SETTLED, settled_how=how, settled_at=datetime.now(timezone.utc),
                settled_by_id=actor_id, receipt_id=receipt_id, amount=amount)
        .execution_options(synchronize_session=False)
    )
    return res.rowcount == 1


def _already(db: Session, b: DuesBill) -> HTTPException:
    db.expire(b)
    if b.status != BillStatus.SETTLED:
        return HTTPException(409, f"{b.text} isn't owed any more.")
    r = db.get(DuesReceipt, b.receipt_id) if b.receipt_id else None
    tail = f" (receipt {r.number})" if r is not None and r.number else ""
    how = {SettledHow.RECORDED: "recorded as paid", SettledHow.APPROVED: "settled from the member's proof",
           SettledHow.PAID_EARLIER: "paid"}.get(b.settled_how or "", "settled")
    return HTTPException(409, f"{b.text} was {how} already{tail}. A bill is settled only once.")


def settle(db: Session, r: DuesReceipt, bill_ids: list[int], *, actor: User, how: str,
           accts: dict[int, billing.Account] | None = None) -> float:
    """Settle these bills on receipt `r`, paying what is still unpaid on each.
    Raises 409 — and the caller's whole transaction is dropped — if any one of
    them was settled first by someone else."""
    from app.domains.finance.entries import _audit

    if not bill_ids:
        return 0.0
    if len(set(bill_ids)) != len(bill_ids):
        raise HTTPException(422, "The same bill is listed twice.")
    season = db.get(FinanceSeason, r.season_id)
    if accts is None:
        accts = sync(db, season, {r.member_id})
    unpaid = _unpaid_by_bill(accts.get(r.member_id))
    total = 0.0
    for bid in bill_ids:
        b = db.get(DuesBill, bid)
        if b is None or b.member_id != r.member_id or b.season_id != r.season_id:
            raise HTTPException(422, "That bill isn't one of this member's for this season.")
        owed = unpaid.get((b.event_id, b.month))
        amount = round(owed if owed is not None else float(b.amount or 0), 2)
        if b.status != BillStatus.OPEN or amount <= CENT:
            raise _already(db, b)
        if not _flip(db, b.id, how=how, actor_id=actor.id, receipt_id=r.id, amount=float(b.amount or 0)):
            raise _already(db, b)
        p = DuesPayment(season_id=r.season_id, member_id=r.member_id, paid_on=r.paid_on, amount=amount,
                        method_id=r.method_id, holder_id=actor.id, event_id=b.event_id, receipt_id=r.id,
                        bill_id=b.id, note=r.note)
        db.add(p)
        try:
            db.flush()
        except IntegrityError:  # the unique index on bill_id: someone got there first
            raise HTTPException(409, f"{b.text} was settled already. A bill is settled only once.")
        _audit(db, actor.id, "dues_payments", p, created=True)
        db.expire(b)
        total += amount
    return round(total, 2)


def _unpaid_by_bill(acct: billing.Account | None) -> dict[tuple[int | None, str], float]:
    if acct is None:
        return {}
    return {(ln.event_id, billing._month_key(i.month)): i.unpaid for ln in acct.lines for i in ln.installments}


def cover(db: Session, season: FinanceSeason, member_id: int, lines: list[dict],
          accts: dict[int, billing.Account]) -> tuple[list[int], list[dict]]:
    """Turn amounts into bills: each line's amount settles that event's open
    bills oldest due first while it covers one in full (an event-less line
    takes any event's). What can't pay a whole bill stays an amount line."""
    unpaid = _unpaid_by_bill(accts.get(member_id))
    open_bills = list(db.scalars(select(DuesBill).where(
        DuesBill.season_id == season.id, DuesBill.member_id == member_id,
        DuesBill.status == BillStatus.OPEN).order_by(DuesBill.due_on, DuesBill.event_id, DuesBill.id)))
    taken: set[int] = set()
    rest: list[dict] = []
    for ln in sorted(lines, key=lambda x: x.get("event_id") is None):
        left = float(ln["amount"])
        for b in open_bills:
            if b.id in taken or (ln.get("event_id") is not None and b.event_id != ln["event_id"]):
                continue
            owed = unpaid.get((b.event_id, b.month), float(b.amount or 0))
            if owed <= CENT:
                continue
            if left + CENT < owed:
                break
            taken.add(b.id)
            left -= owed
        if left > CENT:
            rest.append({"event_id": ln.get("event_id"), "amount": round(left, 2)})
    return [b.id for b in open_bills if b.id in taken], rest


# --- reading -----------------------------------------------------------------------
def pending_bill_ids(db: Session, member_id: int, season_id: int) -> dict[int, int]:
    """bill id -> pending report id, for bills a member reported paying."""
    out: dict[int, int] = {}
    for r in db.scalars(select(DuesReceipt).where(
            DuesReceipt.member_id == member_id, DuesReceipt.season_id == season_id,
            DuesReceipt.status == ReceiptStatus.PENDING)):
        for ln in json.loads(r.requested_lines or "[]"):
            if ln.get("bill_id"):
                out[ln["bill_id"]] = r.id
    return out


def bill_out(b: DuesBill, *, numbers: dict[int, str | None], pending: dict[int, int]) -> dict:
    return {
        "id": b.id, "text": b.text, "event_id": b.event_id, "month": b.month,
        "due_on": b.due_on.isoformat(), "amount": float(b.amount or 0), "status": b.status,
        "settled_how": b.settled_how, "settled_at": b.settled_at.isoformat() if b.settled_at else None,
        "receipt_id": b.receipt_id, "receipt_number": numbers.get(b.receipt_id) if b.receipt_id else None,
        "pending_report_id": pending.get(b.id),
    }


def annotate(db: Session, statement: dict, season: FinanceSeason, member_id: int) -> None:
    """Put each stored bill on its installment in a statement, so the member
    sees which bills are settled, which wait on their proof, which are open."""
    rows = {(b.event_id, b.month): b for b in db.scalars(select(DuesBill).where(
        DuesBill.season_id == season.id, DuesBill.member_id == member_id))}
    rids = {b.receipt_id for b in rows.values() if b.receipt_id}
    numbers = {r.id: r.number for r in db.scalars(select(DuesReceipt).where(DuesReceipt.id.in_(rids)))} if rids else {}
    pending = pending_bill_ids(db, member_id, season.id)
    for ln in statement.get("lines", []):
        for inst in ln["installments"]:
            b = rows.get((ln["event_id"], inst["month"]))
            inst["bill"] = bill_out(b, numbers=numbers, pending=pending) if b is not None else None

"""Dues receipts: one payment a member made, split over the events it pays.

Three ways one comes to exist:
- a finance holder logs money they took (`record`) — confirmed at once;
- a member reports an online payment with a screenshot (`report`) — pending
  until a holder confirms it (`confirm`) or turns it down (`reject`).

Only a confirmed receipt has a number and payment lines, so a pending report
never counts as paid or as cash someone holds. Confirming mails the member the
receipt PDF (see mails.py)."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domains.events.models import Event
from app.domains.finance import billing, mails
from app.domains.finance.entries import _audit, _option, _season_open, season_for
from app.domains.finance.models import (
    DuesPayment,
    DuesReceipt,
    FinanceOption,
    FinanceSeason,
    OptionList,
    ReceiptStatus,
)
from app.domains.users.models import User

MAX_PROOF = 5 * 1024 * 1024
PROOF_TYPES = {"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif", "application/pdf"}


def _bad(msg: str, code: int = 422):
    raise HTTPException(code, msg)


# --- splitting an amount over a member's events ---------------------------------
def split(db: Session, season: FinanceSeason, member_id: int, amount: float, today: date) -> list[dict]:
    """Spread an amount over the member's unpaid installments, oldest due
    first. Whatever is left (paying ahead) goes on the event with the most
    still to pay; a member with no bills gets one event-less line."""
    st = billing.member_statement(db, season, member_id, today)
    if not st["lines"]:
        return [{"event_id": None, "amount": round(amount, 2)}]
    queue = sorted(
        ((ln["event_id"], i["due_on"], i["amount"] - i["paid"])
         for ln in st["lines"] if ln["active"] for i in ln["installments"]
         if i["status"] not in ("paid", "cancelled")),
        key=lambda x: x[1],
    )
    out: dict[int | None, float] = {}
    left = amount
    for event_id, _due, unpaid in queue:
        if left <= billing.CENT:
            break
        take = min(unpaid, left)
        out[event_id] = out.get(event_id, 0) + take
        left -= take
    if left > billing.CENT:
        top = max(st["lines"], key=lambda ln: ln["remaining"])["event_id"]
        out[top] = out.get(top, 0) + left
    return [{"event_id": e, "amount": round(a, 2)} for e, a in out.items() if a > billing.CENT]


def _clean_lines(db: Session, season: FinanceSeason, member_id: int, lines: list[dict] | None,
                 amount: float | None, today: date) -> list[dict]:
    if not lines:
        if not amount or amount <= 0:
            _bad("Enter an amount.")
        return split(db, season, member_id, float(amount), today)
    st = billing.member_statement(db, season, member_id, today)
    allowed = {ln["event_id"] for ln in st["lines"]} | {None}
    merged: dict[int | None, float] = {}
    for ln in lines:
        eid = ln.get("event_id")
        amt = float(ln.get("amount") or 0)
        if not amt:
            continue
        if eid not in allowed:
            ev = db.get(Event, eid) if eid is not None else None
            _bad(f"{ev.name if ev else 'That event'} isn't one this member owes dues for.")
        merged[eid] = merged.get(eid, 0) + amt
    if not merged:
        _bad("Enter an amount.")
    return [{"event_id": e, "amount": round(a, 2)} for e, a in merged.items()]


def next_number(db: Session, year: int) -> str:
    prefix = f"MTR-R-{year}-"
    taken = db.scalars(select(DuesReceipt.number).where(DuesReceipt.number.like(prefix + "%")))
    seq = max((int(n[len(prefix):]) for n in taken if n and n[len(prefix):].isdigit()), default=0)
    return f"{prefix}{seq + 1:04d}"


def _make_lines(db: Session, r: DuesReceipt, lines: list[dict], holder_id: int, actor_id: int) -> None:
    for ln in lines:
        p = DuesPayment(
            season_id=r.season_id, member_id=r.member_id, paid_on=r.paid_on, amount=ln["amount"],
            method_id=r.method_id, holder_id=holder_id, event_id=ln["event_id"], receipt_id=r.id,
            note=r.note,
        )
        db.add(p)
        db.flush()
        _audit(db, actor_id, "dues_payments", p, created=True)


def _finish(db: Session, r: DuesReceipt, confirmer: User) -> None:
    r.status = ReceiptStatus.CONFIRMED
    r.number = next_number(db, r.paid_on.year)
    r.confirmed_by_id = confirmer.id
    r.confirmed_at = datetime.now(timezone.utc)
    db.flush()
    mails.queue_receipt(db, r)


# --- the three ways in ------------------------------------------------------------
def record(db: Session, user: User, *, member_id: int, amount: float | None, lines: list[dict] | None,
           method_id: int | None, paid_on: date, reference: str | None, note: str | None) -> DuesReceipt:
    """A holder logs money a member handed them: confirmed, numbered, mailed."""
    if db.get(User, member_id) is None:
        _bad("Unknown member.")
    season = season_for(db, paid_on)
    method = _option(db, method_id, OptionList.PAYMENT_METHOD, "payment method", required=True)
    clean = _clean_lines(db, season, member_id, lines, amount, paid_on)
    total = round(sum(ln["amount"] for ln in clean), 2)
    if total <= 0 or any(ln["amount"] < 0 for ln in clean):
        _bad("Enter what they paid. Refunds are corrected in the Advanced grid.")
    r = DuesReceipt(season_id=season.id, member_id=member_id, paid_on=paid_on, total=total,
                    method_id=method, reference=(reference or None), note=(note or None),
                    status=ReceiptStatus.PENDING, submitted_by_id=user.id)
    db.add(r)
    db.flush()
    _make_lines(db, r, clean, user.id, user.id)
    _finish(db, r, user)
    return r


def report(db: Session, member: User, *, season_id: int | None, amount: float | None, lines: list[dict] | None,
           method_id: int | None, paid_on: date, reference: str | None, note: str | None,
           proof: bytes | None, proof_mime: str | None) -> DuesReceipt:
    """A member says they paid (InstaPay, bank, …): waits for a holder."""
    season = db.get(FinanceSeason, season_id) if season_id else season_for(db, paid_on)
    if season is None:
        _bad("No such season.", 404)
    _season_open(season)
    if paid_on > date.today():
        _bad("The payment date can't be in the future.")
    method = _option(db, method_id, OptionList.PAYMENT_METHOD, "payment method", required=True)
    clean = _clean_lines(db, season, member.id, lines, amount, paid_on)
    total = round(sum(ln["amount"] for ln in clean), 2)
    if total <= 0:
        _bad("Enter what you paid.")
    if not proof and not (reference or "").strip():
        _bad("Add a screenshot of the transfer or its reference number.")
    if proof is not None:
        if len(proof) > MAX_PROOF:
            _bad("The screenshot is too big (5 MB at most).")
        if proof_mime not in PROOF_TYPES:
            _bad("Upload the screenshot as an image (PNG, JPG, WebP) or a PDF.")
    r = DuesReceipt(season_id=season.id, member_id=member.id, paid_on=paid_on, total=total,
                    method_id=method, reference=(reference or None), note=(note or None),
                    status=ReceiptStatus.PENDING, requested_lines=json.dumps(clean),
                    proof=proof, proof_mime=proof_mime if proof else None, submitted_by_id=member.id)
    db.add(r)
    db.flush()
    mails.notify_reported(db, r)
    return r


def _pending(db: Session, receipt_id: int) -> DuesReceipt:
    r = db.get(DuesReceipt, receipt_id)
    if r is None:
        _bad("No such receipt.", 404)
    if r.status != ReceiptStatus.PENDING:
        _bad(f"That payment was already {r.status}.", 409)
    _season_open(db.get(FinanceSeason, r.season_id))
    return r


def confirm(db: Session, user: User, receipt_id: int, *, lines: list[dict] | None = None,
            method_id: int | None = None, paid_on: date | None = None) -> DuesReceipt:
    """A holder checked their account and the money is there: it becomes theirs."""
    r = _pending(db, receipt_id)
    if paid_on is not None:
        r.paid_on = paid_on
    if method_id is not None:
        r.method_id = _option(db, method_id, OptionList.PAYMENT_METHOD, "payment method", required=True)
    season = db.get(FinanceSeason, r.season_id)
    clean = _clean_lines(db, season, r.member_id, lines or json.loads(r.requested_lines or "[]"),
                         r.total, r.paid_on)
    r.total = round(sum(ln["amount"] for ln in clean), 2)
    _make_lines(db, r, clean, user.id, user.id)
    _finish(db, r, user)
    return r


def reject(db: Session, user: User, receipt_id: int, reason: str) -> DuesReceipt:
    r = _pending(db, receipt_id)
    r.status = ReceiptStatus.REJECTED
    r.reject_reason = (reason or "").strip() or None
    r.confirmed_by_id = user.id
    r.confirmed_at = datetime.now(timezone.utc)
    db.flush()
    mails.queue_rejected(db, r)
    return r


# --- reading -----------------------------------------------------------------------
def season_name(db: Session, r: DuesReceipt) -> str:
    s = db.get(FinanceSeason, r.season_id)
    return s.name if s else "Season"


def receipt_out(db: Session, r: DuesReceipt, *, names: dict | None = None) -> dict:
    names = names or {}
    method = db.get(FinanceOption, r.method_id) if r.method_id else None
    if r.status == ReceiptStatus.CONFIRMED:
        pays = list(db.scalars(select(DuesPayment).where(DuesPayment.receipt_id == r.id).order_by(DuesPayment.id)))
        raw = [{"event_id": p.event_id, "amount": p.amount, "payment_id": p.id} for p in pays]
    else:
        raw = json.loads(r.requested_lines or "[]")
    events = {e.id: e.name for e in db.scalars(select(Event).where(
        Event.id.in_({ln["event_id"] for ln in raw if ln.get("event_id")})))} if raw else {}
    covers = names.get("covers", {})
    lines = []
    for ln in raw:
        months = sorted({m for (eid, m, _a) in covers.get(ln.get("payment_id"), [])})
        lines.append({"event_id": ln.get("event_id"),
                      "event": events.get(ln.get("event_id")) or f"{season_name(db, r)} dues",
                      "amount": ln["amount"], "months": months})
    confirmer = db.get(User, r.confirmed_by_id) if r.confirmed_by_id else None
    return {
        "id": r.id, "number": r.number, "status": r.status, "member_id": r.member_id,
        "member": r.member.full_name if r.member else None,
        "mtr_id": r.member.mtr_id if r.member else None,
        "season_id": r.season_id, "paid_on": r.paid_on.isoformat(), "total": r.total,
        "method": method.value if method else None, "method_id": r.method_id,
        "reference": r.reference, "note": r.note, "lines": lines,
        "has_proof": r.proof_mime is not None,
        "confirmed_by": confirmer.full_name if confirmer else None,
        "confirmed_at": r.confirmed_at.isoformat() if r.confirmed_at else None,
        "reject_reason": r.reject_reason,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def covers_for(db: Session, season: FinanceSeason, member_id: int) -> dict:
    acct = billing.accounts(db, season, {member_id}).get(member_id)
    return acct.covers if acct else {}


def full(db: Session, r: DuesReceipt) -> dict:
    """A receipt with the months each line paid and what's left per event."""
    season = db.get(FinanceSeason, r.season_id)
    out = receipt_out(db, r, names={"covers": covers_for(db, season, r.member_id)})
    st = billing.member_statement(db, season, r.member_id, date.today())
    out["season"] = season.name
    out["remaining"] = [{"event": ln["event"], "remaining": ln["remaining"]} for ln in st["lines"]]
    out["remaining_total"] = st["totals"]["remaining"]
    return out


# --- the PDF --------------------------------------------------------------------------
def _month_label(key: str) -> str:
    y, m = key.split("-")
    return date(int(y), int(m), 1).strftime("%b %Y")


def months_label(months: list[str]) -> str:
    if not months:
        return "Ahead / credit"
    if len(months) == 1:
        return _month_label(months[0])
    return f"{_month_label(months[0])} - {_month_label(months[-1])}"


def pdf(db: Session, r: DuesReceipt) -> bytes:
    from fpdf import FPDF

    from app.domains.ai.files import GREY, LIGHT, NAVY, _font

    data = full(db, r)
    doc = FPDF(format=(148, 210))  # A5
    doc.set_auto_page_break(True, margin=12)
    doc.set_title(f"Receipt {data['number'] or ''}")
    fam = _font(doc) or "helvetica"
    if fam != "helvetica":
        try:
            doc.set_text_shaping(True)
        except Exception:  # noqa: BLE001
            pass

    def s(t) -> str:
        t = "" if t is None else str(t)
        return t.encode("latin-1", "replace").decode("latin-1") if fam == "helvetica" else t

    def money(v: float) -> str:
        return f"EGP {v:,.2f}"

    doc.add_page()
    doc.set_font(fam, "B", 16)
    doc.set_text_color(*NAVY)
    doc.cell(0, 9, "MindTech Robotics", new_x="LMARGIN", new_y="NEXT")
    doc.set_font(fam, "", 10)
    doc.set_text_color(*GREY)
    doc.cell(0, 5, "Payment receipt", new_x="LMARGIN", new_y="NEXT")
    doc.ln(3)
    doc.set_text_color(0, 0, 0)
    status = data["number"] or ("PENDING" if data["status"] == "pending" else data["status"].upper())
    rows = [
        ("Receipt no.", status),
        ("Member", f"{data['member'] or ''}" + (f" ({data['mtr_id']})" if data["mtr_id"] else "")),
        ("Season", data["season"]),
        ("Paid on", date.fromisoformat(data["paid_on"]).strftime("%d %b %Y")),
        ("Method", data["method"] or "-"),
    ]
    if data["reference"]:
        rows.append(("Reference", data["reference"]))
    for k, v in rows:
        doc.set_font(fam, "B", 9.5)
        doc.cell(32, 6, s(k))
        doc.set_font(fam, "", 9.5)
        doc.multi_cell(0, 6, s(v), new_x="LMARGIN", new_y="NEXT")
    doc.ln(3)
    from fpdf.fonts import FontFace
    with doc.table(col_widths=(50, 45, 33), text_align=("LEFT", "LEFT", "RIGHT"), line_height=6,
                   headings_style=FontFace(emphasis="BOLD", color=NAVY, fill_color=LIGHT),
                   borders_layout="HORIZONTAL_LINES") as t:
        t.row(["Event", "For", "Amount"])
        for ln in data["lines"]:
            t.row([s(ln["event"]), s(months_label(ln["months"])), s(money(ln["amount"]))])
        doc.set_font(fam, "B", 10)
        t.row(["Total paid", "", s(money(data["total"]))])
    doc.ln(4)
    doc.set_font(fam, "", 9)
    doc.set_text_color(*GREY)
    if data["remaining"]:
        left = ", ".join(f"{x['event']}: {money(x['remaining'])}" for x in data["remaining"])
        doc.multi_cell(0, 5, s(f"Still to pay this season: {left}."), new_x="LMARGIN", new_y="NEXT", align="L")
    if data["confirmed_by"]:
        doc.multi_cell(0, 5, s(f"Received by {data['confirmed_by']}."), new_x="LMARGIN", new_y="NEXT", align="L")
    doc.multi_cell(0, 5, "Issued by the MindTech Robotics portal. Questions: finance@mindtechrobotics.com",
                   new_x="LMARGIN", new_y="NEXT", align="L")
    return bytes(doc.output())

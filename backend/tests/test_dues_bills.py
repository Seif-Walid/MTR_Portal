"""Stored dues bills: every installment is a row with a text description, and
a bill is settled exactly once — whether a holder says it's paid, approves the
member's proof, or amount-only payments cover it."""

import io
import json

import pytest
from sqlalchemy.exc import IntegrityError

from app.domains.finance import bills
from app.domains.finance.models import DuesBill, DuesPayment, DuesReceipt
from tests.test_finance_dues_billing import dues, sent  # noqa: F401 - fixtures


def _bills(client):
    me = client.get("/api/finance/me/dues").json()
    return {(ln["event"], i["month"]): i["bill"] for ln in me["statement"]["lines"] for i in ln["installments"]}


def _report(client, dues, bill_ids, ref="IPN-1"):
    return client.post("/api/finance/me/report-payment", data={
        "method_id": str(dues["insta"].id), "paid_on": "2026-09-03", "reference": ref,
        "bill_ids": json.dumps(bill_ids)}, files={"proof": ("s.png", io.BytesIO(b"\x89PNG"), "image/png")})


def _settle(client, org, dues, bill_ids):
    return client.post("/api/finance/money-in/dues", json={"no_receipt": True, 
        "member_id": org["student"].id, "bill_ids": bill_ids, "method_id": dues["cash"].id,
        "paid_on": "2026-09-04", "no_receipt": True})


def test_every_installment_is_a_stored_bill_with_text(login, db_session, org, dues):
    b = _bills(login("student"))
    sep = b[("ROV27", "2026-09")]
    assert sep["status"] == "open" and sep["amount"] == 600
    assert sep["text"].startswith("ROV27 dues for September 2026") and "600.00" in sep["text"]
    assert b[("GT S4", "2026-10")]["amount"] == 300  # one-time fee rides on the first
    assert db_session.query(DuesBill).filter_by(member_id=org["student"].id).count() == 10


def test_holder_settles_a_bill_once_and_the_member_sees_it(login, db_session, org, dues, sent):
    sep = _bills(login("student"))[("ROV27", "2026-09")]
    cfo = login("cfo")
    r = _settle(cfo, org, dues, [sep["id"]])
    assert r.status_code == 200, r.text
    after = _bills(login("student"))[("ROV27", "2026-09")]
    assert after["status"] == "settled" and after["settled_how"] == "recorded"
    assert after["receipt_number"] == r.json()["number"]
    again = _settle(cfo, org, dues, [sep["id"]])
    assert again.status_code == 409 and "only once" in again.text
    assert db_session.query(DuesPayment).filter_by(bill_id=sep["id"]).count() == 1
    assert db_session.query(DuesReceipt).filter_by(status="confirmed").count() == 1


def test_proof_then_holder_settles_directly_then_approval_is_refused(login, db_session, org, dues, sent):
    student, cfo = login("student"), login("cfo")
    b = _bills(student)
    sep, octo = b[("ROV27", "2026-09")]["id"], b[("ROV27", "2026-10")]["id"]
    rid = _report(student, dues, [sep, octo]).json()["id"]
    shown = _bills(student)[("ROV27", "2026-09")]
    assert shown["status"] == "open" and shown["pending_report_id"] == rid
    # meanwhile the treasurer just marks September paid
    assert _settle(cfo, org, dues, [sep]).status_code == 200
    # approving the proof now would settle September twice: refused, nothing written
    ok = cfo.post(f"/api/finance/receipts/{rid}/confirm", json={})
    assert ok.status_code == 409 and "September 2026" in ok.text
    db_session.expire_all()
    assert db_session.get(DuesReceipt, rid).status == "pending"
    assert db_session.query(DuesPayment).filter_by(bill_id=octo).count() == 0
    assert db_session.query(DuesPayment).filter_by(bill_id=sep).count() == 1


def test_approving_proof_settles_its_bills(login, db_session, org, dues, sent):
    student, cfo = login("student"), login("cfo")
    sep = _bills(student)[("ROV27", "2026-09")]["id"]
    rid = _report(student, dues, [sep]).json()["id"]
    assert cfo.post(f"/api/finance/receipts/{rid}/confirm", json={}).status_code == 200
    shown = _bills(student)[("ROV27", "2026-09")]
    assert shown["status"] == "settled" and shown["settled_how"] == "approved" and shown["receipt_id"] == rid
    # proof for a settled bill, or a second direct settlement, is refused
    assert _report(student, dues, [sep], ref="again").status_code == 409
    assert _settle(cfo, org, dues, [sep]).status_code == 409
    assert cfo.post(f"/api/finance/receipts/{rid}/confirm", json={}).status_code == 409


def test_one_pending_proof_per_bill(login, dues):
    student = login("student")
    sep = _bills(student)[("ROV27", "2026-09")]["id"]
    assert _report(student, dues, [sep]).status_code == 200
    dup = _report(student, dues, [sep], ref="IPN-2")
    assert dup.status_code == 409 and "waiting for finance" in dup.text


def test_an_amount_settles_the_bills_it_covers_in_full(login, db_session, org, dues, sent):
    r = login("cfo").post("/api/finance/money-in/dues", json={"no_receipt": True, 
        "member_id": org["student"].id, "amount": 700, "method_id": dues["cash"].id, "paid_on": "2026-09-02", "no_receipt": True})
    assert r.status_code == 200, r.text
    b = _bills(login("student"))
    assert b[("ROV27", "2026-09")]["status"] == "settled"
    assert b[("ROV27", "2026-10")]["status"] == "open"  # 100 left: a partial, not a settlement
    assert sum(p.amount for p in db_session.query(DuesPayment)) == 700


def test_old_amount_payments_mark_bills_paid(login, db_session, org, dues):
    db_session.add(DuesPayment(season_id=dues["season"].id, member_id=org["student"].id,
                               paid_on=dues["season"].start_date, amount=600, event_id=dues["rov"].id))
    db_session.commit()
    sep = _bills(login("student"))[("ROV27", "2026-09")]
    assert sep["status"] == "settled" and sep["settled_how"] == "paid_earlier"
    assert _settle(login("cfo"), org, dues, [sep["id"]]).status_code == 409


def test_the_gate_and_the_index_each_allow_one(login, db_session, org, dues):
    sep = _bills(login("student"))[("ROV27", "2026-09")]["id"]
    flip = dict(how="recorded", actor_id=None, receipt_id=None, amount=600)
    assert bills._flip(db_session, sep, **flip) is True
    assert bills._flip(db_session, sep, **flip) is False  # the second racer matches no row
    db_session.commit()
    kw = dict(season_id=dues["season"].id, member_id=org["student"].id, paid_on=dues["season"].start_date,
              amount=600, bill_id=sep)
    db_session.add(DuesPayment(**kw))
    db_session.commit()
    db_session.add(DuesPayment(**kw))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
